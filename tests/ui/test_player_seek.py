"""The web player's bar keeps the playhead where it was put after a click,
until the video is there, never back at the old place first (owner, 12-12,
the same fix as the apps')."""
from tests.ui.test_player_guide import _live_page, _media


def _track(page):
    return page.locator("#tvscrubtrack").bounding_box()


def _head_x(page):
    """The playhead's place along the track, 0 to 1."""
    box, head = _track(page), page.locator("#tvscrubtrack .tvscrubhead").bounding_box()
    return (head["x"] + head["width"] / 2 - box["x"]) / box["width"]


def _assert_stays(page, put, old, what):
    """Read the playhead many times while the seek lands: it never goes
    back toward where it was."""
    seen = []
    for _ in range(20):
        seen.append(round(_head_x(page), 3))
        page.wait_for_timeout(60)
    way = 1 if old > put else -1
    back = [x for x in seen if (x - put) * way > abs(old - put) / 2]
    assert not back, f"{what}: the playhead went back toward {old:.2f} after the click at {put:.2f}: {seen}"


def test_a_click_on_live_tv_stays_where_it_was_put(page, tmp_path):
    _live_page(page)
    page.wait_for_selector("#tvscrub:not([hidden])")
    _media(page, tmp_path, 100)
    page.evaluate("() => { const v = document.getElementById('tvvideo'); v.currentTime = 90; }")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 90) < 1")
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
    old = _head_x(page)
    box = _track(page)
    # 500 of 1800 program seconds: inside the first held slice (480 to 520).
    page.mouse.click(box["x"] + box["width"] * 500 / 1800, box["y"] + box["height"] / 2)
    _assert_stays(page, 500 / 1800, old, "live")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 20) < 1",
                           timeout=15000)
