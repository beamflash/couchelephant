"""Notices for Plex recording problems, and quiet issue-report counts."""
import json
import os
import time

import pytest

from app import db, folders, health, ondemand, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import notices, places, rows, switch
from app.reportbuild import build_report, make_scrubber, server_part
from tests.test_recorder import _until

LIB = lambda: os.environ["COUCHELEPHANT_LIBRARY"]  # noqa: E731


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    recorder.shutdown()
    ondemand.shutdown()


def _plexrec_notices():
    return [n for n in health.open_notices() if n["code"].startswith("plexrec_")]


def _insert_rec(uid: str, **cols) -> int:
    now = int(time.time())
    data = {
        "uid": uid,
        "kind": "recording",
        "state": "recording",
        "recorded_by": "plex",
        "source": "plex",
        "title": "Derby Match",
        "show_title": "Derby Match",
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


def test_no_file_notice_after_120s_and_clears_when_found(mode1):
    now = 5_000_000
    rid = _insert_rec(
        "u-nofile", state="recording", plex_copy_state="looking",
        plex_seen_at=now - 119, title="Big Match",
    )
    notices.sweep(now)
    assert _plexrec_notices() == []

    notices.sweep(now + 1)
    open_ = _plexrec_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == f"plexrec_no_file_{rid}"
    assert open_[0]["severity"] == "warn"
    assert open_[0]["detail"] == (
        "Plex is recording Big Match but CouchElephant can't see the file yet. "
        "It will keep looking."
    )

    recorder._set(rid, plex_copy_state="copying", plex_src_path="/tmp/fake.ts")
    notices.sweep(now + 10)
    assert _plexrec_notices() == []


def test_folder_notice_uses_describe_hint_and_clears_when_readable(mode1, tmp_path):
    now = 5_000_000
    missing = str(tmp_path / "missing-tv")
    db.set_setting(
        "plexrec_sections",
        json.dumps([
            {
                "key": "2",
                "title": "TV Shows",
                "type": "show",
                "locations": [{"plex": "/media/video/tv", "local": missing}],
            }
        ]),
    )
    notices.sweep(now)
    open_ = _plexrec_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == "plexrec_folder_2"
    assert open_[0]["severity"] == "warn"
    assert open_[0]["detail"] == (
        "CouchElephant can't read Plex's folder TV Shows. "
        "Plex recordings won't play here until it can."
    )
    desc = folders.describe(missing)
    assert desc["cmd"] in (open_[0]["hint"] or "") or desc["label"] in (open_[0]["hint"] or "")

    os.makedirs(missing, exist_ok=True)
    notices.sweep(now + 60)
    assert _plexrec_notices() == []

    # An unmapped location (local=None) also raises with folders.describe text.
    db.set_setting(
        "plexrec_sections",
        json.dumps([
            {
                "key": "3",
                "title": "Sports",
                "type": "show",
                "locations": [{"plex": "/media/sports", "local": None}],
            }
        ]),
    )
    notices.sweep(now + 120)
    open_ = _plexrec_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == "plexrec_folder_3"
    desc_unmapped = folders.describe("/media/sports")
    assert desc_unmapped["label"] in (open_[0]["hint"] or "")
    assert desc_unmapped["cmd"] in (open_[0]["hint"] or "")


def test_no_room_notice_and_clears_when_finished(mode1):
    now = 5_000_000
    rid = _insert_rec(
        "u-noroom", state="recording", plex_copy_state="no_room", title="Bowl Game",
    )
    notices.sweep(now)
    open_ = _plexrec_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == f"plexrec_no_room_{rid}"
    assert open_[0]["severity"] == "warn"
    assert open_[0]["detail"] == (
        "Not enough room to copy Bowl Game so it can play while recording. "
        "Plex's own recording is not affected."
    )

    recorder._set(rid, state="finished", ended_at=now + 30)
    notices.sweep(now + 60)
    assert _plexrec_notices() == []


def test_short_notice_and_clears_on_switch_or_cancel(mode1):
    now = 5_000_000
    uid = "b" * 32
    rid = _insert_rec(
        uid, state="finished", plex_copy_state="incomplete",
        ended_at=now - 60, title="City Cup",
    )
    vdir = recorder.view_dir(uid)
    os.makedirs(vdir, exist_ok=True)
    with open(recorder.playlist_path(uid), "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n#EXTINF:75.0,\nseg00000.ts\n#EXT-X-ENDLIST\n")

    notices.sweep(now)
    open_ = _plexrec_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == f"plexrec_short_{rid}"
    assert open_[0]["severity"] == "warn"
    assert open_[0]["detail"] == "Part of City Cup could not be copied. It plays up to 0:01:15."

    recorder._set(rid, state="in_plex")
    notices.sweep(now + 60)
    assert _plexrec_notices() == []


def test_no_final_notice_after_two_hours_and_clears_when_found(mode1):
    now = 5_000_000
    rid = _insert_rec(
        "u-nofinal", state="finished", plex_copy_state="complete",
        ended_at=now - 7199, title="Late Final",
    )
    notices.sweep(now)
    assert _plexrec_notices() == []

    notices.sweep(now + 1)
    open_ = _plexrec_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == f"plexrec_no_final_{rid}"
    assert open_[0]["severity"] == "warn"
    assert open_[0]["detail"] == (
        "Plex finished Late Final but CouchElephant can't find the final file. "
        "The copy is still here."
    )

    recorder._set(rid, plex_final_path="/tmp/final.ts")
    notices.sweep(now + 60)
    assert _plexrec_notices() == []


def test_untrusted_notice_when_held_and_clears_when_switched(mode1):
    now = 5_000_000
    rid = _insert_rec(
        "u-held", state="finished", plex_copy_state="complete",
        plex_switch_state="held", ended_at=now - 100,
        plex_final_path="/tmp/final.ts", title="Cut Match",
    )
    notices.sweep(now)
    open_ = _plexrec_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == f"plexrec_untrusted_{rid}"
    assert open_[0]["severity"] == "warn"
    assert open_[0]["detail"] == (
        "Plex changed Cut Match after recording and CouchElephant could not line "
        "the two up. It plays from its own copy."
    )

    recorder._set(rid, state="in_plex", plex_switch_state="ready")
    notices.sweep(now + 60)
    assert _plexrec_notices() == []


def test_cancel_delete_scan_and_mode_leave_raise_nothing_and_clear(mode1):
    now = 5_000_000
    # Canceled incomplete row raises nothing.
    _insert_rec(
        "u-cancel", state="finished", plex_copy_state="incomplete",
        plex_gone="canceled", plex_gone_at=now, ended_at=now - 8000, title="Canceled Show",
    )
    # Deleted row raises nothing.
    _insert_rec(
        "u-del", state="in_plex", plex_copy_state="incomplete",
        plex_gone="deleted", plex_gone_at=now, ended_at=now - 8000, title="Deleted Show",
    )
    # Scan-found row raises nothing.
    _insert_rec(
        "u-scan", state="in_plex", plex_copy_state="none",
        ended_at=now - 8000, title="Scanned Show",
    )
    notices.sweep(now)
    assert _plexrec_notices() == []

    # Open plexrec notice clears when leaving Mode 1 or turning plexrec_list off,
    # while unrelated notices (like epg_stale) stay untouched.
    health.record(
        [{"code": health.EPG_STALE, "severity": "bad", "title": "t", "detail": "d", "hint": None}],
        now, owns=health.PLEX_CODES,
    )
    _insert_rec("u-room", state="recording", plex_copy_state="no_room", title="Open Room")
    notices.sweep(now)
    assert len(_plexrec_notices()) == 1

    db.set_setting("plexrec_list", "0")
    plexrec.slow_tick(now + 10)
    assert _plexrec_notices() == []
    assert health.EPG_STALE in {n["code"] for n in health.open_notices()}

    db.set_setting("plexrec_list", "1")
    notices.sweep(now + 20)
    assert len(_plexrec_notices()) == 1
    db.set_setting("recorder_default", "couchelephant")
    plexrec.slow_tick(now + 30)
    assert _plexrec_notices() == []
    assert health.EPG_STALE in {n["code"] for n in health.open_notices()}


def test_a_good_recording_raises_nothing(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    with db.tx() as c:
        c.execute("DELETE FROM notices")
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        with g.allow():
            mode1.start("g-good", "9.1", "Clean Victory", seconds=12)
            mode1.grow("g-good", 10)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-good'")
        plexrec.tick(now)
        notices.sweep(now)
        assert health.open_notices() == []

        with g.allow():
            mode1.grow("g-good", 2)
        plexrec.tick(now + 5)
        dest = recorder.broadcast_path(rec["uid"])
        src = db.one("SELECT plex_src_path FROM recordings WHERE id = ?", (rec["id"],))["plex_src_path"]
        assert src
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        notices.sweep(now + 5)
        assert health.open_notices() == []

        with g.allow():
            mode1.finish("g-good", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)
        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        notices.sweep(now + 140)
        done = db.one("SELECT state FROM recordings WHERE id = ?", (rec["id"],))
        assert done["state"] == "in_plex"
        assert health.open_notices() == []


def test_the_report_has_counts_and_no_title_or_path(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)
    now = int(time.time())
    secret_title = "SecretDerbyBowlTitle"
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        with g.allow():
            mode1.start("g-rep", "9.1", secret_title, seconds=12, odd_name=False)
            mode1.grow("g-rep", 10)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-rep'")
        plexrec.tick(now)
        with g.allow():
            mode1.grow("g-rep", 2)
        plexrec.tick(now + 5)
        dest = recorder.broadcast_path(rec["uid"])
        src = db.one("SELECT plex_src_path FROM recordings WHERE id = ?", (rec["id"],))["plex_src_path"]
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        with g.allow():
            final = mode1.finish("g-rep", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)
        plexrec.tick(now + 15)
        plexrec.tick(now + 140)

    # Also open one notice so its counts and notice codes are exercised,
    # while checking that its title/folder never reach the report.
    _insert_rec("u-rep-note", state="recording", plex_copy_state="no_room", title="PrivateGameName")
    notices.sweep(now + 145)
    # Repeating sweep while open must not double-count the notice.
    notices.sweep(now + 200)

    srv = server_part(make_scrubber())
    rep = build_report(
        source="web", app={"v": "1"}, trigger={"kind": "manual"},
        app_log=[], server=srv, server_note=None, message="", email="",
        scrub=make_scrubber(),
    )
    pr = rep["server"]["plex_recordings"]
    assert set(pr) == {"followed", "copies", "maps_trusted", "maps_untrusted", "held", "notices"}
    assert pr["followed"] == 1
    assert pr["copies"] == 1
    assert pr["maps_trusted"] == 1
    assert pr["maps_untrusted"] == 0
    assert pr["held"] == 0
    assert pr["notices"] == 1

    blob = json.dumps(rep)
    assert secret_title not in blob
    assert "PrivateGameName" not in blob
    assert os.path.basename(final) not in blob
    assert LIB() not in blob
    assert "/media/video" not in blob


def test_counts_for_held_and_untrusted_and_unknown_key(mode1, tmp_path):
    from app.plexrec import audiomap

    now = 5_000_000
    assert notices.counts() == {
        "followed": 0,
        "copies": 0,
        "maps_trusted": 0,
        "maps_untrusted": 0,
        "held": 0,
        "notices": 0,
    }

    rid = _insert_rec("u-hold-cnt", state="finished", title="Held Count")
    rec = dict(db.one("SELECT * FROM recordings WHERE id = ?", (rid,)))
    switch.hold(rec, "no map yet", now)
    assert notices.counts()["held"] == 1

    # Retrying hold on an already-held row must not double-count.
    rec_held = dict(db.one("SELECT * FROM recordings WHERE id = ?", (rid,)))
    switch.hold(rec_held, "still held", now + 3600)
    assert notices.counts()["held"] == 1

    final = str(tmp_path / "f.ts")
    with open(final, "wb") as f:
        f.write(b"\x47" * 188)
    rid2 = _insert_rec("u-untrust-cnt", state="finished", title="Untrust Count")
    rec2 = dict(db.one("SELECT * FROM recordings WHERE id = ?", (rid2,)))
    switch.switch(rec2, audiomap.AudioMap([(0.0, 5.0, 0.0)], False, "gap"), final, now)
    assert notices.counts()["maps_untrusted"] == 1

    with pytest.raises(ValueError):
        notices.bump("unknown_key")

