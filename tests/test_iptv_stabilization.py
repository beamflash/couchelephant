"""Tests for CouchElephant 1.5.58 IPTV streaming stabilization."""
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from app import db, recorder, tuner, tunerbox

SAMPLE_M3U = os.path.join(os.path.dirname(__file__), "data", "sample.m3u")


# ---------- 1. Per-source live_buffer_seconds ----------

def test_db_migration_backfills_live_buffer_seconds():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    # Recreate tuner_boxes and playlists without live_buffer_seconds to test
    # migrating an existing pre-1.5.58 database.
    conn.executescript("""
        DROP TABLE tuner_boxes;
        DROP TABLE playlists;
        CREATE TABLE tuner_boxes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT,
            address TEXT NOT NULL,
            name TEXT,
            model TEXT,
            firmware TEXT,
            tuner_count INTEGER,
            found_by TEXT NOT NULL,
            enabled INTEGER DEFAULT 1,
            last_seen INTEGER,
            error TEXT,
            added_at INTEGER,
            kind TEXT DEFAULT 'hdhr'
        );
        CREATE TABLE playlists (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            location TEXT NOT NULL,
            hours INTEGER DEFAULT 24,
            max_streams INTEGER DEFAULT 1,
            user_agent TEXT,
            headers TEXT DEFAULT '{}',
            number_start INTEGER,
            number_from_name INTEGER DEFAULT 0,
            enabled INTEGER DEFAULT 1,
            last_ok_at INTEGER,
            last_error TEXT,
            added_at INTEGER
        );
    """)
    conn.execute("INSERT INTO tuner_boxes (address, found_by, kind) VALUES ('http://192.0.2.10', 'typed', 'hdhr')")
    conn.execute("INSERT INTO tuner_boxes (address, found_by, kind) VALUES ('playlist:1', 'playlist', 'm3u')")
    conn.execute("INSERT INTO playlists (id, name, location) VALUES (1, 'IPTV', 'http://e.example/l.m3u')")

    db._migrate(conn)

    hdhr = conn.execute("SELECT live_buffer_seconds FROM tuner_boxes WHERE kind = 'hdhr'").fetchone()
    m3u = conn.execute("SELECT live_buffer_seconds FROM tuner_boxes WHERE kind = 'm3u'").fetchone()
    pl = conn.execute("SELECT live_buffer_seconds FROM playlists WHERE id = 1").fetchone()
    assert hdhr["live_buffer_seconds"] == 0
    assert m3u["live_buffer_seconds"] == 10
    assert pl["live_buffer_seconds"] == 10

    # A second migration pass preserves explicit changes.
    conn.execute("UPDATE tuner_boxes SET live_buffer_seconds = 15 WHERE kind = 'hdhr'")
    conn.execute("UPDATE tuner_boxes SET live_buffer_seconds = 0 WHERE kind = 'm3u'")
    db._migrate(conn)
    assert conn.execute("SELECT live_buffer_seconds FROM tuner_boxes WHERE kind = 'hdhr'").fetchone()[0] == 15
    assert conn.execute("SELECT live_buffer_seconds FROM tuner_boxes WHERE kind = 'm3u'").fetchone()[0] == 0


def test_tunerbox_live_buffer_helpers_and_clamping(monkeypatch):
    b1 = tunerbox.add_typed("http://192.0.2.11", live_buffer_seconds=99)
    b2 = tunerbox.add_typed("http://192.0.2.12", live_buffer_seconds=-5)
    assert tunerbox.get(b1)["live_buffer_seconds"] == 30
    assert tunerbox.get(b2)["live_buffer_seconds"] == 0
    assert tunerbox.live_buffer_for(b1) == 30
    assert tunerbox.live_buffer_for(b2) == 0

    tunerbox.set_live_buffer(b2, 15)
    assert tunerbox.live_buffer_for(b2) == 15
    tunerbox.set_live_buffer(b2, 42)
    assert tunerbox.live_buffer_for(b2) == 30

    # Fallback when live_buffer_seconds is NULL in DB.
    with db.tx() as c:
        c.execute("UPDATE tuner_boxes SET live_buffer_seconds = NULL WHERE id = ?", (b1,))
        m3u_id = c.execute(
            "INSERT INTO tuner_boxes (address, found_by, kind, enabled, live_buffer_seconds) "
            "VALUES ('playlist:9', 'playlist', 'm3u', 1, NULL)").lastrowid
    assert tunerbox.live_buffer_for(b1) == 0
    assert tunerbox.live_buffer_for(m3u_id) == 10

    # vcn lookup picks first enabled carrying box.
    tunerbox.set_live_buffer(b1, 6)
    monkeypatch.setattr(tuner, "carrying", lambda vcn: {b1, b2} if vcn == "5.1" else set())
    assert tunerbox.live_buffer_for(None, "5.1") == 6
    assert tunerbox.live_buffer_for(None, "9.1") == 0

    def boom(vcn):
        raise RuntimeError("offline")
    monkeypatch.setattr(tuner, "carrying", boom)
    assert tunerbox.live_buffer_for(None, "5.1") == 0


def test_playlist_and_tuner_routes_live_buffer(client, no_plex):
    # Invalid playlist buffer rejected.
    bad = client.post("/api/playlists", data={
        "name": "Bad", "location": SAMPLE_M3U, "live_buffer_seconds": "45"})
    assert bad.status_code == 400

    # Valid playlist buffer saved and synced to tuner_boxes.
    r = client.post("/api/playlists", data={
        "name": "Mine", "location": SAMPLE_M3U, "live_buffer_seconds": "15"})
    assert r.status_code == 200, r.text
    p = r.json()["playlist"]
    assert p["live_buffer_seconds"] == 15
    m3u_box = db.one("SELECT * FROM tuner_boxes WHERE kind = 'm3u'")
    assert m3u_box["live_buffer_seconds"] == 15

    # Editing playlist live_buffer_seconds syncs tuner_boxes too.
    r2 = client.post(f"/api/playlists/{p['id']}", data={"live_buffer_seconds": "0"})
    assert r2.status_code == 200
    assert r2.json()["playlist"]["live_buffer_seconds"] == 0
    assert db.one("SELECT live_buffer_seconds FROM tuner_boxes WHERE kind = 'm3u'")["live_buffer_seconds"] == 0

    # Adding typed tuner with live_buffer_seconds, listing, and updating it.
    bad_t = client.post("/api/tv/tuners", data={"address": "192.0.2.30", "live_buffer_seconds": "99"})
    assert bad_t.status_code == 400
    t_add = client.post("/api/tv/tuners", data={"address": "192.0.2.30", "live_buffer_seconds": "6"})
    assert t_add.status_code == 200
    box = t_add.json()["box"]
    assert box["live_buffer_seconds"] == 6

    # Update buffer without touching enabled.
    t_upd = client.post(f"/api/tv/tuners/{box['id']}", data={"live_buffer_seconds": "20"})
    assert t_upd.status_code == 200
    assert tunerbox.get(box["id"])["enabled"] == 1
    assert tunerbox.get(box["id"])["live_buffer_seconds"] == 20

    # M3U row still blocked on /api/tv/tuners/{id}.
    m3u_res = client.post(f"/api/tv/tuners/{m3u_box['id']}", data={"live_buffer_seconds": "10"})
    assert m3u_res.status_code == 400

    # Settings partial renders both buffer selects.
    html = client.get("/partial/settings").text
    assert 'id="plstbuf"' in html and 'id="tunerbuf"' in html
    assert "Standard (10s)" in html and "Extra large (20s)" in html


# ---------- 2. Server-side Live Buffer Cushion ----------

def test_live_buffer_seconds_and_live_ready(monkeypatch):
    b_id = tunerbox.add_typed("http://192.0.2.50", live_buffer_seconds=12)
    with db.tx() as c:
        rec_id = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, tuner_box, "
            "created_at, started_at) VALUES (?, 'live', 'recording', 'Live', '5.1', ?, 1000, 1002)",
            ("aa" * 16, str(b_id))).lastrowid
        dvr_id = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, tuner_box, "
            "created_at, started_at) VALUES (?, 'recording', 'recording', 'Show', '5.1', ?, 1000, 1002)",
            ("bb" * 16, str(b_id))).lastrowid
    rec = recorder.get(rec_id)
    dvr = recorder.get(dvr_id)

    assert recorder.live_buffer_seconds(None) == 0
    assert recorder.live_buffer_seconds(dvr) == 0
    assert recorder.live_buffer_seconds(rec) == 12

    # Active job capture box_id overrides DB tuner_box.
    b_other = tunerbox.add_typed("http://192.0.2.51", live_buffer_seconds=6)
    fake_job = SimpleNamespace(source=None, capture=SimpleNamespace(box_id=b_other))
    monkeypatch.setitem(recorder._jobs, rec_id, fake_job)
    assert recorder.live_buffer_seconds(rec) == 6
    # Follower job reads job.source.capture.box_id.
    follower_job = SimpleNamespace(source=fake_job, capture=None)
    monkeypatch.setitem(recorder._jobs, rec_id, follower_job)
    assert recorder.live_buffer_seconds(rec) == 6
    recorder._jobs.pop(rec_id, None)

    assert recorder.live_ready(rec, {"segments": 0, "seconds": 0.0, "complete": False}, now=1020) is False
    assert recorder.live_ready(rec, {"segments": 1, "seconds": 2.0, "complete": True}, now=1003) is True
    assert recorder.live_ready(dvr, {"segments": 1, "seconds": 1.0, "complete": False}, now=1003) is True
    # Buffer = 12, seconds = 4.0, elapsed = 5.0 (under the 10 s longest wait) -> not ready yet.
    assert recorder.live_ready(rec, {"segments": 2, "seconds": 4.0, "complete": False}, now=1007) is False
    # Buffer reached via seconds >= 12.
    assert recorder.live_ready(rec, {"segments": 3, "seconds": 12.0, "complete": False}, now=1007) is True
    # Longest wait reached: elapsed >= 10 s, and 8 s is no longer enough.
    assert recorder.live_ready(rec, {"segments": 1, "seconds": 1.0, "complete": False}, now=1010) is False
    assert recorder.live_ready(rec, {"segments": 1, "seconds": 1.0, "complete": False}, now=1012) is True


def test_tv_playlist_ext_x_start_and_playable(client, tuner):
    b_id = tunerbox.add_typed("http://192.0.2.60", live_buffer_seconds=10)
    uid = "cc" * 16
    now = int(time.time())
    with db.tx() as c:
        rec_id = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, tuner_box, "
            "recorded_by, created_at, started_at, watched_at) "
            "VALUES (?, 'live', 'recording', 'Live', '5.1', ?, 'couchelephant', ?, ?, ?)",
            (uid, str(b_id), now, now, now)).lastrowid
    os.makedirs(recorder.view_dir(uid), exist_ok=True)
    with open(recorder.playlist_path(uid), "w") as f:
        f.write("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nseg00000.ts\n")

    # Under 10s buffer and under 8s elapsed -> playable is False.
    card = client.get(f"/api/tv/recordings/{rec_id}").json()["recording"]
    assert card["playable"] is False

    # Normal live playlist injects negative EXT-X-START.
    pl = client.get(f"/hls/{uid}/index.m3u8")
    assert pl.status_code == 200
    assert pl.text.splitlines()[:2] == ["#EXTM3U", "#EXT-X-START:TIME-OFFSET=-10,PRECISE=NO"]

    # Once segments reach the buffer cushion, playable becomes True.
    with open(recorder.playlist_path(uid), "a") as f:
        f.write("#EXTINF:4.0,\nseg00001.ts\n#EXTINF:4.0,\nseg00002.ts\n")
    card2 = client.get(f"/api/tv/recordings/{rec_id}").json()["recording"]
    assert card2["playable"] is True

    # start=0 still starts from 0 with PRECISE=YES.
    pl0 = client.get(f"/hls/{uid}/index.m3u8?start=0")
    assert pl0.text.splitlines()[:2] == ["#EXTM3U", "#EXT-X-START:TIME-OFFSET=0,PRECISE=YES"]

    # at= skips EXT-X-START injection.
    plat = client.get(f"/hls/{uid}/index.m3u8?at=4.0")
    assert "#EXT-X-START" not in plat.text

    # Complete playlist (#EXT-X-ENDLIST) skips EXT-X-START injection.
    with open(recorder.playlist_path(uid), "a") as f:
        f.write("#EXT-X-ENDLIST\n")
    plend = client.get(f"/hls/{uid}/index.m3u8")
    assert "#EXT-X-START" not in plend.text


# ---------- 3. 1080p60 Progressive Interlaced Fix ----------

def test_probe_says_interlaced_1080p60_and_legacy_compat():
    # 1080p60 H.264 is progressive, not interlaced.
    assert recorder.probe_says_interlaced(
        "codec_name=h264\nfield_order=progressive\nheight=1080\n"
        "r_frame_rate=60000/1001\ninterlaced_frame=0\n"
    ) is False
    # High-fps non-mpeg2 with unknown field_order is also progressive.
    assert recorder.probe_says_interlaced(
        "codec_name=hevc\nfield_order=unknown\nheight=1080\n"
        "r_frame_rate=50/1\ninterlaced_frame=0\n"
    ) is False
    # Interlaced H.264 still detected via field_order or interlaced_frame.
    assert recorder.probe_says_interlaced(
        "codec_name=h264\nfield_order=tt\nheight=1080\n"
        "r_frame_rate=60000/1001\ninterlaced_frame=0\n"
    ) is True
    assert recorder.probe_says_interlaced(
        "codec_name=h264\nfield_order=progressive\nheight=1080\n"
        "r_frame_rate=60000/1001\ninterlaced_frame=1\n"
    ) is True
    # MPEG-2 1080 keeps safe interlaced default even if opening frames are progressive.
    assert recorder.probe_says_interlaced(
        "codec_name=mpeg2video\nfield_order=progressive\nheight=1080\n"
        "r_frame_rate=30000/1001\ninterlaced_frame=0\n"
    ) is True
    # Legacy callers without codec_name preserve existing height rule.
    assert recorder.probe_says_interlaced(
        "field_order=progressive\nheight=1080\ninterlaced_frame=0\n"
    ) is True


def test_probe_stream_on_real_1080p60_h264(tmp_path, monkeypatch):
    ff, fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ff or not fp:
        pytest.skip("no real ffmpeg/ffprobe here")
    monkeypatch.setattr(recorder, "FFPROBE", fp)
    ts = tmp_path / "p60.ts"
    subprocess.run(
        [ff, "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=60000/1001",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
         "-t", "0.5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-ac", "2", "-f", "mpegts", str(ts)],
        check=True,
    )
    info = recorder.probe_stream(str(ts))
    assert info["video_codec"] == "h264"
    assert info["pix_fmt"] == "yuv420p"
    assert info["field_order"] == "progressive"
    assert info["interlaced"] is False
    assert info["audio_codec"] == "aac"
    assert info["audio_channels"] == 2
    assert recorder.interlaced(str(ts)) is False


# ---------- 4. Direct HLS Remux for Progressive H.264 ----------

def test_convert_args_remux_and_audio_copy():
    args = recorder.convert_args("vaapi", "/out", False, quick_probe=1000000,
                                 remux=True, audio_copy=True)
    for absent in ("-vaapi_device", "-vf", "-filter_complex", "-g",
                   "-force_key_frames", "-fps_mode:v", "-hls_init_time"):
        assert absent not in args
    assert args[args.index("-c:v") + 1] == "copy"
    assert args[args.index("-c:a") + 1] == "copy"
    assert args[args.index("-probesize") + 1] == "1000000"
    assert "-hls_flags" in args and "independent_segments+program_date_time" in args

    # AC-3 surround still keeps copy + stereo AAC when remuxing video.
    surr = recorder.convert_args("vaapi", "/out", False, surround=True,
                                 remux=True, audio_copy=True)
    assert surr[surr.index("-c:v") + 1] == "copy"
    assert "-c:a:0" in surr and "copy" in surr and "-c:a:1" in surr

    # Non-copyable audio falls back to stereo AAC encode.
    enc_a = recorder.convert_args("vaapi", "/out", False, remux=True, audio_copy=False)
    assert enc_a[enc_a.index("-c:v") + 1] == "copy"
    assert enc_a[enc_a.index("-c:a") + 1] == "aac"

    # Scaled multiview height never remuxes.
    scaled = recorder.convert_args("vaapi", "/out", False, height=720, remux=True, audio_copy=True)
    assert "-vaapi_device" in scaled and "-c:v" in scaled and scaled[scaled.index("-c:v") + 1] == "h264_vaapi"


def test_converter_remux_and_job_fallback_keeps_vaapi(tmp_path, monkeypatch):
    monkeypatch.setattr(recorder, "_vaapi", True)
    db.set_setting("recorder_encoder", "auto")
    src = tmp_path / "b.ts"
    src.write_bytes(b"x" * 1000)

    seen = []
    real_ca = recorder.convert_args

    def spy(*a, **kw):
        seen.append((a[0], kw.get("remux"), kw.get("audio_copy")))
        return real_ca(*a, **kw)

    monkeypatch.setattr(recorder, "convert_args", spy)
    monkeypatch.setattr(recorder, "probe_stream", lambda p: {
        "interlaced": False, "interlaced_frame": False,
        "video_codec": "h264", "pix_fmt": "yuv420p",
        "field_order": "progressive", "height": 1080,
        "r_frame_rate": "60000/1001", "audio_codec": "aac", "audio_channels": 2,
    })

    class FakeProc:
        def __init__(self, rc):
            self.stdin = open(os.devnull, "wb")
            self._rc = rc

        def poll(self):
            return self._rc

        def wait(self, timeout=None):
            return self._rc

        def kill(self):
            pass

    rcs = iter([1, 0])
    monkeypatch.setattr(recorder.subprocess, "Popen", lambda *a, **k: FakeProc(next(rcs)))

    with db.tx() as c:
        rec_id = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn) "
            "VALUES (?, 'live', 'recording', 'H264', '5.1')", ("dd" * 16,)).lastrowid
    rec = recorder.get(rec_id)
    job = recorder.Job(rec)
    job.capturing = False
    # Override broadcast_path with our tmp src.
    job.start_converter(src=str(src))
    job.converter._thread.join(10)
    assert job.converter.used_remux is True
    assert job.converter.failed() is True
    assert seen[0] == ("vaapi", True, True)

    # Retry disables remux ONLY, keeping VAAPI (job.software remains False).
    job.start_converter(src=str(src))
    job.converter._thread.join(10)
    assert job.remux is False
    assert job.software is False
    assert job.converter.enc == "vaapi"
    assert job.converter.used_remux is False
    assert seen[1] == ("vaapi", False, True)


# ---------- 5. Bypass Capture ffmpeg on Raw MPEG-TS HTTP IPTV ----------

def _serve_bytes(payload: bytes):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}", srv


def test_http_raw_mpegts_bypasses_capture_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.delenv("COUCHELEPHANT_CAPTURE_FFMPEG", raising=False)
    pkt = b"\x47" + b"\x11" * 187
    raw_ts = pkt * 20
    base, srv = _serve_bytes(raw_ts)
    try:
        with db.tx() as c:
            pid = c.execute("INSERT INTO playlists (name, location, enabled) "
                            "VALUES ('DirectTS', ?, 1)", (base + "/l.m3u",)).lastrowid
        box = {"id": 1, "kind": "m3u", "address": f"playlist:{pid}"}
        out = tmp_path / "broadcast.ts"
        cap = recorder.Capture(lambda: [], str(out), 1)
        popen_calls = []
        monkeypatch.setattr(recorder.subprocess, "Popen",
                            lambda *a, **k: popen_calls.append(a))

        assert cap._stream_ffmpeg(box, base + "/live.ts") is True
        assert popen_calls == []
        assert out.read_bytes() == raw_ts
        assert cap.box_id == 1 and cap.bytes == len(raw_ts)
    finally:
        srv.shutdown()


def test_http_non_ts_falls_back_to_capture_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.delenv("COUCHELEPHANT_CAPTURE_FFMPEG", raising=False)
    non_ts = b"MKV_HEADER" + b"\x00" * 1024
    base, srv = _serve_bytes(non_ts)
    try:
        with db.tx() as c:
            pid = c.execute("INSERT INTO playlists (name, location, enabled) "
                            "VALUES ('NonTS', ?, 1)", (base + "/l.m3u",)).lastrowid
        box = {"id": 2, "kind": "m3u", "address": f"playlist:{pid}"}
        out = tmp_path / "broadcast.ts"
        cap = recorder.Capture(lambda: [], str(out), 1)

        # Fake capture ffmpeg script: copies stdin to stdout as TS-marked bytes.
        shim = tmp_path / "fake_ff.py"
        shim.write_text(
            "import sys\n"
            "sys.stderr.write('Input #0, matroska\\n')\n"
            "sys.stderr.flush()\n"
            "data = sys.stdin.buffer.read()\n"
            "sys.stdout.buffer.write(b'TS:' + data)\n"
            "sys.stdout.buffer.flush()\n"
        )
        real_popen = subprocess.Popen
        popen_calls = []

        def fake_popen(argv, **kw):
            popen_calls.append(list(argv))
            return real_popen([sys.executable, str(shim)], **kw)

        monkeypatch.setattr(recorder.subprocess, "Popen", fake_popen)
        assert cap._stream_ffmpeg(box, base + "/stream.mkv") is True
        assert len(popen_calls) == 1
        assert "-i" in popen_calls[0] and popen_calls[0][popen_calls[0].index("-i") + 1] == "pipe:0"
        assert out.read_bytes() == b"TS:" + non_ts
        assert cap.box_id == 2
    finally:
        srv.shutdown()


# ---------- 2b. Live start waits for the buffer (1.5.60) ----------

_rows_made = [0]


def _live_row(buf, started=1000):
    _rows_made[0] += 1
    n = _rows_made[0]
    b_id = tunerbox.add_typed(f"http://192.0.2.{100 + n}", live_buffer_seconds=buf)
    with db.tx() as c:
        rid = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, tuner_box, "
            "created_at, started_at) VALUES (?, 'live', 'recording', 'Live', '5.1', ?, ?, ?)",
            (f"{n:02x}" * 16, str(b_id), started, started)).lastrowid
    return recorder.get(rid)


def _view(seconds):
    return {"segments": 2, "seconds": seconds, "complete": False}


def test_live_start_settings_default_on_with_ten_seconds():
    assert db.get_setting("live_start_early") == "1"
    assert db.get_setting("live_start_max_wait") == "10"


def test_live_start_early_on_buffer_first_then_max_wait_then_zero_buffer():
    rec = _live_row(20)
    db.set_setting("live_start_max_wait", "15")
    assert recorder.live_ready(rec, _view(20.0), now=1001) is True
    # Not the old fixed 8 seconds any more.
    assert recorder.live_ready(rec, _view(4.0), now=1009) is False
    assert recorder.live_ready(rec, _view(4.0), now=1014) is False
    assert recorder.live_ready(rec, _view(4.0), now=1015) is True
    # The longest wait is not cut short by a small buffer.
    small = _live_row(5)
    assert recorder.live_ready(small, _view(1.0), now=1012) is False
    zero = _live_row(0)
    assert recorder.live_ready(zero, _view(1.0), now=1000) is True


def test_live_start_early_off_waits_for_the_full_buffer_with_no_limit():
    rec = _live_row(30)
    db.set_setting("live_start_early", "0")
    assert recorder.live_ready(rec, _view(8.0), now=1011) is False
    assert recorder.live_ready(rec, _view(8.0), now=1000 + 61) is False
    assert recorder.live_ready(rec, _view(29.0), now=1000 + 3600) is False
    assert recorder.live_ready(rec, _view(30.0), now=1001) is True
    # Nothing to wait for with no buffer, and no segment yet is never ready.
    assert recorder.live_ready(_live_row(0), _view(1.0), now=1001) is True
    assert recorder.live_ready(rec, {"segments": 0, "seconds": 0.0, "complete": False},
                               now=5000) is False


def _fake_job(monkeypatch, rec, bytes_=0, error=None, started_at=1000, had_media=False):
    stopped = []
    cap = SimpleNamespace(bytes=bytes_, error=error, box_id=None)
    job = SimpleNamespace(source=None, capture=cap, capturing=True,
                          started_at=started_at, had_media=had_media,
                          stop=lambda: stopped.append(rec["id"]))
    monkeypatch.setitem(recorder._jobs, rec["id"], job)
    return stopped


def test_a_live_session_with_no_media_after_a_minute_fails_with_the_captures_words(
        monkeypatch, client):
    for early in ("1", "0"):
        db.set_setting("live_start_early", early)
        rec = _live_row(30)
        stopped = _fake_job(monkeypatch, rec, 0, "Could not read the playlist stream Lux.")
        recorder._fail_silent_live(1000 + 59)
        assert recorder.get(rec["id"])["state"] != "failed", "not before a minute"
        recorder._fail_silent_live(1000 + 60)
        row = recorder.get(rec["id"])
        assert row["state"] == "failed"
        assert row["error"] == "Could not read the playlist stream Lux."
        assert stopped == [rec["id"]], "the tuner is given back"
        assert rec["id"] not in recorder._jobs


def test_a_failed_live_session_says_so_to_the_players(client, monkeypatch):
    rec = _live_row(30)
    _fake_job(monkeypatch, rec, 0, None)
    recorder._fail_silent_live(1000 + 90)
    d = client.get(f"/api/tv/recordings/{rec['id']}").json()["recording"]
    assert d["state"] == "failed" and d["playable"] is False
    assert d["error"] == "The channel sent nothing. Try again in a moment."


def test_slow_data_with_the_early_start_off_never_fails(monkeypatch, client):
    db.set_setting("live_start_early", "0")
    rec = _live_row(30)
    stopped = _fake_job(monkeypatch, rec, 4000, None)      # bytes came, view not yet
    for t in (60, 120, 600, 3600):
        recorder._fail_silent_live(1000 + t)
        assert recorder.get(rec["id"])["state"] != "failed"
    assert stopped == []
    assert recorder.live_ready(rec, _view(8.0), now=1000 + 600) is False


def test_a_session_with_media_whose_source_drops_keeps_retrying(monkeypatch, client):
    rec = _live_row(30)
    stopped = _fake_job(monkeypatch, rec, 9000, "The stream dropped.")
    recorder._fail_silent_live(1000 + 300)
    row = recorder.get(rec["id"])
    assert row["state"] != "failed" and stopped == []
    assert rec["id"] in recorder._jobs
    recorder._jobs.pop(rec["id"], None)


def test_recordings_are_not_touched_by_the_live_start_failure(monkeypatch, client):
    b_id = tunerbox.add_typed("http://192.0.2.99", live_buffer_seconds=0)
    with db.tx() as c:
        rid = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, tuner_box, "
            "created_at, started_at) VALUES (?, 'recording', 'recording', 'Show', '5.1', ?, 1000, 1000)",
            ("ee" * 16, str(b_id))).lastrowid
    rec = recorder.get(rid)
    stopped = _fake_job(monkeypatch, rec, 0, "x")
    recorder._fail_silent_live(1000 + 600)
    assert recorder.get(rid)["state"] == "recording" and stopped == []
    recorder._jobs.pop(rid, None)


def test_live_start_max_wait_stays_between_1_and_120(client):
    from app.routes.settings import apply
    for said, kept in (("0", "1"), ("10", "10"), ("500", "120")):
        apply({"live_start_max_wait": said})
        assert db.get_setting("live_start_max_wait") == kept
    assert apply({"live_start_max_wait": "soon"}) == ["live_start_max_wait"]
    apply({"live_start_early": "0"})
    assert db.get_setting("live_start_early") == "0"
    apply({"live_start_early": "1"})
    assert db.get_setting("live_start_early") == "1"


def test_the_recorder_form_saves_the_live_start_settings(client):
    client.post("/settings/recorder", data={"live_start_early": "0",
                                            "live_start_max_wait": "25"})
    assert db.get_setting("live_start_early") == "0"
    assert db.get_setting("live_start_max_wait") == "25"


def test_after_a_restart_the_minute_counts_from_the_new_capture(monkeypatch, client):
    rec = _live_row(30, started=1000)                  # an old row
    stopped = _fake_job(monkeypatch, rec, 0, None, started_at=5000)   # a fresh capture
    recorder._fail_silent_live(5059)
    assert recorder.get(rec["id"])["state"] != "failed" and stopped == []
    recorder._fail_silent_live(5060)
    assert recorder.get(rec["id"])["state"] == "failed"


def test_a_session_that_had_media_is_never_failed_after_a_restart(monkeypatch, client):
    rec = _live_row(30)
    with db.tx() as c:
        c.execute("UPDATE recordings SET bytes = 123456 WHERE id = ?", (rec["id"],))
    # A new Job reads that the session had media; the new capture has none yet.
    job = recorder.Job(recorder.get(rec["id"]))
    assert job.had_media is True
    with db.tx() as c:
        c.execute("UPDATE recordings SET bytes = 0 WHERE id = ?", (rec["id"],))
    job.capture = SimpleNamespace(bytes=0, error=None, box_id=None)
    job.started_at = 1000
    monkeypatch.setitem(recorder._jobs, rec["id"], job)
    recorder._fail_silent_live(1000 + 3600)
    assert recorder.get(rec["id"])["state"] != "failed"
    recorder._jobs.pop(rec["id"], None)


def test_a_new_session_with_no_media_for_a_minute_fails(monkeypatch, client):
    rec = _live_row(30)
    stopped = _fake_job(monkeypatch, rec, 0, "No signal", started_at=1000)
    recorder._fail_silent_live(1060)
    assert recorder.get(rec["id"])["state"] == "failed" and stopped == [rec["id"]]


def test_a_failed_live_row_is_not_a_live_copy(client):
    rec = _live_row(30)
    assert recorder._live_copies() >= 1
    before = recorder._live_copies()
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'failed' WHERE id = ?", (rec["id"],))
    assert recorder._live_copies() == before - 1


def test_two_quick_restarts_never_lower_bytes_or_fail_a_session_that_had_media(
        monkeypatch, client):
    rec = _live_row(30)
    with db.tx() as c:
        c.execute("UPDATE recordings SET bytes = 123456 WHERE id = ?", (rec["id"],))
    for _ in range(2):          # each restart is a new capture counting from zero
        cap = SimpleNamespace(bytes=0, error=None, box_id=None, gaps=[], connected_at=None)
        job = SimpleNamespace(source=None, capture=cap, capturing=True, converter=None,
                              started_at=1000, had_media=False,
                              is_growing=lambda: True, stop=lambda: None)
        monkeypatch.setitem(recorder._jobs, rec["id"], job)
        recorder._watch_running(1000)
        assert recorder.get(rec["id"])["bytes"] == 123456
        job.had_media = bool(recorder.get(rec["id"])["bytes"])
        recorder._fail_silent_live(1000 + 3600)
        assert recorder.get(rec["id"])["state"] != "failed"
    recorder._jobs.pop(rec["id"], None)


def test_a_failed_live_row_nobody_closes_is_removed_in_seconds(client):
    rec = _live_row(30)
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'failed', ended_at = 5000, "
                  "watched_at = 4990 WHERE id = ?", (rec["id"],))
    recorder._close_idle_live(5000 + recorder.FAILED_LIVE_SECONDS - 1)
    assert recorder.get(rec["id"]) is not None, "its player still has time to read it"
    recorder._close_idle_live(5000 + recorder.FAILED_LIVE_SECONDS + 1)
    assert recorder.get(rec["id"]) is None
