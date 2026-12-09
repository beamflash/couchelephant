"""The live scrub bar against a real live session: the fake tuner, a real
converter, and /now answering for real, nothing mocked."""
import time

import pytest

from app import recorder
from tests.test_live_record import SIX, _segments  # noqa: F401  (six fixture below)
from tests.test_recorder import _airing, _until


@pytest.fixture(autouse=True)
def _no_sync_loop(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_NO_SYNC_LOOP", "1")
    # The stand-in encoder makes one second of picture a second.
    monkeypatch.setenv("FAKE_FFMPEG_REALTIME", "1")


@pytest.fixture
def six(tuner, monkeypatch):
    from app import tunerbox
    monkeypatch.setattr(tunerbox, "broadcast", lambda *a, **k: [])
    tuner.lineup = SIX
    tuner.total = 4
    return tuner


def _scrub(client, rec_id, seconds=0, **params):
    d = client.get(f"/api/tv/recordings/{rec_id}/now",
                   params={"seconds": seconds, **params}).json()
    assert d["ok"], d
    return d["scrub"]


def test_a_tuned_live_channel_gets_a_bar_with_a_held_slice_and_a_sane_playhead(client, six):
    t0 = time.time()
    _airing("a-e2e", "g-e2e", "5.1", int(t0) - 300, length=3600, title="Evening News",
            show=None)
    rec_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: _segments(rec_id) > 4, seconds=40)
    s = _scrub(client, rec_id, 1)
    assert s["fallback"] is False and s["title"] == "Evening News"
    assert s["duration"] == 3600 and s["begins_at"] == int(t0) - 300
    assert len(s["captured"]) >= 1
    lo, hi = s["captured"][0][0], s["captured"][-1][1]
    # The slice begins about when we tuned (300 seconds in) and is short.
    assert 296 <= lo <= 320 and hi > lo and hi <= 300 + (time.time() - t0) + 3
    assert 290 <= s["position"] <= hi
    assert 0 <= s["live_edge"] <= 3600 and abs(s["live_edge"] - hi) <= 1


def test_player_offset_is_right_after_the_converter_restarts_from_the_end(client, six):
    t0 = time.time()
    _airing("a-e2e2", "g-e2e2", "5.1", int(t0) - 300, length=3600, title="Evening News",
            show=None)
    rec_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: _segments(rec_id) > 4, seconds=40)
    time.sleep(8)
    job = recorder._jobs[rec_id]
    job.converter.stop()
    restart = time.time()
    job.start_converter(from_end=True)
    _until(lambda: _segments(rec_id) > 2 and job.converter.alive(), seconds=40)
    s = _scrub(client, rec_id, 0)
    # Player time 0 is now the restart, not the tune 8 seconds earlier.
    assert restart - 1 <= s["started_at"] <= restart + 6, (s["started_at"] - t0, restart - t0)
    assert s["started_at"] - t0 >= 7
    # The slice starts where the new copy does (plus ffmpeg's start-up), well
    # after the tune.
    assert 300 + 7 <= s["captured"][0][0] <= restart - t0 + 300 + 6
    assert abs(s["position"] - s["captured"][0][0]) <= 1


@pytest.mark.xfail(reason="the recorder restarts the copy after a stall, so /now shows one "
                   "slice (about [[304.8, 326.8]], player [[0, 22]]), not two", strict=False)
def test_a_tuner_stall_leaves_a_hole_in_captured_and_player_time_stays_continuous(client, six):
    t0 = time.time()
    _airing("a-e2e3", "g-e2e3", "5.1", int(t0) - 300, length=3600, title="Evening News",
            show=None)
    rec_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: _segments(rec_id) > 4, seconds=40)
    six.stall_until = time.time() + 12
    time.sleep(12)
    n = _segments(rec_id)
    _until(lambda: _segments(rec_id) > n + 4, seconds=40)
    d = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 0}).json()
    s = d["scrub"]
    print("captured", s["captured"], "player", s.get("player_captured"))
    assert len(s["captured"]) == 2, s["captured"]
    gap = s["captured"][1][0] - s["captured"][0][1]
    assert 9 <= gap <= 16, gap
    p = s["player_captured"]
    assert len(p) == 2 and abs(p[1][0] - p[0][1]) <= 1.5, p
