"""One bar on live TV, in every player state: each test reaches the state by
clicking or pressing, counts the bars in the page (exactly one program
[role=slider], video.controls false), and saves a screenshot to look at.
Recordings keep the native controls and show no program bar."""
import os
import pathlib

import pytest

from tests.ui.test_player_guide import (
    GUIDE_SCRUB,
    LIVE,
    _captions,
    _joined,
    _live_page,
    _media,
    _program,
)

SHOTS = pathlib.Path(os.environ.get("CE_SHOT_DIR", "/tmp/onebar64"))


def _one_bar(page, name):
    page.wait_for_selector("#tvscrub:not([hidden])")
    assert page.evaluate("document.getElementById('tvvideo').controls") is False
    assert page.locator(".tvplayer [role=slider][aria-label='Program bar']:visible").count() == 1
    assert page.locator("#tvscrub:visible").count() == 1
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"web-{name}.png"))


def test_live_mid_program(page):
    _one_bar(_live_page(page), "live-mid")


def test_live_paused(page, tmp_path):
    _live_page(page)
    _media(page, tmp_path, 100)
    page.evaluate("document.getElementById('tvvideo').play()")
    page.get_by_role("button", name="Pause").click()
    page.wait_for_function("document.getElementById('tvvideo').paused")
    _one_bar(page, "live-paused")


def test_live_after_the_program_changed(page):
    asked = []
    old = dict(GUIDE_SCRUB, player_offset=2000)
    new = dict(GUIDE_SCRUB, title="Late Show", begins_at=1800001800, ends_at=1800003600,
               player_offset=-200, captured=[[0, 400]], player_captured=[[200, 600]])

    def now(route):
        asked.append(1)
        route.fulfill(json={"ok": True, "scrub": old if len(asked) == 1 else new,
                            "program": _program("News at Ten" if len(asked) == 1 else "Late Show")})

    _live_page(page, answer=now)
    page.wait_for_selector("#tvscrub:not([hidden])")
    page.wait_for_timeout(3300)
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    page.wait_for_function("document.getElementById('tvpt').textContent === 'Late Show'")
    _one_bar(page, "live-program-changed")


def test_live_with_no_guide_data(page):
    fb = dict(GUIDE_SCRUB, fallback=True, begins_at=1799999520, ends_at=1799999640,
              duration=120, player_offset=0, captured=[[0, 120]], live_edge=120)
    _one_bar(_live_page(page, scrub=fb), "live-no-guide")


def test_live_joined_recording(page):
    _one_bar(_live_page(page, rec=_joined()), "live-joined")


def test_live_with_captions_on(page):
    _live_page(page)
    _captions(page)
    page.get_by_role("button", name="Captions").click()
    assert page.get_by_role("button", name="Captions").get_attribute("aria-pressed") == "true"
    _one_bar(page, "live-captions")


def test_live_with_skip_ad_showing(page, tmp_path):
    _live_page(page, rec=_joined(), breaks=[{"start": 10, "end": 20}])
    _media(page, tmp_path, 100)
    page.evaluate("document.getElementById('tvvideo').currentTime = 12")
    page.locator("#tvpskip").wait_for(state="visible", timeout=5000)
    _one_bar(page, "live-skip-ad")


def test_live_with_the_audio_menu_open(page):
    from tests.ui.test_player_guide import _two_track_page
    _two_track_page(page)
    page.get_by_role("button", name="Audio").click()
    assert page.locator("#tvcmenu").is_visible()
    _one_bar(page, "live-audio-menu")


def test_live_full_screen(page):
    _live_page(page)
    page.get_by_role("button", name="Full screen").click()
    page.wait_for_function("!!document.fullscreenElement")
    _one_bar(page, "live-fullscreen")
    page.keyboard.press("f")


@pytest.mark.parametrize("complete", [True])
def test_a_recording_keeps_the_native_controls_and_no_program_bar(page, complete):
    _live_page(page, rec=dict(LIVE, kind="recording", complete=complete), at="start")
    assert page.evaluate("document.getElementById('tvvideo').controls") is True
    assert page.locator(".tvplayer [role=slider]:visible").count() == 0
    assert not page.locator("#tvscrub").is_visible()
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / "web-recording.png"))
