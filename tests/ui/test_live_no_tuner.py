"""Live TV with every tuner busy says so at once, in the player."""
from app import tunerbox  # noqa: F401  (the tuner fixture sets the box)


def test_live_tv_with_every_tuner_busy_says_so_at_once(page, tuner):
    tuner.plex_holds = ["5.1", "9.1", "41.1", "62.1"]
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate("CE.Player.watch('5.1')")
    page.wait_for_selector("text=No free tuner for 5.1.", timeout=3000)


def test_the_spinner_stays_up_past_a_minute_while_the_server_is_still_waiting(page, tuner):
    """A long buffer wait (the early start is off) is not an error: the player
    keeps asking for as long as the session is healthy, then plays."""
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.clock.install()
    state = {"n": 0}

    def answer(route):
        state["n"] += 1
        route.fulfill(json={"ok": True, "recording": {
            "id": 1, "kind": "live", "state": "recording", "playable": False,
            "seconds": 0, "title": "Live", "channel": {"number": "5.1", "name": "X"},
            "playlist": "/none.m3u8"}})

    page.route("**/api/tv/live/*", lambda r: r.fulfill(json={"ok": True, "recording": {
        "id": 1, "kind": "live", "state": "recording", "playable": False, "seconds": 0,
        "title": "Live", "channel": {"number": "5.1", "name": "X"}}}))
    page.route("**/api/tv/recordings/1", answer)
    page.evaluate("CE.Player.watch('5.1')")
    for _ in range(60):
        page.clock.run_for(2000)
        page.wait_for_timeout(20)
    assert state["n"] >= 45, "kept asking for two minutes"
    assert not page.locator("text=did not start").count(), "no give-up while healthy"
