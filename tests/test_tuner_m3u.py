"""A playlist is a tuner with a stream limit."""
import pytest

from app import db, playlist, tuner, tunerbox

SECRET = "http://user:pw@stream.example/live/abc123.ts"


def _playlist(max_streams=2, enabled=1):
    with db.tx() as c:
        pid = c.execute("INSERT INTO playlists (name, location, max_streams, enabled) "
                        "VALUES ('Mine', 'x', ?, ?)", (max_streams, enabled)).lastrowid
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, number, "
                  "vcn, enabled) VALUES (?, 'k1', 'Game One', ?, '2001', '2001', 1)",
                  (pid, SECRET))
    playlist._sync_box(pid)
    return pid


def _box(pid):
    return db.one("SELECT * FROM tuner_boxes WHERE address = ?", (f"playlist:{pid}",))


def test_a_playlist_channel_picks_its_playlist():
    pid = _playlist()
    got = tuner.pick("2001")
    assert [(b["address"], u) for b, u in got] == [(f"playlist:{pid}", SECRET)]
    assert _box(pid)["kind"] == "m3u" and _box(pid)["tuner_count"] == 2


def test_max_streams_limits_picks():
    pid = _playlist(max_streams=1)
    tuner.hold(1, _box(pid)["id"], "2001")
    try:
        with pytest.raises(tuner.NoTunerFree, match="Every tuner is in use."):
            tuner.pick("2001")
    finally:
        tuner.release(1)
    assert tuner.pick("2001")


def test_free_and_total_count_playlists():
    pid = _playlist(max_streams=3)
    assert tuner.free() == 3 and tuner.free("2001") == 3 and tuner.total() == 3
    tuner.hold(7, _box(pid)["id"], "2001")
    try:
        assert tuner.free() == 2
        assert [t["state"] for t in tuner.box_tuners(_box(pid))] == ["ours", "free", "free"]
        assert tunerbox.status(_box(pid)) is None
    finally:
        tuner.release(7)


def test_hdhr_discovery_ignores_m3u_rows(monkeypatch):
    pid = _playlist()
    seen = []
    monkeypatch.setattr(tunerbox, "_probe", lambda a: seen.append(a) or (None, "no"))
    monkeypatch.setattr(tunerbox, "broadcast", lambda *a, **k: [])
    tunerbox.discover()
    assert f"playlist:{pid}" not in seen
    assert _box(pid)["error"] is None


def test_a_removed_playlist_takes_its_box_and_a_disabled_one_turns_it_off():
    pid = _playlist()
    with db.tx() as c:
        c.execute("UPDATE playlists SET enabled = 0 WHERE id = ?", (pid,))
    playlist._sync_box(pid)
    assert _box(pid)["enabled"] == 0
    with db.tx() as c:
        c.execute("DELETE FROM playlists WHERE id = ?", (pid,))
    playlist._sync_box(pid)
    assert _box(pid) is None


def test_prefer_kind_orders_a_mixed_pick(two_boxes):
    a, _ = two_boxes
    pid = _playlist()
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET vcn = '5.1', number = '5.1'")
    db.set_setting("prefer_kind", "iptv")
    assert tuner.pick("5.1")[0][0]["kind"] == "m3u"
    db.set_setting("prefer_kind", "hdhr")
    assert tuner.pick("5.1")[0][0]["kind"] == "hdhr"
    assert pid


def test_the_pick_error_never_contains_the_url():
    pid = _playlist(max_streams=1)
    tuner.hold(1, _box(pid)["id"], "2001")
    try:
        with pytest.raises(tuner.NoTunerFree) as e:
            tuner.pick("2001")
    finally:
        tuner.release(1)
    assert "abc123" not in str(e.value) and "pw" not in str(e.value)
    with pytest.raises(tuner.TunerError) as e2:
        tuner.pick("9999")
    assert "abc123" not in str(e2.value)


def test_refresh_keeps_the_box_row_in_step(no_plex):
    import os
    sample = os.path.join(os.path.dirname(__file__), "data", "sample.m3u")
    with db.tx() as c:
        pid = c.execute("INSERT INTO playlists (name, location, max_streams) "
                        "VALUES ('Mine', ?, 3)", (sample,)).lastrowid
    playlist.refresh(pid)
    assert (_box(pid)["tuner_count"], _box(pid)["kind"]) == (3, "m3u")
    assert tuner.pick("7")[0][0]["address"] == f"playlist:{pid}"


# ---------- fix round 1 ----------

import threading
import time

import httpx

from app import recorder
from tests.test_recorder import _airing, _until

PW_URL = "http://user:hunter2@stream.example/live/abc123.ts"


class _Stream:
    """A stand-in for httpx.stream: a status, and then bytes until `stop`."""
    opened = []
    stop = threading.Event()

    def __init__(self, status=200):
        self.status_code = status
        self.closed = threading.Event()

    def __enter__(self):
        _Stream.opened.append(1)
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            req = httpx.Request("GET", PW_URL)
            raise httpx.HTTPStatusError(
                f"Client error '{self.status_code}' for url '{PW_URL}'", request=req,
                response=httpx.Response(self.status_code, request=req))

    def close(self):
        self.closed.set()

    def iter_bytes(self, n):
        while not _Stream.stop.is_set() and not self.closed.is_set():
            yield b"x" * 188
            time.sleep(0.05)


@pytest.fixture
def streams(monkeypatch):
    _Stream.opened = []
    _Stream.stop = threading.Event()
    monkeypatch.setattr(recorder.Job, "start_converter", lambda self: None)

    def fake_capture(self, box, url):
        # A playlist's stream is read by ffmpeg now; this stands in for it.
        with recorder.httpx.stream("GET", url) as r:
            self._resp = r
            self.box_id = box["id"]
            self._fresh = True
            with open(self.path, "ab", buffering=0) as f:
                for chunk in r.iter_bytes(188):
                    if self._halt.is_set():
                        break
                    f.write(chunk)
                    self._note(len(chunk))
        return True
    monkeypatch.setattr(recorder.Capture, "_stream_ffmpeg", fake_capture)
    yield _Stream
    _Stream.stop.set()
    recorder.shutdown()


def _pw_playlist(max_streams=1, vcn="2001"):
    pid = _playlist(max_streams)
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET url = ?, vcn = ?, number = ?", (PW_URL, vcn, vcn))
    return pid


def test_a_due_recording_takes_a_full_playlist_from_a_live_session(streams, monkeypatch):
    pid = _pw_playlist(max_streams=1)
    with db.tx() as c:
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, number, "
                  "vcn, enabled) VALUES (?, 'k2', 'Game Two', ?, '2002', '2002', 1)",
                  (pid, PW_URL))
    monkeypatch.setattr(recorder.httpx, "stream", lambda *a, **k: _Stream(200))
    live_id = recorder.start_live("2001")
    _until(lambda: tuner._held_on(_box(pid)["id"]))
    assert tuner.free() == 0
    rec_id = recorder.book(_airing("a1", "g1", "2002", int(time.time()) - 60))
    recorder.tick()
    _until(lambda: recorder.get(live_id) is None)
    assert recorder.get(rec_id)["error"] != "Every tuner is in use."
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))


def test_a_due_recording_on_same_playlist_channel_shares_the_live_stream(streams, monkeypatch):
    pid = _pw_playlist(max_streams=1)
    monkeypatch.setattr(recorder.httpx, "stream", lambda *a, **k: _Stream(200))
    live_id = recorder.start_live("2001")
    _until(lambda: tuner._held_on(_box(pid)["id"]))
    assert tuner.free() == 0
    rec_id = recorder.book(_airing("a1", "g1", "2001", int(time.time()) - 60))
    recorder.tick()
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    assert recorder.get(live_id) is not None
    assert len(_Stream.opened) == 1


def test_two_starts_on_one_stream_connect_once(streams, monkeypatch, tmp_path):
    _pw_playlist(max_streams=1)
    monkeypatch.setattr(recorder.httpx, "stream", lambda *a, **k: _Stream(200))
    gate = threading.Barrier(2)

    def pick():
        got = tuner.pick("2001")
        try:
            gate.wait(2)        # both see the one free stream before either connects
        except threading.BrokenBarrierError:
            pass
        return got
    caps = [recorder.Capture(pick, str(tmp_path / f"{i}" / "f.ts"), 900 + i) for i in (1, 2)]
    for c in caps:
        c.start()
    time.sleep(1)
    try:
        assert len(_Stream.opened) == 1
    finally:
        for c in caps:
            c.stop()


def test_two_boxes_fixture_tests_still_pass_unchanged(two_boxes):
    a, b = two_boxes
    assert [x["address"] for x, _ in tuner.pick("62.1")] == [b.url]
    assert [x["address"] for x, _ in tuner.pick("9.1")] == [a.url]
    assert tuner.free() == 6 and tuner.total() == 6


def test_the_recorder_status_tuner_url_is_never_a_playlist(client):
    _pw_playlist()
    got = client.get("/api/recorder/status").json()
    assert not got["tuner"]["url"].startswith("playlist:")


def test_hdhr_only_leaves_playlist_streams_out():
    _playlist(max_streams=3)
    assert tuner.free() == 3
    with pytest.raises(tuner.TunerError):
        tuner.free(hdhr_only=True)         # no HDHomeRun box at all


def test_check_for_a_booking_is_not_refused_by_a_busy_playlist():
    pid = _playlist(max_streams=1)
    tuner.hold(1, _box(pid)["id"], "2001")
    try:
        with pytest.raises(tuner.NoTunerFree):
            tuner.check("2001")
        tuner.check("2001", later=True)
    finally:
        tuner.release(1)
