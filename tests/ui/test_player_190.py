"""Web player 1.5.90: skip buttons, controls on the picture, hide when idle,
the small player, and skipping ad breaks by itself."""
from tests.ui.test_player_guide import _at, _joined, _live_page, _media


def _ready(page, tmp_path, **kw):
    _live_page(page, scrub=None, **kw)
    _media(page, tmp_path, 100)
    page.evaluate("document.getElementById('tvvideo').currentTime = 50")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 50) < 1")


def test_skip_buttons_and_arrow_keys_step_back_5_and_forward_10(page, tmp_path):
    _ready(page, tmp_path)
    page.get_by_role("button", name="Back 5 seconds").click()
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 45) < 1")
    page.get_by_role("button", name="Forward 10 seconds").click()
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 55) < 1")
    page.locator("#tvscrubtrack").focus()
    page.keyboard.press("ArrowLeft")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 50) < 1")
    page.keyboard.press("ArrowRight")
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 60) < 1")


def test_center_controls_show_on_mouse_move_and_work(page, tmp_path):
    _ready(page, tmp_path)
    assert not page.locator("#tvmplay").is_visible()
    page.mouse.move(300, 300)
    page.mouse.move(320, 320)
    page.locator("#tvmplay").wait_for(state="visible")
    page.locator("#tvmfwd").click()
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 60) < 1")
    page.mouse.move(300, 300)
    page.mouse.move(320, 320)
    page.locator("#tvmback").click()
    page.wait_for_function("Math.abs(document.getElementById('tvvideo').currentTime - 55) < 1")
    page.mouse.move(300, 300)
    page.mouse.move(320, 320)
    page.locator("#tvmplay").click()
    page.wait_for_function("!document.getElementById('tvvideo').paused")


def test_bars_hide_when_idle_and_return_on_movement(page, tmp_path):
    _ready(page, tmp_path)
    page.evaluate("window.CE_IDLE_MS = 400")
    page.evaluate("document.getElementById('tvvideo').play()")
    page.wait_for_function("!document.getElementById('tvvideo').paused")
    page.mouse.move(300, 300)
    page.mouse.move(320, 320)
    page.wait_for_selector(".tvplayer.idle", timeout=5000)
    page.wait_for_timeout(600)
    h = page.evaluate("""() => { const r = document.getElementById('tvvideo').getBoundingClientRect();
        return [r.top, r.height, innerHeight]; }""")
    assert h[0] < 1 and abs(h[1] - h[2]) < 2, h
    assert not page.locator("#tvpmid").is_visible()
    assert page.evaluate("getComputedStyle(document.getElementById('tvplayer')).cursor") == "none"
    page.mouse.move(100, 200)
    page.mouse.move(120, 220)
    page.wait_for_selector(".tvplayer:not(.idle)")
    assert page.locator("#tvscrub").is_visible() and page.locator(".tvpbar").is_visible()
    page.wait_for_selector(".tvplayer.idle", timeout=5000)
    page.keyboard.press("Shift")
    page.wait_for_selector(".tvplayer:not(.idle)")


def test_bars_stay_while_paused_or_over_a_bar(page, tmp_path):
    _ready(page, tmp_path)
    page.evaluate("window.CE_IDLE_MS = 300")
    page.mouse.move(300, 300)
    page.mouse.move(320, 320)
    page.wait_for_timeout(1200)
    assert page.evaluate("document.getElementById('tvvideo').paused")
    assert not page.locator(".tvplayer.idle").count()
    page.evaluate("document.getElementById('tvvideo').play()")
    page.locator("#tvcmute").hover()
    page.wait_for_timeout(1200)
    assert not page.locator(".tvplayer.idle").count()


def test_small_player_shrinks_and_expands_at_the_same_place(page, tmp_path):
    _ready(page, tmp_path)
    page.evaluate("document.getElementById('tvvideo').play()")
    page.get_by_role("button", name="Small player").click()
    box = page.locator("#tvplayer").bounding_box()
    vp = page.viewport_size
    assert 350 <= box["width"] <= 420 and 200 <= box["height"] <= 240, box
    assert box["x"] + box["width"] > vp["width"] - 40 and box["y"] + box["height"] > vp["height"] - 40
    assert not page.evaluate("document.getElementById('tvvideo').paused")
    # The page under it takes a click.
    assert page.evaluate("document.elementFromPoint(40, 40).closest('#tvplayer')") is None
    at = _at(page)
    page.get_by_role("button", name="Expand the player").click()
    box = page.locator("#tvplayer").bounding_box()
    assert box["width"] >= vp["width"] - 2 and box["height"] >= vp["height"] - 2
    assert _at(page) >= at - 1 and not page.evaluate("document.getElementById('tvvideo').paused")


def test_small_player_play_pause_and_close(page, tmp_path):
    _ready(page, tmp_path)
    page.get_by_role("button", name="Small player").click()
    page.get_by_role("button", name="Play", exact=True).click()
    page.wait_for_function("!document.getElementById('tvvideo').paused")
    page.get_by_role("button", name="Pause", exact=True).click()
    page.wait_for_function("document.getElementById('tvvideo').paused")
    page.get_by_role("button", name="Close the player").click()
    assert page.locator(".tvplayer").is_hidden()
    assert not page.evaluate("document.getElementById('tvplayer').classList.contains('mini')")


def test_auto_skip_seeks_past_a_break_once_and_says_so(page, tmp_path):
    _live_page(page, scrub=None, rec=_joined())
    page.route("**/api/tv/recordings/77/breaks", lambda r: r.fulfill(json={
        "ok": True, "auto": True, "breaks": [{"start": 10, "end": 20}],
        "final": True, "growing": False}))
    page.evaluate("CE.Player.play(" + __import__("json").dumps(_joined()) + ", 'live')")
    _media(page, tmp_path, 100)
    page.wait_for_timeout(500)
    page.evaluate("document.getElementById('tvvideo').currentTime = 12")
    page.wait_for_function("document.getElementById('tvvideo').currentTime >= 19.5", timeout=8000)
    assert "Skipped an ad break" in page.locator("#tvpmsg").inner_text()
    # Seeking back on purpose is left alone for a while.
    page.evaluate("document.getElementById('tvvideo').currentTime = 12")
    page.wait_for_timeout(1500)
    assert 11 <= _at(page) < 15


def test_without_auto_the_skip_button_stays_manual(page, tmp_path):
    _live_page(page, scrub=None, rec=_joined(), breaks=[{"start": 10, "end": 20}])
    _media(page, tmp_path, 100)
    page.evaluate("document.getElementById('tvvideo').currentTime = 12")
    page.locator("#tvpskip").wait_for(state="visible", timeout=5000)
    page.wait_for_timeout(1000)
    assert 11 <= _at(page) < 15
