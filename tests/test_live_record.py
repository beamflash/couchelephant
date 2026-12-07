"""Tests for POST /api/tv/live/{rec_id}/record and live-to-recording takeover."""
import time

import pytest

from app import db, recorder
from app import tuner as tuner_mod
from tests.test_recorder import _airing, _until

SIX = [("5.1", "KCTV"), ("9.1", "KMBC"), ("41.1", "KSHB"),
       ("62.1", "KXXX"), ("19.1", "KCPT"), ("50.1", "KPXE")]


@pytest.fixture(autouse=True)
def _no_sync_loop(monkeypatch):
    """Keep web.py's background sync_loop from wiping seeded guide rows."""
    monkeypatch.setenv("COUCHELEPHANT_NO_SYNC_LOOP", "1")


@pytest.fixture
def six(tuner, monkeypatch):
    """Fake box with 4 tuners and 6 channels, isolated from LAN discovery."""
    from app import tunerbox
    monkeypatch.setattr(tunerbox, "broadcast", lambda *a, **k: [])
    tuner.lineup = SIX
    tuner.total = 4
    return tuner


def _segments(rec_id: int) -> int:
    rec = recorder.get(rec_id)
    if not rec:
        return 0
    return recorder.view_info(rec["uid"])["segments"]


def _recording_rows(vcn: str | None = None):
    if vcn is None:
        return db.query("SELECT * FROM recordings WHERE kind = 'recording' ORDER BY id")
    return db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' AND channel_vcn = ? ORDER BY id",
        (vcn,),
    )


def test_record_records_the_airing_on_now(client, six):
    now = int(time.time())
    _airing("a-now", "g-now", "5.1", now - 300, length=3600,
            title="Chiefs at Bills", show="NFL Football")
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["recorder"] == "couchelephant"
    assert body["airing"] == "Chiefs at Bills"

    recs = _recording_rows("5.1")
    assert len(recs) == 1
    assert recs[0]["airing_id"] == "a-now"
    assert recs[0]["title"] == "Chiefs at Bills"
    _until(lambda: (recorder.tick() or recorder.get(recs[0]["id"])["state"] == "recording"))


def test_record_resolves_the_airing_at_call_time(client, six, monkeypatch):
    real_time = time.time
    offset = [0]
    monkeypatch.setattr(time, "time", lambda: real_time() + offset[0])

    base = int(real_time())
    _airing("a-first", "g-first", "5.1", base - 1800, length=1860,
            title="Morning News", show=None)
    with db.tx() as c:
        c.execute("UPDATE programs SET section = 'tv' WHERE guid = 'g-first'")
    _airing("a-second", "g-second", "5.1", base + 60, length=3600,
            title="Midday Game", show="NFL Football")

    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])
    assert recorder.get(live_id)["title"] == "Morning News"

    # Cross the boundary into the second program while the live tile is open.
    offset[0] = 120
    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["airing"] == "Midday Game"

    recs = _recording_rows("5.1")
    assert len(recs) == 1
    assert recs[0]["airing_id"] == "a-second"
    assert recs[0]["title"] == "Midday Game"


def test_record_with_no_guide_row_says_so(client, six):
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert r.json()["error"] == (
        "No guide data for this channel right now, so there is nothing to record."
    )


def test_record_refuses_encrypted(client, six):
    now = int(time.time())
    _airing("a-drm", "g-drm", "5.1", now - 60, length=3600, title="Locked Show", show=None)
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])

    with db.tx() as c:
        c.execute("UPDATE airings SET drm = 1 WHERE id = 'a-drm'")

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 400
    body = r.json()
    assert body["ok"] is False
    assert body["error"]
    assert "encrypted" in body["error"].lower()


def test_record_refuses_with_the_recorder_off(client, six, monkeypatch):
    now = int(time.time())
    _airing("a-off", "g-off", "5.1", now - 60, length=3600, title="Show", show=None)
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])

    monkeypatch.setattr(recorder, "why_unavailable", lambda: "ffmpeg is not installed.")
    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 400
    body = r.json()
    assert body["ok"] is False
    assert body["error"] == "ffmpeg is not installed."


def test_record_refuses_in_preview_mode(client, six):
    now = int(time.time())
    _airing("a-dry", "g-dry", "5.1", now - 60, length=3600, title="Show", show=None)
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])

    db.set_setting("dry_run", "1")
    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 400
    body = r.json()
    assert body["ok"] is False
    assert body["error"]
    assert "preview mode" in body["error"].lower()


def test_a_second_call_is_already_set(client, six):
    now = int(time.time())
    _airing("a-dup", "g-dup", "5.1", now - 60, length=3600, title="Show", show=None)
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])

    first = client.post(f"/api/tv/live/{live_id}/record")
    assert first.status_code == 200, first.text

    second = client.post(f"/api/tv/live/{live_id}/record")
    assert second.status_code == 400
    assert second.json()["ok"] is False
    assert second.json()["error"] == "This is already set to record."

    # A tile that joined an active recording directly also gets the same refusal.
    rec_id = _recording_rows("5.1")[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    joined_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    assert recorder.get(joined_id)["kind"] == "recording"
    third = client.post(f"/api/tv/live/{joined_id}/record")
    assert third.status_code == 400
    assert third.json()["error"] == "This is already set to record."


def test_unknown_or_ended_session_is_404(client, six):
    assert client.post("/api/tv/live/99999/record").status_code == 404
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])
    client.post(f"/api/tv/live/{live_id}/stop")
    assert client.post(f"/api/tv/live/{live_id}/record").status_code == 404


def test_recording_and_tile_share_one_tuner(client, six):
    now = int(time.time())
    _airing("a-share", "g-share", "5.1", now - 60, length=3600,
            title="Chiefs at Bills", show="NFL Football")
    tile_ids = [
        client.post(f"/api/tv/live/{v}", data={"height": "360"}).json()["recording"]["id"]
        for v in ("5.1", "9.1", "41.1", "62.1")
    ]
    _until(lambda: len(six.live) == 4)
    assert tuner_mod.free() == 0

    r = client.post(f"/api/tv/live/{tile_ids[0]}/record")
    assert r.status_code == 200, r.text
    recs = _recording_rows("5.1")
    assert len(recs) == 1
    rec_id = recs[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))

    assert tuner_mod.free() == 0
    assert len(six.live) == 4
    for tid in tile_ids:
        assert recorder.get(tid) is not None


def test_the_tile_keeps_playing_when_the_recording_takes_over(client, six):
    now = int(time.time())
    _airing("a-keep", "g-keep", "5.1", now - 60, length=3600,
            title="Chiefs at Bills", show="NFL Football")
    live_id = client.post("/api/tv/live/5.1", data={"height": "360"}).json()["recording"]["id"]
    live_uid = recorder.get(live_id)["uid"]
    _until(lambda: _segments(live_id) > 0)
    token_before = recorder.copy_token(live_uid)

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 200, r.text
    rec_id = _recording_rows("5.1")[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))

    before = _segments(live_id)
    assert tuner_mod.free() == 3

    # Verify the live playlist keeps growing over 10 s after booking with no restart.
    deadline = time.time() + 10
    last = before
    grew_times = 0
    while time.time() < deadline:
        recorder.tick()
        info = recorder.view_info(live_uid)
        assert not info["complete"]
        assert recorder.copy_token(live_uid) == token_before
        if info["segments"] > last:
            last = info["segments"]
            grew_times += 1
        time.sleep(0.5)

    assert grew_times >= 2
    assert last > before
    assert _segments(rec_id) > 0


def test_stopping_the_tile_leaves_the_recording(client, six):
    now = int(time.time())
    _airing("a-stop", "g-stop", "5.1", now - 60, length=3600,
            title="Chiefs at Bills", show="NFL Football")
    live_id = client.post("/api/tv/live/5.1", data={"height": "360"}).json()["recording"]["id"]
    _until(lambda: _segments(live_id) > 0)

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 200, r.text
    rec_id = _recording_rows("5.1")[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    _until(lambda: _segments(rec_id) > 0)

    stop_r = client.post(f"/api/tv/live/{live_id}/stop")
    assert stop_r.status_code == 200
    assert recorder.get(live_id) is None

    rec = recorder.get(rec_id)
    assert rec is not None and rec["state"] == "recording"
    assert six.live == ["5.1"]
    segs_at_stop = _segments(rec_id)
    _until(lambda: (recorder.tick() or _segments(rec_id) > segs_at_stop))


def test_works_with_no_plex(no_plex, client, six):
    db.set_setting("dry_run", "1")  # preview mode is Plex-only and must not block
    now = int(time.time())
    _airing("a-np", "g-np", "5.1", now - 60, length=3600,
            title="Local News", show=None)
    live_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: six.live == ["5.1"])

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["airing"] == "Local News"
    rec_id = _recording_rows("5.1")[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))


def test_follower_tile_record_and_recording_finish_keeps_tile_playing(client, six):
    now = int(time.time())
    _airing("a-fol", "g-fol", "5.1", now - 60, length=3600,
            title="Afternoon Show", show=None)
    holder_id = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: _segments(holder_id) > 0)
    follower_id = client.post("/api/tv/live/5.1", data={"height": "360"}).json()["recording"]["id"]
    assert follower_id != holder_id
    _until(lambda: _segments(follower_id) > 0)
    follower_uid = recorder.get(follower_id)["uid"]
    token_before = recorder.copy_token(follower_uid)

    r = client.post(f"/api/tv/live/{follower_id}/record")
    assert r.status_code == 200, r.text
    rec_id = _recording_rows("5.1")[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    assert tuner_mod.free() == 3

    # Stopping the original holder keeps both the follower and the recording running.
    assert client.post(f"/api/tv/live/{holder_id}/stop").status_code == 200
    segs_after_stop = _segments(follower_id)
    _until(lambda: _segments(follower_id) > segs_after_stop)
    assert recorder.copy_token(follower_uid) == token_before

    # When the recording reaches its end, the live tile keeps playing on the same tuner.
    recorder._set(rec_id, stops_at=int(time.time()) - 1)
    recorder.tick()
    _until(lambda: (recorder.tick() or not recorder.busy(rec_id)))
    assert recorder.get(rec_id)["state"] == "finished"
    assert recorder.get(rec_id)["bytes"] > 0

    segs_after_finish = _segments(follower_id)
    _until(lambda: _segments(follower_id) > segs_after_finish)
    assert not recorder.view_info(follower_uid)["complete"]
    assert six.live == ["5.1"]


def test_recording_finish_never_replays_and_allows_second_recording(client, six):
    now = int(time.time())
    _airing("a-seq1", "g-seq1", "5.1", now - 60, length=120,
            title="First Show", show=None)
    live_id = client.post("/api/tv/live/5.1", data={"height": "360"}).json()["recording"]["id"]
    live_bpath = recorder.broadcast_path(recorder.get(live_id)["uid"])
    _until(lambda: _segments(live_id) > 0)

    # First recording takes over and finishes while the live tile stays open.
    r1 = client.post(f"/api/tv/live/{live_id}/record")
    assert r1.status_code == 200, r1.text
    rec1_id = _recording_rows("5.1")[0]["id"]
    rec1_bpath = recorder.broadcast_path(recorder.get(rec1_id)["uid"])
    _until(lambda: (recorder.tick() or recorder.get(rec1_id)["state"] == "recording"))
    _until(lambda: _segments(rec1_id) > 0)

    recorder._set(rec1_id, stops_at=int(time.time()) - 1)
    recorder.tick()
    _until(lambda: (recorder.tick() or not recorder.busy(rec1_id)))
    assert recorder.get(rec1_id)["state"] == "finished"

    # Remove the finished recording's broadcast file and verify the live converter
    # moved strictly forward back to P_L and never tries to reopen P_R1.
    import os
    os.remove(rec1_bpath)
    conv = recorder._jobs[live_id].converter
    _until(lambda: conv.src == live_bpath and conv.hop_index == 2)
    segs_after_first = _segments(live_id)
    _until(lambda: _segments(live_id) > segs_after_first + 2)
    assert conv.hop_index == 2
    assert conv.src == live_bpath

    # A second consecutive recording on the same live tile also works cleanly.
    with db.tx() as c:
        c.execute("UPDATE airings SET ends_at = ? WHERE id = 'a-seq1'", (now - 10,))
    _airing("a-seq2", "g-seq2", "5.1", now - 5, length=3600,
            title="Second Show", show=None)
    r2 = client.post(f"/api/tv/live/{live_id}/record")
    assert r2.status_code == 200, r2.text
    assert r2.json()["airing"] == "Second Show"
    rec2_id = [r["id"] for r in _recording_rows("5.1") if r["id"] != rec1_id][0]
    _until(lambda: (recorder.tick() or recorder.get(rec2_id)["state"] == "recording"))
    _until(lambda: _segments(rec2_id) > 0)
    assert tuner_mod.free() == 3

    recorder._set(rec2_id, stops_at=int(time.time()) - 1)
    recorder.tick()
    _until(lambda: (recorder.tick() or not recorder.busy(rec2_id)))
    assert recorder.get(rec2_id)["state"] == "finished"
    _until(lambda: conv.hop_index == 4 and conv.src == live_bpath)
    segs_after_second = _segments(live_id)
    _until(lambda: _segments(live_id) > segs_after_second)


def test_canceling_the_recording_keeps_the_live_tile_playing(client, six):
    now = int(time.time())
    _airing("a-cancel", "g-cancel", "5.1", now - 60, length=3600,
            title="Cancelable Show", show=None)
    live_id = client.post("/api/tv/live/5.1", data={"height": "360"}).json()["recording"]["id"]
    live_uid = recorder.get(live_id)["uid"]
    live_bpath = recorder.broadcast_path(live_uid)
    _until(lambda: _segments(live_id) > 0)

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 200, r.text
    rec_id = _recording_rows("5.1")[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    _until(lambda: _segments(rec_id) > 0)

    recorder.cancel(rec_id)
    assert recorder.get(rec_id) is None
    assert six.live == ["5.1"]

    conv = recorder._jobs[live_id].converter
    _until(lambda: conv.src == live_bpath and conv.hop_index == 2)
    segs_at_cancel = _segments(live_id)
    _until(lambda: _segments(live_id) > segs_at_cancel + 2)
    assert not recorder.view_info(live_uid)["complete"]


def test_restarted_live_converter_survives_recording_finish(client, six):
    now = int(time.time())
    _airing("a-restart", "g-restart", "5.1", now - 60, length=3600,
            title="Restart Show", show=None)
    live_id = client.post("/api/tv/live/5.1", data={"height": "360"}).json()["recording"]["id"]
    live_uid = recorder.get(live_id)["uid"]
    live_bpath = recorder.broadcast_path(live_uid)
    _until(lambda: _segments(live_id) > 0)

    r = client.post(f"/api/tv/live/{live_id}/record")
    assert r.status_code == 200, r.text
    rec_id = _recording_rows("5.1")[0]["id"]
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    _until(lambda: _segments(rec_id) > 0)

    # Restart the live job's converter while the recording owns the capture.
    live_job = recorder._jobs[live_id]
    live_job.converter.stop()
    live_job.start_converter(from_end=True)
    restarted = live_job.converter
    _until(lambda: restarted.alive())

    # Finish the recording so capture returns to the live job.
    recorder._set(rec_id, stops_at=int(time.time()) - 1)
    recorder.tick()
    _until(lambda: (recorder.tick() or not recorder.busy(rec_id)))
    assert recorder.get(rec_id)["state"] == "finished"

    # The restarted live converter must hop back to P_L and keep growing (not EOF).
    _until(lambda: restarted.src == live_bpath and restarted.hop_index == 2)
    segs_after = _segments(live_id)
    _until(lambda: _segments(live_id) > segs_after + 2)
    assert restarted.alive()
    assert not recorder.view_info(live_uid)["complete"]



