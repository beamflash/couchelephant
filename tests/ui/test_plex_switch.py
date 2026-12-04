"""Web player source switch, banner, paused resume, 404 recovery, and mapped breaks."""
import json
import os
import re
import shutil
import subprocess
import time

import pytest

from app import adskip, db, health, ondemand, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import audiomap, follow, notices, places, rows, switch, tidy
from tests import teststreams
from tests.fake_plex_dvr import PlexDvr
from tests.test_recorder import _until

pytestmark = pytest.mark.skipif(not teststreams.available(),
                                reason="the real ffmpeg is not on PATH")

FAKE_COMSKIP = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fake_comskip.py"
)
BANNER_SWITCHED = "Plex finished recording. You are now watching Plex's saved copy."
BANNER_REMOVED = (
    "Plex finished recording. You are now watching Plex's saved copy. "
    "Plex removed the ad break you were in."
)


@pytest.fixture
def plex_cleanup():
    yield
    switch.mapper.stop()
    recorder.shutdown()
    adskip.shutdown()
    ondemand.shutdown()
    plexrec._growth._seen.clear()


def _setup_mode1(monkeypatch):
    lib = os.environ["COUCHELEPHANT_LIBRARY"]
    for sub in ("films", "tv"):
        os.makedirs(os.path.join(lib, sub), exist_ok=True)
    db.set_setting("recorder_default", "plex")
    db.set_setting("recorder_shows_section", "2")
    db.set_setting("recorder_movies_section", "1")
    db.set_setting("recorder_encoder", "software")
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    monkeypatch.setattr(recorder, "FFMPEG", ffmpeg)
    monkeypatch.setattr(recorder, "FFPROBE", ffprobe)
    monkeypatch.setenv("COUCHELEPHANT_FFMPEG", ffmpeg)
    monkeypatch.setenv("COUCHELEPHANT_FFPROBE", ffprobe)
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        places.learn(p)
    ondemand.allow()
    return PlexDvr(lib)


def _start_full_copy(dvr, grab_id, vcn, title, src, seconds):
    now = int(time.time())
    first = max(1, seconds - 4)
    dvr.start(grab_id, vcn, title, seconds=seconds, source=src)
    dvr.grow(grab_id, first)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        sync.refresh_grabs(p)
    rows.from_grabs(now)
    plexrec.tick(now)
    dvr.grow(grab_id, seconds)
    plexrec.tick(now + 5)
    rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = ?", (grab_id,))
    assert rec is not None
    grab_path = rec["plex_src_path"]
    assert grab_path
    dest = recorder.broadcast_path(rec["uid"])
    _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(grab_path),
           seconds=30)
    _until(lambda: recorder.view_info(rec["uid"])["segments"] > 0, seconds=30)
    return dict(rec), now


def _finish_and_drain(dvr, grab_id, rec_id, now, how, **kw):
    final = dvr.finish(grab_id, how, **kw)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        sync.refresh_grabs(p)
    plexrec.tick(now + 10)
    _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec_id)), seconds=20)
    plexrec.tick(now + 15)
    plexrec.tick(now + 140)
    assert switch.mapper.drain(timeout=30)
    return final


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


def _play_at(page, seconds: int, pos: float, paused: bool = False):
    if not _has_h264(page):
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
    page.evaluate("""([p, pause]) => {
        const v = document.getElementById('tvvideo');
        const m = document.getElementById('tvpmsg');
        if (m) { m.hidden = true; m.textContent = ''; }
        v.muted = true;
        v.currentTime = p;
        if (pause) v.pause();
        else v.play().catch(() => {});
    }""", [pos, paused])
    page.wait_for_function(
        "p => Math.abs(document.getElementById('tvvideo').currentTime - p) < 1.0",
        arg=pos, timeout=10000,
    )


def _read_segment_clock(tmp_path, name: str, seg_url: str, seg_body: bytes, pos_s: float) -> float:
    m = re.search(r"seg([0-9]{5})\.ts", seg_url)
    assert m, seg_url
    seg_idx = int(m.group(1))
    seg_file = str(tmp_path / name)
    with open(seg_file, "wb") as f:
        f.write(seg_body)
    dur = teststreams.duration(seg_file)
    offset = min(max(0.0, pos_s - seg_idx * recorder.SEGMENT_SECONDS), max(0.0, dur - 0.08))
    return teststreams.read_clock(teststreams.frame_at(seg_file, offset))


def test_switch_while_playing_keeps_the_scene(page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    src = str(tmp_path / "keep.ts")
    teststreams.program(src, 100, seed=21)
    rec, now = _start_full_copy(dvr, "sw-keep", "9.1", "Scene Keep Show", src, 100)

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    with page.expect_response(lambda r: "/seg0" in r.url and "e=0" in r.url, timeout=40000):
        row.locator('[data-at="start"]').click()
    page.wait_for_selector(".tvplayer:not([hidden])")
    page.evaluate("""() => {
        const v = document.getElementById('tvvideo');
        v.addTextTrack('captions', 'CC1', 'en');
    }""")
    page.locator("#tvpcc").wait_for(state="visible", timeout=5000)
    page.click("#tvpcc")
    assert page.locator("#tvpcc").get_attribute("aria-pressed") == "true"
    _play_at(page, 100, 30.0, paused=False)

    with page.expect_response(
            lambda r: f"/recordings/{rec['id']}/position" in r.url and r.request.method == "POST"
            and "switch" in (r.text() or ""), timeout=20000,
    ) as pos_resp, page.expect_response(
            lambda r: "/master.m3u8" in r.url and "e=1" in r.url, timeout=20000,
    ) as master_resp, page.expect_response(
            lambda r: "/index.m3u8" in r.url and "e=1" in r.url, timeout=20000,
    ) as idx_resp, page.expect_response(
            lambda r: "/seg" in r.url and "e=1" in r.url and r.status == 200, timeout=40000,
    ) as seg_resp:
        _finish_and_drain(dvr, "sw-keep", rec["id"], now, "cut", remove=[(60, 90)])

    assert master_resp.value.status == 200
    assert idx_resp.value.status == 200
    assert seg_resp.value.body()[:1] == b"\x47"

    sent_s = float(pos_resp.value.request.post_data_json["seconds"]
                   if pos_resp.value.request.headers.get("content-type", "").startswith("application/json")
                   else dict(p.split("=") for p in pos_resp.value.request.post_data.split("&"))["seconds"])
    sw = pos_resp.value.json()["switch"]
    assert sw["epoch"] == 1
    assert sw["removed_break"] is False
    assert sw["banner"] == BANNER_SWITCHED

    banner = page.locator("#tvpbanner")
    banner.wait_for(state="visible", timeout=5000)
    assert banner.inner_text().strip() == BANNER_SWITCHED

    copy_clk = teststreams.read_clock(teststreams.frame_at(recorder.broadcast_path(rec["uid"]), sent_s))
    landed_clk = _read_segment_clock(tmp_path, "keep_e1.ts", seg_resp.value.url,
                                     seg_resp.value.body(), sw["position"])
    assert abs(landed_clk - copy_clk) <= 0.25

    banner.wait_for(state="hidden", timeout=10000)
    assert page.evaluate("localStorage.getItem('ce.captions')") == "on"
    assert page.locator("#tvpcc").get_attribute("aria-pressed") == "true"
    assert db.query("SELECT * FROM notices WHERE resolved_at IS NULL AND code LIKE 'plexrec_%'") == []
    assert page.csp_violations == []


def test_switch_inside_a_removed_break_lands_after_it_and_says_so(
        page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    src = str(tmp_path / "removed.ts")
    teststreams.program(src, 100, seed=22, breaks=[(60, 90)])
    rec, now = _start_full_copy(dvr, "sw-rem", "9.1", "Removed Break Show", src, 100)

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    with page.expect_response(lambda r: "/seg0" in r.url and "e=0" in r.url, timeout=40000):
        row.locator('[data-at="start"]').click()
    page.wait_for_selector(".tvplayer:not([hidden])")
    _play_at(page, 100, 68.0, paused=False)

    with page.expect_response(
            lambda r: f"/recordings/{rec['id']}/position" in r.url and r.request.method == "POST"
            and "switch" in (r.text() or ""), timeout=20000,
    ) as pos_resp, page.expect_response(
            lambda r: "/seg" in r.url and "e=1" in r.url and r.status == 200, timeout=40000,
    ) as seg_resp:
        _finish_and_drain(dvr, "sw-rem", rec["id"], now, "cut", remove=[(60, 90)])

    sw = pos_resp.value.json()["switch"]
    assert sw["removed_break"] is True
    assert sw["banner"] == BANNER_REMOVED

    banner = page.locator("#tvpbanner")
    banner.wait_for(state="visible", timeout=5000)
    assert banner.inner_text().strip() == BANNER_REMOVED

    landed_clk = _read_segment_clock(tmp_path, "rem_e1.ts", seg_resp.value.url,
                                     seg_resp.value.body(), sw["position"])
    assert abs(landed_clk - 90.0) <= 0.25
    assert page.csp_violations == []


def test_a_paused_player_resumes_on_the_final_file(page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    src = str(tmp_path / "paused.ts")
    teststreams.program(src, 40, seed=23)
    rec, now = _start_full_copy(dvr, "sw-pause", "9.1", "Paused Resume Show", src, 40)

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    with page.expect_response(lambda r: "/seg0" in r.url and "e=0" in r.url, timeout=40000):
        row.locator('[data-at="start"]').click()
    page.wait_for_selector(".tvplayer:not([hidden])")
    _play_at(page, 40, 25.0, paused=True)

    # First report while paused holds no switch yet, and stamps position=25.
    with page.expect_response(
            lambda r: f"/recordings/{rec['id']}/position" in r.url and r.request.method == "POST",
            timeout=15000,
    ):
        page.evaluate("() => { const v = document.getElementById('tvvideo'); v.currentTime = 25.0; }")
        # Trigger the 10s heartbeat naturally by waiting for one /position call.
        pass

    e1_requests = []
    page.on("request", lambda req: e1_requests.append(req.url) if "e=1" in req.url else None)

    _finish_and_drain(dvr, "sw-pause", rec["id"], now, "cut", remove=[(10, 18)])
    db.set_setting("plexrec_copy_idle_minutes", "0")
    tidy.tidy(now + 3600)
    assert not os.path.exists(recorder.broadcast_path(rec["uid"]))
    assert not os.path.exists(recorder.view_dir(rec["uid"]))

    # Wait for one heartbeat while paused; switch must stay held until play.
    with page.expect_response(
            lambda r: f"/recordings/{rec['id']}/position" in r.url and "switch" in (r.text() or ""),
            timeout=15000,
    ):
        pass
    assert e1_requests == []
    assert page.locator("#tvpbanner").is_hidden()

    # Pressing Play applies the switch and loads epoch 1 with no error.
    with page.expect_response(
            lambda r: "/seg" in r.url and "e=1" in r.url and r.status == 200, timeout=40000,
    ) as seg_resp:
        page.evaluate("document.getElementById('tvvideo').play().catch(() => {})")

    assert page.locator("#tvpmsg").is_hidden()
    banner = page.locator("#tvpbanner")
    banner.wait_for(state="visible", timeout=5000)
    assert banner.inner_text().strip() == BANNER_SWITCHED

    switched = recorder.get(rec["id"])
    landed_clk = _read_segment_clock(tmp_path, "pause_e1.ts", seg_resp.value.url,
                                     seg_resp.value.body(), switched["position"])
    assert abs(landed_clk - 25.0) <= 0.25

    # Also verify direct 404 recovery (Review Focus 3): stale e=0 playlist returns 404,
    # player fetches /api/tv/recordings/{id} once and reloads at e=1 and mapped position.
    page.click("#tvpclose")
    stale = {
        "id": rec["id"], "kind": "recording", "state": "finished", "recorded_by": "plex",
        "title": "Paused Resume Show", "subtitle": "",
        "channel": {"number": "9.1", "name": "Ch", "logo": ""},
        "playlist": f"/hls/{rec['uid']}/master.m3u8?e=0",
        "complete": True, "seconds": 40.0, "position": 25.0, "epoch": 0,
    }
    rec_gets = []
    page.on("request", lambda req: rec_gets.append(req.url)
            if req.url.endswith(f"/api/tv/recordings/{rec['id']}") else None)
    page.route(f"**/api/tv/recordings/{rec['id']}/position",
               lambda r: r.fulfill(json={"ok": True}))
    try:
        with page.expect_response(
                lambda r: "/master.m3u8" in r.url and "e=0" in r.url and r.status == 404,
                timeout=15000,
        ), page.expect_response(
                lambda r: r.url.endswith(f"/api/tv/recordings/{rec['id']}") and r.status == 200,
                timeout=15000,
        ), page.expect_response(
                lambda r: "/seg" in r.url and "e=1" in r.url and r.status == 200,
                timeout=40000,
        ) as seg_404:
            page.evaluate(f"CE.Player.play({json.dumps(stale)}, 'resume')")
    finally:
        page.unroute(f"**/api/tv/recordings/{rec['id']}/position")

    assert len(rec_gets) == 1
    assert page.locator("#tvpmsg").is_hidden()
    clk_404 = _read_segment_clock(tmp_path, "pause_404.ts", seg_404.value.url,
                                  seg_404.value.body(), switched["position"])
    assert abs(clk_404 - 25.0) <= 0.25
    assert page.csp_violations == []


def test_untrusted_map_shows_one_notice_and_keeps_playing(
        page, tmp_path, monkeypatch, plex_cleanup):
    dvr = _setup_mode1(monkeypatch)
    monkeypatch.setattr(
        audiomap, "build",
        lambda *_a, **_kw: audiomap.AudioMap([], False, "untrusted"),
    )
    src = str(tmp_path / "untrusted.ts")
    teststreams.program(src, 20, seed=24)
    rec, now = _start_full_copy(dvr, "sw-hold", "9.1", "Untrusted Map Show", src, 20)

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    row = page.locator("#reclist .recrow").first
    row.wait_for()
    with page.expect_response(lambda r: "/seg0" in r.url and "e=0" in r.url, timeout=40000):
        row.locator('[data-at="start"]').click()
    page.wait_for_selector(".tvplayer:not([hidden])")
    _play_at(page, 20, 5.0, paused=False)

    e1_requests = []
    page.on("request", lambda req: e1_requests.append(req.url) if "e=1" in req.url else None)

    _finish_and_drain(dvr, "sw-hold", rec["id"], now, "cut", remove=[(10, 14)])
    notices.sweep(now + 150)
    notices.sweep(now + 200)

    held = recorder.get(rec["id"])
    assert held["state"] == "finished"
    assert held["plex_switch_state"] == "held"
    assert held["source_epoch"] == 0

    with page.expect_response(
            lambda r: f"/recordings/{rec['id']}/position" in r.url and r.request.method == "POST",
            timeout=15000,
    ) as pos_resp:
        pass
    assert "switch" not in pos_resp.value.json()
    assert e1_requests == []
    assert page.locator("#tvpbanner").is_hidden()
    assert page.locator("#tvpmsg").is_hidden()

    open_notices = db.query(
        "SELECT * FROM notices WHERE resolved_at IS NULL AND code = ?",
        (f"{health.PLEXREC_UNTRUSTED}{rec['id']}",),
    )
    assert len(open_notices) == 1

    page.click("#tvpclose")
    page.reload()
    page.locator("#noticebtn").wait_for(state="visible", timeout=10000)
    page.click("#syncbtn")
    assert "Playing a Plex recording from its copy" in page.locator("#noticemenu").inner_text()
    assert page.csp_violations == []


def test_skip_ad_after_the_switch_uses_the_mapped_breaks(
        page, tmp_path, monkeypatch, plex_cleanup):
    monkeypatch.setattr(adskip, "COMSKIP", FAKE_COMSKIP)
    monkeypatch.setattr(adskip, "LIVE_START_BYTES", 1)
    plan_path = tmp_path / "plan.json"
    stop = tmp_path / "stop"
    plan_path.write_text(json.dumps({
        "stop": str(stop), "reached": 120,
        "live": [[8.0, 16.0], [36.0, 44.0]],
        "final": [[28.0, 36.0]],
    }))
    monkeypatch.setenv("FAKE_COMSKIP_PLAN", str(plan_path))

    try:
        dvr = _setup_mode1(monkeypatch)
        src = str(tmp_path / "ads.ts")
        teststreams.program(src, 60, seed=25, breaks=[(8, 16), (36, 44)])
        rec, now = _start_full_copy(dvr, "sw-ads", "9.1", "Mapped Ads Show", src, 60)
        recorder.tick(now + 5)
        _until(lambda: (adskip.tick(now + 5)
                        or len(db.query("SELECT * FROM ad_breaks WHERE recording_id = ?",
                                        (rec["id"],))) == 2),
               seconds=15)

        page.goto("/recordings")
        page.click('.subtab[data-sub="recorded"]')
        row = page.locator("#reclist .recrow").first
        row.wait_for()
        with page.expect_response(lambda r: f"/recordings/{rec['id']}/breaks" in r.url) as brk0, \
                page.expect_response(lambda r: "/seg0" in r.url and "e=0" in r.url, timeout=40000):
            row.locator('[data-at="start"]').click()
        assert brk0.value.json()["breaks"] == [
            {"start": 8.0, "end": 16.0},
            {"start": 36.0, "end": 44.0},
        ]
        page.wait_for_selector(".tvplayer:not([hidden])")
        _play_at(page, 60, 20.0, paused=False)

        with page.expect_response(
                lambda r: f"/recordings/{rec['id']}/position" in r.url and "switch" in (r.text() or ""),
                timeout=20000,
        ), page.expect_response(
                lambda r: f"/recordings/{rec['id']}/breaks" in r.url, timeout=20000,
        ) as brk1, page.expect_response(
                lambda r: "/seg" in r.url and "e=1" in r.url and r.status == 200, timeout=40000,
        ):
            _finish_and_drain(dvr, "sw-ads", rec["id"], now, "cut", remove=[(8, 16)])

        mapped = brk1.value.json()["breaks"]
        real_breaks = [b for b in mapped if b["end"] - b["start"] > 1.0]
        assert len(real_breaks) == 1
        target = real_breaks[0]
        assert abs(target["start"] - 28.0) <= 0.25
        assert abs(target["end"] - 36.0) <= 0.25

        # Seek into the mapped break (around 30 s) and click Skip ad: lands at mapped end (~36 s).
        _play_at(page, 52, target["start"] + 2.0, paused=False)
        page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('timeupdate'))")
        page.wait_for_selector("#tvpskip:not([hidden])", timeout=10000)
        page.click("#tvpskip")
        landed_t = page.evaluate("document.getElementById('tvvideo').currentTime")
        assert abs(landed_t - target["end"]) < 0.2

        # Verify the actual final-file segment at the skipped-to time shows the post-break clock (44 s).
        seg_idx = int(target["end"] // recorder.SEGMENT_SECONDS)
        seg_res = page.request.get(f"/hls/{rec['uid']}/seg{seg_idx:05d}.ts?v={ondemand.ENC_VERSION}&e=1")
        assert seg_res.status == 200
        skip_clk = _read_segment_clock(tmp_path, "ads_skip.ts", seg_res.url,
                                       seg_res.body(), target["end"])
        assert abs(skip_clk - 44.0) <= 0.25
        assert page.csp_violations == []
    finally:
        stop.write_text("")
