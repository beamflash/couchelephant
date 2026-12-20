"""The server side of multiview, all of it generic: live TV that refuses at
once when no tuner is free, a smaller copy of a channel, a second size on the
same tuner, who holds each tuner, why a session ended, and how many live
copies the server makes at once.

Driven against the fake HDHomeRun over real HTTP, like test_recorder.py.
"""
import os
import shutil
import subprocess
import threading
import time

import pytest

from app import db, recorder
from app import tuner as tuner_mod
from tests import fake_tuner
from tests.test_recorder import _airing, _until

SIX = [("5.1", "KCTV"), ("9.1", "KMBC"), ("41.1", "KSHB"),
       ("62.1", "KXXX"), ("19.1", "KCPT"), ("50.1", "KPXE")]


@pytest.fixture
def six(tuner, monkeypatch):
    """The fake box with 4 tuners and 6 channels, and no looking for real
    boxes on the network: run outside the container, the app's own discovery
    found a real one and counted its tuners."""
    from app import tunerbox
    monkeypatch.setattr(tunerbox, "broadcast", lambda *a, **k: [])
    tuner.lineup = SIX
    tuner.total = 4
    return tuner


def _live_rows():
    return db.one("SELECT COUNT(*) c FROM recordings WHERE kind = 'live'")["c"]


# ---------- Task 1: refuse at once ----------

def test_a_fifth_session_is_refused_at_once(client, six):
    for vcn in ("5.1", "9.1", "41.1", "62.1"):
        assert client.post(f"/api/tv/live/{vcn}").status_code == 200
    _until(lambda: len(six.live) == 4)
    t = time.time()
    r = client.post("/api/tv/live/19.1")
    assert time.time() - t < 2
    assert r.status_code == 409
    body = r.json()
    assert body["ok"] is False and body["no_tuner"] is True
    assert body["error"] == "No free tuner for 19.1. Every tuner is in use."
    assert _live_rows() == 4
    assert len(six.streams) == 4


def test_four_at_once_before_any_stream_connects_still_refuses_the_fifth(
        client, six):
    """The box says nothing is busy until a stream connects, so a start that
    is still connecting counts as busy."""
    # Silent streams connect and send nothing, so they stay "connecting" for as
    # long as the test needs. With data flowing, a stream is "connected" within
    # milliseconds and a loaded host could drop one before the fifth post.
    six.silent = True
    for vcn in ("5.1", "9.1", "41.1", "62.1"):
        assert client.post(f"/api/tv/live/{vcn}").status_code == 200
    assert client.post("/api/tv/live/19.1").status_code == 409
    _until(lambda: len(six.live) == 4)
    assert _live_rows() == 4


def test_a_stream_that_is_connecting_counts_until_its_tuner_is_held(
        client, six, monkeypatch):
    """A starting stream is counted exactly once. It is held before the box
    is asked, so in the moment before the box lists it a fifth start is still
    refused (1.5.88), and once the box lists it, it is not counted twice
    (1.5.98: a free fourth tuner was refused under load)."""
    six.silent = True
    for vcn in ("5.1", "9.1", "41.1"):
        assert client.post(f"/api/tv/live/{vcn}").status_code == 200
    _until(lambda: len(six.live) == 3)
    seen = []
    real_hold = tuner_mod.hold

    def hold(jid, box_id, vcn):
        out = real_hold(jid, box_id, vcn)
        # Asked right after the hold: the box has not been asked for the
        # stream yet, so it still lists three.
        seen.append((len(six.live), recorder._no_room_for_live("19.1")))
        return out

    monkeypatch.setattr(tuner_mod, "hold", hold)
    assert client.post("/api/tv/live/62.1").status_code == 200
    _until(lambda: seen)
    assert seen[0] == (3, True)


def test_a_stream_the_box_lists_is_not_counted_twice(client, six):
    """Three streams up and listed by the box: the fourth tuner is free."""
    for vcn in ("5.1", "9.1", "41.1"):
        assert client.post(f"/api/tv/live/{vcn}").status_code == 200
    _until(lambda: len(six.live) == 3)
    assert recorder._no_room_for_live("62.1") is False


def test_a_status_read_seconds_ago_does_not_hide_a_full_house(client, six, monkeypatch):
    from app import tunerbox
    monkeypatch.setattr(tunerbox, "STATUS_TTL", 30)
    assert tuner_mod.free() == 4            # read once, and kept for 30 s
    for vcn in ("5.1", "9.1", "41.1", "62.1"):
        assert client.post(f"/api/tv/live/{vcn}").status_code == 200
    _until(lambda: len(six.live) == 4)
    _until(lambda: all(j.capture.box_id for j in recorder._jobs.values()))
    assert client.post("/api/tv/live/19.1").status_code == 409


def test_the_same_channel_joins_with_every_tuner_busy(client, six):
    ids = [client.post(f"/api/tv/live/{v}").json()["recording"]["id"]
           for v in ("5.1", "9.1", "41.1", "62.1")]
    _until(lambda: len(six.live) == 4)
    r = client.post("/api/tv/live/9.1")
    assert r.status_code == 200
    assert r.json()["recording"]["id"] == ids[1]


def test_a_recording_channel_joins_with_every_tuner_busy(client, six):
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "50.1", now - 60))
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    for vcn in ("5.1", "9.1", "41.1"):
        assert client.post(f"/api/tv/live/{vcn}").status_code == 200
    _until(lambda: len(six.live) == 4)
    r = client.post("/api/tv/live/50.1")
    assert r.status_code == 200 and r.json()["recording"]["id"] == rec_id


def test_an_encrypted_channel_still_answers_400_with_why(client, six):
    six.extra = [{"GuideNumber": "105.1", "DRM": 1, "URL": "x"}]
    r = client.post("/api/tv/live/105.1")
    assert r.status_code == 400 and "encrypted" in r.json()["error"]


def test_plex_held_tuners_refuse_too(client, six):
    six.plex_holds = ["5.1", "9.1", "41.1", "62.1"]
    r = client.post("/api/tv/live/19.1")
    assert r.status_code == 409 and r.json()["no_tuner"] is True
    assert _live_rows() == 0
    assert six.streams == []


def test_start_live_raises_no_tuner_for_live(six):
    six.plex_holds = ["5.1", "9.1", "41.1", "62.1"]
    with pytest.raises(recorder.NoTunerForLive, match="No free tuner for 19.1"):
        recorder.start_live("19.1")
    assert isinstance(recorder.NoTunerForLive("x"), tuner_mod.TunerError)


# ---------- Task 2: a smaller copy, and a second size on the same tuner ----------

# Today's commands (1.5.54), saved: an absent height must give exactly these.
TODAY = {('software', False): ['ffmpeg',
                       '-hide_banner',
                       '-loglevel',
                       'error',
                       '-y',
                       '-fflags',
                       '+genpts+discardcorrupt',
                       '-analyzeduration',
                       '1000000',
                       '-probesize',
                       '1000000',
                       '-i',
                       'pipe:0',
                       '-map',
                       '0:v:0',
                       '-map',
                       '0:a:0?',
                       '-map',
                       '0:a:0?',
                       '-fps_mode:v',
                       'passthrough',
                       '-vf',
                       'bwdif=mode=send_frame:deint=interlaced',
                       '-c:v',
                       'libx264',
                       '-preset',
                       'veryfast',
                       '-crf',
                       '21',
                       '-maxrate',
                       '8M',
                       '-bufsize',
                       '16M',
                       '-pix_fmt',
                       'yuv420p',
                       '-g',
                       '999999',
                       '-sc_threshold',
                       '0',
                       '-force_key_frames',
                       'expr:gte(t,if(lt(n_forced,4),n_forced,(n_forced-3)*4))',
                       '-c:a:0',
                       'copy',
                       '-c:a:1',
                       'aac',
                       '-ac:a:1',
                       '2',
                       '-b:a:1',
                       '160k',
                       '-f',
                       'hls',
                       '-hls_time',
                       '4',
                       '-hls_init_time',
                       '1',
                       '-hls_playlist_type',
                       'event',
                       '-hls_flags',
                       'independent_segments+program_date_time',
                       '-hls_segment_filename',
                       '/out/seg%05d.ts',
                       '/out/index.m3u8'],
 ('software', True): ['ffmpeg',
                      '-hide_banner',
                      '-loglevel',
                      'error',
                      '-y',
                      '-fflags',
                      '+genpts+discardcorrupt',
                      '-analyzeduration',
                      '1000000',
                      '-probesize',
                      '1000000',
                      '-i',
                      'pipe:0',
                      '-map',
                      '0:v:0',
                      '-map',
                      '0:a:0?',
                      '-map',
                      '0:a:0?',
                      '-fps_mode:v',
                      'passthrough',
                      '-vf',
                      'bwdif=mode=send_frame:deint=interlaced',
                      '-c:v',
                      'libx264',
                      '-preset',
                      'veryfast',
                      '-crf',
                      '21',
                      '-maxrate',
                      '8M',
                      '-bufsize',
                      '16M',
                      '-pix_fmt',
                      'yuv420p',
                      '-g',
                      '999999',
                      '-sc_threshold',
                      '0',
                      '-force_key_frames',
                      'expr:gte(t,if(lt(n_forced,4),n_forced,(n_forced-3)*4))',
                      '-c:a:0',
                      'copy',
                      '-c:a:1',
                      'aac',
                      '-ac:a:1',
                      '2',
                      '-b:a:1',
                      '160k',
                      '-f',
                      'hls',
                      '-hls_time',
                      '4',
                      '-hls_init_time',
                      '1',
                      '-hls_playlist_type',
                      'event',
                      '-hls_flags',
                      'independent_segments+program_date_time',
                      '-hls_segment_filename',
                      '/out/seg%05d.ts',
                      '/out/index.m3u8'],
 ('vaapi', False): ['ffmpeg',
                    '-hide_banner',
                    '-loglevel',
                    'error',
                    '-y',
                    '-vaapi_device',
                    '/dev/dri/renderD128',
                    '-fflags',
                    '+genpts+discardcorrupt',
                    '-analyzeduration',
                    '1000000',
                    '-probesize',
                    '1000000',
                    '-i',
                    'pipe:0',
                    '-map',
                    '0:v:0',
                    '-map',
                    '0:a:0?',
                    '-map',
                    '0:a:0?',
                    '-fps_mode:v',
                    'passthrough',
                    '-vf',
                    'format=nv12,hwupload',
                    '-c:v',
                    'h264_vaapi',
                    '-rc_mode',
                    'CQP',
                    '-qp',
                    '24',
                    '-g',
                    '999999',
                    '-force_key_frames',
                    'expr:gte(t,if(lt(n_forced,4),n_forced,(n_forced-3)*4))',
                    '-c:a:0',
                    'copy',
                    '-c:a:1',
                    'aac',
                    '-ac:a:1',
                    '2',
                    '-b:a:1',
                    '160k',
                    '-f',
                    'hls',
                    '-hls_time',
                    '4',
                    '-hls_init_time',
                    '1',
                    '-hls_playlist_type',
                    'event',
                    '-hls_flags',
                    'independent_segments+program_date_time',
                    '-hls_segment_filename',
                    '/out/seg%05d.ts',
                    '/out/index.m3u8'],
 ('vaapi', True): ['ffmpeg',
                   '-hide_banner',
                   '-loglevel',
                   'error',
                   '-y',
                   '-vaapi_device',
                   '/dev/dri/renderD128',
                   '-fflags',
                   '+genpts+discardcorrupt',
                   '-analyzeduration',
                   '1000000',
                   '-probesize',
                   '1000000',
                   '-i',
                   'pipe:0',
                   '-filter_complex',
                   '[0:v]format=nv12,hwupload,deinterlace_vaapi=rate=field:auto=1,split[x][y];[x]select=not(mod(n\\,2))[first];[y]select=mod(n\\,2),sidedata=mode=delete:type=A53_CC[second];[first][second]interleave[v]',
                   '-map',
                   '[v]',
                   '-map',
                   '0:a:0?',
                   '-map',
                   '0:a:0?',
                   '-fps_mode:v',
                   'passthrough',
                   '-c:v',
                   'h264_vaapi',
                   '-rc_mode',
                   'CQP',
                   '-qp',
                   '24',
                   '-g',
                   '999999',
                   '-force_key_frames',
                   'expr:gte(t,if(lt(n_forced,4),n_forced,(n_forced-3)*4))',
                   '-c:a:0',
                   'copy',
                   '-c:a:1',
                   'aac',
                   '-ac:a:1',
                   '2',
                   '-b:a:1',
                   '160k',
                   '-f',
                   'hls',
                   '-hls_time',
                   '4',
                   '-hls_init_time',
                   '1',
                   '-hls_playlist_type',
                   'event',
                   '-hls_flags',
                   'independent_segments+program_date_time',
                   '-hls_segment_filename',
                   '/out/seg%05d.ts',
                   '/out/index.m3u8']}


def test_absent_height_is_todays_command_byte_for_byte(monkeypatch):
    monkeypatch.setattr(recorder, "FFMPEG", "ffmpeg")
    for (enc, laced), want in TODAY.items():
        got = recorder.convert_args(enc, "/out", laced, surround=True, quick_probe=1000000)
        assert got == want, (enc, laced)
        assert recorder.convert_args(enc, "/out", laced, surround=True,
                                     quick_probe=1000000, height=None) == want


def test_a_height_scales_on_each_path(monkeypatch):
    monkeypatch.setattr(recorder, "FFMPEG", "ffmpeg")
    soft = recorder.convert_args("software", "/out", True, height=360)
    assert soft[soft.index("-vf") + 1] == (
        "bwdif=mode=send_frame:deint=interlaced,scale=-2:'min(ih,360)'")
    prog = recorder.convert_args("vaapi", "/out", False, height=540)
    assert prog[prog.index("-vf") + 1] == "format=nv12,hwupload,scale_vaapi=w=-2:h=540"
    laced = recorder.convert_args("vaapi", "/out", True, height=720)
    graph = laced[laced.index("-filter_complex") + 1]
    assert graph == recorder.VAAPI_CAPTIONS_ONCE + ";[v]scale_vaapi=w=-2:h=720[o]"
    assert laced[laced.index("-filter_complex") + 3] == "[o]"
    # Quality settings unchanged.
    assert "-crf" in soft and "21" in soft
    assert prog[prog.index("-qp") + 1] == "24"


def test_height_rounds_up_to_a_step():
    for asked, want in (("300", 360), ("360", 360), ("361", 540), ("700", 720),
                        ("721", None), ("1080", None), ("240", 360), ("", None)):
        assert recorder.live_height(asked) == want, asked


def test_height_out_of_range_is_400(client, six):
    for bad in ("239", "1081", "x", "540.5"):
        with pytest.raises(ValueError):
            recorder.live_height(bad)
        r = client.post("/api/tv/live/5.1", data={"height": bad})
        assert r.status_code == 400, bad
    assert _live_rows() == 0


def _segments(rec_id):
    return recorder.view_info(recorder.get(rec_id)["uid"])["segments"]


def test_one_channel_at_two_sizes_is_one_tuner(client, six):
    full = client.post("/api/tv/live/5.1").json()["recording"]
    _until(lambda: six.live == ["5.1"])
    free = tuner_mod.free()
    small = client.post("/api/tv/live/5.1", data={"height": "540"}).json()["recording"]
    assert small["id"] != full["id"]
    assert small["height"] == 540 and full["height"] is None
    _until(lambda: _segments(small["id"]) > 0)
    assert six.streams == ["5.1"]
    assert tuner_mod.free() == free
    assert recorder.get(small["id"])["live_source"] == full["id"]
    # The same size again joins the follower.
    again = client.post("/api/tv/live/5.1", data={"height": "500"}).json()["recording"]
    assert again["id"] == small["id"]


def test_a_follower_starts_at_the_live_end(six):
    holder = recorder.start_live("5.1")
    _until(lambda: _segments(holder) > 0)
    time.sleep(20)
    follower = recorder.start_live("5.1", height=360)
    _until(lambda: _segments(follower))
    # The stand-in ffmpeg cuts a segment per read, not per 4 seconds, so the
    # check is on what the first look holds: a moment, not the 20 seconds.
    view = recorder.view_dir(recorder.get(follower)["uid"])
    held = sum(os.path.getsize(os.path.join(view, f)) for f in os.listdir(view)
               if f.endswith(".ts"))
    whole = os.path.getsize(recorder.broadcast_path(recorder.get(holder)["uid"]))
    assert held < whole / 5, (held, whole)


def test_stopping_the_holder_keeps_the_follower_playing(client, six):
    holder = recorder.start_live("5.1")
    _until(lambda: six.live == ["5.1"])
    follower = recorder.start_live("5.1", height=360)
    _until(lambda: _segments(follower) > 0)
    hold_uid = recorder.get(holder)["uid"]
    fol_uid = recorder.get(follower)["uid"]
    recorder.stop_live(holder)
    before = _segments(follower)
    time.sleep(10)
    assert _segments(follower) > before, "the follower stopped growing"
    assert six.live == ["5.1"], "the kept holder still holds the tuner"
    assert client.get("/api/tv/tuners").json()["free"] == 3
    # The kept holder is not closed for being idle.
    recorder.tick(now=int(time.time()) + recorder.LIVE_IDLE_SECONDS + 5)
    recorder.watching(follower, paused=False)
    assert recorder.get(holder) is not None
    recorder.stop_live(follower)
    t = time.time()
    _until(lambda: not six.live, seconds=3)
    assert time.time() - t < 3
    assert recorder.get(holder) is None and recorder.get(follower) is None
    assert not os.path.exists(recorder.rec_dir(hold_uid))
    assert not os.path.exists(recorder.rec_dir(fol_uid))


def test_joining_a_kept_holder_at_its_own_size_restarts_its_copy(six):
    holder = recorder.start_live("5.1")
    _until(lambda: six.live == ["5.1"])
    follower = recorder.start_live("5.1", height=360)
    _until(lambda: _segments(follower) > 0)
    recorder.stop_live(holder)
    assert not os.path.exists(recorder.view_dir(recorder.get(holder)["uid"]))
    assert recorder.start_live("5.1") == holder
    _until(lambda: _segments(holder) > 0)
    assert holder not in recorder._kept


def test_a_recording_channel_is_joined_at_full_size(client, six):
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "5.1", now - 60))
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    r = client.post("/api/tv/live/5.1", data={"height": "360"}).json()["recording"]
    assert r["id"] == rec_id and r["height"] is None
    assert six.streams == ["5.1"]


def test_make_room_ends_holder_and_followers_never_the_recording(six):
    six.total = 1
    holder = recorder.start_live("9.1", "News")
    _until(lambda: six.live == ["9.1"])
    follower = recorder.start_live("9.1", height=540)
    _until(lambda: _segments(follower) > 0)
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "5.1", now - 60))
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    assert recorder.get(holder) is None and recorder.get(follower) is None
    assert recorder.get(rec_id)["state"] == "recording"
    _until(lambda: six.live == ["5.1"])


def test_an_idle_follower_ends_and_takes_a_kept_holder_with_it(six):
    holder = recorder.start_live("5.1")
    _until(lambda: six.live == ["5.1"])
    follower = recorder.start_live("5.1", height=360)
    _until(lambda: _segments(follower) > 0)
    recorder.stop_live(holder)
    recorder.watching(follower, paused=False)
    recorder.tick(now=int(time.time()) + recorder.LIVE_IDLE_SECONDS + 5)
    assert recorder.get(follower) is None
    assert recorder.get(holder) is None
    _until(lambda: not six.live)
    assert not recorder._jobs


def _real_ffmpeg(monkeypatch):
    monkeypatch.setattr(recorder, "FFMPEG", shutil.which("ffmpeg"))
    monkeypatch.setattr(recorder, "FFPROBE", shutil.which("ffprobe"))
    monkeypatch.setattr(fake_tuner, "VIDEO", True)
    monkeypatch.setattr(fake_tuner, "SIZE", "1280x720")


def _first_segment_height(rec_id):
    view = recorder.view_dir(recorder.get(rec_id)["uid"])
    seg = os.path.join(view, "seg00000.ts")
    out = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=height", "-of", "default=nw=1:nk=1", seg],
                         capture_output=True, text=True, timeout=30).stdout
    return int(out.split()[0])


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")
def test_height_makes_a_smaller_copy(monkeypatch, six):
    _real_ffmpeg(monkeypatch)
    rec_id = recorder.start_live("5.1", height=360)
    _until(lambda: _segments(rec_id) > 1, seconds=60)
    assert _first_segment_height(rec_id) == 360


@pytest.mark.slow
@pytest.mark.skipif(not os.path.exists("/dev/dri/renderD128") or not shutil.which("ffmpeg"),
                    reason="no graphics chip to encode on")
def test_vaapi_scales_on_the_chip(monkeypatch, six):
    _real_ffmpeg(monkeypatch)
    monkeypatch.setattr(recorder, "_vaapi", None)
    db.set_setting("recorder_encoder", "auto")
    if recorder.encoder() != "vaapi":
        pytest.skip("the chip does not encode here")
    rec_id = recorder.start_live("5.1", height=540)
    _until(lambda: _segments(rec_id) > 1, seconds=60)
    assert _first_segment_height(rec_id) == 540


# ---------- Task 3: who holds each tuner, why a session ended, a fast free ----------

def _ours(client):
    return [t for b in client.get("/api/tv/tuners").json()["boxes"]
            for t in b["tuners"] if t["state"] == "ours"]


def test_ours_lines_name_session_channel_and_kind(client, six):
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "9.1", now - 60, title="Chiefs at Bills"))
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    live = recorder.start_live("5.1")
    _until(lambda: len(six.live) == 2)
    _until(lambda: len(_ours(client)) == 2)
    lines = {t["vcn"]: t for t in _ours(client)}
    assert lines["5.1"]["session"] == str(live) and lines["5.1"]["kind"] == "live"
    assert lines["9.1"]["session"] == str(rec_id) and lines["9.1"]["kind"] == "recording"
    assert lines["9.1"]["label"] == "Recording: Chiefs at Bills"


def test_followers_hold_no_line(client, six):
    holder = recorder.start_live("5.1")
    _until(lambda: six.live == ["5.1"])
    follower = recorder.start_live("5.1", height=360)
    _until(lambda: _segments(follower) > 0)
    _until(lambda: len(_ours(client)) == 1)
    assert [t["session"] for t in _ours(client)] == [str(holder)]


def test_four_sessions_then_all_stopped_free_is_back_within_5_s(client, six):
    ids = [client.post(f"/api/tv/live/{v}").json()["recording"]["id"]
           for v in ("5.1", "9.1", "41.1", "62.1")]
    _until(lambda: client.get("/api/tv/tuners").json()["free"] == 0)
    t = time.time()
    for i in ids:
        assert client.post(f"/api/tv/live/{i}/stop").json()["ok"]
    _until(lambda: client.get("/api/tv/tuners").json()["free"] == 4, seconds=5)
    assert time.time() - t < 5


def test_stop_frees_the_box_tuner_within_3_s(six):
    live = recorder.start_live("5.1")
    _until(lambda: six.live == ["5.1"])
    t = time.time()
    recorder.stop_live(live)
    assert time.time() - t < 3, "the stop held its caller"
    _until(lambda: not six.live, seconds=3)


@pytest.mark.slow
def test_nine_sessions_at_360_leave_nothing(tuner, monkeypatch):
    from app import tunerbox
    monkeypatch.setattr(tunerbox, "broadcast", lambda *a, **k: [])
    tuner.total = 9
    tuner.lineup = [(f"{n}.1", f"K{n:03d}") for n in range(2, 11)]
    ids = [recorder.start_live(f"{n}.1", height=360) for n in range(2, 11)]
    _until(lambda: len(tuner.live) == 9)
    _until(lambda: all(_segments(i) > 0 for i in ids))
    convs = [recorder._jobs[i].converter for i in ids]
    uids = [recorder.get(i)["uid"] for i in ids]
    for i in ids:
        recorder.stop_live(i)
    assert not recorder._jobs
    _until(lambda: all(c.proc.poll() is not None for c in convs))
    assert not any(os.path.exists(recorder.rec_dir(u)) for u in uids)
    _until(lambda: not tuner.live, seconds=3)


def test_a_recording_due_with_four_tiles_open_ends_one_live_session(client, six):
    ids = [client.post(f"/api/tv/live/{v}").json()["recording"]["id"]
           for v in ("5.1", "9.1", "41.1", "62.1")]
    _until(lambda: len(six.live) == 4)
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "19.1", now - 60, title="Chiefs at Bills"))
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    gone = [i for i in ids if recorder.get(i) is None]
    assert len(gone) == 1
    r = client.post(f"/api/tv/live/{gone[0]}/keepalive")
    assert r.status_code == 404
    assert r.json()["error"] == "Ended: a recording of Chiefs at Bills needed this tuner."
    for i in ids:
        if i not in gone:
            assert client.post(f"/api/tv/live/{i}/keepalive").status_code == 200


def test_idle_and_12_hour_reasons(client, six):
    idle = recorder.start_live("5.1")
    recorder.watching(idle, paused=False)
    recorder.tick(now=int(time.time()) + recorder.LIVE_IDLE_SECONDS + 5)
    r = client.post(f"/api/tv/live/{idle}/keepalive")
    assert (r.status_code, r.json()["error"]) == (404, "Ended: nobody was watching it.")
    long = recorder.start_live("9.1")
    _until(lambda: six.live == ["9.1"])
    recorder._set(long, stops_at=int(time.time()) - 1)
    recorder.watching(long, paused=False)
    recorder.tick()
    r = client.post(f"/api/tv/live/{long}/keepalive")
    assert (r.status_code, r.json()["error"]) == (404, "Ended: live TV stops after 12 hours.")


def test_no_reason_after_10_minutes_is_the_old_text(client, six):
    idle = recorder.start_live("5.1")
    recorder.watching(idle, paused=False)
    recorder.tick(now=int(time.time()) + recorder.LIVE_IDLE_SECONDS + 5)
    why, at = recorder._ended_why[idle]
    recorder._ended_why[idle] = (why, at - 601)
    r = client.post(f"/api/tv/live/{idle}/keepalive")
    assert (r.status_code, r.json()["error"]) == (404, "That session has ended.")
    # A player that stopped it itself hears the old text too.
    other = recorder.start_live("9.1")
    recorder.stop_live(other)
    assert client.post(f"/api/tv/live/{other}/keepalive").json()["error"] == \
        "That session has ended."


# ---------- Task 4: how many live copies, and the LAN test streams ----------

def test_the_limit_refuses_a_new_copy_with_its_words(client, six):
    db.set_setting("live_copies_max", "2")
    assert client.post("/api/tv/live/5.1").status_code == 200
    assert client.post("/api/tv/live/9.1", data={"height": "360"}).status_code == 200
    r = client.post("/api/tv/live/41.1")
    assert r.status_code == 409
    assert r.json() == {"ok": False, "no_tuner": False, "error":
                        "This server is already making 2 live channels. Remove a tile first."}
    # A second size of a channel on screen is a copy too.
    assert client.post("/api/tv/live/5.1", data={"height": "540"}).status_code == 409
    assert _live_rows() == 2


def test_a_join_is_not_counted(client, six):
    db.set_setting("live_copies_max", "1")
    first = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    assert client.post("/api/tv/live/5.1").json()["recording"]["id"] == first
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "9.1", now - 60))
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    assert client.post("/api/tv/live/9.1").json()["recording"]["id"] == rec_id


def test_feeds_is_said_only_from_1_to_8(client, six):
    for setting, want in (("0", None), ("1", 1), ("4", 4), ("8", 8), ("9", None)):
        db.set_setting("live_copies_max", setting)
        assert client.get("/api/tv/tuners").json()["feeds"] == want, setting


def test_live_copies_max_bounds(client):
    from app.routes import settings
    for said, kept in (("-3", "0"), ("4", "4"), ("12", "9")):
        assert settings.apply({"live_copies_max": said}) == []
        assert db.get_setting("live_copies_max") == kept
    assert settings.apply({"live_copies_max": "many"}) == ["live_copies_max"]
    assert db.get_setting("live_copies_max") == "9"
    assert db.get_setting("live_copies_max") is not None


def _probe(url, entries):
    return subprocess.run([shutil.which("ffprobe"), "-v", "error", "-select_streams", "v:0",
                           "-read_intervals", "%+#30", "-show_entries", entries,
                           "-of", "default=nw=1", url],
                          capture_output=True, text=True, timeout=60).stdout


@pytest.mark.slow
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")
def test_teststream_playlist_has_9_channels_that_play(tmp_path):
    import threading
    import urllib.request

    from scripts import teststream_server
    srv = teststream_server.serve(0, 4, str(tmp_path), host="127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        text = urllib.request.urlopen(base + "/playlist.m3u", timeout=10).read().decode()
        from app import playlist
        rows = list(playlist.parse(text.splitlines()))
        assert [r["chno"] for r in rows] == [f"900.{n}" for n in range(1, 10)]
        one = _probe(base + "/stream/900.1", "stream=height,field_order")
        assert "height=1080" in one and "progressive" not in one
        two = _probe(base + "/stream/900.2", "stream=height,field_order")
        assert "height=720" in two and "field_order=tt" not in two
    finally:
        srv.shutdown()
        srv.server_close()


def test_rapid_m3u_starts_do_not_double_count_connecting(client, six, monkeypatch, tmp_path):
    """Reserved M3U streams are already counted by tuner.free; _connecting must
    not subtract them a second time while ffmpeg has not emitted bytes yet."""
    import threading

    from app import playlist

    gate = threading.Event()

    def slow_stream_ffmpeg(self, box, url):
        gate.wait(timeout=5)
        return False

    monkeypatch.setattr(recorder.Capture, "_stream_ffmpeg", slow_stream_ffmpeg)
    m3u = tmp_path / "ten.m3u"
    lines = ["#EXTM3U"]
    for n in range(1, 11):
        lines.append(f'#EXTINF:-1 tvg-id="t-{n}" tvg-chno="900.{n}" tvg-name="T{n}",T{n}')
        lines.append(f"http://127.0.0.1:9/stream/{n}")
    m3u.write_text("\n".join(lines) + "\n")
    now = int(time.time())
    with db.connect() as c:
        c.execute("DELETE FROM tuner_boxes")
        c.execute("INSERT INTO playlists (name, location, hours, max_streams, enabled, added_at) "
                  "VALUES (?,?,?,?,1,?)", ("Nine", str(m3u), 24, 9, now))
    pid = db.one("SELECT id FROM playlists ORDER BY id DESC LIMIT 1")["id"]
    assert playlist.refresh(pid)["ok"]
    ids = []
    try:
        for n in range(1, 10):
            ids.append(recorder.start_live(f"900.{n}"))
            _until(lambda i=ids[-1]: i in tuner_mod._holds, seconds=2)
        assert len(ids) == 9
        with pytest.raises(recorder.NoTunerForLive):
            recorder.start_live("900.10")
    finally:
        gate.set()
        for i in ids:
            recorder.stop_live(i)


def test_start_live_does_not_join_in_progress_plex_recording(client, six):
    """start_live must ignore in-progress recorded_by='plex' rows and open a
    live CouchElephant session instead of joining Plex's recording."""
    now = int(time.time())
    with db.tx() as c:
        cur = c.execute(
            """INSERT INTO recordings
               (uid, kind, state, recorded_by, title, channel_vcn, begins_at, ends_at,
                starts_at, stops_at, source, created_at, updated_at)
               VALUES (?, 'recording', 'recording', 'plex', 'Plex Show', '5.1',
                       ?, ?, ?, ?, 'plex', ?, ?)""",
            ("plexrec51", now - 60, now + 1800, now - 60, now + 1800, now, now),
        )
        plex_id = cur.lastrowid
    live_id = recorder.start_live("5.1")
    try:
        assert live_id != plex_id
        rec = recorder.get(live_id)
        assert rec["kind"] == "live"
        assert rec["recorded_by"] == "couchelephant"
    finally:
        recorder.stop_live(live_id)


# ---------- a start the player takes back ----------

def _held_start(monkeypatch):
    """The next start makes its row and tune, then waits to answer until the
    returned event is set: a start still under way when the player left."""
    import threading
    made, go = threading.Event(), threading.Event()
    real = recorder.start_live

    def start_live(*a, **k):
        rec_id = real(*a, **k)
        if not made.is_set():
            made.set()
            assert go.wait(30)
        return rec_id
    monkeypatch.setattr(recorder, "start_live", start_live)
    return made, go


def _start_in_background(client, vcn, token, headers=None):
    import threading
    out = {}

    def run():
        out["r"] = client.post(f"/api/tv/live/{vcn}", data={"token": token},
                               headers=headers or {})
    t = threading.Thread(target=run)
    t.start()
    return t, out


def _paired(client):
    from tests.test_tv_api import _pair
    return {**_pair(client), "X-Forwarded-Proto": "https"}


def test_a_start_canceled_while_it_tunes_leaves_no_session(client, six, monkeypatch):
    six.silent = True                       # a tune that never gets media
    tv = _paired(client)
    made, go = _held_start(monkeypatch)
    t, out = _start_in_background(client, "5.1", "tile-1", tv)
    assert made.wait(10)
    assert _live_rows() == 1                # the row is made; no answer yet
    r = client.post("/api/tv/live/cancel", data={"token": "tile-1"}, headers=tv)
    assert r.status_code == 200 and r.json() == {"ok": True}
    go.set()
    t.join(30)
    assert out["r"].status_code == 410
    assert _live_rows() == 0
    assert not recorder._jobs


def test_a_cancel_before_the_row_is_made_still_ends_it(client, six, monkeypatch):
    import threading

    from app import tuner as tuner_mod
    six.silent = True
    tv = _paired(client)
    asked, go = threading.Event(), threading.Event()
    real = tuner_mod.check

    def check(vcn, *a, **k):
        asked.set()
        assert go.wait(30)
        return real(vcn, *a, **k)
    monkeypatch.setattr(tuner_mod, "check", check)
    t, out = _start_in_background(client, "5.1", "tile-2", tv)
    assert asked.wait(10)
    assert _live_rows() == 0
    client.post("/api/tv/live/cancel", data={"token": "tile-2"}, headers=tv)
    go.set()
    t.join(30)
    assert out["r"].status_code == 410
    assert _live_rows() == 0 and not recorder._jobs


def test_a_cancel_after_the_start_landed_ends_it_at_once(client, six):
    tv = _paired(client)
    r = client.post("/api/tv/live/5.1", data={"token": "tile-3"}, headers=tv)
    assert r.status_code == 200
    _until(lambda: six.live == ["5.1"])
    client.post("/api/tv/live/cancel", data={"token": "tile-3"}, headers=tv)
    assert _live_rows() == 0 and not recorder._jobs
    _until(lambda: not six.live)


def test_a_cancel_never_ends_a_session_another_player_joined(client, six, monkeypatch):
    tv = _paired(client)
    made, go = _held_start(monkeypatch)
    t, out = _start_in_background(client, "5.1", "first", tv)
    assert made.wait(10)
    go.set()
    # The second player joins in the gap, before the first one leaves.
    other = client.post("/api/tv/live/5.1", data={"token": "second"}, headers=tv)
    t.join(30)
    first = out["r"].json()["recording"]["id"]
    assert other.json()["recording"]["id"] == first
    client.post("/api/tv/live/cancel", data={"token": "first"}, headers=tv)
    assert _live_rows() == 1 and recorder.get(int(first)) is not None
    # Both of this device's starts canceled: nobody watches, so it ends
    # rather than sit with no owner until the pause limit.
    client.post("/api/tv/live/cancel", data={"token": "second"}, headers=tv)
    assert _live_rows() == 0


def test_a_canceled_join_ends_nothing(client, six):
    tv = _paired(client)
    first = client.post("/api/tv/live/5.1", data={"token": "a"}, headers=tv).json()
    client.post("/api/tv/live/cancel", data={"token": "b"}, headers=tv)
    r = client.post("/api/tv/live/5.1", data={"token": "b"}, headers=tv)
    assert r.status_code == 410
    assert recorder.get(int(first["recording"]["id"])) is not None


def test_start_tokens_are_bounded(monkeypatch):
    monkeypatch.setattr(recorder, "START_TOKENS_MAX", 5)
    for i in range(20):
        recorder.cancel_live_start(f"t{i}")
    assert list(recorder._start_canceled) == [("", f"t{i}") for i in range(15, 20)]
    # Two minutes on, a cancel is forgotten.
    recorder._start_canceled[("", "t15")] = (time.monotonic()
                                             - recorder.START_TOKEN_SECONDS - 1)
    recorder.cancel_live_start("last")
    assert ("", "t15") not in recorder._start_canceled
    assert ("", "last") in recorder._start_canceled


def test_an_old_app_without_a_token_starts_as_before(client, six):
    r = client.post("/api/tv/live/5.1")
    assert r.status_code == 200 and _live_rows() == 1
    assert client.post("/api/tv/live/cancel").json() == {"ok": True}
    assert _live_rows() == 1


def test_a_stopped_holder_kept_for_a_follower_is_the_followers_tuner(client, six):
    holder = recorder.start_live("5.1")
    _until(lambda: six.live == ["5.1"])
    follower = recorder.start_live("5.1", height=360)
    _until(lambda: _segments(follower) > 0)
    client.post(f"/api/tv/live/{holder}/stop")
    assert holder in recorder._kept
    # Its viewer is gone: the tuner shows the follower's session, and the
    # stopped one is over for its own player.
    lines = [t for b in client.get("/api/tv/tuners").json()["boxes"]
             for t in b["tuners"] if t["state"] == "ours"]
    assert [t["session"] for t in lines] == [str(follower)]
    assert client.post(f"/api/tv/live/{holder}/keepalive").status_code == 404
    assert _segments(follower) > 0
    assert client.post(f"/api/tv/live/{follower}/keepalive").status_code == 200


def test_a_resize_survives_the_old_sizes_cancel_and_stop(client, six):
    # A multiview tile moves from 360 to 720 with a new start token, then the
    # old start is canceled and its session stopped: the 720 one plays on.
    tv = _paired(client)
    small = client.post("/api/tv/live/5.1", data={"height": "360", "token": "t1"},
                        headers=tv).json()["recording"]["id"]
    _until(lambda: _segments(int(small)) > 0)
    big = client.post("/api/tv/live/5.1", data={"height": "720", "token": "t2"},
                      headers=tv).json()["recording"]["id"]
    assert big != small
    _until(lambda: _segments(int(big)) > 0)
    client.post("/api/tv/live/cancel", data={"token": "t1"}, headers=tv)
    client.post(f"/api/tv/live/{small}/stop", headers=tv)
    assert recorder.get(int(big)) is not None
    assert client.post(f"/api/tv/live/{big}/keepalive", headers=tv).status_code == 200
    before = _segments(int(big))
    _until(lambda: _segments(int(big)) > before)
    # Back to 360: the kept holder restarts for this start alone, and the
    # 720 one's stop leaves it playing.
    again = client.post("/api/tv/live/5.1", data={"height": "360", "token": "t3"},
                        headers=tv).json()["recording"]["id"]
    assert again == small
    client.post(f"/api/tv/live/{big}/stop", headers=tv)
    assert recorder.get(int(small)) is not None
    assert client.post(f"/api/tv/live/{small}/keepalive", headers=tv).status_code == 200


# ---------- two devices on one row ----------

def test_one_devices_stop_leaves_a_row_another_device_joined(client, six):
    den, kitchen = _paired(client), _paired(client)
    first = client.post("/api/tv/live/5.1", headers=den).json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])
    joined = client.post("/api/tv/live/5.1", headers=kitchen).json()["recording"]["id"]
    assert joined == first
    client.post(f"/api/tv/live/{first}/stop", headers=den)
    assert recorder.get(int(first)) is not None, "the other device still watches it"
    assert client.post(f"/api/tv/live/{first}/keepalive", data={"paused": "0"},
                       headers=kitchen).status_code == 200
    # The last device's stop ends it and frees the tuner.
    client.post(f"/api/tv/live/{first}/stop", headers=kitchen)
    assert recorder.get(int(first)) is None
    _until(lambda: not six.live)


def test_a_stop_ends_the_row_when_the_other_device_went_quiet(client, six):
    den, kitchen = _paired(client), _paired(client)
    first = client.post("/api/tv/live/5.1", headers=den).json()["recording"]["id"]
    client.post("/api/tv/live/5.1", headers=kitchen)
    client.post(f"/api/tv/live/{first}/keepalive", data={"paused": "0"}, headers=den)
    # The kitchen's keepalive is stale: it left without a stop.
    who = next(k for k in recorder._holders[int(first)] if k != _key(den))
    recorder._holders[int(first)][who] -= recorder.LIVE_IDLE_SECONDS + 5
    client.post(f"/api/tv/live/{first}/stop", headers=den)
    assert recorder.get(int(first)) is None


def _key(headers):
    from app.routes.tv import _hash
    return "dev:" + _hash(headers["Authorization"][7:])[:16]


# ---------- start tokens are each device's own ----------

def test_a_cancel_from_one_device_never_takes_back_anothers_start(client, six):
    den, kitchen = _paired(client), _paired(client)
    # Both apps happen to name their start the same; only the den left.
    client.post("/api/tv/live/cancel", data={"token": "tile-1"}, headers=den)
    r = client.post("/api/tv/live/5.1", data={"token": "tile-1"}, headers=kitchen)
    assert r.status_code == 200, r.text
    assert _live_rows() == 1
    # And the den's cancel of a landed start never ends the kitchen's row.
    client.post("/api/tv/live/cancel", data={"token": "tile-1"}, headers=den)
    assert _live_rows() == 1


def test_a_cancel_after_a_failed_start_does_not_linger(client, six):
    tv = _paired(client)
    # A start refused before it made anything, then the player leaves.
    r = client.post("/api/tv/live/5.1", data={"token": "gone", "height": "9999"},
                    headers=tv)
    assert r.status_code == 400
    client.post("/api/tv/live/cancel", data={"token": "gone"}, headers=tv)
    assert not recorder._start_canceled
    # The same token later is a new start, not one taken back.
    assert client.post("/api/tv/live/5.1", data={"token": "gone"},
                       headers=tv).status_code == 200


def test_a_start_that_breaks_clears_its_cancel_and_its_row(client, six, monkeypatch):
    tv = _paired(client)
    made, go = threading.Event(), threading.Event()
    real = recorder.start_live

    def start_live(*a, **k):
        real(*a, **k)
        made.set()
        assert go.wait(30)
        raise RuntimeError("broke after making its row")
    monkeypatch.setattr(recorder, "start_live", start_live)
    out = {}

    def run():
        try:
            out["r"] = client.post("/api/tv/live/5.1", data={"token": "t"}, headers=tv)
        except RuntimeError as e:
            out["e"] = e
    t = threading.Thread(target=run)
    t.start()
    assert made.wait(10)
    client.post("/api/tv/live/cancel", data={"token": "t"}, headers=tv)
    go.set()
    t.join(30)
    assert "e" in out
    assert not recorder._start_canceled
    assert _live_rows() == 0


def test_a_join_canceled_before_it_played_does_not_keep_the_row(client, six):
    """The kitchen taps the channel the den watches and leaves before it
    plays. Its cancel lets go of the row, so the den's Stop ends it and the
    tuner is free at once (review of 1.5.99)."""
    den, kitchen = _paired(client), _paired(client)
    first = client.post("/api/tv/live/5.1", headers=den).json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])
    r = client.post("/api/tv/live/5.1", data={"token": "k1"}, headers=kitchen)
    assert r.json()["recording"]["id"] == first
    client.post("/api/tv/live/cancel", data={"token": "k1"}, headers=kitchen)
    client.post(f"/api/tv/live/{first}/stop", headers=den)
    assert recorder.get(int(first)) is None


def test_the_owners_cancel_ends_a_row_its_joiner_already_left(client, six):
    """The den starts, the kitchen joins and stops, then the den's start is
    canceled: nobody watches, so the row ends instead of waiting out the
    pause limit with no owner."""
    den, kitchen = _paired(client), _paired(client)
    first = client.post("/api/tv/live/5.1", data={"token": "d1"},
                        headers=den).json()["recording"]["id"]
    r = client.post("/api/tv/live/5.1", headers=kitchen)
    assert r.json()["recording"]["id"] == first
    client.post(f"/api/tv/live/{first}/stop", headers=kitchen)
    assert recorder.get(int(first)) is not None       # the den still has it
    client.post("/api/tv/live/cancel", data={"token": "d1"}, headers=den)
    assert recorder.get(int(first)) is None
