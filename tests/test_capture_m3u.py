"""A playlist's stream is read by ffmpeg and appended to broadcast.ts; the
rest of the recorder does not know the difference."""
import json
import logging
import os
import shutil
import time

import pytest

from app import adskip, db, playlist, recorder, tuner
from tests import fake_iptv
from tests.test_adskip import comskip  # noqa: F401  (the stand-in comskip)
from tests.test_recorder import _airing, _until

HERE = os.path.dirname(os.path.abspath(__file__))
SHIM = os.path.join(HERE, "fake_ffmpeg_copyfail.py")


def _real_ffmpeg():
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("no real ffmpeg here")
    return ff


@pytest.fixture(autouse=True)
def in_scratch(tmp_path, monkeypatch):
    """Nothing a stray ffmpeg writes can land in the repo."""
    monkeypatch.chdir(tmp_path)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(recorder, "NO_DATA_SECONDS", 5)
    monkeypatch.setattr(recorder, "PLAYLIST_FIRST_DATA_SECONDS", 5)
    monkeypatch.setattr(recorder, "PLAYLIST_QUIET_SECONDS", 5)


@pytest.fixture
def iptv(monkeypatch):
    """A provider on localhost, the real ffmpeg for the capture, and a
    playlist with a channel for each stream it serves."""
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", _real_ffmpeg())
    db.set_setting("recorder_encoder", "software")
    base, stop, state = fake_iptv.start()
    made = []

    def make(path="/live.ts", vcn="2001", name="Mine", user_agent=None, headers=None,
             max_streams=1, secret=""):
        with db.tx() as c:
            pid = c.execute(
                "INSERT INTO playlists (name, location, max_streams, user_agent, headers, "
                "enabled) VALUES (?, ?, ?, ?, ?, 1)",
                (name, base + "/list.m3u", max_streams, user_agent,
                 json.dumps(headers or {}))).lastrowid
            c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, number, "
                      "vcn, enabled) VALUES (?, 'k1', 'Game One', ?, ?, ?, 1)",
                      (pid, base.replace("http://", f"http://{secret}") + path, vcn, vcn))
        playlist._sync_box(pid)
        made.append(pid)
        return pid

    make.state = state
    yield make
    recorder.shutdown()
    adskip.shutdown()
    stop()


def _go(vcn="2001"):
    rec_id = recorder.book(_airing("a-" + vcn, "g-" + vcn, vcn, int(time.time()) - 60))
    recorder.tick()
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"), 20)
    return rec_id


def _broadcast(rec_id):
    return recorder.broadcast_path(recorder.get(rec_id)["uid"])


def test_a_playlist_recording_appends_to_broadcast_ts(iptv):
    iptv()
    rec_id = _go()
    _until(lambda: os.path.getsize(_broadcast(rec_id)) > 20000)
    with open(_broadcast(rec_id), "rb") as f:
        data = f.read(1880)
    assert data[0] == 0x47 and data[188] == 0x47        # MPEG-TS packets
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["bytes"]))
    assert recorder.get(rec_id)["tuner_box"]


def test_an_hls_playlist_is_copied_too(iptv):
    iptv("/hls/index.m3u8")
    rec_id = _go()
    _until(lambda: os.path.getsize(_broadcast(rec_id)) > 20000)


def test_the_viewing_copy_and_ad_map_still_run(iptv, comskip):  # noqa: F811
    comskip(final=[[10.0, 20.0]])
    iptv()
    rec_id = _go()
    _until(lambda: recorder.view_info(recorder.get(rec_id)["uid"])["segments"] > 0)
    recorder.tick(now=recorder.get(rec_id)["stops_at"] + 1)
    _until(lambda: (recorder.tick() or not recorder.busy(rec_id)), 20)
    adskip.tick()
    _until(lambda: (adskip.tick() or recorder.get(rec_id)["ads_final"] == 1))
    assert db.one("SELECT count(*) AS n FROM ad_breaks WHERE recording_id = ?",
                  (rec_id,))["n"] == 1


def test_a_stream_that_needs_aac_gets_one_retry(iptv, monkeypatch, tmp_path):
    calls = tmp_path / "calls"
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", SHIM)
    monkeypatch.setenv("REAL_FFMPEG", _real_ffmpeg())
    monkeypatch.setenv("FAKE_FFMPEG_CALLS", str(calls))
    iptv("/odd.mkv")
    rec_id = _go()
    _until(lambda: os.path.getsize(_broadcast(rec_id)) > 5000)
    assert calls.read_text().split()[:2] == ["copy", "aac"]
    assert not recorder.get(rec_id)["error"]


def test_a_failure_after_the_retry_is_a_notice_on_the_recording(iptv, monkeypatch, tmp_path):
    calls = tmp_path / "calls"
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", SHIM)
    monkeypatch.setenv("FAKE_FFMPEG_ALWAYS_FAIL", "1")
    monkeypatch.setenv("FAKE_FFMPEG_CALLS", str(calls))
    iptv("/live.ts", name="Sports Pack")
    rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
    recorder.tick()
    rec = _until(lambda: (recorder.tick() or recorder.get(rec_id))["error"]
                 and recorder.get(rec_id))
    assert rec["error"] == "Could not read the playlist stream Sports Pack."
    assert rec["state"] == "scheduled"
    assert calls.read_text().split()[:2] == ["copy", "aac"]


def test_the_url_is_not_in_the_log_or_error(iptv, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", SHIM)
    monkeypatch.setenv("FAKE_FFMPEG_ALWAYS_FAIL", "1")
    iptv("/live.ts", secret="user:hunter2@")
    rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
    recorder.tick()
    rec = _until(lambda: (recorder.tick() or recorder.get(rec_id))["error"]
                 and recorder.get(rec_id))
    time.sleep(0.5)
    everything = caplog.text + str(dict(rec))
    for secret in ("hunter2", "127.0.0.1", "live.ts"):
        assert secret not in everything


def test_a_dead_url_with_the_real_ffmpeg_is_a_notice_too(iptv, caplog):
    caplog.set_level(logging.DEBUG)
    iptv("/fail", secret="user:hunter2@")
    rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
    recorder.tick()
    rec = _until(lambda: (recorder.tick() or recorder.get(rec_id))["error"]
                 and recorder.get(rec_id))
    assert rec["error"] == "Could not read the playlist stream Mine."
    assert "hunter2" not in caplog.text


def test_user_agent_and_headers_are_sent(iptv):
    iptv(user_agent="MyAgent/1.0", headers={"X-Token": "abc123", "Referer": "http://r.example/"})
    rec_id = _go()
    _until(lambda: iptv.state.requests)
    path, got = iptv.state.requests[0]
    low = {k.lower(): v for k, v in got.items()}
    assert low["user-agent"] == "MyAgent/1.0"
    assert low["x-token"] == "abc123" and low["referer"] == "http://r.example/"
    assert rec_id


def test_a_full_playlist_is_said_while_the_recording_waits(iptv):
    pid = iptv(max_streams=1)
    box = db.one("SELECT * FROM tuner_boxes WHERE address = ?", (f"playlist:{pid}",))
    tuner.hold(9999, box["id"], "2001")
    try:
        rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
        recorder.tick()
        rec = recorder.get(rec_id)
        assert rec["state"] == "scheduled"
        assert rec["error"] == "Every stream of this playlist is in use."
    finally:
        tuner.release(9999)
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"), 20)
    _until(lambda: not recorder.get(rec_id)["error"])


def test_a_recording_never_fails_over_between_kinds(monkeypatch, tmp_path):
    hd = {"id": 1, "kind": "hdhr"}
    pl = {"id": 2, "kind": "m3u"}
    rec = recorder.Capture(lambda: [(hd, "u1"), (pl, "u2")], str(tmp_path / "f.ts"), 1)
    seen = []

    def stream(box, url):
        seen.append(box["id"])
        rec._halt.set() if len(seen) >= 3 else None
        return box["id"] == 1 and len(seen) == 1     # the HDHomeRun sent something first
    monkeypatch.setattr(rec, "_stream", stream)
    monkeypatch.setattr(rec._halt, "wait", lambda t: None)
    rec.run()
    assert 2 not in seen


def test_a_dead_stream_is_not_hammered(iptv):
    iptv("/fail")
    rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
    recorder.tick()
    time.sleep(10)
    times = iptv.state.times
    assert 1 <= len(times) <= 3             # 0 s, 3 s, 9 s
    assert all(b - a > 2.5 for a, b in zip(times, times[1:]))
    recorder.tick()
    assert recorder.get(rec_id)["error"]


def test_a_stream_that_never_opened_gets_no_aac_retry(iptv, monkeypatch, tmp_path):
    calls = tmp_path / "calls"
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", SHIM)
    monkeypatch.setenv("FAKE_FFMPEG_NO_OPEN", "1")
    monkeypatch.setenv("FAKE_FFMPEG_CALLS", str(calls))
    iptv("/live.ts")
    rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
    recorder.tick()
    _until(lambda: (recorder.tick() or recorder.get(rec_id))["error"])
    time.sleep(1)
    assert calls.read_text().split() == ["copy"]


def test_a_missing_capture_ffmpeg_leaks_no_url(iptv, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", "/no/such/ffmpeg")
    iptv("/live.ts", secret="user:hunter2@")
    rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
    recorder.tick()
    rec = _until(lambda: (recorder.tick() or recorder.get(rec_id))["error"]
                 and recorder.get(rec_id))
    assert rec["error"] == "Could not read the playlist stream Mine."
    for secret in ("hunter2", "127.0.0.1", "live.ts"):
        assert secret not in caplog.text + str(dict(rec))


def test_the_kind_is_fixed_when_bytes_flowed(monkeypatch, tmp_path):
    hd = {"id": 1, "kind": "hdhr"}
    pl = {"id": 2, "kind": "m3u"}
    cap = recorder.Capture(lambda: [(hd, "u1"), (pl, "u2")], str(tmp_path / "f.ts"), 1)
    seen = []

    def stream(box, url):
        seen.append(box["id"])
        if len(seen) >= 3:
            cap._halt.set()
        return box["id"] == 1             # the first box sends, and the kind is fixed
    monkeypatch.setattr(cap, "_stream", stream)
    monkeypatch.setattr(cap._halt, "wait", lambda t: None)
    cap.run()
    assert 2 not in seen


def test_a_box_that_never_sent_a_byte_does_not_fix_the_kind(monkeypatch, tmp_path):
    hd = {"id": 1, "kind": "hdhr"}
    pl = {"id": 2, "kind": "m3u"}
    cap = recorder.Capture(lambda: [(hd, "u1"), (pl, "u2")], str(tmp_path / "f.ts"), 1)
    seen = []

    def stream(box, url):
        seen.append(box["id"])
        if box["id"] == 2:
            cap._halt.set()
        return box["id"] == 2
    monkeypatch.setattr(recorder.tuner, "reserve", lambda *a: True)
    monkeypatch.setattr(cap, "_vcn", lambda: "")
    monkeypatch.setattr(cap, "_stream", stream)
    monkeypatch.setattr(cap._halt, "wait", lambda t: None)
    cap.run()
    assert seen == [1, 2] and cap._kind == (True,)


def test_capture_argv_whitelists_protocols_and_file_only_for_plain_paths():
    web = recorder._capture_argv("http://h.example/a.ts", False)
    assert web[web.index("-protocol_whitelist") + 1] == "pipe"      # ffmpeg reads stdin only
    rtmp = recorder._capture_argv("rtmp://h.example/live", False)
    got = rtmp[rtmp.index("-protocol_whitelist") + 1].split(",")
    assert "rtmp" in got and "file" not in got and "concat" not in got and "http" not in got
    plain = recorder._capture_argv("/media/a.ts", False)
    assert "file" in plain[plain.index("-protocol_whitelist") + 1].split(",")


def test_a_web_streams_address_and_login_are_not_in_ffmpegs_argv():
    argv = recorder._capture_argv("http://bob:hunter2@h.example/a.ts?token=T0K", True)
    assert not any(x in " ".join(argv) for x in ("hunter2", "T0K", "h.example"))
    assert argv[argv.index("-i") + 1] == "pipe:0"


def test_the_real_process_never_sees_the_login(iptv, monkeypatch):
    """Every Popen the recorder makes, argv inspected, while a recording
    works end to end against a provider that wants the headers."""
    seen = []
    real = recorder.subprocess.Popen

    def spy(args, *a, **k):
        seen.append(list(args))
        return real(args, *a, **k)
    monkeypatch.setattr(recorder.subprocess, "Popen", spy)
    iptv(secret="bob:hunter2@", headers={"X-Token": "HDRTOK99"})
    rec_id = _go()
    _until(lambda: os.path.getsize(_broadcast(rec_id)) > 20000)
    ours = [a for a in seen if "pipe:0" in a and "mpegts" in a]
    assert ours
    flat = " ".join(" ".join(a) for a in seen)
    for secret in ("hunter2", "HDRTOK99", "127.0.0.1", "live.ts"):
        assert secret not in flat
    low = {k.lower(): v for k, v in iptv.state.requests[0][1].items()}
    assert low["x-token"] == "HDRTOK99" and low["authorization"].startswith("Basic ")


def test_login_headers_go_only_to_the_playlists_own_host():
    import threading

    from app import streamfeed
    f = streamfeed.Feeder("http://h.example/a.ts", "UA", {"X-Token": "abc"},
                          "http://h.example/l.m3u", threading.Event())
    assert f._headers_for("http://h.example/a.ts")["X-Token"] == "abc"
    other = f._headers_for("http://cdn.example/a.ts")
    assert "X-Token" not in other and other["User-Agent"] == "UA"
    local = streamfeed.Feeder("http://cdn.example/a.ts", "UA", {"X-Token": "abc"},
                              "/lists/l.m3u", threading.Event())
    assert "X-Token" not in local._headers_for("http://cdn.example/a.ts")


def test_a_non_web_link_with_a_login_is_refused_plainly(monkeypatch, tmp_path):
    with db.tx() as c:
        pid = c.execute("INSERT INTO playlists (name, location, enabled) "
                        "VALUES ('Mine', 'http://h.example/l.m3u', 1)").lastrowid
    box = {"id": 1, "kind": "m3u", "address": f"playlist:{pid}"}
    cap = recorder.Capture(lambda: [], str(tmp_path / "f.ts"), 1)
    ran = []
    monkeypatch.setattr(cap, "_run_ffmpeg", lambda *a, **k: ran.append(a) or (True, True))
    for url in ("rtmp://u:p@h.example/live", "rtsp://h.example/s?token=abc"):
        assert cap._stream_ffmpeg(box, url) is False
        assert cap.error == ("This stream's link carries a login, which CouchElephant "
                             "only accepts over http or https.")
    assert ran == []
    assert cap._stream_ffmpeg(box, "rtmp://h.example/live") is True


def test_a_stream_link_ffmpeg_should_not_open_is_never_run(monkeypatch, tmp_path):
    with db.tx() as c:
        pid = c.execute("INSERT INTO playlists (name, location, enabled) "
                        "VALUES ('Mine', 'http://h.example/l.m3u', 1)").lastrowid
    box = {"id": 1, "kind": "m3u", "address": f"playlist:{pid}"}
    cap = recorder.Capture(lambda: [], str(tmp_path / "f.ts"), 1)
    ran = []
    monkeypatch.setattr(cap, "_run_ffmpeg", lambda *a, **k: ran.append(a) or (True, True))
    assert cap._stream_ffmpeg(box, "file:///etc/passwd") is False
    assert cap._stream_ffmpeg(box, "concat:/etc/passwd|x") is False
    assert ran == []


def test_a_slow_first_answer_is_waited_for_not_hung_up_on(iptv, monkeypatch):
    """A provider behind a proxy can take a while to send its first data. The
    capture waits for it instead of hanging up and making the proxy start
    over (2026-12-18: three hang-ups at 15 s turned a short stall into a
    minute)."""
    monkeypatch.setattr(recorder, "PLAYLIST_FIRST_DATA_SECONDS", 8)
    monkeypatch.setattr(recorder, "PLAYLIST_QUIET_SECONDS", 1)
    iptv("/slow.ts")
    rec_id = _go()
    _until(lambda: os.path.getsize(_broadcast(rec_id)) > 20000)
    asked = [p for p, _ in iptv.state.requests if p == "/slow.ts"]
    assert len(asked) == 1, asked


def test_a_stalled_source_is_reported_and_the_recording_picks_up_again(iptv, monkeypatch):
    """While the source sends nothing the players are told so; when it comes
    back the same recording goes on growing. It never gives up."""
    from app.routes import tv
    monkeypatch.setattr(recorder, "PLAYLIST_QUIET_SECONDS", 2)
    monkeypatch.setattr(recorder, "SOURCE_WAIT_SECONDS", 1)
    iptv("/stall.ts")
    rec_id = _go()
    _until(lambda: os.path.getsize(_broadcast(rec_id)) > 20000)
    assert recorder.source_wait(rec_id) == 0
    assert tv._source_wait(rec_id) == {"source_wait": 0, "source_note": None}

    iptv.state.stall = True
    _until(lambda: recorder.source_wait(rec_id) >= 1, 10)
    said = tv._source_wait(rec_id)
    assert said["source_wait"] >= 1 and "keeps trying" in said["source_note"]
    # Long enough that the capture hangs up and tries again.
    _until(lambda: len([p for p, _ in iptv.state.requests if p == "/stall.ts"]) >= 2, 20)
    assert recorder.get(rec_id)["state"] == "recording"

    size = os.path.getsize(_broadcast(rec_id))
    iptv.state.stall = False
    _until(lambda: os.path.getsize(_broadcast(rec_id)) > size + 20000, 30)
    _until(lambda: recorder.source_wait(rec_id) == 0, 10)
    assert recorder.get(rec_id)["state"] == "recording"
