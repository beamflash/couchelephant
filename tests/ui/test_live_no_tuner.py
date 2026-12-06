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


def _fake_live(page, ids_polls, state="recording", error=None):
    """Answer the live start and the status polls. `ids_polls` counts each id."""
    def started(route):
        route.fulfill(json={"ok": True, "recording": {
            "id": 1, "kind": "live", "state": "recording", "playable": False,
            "seconds": 0, "title": "Live", "channel": {"number": "5.1", "name": "X"}}})

    def poll(route):
        rid = route.request.url.rsplit("/", 1)[1]
        ids_polls[rid] = ids_polls.get(rid, 0) + 1
        route.fulfill(json={"ok": True, "recording": {
            "id": int(rid), "kind": "live", "state": state, "playable": False,
            "seconds": 0, "error": error, "title": "Live",
            "channel": {"number": "5.1", "name": "X"}}})
    page.route("**/api/tv/live/*", started)
    page.route("**/api/tv/recordings/*", poll)


def test_a_failed_session_ends_the_wait_with_its_error(page, tuner):
    polls = {}
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    _fake_live(page, polls, state="failed", error="The channel sent nothing.")
    page.evaluate("CE.Player.watch('5.1')")
    page.wait_for_selector("text=The channel sent nothing.", timeout=5000)
    seen = polls.get("1", 0)
    page.wait_for_timeout(3500)
    assert polls.get("1", 0) == seen, "the wait ended"


def test_closing_the_player_stops_the_wait(page, tuner):
    polls = {}
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    _fake_live(page, polls)
    page.evaluate("CE.Player.watch('5.1')")
    page.wait_for_function("document.querySelector('#tvpclose')")
    page.wait_for_timeout(200)
    page.click("#tvpclose")
    seen = polls.get("1", 0)
    page.wait_for_timeout(3500)
    assert polls.get("1", 0) <= seen + 1, "no polling after close"


def test_a_new_channel_is_not_touched_by_the_old_wait(page, tuner):
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")

    def started(route):
        n = 1 if route.request.url.endswith("5.1") else 2
        route.fulfill(json={"ok": True, "recording": {
            "id": n, "kind": "live", "state": "recording", "playable": False,
            "seconds": 0, "title": "Live", "channel": {"number": "5.1", "name": "X"}}})

    def poll(route):
        if route.request.url.endswith("/1"):     # the first channel's session is gone
            route.fulfill(json={"ok": False, "error": "That recording is gone."})
        else:
            route.fulfill(json={"ok": True, "recording": {
                "id": 2, "kind": "live", "state": "recording", "playable": False,
                "seconds": 0, "title": "Live", "channel": {"number": "9.1", "name": "Y"}}})
    page.route("**/api/tv/live/*", started)
    page.route("**/api/tv/recordings/*", poll)
    page.evaluate("CE.Player.watch('5.1'); CE.Player.watch('9.1')")
    page.wait_for_timeout(4000)
    assert page.inner_text("#tvpmsg") == "Tuning...", "the old wait stayed quiet"
