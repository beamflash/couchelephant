"""Switching a finished Plex recording to Plex's final file, or holding the copy."""
import json
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app import db, handover, ondemand, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import audiomap, places, rows, switch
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


def _learn():
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)


def _row(rid: int):
    return dict(db.one("SELECT * FROM recordings WHERE id = ?", (rid,)))


def _setup_od_ffmpeg(tmp_path, monkeypatch):
    wrapper = tmp_path / "ffmpeg"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_OD} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setattr(recorder, "FFMPEG", str(wrapper))
    monkeypatch.setenv("FAKE_FFMPEG_LOG", str(tmp_path / "ff.log"))
    ondemand.allow()
    db.set_setting("recorder_encoder", "software")


def _follow_to_finished(mode1, g, gid: str, vcn: str, title: str, now: int,
                        how: str = "rename", seconds: int = 12,
                        source: str | None = None, **finish_kw):
    first = max(1, seconds - 2)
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


def test_final_found_by_title_and_date(mode1):
    _learn()
    now = int(time.time())
    day_now = time.strftime("%Y-%m-%d", time.localtime(now))
    day_old = time.strftime("%Y-%m-%d", time.localtime(now - 86400))

    final_old = os.path.join(LIB(), "tv", "Football", "Season 1", "old.ts")
    final_new = os.path.join(LIB(), "tv", "Football", "Season 1", "new.ts")
    os.makedirs(os.path.dirname(final_new), exist_ok=True)
    with open(final_old, "wb") as f:
        f.write(b"\x47" * 188)
    with open(final_new, "wb") as f:
        f.write(b"\x47" * 188 * 2)

    fake_plex.STATE.items["501"] = {
        "ratingKey": "501", "type": "episode", "title": "Week 1",
        "grandparentTitle": "Football", "originallyAvailableAt": day_old,
        "addedAt": now + 10, "duration": 60000, "_section": "2",
        "Media": [{"container": "mpegts", "origin": "dvr", "Part": [{"file": "/media/video/tv/Football/Season 1/old.ts"}]}],
    }
    fake_plex.STATE.items["502"] = {
        "ratingKey": "502", "type": "episode", "title": "Week 1",
        "grandparentTitle": "Football", "originallyAvailableAt": day_now,
        "addedAt": now - 600, "duration": 60000, "_section": "2",
        "Media": [{"container": "mpegts", "origin": "dvr", "Part": [{"file": "/media/video/tv/Football/Season 1/new.ts"}]}],
    }
    fake_plex.STATE.items["503"] = {
        "ratingKey": "503", "type": "episode", "title": "Week 1",
        "grandparentTitle": "Football", "originallyAvailableAt": day_now,
        "addedAt": now + 20, "duration": 60000, "_section": "2",
        "Media": [{"container": "mpegts", "origin": "dvr", "Part": [{"file": "/media/video/tv/Football/Season 1/new.ts"}]}],
    }

    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, plex_grab_id, plex_section, "
            "title, show_title, ptype, begins_at, ends_at, starts_at, stops_at, started_at, "
            "ended_at, created_at, updated_at) "
            "VALUES ('u-find', 'recording', 'finished', 'plex', 'g-hide-check', '2', "
            "'Week 1', 'Football', 'episode', ?, ?, ?, ?, ?, ?, ?, ?)",
            (now, now + 60, now - 60, now + 60, now, now + 55, now, now),
        )
        rid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("INSERT INTO plex_hidden (key, hidden_at) VALUES ('grab:g-hide-check', ?)", (now,))

    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        got = rows.find_final(plex, _row(rid), now + 60)

    assert got is not None and str(got["ratingKey"]) == "503"
    updated = _row(rid)
    assert updated["plex_rating_key"] == "503"
    assert updated["plex_final_path"] == final_new
    assert db.one("SELECT 1 FROM plex_hidden WHERE key = 'item:503'") is not None


def test_final_must_be_stable_for_120_s(mode1, tmp_path):
    final = str(tmp_path / "final.ts")
    with open(final, "wb") as f:
        f.write(b"\x47" * 188)
    os.utime(final, (1000, 1000))
    now = 2000
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, plex_final_path, "
            "created_at, updated_at) VALUES ('u-stab', 'recording', 'finished', 'plex', ?, ?, ?)",
            (final, now, now),
        )
        rid = c.execute("SELECT last_insert_rowid()").fetchone()[0]

    assert not switch.stable(_row(rid), final, now)
    stat = json.loads(_row(rid)["plex_final_stat"])
    assert stat["since"] == now
    assert not switch.stable(_row(rid), final, now + 119)
    assert switch.stable(_row(rid), final, now + 120)

    # Touching the file resets the 120 s timer.
    with open(final, "ab") as f:
        f.write(b"\x47" * 188)
    assert not switch.stable(_row(rid), final, now + 130)
    assert not switch.stable(_row(rid), final, now + 249)
    assert switch.stable(_row(rid), final, now + 250)


def test_final_not_found_stays_on_the_copy(mode1):
    _learn()
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, plex_section, "
            "plex_copy_state, title, show_title, begins_at, ends_at, starts_at, stops_at, "
            "started_at, ended_at, created_at, updated_at) "
            "VALUES ('u-nf', 'recording', 'finished', 'plex', '2', 'complete', "
            "'Missing Ep', 'Missing Show', ?, ?, ?, ?, ?, ?, ?, ?)",
            (now - 60, now, now - 60, now, now - 60, now, now, now),
        )
        rid = c.execute("SELECT last_insert_rowid()").fetchone()[0]

    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        switch.settle(_row(rid), plex, now + 300)

    got = _row(rid)
    assert got["state"] == "finished"
    assert got["plex_path"] is None
    assert got["plex_final_path"] is None
    assert (got["plex_switch_state"] or "") == ""


def test_same_bytes_switches_with_offset_0(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    _learn()
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(mode1, g, "g-same", "9.1", "Same Show", now, how="rename")
        assert rec["state"] == "finished"
        assert rec["plex_copy_state"] == "complete"

        plexrec.tick(now + 15)
        mid = _row(rec["id"])
        assert mid["state"] == "finished"
        assert mid["plex_final_path"] == final

        plexrec.tick(now + 140)
        done = _row(rec["id"])
        assert done["state"] == "in_plex"
        assert done["plex_path"] == final
        assert done["plex_switch_state"] == "ready"
        assert done["plex_switched_at"] == now + 140
        assert done["source_epoch"] == 1
        amap = audiomap.AudioMap.from_json(done["plex_map"])
        assert amap.trusted
        assert amap.forward(5.0) == (5.0, False)


def test_a_row_without_a_copy_goes_straight_to_the_final_file(mode1, plex_folder_guard):
    _learn()
    db.set_setting("plexrec_copy", "0")
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        with g.allow():
            mode1.start("g-nocopy", "9.1", "No Copy Show", seconds=60)
            mode1.grow("g-nocopy", 60)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-nocopy'")
        assert rec["plex_copy_state"] == "off"

        with g.allow():
            final = mode1.finish("g-nocopy", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)

        plexrec.tick(now + 5)
        mid = _row(rec["id"])
        assert mid["state"] == "finished"
        assert mid["plex_final_path"] == final

        plexrec.tick(now + 130)
        done = _row(rec["id"])
        assert done["state"] == "in_plex"
        assert done["plex_path"] == final
        assert done["plex_switch_state"] == "ready"
        assert done["source_epoch"] == 1


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_a_cut_final_is_held_on_the_copy(mode1, plex_folder_guard, tmp_path, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    monkeypatch.setattr(
        audiomap, "build",
        lambda *_a, **_kw: audiomap.AudioMap([], False, "untrusted"),
    )
    _learn()
    src = str(tmp_path / "prog.ts")
    teststreams.program(src, 14, seed=7)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(
            mode1, g, "g-cut", "9.1", "Cut Show", now,
            how="cut", seconds=14, source=src, remove=[(4, 8)],
        )
        assert rec["state"] == "finished"
        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        assert switch.mapper.drain(timeout=15)
        held = _row(rec["id"])
        assert held["state"] == "finished"
        assert held["plex_switch_state"] == "held"
        assert held["plex_cut_uid"] and len(held["plex_cut_uid"]) == 32
        assert held["plex_map_next_at"] == now + 140 + 3600
        assert held["plex_path"] is None


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_held_plays_the_copy_and_offers_the_cut_version(mode1, plex_folder_guard, tmp_path, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    monkeypatch.setattr(
        audiomap, "build",
        lambda *_a, **_kw: audiomap.AudioMap([], False, "untrusted"),
    )
    _learn()
    src = str(tmp_path / "prog.ts")
    teststreams.program(src, 14, seed=11)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(
            mode1, g, "g-held-play", "9.1", "Held Play", now,
            how="cut", seconds=14, source=src, remove=[(4, 8)],
        )
        # Seed a complete viewing copy playlist so the copy plays normally.
        vdir = recorder.view_dir(rec["uid"])
        os.makedirs(vdir, exist_ok=True)
        with open(recorder.playlist_path(rec["uid"]), "w") as f:
            f.write("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nseg00000.ts\n#EXT-X-ENDLIST\n")
        with open(os.path.join(vdir, "seg00000.ts"), "wb") as f:
            f.write(b"copyseg")

        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        assert switch.mapper.drain(timeout=15)
        held = _row(rec["id"])
        cut_uid = held["plex_cut_uid"]
        assert cut_uid

        _setup_od_ffmpeg(tmp_path, monkeypatch)
        try:
            c = TestClient(app)
            info = c.get(f"/api/tv/recordings/{held['id']}").json()["recording"]
            assert info["playlist"].endswith(f"/hls/{held['uid']}/master.m3u8?e=0")
            assert info["cut_playlist"].endswith(f"/hls/{cut_uid}/master.m3u8?start=0")
            assert info["epoch"] == 0

            # Copy playlist serves the copy.
            copy_idx = c.get(f"/hls/{held['uid']}/index.m3u8")
            assert copy_idx.status_code == 200
            assert "seg00000.ts" in copy_idx.text

            # Cut playlist serves the cut final file from 0.
            cut_master = c.get(f"/hls/{cut_uid}/master.m3u8?start=0")
            assert cut_master.status_code == 200
            assert "index.m3u8?start=0" in cut_master.text
            cut_idx = c.get(f"/hls/{cut_uid}/index.m3u8?start=0")
            assert cut_idx.status_code == 200
            assert "#EXT-X-START:TIME-OFFSET=0,PRECISE=YES" in cut_idx.text
            assert "#EXT-X-ENDLIST" in cut_idx.text
            cut_seg = c.get(f"/hls/{cut_uid}/seg00000.ts")
            assert cut_seg.status_code == 200 and cut_seg.content == b"ts0"

            # Stream endpoint also supports cut=1.
            stream_cut = c.get(f"/api/tv/recordings/{held['id']}/stream?cut=1").json()
            assert f"/hls/{cut_uid}/master.m3u8" in stream_cut["playlist"]

            # Posting position for the cut uid or with cut=1 stores no resume position.
            recorder._set(held["id"], position=22.0, watched_at=1000)
            p1 = c.post(f"/api/tv/recordings/{cut_uid}/position", data={"seconds": "9.0"})
            assert p1.status_code == 200 and p1.json()["ok"]
            p2 = c.post(f"/api/tv/recordings/{held['id']}/position",
                        data={"seconds": "9.0", "cut": "1"})
            assert p2.status_code == 200 and p2.json()["ok"]
            after = _row(held["id"])
            assert after["position"] == 22.0
            assert after["watched_at"] == 1000

            # Recordings template includes the cut button.
            page = c.get("/recordings")
            assert page.status_code == 200
            assert "Plex's cut version" in page.text and "r.cut_playlist" in page.text
        finally:
            ondemand.shutdown()


def test_switches_while_someone_watches_and_keeps_copy(mode1, plex_folder_guard, monkeypatch):
    """Release 4 lifts the idle wait for switching; tidy still keeps the copy until idle."""
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    _learn()
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(mode1, g, "g-watch", "9.1", "Watch Show", now, how="rename")
        recorder._set(rec["id"], position=30.0, watched_at=now + 100)

        plexrec.tick(now + 15)
        plexrec.tick(now + 200)
        done = _row(rec["id"])
        assert done["state"] == "in_plex"
        assert done["plex_path"] == final
        assert done["source_epoch"] == 1
        assert os.path.isfile(recorder.broadcast_path(rec["uid"]))


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_after_the_switch_playback_comes_from_plex_file(mode1, plex_folder_guard, tmp_path, monkeypatch):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    _learn()
    src = str(tmp_path / "prog.ts")
    teststreams.program(src, 12, seed=13)
    now = int(time.time())
    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        rec, final = _follow_to_finished(
            mode1, g, "g-playfinal", "9.1", "Play Final", now,
            how="rename", seconds=12, source=src,
        )
        # Complete viewing playlist still on disk for the copy.
        vdir = recorder.view_dir(rec["uid"])
        os.makedirs(vdir, exist_ok=True)
        with open(recorder.playlist_path(rec["uid"]), "w") as f:
            f.write("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nseg00000.ts\n#EXT-X-ENDLIST\n")
        with open(os.path.join(vdir, "seg00000.ts"), "wb") as f:
            f.write(b"old-copy-segment")
        assert recorder.view_info(rec["uid"])["complete"]

        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        switched = _row(rec["id"])
        assert switched["state"] == "in_plex"
        assert switched["plex_path"] == final
        assert ondemand._source(switched) == final
        assert ondemand.use(switched["uid"]) is not None

        _setup_od_ffmpeg(tmp_path, monkeypatch)
        try:
            c = TestClient(app)
            idx = c.get(f"/hls/{switched['uid']}/index.m3u8")
            assert idx.status_code == 200
            assert "seg00000.ts?v=" in idx.text
            seg = c.get(f"/hls/{switched['uid']}/seg00000.ts")
            assert seg.status_code == 200 and seg.content == b"ts0"
            info = c.get(f"/api/tv/recordings/{switched['id']}").json()["recording"]
            assert info["epoch"] == 1
            assert info["cut_playlist"] is None
            assert info["playable"] and not info["locked"]
        finally:
            ondemand.shutdown()


def test_position_is_mapped_at_the_switch(mode1, tmp_path):
    final = str(tmp_path / "final.ts")
    with open(final, "wb") as f:
        f.write(b"\x47" * 188)
    amap = audiomap.AudioMap([(0.0, 20.0, 0.0), (20.0, 60.0, 40.0)], True)
    assert amap.forward(50.0) == (30.0, False)
    assert amap.forward(25.0) == (20.0, True)
    assert amap.back(30.0) == 50.0
    assert audiomap.AudioMap.from_json(amap.to_json()) == amap

    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, position, "
            "created_at, updated_at) VALUES ('u-pos1', 'recording', 'finished', 'plex', 50.0, ?, ?)",
            (now, now),
        )
        rid1 = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, position, "
            "created_at, updated_at) VALUES ('u-pos2', 'recording', 'finished', 'plex', 25.0, ?, ?)",
            (now, now),
        )
        rid2 = c.execute("SELECT last_insert_rowid()").fetchone()[0]

    switch.switch(_row(rid1), amap, final, now)
    switch.switch(_row(rid2), amap, final, now)
    assert _row(rid1)["position"] == 30.0
    assert _row(rid2)["position"] == 20.0


def test_send_positions_sends_the_mapped_position_after_the_switch(mode1, tmp_path):
    final = str(tmp_path / "final.ts")
    with open(final, "wb") as f:
        f.write(b"\x47" * 188)
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, plex_rating_key, "
            "position, watched_at, created_at, updated_at) "
            "VALUES ('u-send', 'recording', 'finished', 'plex', '888', 150.0, ?, ?, ?)",
            (now - 700, now, now),
        )
        rid = c.execute("SELECT last_insert_rowid()").fetchone()[0]

    handover.send_positions(now)
    assert fake_plex.STATE.positions == {}

    amap = audiomap.AudioMap([(0.0, 40.0, 0.0), (40.0, 200.0, 100.0)], True)
    switch.switch(_row(rid), amap, final, now)
    assert _row(rid)["position"] == 90.0

    handover.send_positions(now)
    assert fake_plex.STATE.positions["888"] == 90_000
    assert _row(rid)["plex_position"] == 90.0


def test_prefix_copy_switches_at_offset_0_trusted(mode1, tmp_path):
    now = 5_000_000
    uid = "p" * 32
    copy_path = recorder.broadcast_path(uid)
    os.makedirs(os.path.dirname(copy_path), exist_ok=True)
    final_path = str(tmp_path / "final_prefix.ts")
    # 256 KiB copy identical to the prefix of a 320 KiB final file (last 64 KiB appended).
    prefix = bytes((i % 251) for i in range(256 * 1024))
    tail = b"\x47" * (64 * 1024)
    with open(copy_path, "wb") as f:
        f.write(prefix)
    with open(final_path, "wb") as f:
        f.write(prefix + tail)
    os.utime(final_path, (now - 200, now - 200))
    st = os.stat(final_path)

    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, plex_copy_state, "
            "plex_final_path, plex_final_stat, begins_at, ends_at, created_at, updated_at) "
            "VALUES (?, 'recording', 'finished', 'plex', 'complete', ?, ?, ?, ?, ?, ?)",
            (uid, final_path,
             json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": now - 200}),
             now - 360, now - 300, now - 300, now - 300),
        )
        rid = c.execute("SELECT last_insert_rowid()").fetchone()[0]

    assert not audiomap.same_bytes(copy_path, final_path)
    assert audiomap.same_prefix(copy_path, final_path)

    switch.settle(_row(rid), None, now)
    done = _row(rid)
    assert done["state"] == "in_plex"
    assert done["plex_switch_state"] == "ready"
    assert done["plex_path"] == final_path
    amap = audiomap.AudioMap.from_json(done["plex_map"])
    assert amap.trusted
    assert amap.forward(12.5) == (12.5, False)
    assert db.query("SELECT * FROM notices WHERE code LIKE 'plexrec_untrusted%'") == []

    # Differing middle block or too-large tail must not match same_prefix.
    bad_mid = str(tmp_path / "bad_mid.ts")
    mid_mut = bytearray(prefix + tail)
    mid_mut[len(prefix) // 2] ^= 0xFF
    with open(bad_mid, "wb") as f:
        f.write(mid_mut)
    assert not audiomap.same_prefix(copy_path, bad_mid)

    too_long = str(tmp_path / "too_long.ts")
    with open(too_long, "wb") as f:
        f.write(prefix + b"\x00" * (33 * 1024 * 1024))
    assert not audiomap.same_prefix(copy_path, too_long)
