"""Live source-switch server endpoints, epoch URLs, position mapping, and banners."""
import os
import secrets
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app import auth, db, ondemand, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import audiomap, places, rows, switch
from app.routes import tv as tv_routes
from app.web import app
from tests.test_recorder import _until

FAKE_OD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_ffmpeg_od.py")
LIB = lambda: os.environ["COUCHELEPHANT_LIBRARY"]  # noqa: E731


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    recorder.shutdown()
    ondemand.shutdown()


def _row(rid: int) -> dict:
    return dict(db.one("SELECT * FROM recordings WHERE id = ?", (rid,)))


def _insert_plex_row(uid: str, **cols) -> int:
    now = int(time.time())
    data = {
        "uid": uid,
        "kind": "recording",
        "state": "finished",
        "recorded_by": "plex",
        "source": "plex",
        "title": "Live Switch Show",
        "show_title": "Live Switch Show",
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


def _make_final(tmp_path, name: str = "final.ts") -> str:
    p = str(tmp_path / name)
    with open(p, "wb") as f:
        f.write(b"\x47" * 188)
    return p


def _setup_od_ffmpeg(tmp_path, monkeypatch):
    wrapper = tmp_path / "ffmpeg"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_OD} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setattr(recorder, "FFMPEG", str(wrapper))
    monkeypatch.setenv("FAKE_FFMPEG_LOG", str(tmp_path / "ff.log"))
    ondemand.allow()
    db.set_setting("recorder_encoder", "software")


def test_a_viewer_inside_a_removed_range_lands_after_it(mode1, tmp_path):
    now = int(time.time())
    final = _make_final(tmp_path)
    rid = _insert_plex_row("a1" * 16, watched_at=now, position=10.0)
    amap = audiomap.AudioMap([(0.0, 20.0, 0.0), (20.0, 60.0, 40.0)], True)
    switch.switch(_row(rid), amap, final, now)

    switched = _row(rid)
    assert switched["state"] == "in_plex"
    assert switched["source_epoch"] == 1
    assert switch.position_in(switched, 25.0, 0) == 20.0

    pending = switch.pending_for(switched, 0, 25.0)
    assert pending is not None
    assert pending["epoch"] == 1
    assert pending["position"] == 20.0
    assert pending["removed_break"] is True

    c = TestClient(app)
    res = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "25.0", "epoch": "0"})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["switch"]["epoch"] == 1
    assert body["switch"]["position"] == 20.0
    assert body["switch"]["removed_break"] is True
    assert "Plex removed the ad break you were in." in body["switch"]["banner"]


def test_a_viewer_at_a_kept_position_lands_within_250_ms(mode1, tmp_path):
    now = int(time.time())
    final = _make_final(tmp_path)
    rid = _insert_plex_row("b2" * 16, watched_at=now, position=10.0)
    amap = audiomap.AudioMap([(0.0, 20.0, 0.0), (20.0, 60.0, 40.0)], True)
    switch.switch(_row(rid), amap, final, now)

    c = TestClient(app)
    res = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "50.0", "epoch": "0"})
    assert res.status_code == 200
    body = res.json()
    assert body["switch"]["epoch"] == 1
    assert abs(body["switch"]["position"] - 30.0) <= 0.25
    assert body["switch"]["removed_break"] is False

    # Next post on the new epoch does not re-trigger a switch.
    follow_up = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "32.0", "epoch": "1"})
    assert follow_up.status_code == 200
    assert "switch" not in follow_up.json()


def test_a_paused_player_gets_the_switch_on_its_next_post(
    mode1, plex_folder_guard, tmp_path, monkeypatch,
):
    monkeypatch.setattr("app.plexrec.follow.POLL_SECONDS", 0.05)
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)
    now = int(time.time())

    with plex_folder_guard(os.path.join(LIB(), "tv")) as g:
        with g.allow():
            mode1.start("g-pause", "9.1", "Paused Show", seconds=12)
            mode1.grow("g-pause", 10)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = dict(db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-pause'"))
        plexrec.tick(now)
        with g.allow():
            mode1.grow("g-pause", 2)
        plexrec.tick(now + 5)
        dest = recorder.broadcast_path(rec["uid"])
        src = _row(rec["id"])["plex_src_path"]
        _until(lambda: os.path.exists(dest) and os.path.getsize(dest) == os.path.getsize(src))

        with g.allow():
            final = mode1.finish("g-pause", "rename")
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        plexrec.tick(now + 10)
        _until(lambda: (recorder.tick(now + 10) or not recorder.busy(rec["id"])), seconds=15)

        c = TestClient(app)
        # Viewer pauses while still at epoch 0.
        before = c.post(
            f"/api/tv/recordings/{rec['id']}/position",
            data={"seconds": "5.0", "epoch": "0"},
        )
        assert before.status_code == 200
        assert "switch" not in before.json()

        # Switch proceeds immediately without waiting for idle.
        plexrec.tick(now + 15)
        plexrec.tick(now + 140)
        switched = _row(rec["id"])
        assert switched["state"] == "in_plex"
        assert switched["plex_path"] == final
        assert switched["source_epoch"] == 1
        assert os.path.isfile(dest)

        # Next post from the paused player reports the switch.
        res = c.post(
            f"/api/tv/recordings/{rec['id']}/position",
            data={"seconds": "5.0", "epoch": "0"},
        )
        assert res.status_code == 200
        sw = res.json()["switch"]
        assert sw["epoch"] == 1
        assert abs(sw["position"] - 5.0) <= 0.25
        assert sw["removed_break"] is False
        assert sw["banner"] == "Plex finished recording. You are now watching Plex's saved copy."


def test_an_old_epoch_post_is_mapped_before_it_is_stored(mode1, tmp_path):
    now = int(time.time())
    final = _make_final(tmp_path)
    rid = _insert_plex_row("c3" * 16, position=10.0)
    amap = audiomap.AudioMap([(0.0, 20.0, 0.0), (20.0, 60.0, 40.0)], True)
    switch.switch(_row(rid), amap, final, now)

    c = TestClient(app)
    res = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "55.0", "epoch": "0"})
    assert res.status_code == 200
    assert res.json()["switch"]["position"] == 35.0
    assert _row(rid)["position"] == 35.0

    # An old-epoch post inside a removed break stores the post-break landing point.
    res2 = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "28.0", "epoch": "0"})
    assert res2.status_code == 200
    assert res2.json()["switch"]["position"] == 20.0
    assert _row(rid)["position"] == 20.0


def test_the_epoch_is_on_every_playlist_and_segment_address(mode1, tmp_path, monkeypatch):
    _setup_od_ffmpeg(tmp_path, monkeypatch)
    try:
        now = int(time.time())
        uid = "d4" * 16
        rid = _insert_plex_row(uid, state="finished", plex_copy_state="complete", source_epoch=0)

        # Seed a viewing copy with copy_token on disk (epoch 0).
        vdir = recorder.view_dir(uid)
        os.makedirs(vdir, exist_ok=True)
        tok = "tok12345"
        with open(os.path.join(vdir, "run"), "w") as f:
            f.write(tok)
        with open(recorder.playlist_path(uid), "w") as f:
            f.write("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nseg00000.ts\n#EXT-X-ENDLIST\n")
        with open(os.path.join(vdir, "seg00000.ts"), "wb") as f:
            f.write(b"copy0")

        c = TestClient(app)
        info0 = c.get(f"/api/tv/recordings/{rid}").json()["recording"]
        assert info0["epoch"] == 0
        assert info0["playlist"].endswith(f"/hls/{uid}/master.m3u8?e=0")
        stream0 = c.get(f"/api/tv/recordings/{rid}/stream").json()
        assert stream0["playlist"].endswith(f"/hls/{uid}/master.m3u8?e=0")

        m0 = c.get(f"/hls/{uid}/master.m3u8?e=0")
        assert m0.status_code == 200
        assert m0.text.rstrip().splitlines()[-1] == "index.m3u8?e=0"
        m0_start = c.get(f"/hls/{uid}/master.m3u8?start=0&e=0")
        assert m0_start.text.rstrip().splitlines()[-1] == "index.m3u8?start=0&e=0"

        idx0 = c.get(f"/hls/{uid}/index.m3u8?e=0")
        assert idx0.status_code == 200
        assert f"seg00000.ts?c={tok}&e=0" in idx0.text
        assert c.get(f"/hls/{uid}/seg00000.ts?c={tok}&e=0").content == b"copy0"

        # Switch to final file (epoch 1).
        final = _make_final(tmp_path)
        os.makedirs(ondemand.od_dir(uid), exist_ok=True)
        with open(os.path.join(ondemand.od_dir(uid), "duration"), "w") as f:
            f.write("12.0")
        amap = audiomap.identity(12.0)
        switch.switch(_row(rid), amap, final, now)

        info1 = c.get(f"/api/tv/recordings/{rid}").json()["recording"]
        assert info1["epoch"] == 1
        assert info1["playlist"].endswith(f"/hls/{uid}/master.m3u8?e=1")
        stream1 = c.get(f"/api/tv/recordings/{rid}/stream").json()
        assert stream1["playlist"].endswith(f"/hls/{uid}/master.m3u8?e=1")

        m1 = c.get(f"/hls/{uid}/master.m3u8?e=1")
        assert m1.status_code == 200
        assert m1.text.rstrip().splitlines()[-1] == "index.m3u8?e=1"
        m1_at = c.get(f"/hls/{uid}/master.m3u8?at=4&e=1")
        assert m1_at.text.rstrip().splitlines()[-1] == "index.m3u8?at=4&e=1"

        idx1 = c.get(f"/hls/{uid}/index.m3u8?e=1")
        assert idx1.status_code == 200
        assert f"seg00000.ts?v={ondemand.ENC_VERSION}&e=1" in idx1.text
        assert f"seg00000.ts?v={ondemand.ENC_VERSION}&e=1" in ondemand.playlist(_row(rid))
        assert c.get(f"/hls/{uid}/seg00000.ts?v={ondemand.ENC_VERSION}&e=1").content == b"ts0"

        # Old epoch addresses fail with 404 so segments from another source are never reused.
        assert c.get(f"/hls/{uid}/master.m3u8?e=0").status_code == 404
        assert c.get(f"/hls/{uid}/index.m3u8?e=0").status_code == 404
        assert c.get(f"/hls/{uid}/seg00000.ts?c={tok}&e=0").status_code == 404
        assert c.get(f"/hls/{uid}/seg00000.ts?v={ondemand.ENC_VERSION}&e=0").status_code == 404

        # Paired /hlsk/ addresses also carry and enforce e.
        db.set_setting("auth_mode", "local")
        auth.create_user("owner", "a-good-password")
        dev_key = secrets.token_hex(16)
        with db.tx() as tx:
            tx.execute(
                "INSERT INTO tv_devices (name, key_hash, created_at, approved_at) "
                "VALUES ('Apple TV', ?, ?, ?)",
                (tv_routes._hash(dev_key), now, now),
            )
        headers = {"Authorization": f"Bearer {dev_key}"}
        k_stream = c.get(f"/api/tv/recordings/{rid}/stream", headers=headers).json()
        k_master = k_stream["playlist"].replace("http://testserver", "")
        assert "/hlsk/" in k_master and k_master.endswith(f"/{uid}/master.m3u8?e=1")
        k_base = k_master.rsplit("/", 1)[0]
        assert c.get(k_master).status_code == 200
        assert f"seg00000.ts?v={ondemand.ENC_VERSION}&e=1" in c.get(f"{k_base}/index.m3u8?e=1").text
        assert c.get(f"{k_base}/seg00000.ts?v={ondemand.ENC_VERSION}&e=1").status_code == 200
        assert c.get(f"{k_base}/seg00000.ts?v={ondemand.ENC_VERSION}&e=0").status_code == 404
    finally:
        ondemand.shutdown()


def test_an_old_client_without_epoch_gets_no_switch_and_stores_as_today(mode1, tmp_path):
    now = int(time.time())
    final = _make_final(tmp_path)
    rid = _insert_plex_row("e5" * 16, position=10.0)
    amap = audiomap.AudioMap([(0.0, 20.0, 0.0), (20.0, 60.0, 40.0)], True)
    switch.switch(_row(rid), amap, final, now)

    c = TestClient(app)
    res = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "33.0"})
    assert res.status_code == 200
    body = res.json()
    assert body == {"ok": True}
    assert "switch" not in body
    assert _row(rid)["position"] == 33.0


def test_the_banner_text_with_and_without_a_removed_break(mode1, tmp_path):
    now = int(time.time())
    final = _make_final(tmp_path)
    rid = _insert_plex_row("f6" * 16, position=0.0)
    amap = audiomap.AudioMap([(0.0, 20.0, 0.0), (20.0, 60.0, 40.0)], True)
    switch.switch(_row(rid), amap, final, now)

    rec = _row(rid)
    plain = switch.pending_for(rec, 0, 10.0)
    removed = switch.pending_for(rec, 0, 25.0)
    assert plain["banner"] == "Plex finished recording. You are now watching Plex's saved copy."
    assert removed["banner"] == (
        "Plex finished recording. You are now watching Plex's saved copy. "
        "Plex removed the ad break you were in."
    )

    c = TestClient(app)
    r_plain = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "10.0", "epoch": "0"}).json()
    r_removed = c.post(f"/api/tv/recordings/{rid}/position", data={"seconds": "25.0", "epoch": "0"}).json()
    assert r_plain["switch"]["banner"] == plain["banner"]
    assert r_removed["switch"]["banner"] == removed["banner"]
