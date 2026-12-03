"""Audio-map flow: background Mapper, held retries, 24 h recheck, and ad breaks."""
import json
import os
import shutil
import sys
import threading
import time

import pytest

from app import adskip, db, health, ondemand, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import audiomap, notices, places, rows, switch
from tests import fake_plex, teststreams
from tests.test_recorder import _until

LIB = lambda: os.environ["COUCHELEPHANT_LIBRARY"]  # noqa: E731
FAKE_COMSKIP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_comskip.py")


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    switch.mapper.stop()
    recorder.shutdown()
    adskip.shutdown()
    ondemand.shutdown()


def _real_media(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_FFMPEG", shutil.which("ffmpeg") or "ffmpeg")
    monkeypatch.setenv("COUCHELEPHANT_FFPROBE", shutil.which("ffprobe") or "ffprobe")


def _learn():
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)


def _row(rid: int):
    return dict(db.one("SELECT * FROM recordings WHERE id = ?", (rid,)))


def _insert_rec(uid: str, **cols) -> int:
    now = int(time.time())
    data = {
        "uid": uid,
        "kind": "recording",
        "state": "finished",
        "recorded_by": "plex",
        "source": "plex",
        "title": "Map Show",
        "show_title": "Map Show",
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


def _follow_to_finished(mode1, g, gid: str, vcn: str, title: str, now: int,
                        how: str = "rename", seconds: int = 40,
                        source: str | None = None, **finish_kw):
    first = max(1, seconds - 4)
    rest = max(1, seconds - first)
    with g.allow():
        mode1.start(gid, vcn, title, seconds=seconds, source=source)
        mode1.grow(gid, first)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        sync.refresh_grabs(plex)
    rows.from_grabs(now)
    rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = ?", (gid,))
    plexrec.tick(now)
    with g.allow():
        mode1.grow(gid, rest)
    plexrec.tick(now + 5)
    dest = recorder.broadcast_path(rec["uid"])
    src = _row(rec["id"])["plex_src_path"]
    assert src
    _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))

    with g.allow():
        final = mode1.finish(gid, how, **finish_kw)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        sync.refresh_grabs(plex)
    plexrec.tick(now + 10)
    _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)
    return _row(rec["id"]), final


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_a_cut_final_gets_a_trusted_map_and_switches(
        mode1, plex_folder_guard, tmp_path, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    _real_media(monkeypatch)
    _learn()
    src = str(tmp_path / "prog.ts")
    teststreams.program(src, 40, seed=7)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(
            mode1, g, "g-cut-map", "9.1", "Cut Map Show", now,
            how="cut", seconds=40, source=src, remove=[(10, 18)],
        )
        recorder._set(rec["id"], position=25.0)
        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        assert _row(rec["id"])["plex_switch_state"] == "mapping"
        assert switch.mapper.drain(timeout=30)

        done = _row(rec["id"])
        assert done["state"] == "in_plex"
        assert done["plex_switch_state"] == "ready"
        assert done["plex_path"] == final
        assert done["source_epoch"] == 1
        assert done["plex_switched_at"] == now + 140
        amap = audiomap.from_json(done["plex_map"])
        assert amap.trusted
        assert done["position"] == pytest.approx(17.0, abs=0.25)
        assert notices.counts()["maps_trusted"] == 1
        assert notices.counts()["held"] == 0


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_a_wrong_final_is_held_and_retried_at_1_and_24_hours_then_stops(
        mode1, plex_folder_guard, tmp_path, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    _real_media(monkeypatch)
    _learn()
    src = str(tmp_path / "prog_a.ts")
    wrong = str(tmp_path / "prog_b.ts")
    teststreams.program(src, 20, seed=101)
    teststreams.program(wrong, 20, seed=202)
    calls = []
    real_build = audiomap.build

    def spy_build(copy_path: str, final_path: str):
        calls.append((copy_path, final_path))
        return real_build(copy_path, final_path)

    monkeypatch.setattr(audiomap, "build", spy_build)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(
            mode1, g, "g-wrong", "9.1", "Wrong Final", now,
            how="rename", seconds=20, source=src,
        )
        with g.allow():
            shutil.copy(wrong, final)
            os.utime(final, (now + 15, now + 15))

        plexrec.tick(now + 15)
        t0 = now + 140
        plexrec.tick(t0)
        assert switch.mapper.drain(timeout=30)
        assert len(calls) == 1
        r1 = _row(rec["id"])
        assert r1["state"] == "finished"
        assert r1["plex_switch_state"] == "held"
        assert r1["plex_map_tries"] == 1
        assert r1["plex_map_next_at"] == t0 + 3600
        assert r1["plex_cut_uid"]

        # Before 1 hour: no retry.
        plexrec.tick(t0 + 3599)
        assert switch.mapper.drain(timeout=5)
        assert len(calls) == 1

        # At 1 hour: try 2 fails, next retry in 24 hours.
        t1 = t0 + 3600
        plexrec.tick(t1)
        assert switch.mapper.drain(timeout=30)
        assert len(calls) == 2
        r2 = _row(rec["id"])
        assert r2["plex_switch_state"] == "held"
        assert r2["plex_map_tries"] == 2
        assert r2["plex_map_next_at"] == t1 + 86400

        # Before 24 hours: no retry.
        plexrec.tick(t1 + 86399)
        assert switch.mapper.drain(timeout=5)
        assert len(calls) == 2

        # At 24 hours: try 3 fails, stops retrying.
        t2 = t1 + 86400
        plexrec.tick(t2)
        assert switch.mapper.drain(timeout=30)
        assert len(calls) == 3
        r3 = _row(rec["id"])
        assert r3["plex_switch_state"] == "held"
        assert r3["plex_map_tries"] == 3
        assert r3["plex_map_next_at"] is None

        # Much later: stays held and never retries again.
        plexrec.tick(t2 + 10 * 86400)
        assert switch.mapper.drain(timeout=5)
        assert len(calls) == 3


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_a_late_change_inside_24_hours_maps_again(
        mode1, plex_folder_guard, tmp_path, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    _real_media(monkeypatch)
    _learn()
    fake_plex.STATE.dvr_settings["comskipEnabled"] = "true"
    src = str(tmp_path / "prog.ts")
    teststreams.program(src, 40, seed=17)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(
            mode1, g, "g-late", "9.1", "Late Cut Show", now,
            how="rename", seconds=40, source=src,
        )
        recorder._set(rec["id"], position=25.0)
        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        first = _row(rec["id"])
        assert first["state"] == "in_plex"
        assert first["source_epoch"] == 1
        assert os.path.isfile(recorder.broadcast_path(rec["uid"]))

        # Inside 24 h, Plex replaces the final file with a cut version.
        with g.allow():
            tmp_cut = str(tmp_path / "late_cut.ts")
            teststreams.cut(final, tmp_cut, [(10, 18)])
            os.replace(tmp_cut, final)
            os.utime(final, (now + 600, now + 600))

        plexrec.slow_tick(now + 600)
        assert switch.mapper.drain(timeout=30)

        again = _row(rec["id"])
        assert again["state"] == "in_plex"
        assert again["plex_switch_state"] == "ready"
        assert again["source_epoch"] == 2
        assert again["plex_path"] == final
        amap = audiomap.from_json(again["plex_map"])
        assert amap.trusted
        assert len(amap.segments) == 2
        assert again["position"] == pytest.approx(17.0, abs=0.25)

        # Past 24 h from switched_at, a further change is ignored.
        with g.allow():
            with open(final, "ab") as f:
                f.write(b"\x47" * 188)
        switch.recheck(_row(rec["id"]), again["plex_switched_at"] + 86400)
        assert switch.mapper.drain(timeout=5)
        assert _row(rec["id"])["source_epoch"] == 2


def test_a_late_change_after_the_copy_is_gone_keeps_position_and_rescans(mode1, tmp_path):
    now = 5_000_000
    final = str(tmp_path / "final.ts")
    with open(final, "wb") as f:
        f.write(b"\x47" * 188 * 10)
    os.utime(final, (now - 100, now - 100))
    st = os.stat(final)

    rid = _insert_rec(
        "u-gone-copy",
        state="in_plex",
        plex_path=final,
        plex_final_path=final,
        plex_final_stat=json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": now - 100}),
        plex_switch_state="ready",
        plex_switched_at=now,
        position=123.0,
        ads_final=1,
        ads_fails=1,
        ads_tried_at=now - 50,
    )
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, 20.0, 40.0, 1)",
            (rid,),
        )
        c.execute(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, 100.0, 130.0, 1)",
            (rid,),
        )
    assert not os.path.exists(recorder.broadcast_path("u-gone-copy"))

    # Final file changes on disk inside 24 h while copy is gone.
    with open(final, "ab") as f:
        f.write(b"\x47" * 188 * 5)
    os.utime(final, (now + 600, now + 600))

    switch.recheck(_row(rid), now + 600)
    after = _row(rid)
    assert after["state"] == "in_plex"
    assert after["position"] == 123.0
    assert after["ads_final"] == 0
    assert after["ads_fails"] == 0
    assert after["ads_tried_at"] == 0
    assert db.query("SELECT * FROM ad_breaks WHERE recording_id = ?", (rid,)) == []

    # Stat was updated, so a second recheck does not wipe newly added breaks.
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, 15.0, 30.0, 1)",
            (rid,),
        )
    recorder._set(rid, ads_final=1)
    switch.recheck(_row(rid), now + 660)
    assert _row(rid)["ads_final"] == 1
    assert len(db.query("SELECT * FROM ad_breaks WHERE recording_id = ?", (rid,))) == 1


def test_breaks_inside_a_cut_are_dropped(mode1):
    rid = _insert_rec("u-drop-brk", ads_final=1, ads_fails=2, ads_tried_at=999)
    with db.tx() as c:
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, ?, ?, 1)",
            [(rid, 20.0, 40.0), (rid, 110.0, 140.0), (rid, 180.0, 200.0)],
        )
    amap = audiomap.AudioMap([(0.0, 100.0, 0.0), (100.0, 200.0, 150.0)], True)
    kept = switch.map_breaks(rid, amap)
    assert kept == 2
    rows_out = db.query(
        "SELECT start_s, end_s, final FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rid,),
    )
    assert [(r["start_s"], r["end_s"], r["final"]) for r in rows_out] == [
        (20.0, 40.0, 0),
        (130.0, 150.0, 0),
    ]
    rec = _row(rid)
    assert rec["ads_final"] == 0
    assert rec["ads_fails"] == 0
    assert rec["ads_tried_at"] == 0


def test_breaks_outside_are_shifted(mode1):
    rid = _insert_rec("u-shift-brk", ads_final=1, ads_fails=1, ads_tried_at=500)
    with db.tx() as c:
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, ?, ?, 1)",
            [
                (rid, 20.0, 40.0),
                (rid, 90.0, 120.0),
                (rid, 130.0, 175.0),
                (rid, 180.0, 210.0),
            ],
        )
    amap = audiomap.AudioMap([(0.0, 100.0, 0.0), (100.0, 200.0, 150.0)], True)
    kept = switch.map_breaks(rid, amap)
    assert kept == 4
    rows_out = db.query(
        "SELECT start_s, end_s, final FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rid,),
    )
    assert [(r["start_s"], r["end_s"], r["final"]) for r in rows_out] == [
        (20.0, 40.0, 0),
        (90.0, 100.0, 0),
        (100.0, 125.0, 0),
        (130.0, 160.0, 0),
    ]
    rec = _row(rid)
    assert rec["ads_final"] == 0
    assert rec["ads_fails"] == 0
    assert rec["ads_tried_at"] == 0


def test_offset_0_keeps_breaks(mode1):
    rid = _insert_rec("u-off0-brk", ads_final=1, ads_tried_at=500)
    with db.tx() as c:
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, ?, ?, 1)",
            [(rid, 50.0, 90.0), (rid, 200.0, 240.0)],
        )
    kept = switch.map_breaks(rid, audiomap.identity(600.0))
    assert kept == 2
    rows_out = db.query(
        "SELECT start_s, end_s, final FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rid,),
    )
    assert [(r["start_s"], r["end_s"], r["final"]) for r in rows_out] == [
        (50.0, 90.0, 1),
        (200.0, 240.0, 1),
    ]
    assert _row(rid)["ads_final"] == 1


def test_the_final_scan_on_the_final_file_replaces_mapped_breaks(mode1, tmp_path, monkeypatch):
    uid = "f" * 32
    copy_path = recorder.broadcast_path(uid)
    os.makedirs(os.path.dirname(copy_path), exist_ok=True)
    with open(copy_path, "wb") as f:
        f.write(b"\x47" * 188)
    final_path = str(tmp_path / "final.ts")
    with open(final_path, "wb") as f:
        f.write(b"\x47" * 188 * 2)

    now = int(time.time())
    rid = _insert_rec(
        uid,
        state="in_plex",
        plex_path=final_path,
        plex_final_path=final_path,
        plex_switch_state="ready",
        plex_switched_at=now,
        ended_at=now - 10,
        ads_final=1,
    )
    with db.tx() as c:
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, ?, ?, 1)",
            [(rid, 20.0, 40.0), (rid, 180.0, 210.0)],
        )
    switch.map_breaks(rid, audiomap.AudioMap([(0.0, 100.0, 0.0), (100.0, 200.0, 150.0)], True))

    seen_src = tmp_path / "seen_src.txt"
    wrapper = tmp_path / "comskip_wrap.py"
    wrapper.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"open({str(seen_src)!r}, 'w').write(sys.argv[-1])\n"
        f"os.execv({sys.executable!r}, [{sys.executable!r}, {FAKE_COMSKIP!r}, *sys.argv[1:]])\n"
    )
    wrapper.chmod(0o755)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps({
        "stop": str(tmp_path / "stop"),
        "reached": 0,
        "live": [],
        "final": [[15.0, 35.0], [125.0, 155.0]],
    }))
    monkeypatch.setattr(adskip, "COMSKIP", str(wrapper))
    monkeypatch.setenv("FAKE_COMSKIP_PLAN", str(plan_path))

    adskip.tick(now)
    _until(lambda: (adskip.tick(now + 1) or _row(rid)["ads_final"] == 1))

    assert seen_src.read_text() == final_path
    rows_out = db.query(
        "SELECT start_s, end_s, final FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rid,),
    )
    assert [(r["start_s"], r["end_s"], r["final"]) for r in rows_out] == [
        (15.0, 35.0, 1),
        (125.0, 155.0, 1),
    ]


def test_only_one_map_runs_at_a_time(mode1, tmp_path, monkeypatch):
    now = 5_000_000
    rids = []
    for i in range(2):
        uid = f"{i}" * 32
        copy_path = recorder.broadcast_path(uid)
        os.makedirs(os.path.dirname(copy_path), exist_ok=True)
        with open(copy_path, "wb") as f:
            f.write(b"\x47" * 188)
        final_path = str(tmp_path / f"final_{i}.ts")
        with open(final_path, "wb") as f:
            f.write(b"\x47" * 188 * 2)
        os.utime(final_path, (now - 200, now - 200))
        st = os.stat(final_path)
        rid = _insert_rec(
            uid,
            state="finished",
            plex_copy_state="complete",
            plex_final_path=final_path,
            plex_final_stat=json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": now - 200}),
        )
        rids.append(rid)

    lock = threading.Lock()
    active = 0
    max_active = 0
    calls = []

    def slow_build(copy_path: str, final_path: str):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            calls.append((copy_path, final_path))
        time.sleep(0.1)
        with lock:
            active -= 1
        return audiomap.identity(10.0)

    monkeypatch.setattr(audiomap, "build", slow_build)
    for rid in rids:
        switch.settle(_row(rid), None, now)
    assert switch.mapper.drain(timeout=10)
    assert max_active == 1
    assert len(calls) == 2
    for rid in rids:
        assert _row(rid)["state"] == "in_plex"


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_untrusted_count_and_notice(mode1, plex_folder_guard, tmp_path, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    _real_media(monkeypatch)
    _learn()
    src = str(tmp_path / "prog_a.ts")
    wrong = str(tmp_path / "prog_b.ts")
    teststreams.program(src, 20, seed=55)
    teststreams.program(wrong, 20, seed=66)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(
            mode1, g, "g-untrust", "9.1", "Untrusted Show", now,
            how="rename", seconds=20, source=src,
        )
        with g.allow():
            shutil.copy(wrong, final)
            os.utime(final, (now + 15, now + 15))

        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        assert switch.mapper.drain(timeout=30)
        notices.sweep(now + 140)

        assert notices.counts()["maps_untrusted"] == 1
        assert notices.counts()["held"] == 1
        assert notices.counts()["notices"] == 1
        codes = {n["code"] for n in health.open_notices()}
        assert f"{health.PLEXREC_UNTRUSTED}{rec['id']}" in codes

        # When the final file is fixed before the 1-hour retry, retry succeeds and clears notice.
        with g.allow():
            shutil.copy(src, final)
            os.utime(final, (now + 140 + 3600, now + 140 + 3600))
        plexrec.tick(now + 140 + 3600)
        plexrec.tick(now + 140 + 3600 + 120)
        assert switch.mapper.drain(timeout=30)
        notices.sweep(now + 140 + 3600 + 120)
        assert _row(rec["id"])["state"] == "in_plex"
        assert notices.counts()["maps_trusted"] == 1
        codes_after = {n["code"] for n in health.open_notices()}
        assert f"{health.PLEXREC_UNTRUSTED}{rec['id']}" not in codes_after
