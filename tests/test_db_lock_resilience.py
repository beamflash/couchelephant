"""Tests for SQLite write-lock resilience across guide sync, keepalive, and TV auth."""
import os
import sqlite3
import time
import types
import uuid

import pytest

from app import db, recorder, sync
from app.routes import tv as tv_routes
from tests.test_recorder import _until


def _program(idx: int, begins_at: int, *, channel_vcn: str = "5.1",
             title: str | None = None, genres: list[str] | None = None) -> dict:
    guid = f"plex://program/p-{idx}"
    return {
        "guid": guid,
        "ratingKey": str(1000 + idx),
        "title": title or f"Program Title {idx}",
        "grandparentTitle": f"Series {idx % 10}",
        "summary": f"Summary for program {idx}",
        "type": "episode",
        "Genre": [{"tag": g} for g in (genres or ["Sports"])],
        "Media": [{
            "channelVcn": channel_vcn,
            "channelCallSign": "KCTV",
            "channelTitle": f"{channel_vcn} KCTV (CBS)",
            "channelIdentifier": f"id-{channel_vcn}",
            "beginsAt": begins_at,
            "endsAt": begins_at + 3600,
            "premiere": "1",
            "videoResolution": "1080i",
            "drm": 0,
        }],
    }


def test_sync_guide_fetches_all_sections_outside_db_transaction():
    now = int(time.time())
    concurrent_writes = []

    class FakePlex:
        def section_all(self, provider, section, type=4):
            if section in ("sports", "movies"):
                conn = sqlite3.connect(db.DB_PATH, timeout=0.05)
                try:
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (f"probe_{section}", "1"),
                    )
                    conn.commit()
                    concurrent_writes.append(section)
                finally:
                    conn.close()
            if section == "shows":
                return [_program(1, now + 60, genres=["Comedy"])]
            if section == "sports":
                return [_program(2, now + 60, genres=["Sports"])]
            return [_program(3, now + 60, genres=["Movies"])]

    counts = sync.sync_guide(FakePlex(), "tv.plex.providers.epg.cloud",
                             "shows", "sports", "movies")
    assert counts == {"programs": 3, "airings": 3}
    assert concurrent_writes == ["sports", "movies"]
    assert db.get_setting("probe_sports") == "1"
    assert db.get_setting("probe_movies") == "1"


def test_sync_guide_preserves_existing_data_when_later_section_fetch_fails():
    now = int(time.time())

    class OkPlex:
        def section_all(self, provider, section, type=4):
            if section == "shows":
                return [_program(10, now + 120, title="Existing Show")]
            if section == "sports":
                return [_program(11, now + 120, title="Existing Game")]
            return [_program(12, now + 120, title="Existing Movie")]

    sync.sync_guide(OkPlex(), "prov", "shows", "sports", "movies")
    assert db.one("SELECT COUNT(*) c FROM programs")["c"] == 3
    assert db.one("SELECT COUNT(*) c FROM airings")["c"] == 3

    class FailingPlex:
        def section_all(self, provider, section, type=4):
            if section == "shows":
                return [_program(99, now + 120, title="Replacement Show")]
            if section == "sports":
                return []
            raise RuntimeError("plex hiccup")

    with pytest.raises(RuntimeError, match="plex hiccup"):
        sync.sync_guide(FailingPlex(), "prov", "shows", "sports", "movies")

    titles = {r["title"] for r in db.query("SELECT title FROM programs")}
    assert titles == {"Existing Show", "Existing Game", "Existing Movie"}
    assert db.one("SELECT COUNT(*) c FROM airings")["c"] == 3


def test_sync_guide_batches_writes_and_populates_indexes():
    now = int(time.time())
    shows = [_program(i, now + 60, channel_vcn="5.1", genres=["Comedy"])
             for i in range(320)]
    sports = [_program(320 + i, now + 120, channel_vcn="9.1",
                       title=f"Unique Championship Match {i}", genres=["Sports"])
              for i in range(330)]

    class BigPlex:
        def section_all(self, provider, section, type=4):
            if section == "shows":
                return shows
            if section == "sports":
                return sports
            return []

    counts = sync.sync_guide(BigPlex(), "prov", "shows", "sports", None)
    assert counts == {"programs": 650, "airings": 650}
    assert db.one("SELECT COUNT(*) c FROM programs")["c"] == 650
    assert db.one("SELECT COUNT(*) c FROM airings")["c"] == 650

    genre_rows = db.query("SELECT channel_vcn, genre_bit FROM channel_genres")
    assert ("5.1", 16) in {(r["channel_vcn"], r["genre_bit"]) for r in genre_rows}
    assert ("9.1", 1) in {(r["channel_vcn"], r["genre_bit"]) for r in genre_rows}

    prog_hits = db.query(
        "SELECT p.guid FROM programs_fts f JOIN programs p ON p.rowid = f.rowid "
        "WHERE programs_fts MATCH '\"Championship\"'"
    )
    assert len(prog_hits) == 330

    chan_hits = db.query(
        "SELECT c.vcn FROM channels_fts f JOIN channels c ON c.rowid = f.rowid "
        "WHERE channels_fts MATCH '\"KCTV\"'"
    )
    assert {r["vcn"] for r in chan_hits} == {"5.1", "9.1"}


def test_sync_recordings_fetches_subscription_details_outside_db_transaction():
    concurrent_writes = []

    class FakePlex:
        def subscriptions(self):
            return [
                {
                    "key": "sub-1",
                    "title": "All Episodes",
                    "type": "1",
                    "targetLibrarySectionID": "1",
                    "createdAt": 1000,
                },
                {
                    "key": "sub-2",
                    "title": "All Episodes",
                    "type": "1",
                    "targetLibrarySectionID": "1",
                    "createdAt": 1001,
                },
            ]

        def subscription(self, key):
            conn = sqlite3.connect(db.DB_PATH, timeout=0.05)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (f"sub_probe_{key}", "1"),
                )
                conn.commit()
                concurrent_writes.append(key)
            finally:
                conn.close()
            return {
                "key": key,
                "Setting": [{"id": "minVideoQuality", "value": "0"}],
                "Directory": {"grandparentTitle": f"Show {key}"},
            }

        def scheduled(self):
            return []

    n = sync.sync_recordings(FakePlex())
    assert n == 2
    assert concurrent_writes == ["sub-1", "sub-2"]
    assert db.one("SELECT COUNT(*) c FROM plex_subscriptions")["c"] == 2
    assert db.get_setting("sub_probe_sub-1") == "1"
    assert db.get_setting("sub_probe_sub-2") == "1"


def test_live_keepalive_survives_db_lock_and_prevents_idle_reap(client, tuner, monkeypatch):
    tuner.total = 1
    r = client.post("/api/tv/live/9.1").json()
    assert r["ok"] is True
    rec_id = r["recording"]["id"]
    _until(lambda: tuner.live == ["9.1"])
    _until(lambda: recorder._jobs.get(rec_id) and recorder._jobs[rec_id].capture
           and recorder._jobs[rec_id].capture.bytes)

    now = int(time.time())
    stale = now - recorder.LIVE_IDLE_SECONDS - 10
    recorder._set(rec_id, watched_at=stale)

    def locked_set(rid, **cols):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(recorder, "_set", locked_set)

    resp = client.post(f"/api/tv/live/{rec_id}/keepalive", data={"paused": "0"})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "source_wait": 0, "source_note": None}

    # DB watched_at is stale by > LIVE_IDLE_SECONDS, but in-memory _live_seen is fresh.
    recorder._close_idle_live(now + recorder.LIVE_IDLE_SECONDS - 10)
    assert recorder.get(rec_id) is not None

    assert recorder.reclaim_silent_hold("5.1") is False
    assert recorder.get(rec_id) is not None

    monkeypatch.undo()
    resp2 = client.post(f"/api/tv/live/{rec_id}/keepalive", data={"paused": "0"})
    assert resp2.status_code == 200
    assert resp2.json() == {"ok": True, "source_wait": 0, "source_note": None}
    assert recorder.get(rec_id)["watched_at"] >= now
    assert rec_id not in recorder._live_seen

    recorder._set(rec_id, watched_at=stale)
    recorder._close_idle_live(now + recorder.LIVE_IDLE_SECONDS - 10)
    assert recorder.get(rec_id) is None


def test_end_live_does_not_stop_job_or_delete_files_when_db_locked(monkeypatch):
    now = int(time.time())
    uid = uuid.uuid4().hex
    with db.tx() as c:
        rec_id = c.execute(
            """INSERT INTO recordings
               (uid, kind, state, title, channel_vcn, starts_at, stops_at,
                watched_at, created_at, updated_at)
               VALUES (?, 'live', 'recording', 'Live 9.1', '9.1', ?, ?, ?, ?, ?)""",
            (uid, now - 60, now + 3600, now - 120, now - 60, now - 60),
        ).lastrowid

    rec_path = recorder.rec_dir(uid)
    os.makedirs(rec_path, exist_ok=True)
    dummy_file = os.path.join(rec_path, "broadcast.ts")
    with open(dummy_file, "wb") as f:
        f.write(b"tsdata")

    class FakeJob:
        def __init__(self):
            self.stopped = False

        def stop(self):
            self.stopped = True

    fake_job = FakeJob()
    recorder._jobs[rec_id] = fake_job
    rec = recorder.get(rec_id)

    def locked_tx():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "tx", locked_tx)

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        recorder._end_live(rec, recorder.WHY_IDLE)

    assert fake_job.stopped is False
    assert rec_id in recorder._jobs
    assert os.path.isdir(rec_path)
    assert os.path.isfile(dummy_file)


def test_device_for_tolerates_db_lock_when_updating_last_seen(monkeypatch):
    token = "secret-tv-token"
    with db.tx() as c:
        c.execute(
            """INSERT INTO tv_devices (name, key_hash, created_at, approved_at, last_seen)
               VALUES ('Living Room', ?, 1000, 1000, 0)""",
            (tv_routes._hash(token),),
        )

    def locked_tx():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "tx", locked_tx)

    fake_request = types.SimpleNamespace(
        headers={"authorization": f"Bearer {token}"}
    )
    row = tv_routes.device_for(fake_request)
    assert row is not None
    assert row["name"] == "Living Room"
