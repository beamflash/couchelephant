"""Schedules Direct, clicked through against the fake: first-run steps, then
removing it in Settings through the red dialog. Never the real service."""
import pytest

from app import db
from app.guides import sd, sd_client
from tests import fake_sd


@pytest.fixture
def fake(monkeypatch):
    base, stop, state = fake_sd.start()
    monkeypatch.setattr(sd, "SD_BASE", base)
    sd_client.reset()
    for k in ("sd_backoff_until", "sd_stop_for", "sd_images_until", "sd_backoff_for",
              "sd_token_requests_day", "sd_last_attempt"):
        db.set_setting(k, "")
    try:
        yield state
    finally:
        stop()
        sd_client.reset()


def _bare():
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources")
        c.execute("DELETE FROM tuner_boxes")
        for t in ("airings", "programs", "channels", "guide_channels"):
            c.execute(f"DELETE FROM {t}")
        c.execute("INSERT INTO channels (vcn, title) VALUES ('5.1', 'Local')")


def _sign_in_and_pick(page):
    page.click("#sdopen")
    assert "Make an account at schedulesdirect.org" in page.locator("#sdterms").inner_text()
    page.fill("#sduser", "someone")
    page.fill("#sdpass", "hunter22pw")
    page.click("#sdsignin")
    page.wait_for_selector("#sdfind", state="visible")
    # The password box is cleared as soon as it is sent.
    assert page.input_value("#sdpass") == ""
    page.fill("#sdpostal", "66101")
    page.click("#sdsearch")
    page.wait_for_selector('#sdresults .tbox[data-id="USA-KS12345-X"]')
    page.click('#sdresults .tbox[data-id="USA-KS12345-X"] button')
    page.wait_for_selector('#sdmine .tbox[data-id="USA-KS12345-X"]')
    page.wait_for_function("document.querySelector('#sdverdict .vtext').textContent.startsWith('Added')")


def test_first_run_sd_steps_fill_the_guide(page, fake):
    _bare()
    page.goto("/")
    page.wait_for_selector("#wchoose")
    page.click("#wpick-none")
    page.click("#nstart")
    page.wait_for_selector("#nstep1", state="visible")
    page.click("#nnext1")
    page.wait_for_selector("#nstep2", state="visible")
    _sign_in_and_pick(page)
    assert "1 of 4 lineups used. 5 adds left today." in page.locator("#sdslots").inner_text()
    assert db.one("SELECT COUNT(*) n FROM programs WHERE guid LIKE 'sd:%'")["n"] > 0
    page.click("#sddone")
    page.wait_for_selector("#nstep3", state="visible")
    assert "plex" not in page.locator("#nstep2").inner_text().lower()
    assert page.csp_violations == []


def test_removing_sd_in_settings_uses_the_red_dialog(page, fake):
    _bare()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab:has-text("Playlists and guides")')
    _sign_in_and_pick(page)
    row = page.locator('#gsrclist .tbox:has-text("Schedules Direct")')
    row.wait_for()
    assert "1 of 4 lineups used" in row.inner_text()
    row.locator('button[data-act="gsrc-remove"]').click()
    page.wait_for_selector("#confirmremove")
    text = page.locator("#crtext").inner_text()
    assert "1 lineup" in text and "picture" in text
    page.click("#crgo")
    page.wait_for_selector('#gsrclist .tbox:has-text("Schedules Direct")', state="detached")
    assert db.one("SELECT COUNT(*) n FROM guide_sources WHERE kind = 'sd'")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM sd_images")["n"] == 0
    assert page.csp_violations == []


def test_a_stopped_sd_source_is_turned_back_on_with_sign_in_again(page, fake):
    _bare()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab:has-text("Playlists and guides")')
    _sign_in_and_pick(page)
    row = page.locator('#gsrclist .tbox:has-text("Schedules Direct")')
    row.wait_for()
    # A stop turns the source off and holds it for that login.
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET enabled = 0 WHERE kind = 'sd'")
    db.set_setting("sd_stop_for", "stopped")
    page.reload()
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab:has-text("Playlists and guides")')
    row = page.locator('#gsrclist .tbox:has-text("Schedules Direct")')
    row.wait_for()
    assert "off" in row.inner_text()
    row.locator("summary:has-text('Sign in again')").click()
    row.locator(".sduser2").fill("someone")
    row.locator(".sdpass2").fill("hunter22pw")
    row.locator('button[data-act="sd-resignin"]').click()
    page.wait_for_function(
        "!document.querySelector('#gsrclist .tbox.off')")
    assert db.one("SELECT enabled FROM guide_sources WHERE kind = 'sd'")["enabled"] == 1
    assert page.locator(".sdpass2").input_value() == ""
    assert page.csp_violations == []
