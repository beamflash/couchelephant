"""Plex DVR recordings, listed and played in the browser."""
import json
import os
import shutil
import subprocess
import time

import pytest

from app import adskip, db, ondemand, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import audiomap, follow, places, rows, switch
from tests import teststreams
from tests.fake_plex_dvr import PlexDvr
from tests.test_recorder import _until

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


FAKE_COMSKIP = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fake_comskip.py"
)


def _setup_mode1(monkeypatch):
    lib = os.environ["COUCHELEPHANT_LIBRARY"]
    for sub in ("films", "tv"):
        os.makedirs(os.path.join(lib, sub), exist_ok=True)
    db.set_setting("recorder_default", "plex")
    db.set_setting("recorder_shows_section", "2")
    db.set_setting("recorder_movies_section", "1")
    db.set_setting("recorder_encoder", "software")
    monkeypatch.setattr(recorder, "FFMPEG", shutil.which("ffmpeg"))
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        places.learn(p)
    ondemand.allow()
    return PlexDvr(lib)


def _start_growing_plex(dvr, grab_id, vcn, title, src, src_seconds,
                        grow_first=10, grow_second=10, now=None):
    now = now or int(time.time())
    dvr.start(grab_id, vcn, title, seconds=src_seconds, source=src)
    dvr.grow(grab_id, grow_first)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        sync.refresh_grabs(p)
    rows.from_grabs(now)
    plexrec.tick(now)
    dvr.grow(grab_id, grow_second)
    plexrec.tick(now + 5)
    rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = ?", (grab_id,))
    assert rec is not None
    return rec, now


def _has_h264(page):
    return page.evaluate("MediaSource.isTypeSupported('video/mp4; codecs=\"avc1.64001f\"')")


def _webm_bytes(seconds: int) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    out = subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi",
         "-i", f"color=c=black:s=64x64:r=10:d={seconds}",
         "-c:v", "libvpx", "-f", "webm", "pipe:1"],
        capture_output=True, check=True,
    )
    return out.stdout


def _attach_webm_if_no_h264(page, seconds: int):
    if _has_h264(page):
        return
    data = _webm_bytes(seconds)
    page.route("**/test-video.webm",
               lambda r: r.fulfill(body=data, content_type="video/webm"))
    page.evaluate("""() => {
        const v = document.getElementById('tvvideo');
        v.src = '/test-video.webm';
        v.load();
    }""")
    page.wait_for_function("document.getElementById('tvvideo').readyState >= 2",
                           timeout=15000)


@pytest.fixture
def plex_cleanup():
    yield
    recorder.shutdown()
    adskip.shutdown()
    ondemand.shutdown()
    plexrec._growth._seen.clear()


def test_plex_recording_plays_while_plex_records(page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    src = str(tmp_path / "live.ts")
    teststreams.program(src, 20, seed=11)
    rec, _now = _start_growing_plex(dvr, "ui-live1", "9.1", "Sunday Game", src, 20)
    _until(lambda: recorder.view_info(rec["uid"])["segments"] > 0, seconds=25)

    page.goto("/home")
    card = page.locator("#tvlive .tvcard").first
    card.wait_for()
    assert "Sunday Game" in card.inner_text()
    assert page.locator("#tvlive .tvcard.locked").count() == 0
    assert card.locator(".pill.ce").inner_text().strip() == "Recording"
    assert "Plex is recording" not in card.inner_text()
    assert card.locator('[data-at="start"]').is_visible()
    assert card.locator('[data-at="live"]').is_visible()

    with page.expect_response(lambda r: "/seg0" in r.url, timeout=40000) as seg, \
            page.expect_response(lambda r: "/index.m3u8" in r.url) as playlist:
        card.locator('[data-at="start"]').click()
    assert playlist.value.status == 200
    assert "#EXTM3U" in playlist.value.text()
    assert "seg00000.ts" in playlist.value.text()
    page.wait_for_selector(".tvplayer:not([hidden])")
    assert seg.value.status == 200 and seg.value.body()[:1] == b"\x47"
    if _has_h264(page):
        page.wait_for_function("document.getElementById('tvvideo').currentTime > 2",
                               timeout=30000)
    page.click("#tvpclose")

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    assert "Sunday Game" in row.inner_text()
    assert row.locator(".pill").all_inner_texts() == ["Recording"]
    assert "In Plex" not in page.locator("#reclist").inner_text()
    assert row.locator('[data-at="start"]').is_visible()
    assert row.locator('[data-at="live"]').is_visible()
    assert page.csp_violations == []


def test_skip_ad_inside_a_break_on_a_plex_copy(page, tmp_path, monkeypatch, plex_cleanup):
    monkeypatch.setattr(adskip, "COMSKIP", FAKE_COMSKIP)
    monkeypatch.setattr(adskip, "LIVE_START_BYTES", 1)
    plan_path = tmp_path / "plan.json"
    stop = tmp_path / "stop"
    plan_path.write_text(json.dumps({
        "stop": str(stop), "reached": 100, "live": [[4.0, 12.0]], "final": [[4.0, 12.0]],
    }))
    monkeypatch.setenv("FAKE_COMSKIP_PLAN", str(plan_path))

    try:
        dvr = _setup_mode1(monkeypatch)
        src = str(tmp_path / "adshow.ts")
        teststreams.program(src, 20, seed=12, breaks=[(4, 12)])
        rec, now = _start_growing_plex(dvr, "ui-ad1", "9.1", "Ad Copy Show", src, 20)
        _until(lambda: recorder.view_info(rec["uid"])["segments"] > 0, seconds=25)
        recorder.tick(now + 5)
        _until(lambda: (adskip.tick(now + 5)
                        or db.query("SELECT * FROM ad_breaks WHERE recording_id = ?", (rec["id"],))),
               seconds=15)

        page.goto("/home")
        card = page.locator("#tvlive .tvcard").first
        card.wait_for()
        with page.expect_response(lambda r: f"/recordings/{rec['id']}/breaks" in r.url) as brk, \
                page.expect_response(lambda r: "/seg0" in r.url, timeout=40000):
            card.locator('[data-at="start"]').click()
        assert brk.value.status == 200
        assert brk.value.json()["breaks"] == [{"start": 4.0, "end": 12.0}]
        page.wait_for_selector(".tvplayer:not([hidden])")

        _attach_webm_if_no_h264(page, 16)
        page.evaluate("""() => {
            const v = document.getElementById('tvvideo');
            v.currentTime = 5.0;
            v.dispatchEvent(new Event('timeupdate'));
        }""")
        page.wait_for_selector("#tvpskip:not([hidden])", timeout=10000)
        page.click("#tvpskip")
        page.wait_for_function("document.getElementById('tvvideo').currentTime >= 12.0",
                               timeout=10000)
        assert page.csp_violations == []
    finally:
        stop.write_text("")


def test_scrub_inside_what_exists(page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    src = str(tmp_path / "scrub.ts")
    teststreams.program(src, 24, seed=13)
    rec, now = _start_growing_plex(
        dvr, "ui-scrub", "9.1", "Growing Show", src, 24, grow_first=8, grow_second=8
    )
    _until(lambda: recorder.view_info(rec["uid"])["segments"] >= 2, seconds=25)

    page.goto("/home")
    card = page.locator("#tvlive .tvcard").first
    card.wait_for()
    with page.expect_response(lambda r: "/index.m3u8" in r.url, timeout=40000) as idx1, \
            page.expect_response(lambda r: "/seg0" in r.url, timeout=40000):
        card.locator('[data-at="start"]').click()
    assert idx1.value.status == 200
    body1 = idx1.value.text()
    assert "#EXT-X-ENDLIST" not in body1
    segs1 = body1.count("#EXTINF:")
    assert segs1 >= 2
    page.wait_for_selector(".tvplayer:not([hidden])")

    # Grow the rest while the player is open and confirm the playlist grows.
    dvr.grow("ui-scrub", 8)
    _until(lambda: recorder.view_info(rec["uid"])["segments"] > segs1, seconds=25)
    idx2 = page.request.get(f"/hls/{rec['uid']}/index.m3u8")
    assert idx2.status == 200
    assert idx2.text().count("#EXTINF:") > segs1

    _attach_webm_if_no_h264(page, 16)
    page.evaluate("""() => {
        const v = document.getElementById('tvvideo');
        v.currentTime = 6.0;
    }""")
    page.wait_for_function("document.getElementById('tvvideo').currentTime >= 5.5",
                           timeout=10000)
    assert page.evaluate("document.getElementById('tvvideo').seekable.end(0) >= 6.0")

    with page.expect_response(
            lambda r: f"/recordings/{rec['id']}/position" in r.url and r.request.method == "POST"
    ) as pos_req:
        page.click("#tvpclose")
    assert pos_req.value.status == 200
    saved = db.one("SELECT position FROM recordings WHERE id = ?", (rec["id"],))["position"]
    assert saved >= 5.5
    assert page.csp_violations == []


def test_copy_off_shows_the_note_and_no_play(page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    db.set_setting("plexrec_copy", "0")
    now = int(time.time())
    dvr.start("ui-off", "9.1", "No Copy Show", seconds=600)
    dvr.grow("ui-off", 10)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        sync.refresh_grabs(p)
    rows.from_grabs(now)
    plexrec.tick(now)

    page.goto("/home")
    card = page.locator("#tvlive .tvcard").first
    card.wait_for()
    assert "No Copy Show" in card.inner_text()
    assert "Plex is recording. It plays here when Plex finishes." in card.inner_text()
    assert card.locator("[data-play]").count() == 0

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    assert "No Copy Show" in row.inner_text()
    assert "Plex is recording. It plays here when Plex finishes." in row.inner_text()
    assert row.locator("[data-at]").count() == 0
    assert page.csp_violations == []


def test_held_row_offers_plex_cut_version(page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    monkeypatch.setattr(
        audiomap, "build",
        lambda *_a, **_kw: audiomap.AudioMap([], False, "untrusted"),
    )
    src = str(tmp_path / "held.ts")
    teststreams.program(src, 14, seed=14)
    rec, now = _start_growing_plex(
        dvr, "ui-held", "9.1", "Held Cut Show", src, 14, grow_first=7, grow_second=7
    )
    dest = recorder.broadcast_path(rec["uid"])
    _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src),
           seconds=20)

    dvr.finish("ui-held", "cut", remove=[(2, 6)])
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        sync.refresh_grabs(p)
    plexrec.tick(now + 10)
    _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=20)
    plexrec.tick(now + 15)
    plexrec.tick(now + 140)
    assert switch.mapper.drain(timeout=15)

    held = recorder.get(rec["id"])
    assert held["state"] == "finished"
    assert held["plex_switch_state"] == "held"
    cut_uid = held["plex_cut_uid"]
    assert cut_uid
    recorder._set(rec["id"], position=90.0)

    pos_calls = []
    page.on("request", lambda req: pos_calls.append(req.url)
            if f"/recordings/{rec['id']}/position" in req.url else None)

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    cut_btn = row.locator('[data-at="cut"]')
    assert cut_btn.is_visible()
    assert cut_btn.inner_text().strip() == "Plex's cut version"

    with page.expect_response(lambda r: f"/hls/{cut_uid}/index.m3u8" in r.url, timeout=40000) as idx, \
            page.expect_response(lambda r: f"/hls/{cut_uid}/seg0" in r.url, timeout=40000) as seg:
        cut_btn.click()
    assert idx.value.status == 200
    assert "start=0" in idx.value.url
    assert seg.value.status == 200 and seg.value.body()[:1] == b"\x47"
    page.wait_for_selector(".tvplayer:not([hidden])")
    page.click("#tvpclose")

    assert pos_calls == []
    assert recorder.get(rec["id"])["position"] == 90.0
    assert page.csp_violations == []


def test_a_canceled_recording_says_so_at_the_end(page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    src = str(tmp_path / "cancel.ts")
    teststreams.program(src, 14, seed=15)
    rec, now = _start_growing_plex(
        dvr, "ui-cancel", "9.1", "Canceled Show", src, 14, grow_first=7, grow_second=7
    )
    _until(lambda: recorder.view_info(rec["uid"])["segments"] > 0, seconds=25)
    dest = recorder.broadcast_path(rec["uid"])
    _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src),
           seconds=20)

    dvr.finish("ui-cancel", "cancel")
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        sync.refresh_grabs(p)
    plexrec.tick(now + 10)
    _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=20)

    canceled = recorder.get(rec["id"])
    assert canceled["state"] == "finished"
    assert canceled["plex_gone"] == "canceled"

    page.goto("/home")
    card = page.locator("#tvrecent .tvcard").first
    card.wait_for()
    assert "Canceled Show" in card.inner_text()
    assert "Plex canceled this" in card.inner_text()
    assert card.locator('[data-at="start"]').is_visible()

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    assert "Canceled Show" in row.inner_text()
    assert "Plex canceled this recording." in page.locator("#reclist").inner_text()

    with page.expect_response(lambda r: "/seg0" in r.url, timeout=40000):
        row.locator('[data-at="start"]').click()
    page.wait_for_selector(".tvplayer:not([hidden])")
    if _has_h264(page):
        page.evaluate("""() => {
            const v = document.getElementById('tvvideo');
            v.currentTime = Math.max(0, (v.duration || 14) - 0.2);
            v.play();
        }""")
    else:
        _attach_webm_if_no_h264(page, 1)
        page.evaluate("""() => {
            const v = document.getElementById('tvvideo');
            v.currentTime = Math.max(0, (v.duration || 1) - 0.1);
            v.play();
        }""")
    page.wait_for_function(
        "() => { const m = document.getElementById('tvpmsg');"
        " return m && !m.hidden && m.textContent === 'Plex canceled this recording.'; }",
        timeout=15000,
    )
    assert page.csp_violations == []

