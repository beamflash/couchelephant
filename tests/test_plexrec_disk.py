"""Disk guard and copy limit for in-progress Plex recording copies."""
import os
import shutil
import time
from collections import namedtuple

import pytest
from fastapi.testclient import TestClient

from app import db, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import follow, places, rows
from app.routes import settings
from app.web import app
from tests import fake_plex
from tests.test_recorder import _until

_Usage = namedtuple("_Usage", ("total", "used", "free"))


@pytest.fixture(autouse=True)
def _cleanup_workers():
    yield
    recorder.shutdown()


def _learn_places():
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)


def _sync_and_rows(now: int):
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        sync.refresh_grabs(plex)
    rows.from_grabs(now)


def _attach_part(gid: str, src: str, library: str) -> None:
    rel = os.path.relpath(src, library)
    fake_plex.STATE.grabs[gid]["Metadata"]["Media"][0]["Part"] = [
        {"file": f"/media/video/{rel}"}]


def test_disk_full_stops_the_copy_first(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    c = TestClient(app)

    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        with g.allow():
            src = mode1.start("g-full", "9.1", "Full Disk Show", seconds=600)
            mode1.grow("g-full", 15)
        _attach_part("g-full", src, mode1.library)
        _sync_and_rows(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-full'")
        plexrec.tick(now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        copied_before = os.path.getsize(dest)

        # Disk runs short while Plex is still recording.
        monkeypatch.setattr(shutil, "disk_usage", lambda _p: _Usage(10**11, 10**11 - 1024, 1024))
        with g.allow():
            mode1.grow("g-full", 20)
        src_after = os.path.getsize(src)
        assert src_after > copied_before

        plexrec.tick(now + 10)

        # Follower stopped without draining more bytes; Plex's grab and file stay untouched.
        rec = recorder.get(rec["id"])
        assert not recorder.busy(rec["id"])
        assert rec["state"] == "recording"
        assert rec["plex_copy_state"] == "no_room"
        assert os.path.getsize(dest) == copied_before
        assert os.path.getsize(src) == src_after
        assert db.one("SELECT status FROM plex_grabs WHERE id = 'g-full'")["status"] == "inprogress"
        rj = c.get(f"/api/tv/recordings/{rec['id']}").json()["recording"]
        assert rj["note"] == "Plex is recording, can't copy: disk full"

        # If disk is already full before a second copy starts, it never creates broadcast.ts.
        with g.allow():
            src2 = mode1.start("g-full-2", "5.1", "Never Starts Show", seconds=600)
            mode1.grow("g-full-2", 10)
        _attach_part("g-full-2", src2, mode1.library)
        _sync_and_rows(now + 10)
        rec2 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-full-2'")
        plexrec.tick(now + 10)
        rec2 = recorder.get(rec2["id"])
        assert rec2["state"] == "recording"
        assert rec2["plex_copy_state"] == "no_room"
        assert not recorder.busy(rec2["id"])
        assert not os.path.exists(recorder.broadcast_path(rec2["uid"]))


def test_a_shared_disk_counts_twice(mode1, tmp_path, monkeypatch):
    _learn_places()
    now = int(time.time())
    src = tmp_path / "plex" / "0.ts"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"\x47" * 188)

    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO recordings "
            "(uid, kind, state, recorded_by, source, title, channel_vcn, "
            " begins_at, ends_at, starts_at, stops_at, started_at, bytes, "
            " plex_src_path, plex_copy_state, created_at, updated_at) "
            "VALUES ('u-shared', 'recording', 'recording', 'plex', 'plex', 'Shared', '9.1', "
            " ?, ?, ?, ?, ?, ?, ?, 'copying', ?, ?)",
            (now - 10, now + 100, now - 10, now + 100, now - 10, 20_000_000, str(src), now, now),
        )
    rec = recorder.get(cur.lastrowid)

    src_size = src.stat().st_size
    real_stat = os.stat
    FakeStat = namedtuple("FakeStat", ("st_dev", "st_size", "st_mode"))

    def stat_same(path, *a, **kw):
        norm = os.path.normpath(path)
        if norm in (os.path.normpath(recorder.REC_DIR),
                    os.path.normpath(str(src.parent)),
                    os.path.normpath(str(src))):
            return FakeStat(st_dev=10, st_size=src_size if norm == os.path.normpath(str(src)) else 0,
                            st_mode=0o100644)
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(os, "stat", stat_same)
    same = follow.room_needed(rec, now)

    def stat_diff(path, *a, **kw):
        norm = os.path.normpath(path)
        if norm == os.path.normpath(recorder.REC_DIR):
            return FakeStat(st_dev=10, st_size=0, st_mode=0o040755)
        if norm in (os.path.normpath(str(src.parent)), os.path.normpath(str(src))):
            return FakeStat(st_dev=20, st_size=src_size if norm == os.path.normpath(str(src)) else 0,
                            st_mode=0o100644)
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(os, "stat", stat_diff)
    diff = follow.room_needed(rec, now)

    # 100 s * (20_000_000 / 10) B/s * 1.10 = 220_000_000 on separate disk; 2x on shared disk.
    assert diff == int(100 * 2_000_000 * 1.10)
    assert same == 2 * diff

    # Fallback bitrate when observed bytes/elapsed is 0 still reserves realistic room.
    recorder._set(rec["id"], started_at=now, bytes=0)
    rec0 = recorder.get(rec["id"])
    assert follow.room_needed(rec0, now) > 0


def test_ce_recordings_come_before_the_copy(mode1, tmp_path, monkeypatch):
    _learn_places()
    now = int(time.time())
    src = tmp_path / "plex_other" / "0.ts"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"\x47" * 188)

    with db.tx() as c:
        p_id = c.execute(
            "INSERT INTO recordings "
            "(uid, kind, state, recorded_by, source, title, channel_vcn, "
            " begins_at, ends_at, starts_at, stops_at, started_at, bytes, "
            " plex_src_path, plex_copy_state, created_at, updated_at) "
            "VALUES ('u-plex-ce', 'recording', 'recording', 'plex', 'plex', 'Plex Game', '9.1', "
            " ?, ?, ?, ?, ?, ?, ?, 'looking', ?, ?)",
            (now - 10, now + 100, now - 10, now + 100, now - 10, 20_000_000, str(src), now, now),
        ).lastrowid
        ce_id = c.execute(
            "INSERT INTO recordings "
            "(uid, kind, state, recorded_by, source, title, channel_vcn, "
            " begins_at, ends_at, starts_at, stops_at, started_at, bytes, created_at, updated_at) "
            "VALUES ('u-ce-run', 'recording', 'recording', 'couchelephant', 'guide', 'CE Game', '5.1', "
            " ?, ?, ?, ?, ?, ?, ?, ?)",
            (now - 10, now + 100, now - 10, now + 100, now - 10, 20_000_000, now, now),
        ).lastrowid

    rec_plex = recorder.get(p_id)

    real_stat = os.stat
    FakeStat = namedtuple("FakeStat", ("st_dev", "st_size", "st_mode"))

    def stat_diff(path, *a, **kw):
        norm = os.path.normpath(path)
        if norm == os.path.normpath(recorder.REC_DIR):
            return FakeStat(st_dev=10, st_size=0, st_mode=0o040755)
        if norm in (os.path.normpath(str(src.parent)), os.path.normpath(str(src))):
            return FakeStat(st_dev=20, st_size=188, st_mode=0o100644)
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(os, "stat", stat_diff)

    # Plex copy alone needs 220 MB, CE recording needs 200 MB -> 420 MB total.
    need = follow.room_needed(rec_plex, now)
    assert need == 220_000_000 + 200_000_000

    # 300 MB free fits Plex copy alone, but not after CE's running recording.
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: _Usage(10**11, 10**11 - 300_000_000, 300_000_000))
    assert follow.room_ok(rec_plex, now) is False

    plexrec.tick(now)
    assert recorder.get(p_id)["plex_copy_state"] == "no_room"
    assert recorder.get(ce_id)["state"] == "recording"


def test_a_third_copy_waits_until_one_finishes(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    c = TestClient(app)

    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        with g.allow():
            s1 = mode1.start("g-lim-1", "9.1", "Game One", seconds=600)
            s2 = mode1.start("g-lim-2", "5.1", "Game Two", seconds=600)
            s3 = mode1.start("g-lim-3", "4.1", "Game Three", seconds=600)
            mode1.grow("g-lim-1", 10)
            mode1.grow("g-lim-2", 10)
            mode1.grow("g-lim-3", 10)
        _attach_part("g-lim-1", s1, mode1.library)
        _attach_part("g-lim-2", s2, mode1.library)
        _attach_part("g-lim-3", s3, mode1.library)
        # Ensure deterministic begins_at ordering.
        fake_plex.STATE.grabs["g-lim-1"]["Metadata"]["Media"][0]["beginsAt"] = now
        fake_plex.STATE.grabs["g-lim-2"]["Metadata"]["Media"][0]["beginsAt"] = now + 10
        fake_plex.STATE.grabs["g-lim-3"]["Metadata"]["Media"][0]["beginsAt"] = now + 20

        _sync_and_rows(now)
        plexrec.tick(now)

        r1 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-lim-1'")
        r2 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-lim-2'")
        r3 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-lim-3'")
        assert r1["plex_copy_state"] == "copying"
        assert r2["plex_copy_state"] == "copying"
        assert r3["plex_copy_state"] == "waiting"
        assert not recorder.busy(r3["id"])
        assert not os.path.exists(recorder.broadcast_path(r3["uid"]))
        rj3 = c.get(f"/api/tv/recordings/{r3['id']}").json()["recording"]
        assert rj3["playable"] is False
        assert rj3["note"] == "Plex is recording"

        d1 = recorder.broadcast_path(r1["uid"])
        _until(lambda: os.path.exists(d1) and os.path.getsize(d1) == os.path.getsize(s1))

        # First copy finishes -> slot frees -> third starts copying.
        with g.allow():
            mode1.finish("g-lim-1", "rename")
            mode1.grow("g-lim-3", 10)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(r1["id"])), seconds=15)

        plexrec.tick(now + 15)
        r3 = recorder.get(r3["id"])
        assert r3["plex_copy_state"] == "copying"
        d3 = recorder.broadcast_path(r3["uid"])
        _until(lambda: os.path.exists(d3) and os.path.getsize(d3) == os.path.getsize(s3))


def test_the_last_opened_is_copied_first(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())

    with db.tx() as c:
        id1 = c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, source, title, "
            " begins_at, ends_at, plex_copy_state, created_at, updated_at) "
            "VALUES ('u-p1', 'recording', 'recording', 'plex', 'plex', 'First', ?, ?, 'looking', ?, ?)",
            (now, now + 600, now, now),
        ).lastrowid
        id2 = c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, source, title, "
            " begins_at, ends_at, watched_at, plex_copy_state, created_at, updated_at) "
            "VALUES ('u-p2', 'recording', 'recording', 'plex', 'plex', 'Second', ?, ?, ?, 'waiting', ?, ?)",
            (now + 10, now + 610, now + 1, now, now),
        ).lastrowid
        id3 = c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, source, title, "
            " begins_at, ends_at, watched_at, plex_copy_state, created_at, updated_at) "
            "VALUES ('u-p3', 'recording', 'recording', 'plex', 'plex', 'Third', ?, ?, ?, 'looking', ?, ?)",
            (now + 20, now + 620, now + 5, now, now),
        ).lastrowid

    # Last opened first (watched_at desc, NULLs last), then begins_at asc.
    assert follow.pick_to_copy(now + 10) == [id3, id2]

    # When nobody opened any, earliest begins_at wins.
    with db.tx() as c:
        c.execute("UPDATE recordings SET watched_at = NULL WHERE id IN (?, ?)", (id2, id3))
    assert follow.pick_to_copy(now + 10) == [id1, id2]

    # With plexrec_copies_max = 1 and id3 opened, id3 wins over id1.
    db.set_setting("plexrec_copies_max", "1")
    recorder._set(id3, watched_at=now + 20)
    assert follow.pick_to_copy(now + 20) == [id3]


def test_copy_off_lists_but_does_not_play(mode1, plex_folder_guard):
    _learn_places()
    now = int(time.time())
    db.set_setting("plexrec_copy", "0")
    c = TestClient(app)

    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        with g.allow():
            src = mode1.start("g-copy-off", "9.1", "No Copy Show", seconds=600)
            mode1.grow("g-copy-off", 15)
        _attach_part("g-copy-off", src, mode1.library)
        _sync_and_rows(now)
        plexrec.tick(now)
        plexrec.tick(now + 5)

        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-copy-off'")
        assert rec is not None
        assert rec["plex_copy_state"] == "off"
        assert not recorder.busy(rec["id"])
        assert not os.path.exists(recorder.broadcast_path(rec["uid"]))

        rj = c.get(f"/api/tv/recordings/{rec['id']}").json()["recording"]
        assert rj["playable"] is False
        assert rj["note"] == "Plex is recording. It plays here when Plex finishes."
        listed = c.get("/api/tv/home").json()["live_now"]
        assert any(item["id"] == rec["id"] for item in listed)
        assert c.get(f"/hls/{rec['uid']}/index.m3u8").status_code == 404


def test_max_copies_bounds(client):
    assert "plexrec_copies_max" in settings.NUMBERS
    assert settings.NUMBERS["plexrec_copies_max"] == (1, 8)
    assert "plexrec_copy" in settings.KEYS

    assert settings.apply({"plexrec_copies_max": "0"}) == []
    assert db.get_setting("plexrec_copies_max") == "1"

    assert settings.apply({"plexrec_copies_max": "20"}) == []
    assert db.get_setting("plexrec_copies_max") == "8"

    assert settings.apply({"plexrec_copies_max": "4"}) == []
    assert db.get_setting("plexrec_copies_max") == "4"

    assert settings.apply({"plexrec_copies_max": "bad"}) == ["plexrec_copies_max"]
    assert db.get_setting("plexrec_copies_max") == "4"

    r = client.post(
        "/settings/plex-recordings",
        data={
            "plexrec_list": "1",
            "plexrec_copy": "0",
            "plexrec_copies_max": "12",
            "plexrec_delete_in_plex": "1",
            "plexrec_scan_finished": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert db.get_setting("plexrec_copy") == "0"
    assert db.get_setting("plexrec_copies_max") == "8"
