"""The owner's rule: a recording, or a live session someone watches, never
just stops while its source could come back. These are the paths that used to
stop for good: a viewing copy out of retries, a copy that died with no error,
a capture thread that slipped, a playlist start called failed too soon, and
one tick step that tripped the ones after it."""
import os
import sqlite3
import time
from types import SimpleNamespace

from app import db, recorder, tunerbox
from app import tuner as tuner_mod
from tests.test_recorder import _airing, _until


def _recording_now(vcn="5.1"):
    now = int(time.time())
    rec_id = recorder.book(_airing("a-" + vcn, "g-" + vcn, vcn, now - 60))
    recorder.tick()
    return rec_id, _until(lambda: recorder._jobs.get(rec_id))


def _size(rec_id):
    try:
        return os.path.getsize(recorder.broadcast_path(recorder.get(rec_id)["uid"]))
    except OSError:
        return 0


def test_a_copy_out_of_retries_is_started_again_while_the_recording_grows(
        tuner, monkeypatch):
    monkeypatch.setenv("FAKE_FFMPEG_FAIL", "1")
    rec_id, job = _recording_now()
    # Every quick try fails.
    while job.convert_starts <= recorder.CONVERT_RETRIES:
        _until(lambda: job.converter.failed())
        recorder.tick()
    _until(lambda: job.converter.failed())
    starts = job.convert_starts
    recorder.tick()
    assert job.convert_starts == starts, "a pause before the next try, not a storm"
    # The recording itself never stopped growing.
    grown = _size(rec_id)
    _until(lambda: _size(rec_id) > grown)
    # The trouble clears; after the pause the copy is made again.
    monkeypatch.delenv("FAKE_FFMPEG_FAIL")
    job.copy_stopped_time -= recorder.CONVERT_RETRY_MAX_SECONDS
    recorder.tick()
    assert job.convert_starts == starts + 1
    uid = recorder.get(rec_id)["uid"]
    _until(lambda: recorder.view_info(uid)["segments"] > 0)


def test_a_copy_that_worked_a_while_gets_its_quick_tries_back(tuner, monkeypatch):
    monkeypatch.setenv("FAKE_FFMPEG_FAIL", "1")
    rec_id, job = _recording_now()
    _until(lambda: job.converter.failed())
    job.convert_starts = recorder.CONVERT_RETRIES + 5      # long out of quick tries
    job.convert_at -= recorder.CONVERT_GOOD_SECONDS         # but it ran a good while
    recorder.tick()
    assert job.convert_starts == 1, "started again at once"


def test_a_copy_that_died_with_no_error_is_started_again(tuner, monkeypatch):
    """A slip before ffmpeg ran left no exit code: never 'failed', so the copy
    sat dead for the rest of the recording while the capture flowed."""
    real = recorder.Converter._launch
    slips = []

    def slip_once(self):
        if not slips:
            slips.append(1)
            raise OSError("the recording disk went away")
        return real(self)

    monkeypatch.setattr(recorder.Converter, "_launch", slip_once)
    rec_id, job = _recording_now()
    _until(lambda: not job.converter.alive())
    assert job.converter.returncode is None
    recorder.tick()
    assert job.convert_starts == 2
    _until(lambda: recorder.view_info(recorder.get(rec_id)["uid"])["segments"] > 0)


def test_a_capture_that_slips_keeps_recording(tuner, monkeypatch):
    """The database busy for a moment used to end the capture thread: the row
    still said 'recording', and the file stopped growing."""
    real = tuner_mod.hold
    slips = []

    def busy_once(*a, **kw):
        if not slips:
            slips.append(1)
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **kw)

    monkeypatch.setattr(tuner_mod, "hold", busy_once)
    rec_id, job = _recording_now()
    _until(lambda: slips)
    _until(lambda: _size(rec_id) > 0, seconds=15)
    assert job.capture.is_alive()
    grown = _size(rec_id)
    _until(lambda: _size(rec_id) > grown)
    recorder.tick()
    assert recorder.get(rec_id)["state"] == "recording"


_made = [0]


def _live_row():
    _made[0] += 1
    b_id = tunerbox.add_typed(f"http://192.0.2.{200 + _made[0]}", live_buffer_seconds=0)
    with db.tx() as c:
        rid = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, tuner_box, "
            "created_at, started_at) VALUES (?, 'live', 'recording', 'Live', '5.1', ?, "
            "1000, 1000)", (f"{_made[0]:02x}" * 16, str(b_id))).lastrowid
    return recorder.get(rid)


def _fake_live_job(monkeypatch, rec, on_playlist):
    stopped = []
    cap = SimpleNamespace(bytes=0, error=None, box_id=None, on_playlist=on_playlist)
    job = SimpleNamespace(source=None, capture=cap, capturing=True, started_at=1000,
                          had_media=False, stop=lambda: stopped.append(rec["id"]))
    monkeypatch.setitem(recorder._jobs, rec["id"], job)
    return stopped


def test_a_playlist_live_start_gets_two_first_data_waits(monkeypatch, client):
    """A proxy that came back at about a minute was ended at a minute."""
    rec = _live_row()
    stopped = _fake_live_job(monkeypatch, rec, on_playlist=True)
    for t in (60, 90, recorder.LIVE_START_FAIL_PLAYLIST_SECONDS - 1):
        recorder._fail_silent_live(1000 + t)
        assert recorder.get(rec["id"])["state"] != "failed" and stopped == []
    assert recorder.LIVE_START_FAIL_PLAYLIST_SECONDS >= 2 * recorder.PLAYLIST_FIRST_DATA_SECONDS
    recorder._fail_silent_live(1000 + recorder.LIVE_START_FAIL_PLAYLIST_SECONDS)
    assert recorder.get(rec["id"])["state"] == "failed" and stopped == [rec["id"]]


def test_an_antenna_live_start_still_fails_after_a_minute(monkeypatch, client):
    rec = _live_row()
    stopped = _fake_live_job(monkeypatch, rec, on_playlist=False)
    recorder._fail_silent_live(1000 + recorder.LIVE_START_FAIL_SECONDS)
    assert recorder.get(rec["id"])["state"] == "failed" and stopped == [rec["id"]]


def test_one_tick_step_that_trips_does_not_stop_the_others(tuner, monkeypatch):
    """A recording disk gone for a moment made one step raise, and every step
    after it was skipped: nothing new started until it cleared."""
    def trips(now):
        raise OSError("the recording disk went away")

    monkeypatch.setattr(recorder, "_watch_running", trips)
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "5.1", now - 60))
    recorder.tick()
    assert rec_id in recorder._jobs, "the due recording still started"


def test_one_recording_that_trips_does_not_stop_the_others_being_watched(
        tuner, monkeypatch):
    rec_id, job = _recording_now()
    _until(lambda: job.capture.connected_at)
    bad = SimpleNamespace(id=-1, uid="x", stop=lambda: None)
    real_get = recorder.get

    def get(i):
        if i == -1:
            raise sqlite3.OperationalError("database is locked")
        return real_get(i)

    monkeypatch.setattr(recorder, "get", get)
    # The broken one is watched first.
    monkeypatch.setattr(recorder, "_jobs", {-1: bad, rec_id: job})
    recorder._watch_running(int(time.time()))
    assert real_get(rec_id)["state"] == "recording"
    recorder._jobs.pop(-1, None)


def test_a_copy_that_stops_at_the_same_place_backs_off_instead_of_storming(
        tuner, monkeypatch):
    """Review of 1.5.100: a copy that runs a few minutes and then dies at the
    same spot every time was taken for one that worked, got its quick tries
    back, and was made again from the start with no pause, forever. Only a
    run that gets further than the last stop earns the quick tries back."""
    rec_id, job = _recording_now()
    clock = [1000.0]
    monkeypatch.setattr(recorder.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(recorder, "view_info", lambda uid: {"segments": 40})

    class Dead:
        _stop = False
        def alive(self): return False
        def failed(self): return True
        def last_words(self): return "x"

    waits = []
    job.convert_starts, job.convert_at = 1, clock[0]
    for _ in range(12):
        clock[0] = job.convert_at + 600          # it ran 10 minutes, then died
        waited = 0
        while not recorder._copy_again(job, Dead()):
            clock[0] += 1
            waited += 1
        waits.append(waited)
        job.convert_starts += 1
        job.convert_at = clock[0]
    # The first stop is new trouble; the same stop again backs off, growing.
    assert waits[0] == 0
    assert waits[-1] >= 300, waits
    assert sum(1 for w in waits if w == 0) <= recorder.CONVERT_RETRIES + 1, waits


def test_a_copy_that_gets_further_each_time_keeps_its_quick_tries(tuner, monkeypatch):
    rec_id, job = _recording_now()
    clock = [1000.0]
    monkeypatch.setattr(recorder.time, "monotonic", lambda: clock[0])
    segs = [10]
    monkeypatch.setattr(recorder, "view_info", lambda uid: {"segments": segs[0]})

    class Dead:
        _stop = False
        def alive(self): return False
        def failed(self): return True
        def last_words(self): return "x"

    job.convert_starts, job.convert_at = 1, clock[0]
    for _ in range(8):
        clock[0] = job.convert_at + 600
        segs[0] += 20                            # further than the last stop
        assert recorder._copy_again(job, Dead()), "started again at once"
        job.convert_starts += 1
        job.convert_at = clock[0]
