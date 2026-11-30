"""Deleting a recording from the web asks twice: a red step that says what goes."""
import time

from app import recorder
from tests.test_recorder import _airing


def _one(n="del"):
    now = int(time.time())
    rec_id = recorder.book(_airing(f"ui-{n}", f"g-ui-{n}", "5.1", now - 7200))
    recorder._set(rec_id, state="finished", ended_at=now - 3600)
    return rec_id


def _open(page):
    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    page.wait_for_selector("[data-del]")


def _there(rec_id):
    return recorder.get(rec_id) is not None


def test_the_first_press_arms_the_red_step_and_keep_it_cancels(page):
    rec_id = _one()
    _open(page)
    page.click("[data-del]")
    sure = page.locator("[data-del].sure")
    sure.wait_for()
    assert "recording and its file" in sure.inner_text()
    assert page.evaluate("document.activeElement.classList.contains('sure')")
    assert _there(rec_id)
    page.click("[data-undo]")
    assert page.locator("[data-del].sure").count() == 0
    assert page.evaluate("document.activeElement.hasAttribute('data-del')")
    assert _there(rec_id)


def test_escape_cancels_and_focus_returns_to_delete(page):
    rec_id = _one("esc")
    _open(page)
    page.click("[data-del]")
    page.locator("[data-del].sure").wait_for()
    page.keyboard.press("Escape")
    assert page.locator("[data-del].sure").count() == 0
    assert page.evaluate("document.activeElement.hasAttribute('data-del')")
    assert _there(rec_id)


def test_the_second_press_on_the_red_button_deletes(page):
    rec_id = _one("go")
    _open(page)
    page.click("[data-del]")
    page.click("[data-del].sure")
    deadline = time.time() + 10
    while time.time() < deadline and _there(rec_id):
        time.sleep(0.1)
    assert not _there(rec_id)
    assert page.csp_violations == []
