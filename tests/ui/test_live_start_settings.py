"""Settings, Recording: when live TV starts playing."""
import pytest

from app import db


@pytest.fixture
def dvr(page):
    db.set_setting("live_start_early", "1")
    db.set_setting("live_start_max_wait", "10")
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="recording"]')
    page.click('#settabs .tab:has-text("CouchElephant DVR")')
    return page


def test_the_toggle_and_the_seconds_field_show(dvr):
    assert dvr.locator("#livestartearly").is_checked()
    assert dvr.locator("#livestartwait").is_visible()
    assert dvr.locator("#livestartwait").input_value() == "10"
    text = dvr.locator("#livestartbox").text_content()
    assert "Start playback before the buffer is full" in text
    assert "Longest wait before starting anyway" in text


def test_the_field_hides_when_the_toggle_is_off(dvr):
    dvr.uncheck("#livestartearly")
    assert not dvr.locator("#livestartwait").is_visible()
    dvr.check("#livestartearly")
    assert dvr.locator("#livestartwait").is_visible()


def test_save_persists_both(dvr):
    dvr.fill("#livestartwait", "25")
    with dvr.expect_response(lambda r: r.url.endswith("/settings/recorder")
                             and r.request.method == "POST"):
        dvr.locator("#recform button").last.click()
    assert db.get_setting("live_start_early") == "1"
    assert db.get_setting("live_start_max_wait") == "25"
    dvr.uncheck("#livestartearly")
    with dvr.expect_response(lambda r: r.url.endswith("/settings/recorder")
                             and r.request.method == "POST"):
        dvr.locator("#recform button").last.click()
    assert db.get_setting("live_start_early") == "0"
    assert db.get_setting("live_start_max_wait") == "25", "kept while hidden"
