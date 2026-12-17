"""Plex recordings: the mode, the settings, and the guards that keep
CouchElephant's own recorder off a row Plex made."""
import os
import time

import pytest

from app import db, folders, handover, library, overtime, passes, plexrec, recorder
from app.plex import Plex


def _plex_row(state, vcn="5.1", **kw):
    """A row for a Plex recording, inside its time window, as a later task
    would make it."""
    now = int(time.time())
    cols = {
        "uid": f"plex-{state}-{vcn}", "kind": "recording", "state": state,
        "title": "Plex Game", "show_title": "Plex Game", "channel_vcn": vcn,
        "channel_title": "KCTV", "begins_at": now - 60, "ends_at": now + 600,
        "starts_at": now - 60, "stops_at": now + 600, "started_at": now - 60,
        "ended_at": now - 5 if state != "recording" else None,
        "recorded_by": "plex", "source": "plex", "created_at": now,
        "updated_at": now, "moved_at": now - 30 * 86400 if state == "in_plex" else None,
    }
    cols.update(kw)
    names = ", ".join(cols)
    with db.tx() as c:
        cur = c.execute(f"INSERT INTO recordings ({names}) VALUES "
                        f"({', '.join('?' * len(cols))})", list(cols.values()))
    return cur.lastrowid


# What the list keeps about a Plex row's files in Plex, read from disk and
# never acted on: keeping it fresh is not touching the row. The view_*
# summary stays in the comparison, since only our own copy changes it.
_KEPT_FROM_DISK = ("od_seconds", "source_found")


def _row(rid):
    row = dict(db.one("SELECT * FROM recordings WHERE id = ?", (rid,)))
    for k in _KEPT_FROM_DISK:
        row.pop(k, None)
    return row


# ---------- the mode ----------

def test_mode_is_3_with_no_plex(no_plex):
    assert plexrec.mode() == 3


def test_mode_is_1_when_plex_records(plex_url):
    db.set_setting("recorder_default", "plex")
    assert plexrec.mode() == 1


def test_mode_is_1_when_the_recorder_cannot_run(plex_url, monkeypatch):
    db.set_setting("recorder_default", "auto")
    monkeypatch.setattr(recorder, "REC_DIR", "/nonexistent/recordings")
    assert not recorder.available()
    assert plexrec.mode() == 1


def test_mode_is_2_when_ce_records(plex_url):
    db.set_setting("recorder_default", "couchelephant")
    assert plexrec.mode() == 2
    db.set_setting("recorder_default", "auto")
    assert recorder.available()
    assert plexrec.mode() == 2


def test_on_needs_mode_1_the_recorder_and_the_list_setting(plex_url, monkeypatch):
    db.set_setting("recorder_default", "plex")
    assert plexrec.on()
    db.set_setting("plexrec_list", "0")
    assert not plexrec.on()
    db.set_setting("plexrec_list", "1")
    db.set_setting("recorder_default", "couchelephant")
    assert not plexrec.on()
    db.set_setting("recorder_default", "plex")
    monkeypatch.setattr(recorder, "REC_DIR", "/nonexistent/recordings")
    assert not plexrec.on()


def test_copying_follows_its_own_setting(plex_url):
    db.set_setting("recorder_default", "plex")
    assert plexrec.copying()
    db.set_setting("plexrec_copy", "0")
    assert not plexrec.copying()


def test_shown_is_true_for_ours_and_follows_on_for_plex(plex_url):
    ours = _plex_row("finished", recorded_by="couchelephant", uid="ours")
    theirs = _plex_row("finished", uid="theirs")
    db.set_setting("recorder_default", "plex")
    assert plexrec.shown(db.one("SELECT * FROM recordings WHERE id = ?", (theirs,)))
    db.set_setting("recorder_default", "couchelephant")
    assert plexrec.shown(db.one("SELECT * FROM recordings WHERE id = ?", (ours,)))
    assert not plexrec.shown(db.one("SELECT * FROM recordings WHERE id = ?", (theirs,)))


def test_mode_3_runs_nothing(no_plex):
    plexrec.tick()
    plexrec.slow_tick()
    assert db.one("SELECT COUNT(*) AS n FROM recordings")["n"] == 0
    # The no_plex guard would have failed the test if either built a client.


def test_defaults_are_the_spec_values(clean_db):
    want = {"plexrec_list": "1", "plexrec_copy": "1", "plexrec_copies_max": "2",
            "plexrec_delete_in_plex": "1", "plexrec_copy_idle_minutes": "10",
            "plexrec_cancel_keep_hours": "24", "plexrec_scan_finished": "1"}
    for k, v in want.items():
        assert db.get_setting(k) == v, k
    assert plexrec.number("plexrec_copies_max") == 2
    assert plexrec.flag("plexrec_scan_finished")


def test_the_new_columns_and_table_exist(clean_db):
    cols = {r["name"] for r in db.query("PRAGMA table_info(recordings)")}
    assert {"recorded_by", "plex_grab_id", "plex_section", "plex_src_path",
            "plex_copy_state", "plex_final_path", "plex_final_stat", "plex_map",
            "plex_switch_state", "plex_switched_at", "plex_map_tries",
            "plex_map_next_at", "plex_seen_at", "plex_pos_read_at", "plex_gone",
            "plex_gone_at", "plex_cut_uid", "source_epoch"} <= cols
    grabs = {r["name"] for r in db.query("PRAGMA table_info(plex_grabs)")}
    assert {"guid", "part_file"} <= grabs
    assert db.one("SELECT COUNT(*) AS n FROM plex_hidden")["n"] == 0
    row = db.one("SELECT recorded_by FROM recordings LIMIT 1")
    assert row is None
    rid = _plex_row("finished", recorded_by="couchelephant", uid="x")
    assert _row(rid)["recorded_by"] == "couchelephant"
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid) VALUES ('bare')")
    assert db.one("SELECT recorded_by FROM recordings WHERE uid = 'bare'")[0] == "couchelephant"


# ---------- Review Focus 1: CouchElephant's recorder never acts on a Plex row ----------

def test_ce_paths_never_touch_a_plex_row(mode1, tuner, plex_folder_guard):
    lib = os.environ["COUCHELEPHANT_LIBRARY"]
    plex_file = os.path.join(lib, "tv", "Plex Game", "Season 1", "Plex Game.ts")
    os.makedirs(os.path.dirname(plex_file), exist_ok=True)
    with open(plex_file, "wb") as f:
        f.write(b"\x47" * 188)
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, team_id, team_name, enabled, keep, keep_n, created_at) "
                  "VALUES ('team', 1, 'Plex Team', 1, 'last_n', 1, ?)", (int(time.time()),))
        pid = c.execute("SELECT id FROM passes").fetchone()[0]
    db.set_setting("oneoff_keep", "days_after_watched")
    db.set_setting("oneoff_keep_days", "1")
    old = int(time.time()) - 40 * 86400
    rows = []
    for i, state in enumerate(("recording", "finished", "in_plex")):
        rows.append(_plex_row(
            state, uid=f"plex-{state}", plex_path=plex_file, plex_rating_key=f"90{i}",
            pass_id=pid if state == "finished" else None,
            watched_through_at=old, position=500, watched_at=old,
            plex_position=500 if state == "in_plex" else None,   # Task 7: in_plex Plex rows now send
            begins_at=old + i if state != "recording" else int(time.time()) - 60,
            ended_at=old + 60 if state != "recording" else None))
    # Two more finished ones of the same rule, so a last-N rule has something to drop.
    for i in range(2):
        rows.append(_plex_row("finished", uid=f"plex-extra-{i}", pass_id=pid,
                              plex_path=plex_file, begins_at=old + 100 + i,
                              ended_at=old + 160, watched_through_at=old))
    before = {r: _row(r) for r in rows}
    seen = []
    real_pick = recorder.tuner.pick
    recorder.tuner.pick = lambda vcn, *a, **k: (seen.append(vcn), real_pick(vcn, *a, **k))[1]
    folder = os.path.join(lib, "tv")
    try:
        with plex_folder_guard(folder):
            now = int(time.time())
            recorder.tick()
            recorder.tick(now=now + 1000)           # past its stop time too
            handover.tick(wait=True)
            handover.tidy(now=now + 90 * 86400)
            assert library.due(now + 90 * 86400) == []
            library.due(now)
            assert recorder.tidy_keep(now + 90 * 86400) == []
            assert passes.keep_due(now + 90 * 86400) == []
            overtime.tick(now)
            folders.tick(now)
            handover.send_positions(now + 86400)
            for r in rows:
                with pytest.raises(handover.HandoverError):
                    handover.delete(recorder.get(r))
    finally:
        recorder.tuner.pick = real_pick
    assert seen == [], "a tuner was picked for a Plex row"
    assert os.path.exists(plex_file)
    for r, was in before.items():
        assert _row(r) == was, f"row {r} changed"
    assert not recorder.busy(rows[0])
    # Nothing was asked of Plex either.
    from tests import fake_plex
    assert not [m for m in fake_plex.STATE.requests if m[0] in ("DELETE", "PUT", "POST")]


def test_handover_delete_never_removes_a_plex_file(mode1, tmp_path, monkeypatch):
    lib = os.environ["COUCHELEPHANT_LIBRARY"]
    path = os.path.join(lib, "tv", "Plex Game.ts")
    with open(path, "wb") as f:
        f.write(b"\x47" * 188)
    rid = _plex_row("in_plex", plex_path=path, plex_rating_key="901")
    removed = []
    monkeypatch.setattr(os, "remove", lambda p, *a: removed.append(p))
    with pytest.raises(handover.HandoverError):
        handover.delete(recorder.get(rid))
    assert removed == []
    assert os.path.exists(path)
    assert db.one("SELECT 1 FROM recordings WHERE id = ?", (rid,))


def test_live_tv_does_not_join_a_plex_copy(mode1, tuner):
    rid = _plex_row("recording", vcn="5.1")
    assert recorder.recording_on("5.1") is None
    live = recorder.start_live("5.1", "Live")
    assert live != rid
    assert _row(live)["recorded_by"] == "couchelephant"
    assert _row(rid)["watched_at"] is None


def test_a_plex_row_does_not_stop_booking_the_same_airing(mode1, tuner):
    """`booked` is what says an airing is already recorded by us."""
    now = int(time.time())
    _plex_row("finished", airing_id="a-9", program_guid="g-9", channel_vcn="9.1",
              begins_at=now - 60)
    assert recorder.booked({"id": "a-9", "channel_vcn": "9.1", "begins_at": now - 60}) is None


def test_plexrec_tick_in_mode_1_builds_no_plex_it_has_no_use_for(mode1, monkeypatch):
    # Nothing is wired into tick yet, so it must not reach for a server.
    monkeypatch.setattr(Plex, "__init__", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("built a Plex client")))
    plexrec.tick()
    plexrec.slow_tick()
