"""The guide over live TV: down opens it over the picture, a channel in it
changes channel, Escape closes it and leaves the channel playing."""
import datetime
import json
import shutil
import subprocess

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


# ---- Live TV: one control row of ours in place of the browser's own bar ----

GUIDE_SCRUB = {"fallback": False, "title": "News at Ten", "begins_at": 1800000000,
               "ends_at": 1800001800, "duration": 1800, "position": 540,
               "player_offset": 480, "started_at": 1799999520,
               "captured": [[480, 520], [540, 600]],
               "player_captured": [[0, 40], [40, 100]], "live_edge": 600}
CHANNEL = {"number": "4.1", "name": "KQBB", "logo": ""}


def _program(title="News at Ten"):
    return {"title": title, "subtitle": "", "summary": "", "channel": CHANNEL}


def _webm(seconds, tmp):
    # To a file, not a pipe: only a file's header carries the duration.
    out = tmp / "test-video.webm"
    subprocess.run(
        [shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi",
         "-i", f"color=c=black:s=64x64:r=10:d={seconds}",
         "-c:v", "libvpx", str(out)], check=True)
    return out.read_bytes()


def _media(page, tmp_path, seconds=100):
    """A real, seekable video in the player (headless Chromium has no H.264)."""
    data = _webm(seconds, tmp_path)

    def serve(route):
        # With byte ranges the browser knows the whole file can be seeked.
        asked = route.request.headers.get("range")
        if not asked:
            return route.fulfill(body=data, content_type="video/webm",
                                 headers={"Accept-Ranges": "bytes"})
        first, _, last = asked.split("=", 1)[1].partition("-")
        a, b = int(first), int(last) if last else len(data) - 1
        route.fulfill(status=206, body=data[a:b + 1], content_type="video/webm", headers={
            "Accept-Ranges": "bytes", "Content-Range": f"bytes {a}-{b}/{len(data)}"})

    page.route("**/test-video.webm", serve)
    page.evaluate("() => { const v = document.getElementById('tvvideo');"
                  " v.muted = true; v.src = '/test-video.webm'; v.load(); }")
    page.wait_for_function("document.getElementById('tvvideo').readyState >= 2", timeout=15000)
    page.evaluate("() => { const v = document.getElementById('tvvideo'); v.pause(); v.currentTime = 0; }")


def _at(page):
    return page.evaluate("document.getElementById('tvvideo').currentTime")


def _live_page(page, scrub=GUIDE_SCRUB, rec=LIVE, at="live", answer=None, breaks=None):
    """The player opened as served behind an HTTPS reverse proxy."""
    page.set_extra_http_headers({"X-Forwarded-Proto": "https"})
    page.route("**/api/tv/live/**", lambda r: r.fulfill(json={"ok": True}))
    if breaks is not None:
        page.route("**/api/tv/recordings/77/breaks", lambda r: r.fulfill(
            json={"ok": True, "breaks": breaks, "final": True, "growing": False}))
    if answer is None:
        body = {"ok": True, "program": _program()}
        if scrub is not None:
            body["scrub"] = scrub
        page.route("**/api/tv/recordings/77/now**", lambda r: r.fulfill(json=body))
    else:
        page.route("**/api/tv/recordings/77/now**", answer)
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(rec)}, {json.dumps(at)})")
    page.wait_for_selector(".tvplayer:not([hidden])")
    return page


def _joined(**kw):
    return dict(LIVE, kind="recording", **kw)


def _clock(epoch):
    t = datetime.datetime.fromtimestamp(epoch, datetime.UTC)
    return t.strftime("%I:%M %p").lstrip("0")


def _valuetext(page):
    return page.locator("#tvscrubtrack").get_attribute("aria-valuetext").replace("\u202f", " ")


def test_live_tv_shows_one_bar_ours_and_no_native_controls(page):
    _live_page(page)
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert page.evaluate("document.getElementById('tvvideo').controls") is False
    assert page.locator(".tvplayer [role=slider]:visible").count() == 1
    assert page.locator("#tvscrub").count() == 1
    assert page.locator("#tvscrubtrack").get_attribute("aria-label") == "Program bar"


def test_a_recording_has_our_row_too_with_its_length(page, tmp_path):
    """Every player the same (owner, 12-12): a recording has our one row, not
    the browser's, so it gets the same bar and the preview over it."""
    _live_page(page, rec=dict(LIVE, kind="recording", complete=True), at="start")
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert page.evaluate("document.getElementById('tvvideo').controls") is False
    assert page.locator(".tvplayer [role=slider]:visible").count() == 1
    assert page.evaluate("document.getElementById('tvccbox').parentNode.id") == "tvcslot"
    _media(page, tmp_path, 100)
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    assert page.locator("#tvscrubl").inner_text() == "0:00"
    assert page.locator("#tvscrubr").inner_text() == "1:40"
    assert _valuetext(page) == "0:00 of 1:40"


def test_a_plex_recording_in_progress_is_a_recording_not_live(page):
    asked = []

    def now(route):
        asked.append(route.request.url)
        route.fulfill(json={"ok": True, "program": _program()})

    _live_page(page, rec=_joined(recorded_by="plex"), answer=now)
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert page.locator("#tvplive").is_visible()
    assert asked and not any("live=1" in u for u in asked)


def test_one_row_after_live_when_a_recording_opens(page):
    _live_page(page)
    page.wait_for_selector("#tvscrub:not([hidden])")
    page.evaluate(f"CE.Player.play({json.dumps(dict(LIVE, kind='recording', complete=True))}, 'start')")
    assert page.evaluate("document.getElementById('tvvideo').controls") is False
    assert page.locator("#tvscrub:visible").count() == 1


def test_the_live_bar_spans_the_program_and_only_captured_time_is_blue(page):
    _live_page(page)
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


def test_the_bar_reads_clock_time_and_minutes_recorded(page):
    _live_page(page)
    page.wait_for_selector("#tvscrub:not([hidden])")
    bar = page.locator("#tvscrubtrack")
    assert bar.get_attribute("aria-valuemin") == "0"
    assert bar.get_attribute("aria-valuemax") == "1800"
    assert bar.get_attribute("aria-valuenow") == "480"
    # 40 + 60 recorded seconds is one whole minute; the playhead is 480 s in.
    assert _valuetext(page) == f"{_clock(1800000480)}, 1 minute recorded"


def test_a_click_outside_the_captured_time_goes_to_its_nearest_edge(page):
    _live_page(page)
    page.wait_for_selector("#tvscrub:not([hidden])")
    box = page.locator("#tvscrubtrack").bounding_box()
    page.mouse.click(box["x"] + box["width"] * 0.9, box["y"] + box["height"] / 2)
    # 90% of the program is past what was captured: the end of the last slice.
    assert _at(page) == 100


def test_a_click_in_a_hole_goes_to_the_nearest_recorded_edge(page):
    _live_page(page, rec=_joined())
    page.wait_for_selector("#tvscrub:not([hidden])")
    box = page.locator("#tvscrubtrack").bounding_box()
    # 531 of 1800 seconds is the hole between the two slices.
    page.mouse.click(box["x"] + box["width"] * 531 / 1800, box["y"] + box["height"] / 2)
    assert 39 <= _at(page) <= 41


def test_a_live_tune_that_joined_a_recording_asks_for_the_live_bar(page):
    asked = []

    def now(route):
        asked.append(route.request.url)
        route.fulfill(json={"ok": True, "scrub": GUIDE_SCRUB, "program": _program()})

    _live_page(page, rec=_joined(), answer=now)
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert any("live=1" in u for u in asked)


def test_the_live_bar_with_no_guide_data_counts_the_time_on_the_channel(page):
    fb = dict(GUIDE_SCRUB, fallback=True, begins_at=1799999520, ends_at=1799999640,
              duration=120, player_offset=0, captured=[[0, 120]], live_edge=120)
    _live_page(page, scrub=fb)
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert page.locator("#tvscrub").get_attribute("data-fallback") == "1"
    assert page.locator("#tvscrubl").inner_text() == "0:00"
    assert page.locator("#tvscrubr").inner_text() == "2:00"
    assert page.locator(".tvplayer [role=slider]:visible").count() == 1


def test_with_no_scrub_in_the_answer_the_bar_spans_what_can_be_seeked(page, tmp_path):
    _live_page(page, scrub=None)
    _media(page, tmp_path, 30)
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    bar = page.locator("#tvscrubtrack")
    assert bar.get_attribute("aria-valuemin") == "0"
    assert 29 <= int(bar.get_attribute("aria-valuemax")) <= 30
    assert page.locator("#tvscrubl").inner_text() == ""
    assert page.locator(".tvplayer [role=slider]:visible").count() == 1
    box = bar.bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    assert 13 <= _at(page) <= 17


def test_the_program_changes_and_the_bar_moves_on_in_the_same_session(page):
    asked = []
    # The playhead is past the end of the first program, so the next is asked.
    old = dict(GUIDE_SCRUB, player_offset=2000)
    new = dict(GUIDE_SCRUB, title="Late Show", begins_at=1800001800, ends_at=1800003600,
               player_offset=-200, captured=[[0, 400]], player_captured=[[200, 600]])

    def now(route):
        asked.append(1)
        route.fulfill(json={"ok": True, "scrub": old if len(asked) == 1 else new,
                            "program": _program("News at Ten" if len(asked) == 1 else "Late Show")})

    _live_page(page, answer=now)
    page.wait_for_selector("#tvscrub:not([hidden])")
    first = page.locator("#tvscrubl").inner_text()
    page.wait_for_timeout(3300)          # the re-ask is spaced 3 seconds apart
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    page.wait_for_function("document.getElementById('tvpt').textContent === 'Late Show'")
    assert page.locator("#tvscrubl").inner_text() != first
    assert page.locator("#tvscrubtrack .tvscrubheld").count() == 1
    assert page.locator(".tvplayer [role=slider]:visible").count() == 1
    # Same session: nothing was stopped or tuned again.
    assert page.locator(".tvplayer").is_visible()


def test_a_playhead_before_the_program_started_asks_for_the_program_again(page):
    asked = []
    # Nothing captured and player time 0 is 100 seconds before the program.
    early = dict(GUIDE_SCRUB, captured=[], player_captured=[], player_offset=-100)

    def now(route):
        asked.append(1)
        route.fulfill(json={"ok": True, "scrub": early, "program": _program()})

    _live_page(page, answer=now)
    page.wait_for_selector("#tvscrub:not([hidden])")
    n = len(asked)
    page.wait_for_timeout(3300)
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    page.wait_for_timeout(500)
    assert len(asked) > n


def test_play_pause_by_button_and_by_space_and_k(page, tmp_path):
    _live_page(page)
    _media(page, tmp_path, 30)
    play = page.get_by_role("button", name="Play", exact=True)
    play.click()
    page.wait_for_function("!document.getElementById('tvvideo').paused")
    assert page.locator("#tvcplay").get_attribute("aria-label") == "Pause"
    page.get_by_role("button", name="Pause", exact=True).click()
    page.wait_for_function("document.getElementById('tvvideo').paused")
    page.locator("#tvscrubtrack").focus()
    page.keyboard.press("Space")
    page.wait_for_function("!document.getElementById('tvvideo').paused")
    page.keyboard.press("k")
    page.wait_for_function("document.getElementById('tvvideo').paused")
    page.locator("body").press("k")
    page.wait_for_function("!document.getElementById('tvvideo').paused")


def test_mute_volume_and_m(page, tmp_path):
    _live_page(page)
    _media(page, tmp_path, 30)
    page.evaluate("() => { const v = document.getElementById('tvvideo'); v.muted = false; v.volume = 1; }")
    mute = page.get_by_role("button", name="Mute")
    mute.click()
    assert page.evaluate("document.getElementById('tvvideo').muted") is True
    assert mute.get_attribute("aria-pressed") == "true"
    page.keyboard.press("m")
    assert page.evaluate("document.getElementById('tvvideo').muted") is False
    assert mute.get_attribute("aria-pressed") == "false"
    page.get_by_role("slider", name="Volume").fill("0.4")
    assert abs(page.evaluate("document.getElementById('tvvideo').volume") - 0.4) < 0.01
    # Keys on the volume slider are the slider's own, not a seek.
    page.get_by_role("slider", name="Volume").focus()
    before = _at(page)
    page.keyboard.press("ArrowLeft")
    assert _at(page) == before


def test_full_screen_by_button_and_f_keeps_the_row_inside(page):
    _live_page(page)
    page.get_by_role("button", name="Full screen").click()
    page.wait_for_function("document.fullscreenElement && document.fullscreenElement.id === 'tvplayer'")
    assert page.evaluate("document.fullscreenElement.contains(document.getElementById('tvscrub'))")
    assert page.locator("#tvscrub").is_visible()
    # The header comes too: Live and From the start can be clicked in full screen.
    assert page.evaluate("document.fullscreenElement.contains(document.getElementById('tvplive'))")
    live = page.get_by_role("button", name="Live", exact=True)
    assert live.is_visible()
    live.click()
    assert page.evaluate("!!document.fullscreenElement"), "a click on Live stays in full screen"
    assert page.locator("#tvcfull").get_attribute("aria-pressed") == "true"
    page.keyboard.press("f")
    page.wait_for_function("!document.fullscreenElement")
    page.keyboard.press("f")
    page.wait_for_function("!!document.fullscreenElement")
    page.get_by_role("button", name="Close the player").evaluate("b => b.click()")
    page.wait_for_function("!document.fullscreenElement")


def _captions(page):
    page.evaluate("() => document.getElementById('tvvideo').addTextTrack('captions', 'CC1', 'en')")
    page.locator("#tvpcc").wait_for(state="visible", timeout=5000)


def _cc_on(page):
    """Captions are on: the button is lit and the track is showing."""
    return page.evaluate("""() => { const v = document.getElementById('tvvideo');
        const t = Array.from(v.textTracks).filter(t => t.kind === 'captions').pop();
        return document.getElementById('tvpcc').classList.contains('ccon') && t.mode === 'showing'; }""")


def test_captions_button_and_c_live_in_the_row(page):
    _live_page(page)
    _captions(page)
    assert page.evaluate("document.getElementById('tvccbox').parentNode.parentNode.id") == "tvscrub"
    assert not _cc_on(page)
    page.get_by_role("button", name="Captions").click()
    page.get_by_role("menuitemradio", name="CC", exact=True).click()
    assert _cc_on(page)
    assert page.locator("#tvccmenu").is_hidden(), "a pick closes the menu"
    page.keyboard.press("c")
    assert not _cc_on(page)


TWO_TRACKS = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="English",LANGUAGE="en",DEFAULT=YES,AUTOSELECT=YES,URI="en.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="Spanish",LANGUAGE="es",AUTOSELECT=YES,URI="es.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=800000,AUDIO="a"
video.m3u8
"""
EMPTY = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-ENDLIST\n"


def _two_track_page(page):
    page.route("**/nowhere/*.m3u8", lambda r: r.fulfill(
        body=EMPTY, content_type="application/vnd.apple.mpegurl"))
    page.route("**/nowhere/master.m3u8", lambda r: r.fulfill(
        body=TWO_TRACKS, content_type="application/vnd.apple.mpegurl"))
    _live_page(page, rec=dict(LIVE, playlist="/nowhere/master.m3u8"))
    page.locator("#tvcaudio").wait_for(state="visible", timeout=10000)


def test_the_audio_menu_shows_with_two_tracks_and_picks_one(page):
    _two_track_page(page)
    audio = page.get_by_role("button", name="Audio")
    assert audio.get_attribute("aria-expanded") == "false"
    audio.click()
    assert audio.get_attribute("aria-expanded") == "true"
    items = page.get_by_role("menuitemradio")
    assert items.count() == 2
    assert items.nth(0).inner_text() == "English"
    items.nth(1).click()
    page.wait_for_function("document.querySelectorAll('#tvcmenu [aria-checked=true]')[0].textContent === 'Spanish'")
    assert not page.locator("#tvcmenu").is_visible()
    # Escape closes only the menu, not the player.
    audio.click()
    page.keyboard.press("Escape")
    assert not page.locator("#tvcmenu").is_visible()
    assert page.locator(".tvplayer").is_visible()


def test_a_click_outside_the_audio_menu_closes_it(page):
    _two_track_page(page)
    audio = page.get_by_role("button", name="Audio")
    audio.click()
    assert page.locator("#tvcmenu").is_visible()
    page.locator("#tvpt").click()
    assert not page.locator("#tvcmenu").is_visible()
    assert audio.get_attribute("aria-expanded") == "false"
    assert page.locator(".tvplayer").is_visible()


def test_a_late_answer_does_not_put_the_older_program_back(page):
    held = []

    def now(route):
        # The first ask is held back and answered after the second.
        if not held:
            held.append(route)
        else:
            route.fulfill(json={"ok": True, "program": _program("Newer Show"), "scrub": GUIDE_SCRUB})
    _live_page(page, answer=now)
    page.get_by_role("button", name="About this program").click()
    page.wait_for_function("document.getElementById('tvpt').textContent === 'Newer Show'")
    held[0].fulfill(json={"ok": True, "program": _program("Older Show"), "scrub": GUIDE_SCRUB})
    page.wait_for_timeout(500)
    assert page.locator("#tvpt").text_content() == "Newer Show"


def test_the_audio_button_is_hidden_with_one_track(page):
    _live_page(page)
    assert not page.locator("#tvcaudio").is_visible()


def test_arrows_step_back_5_forward_10_home_and_end(page, tmp_path):
    _live_page(page)
    _media(page, tmp_path, 100)
    page.wait_for_selector("#tvscrub:not([hidden])")
    page.evaluate("document.getElementById('tvvideo').currentTime = 20")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 20) < 1")
    page.locator("#tvscrubtrack").focus()
    page.keyboard.press("ArrowRight")
    assert 29 <= _at(page) <= 31
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    assert 19 <= _at(page) <= 21
    page.keyboard.press("End")
    live_edge = page.evaluate("(() => { const v = document.getElementById('tvvideo');"
                              " return v.seekable.end(v.seekable.length - 1) - 8; })()")
    assert abs(_at(page) - live_edge) < 1.5
    # Home is the first recorded second: player time 0, 480 s into the program.
    page.keyboard.press("Home")
    assert _at(page) == 0
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    assert page.locator("#tvscrubtrack").get_attribute("aria-valuenow") == "480"


def test_keys_are_left_alone_while_typing(page, tmp_path):
    _live_page(page)
    _media(page, tmp_path, 30)
    page.evaluate("() => { const i = document.createElement('input'); i.id = 'typed';"
                  " document.body.appendChild(i); i.focus(); }")
    page.keyboard.type("kmfc ")
    assert page.evaluate("document.getElementById('tvvideo').paused") is True
    assert page.evaluate("document.getElementById('tvvideo').muted") is True
    assert not page.evaluate("!!document.fullscreenElement")


def test_tab_reaches_every_control_in_order_with_a_visible_focus_ring(page):
    _two_track_page(page)
    _captions(page)
    page.locator("#tvcplay").focus()
    order = ["tvcplay", "tvcback", "tvcfwd", "tvscrubtrack", "tvcmute", "tvcvol", "tvpcc", "tvcaudio", "tvcfull"]
    seen = []
    for _ in order:
        seen.append(page.evaluate("document.activeElement.id"))
        ring = page.evaluate("""() => { const s = getComputedStyle(document.activeElement);
            return [s.outlineStyle, parseFloat(s.outlineWidth)]; }""")
        assert ring[0] != "none" and ring[1] >= 2, (seen[-1], ring)
        page.keyboard.press("Tab")
    assert seen == order


def test_from_the_start_live_and_skip_ad_still_work_on_live(page, tmp_path):
    _live_page(page, rec=_joined(), breaks=[{"start": 10, "end": 20}])
    _media(page, tmp_path, 100)
    page.evaluate("document.getElementById('tvvideo').currentTime = 12")
    page.locator("#tvpskip").wait_for(state="visible", timeout=5000)
    page.locator("#tvpskip").click()
    assert 19 <= _at(page) <= 21
    page.locator("#tvpstart").click()
    assert _at(page) < 1
    page.locator("#tvplive").click()
    assert _at(page) > 50
    assert page.evaluate("document.getElementById('tvvideo').controls") is False
    assert page.locator(".tvplayer [role=slider]:visible").count() == 1


def test_the_row_stays_under_the_picture_when_the_guide_is_open(live):
    live.wait_for_selector("#tvscrub:not([hidden])")
    live.keyboard.press("ArrowDown")
    assert live.locator("#tvpguidebox").is_visible()
    assert live.locator("#tvscrub").is_visible()
    live.keyboard.press("ArrowUp")


def test_live_then_a_recording_then_live_again_restores_the_right_controls(page):
    _live_page(page)
    page.wait_for_selector("#tvscrub:not([hidden])")

    def state():
        return page.evaluate("""() => [document.getElementById('tvvideo').controls,
            document.getElementById('tvscrub').offsetParent !== null,
            document.getElementById('tvccbox').parentNode.className]""")

    assert state()[:2] == [False, True]
    assert page.locator(".tvplayer [role=slider]:visible").count() == 1
    page.evaluate(f"CE.Player.play({json.dumps(dict(LIVE, kind='recording', complete=True))}, 'start')")
    assert state() == [False, True, ""]
    assert page.locator("#tvscrubtrack:visible").count() == 1
    page.evaluate(f"CE.Player.play({json.dumps(LIVE)}, 'live')")
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert state()[:2] == [False, True]
    assert page.locator("#tvscrubtrack:visible").count() == 1


def test_unmuting_from_volume_zero_restores_a_usable_volume(page, tmp_path):
    _live_page(page)
    _media(page, tmp_path, 30)
    page.evaluate("() => { const v = document.getElementById('tvvideo'); v.muted = false; v.volume = 0.6; }")
    page.get_by_role("slider", name="Volume").fill("0.6")
    page.get_by_role("slider", name="Volume").fill("0")
    assert page.evaluate("document.getElementById('tvvideo').muted") is True
    page.get_by_role("button", name="Mute").click()
    assert page.evaluate("document.getElementById('tvvideo').muted") is False
    assert page.evaluate("document.getElementById('tvvideo').volume") > 0.5


def test_the_guide_opens_inside_full_screen_and_can_be_seen(page):
    _live_page(page)
    page.get_by_role("button", name="Full screen").click()
    page.wait_for_function("!!document.fullscreenElement")
    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.fullscreenElement.contains(document.getElementById('tvpguidebox'))")
    assert page.locator("#tvpguidebox").is_visible()
    box = page.locator("#tvpguidebox").bounding_box()
    assert box["height"] > 100 and box["y"] >= 0
    page.keyboard.press("ArrowUp")
    page.keyboard.press("f")
