"""Following a growing Plex .grab file read-only into broadcast.ts so it
plays and runs Skip ad while Plex records."""
import hashlib
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from app import adskip, db, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import follow, places, rows
from app.web import app
from tests import fake_plex
from tests.test_recorder import _until

FAKE_COMSKIP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_comskip.py")


@pytest.fixture(autouse=True)
def _cleanup_workers():
    yield
    recorder.shutdown()
    adskip.shutdown()


@pytest.fixture
def comskip(tmp_path, monkeypatch):
    monkeypatch.setattr(adskip, "COMSKIP", FAKE_COMSKIP)
    plan_path = tmp_path / "plan.json"
    stop = tmp_path / "stop"
    plan = {"stop": str(stop), "reached": 0, "live": [], "final": []}

    def set_plan(**kw):
        plan.update(kw)
        plan_path.write_text(json.dumps(plan))

    set_plan()
    monkeypatch.setenv("FAKE_COMSKIP_PLAN", str(plan_path))
    set_plan.stop = stop
    yield set_plan
    stop.write_text("")
    adskip.shutdown()


def _learn_places():
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)


def _sync_and_row(gid: str, now: int):
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        sync.refresh_grabs(plex)
    rows.from_grabs(now)
    return db.one("SELECT * FROM recordings WHERE plex_grab_id = ?", (gid,))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _start_via_tick(mode1, g, gid: str, vcn: str, title: str, now: int, seconds: int = 600):
    with g.allow():
        src = mode1.start(gid, vcn, title, seconds=seconds)
        mode1.grow(gid, 15)
    rec = _sync_and_row(gid, now)
    plexrec.tick(now)
    with g.allow():
        mode1.grow(gid, 15)
    plexrec.tick(now + 5)
    rec = recorder.get(rec["id"])
    assert rec["plex_src_path"] == src
    return rec, src


def test_copy_equals_source_through_a_rename_mid_read(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-ren", "9.1", "Rename Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))

        with g.allow():
            mode1.grow("g-ren", 15)
            final = mode1.finish("g-ren", "rename")

        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)

        rec = recorder.get(rec["id"])
        assert rec["state"] == "finished"
        assert rec["plex_copy_state"] == "complete"
        assert os.path.getsize(dest) == os.path.getsize(final)
        assert rec["bytes"] == os.path.getsize(final)
        with open(dest, "rb") as fd, open(final, "rb") as ff:
            assert fd.read() == ff.read()


def test_copy_after_copy_then_delete_is_whole_or_shorter_never_rewritten(
        mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-cd", "9.1", "Copy Delete Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        with open(dest, "rb") as f:
            prefix = f.read()
        prefix_len = len(prefix)
        prefix_hash = _sha256(prefix)

        with g.allow():
            mode1.grow("g-cd", 15)
            final = mode1.finish("g-cd", "copy_delete")

        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)

        rec = recorder.get(rec["id"])
        assert rec["state"] == "finished"
        with open(dest, "rb") as fd, open(final, "rb") as ff:
            copied = fd.read()
            full = ff.read()
        assert len(copied) <= len(full)
        assert _sha256(copied[:prefix_len]) == prefix_hash
        assert copied == full[:len(copied)]


def test_restart_resumes_from_the_copy_length(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-res", "9.1", "Resume Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        with open(dest, "rb") as f:
            part1 = f.read()
        len1 = len(part1)
        hash1 = _sha256(part1)
        ino1 = os.stat(dest).st_ino

        # Simulate an app restart: stop workers, keep row in 'recording'/'copying' and partial copy.
        recorder.shutdown()
        assert recorder.get(rec["id"])["plex_copy_state"] == "copying"

        with g.allow():
            mode1.grow("g-res", 20)
        expected_total = os.path.getsize(src)
        assert expected_total > len1

        # First tick after restart resumes from len1.
        plexrec.tick(now + 15)
        _until(lambda: os.path.getsize(dest) == expected_total)

        with g.allow():
            final = mode1.finish("g-res", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 20)
        _until(lambda: (recorder.tick(now + 20) or not recorder.busy(rec["id"])), seconds=15)

        assert os.stat(dest).st_ino == ino1
        with open(dest, "rb") as fd, open(final, "rb") as ff:
            copied = fd.read()
            full = ff.read()
        assert _sha256(copied[:len1]) == hash1
        assert copied == full


def test_a_shrunk_source_keeps_the_copy_and_flags_it(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-shrink", "9.1", "Shrink Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        len1 = os.path.getsize(dest)

        with g.allow():
            os.truncate(src, len1 // 2)

        _until(lambda: (plexrec.tick(now + 10) or recorder.tick(now + 10)
                        or recorder.get(rec["id"])["state"] == "finished"), seconds=15)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)

        rec = recorder.get(rec["id"])
        assert rec["plex_copy_state"] == "incomplete"
        assert os.path.getsize(dest) == len1
        assert rec["bytes"] == len1


def test_two_grabs_are_followed_at_once(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        with g.allow():
            src1 = mode1.start("g-two-1", "9.1", "First Game", seconds=600)
            src2 = mode1.start("g-two-2", "5.1", "Second Game", seconds=600)
            mode1.grow("g-two-1", 15)
            mode1.grow("g-two-2", 20)
        rel1 = os.path.relpath(src1, mode1.library)
        rel2 = os.path.relpath(src2, mode1.library)
        fake_plex.STATE.grabs["g-two-1"]["Metadata"]["Media"][0]["Part"] = [
            {"file": f"/media/video/{rel1}"}]
        fake_plex.STATE.grabs["g-two-2"]["Metadata"]["Media"][0]["Part"] = [
            {"file": f"/media/video/{rel2}"}]
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        plexrec.tick(now)

        r1 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-two-1'")
        r2 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-two-2'")
        d1 = recorder.broadcast_path(r1["uid"])
        d2 = recorder.broadcast_path(r2["uid"])
        _until(lambda: os.path.exists(d1) and os.path.getsize(d1) == os.path.getsize(src1))
        _until(lambda: os.path.exists(d2) and os.path.getsize(d2) == os.path.getsize(src2))

        with g.allow():
            mode1.grow("g-two-1", 10)
            mode1.grow("g-two-2", 12)
            f1 = mode1.finish("g-two-1", "rename")
            f2 = mode1.finish("g-two-2", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10)
                        or (not recorder.busy(r1["id"]) and not recorder.busy(r2["id"]))),
               seconds=15)

        assert open(d1, "rb").read() == open(f1, "rb").read()
        assert open(d2, "rb").read() == open(f2, "rb").read()


def test_end_by_grab_status(mode1, plex_folder_guard):
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        with g.allow():
            src = mode1.start("g-stat", "9.1", "Status Show", seconds=600)
            mode1.grow("g-stat", 5)
        rec = _sync_and_row("g-stat", now)
        recorder._set(rec["id"], plex_src_path=src)
        rec = recorder.get(rec["id"])
        assert not follow.should_end(rec, now)

        with db.tx() as c:
            c.execute("UPDATE plex_grabs SET status = 'complete' WHERE id = 'g-stat'")
        assert follow.should_end(rec, now)

        with db.tx() as c:
            c.execute("UPDATE plex_grabs SET status = 'error' WHERE id = 'g-stat'")
        assert follow.should_end(rec, now)

        with db.tx() as c:
            c.execute("DELETE FROM plex_grabs WHERE id = 'g-stat'")
        assert follow.should_end(rec, now)


def test_end_by_path_gone(mode1, plex_folder_guard):
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        with g.allow():
            src = mode1.start("g-gone", "9.1", "Path Gone Show", seconds=600)
            mode1.grow("g-gone", 5)
        rec = _sync_and_row("g-gone", now)
        recorder._set(rec["id"], plex_src_path=src)
        rec = recorder.get(rec["id"])
        assert not follow.should_end(rec, now)

        with g.allow():
            os.remove(src)
        assert follow.should_end(rec, now)


def test_end_by_no_growth_after_ends_at(mode1, plex_folder_guard):
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        with g.allow():
            src = mode1.start("g-nogrow", "9.1", "Quiet Show", seconds=60)
            mode1.grow("g-nogrow", 5)
        rec = _sync_and_row("g-nogrow", now)
        recorder._set(rec["id"], plex_src_path=src, stops_at=now + 60, ends_at=now + 60)
        rec = recorder.get(rec["id"])

        assert not follow.should_end(rec, now)
        assert not follow.should_end(rec, now + 60 + 89)
        assert follow.should_end(rec, now + 60 + 90)

        # Growth resets the 90 s quiet window.
        with g.allow():
            mode1.grow("g-nogrow", 5)
        assert not follow.should_end(rec, now + 60 + 90)
        assert follow.should_end(rec, now + 60 + 90 + 90)


def test_network_mount_reopens_by_path(mode1, plex_folder_guard, tmp_path, monkeypatch):
    # Verify mount detection logic across local, network filesystems and UNC paths.
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "/dev/sda1 / ext4 rw 0 0\n"
        "nas:/tv /mnt/tv nfs4 rw 0 0\n"
        "//nas/movies /mnt/movies cifs rw 0 0\n"
        "//nas/extra /mnt/extra smb3 rw 0 0\n"
        "ssh@box:/rec /mnt/ssh fuse.sshfs rw 0 0\n"
        "nas:/old /mnt/old nfs rw 0 0\n"
    )
    monkeypatch.setattr(follow, "_MOUNTS_FILE", str(mounts))
    assert not follow.needs_reopen("/var/media/show.ts")
    assert follow.needs_reopen("/mnt/tv/show.ts")
    assert follow.needs_reopen("/mnt/movies/film.ts")
    assert follow.needs_reopen("/mnt/extra/a.ts")
    assert follow.needs_reopen("/mnt/ssh/b.ts")
    assert follow.needs_reopen("/mnt/old/c.ts")
    assert follow.needs_reopen("\\\\nas\\tv\\show.ts")

    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(follow, "needs_reopen", lambda _p: True)
    opens = []
    real_open = follow.open_readonly

    def counting_open(path: str) -> int:
        opens.append(path)
        return real_open(path)

    monkeypatch.setattr(follow, "open_readonly", counting_open)

    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-net", "9.1", "Network Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        _until(lambda: len(opens) >= 3)

        # Replace the file at the same path (different inode) with more bytes appended;
        # reopening by path sees the new bytes.
        with g.allow():
            cur = open(src, "rb").read()
            extra = b"\x47" * 188 * 20
            tmp = src + ".tmp"
            with open(tmp, "wb") as f:
                f.write(cur + extra)
            os.replace(tmp, src)

        _until(lambda: os.path.getsize(dest) == len(cur) + len(extra))
        with open(dest, "rb") as f:
            assert f.read() == cur + extra


@pytest.mark.skipif(os.name != "nt", reason="Windows share flags only exist on Windows")
def test_windows_share_delete_allows_the_move(tmp_path):
    src = str(tmp_path / "grab.ts")
    dst = str(tmp_path / "final.ts")
    with open(src, "wb") as f:
        f.write(b"\x47" * 188 * 10)
    fd = follow.open_readonly(src)
    try:
        os.rename(src, dst)
        assert os.path.exists(dst)
    finally:
        os.close(fd)


def test_it_plays_while_plex_records(mode1, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    _learn_places()
    now = int(time.time())
    c = TestClient(app)

    # Off and waiting notes and non-playable state before copy starts.
    with db.tx() as tx:
        tx.execute(
            "INSERT INTO plex_grabs (id, status, title, channel_vcn, begins_at, ends_at, updated_at) "
            "VALUES ('g-off', 'inprogress', 'Off Show', '9.1', ?, ?, ?)", (now - 60, now + 600, now))
        tx.execute(
            "INSERT INTO plex_grabs (id, status, title, channel_vcn, begins_at, ends_at, updated_at) "
            "VALUES ('g-wait', 'inprogress', 'Wait Show', '5.1', ?, ?, ?)", (now - 60, now + 600, now))
    db.set_setting("plexrec_copy", "0")
    off_id = rows.from_grabs(now)[0]
    off_json = c.get(f"/api/tv/recordings/{off_id}").json()["recording"]
    assert off_json["playable"] is False
    assert off_json["note"] == "Plex is recording. It plays here when Plex finishes."
    db.set_setting("plexrec_copy", "1")
    wait_id = db.one("SELECT id FROM recordings WHERE plex_grab_id = 'g-wait'")["id"]
    recorder._set(wait_id, plex_copy_state="waiting")
    wait_json = c.get(f"/api/tv/recordings/{wait_id}").json()["recording"]
    assert wait_json["playable"] is False
    assert wait_json["note"] == "Plex is recording"
    # Task 16 promotes waiting rows when slots are free, so retire this stub row before g-play.
    recorder._set(wait_id, plex_copy_state="off")

    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-play", "9.1", "Live Play Show", now)
        uid = rec["uid"]
        # Grow >= 128 KB so fake_ffmpeg writes segments right away.
        with g.allow():
            mode1.grow("g-play", 30)
        _until(lambda: recorder.view_info(uid)["segments"] > 0, seconds=15)

        rj = c.get(f"/api/tv/recordings/{rec['id']}").json()["recording"]
        assert rj["playable"] is True
        assert rj["note"] is None
        assert c.get(f"/hls/{uid}/master.m3u8").status_code == 200
        idx1 = c.get(f"/hls/{uid}/index.m3u8")
        assert idx1.status_code == 200
        segs1 = idx1.text.count("#EXTINF:")
        assert segs1 >= 1

        # Grow another chunk and verify segment count grows.
        with g.allow():
            mode1.grow("g-play", 30)
        _until(lambda: c.get(f"/hls/{uid}/index.m3u8").text.count("#EXTINF:") > segs1, seconds=15)


def test_live_ad_scan_runs_on_the_copy(mode1, plex_folder_guard, comskip, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(adskip, "LIVE_START_BYTES", 1)
    comskip(reached=500, live=[[60.0, 120.0]], final=[[60.0, 120.0]])
    _learn_places()
    now = int(time.time())
    c = TestClient(app)

    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-adlive", "9.1", "Ad Live Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) > 0)
        recorder.tick(now + 5)

        _until(lambda: (adskip.tick(now + 5)
                        or db.query("SELECT * FROM ad_breaks WHERE recording_id = ?", (rec["id"],))))
        got = c.get(f"/api/tv/recordings/{rec['id']}/breaks").json()
        assert got["breaks"] == [{"start": 60.0, "end": 120.0}]
        assert got["growing"] is True and got["final"] is False


def test_final_ad_scan_runs_on_the_finished_copy(mode1, plex_folder_guard, comskip, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    comskip(final=[[110.0, 210.0]])
    _learn_places()
    now = int(time.time())
    c = TestClient(app)

    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-adfin", "9.1", "Ad Final Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))

        with g.allow():
            mode1.finish("g-adfin", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)

        _until(lambda: (adskip.tick(now + 15) or recorder.get(rec["id"])["ads_final"] == 1))
        got = c.get(f"/api/tv/recordings/{rec['id']}/breaks").json()
        assert got["breaks"] == [{"start": 110.0, "end": 210.0}]
        assert got["final"] is True and got["growing"] is False


def test_adskip_settings_off_are_obeyed_for_plex_rows(
        mode1, plex_folder_guard, comskip, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(adskip, "LIVE_START_BYTES", 1)
    comskip(reached=500, live=[[60.0, 120.0]], final=[[60.0, 120.0]])
    _learn_places()
    now = int(time.time())
    c = TestClient(app)

    db.set_setting("adskip_live", "0")
    db.set_setting("adskip_final", "0")

    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-adoff", "9.1", "Ad Off Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))
        recorder.tick(now + 5)
        for _ in range(3):
            adskip.tick(now + 5)
        assert not adskip._scans
        assert c.get(f"/api/tv/recordings/{rec['id']}/breaks").json()["breaks"] == []

        with g.allow():
            mode1.finish("g-adoff", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)

        for _ in range(3):
            adskip.tick(now + 15)
        assert not adskip._scans
        assert recorder.get(rec["id"])["ads_final"] == 0
        assert c.get(f"/api/tv/recordings/{rec['id']}/breaks").json()["breaks"] == []


def test_no_tuner_is_used(mode1, tuner, plex_folder_guard, monkeypatch):
    monkeypatch.setattr(follow, "POLL_SECONDS", 0.05)
    tuner.streams.clear()
    _learn_places()
    now = int(time.time())
    with plex_folder_guard(os.path.join(mode1.library, "tv")) as g:
        rec, src = _start_via_tick(mode1, g, "g-notuner", "9.1", "No Tuner Show", now)
        dest = recorder.broadcast_path(rec["uid"])
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))

        with g.allow():
            mode1.finish("g-notuner", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)

    assert tuner.streams == []
    assert tuner.live == []


def test_follower_drains_open_fd_after_os_rename(tmp_path):
    src = str(tmp_path / "grab.ts")
    final = str(tmp_path / "final.ts")
    dest = str(tmp_path / "broadcast.ts")
    part1 = b"\x47\x1f\xff\x10" + b"A" * 184
    part2 = (b"\x47\x1f\xff\x11" + b"B" * 184) * 7000  # > 1.3 MB (> 1 CHUNK_SIZE)

    with open(src, "wb") as f:
        f.write(part1)

    follower = follow.Follower(1, src, dest, reopen=False)
    follower.start()
    try:
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == len(part1))
        # Append remaining bytes and atomically rename src while Follower waits on POLL_SECONDS.
        with open(src, "ab") as f:
            f.write(part2)
        os.rename(src, final)
        follower.stop(drain=True)
        follower.join(timeout=5)
    finally:
        if follower.is_alive():
            follower.stop(drain=False)
            follower.join(timeout=2)

    assert follower.state == "complete"
    assert open(dest, "rb").read() == part1 + part2
