"""The guide over live TV: down opens it over the picture, a channel in it
changes channel, Escape closes it and leaves the channel playing."""
import json

import pytest

LIVE = {"id": "77", "kind": "live", "title": "News at Ten", "subtitle": "",
        "channel": {"number": "4.1", "name": "KQBB", "logo": ""},
        "playlist": "/nowhere/live.m3u8", "complete": False, "seconds": 60,
        "position": 0, "pause_limit": 300}


@pytest.fixture
def live(page):
    """Live TV playing on 4.1, with every call to the server about live TV
    noted rather than tuning a tuner."""
    calls = []

    def answer(route):
        req = route.request
        calls.append((req.method, req.url.split("/api/tv/live/", 1)[1]))
        if req.url.endswith("/stop") or req.url.endswith("/keepalive"):
            return route.fulfill(json={"ok": True})
        new = dict(LIVE, id="78", channel={"number": "5.1", "name": "KQCC", "logo": ""})
        return route.fulfill(json={"ok": True, "recording": new})

    page.route("**/api/tv/live/**", answer)
    page.route("**/api/tv/recordings/78", lambda r: r.fulfill(
        json={"ok": True, "recording": dict(LIVE, id="78", playable=True)}))
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(LIVE)}, 'live')")
    page.wait_for_selector(".tvplayer:not([hidden])")
    page.calls = calls
    return page


def _frame(page):
    page.wait_for_selector("#tvpguidebox iframe")
    return page.frame_locator("#tvpguidebox iframe")


def test_down_opens_the_guide_over_live_tv_and_escape_closes_it(live):
    assert live.locator("#tvpguide").is_visible()
    live.keyboard.press("ArrowDown")
    assert live.locator("#tvpguidebox").is_visible()
    grid = _frame(live)
    grid.locator(".gprog").first.wait_for(timeout=15000)
    # Compact filter bar + grid: page header and search form stay hidden in overlay.
    assert not grid.locator(".topbar").is_visible()
    assert grid.locator("#g-filterbar").is_visible()
    assert not grid.locator("#sb").is_visible()
    assert grid.locator("#nowline.gnow").count() == 1
    grid.locator("body").press("Escape")
    assert not live.locator("#tvpguidebox").is_visible()
    # The channel plays on.
    assert live.locator(".tvplayer").is_visible()
    assert not any(u.endswith("/stop") for _, u in live.calls)


def test_a_channel_in_the_guide_changes_channel(live):
    live.locator("#tvpguide").click()
    grid = _frame(live)
    grid.locator(".gch.watch").first.wait_for(timeout=15000)
    grid.locator(".gch.watch", has_text="5.1").first.click()
    live.wait_for_function("document.getElementById('tvpguidebox').hidden")
    # The old channel's tuner goes back before the new one is tuned.
    urls = [u for _, u in live.calls]
    assert urls.index("77/stop") < urls.index("5.1")


def test_the_guide_opens_over_a_recording_still_being_made(page):
    """Watching a channel that is recording plays the recording."""
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(dict(LIVE, kind='recording'))}, 'live')")
    page.wait_for_selector(".tvplayer:not([hidden])")
    assert page.locator("#tvpguide").is_visible()


def test_the_guide_is_not_for_a_finished_recording(page):
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(dict(LIVE, kind='recording', complete=True))}, 'start')")
    page.wait_for_selector(".tvplayer:not([hidden])")
    assert not page.locator("#tvpguide").is_visible()
    page.keyboard.press("ArrowDown")
    assert not page.locator("#tvpguidebox").is_visible()


def test_overlay_filter_bar_is_compact_and_ephemeral(live):
    saved = json.dumps({"source": "all", "category": "all", "categoryKind": "", "favorites": False})
    live.evaluate("(v) => localStorage.setItem('ce.guide.filter.v1', v)", saved)
    live.keyboard.press("ArrowDown")
    grid = _frame(live)
    grid.locator(".gprog").first.wait_for(timeout=15000)
    assert grid.locator("#fbtn").is_visible()
    assert grid.locator("#g-favorites").is_visible()
    assert grid.locator("#g-jump").is_visible()
    assert not grid.locator("#sb").is_visible()

    # Unified Filters menu works inside the overlay and Escape closes it before closing the overlay.
    grid.locator("#fbtn").click()
    grid.locator("#fmenu.open").wait_for(timeout=5000)
    assert grid.locator("#g-source").is_visible()
    assert grid.locator("#g-category").is_visible()
    assert grid.locator("#fq").is_visible()
    grid.locator("#fq").press("Escape")
    assert not grid.locator("#fmenu.open").count()
    assert live.locator("#tvpguidebox").is_visible()

    # Toggling Favorites in overlay filters the overlay without touching localStorage.
    grid.locator("#g-favorites").click()
    grid.locator("#g-favorites.on").wait_for(timeout=5000)
    assert live.evaluate("localStorage.getItem('ce.guide.filter.v1')") == saved
    grid.locator("#g-favorites").click()
    grid.locator(".growr").first.wait_for(timeout=5000)

    # Quick-Jump works via left-edge / corner trigger inside the overlay.
    grid.locator("#g-corner").click()
    grid.locator("#g-jump-pop.open").wait_for(timeout=5000)
    grid.locator("#g-jump-bottom").click()
    grid.locator(".growr.ghit").first.wait_for(timeout=5000)
    assert not grid.locator("#g-jump-pop").is_visible()

    # Escape closes an open Jump popover inside the overlay before closing the overlay itself.
    grid.locator("#g-jump").click()
    grid.locator("#g-jump-pop.open").wait_for(timeout=5000)
    grid.locator("#g-jump-input").press("Escape")
    assert not grid.locator("#g-jump-pop").is_visible()
    assert live.locator("#tvpguidebox").is_visible()

    grid.locator("body").press("Escape")
    assert not live.locator("#tvpguidebox").is_visible()


def test_live_tv_shows_one_scrub_bar_the_players_own(page):
    page.set_extra_http_headers({"X-Forwarded-Proto": "https"})
    page.route("**/api/tv/live/**", lambda r: r.fulfill(json={"ok": True}))
    page.route("**/api/tv/recordings/77/now**", lambda r: r.fulfill(json={
        "ok": True, "scrub": {"fallback": False, "title": "News", "begins_at": 1800000000,
                              "ends_at": 1800001800, "duration": 1800, "position": 540,
                              "player_offset": 480, "started_at": 1799999520,
                              "captured": [[480, 520]], "player_captured": [[0, 40]],
                              "live_edge": 600},
        "program": {"title": "News", "subtitle": "", "summary": "",
                    "channel": {"number": "4.1", "name": "KQBB", "logo": ""}}}))
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(LIVE)}, 'live')")
    page.wait_for_selector(".tvplayer:not([hidden])")
    page.wait_for_timeout(500)
    assert page.locator("#tvscrub, .tvscrubtrack").count() == 0
    assert page.evaluate("document.getElementById('tvvideo').controls") is True
