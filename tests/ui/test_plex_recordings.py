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
    yield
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
