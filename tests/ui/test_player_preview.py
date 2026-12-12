"""The web player's bar, the same as the apps' (owner, 12-12): hovering or
dragging the bar shows the picture at that moment with its time above it,
and a recording's bar keeps the playhead where it was put too."""
import json
import os
import pathlib
import shutil
import subprocess

from tests.ui.test_player_guide import GUIDE_SCRUB, LIVE, _clock, _live_page, _media
from tests.ui.test_player_seek import _assert_stays, _head_x, _track

SHOTS = pathlib.Path(os.environ.get("CE_SHOT_DIR", "/tmp/onebar64"))
RECORDING = dict(LIVE, kind="recording", complete=True)


def _jpeg(tmp_path, n):
    out = tmp_path / f"p{n}.jpg"
    if not out.exists():
        hue = (n * 37) % 360
        subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=320x180:rate=1", "-frames:v", "1", "-vf",
                        f"hue=h={hue}", str(out)], check=True)
    return out.read_bytes()


def _previews(page, tmp_path, count=11):
    """The server's pictures: every ten seconds, `count` of them so far."""
    asked = []
    index = {"ok": True, "every": 10, "count": count, "done": True, "run": "r1",
             "width": 320, "url": "/api/tv/recordings/77/previews/{n}.jpg?r=r1"}

    def answer(route):
        url = route.request.url
        if "/previews/" in url:
            n = int(url.split("/previews/")[1].split(".jpg")[0])
            asked.append(n)
            if n >= count:
                return route.fulfill(status=404)
            return route.fulfill(body=_jpeg(tmp_path, n), content_type="image/jpeg")
        return route.fulfill(json=index)

    page.route(lambda url: "/api/tv/recordings/77/previews" in url, answer)
    return asked


def _open_recording(page, tmp_path, count=11):
    asked = _previews(page, tmp_path, count)
    _live_page(page, rec=RECORDING, at="start")
    page.wait_for_selector("#tvscrub:not([hidden])")
    _media(page, tmp_path, 100)
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    return asked


# ---------- a seek stays where it was put ----------

def test_a_click_on_a_recording_stays_where_it_was_put(page, tmp_path):
    _open_recording(page, tmp_path)
    old = _head_x(page)
    box = _track(page)
    page.mouse.click(box["x"] + box["width"] * 0.7, box["y"] + box["height"] / 2)
    _assert_stays(page, 0.7, old, "recording")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 70) < 1",
                           timeout=15000)


# ---------- the preview over the bar ----------

def _preview(page):
    return page.locator("#tvprev")


def test_hovering_the_bar_shows_the_picture_and_time_above_the_pointer(page, tmp_path):
    asked = _open_recording(page, tmp_path)
    box = _track(page)
    x, y = box["x"] + box["width"] * 0.5, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    prev = _preview(page)
    prev.wait_for(state="visible")
    assert page.locator("#tvprevt").inner_text() == "0:50"
    img = page.locator("#tvprevimg")
    img.wait_for(state="visible")
    assert "/previews/5.jpg" in img.get_attribute("src")
    page.wait_for_function("document.getElementById('tvprevimg').naturalWidth === 320")
    b = prev.bounding_box()
    # Centered over the pointer, above the bar.
    assert abs(b["x"] + b["width"] / 2 - x) <= 2
    assert b["y"] + b["height"] <= box["y"]
    # The pictures either side were fetched ahead.
    page.wait_for_timeout(300)
    assert {4, 6}.issubset(set(asked))
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / "web-preview-recording.png"))
    # Off the bar, it goes.
    page.mouse.move(x, box["y"] - 200)
    prev.wait_for(state="hidden")


def test_dragging_moves_the_playhead_and_the_preview_and_the_release_seeks(page, tmp_path):
    _open_recording(page, tmp_path)
    box = _track(page)
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + box["width"] * 0.2, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.6, y, steps=6)
    assert page.locator("#tvprevt").inner_text() == "1:00"
    assert abs(_head_x(page) - 0.6) < 0.02
    # Not sought until the release.
    assert page.evaluate("document.getElementById('tvvideo').currentTime") < 1
    page.mouse.up()
    _preview(page).wait_for(state="hidden")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 60) < 1")


def test_with_no_picture_yet_the_preview_shows_the_time_alone(page, tmp_path):
    _open_recording(page, tmp_path, count=3)
    box = _track(page)
    page.mouse.move(box["x"] + box["width"] * 0.8, box["y"] + box["height"] / 2)
    _preview(page).wait_for(state="visible")
    assert page.locator("#tvprevt").inner_text() == "1:20"
    assert not page.locator("#tvprevimg").is_visible()
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / "web-preview-no-picture.png"))


def test_live_tv_previews_the_program_time_with_the_copy_s_picture(page, tmp_path):
    _previews(page, tmp_path)
    _live_page(page)
    page.wait_for_selector("#tvscrub:not([hidden])")
    box = _track(page)
    # Program second 560 is player second 60 (the second slice starts at 40).
    page.mouse.move(box["x"] + box["width"] * 560 / 1800, box["y"] + box["height"] / 2)
    _preview(page).wait_for(state="visible")
    said = page.locator("#tvprevt").inner_text().replace(" ", " ")
    assert said == _clock(GUIDE_SCRUB["begins_at"] + 560)
    page.locator("#tvprevimg").wait_for(state="visible")
    assert "/previews/6.jpg" in page.locator("#tvprevimg").get_attribute("src")
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / "web-preview-live.png"))


def test_the_preview_never_shows_over_a_closed_player(page, tmp_path):
    _open_recording(page, tmp_path)
    box = _track(page)
    page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] / 2)
    _preview(page).wait_for(state="visible")
    page.evaluate(f"CE.Player.play({json.dumps(LIVE)}, 'live')")
    assert not _preview(page).is_visible()
