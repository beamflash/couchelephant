"""The small pictures along a recording, for the preview over a scrub bar:
made from the viewing copy every ten seconds, as a recording grows, kept
beside the recording's files and gone with them, and read by the players
through /api/tv."""
import os
import shutil
import subprocess
import time
import uuid

import pytest

from app import auth, db, recorder, thumbs

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_ffmpeg.py")
REAL = shutil.which("ffmpeg")
real = pytest.mark.skipif(not REAL, reason="no real ffmpeg here")


def _row(kind="recording", state="finished", height=None, **cols):
    uid = uuid.uuid4().hex
    now = int(time.time())
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, begins_at, ends_at, "
            "live_height) VALUES (?, ?, ?, 'Game', '5.1', ?, ?, ?)",
            (uid, kind, state, now - 3600, now, height))
        rec_id = cur.lastrowid
        for k, v in cols.items():
            c.execute(f"UPDATE recordings SET {k} = ? WHERE id = ?", (v, rec_id))
    os.makedirs(recorder.view_dir(uid), exist_ok=True)
    return recorder.get(rec_id)


def _real_copy(uid, seconds=60, run="r1", closed=True):
    """A real viewing copy: H.264 segments that each open on a keyframe, as
    the recorder's are."""
    vdir = recorder.view_dir(uid)
    subprocess.run([REAL, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
                    "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
                    "-force_key_frames", "expr:gte(t,n_forced*4)", "-g", "999999",
                    "-sc_threshold", "0", "-f", "hls", "-hls_time", "4",
                    "-hls_playlist_type", "event",
                    "-hls_segment_filename", os.path.join(vdir, "seg%05d.ts"),
                    os.path.join(vdir, "full.m3u8")], check=True)
    with open(os.path.join(vdir, "run"), "w") as f:
        f.write(run)
    full = open(os.path.join(vdir, "full.m3u8")).read()
    if not closed:
        full = full.replace("#EXT-X-ENDLIST\n", "")
    with open(recorder.playlist_path(uid), "w") as f:
        f.write(full)
    return full


def _fake_copy(uid, segments, run="r1", closed=False):
    """A copy of `segments` four-second segments, for the stand-in ffmpeg."""
    vdir = recorder.view_dir(uid)
    lines = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-TARGETDURATION:4",
             "#EXT-X-PLAYLIST-TYPE:EVENT"]
    for n in range(segments):
        with open(os.path.join(vdir, f"seg{n:05d}.ts"), "wb") as f:
            f.write(b"x")
        lines += ["#EXTINF:4.000000,", f"seg{n:05d}.ts"]
    if closed:
        lines.append("#EXT-X-ENDLIST")
    with open(recorder.playlist_path(uid), "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join(vdir, "run"), "w") as f:
        f.write(run)


@pytest.fixture
def fake(clean_db, monkeypatch):
    monkeypatch.setattr(recorder, "FFMPEG", FAKE)
    thumbs._stopping.clear()
    yield
    thumbs.shutdown()


@pytest.fixture
def ffmpeg(clean_db, monkeypatch):
    monkeypatch.setattr(recorder, "FFMPEG", REAL)
    thumbs._stopping.clear()
    yield
    thumbs.shutdown()


def _pictures(uid):
    d = thumbs.thumbs_dir(uid)
    return sorted(n for n in os.listdir(d) if n.endswith(".jpg")) if os.path.isdir(d) else []


def _size(path):
    """Width and height of a baseline JPEG, from its frame header."""
    data = open(path, "rb").read()
    i = 2
    while i < len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
        i += 2 + length
    return None


# ---------- making them ----------

@real
def test_one_small_picture_every_ten_seconds_of_a_finished_recording(ffmpeg):
    rec = _row()
    _real_copy(rec["uid"], seconds=60)
    made = thumbs.make_some(rec, limit=100)
    assert made == 7                                   # 0, 10, ... 60
    assert _pictures(rec["uid"])[0] == "00000.jpg"
    w, h = _size(thumbs.picture_path(rec["uid"], 3))
    assert (w, h) == (320, 180)
    assert os.path.getsize(thumbs.picture_path(rec["uid"], 3)) < 30_000
    got = thumbs.index(rec)
    assert got["count"] == 7 and got["every"] == 10 and got["done"] is True
    # Nothing more to make, and nothing made twice.
    assert thumbs.make_some(rec, limit=100) == 0


@real
def test_a_recording_still_coming_in_gets_pictures_as_it_grows(ffmpeg):
    rec = _row(state="recording")
    uid = rec["uid"]
    full = _real_copy(uid, seconds=60, closed=False)
    # Only the first 22 seconds are in the copy so far.
    lines, kept = [], 0
    for line in full.splitlines():
        if line.startswith("#EXTINF:"):
            kept += 1
        if kept > 6:
            break
        lines.append(line)
    with open(recorder.playlist_path(uid), "w") as f:
        f.write("\n".join(lines) + "\n")
    assert thumbs.make_some(rec, limit=100) == 3       # 0, 10, 20
    first = os.path.getmtime(thumbs.picture_path(uid, 0))
    assert thumbs.index(rec)["done"] is False
    # More of it arrives: only the new moments get pictures.
    with open(recorder.playlist_path(uid), "w") as f:
        f.write(full)
    assert thumbs.make_some(rec, limit=100) == 3       # 30, 40, 50
    assert os.path.getmtime(thumbs.picture_path(uid, 0)) == first
    assert thumbs.index(rec)["count"] == 6


def test_a_pass_makes_a_batch_so_one_long_recording_never_starves_the_rest(fake):
    rec = _row()
    _fake_copy(rec["uid"], segments=100, closed=True)
    assert thumbs.make_some(rec, limit=5) == 5
    assert thumbs.index(rec)["done"] is False
    # 400 seconds: 41 pictures in all.
    assert thumbs.make_some(rec, limit=500) == 36
    assert thumbs.index(rec)["done"] is True


def test_a_copy_made_again_starts_its_pictures_again(fake):
    rec = _row(state="recording")
    _fake_copy(rec["uid"], segments=10, run="first")
    thumbs.make_some(rec, limit=100)
    assert thumbs.index(rec)["run"] == "first"
    # The converter wiped the copy and began again: its times may differ.
    shutil.rmtree(recorder.view_dir(rec["uid"]))
    os.makedirs(recorder.view_dir(rec["uid"]))
    _fake_copy(rec["uid"], segments=2, run="second")
    thumbs.make_some(rec, limit=100)
    got = thumbs.index(rec)
    assert got["run"] == "second" and got["count"] == 1
    assert "r=second" in got["url"]
    assert _pictures(rec["uid"]) == ["00000.jpg"]


def test_a_live_copy_that_ended_and_grows_again_starts_over(fake):
    """A live channel whose copy closed, taken up again: a new copy that
    grows. Its pictures must not stay "done" from the closed one."""
    rec = _row(kind="live", state="recording")
    _fake_copy(rec["uid"], segments=1, run="closed", closed=True)
    thumbs.make_some(rec)
    # Closed for a moment, but live TV is never done: a player that took
    # "done" for the end would stop asking for the list.
    assert thumbs.index(rec)["done"] is False
    _fake_copy(rec["uid"], segments=6, run="again")
    thumbs.make_some(rec)
    got = thumbs.index(rec)
    assert got["run"] == "again" and got["done"] is False and got["count"] == 3


def test_a_growing_copy_never_says_done_even_when_its_playlist_is_closed(fake):
    for kind, state in (("live", "recording"), ("recording", "recording"), ("recording", "scheduled")):
        rec = _row(kind=kind, state=state)
        _fake_copy(rec["uid"], segments=3, run="r", closed=True)
        thumbs.make_some(rec, limit=100)
        assert thumbs.index(rec)["done"] is False, (kind, state)
    # Finished, the same copy is done.
    rec = _row(kind="recording", state="finished")
    _fake_copy(rec["uid"], segments=3, run="r", closed=True)
    thumbs.make_some(rec, limit=100)
    assert thumbs.index(rec)["done"] is True


def test_a_finished_recording_s_pictures_stay_when_its_copy_is_made_again(fake):
    rec = _row()
    _fake_copy(rec["uid"], segments=6, run="first", closed=True)
    thumbs.make_some(rec)
    before = os.path.getmtime(thumbs.picture_path(rec["uid"], 1))
    _fake_copy(rec["uid"], segments=6, run="second", closed=True)
    assert thumbs.make_some(rec) == 0
    assert os.path.getmtime(thumbs.picture_path(rec["uid"], 1)) == before


def test_a_picture_that_cannot_be_made_is_tried_twice_then_left(fake, monkeypatch):
    rec = _row()
    _fake_copy(rec["uid"], segments=3, closed=True)
    monkeypatch.setattr(thumbs, "grab", lambda *a, **k: False)
    for _ in range(4):
        assert thumbs.make_some(rec, limit=100) == 0
    st = thumbs._read_state(rec["uid"])
    assert all(v == thumbs.TRIES for v in st["failed"].values())
    assert st["done"] is True


@real
def test_a_recording_played_on_demand_gets_its_pictures_from_its_file(ffmpeg, tmp_path):
    src = tmp_path / "game.ts"
    subprocess.run([REAL, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30",
                    "-t", "40", "-c:v", "mpeg2video", "-g", "15", "-f", "mpegts", str(src)],
                   check=True)
    rec = _row(state="in_plex", plex_path=str(src))
    shutil.rmtree(recorder.view_dir(rec["uid"]))
    assert thumbs.make_some(rec, limit=100) == 4       # 0, 10, 20, 30
    assert _size(thumbs.picture_path(rec["uid"], 2)) == (320, 180)


def test_the_folder_of_a_recording_removed_a_moment_ago_is_never_made_again(fake, monkeypatch):
    rec = _row()
    _fake_copy(rec["uid"], segments=3, closed=True)
    segs = thumbs._segments(rec["uid"])
    shutil.rmtree(recorder.rec_dir(rec["uid"]))
    # The playlist was read just before the removal.
    monkeypatch.setattr(thumbs, "_segments", lambda uid: segs)
    assert thumbs.make_some(rec) == 0
    assert not os.path.exists(recorder.rec_dir(rec["uid"]))


# ---------- which recordings, and when ----------

def test_live_tv_gets_pictures_and_a_multiview_tile_does_not(fake):
    live = _row(kind="live", state="recording")
    tile = _row(kind="live", state="recording", height=360)
    done = _row()
    ids = {r["id"] for r in thumbs._rows()}
    assert live["id"] in ids and done["id"] in ids
    assert tile["id"] not in ids


def test_the_loop_never_waits_for_a_picture(fake, monkeypatch):
    monkeypatch.setenv("FAKE_FFMPEG_PICTURE_SLOW", "2")
    rec = _row(state="recording")
    _fake_copy(rec["uid"], segments=3)
    t = time.time()
    thumbs.tick()
    thumbs.tick()                       # a pass is running: this one returns
    assert time.time() - t < 0.5
    thumbs.shutdown()


def test_the_backlog_waits_while_the_machine_is_busy(fake, monkeypatch):
    growing = _row(state="recording")
    old = _row()
    _fake_copy(growing["uid"], segments=3)
    _fake_copy(old["uid"], segments=3, closed=True)
    monkeypatch.setattr(thumbs, "_busy", lambda: True)
    thumbs._one_pass()
    assert _pictures(growing["uid"]) and not _pictures(old["uid"])


# ---------- gone with the recording ----------

def test_the_pictures_go_when_the_recording_is_deleted(fake):
    rec = _row()
    _fake_copy(rec["uid"], segments=3, closed=True)
    thumbs.make_some(rec)
    assert _pictures(rec["uid"])
    recorder.cancel(rec["id"])
    assert not os.path.exists(thumbs.thumbs_dir(rec["uid"]))


def test_the_pictures_go_when_live_tv_closes(fake):
    rec = _row(kind="live", state="recording")
    _fake_copy(rec["uid"], segments=3)
    thumbs.make_some(rec)
    assert _pictures(rec["uid"])
    recorder._end_live(rec)
    assert not os.path.exists(thumbs.thumbs_dir(rec["uid"]))


# ---------- what the players read ----------

def test_the_api_lists_and_serves_the_pictures(fake, client):
    rec = _row()
    _fake_copy(rec["uid"], segments=6, closed=True, run="abc")
    thumbs.make_some(rec)
    got = client.get(f"/api/tv/recordings/{rec['id']}/previews").json()
    assert got["ok"] and got["every"] == 10 and got["count"] == 3
    assert got["url"] == f"/api/tv/recordings/{rec['id']}/previews/{{n}}.jpg?r=abc"
    pic = client.get(got["url"].replace("{n}", "1"))
    assert pic.status_code == 200 and pic.headers["content-type"] == "image/jpeg"
    assert "max-age" in pic.headers["cache-control"]
    assert pic.content[:2] == b"\xff\xd8"


def test_a_picture_not_made_yet_is_a_404_and_nothing_is_made_for_it(fake, client, monkeypatch):
    rec = _row()
    _fake_copy(rec["uid"], segments=6, closed=True)
    monkeypatch.setattr(thumbs, "grab", lambda *a, **k: pytest.fail("made on the request path"))
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews/00002.jpg").status_code == 404
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews/2.jpg").status_code == 404
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews/../x.jpg").status_code == 404
    assert client.get("/api/tv/recordings/999999/previews").status_code == 404
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews").json()["count"] == 0


def test_the_pictures_need_what_every_other_tv_call_needs(fake, client):
    rec = _row()
    _fake_copy(rec["uid"], segments=3, closed=True)
    thumbs.make_some(rec)
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews").status_code == 401
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews/0.jpg").status_code == 401
    asked = client.post("/api/tv/pair", data={"name": "Living room"}).json()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post("/api/tv/devices/approve", data={"code": asked["code"]})
    # The web page, signed in.
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews/0.jpg").status_code == 200
    client.cookies.clear()
    key = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]}).json()["key"]
    tv = {"Authorization": f"Bearer {key}"}
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews", headers=tv).json()["count"] == 2
    assert client.get(f"/api/tv/recordings/{rec['id']}/previews/0.jpg", headers=tv).status_code == 200
