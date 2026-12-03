"""A finished Plex recording, listed on Recordings and played from Plex's file."""
import os
import shutil
import time

import pytest

from app import db, ondemand, recorder
from app.plex import Plex
from app.plexrec import places, rows
from tests import teststreams
from tests.fake_plex_dvr import PlexDvr

pytestmark = pytest.mark.skipif(not teststreams.available(),
                                reason="the real ffmpeg is not on PATH")


@pytest.fixture
def plex_recording(tmp_path, monkeypatch):
    """Mode 1 with one finished Plex DVR recording, 12 seconds long, that has
    been scanned into the list. The segments are made by the real ffmpeg."""
    lib = os.environ["COUCHELEPHANT_LIBRARY"]
    for sub in ("films", "tv"):
        os.makedirs(os.path.join(lib, sub), exist_ok=True)
    db.set_setting("recorder_default", "plex")
    db.set_setting("recorder_shows_section", "2")
    db.set_setting("recorder_movies_section", "1")
    src = str(tmp_path / "program.ts")
    teststreams.program(src, 12, seed=7)
    dvr = PlexDvr(lib)
    dvr.start("ui1", "9.1", "Chiefs Game", seconds=12, source=src)
    dvr.grow("ui1", 12)
    dvr.finish("ui1", "rename")
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        places.learn(p)
        assert rows.scan_finished(p, int(time.time())) == 1
    monkeypatch.setattr(recorder, "FFMPEG", shutil.which("ffmpeg"))
    db.set_setting("recorder_encoder", "software")
    ondemand.allow()
    yield dvr
    ondemand.shutdown()


def test_a_finished_plex_recording_is_listed_and_plays(page, plex_recording):
    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow")
    row.first.wait_for()
    assert "Chiefs Game" in row.first.inner_text()
    # The same card as a CouchElephant recording, and no mark of its own.
    assert "In Plex" not in page.locator("#reclist").inner_text()
    assert row.first.locator(".pill").count() == 0

    with page.expect_response(lambda r: "/seg0" in r.url, timeout=40000) as seg, \
            page.expect_response(lambda r: "/index.m3u8" in r.url) as playlist:
        row.first.locator('[data-at="start"]').click()
    assert playlist.value.status == 200
    page.wait_for_selector(".tvplayer:not([hidden])")
    assert seg.value.status == 200 and seg.value.body()[:1] == b"\x47"
    # Playwright's Chromium has no H.264 decoder, so the picture only moves in
    # a browser that has one. The playlist and its segments are checked above.
    if page.evaluate("MediaSource.isTypeSupported('video/mp4; codecs=\"avc1.64001f\"')"):
        page.wait_for_function("document.getElementById('tvvideo').currentTime > 2",
                               timeout=30000)
    assert page.csp_violations == []


def test_delete_asks_the_red_question_and_leaves_the_file_with_the_setting_off(
        page, plex_recording, tmp_path):
    dvr = plex_recording
    db.set_setting("plexrec_delete_in_plex", "0")
    path = db.one("SELECT plex_path FROM recordings WHERE recorded_by = 'plex'")["plex_path"]
    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow")
    row.first.wait_for()
    row.first.locator("[data-del]").click()
    assert (row.first.locator('[role="alert"]').inner_text()
            == "Removes it from CouchElephant. Plex still has it.")
    assert row.first.locator("[data-delplex]").inner_text() == "Delete in Plex too"
    row.first.locator("[data-del]").click()
    page.wait_for_function("document.querySelectorAll('#reclist .recrow').length === 0")
    assert os.path.exists(path), "the file stays in Plex's folder"

    # Setting on: the question says Plex goes too (a second recording, since
    # the first is hidden for good).
    src = str(tmp_path / "second.ts")
    teststreams.program(src, 12, seed=8)
    dvr.start("ui2", "9.1", "Royals Game", seconds=12, source=src)
    dvr.grow("ui2", 12)
    dvr.finish("ui2", "rename")
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        assert rows.scan_finished(p, int(time.time())) == 1
    db.set_setting("plexrec_delete_in_plex", "1")
    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row.first.wait_for()
    row.first.locator("[data-del]").click()
    assert (row.first.locator('[role="alert"]').inner_text()
            == "Deletes it from CouchElephant and from Plex.")
    assert row.first.locator("[data-delplex]").count() == 0


def test_plex_recordings_settings(page, plex_recording):
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="recording"]')
    tab = page.locator('#settabs .tab[data-tab="plex-recordings"]')
    assert tab.inner_text().strip() == "Plex recordings"
    tab.click()

    sec = page.locator('section[data-tab="plex-recordings"]')
    assert sec.is_visible()
    labels = [t.strip() for t in sec.locator("label.row span").all_text_contents()]
    assert labels == [
        "Show Plex recordings in the list",
        "Copy Plex recordings while they record",
        "Deleting a Plex recording also deletes it in Plex",
        "Look for already-finished Plex recordings",
    ]
    assert sec.locator('label[for="plexrecmax"]').text_content().strip() == "Most copies at once"
    assert (sec.locator('label[for="plexrecidle"]').text_content().strip()
            == "Remove a copy this many minutes after the last watch")
    assert (sec.locator('label[for="plexreccancel"]').text_content().strip()
            == "Keep a copy that was canceled in Plex for N hours")
    max_input = sec.locator('input[name="plexrec_copies_max"]')
    idle_input = sec.locator('input[name="plexrec_copy_idle_minutes"]')
    cancel_input = sec.locator('input[name="plexrec_cancel_keep_hours"]')
    assert max_input.input_value() == "2"
    assert idle_input.input_value() == "10"
    assert cancel_input.input_value() == "24"
    copy_box = sec.locator('input[name="plexrec_copy"][type="checkbox"]')
    assert copy_box.is_checked()

    # Toggle copy off and change numeric settings, then save and reload.
    copy_box.uncheck()
    max_input.fill("4")
    idle_input.fill("20")
    cancel_input.fill("48")
    with page.expect_response(lambda r: r.url.endswith("/settings/plex-recordings")
                              and r.request.method == "POST"):
        sec.locator("button.primary").click()
    sec.locator(".saved.on").wait_for()

    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="plex-recordings"]')
    assert not copy_box.is_checked()
    assert max_input.input_value() == "4"
    assert idle_input.input_value() == "20"
    assert cancel_input.input_value() == "48"
    assert db.get_setting("plexrec_copy") == "0"
    assert db.get_setting("plexrec_copies_max") == "4"
    assert db.get_setting("plexrec_copy_idle_minutes") == "20"
    assert db.get_setting("plexrec_cancel_keep_hours") == "48"

    # Restore defaults.
    copy_box.check()
    max_input.fill("2")
    idle_input.fill("10")
    cancel_input.fill("24")
    with page.expect_response(lambda r: r.url.endswith("/settings/plex-recordings")
                              and r.request.method == "POST"):
        sec.locator("button.primary").click()
    sec.locator(".saved.on").wait_for()

    # Turn "Show Plex recordings in the list" off and save.
    sec.locator('input[name="plexrec_list"][type="checkbox"]').uncheck()
    with page.expect_response(lambda r: r.url.endswith("/settings/plex-recordings")
                              and r.request.method == "POST"):
        sec.locator("button.primary").click()
    sec.locator(".saved.on").wait_for()

    # Recordings now has no Plex card.
    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    page.wait_for_selector("#reclist .empty")
    assert page.locator("#reclist .recrow").count() == 0

    # Turn it back on and confirm the Plex card returns.
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="plex-recordings"]')
    sec.locator('input[name="plexrec_list"][type="checkbox"]').check()
    with page.expect_response(lambda r: r.url.endswith("/settings/plex-recordings")
                              and r.request.method == "POST"):
        sec.locator("button.primary").click()
    sec.locator(".saved.on").wait_for()

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    page.wait_for_selector("#reclist .recrow")
    assert "Chiefs Game" in page.locator("#reclist .recrow").first.inner_text()

