"""Settings, Recording, CouchElephant DVR: Also send recordings to Plex, in a
house with no Plex, clicked through in the browser."""
import os

import pytest

from app import db, guides, handover, plextv
from tests import fake_plextv as fake


@pytest.fixture
def standalone(page, tuner):
    """A house set up with no Plex, on the DVR tab."""
    guides.forget_plex()
    db.set_setting("recorder_default", "couchelephant")
    for k in ("recorder_shows_folder", "recorder_shows_section",
              "recorder_movies_folder", "recorder_movies_section"):
        db.set_setting(k, "")
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources WHERE kind = 'plex'")
    for sub in ("tv", "films"):
        os.makedirs(os.path.join(handover.LIB_DIR, sub), exist_ok=True)
    _open_dvr(page)
    return page


def _open_dvr(page):
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="recording"]')
    # With no Plex the DVR is the only Recording tab, so there is no tab strip.
    if page.locator('#settabs .tab[data-tab="recorder"]').count():
        page.click('#settabs .tab[data-tab="recorder"]')
    page.wait_for_selector("#plexlib", state="visible")


def _no_plex_house_left():
    assert guides.plex_role() == "library"
    assert not guides.plex_set_up()
    assert not db.query("SELECT 1 FROM guide_sources WHERE kind = 'plex'")


def test_it_is_off_until_you_turn_it_on(standalone):
    page = standalone
    assert not page.locator("#plexlibon").is_checked()
    assert not page.locator("#plexlibbox").is_visible()
    assert page.locator("#recdef").count() == 0
    page.click("#plexlibon")
    assert page.locator("#plexliburl").is_visible()
    page.click("#plexlibon")
    assert not page.locator("#plexlibbox").is_visible()
    assert guides.plex_role() == ""


def test_turning_it_on_then_picking_folders(standalone, plex_url):
    page = standalone
    page.click("#plexlibon")
    page.fill("#plexliburl", plex_url)
    page.fill("#plexlibtoken", "test-token")
    page.click("#plexlibsave")
    # Saved, and the page comes back on this tab with the folders to pick.
    page.wait_for_selector("#plexlibon-say", timeout=20000)
    assert page.locator('section[data-tab="recorder"]').is_visible()
    assert page.locator("#plexlibon").is_checked()
    _no_plex_house_left()
    assert page.locator("#recdef").count() == 0
    page.wait_for_function("() => document.querySelectorAll('#recss option').length > 1"
                           " && document.querySelectorAll('#recsf option').length > 1",
                           timeout=20000)
    page.select_option("#recsf", "tv")
    page.select_option("#recss", "2")
    page.select_option("#recmf", "films")
    page.select_option("#recms", "1")
    with page.expect_response(lambda r: r.url.endswith("/settings/recorder")
                              and r.request.method == "POST"):
        page.click("#recform button.primary")
    assert db.get_setting("recorder_shows_folder") == "tv"
    assert db.get_setting("recorder_shows_section") == "2"
    assert db.get_setting("recorder_movies_folder") == "films"
    assert db.get_setting("recorder_movies_section") == "1"
    _no_plex_house_left()

    # Off again: the server is dropped, the folders are kept for next time.
    page.click("#plexlibon")
    page.wait_for_selector("#plexliburl", state="attached", timeout=20000)
    assert not page.locator("#plexlibon").is_checked()
    assert guides.plex_role() == ""
    assert not db.get_setting("plex_token")
    assert db.get_setting("recorder_shows_folder") == "tv"


def test_a_wrong_address_says_why_and_saves_nothing(standalone):
    page = standalone
    page.click("#plexlibon")
    page.fill("#plexliburl", "http://127.0.0.1:1")
    page.fill("#plexlibtoken", "nope")
    page.click("#plexlibsave")
    page.wait_for_selector("#plexlibverdict.bad", timeout=20000)
    assert "Could not reach" in page.locator("#plexlibverdict").inner_text()
    assert guides.plex_role() == ""


@pytest.fixture
def plextv_fake():
    fake.STATE.reset()
    url, stop = fake.start()
    old = plextv.BASE
    plextv.BASE = url
    yield fake.STATE
    plextv.BASE = old
    stop()


def test_sign_in_with_plex_turns_it_on(standalone, plextv_fake, plex_url):
    page = standalone
    plextv_fake.load_resources([fake.server("Den", "cid-1", [(plex_url, True, False)])])
    page.click("#plexlibon")
    page.locator("#plexlibsignin .psi-go").click()
    page.wait_for_selector("#plexlibsignin .psi-code")
    plextv_fake.approve(next(iter(plextv_fake.pins)))
    page.wait_for_selector("#plexlibon-say", timeout=30000)
    assert db.get_setting("plex_token") == "srv-token-abc"
    _no_plex_house_left()
