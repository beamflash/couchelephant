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


def _scrub_page(page, scrub, program="News at Ten"):
    # As served behind an HTTPS reverse proxy.
    page.set_extra_http_headers({"X-Forwarded-Proto": "https"})
    page.route("**/api/tv/live/**", lambda r: r.fulfill(json={"ok": True}))
    page.route("**/api/tv/recordings/77/now**", lambda r: r.fulfill(json={
        "ok": True, "scrub": scrub,
        "program": {"title": program, "subtitle": "", "summary": "",
                    "channel": {"number": "4.1", "name": "KQBB", "logo": ""}}}))
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(LIVE)}, 'live')")
    page.wait_for_selector(".tvplayer:not([hidden])")


GUIDE_SCRUB = {"fallback": False, "title": "News at Ten", "begins_at": 1800000000,
               "ends_at": 1800001800, "duration": 1800, "position": 540,
               "player_offset": 480, "started_at": 1799999520,
               "captured": [[480, 520], [540, 600]],
               "player_captured": [[0, 40], [40, 100]], "live_edge": 600}


def test_the_live_bar_spans_the_program_and_only_captured_time_is_blue(page):
    _scrub_page(page, GUIDE_SCRUB)
    page.wait_for_selector("#tvscrub:not([hidden])")
    held = page.locator("#tvscrubtrack .tvscrubheld")
    assert held.count() == 2
    box = page.locator("#tvscrubtrack").bounding_box()
    first = held.nth(0).bounding_box()
    assert abs((first["x"] - box["x"]) / box["width"] - 480 / 1800) < 0.02
    assert abs(first["width"] / box["width"] - 40 / 1800) < 0.02
    # The player sits at 0, which is 480 seconds into the program.
    head = page.locator("#tvscrubtrack .tvscrubhead").bounding_box()
    assert abs((head["x"] + head["width"] / 2 - box["x"]) / box["width"] - 480 / 1800) < 0.02
    assert page.locator("#tvscrubl").inner_text() != ""
    assert page.locator("#tvscrub").get_attribute("data-fallback") == "0"
    # The video's own controls stay.
    assert page.evaluate("document.getElementById('tvvideo').controls") is True


def test_a_click_outside_the_captured_time_goes_to_its_nearest_edge(page):
    _scrub_page(page, GUIDE_SCRUB)
    page.wait_for_selector("#tvscrub:not([hidden])")
    box = page.locator("#tvscrubtrack").bounding_box()
    page.mouse.click(box["x"] + box["width"] * 0.9, box["y"] + box["height"] / 2)
    # 90% of the program is past what was captured: the end of the last slice.
    assert page.evaluate("document.getElementById('tvvideo').currentTime") == 100


def test_the_live_bar_with_no_guide_data_counts_the_time_on_the_channel(page):
    fb = dict(GUIDE_SCRUB, fallback=True, begins_at=1799999520, ends_at=1799999640,
              duration=120, player_offset=0, captured=[[0, 120]], live_edge=120)
    _scrub_page(page, fb)
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert page.locator("#tvscrub").get_attribute("data-fallback") == "1"
    assert page.locator("#tvscrubl").inner_text() == "0:00"
    assert page.locator("#tvscrubr").inner_text() == "2:00"


def test_a_live_tune_that_joined_a_recording_gets_the_bar_and_a_click_inside_a_hole_snaps(page):
    asked = []
    page.route("**/api/tv/live/**", lambda r: r.fulfill(json={"ok": True}))

    def now(route):
        asked.append(route.request.url)
        route.fulfill(json={"ok": True, "scrub": GUIDE_SCRUB, "program": {
            "title": "News", "subtitle": "", "summary": "",
            "channel": {"number": "4.1", "name": "KQBB", "logo": ""}}})

    page.route("**/api/tv/recordings/77/now**", now)
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(dict(LIVE, kind='recording'))}, 'live')")
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert any("live=1" in u for u in asked)
    # 530 of 1800 seconds is the hole between the two slices: nearest edge.
    box = page.locator("#tvscrubtrack").bounding_box()
    page.mouse.click(box["x"] + box["width"] * 531 / 1800, box["y"] + box["height"] / 2)
    t = page.evaluate("document.getElementById('tvvideo').currentTime")
    assert t in (40, 40.0) or 39 <= t <= 41


def test_a_playhead_before_the_program_started_asks_for_the_program_again(page):
    asked = []
    # Nothing captured and player time 0 is 100 seconds before the program.
    early = dict(GUIDE_SCRUB, captured=[], player_captured=[], player_offset=-100)

    def now(route):
        asked.append(1)
        route.fulfill(json={"ok": True, "scrub": early, "program": {
            "title": "News", "subtitle": "", "summary": "",
            "channel": {"number": "4.1", "name": "KQBB", "logo": ""}}})

    page.route("**/api/tv/live/**", lambda r: r.fulfill(json={"ok": True}))
    page.route("**/api/tv/recordings/77/now**", now)
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(LIVE)}, 'live')")
    page.wait_for_selector("#tvscrub:not([hidden])")
    n = len(asked)
    page.wait_for_timeout(3300)          # the re-ask is spaced 3 seconds apart
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    page.wait_for_function("n => window.__x || true", arg=n)
    page.wait_for_timeout(500)
    assert len(asked) > n
