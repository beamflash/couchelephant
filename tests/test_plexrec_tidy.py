"""Tidying Plex copies, cancels, held rows, orphans, and leaving Mode 1."""
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app import db, ondemand, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import places, rows, switch, tidy
from app.web import app
from tests import fake_plex, teststreams
from tests.test_recorder import _until

FAKE_OD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_ffmpeg_od.py")
LIB = lambda: os.environ["COUCHELEPHANT_LIBRARY"]  # noqa: E731


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    recorder.shutdown()
    ondemand.shutdown()


def _row(rid: int):
    r = db.one("SELECT * FROM recordings WHERE id = ?", (rid,))
    return dict(r) if r else None


def _seed_copy(uid: str) -> dict:
    """Create broadcast.ts, view/, ads/, and od/ for `uid`."""
    rdir = recorder.rec_dir(uid)
    vdir = recorder.view_dir(uid)
    adir = os.path.join(rdir, "ads")
    odir = ondemand.od_dir(uid)
    for d in (vdir, adir, odir):
        os.makedirs(d, exist_ok=True)
    bpath = recorder.broadcast_path(uid)
    with open(bpath, "wb") as f:
        f.write(b"\x47" * 188)
    with open(recorder.playlist_path(uid), "w") as f:
        f.write("#EXTM3U\n#EXT-X-ENDLIST\n")
    with open(os.path.join(adir, "0.edl"), "w") as f:
        f.write("10.0 20.0 0\n")
    with open(os.path.join(odir, "duration"), "w") as f:
        f.write("60.0")
    return {"b": bpath, "v": vdir, "a": adir, "o": odir}


def _copy_exists(paths: dict) -> bool:
    return any(os.path.exists(p) for p in paths.values())


def _copy_gone(paths: dict) -> bool:
    return all(not os.path.exists(p) for p in paths.values())


def _make_final(tmp_path, name="final.ts") -> str:
    p = str(tmp_path / name)
    with open(p, "wb") as f:
        f.write(b"\x47" * 188)
    os.utime(p, (1000, 1000))
    return p


def _insert_rec(uid: str, **cols) -> int:
    now = int(time.time())
    data = {
        "uid": uid,
        "kind": "recording",
        "state": "in_plex",
        "recorded_by": "plex",
        "source": "plex",
        "title": "Test Show",
        "show_title": "Test Show",
        "created_at": now,
        "updated_at": now,
    }
    data.update(cols)
    names = ", ".join(data)
    with db.tx() as c:
        cur = c.execute(
            f"INSERT INTO recordings ({names}) VALUES ({', '.join('?' * len(data))})",
            list(data.values()),
        )
    return cur.lastrowid


def _setup_od_ffmpeg(tmp_path, monkeypatch):
    wrapper = tmp_path / "ffmpeg"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_OD} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setattr(recorder, "FFMPEG", str(wrapper))
    monkeypatch.setenv("FAKE_FFMPEG_LOG", str(tmp_path / "ff.log"))
    ondemand.allow()
    db.set_setting("recorder_encoder", "software")


def test_copy_removed_when_every_condition_holds_and_not_before(mode1, tmp_path, monkeypatch):
    now = 5_000_000
    final = _make_final(tmp_path)
    db.set_setting("plexrec_removal_on", "0")
    db.set_setting("plexrec_copy_idle_minutes", "10")

    # 1) Held row (not in_plex + ready) keeps its copy.
    rid_held = _insert_rec(
        "u-held", state="finished", plex_switch_state="held",
        plex_final_path=final, ended_at=now - 1000,
    )
    p_held = _seed_copy("u-held")
    switch.stable(_row(rid_held), final, now - 200)
    switch.stable(_row(rid_held), final, now)
    tidy.tidy(now)
    assert _copy_exists(p_held)

    # 2) Watched recently keeps its copy.
    rid = _insert_rec(
        "u-ready", state="in_plex", plex_switch_state="ready",
        plex_path=final, plex_final_path=final, plex_switched_at=now - 1000,
        watched_at=now - 599,
    )
    paths = _seed_copy("u-ready")
    switch.stable(_row(rid), final, now - 200)
    tidy.tidy(now)
    assert _copy_exists(paths)

    # 3) Active ondemand run keeps its copy even when watched_at is old.
    recorder._set(rid, watched_at=now - 700)
    monkeypatch.setattr(ondemand, "running", lambda u: u == "u-ready")
    tidy.tidy(now)
    assert _copy_exists(paths)
    monkeypatch.setattr(ondemand, "running", lambda u: False)

    # 4) Unstable final file keeps its copy.
    with open(final, "ab") as f:
        f.write(b"\x47" * 188)
    tidy.tidy(now)
    assert _copy_exists(paths)
    tidy.tidy(now + 119)
    assert _copy_exists(paths)

    # 5) Every condition now holds: copy files go, row and final file stay.
    tidy.tidy(now + 120)
    assert _copy_gone(paths)
    assert _row(rid) is not None
    assert os.path.isfile(final)


def test_idle_minutes_setting_is_used(mode1, tmp_path):
    now = 5_000_000
    final = _make_final(tmp_path)
    db.set_setting("plexrec_removal_on", "0")
    db.set_setting("plexrec_copy_idle_minutes", "30")

    rid = _insert_rec(
        "u-idle", state="in_plex", plex_switch_state="ready",
        plex_path=final, plex_final_path=final, plex_switched_at=now - 3600,
        watched_at=now - 1200,
    )
    paths = _seed_copy("u-idle")
    switch.stable(_row(rid), final, now - 200)

    # 20 minutes idle < 30: kept even though > default 10.
    tidy.tidy(now)
    assert _copy_exists(paths)

    # 30 minutes idle: removed.
    tidy.tidy(now + 600)
    assert _copy_gone(paths)
    assert _row(rid) is not None


def test_held_copy_kept_14_days_then_moves_to_the_final_file(mode1, tmp_path):
    t0 = 5_000_000
    final = _make_final(tmp_path)
    cut_uid = "c" * 32
    rid = _insert_rec(
        "u-held14", state="finished", plex_switch_state="held",
        plex_final_path=final, plex_cut_uid=cut_uid,
        position=42.0, ads_final=1, ads_fails=2, ads_tried_at=t0,
        ended_at=t0, updated_at=t0,
    )
    paths = _seed_copy("u-held14")
    os.makedirs(ondemand.od_dir(cut_uid), exist_ok=True)
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, 10, 20, 1)",
            (rid,),
        )

    tidy.tidy(t0 + 14 * 86400 - 1)
    mid = _row(rid)
    assert mid["state"] == "finished"
    assert mid["plex_switch_state"] == "held"
    assert _copy_exists(paths)

    done_at = t0 + 14 * 86400
    tidy.tidy(done_at)
    done = _row(rid)
    assert done["state"] == "in_plex"
    assert done["plex_path"] == final
    assert done["plex_switch_state"] == "ready"
    assert done["plex_switched_at"] == done_at
    assert done["position"] == 0
    assert done["plex_cut_uid"] is None
    assert done["ads_final"] == 0
    assert done["ads_fails"] == 0
    assert done["ads_tried_at"] == 0
    assert db.query("SELECT * FROM ad_breaks WHERE recording_id = ?", (rid,)) == []
    assert _copy_gone(paths)
    assert not os.path.exists(recorder.rec_dir(cut_uid))


def test_playing_the_cut_version_ends_the_hold(mode1, tmp_path, monkeypatch):
    now = 5_000_000
    final = str(tmp_path / "cut_final.ts")
    if teststreams.available():
        teststreams.program(final, 8, seed=19)
    else:
        with open(final, "wb") as f:
            f.write(b"\x47" * 188 * 10)
    cut_uid = "d" * 32
    rid = _insert_rec(
        "a" * 32, state="finished", plex_switch_state="held",
        plex_final_path=final, plex_cut_uid=cut_uid,
        position=33.0, ads_final=1, ads_fails=1, ads_tried_at=now,
        ended_at=now - 100, updated_at=now - 100,
    )
    paths = _seed_copy("a" * 32)
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, 5, 15, 1)",
            (rid,),
        )

    tidy.tidy(now)
    assert _row(rid)["plex_switch_state"] == "held"
    assert _copy_exists(paths)

    _setup_od_ffmpeg(tmp_path, monkeypatch)
    if not teststreams.available():
        os.makedirs(ondemand.od_dir(cut_uid), exist_ok=True)
        with open(os.path.join(ondemand.od_dir(cut_uid), "duration"), "w") as f:
            f.write("8.0")
    c = TestClient(app)
    r = c.get(f"/hls/{cut_uid}/index.m3u8?start=0")
    assert r.status_code == 200

    # While an ondemand run for cut_uid is still active, hold waits; once done it ends.
    monkeypatch.setattr(ondemand, "running", lambda u: u == cut_uid)
    tidy.tidy(now + 10)
    assert _row(rid)["plex_switch_state"] == "held"

    monkeypatch.setattr(ondemand, "running", lambda u: False)
    tidy.tidy(now + 20)
    done = _row(rid)
    assert done["state"] == "in_plex"
    assert done["plex_path"] == final
    assert done["plex_switch_state"] == "ready"
    assert done["plex_switched_at"] == now + 20
    assert done["position"] == 0
    assert done["plex_cut_uid"] is None
    assert done["ads_final"] == 0
    assert done["ads_fails"] == 0
    assert done["ads_tried_at"] == 0
    assert db.query("SELECT * FROM ad_breaks WHERE recording_id = ?", (rid,)) == []
    assert _copy_gone(paths)


def test_copy_kept_through_recheck_when_plex_removal_is_on(mode1, tmp_path):
    now = int(time.time())
    fake_plex.STATE.dvr_settings["comskipEnabled"] = "false"
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        assert not rows.removal_on(plex)

    fake_plex.STATE.dvr_settings["comskipEnabled"] = "true"
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        assert rows.removal_on(plex)

    plexrec.slow_tick(now)
    assert db.get_setting("plexrec_removal_on") == "1"

    final = _make_final(tmp_path)
    rid = _insert_rec(
        "u-recheck", state="in_plex", plex_switch_state="ready",
        plex_path=final, plex_final_path=final, plex_switched_at=now,
    )
    paths = _seed_copy("u-recheck")
    switch.stable(_row(rid), final, now - 200)

    # Inside 24 hours: copy is kept even with no recent watch.
    tidy.tidy(now + 86399)
    assert _copy_exists(paths)

    # After 24 hours: copy is removed.
    tidy.tidy(now + 86400)
    assert _copy_gone(paths)
    assert _row(rid) is not None


def test_cancel_keeps_the_copy_24_hours_then_removes_it(
        mode1, plex_folder_guard, client, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        with g.allow():
            mode1.start("g-cancel", "9.1", "Rain Delay", seconds=600)
            mode1.grow("g-cancel", 2)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-cancel'")
        plexrec.tick(now)
        with g.allow():
            mode1.grow("g-cancel", 4)
        plexrec.tick(now + 5)
        dest = recorder.broadcast_path(rec["uid"])
        src = _row(rec["id"])["plex_src_path"]
        assert src
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))

        with g.allow():
            mode1.finish("g-cancel", "cancel")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)

        cancel_at = now + 10
        plexrec.tick(cancel_at)
        _until(lambda: not recorder.busy(rec["id"]), seconds=15)

        got = _row(rec["id"])
        assert got["state"] == "finished"
        assert got["plex_gone"] == "canceled"
        assert got["plex_gone_at"] == cancel_at
        assert os.path.exists(dest)

        listed = [x for x in client.get("/api/tv/recordings").json()["recorded"]
                  if x["id"] == rec["id"]]
        assert len(listed) == 1
        assert listed[0]["note"] == "Plex canceled this"
        assert listed[0]["end_note"] == "Plex canceled this recording."

        tidy.tidy(cancel_at + 24 * 3600 - 1)
        assert _row(rec["id"]) is not None
        assert os.path.exists(dest)

        tidy.tidy(cancel_at + 24 * 3600)
        assert _row(rec["id"]) is None
        assert not os.path.exists(recorder.rec_dir(rec["uid"]))


def test_cancel_keep_hours_setting_is_used(mode1):
    now = 5_000_000
    db.set_setting("plexrec_cancel_keep_hours", "6")
    rid = _insert_rec("u-ck", state="recording", plex_copy_state="off")
    _seed_copy("u-ck")
    tidy.on_cancel(_row(rid), now)

    assert _row(rid)["plex_gone"] == "canceled"
    tidy.tidy(now + 6 * 3600 - 1)
    assert _row(rid) is not None

    tidy.tidy(now + 6 * 3600)
    assert _row(rid) is None
    assert not os.path.exists(recorder.rec_dir("u-ck"))


def test_cancel_while_watched_waits(mode1, monkeypatch):
    now = 5_000_000
    rid = _insert_rec("u-cw", state="recording", plex_copy_state="off")
    _seed_copy("u-cw")
    tidy.on_cancel(_row(rid), now)

    t1 = now + 24 * 3600
    recorder._set(rid, watched_at=t1 - 30)
    tidy.tidy(t1)
    assert _row(rid) is not None

    monkeypatch.setattr(ondemand, "running", lambda u: u == "u-cw")
    tidy.tidy(t1 + 300)
    assert _row(rid) is not None

    monkeypatch.setattr(ondemand, "running", lambda u: False)
    tidy.tidy(t1 + 300)
    assert _row(rid) is None
    assert not os.path.exists(recorder.rec_dir("u-cw"))


def test_delete_while_plex_records_hides_and_stops_the_copy(
        mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)
    now = int(time.time())
    db.set_setting("plexrec_delete_in_plex", "0")
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        with g.allow():
            grab_file = mode1.start("g-delrun", "9.1", "Live Show", seconds=600)
            mode1.grow("g-delrun", 2)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-delrun'")
        plexrec.tick(now)
        with g.allow():
            mode1.grow("g-delrun", 4)
        plexrec.tick(now + 5)
        assert recorder.busy(rec["id"])
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) > 0)

        rows.delete(_row(rec["id"]))
        assert not recorder.busy(rec["id"])
        assert _row(rec["id"]) is None
        assert not os.path.exists(recorder.rec_dir(rec["uid"]))
        assert db.one("SELECT 1 FROM plex_hidden WHERE key = 'grab:g-delrun'") is not None
        assert fake_plex.STATE.item_deleted == []
        assert os.path.exists(grab_file)

        # With setting on and ratingKey set, delete stops the follower and deletes in Plex.
        db.set_setting("plexrec_delete_in_plex", "1")
        with g.allow():
            mode1.start("g-delrun2", "9.1", "Live Show 2", seconds=600)
            mode1.grow("g-delrun2", 2)
        fake_plex.STATE.grabs["g-delrun2"]["Metadata"]["ratingKey"] = "9002"
        fake_plex.STATE.items["9002"] = {"ratingKey": "9002", "type": "episode", "title": "Live Show 2"}
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec2 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-delrun2'")
        plexrec.tick(now)
        with g.allow():
            mode1.grow("g-delrun2", 4)
        plexrec.tick(now + 5)
        assert recorder.busy(rec2["id"])
        dest2 = recorder.broadcast_path(rec2["uid"])
        _until(lambda: os.path.exists(dest2) and os.path.getsize(dest2) > 0)

        rows.delete(_row(rec2["id"]))
        assert not recorder.busy(rec2["id"])
        assert _row(rec2["id"]) is None
        assert not os.path.exists(recorder.rec_dir(rec2["uid"]))
        assert fake_plex.STATE.item_deleted == ["9002"]


def test_orphans_are_removed_and_ce_folders_are_not(mode1):
    now = 5_000_000
    ce_uid = "1" * 32
    plex_uid = "2" * 32
    cut_uid = "3" * 32
    gone_uid = "4" * 32
    orphan_uid = "5" * 32
    orphan_cut_uid = "6" * 32

    _insert_rec(ce_uid, recorded_by="couchelephant", state="finished")
    _insert_rec(plex_uid, recorded_by="plex", state="finished", plex_switch_state="held",
                plex_cut_uid=cut_uid)
    _insert_rec(gone_uid, recorded_by="plex", state="in_plex", plex_gone="deleted",
                plex_gone_at=now - 600)

    ce_paths = _seed_copy(ce_uid)
    plex_paths = _seed_copy(plex_uid)
    os.makedirs(ondemand.od_dir(cut_uid), exist_ok=True)
    _seed_copy(gone_uid)
    _seed_copy(orphan_uid)
    os.makedirs(ondemand.od_dir(orphan_cut_uid), exist_ok=True)
    lib_dir = os.path.join(recorder.REC_DIR, "library")
    os.makedirs(lib_dir, exist_ok=True)

    removed = tidy.orphans(now)
    assert removed >= 2
    assert _copy_exists(ce_paths)
    assert _copy_exists(plex_paths)
    assert os.path.isdir(recorder.rec_dir(cut_uid))
    assert os.path.isdir(lib_dir)
    assert not os.path.exists(recorder.rec_dir(orphan_uid))
    assert not os.path.exists(recorder.rec_dir(orphan_cut_uid))
    assert not os.path.exists(recorder.rec_dir(gone_uid))
    assert db.one("SELECT 1 FROM recordings WHERE uid = ?", (gone_uid,)) is None


def test_leaving_mode_1_stops_copies_and_deletes_nothing_in_plex(
        mode1, plex_folder_guard, client, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        with g.allow():
            grab_file = mode1.start("g-leave", "9.1", "Bowl Game", seconds=600)
            mode1.grow("g-leave", 2)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-leave'")
        plexrec.tick(now)
        with g.allow():
            mode1.grow("g-leave", 4)
        plexrec.tick(now + 5)
        assert recorder.busy(rec["id"])
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) > 0)

        # Viewer is watching while Mode 1 is turned off.
        recorder._set(rec["id"], watched_at=now)
        db.set_setting("recorder_default", "couchelephant")
        assert plexrec.mode() == 2

        plexrec.tick(now + 10)
        assert not recorder.busy(rec["id"])
        assert _row(rec["id"]) is not None
        assert os.path.exists(dest)
        assert fake_plex.STATE.item_deleted == []
        assert not [m for m in fake_plex.STATE.requests if m[0] == "DELETE"]
        assert os.path.exists(grab_file)

        # Hidden from lists.
        home = client.get("/api/tv/home").json()
        assert not [x for x in home["live_now"] if x["id"] == rec["id"]]
        assert not [x for x in home["recent"] if x["id"] == rec["id"]]
        assert not [x for x in client.get("/api/tv/recordings").json()["recorded"]
                    if x["id"] == rec["id"]]

        # Once viewer goes idle, copies are tidied up; row stays hidden, Plex untouched.
        plexrec.slow_tick(now + 700)
        assert not os.path.exists(dest)
        assert not os.path.exists(recorder.view_dir(rec["uid"]))
        assert _row(rec["id"]) is not None
        assert fake_plex.STATE.item_deleted == []
