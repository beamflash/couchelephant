"""The fake Plex DVR and the test streams behave like what they stand in for."""
import os

import httpx
import pytest

from tests import fake_plex, teststreams
from tests.fake_plex_dvr import PlexDvr

needs_ffmpeg = pytest.mark.skipif(not teststreams.available(),
                                  reason="the real ffmpeg is not on PATH")


@pytest.fixture
def dvr(tmp_path):
    lib = tmp_path / "library"
    lib.mkdir()
    return PlexDvr(str(lib))


def _finished(dvr, grab_id, title="Test Show", seconds=30):
    dvr.start(grab_id, "9.1", title, seconds=seconds)
    dvr.grow(grab_id, seconds)
    return dvr.finish(grab_id, "rename")


def test_a_grab_grows_then_moves_by_rename(dvr):
    path = dvr.start("g1", "9.1", "Test Show", seconds=60)
    assert "/.grab/" in path
    dvr.grow("g1", 2)
    first = os.path.getsize(path)
    dvr.grow("g1", 2)
    assert os.path.getsize(path) > first
    assert os.path.getsize(path) % 188 == 0
    inode = os.stat(path).st_ino
    final = dvr.finish("g1", "rename")
    assert not os.path.exists(path)
    assert os.stat(final).st_ino == inode
    item = fake_plex.STATE.items[dvr.item_for("g1")]
    assert item["Media"][0]["Part"][0]["file"].startswith("/media/video/tv/")
    assert item["Media"][0]["Part"][0]["file"].endswith(".ts")


def test_copy_delete_gives_a_new_inode(dvr):
    path = dvr.start("g1", "9.1", "Test Show", seconds=60)
    dvr.grow("g1", 2)
    inode = os.stat(path).st_ino
    final = dvr.finish("g1", "copy_delete")
    assert not os.path.exists(path)
    assert os.stat(final).st_ino != inode
    assert os.path.getsize(final) > 0


@needs_ffmpeg
@pytest.mark.slow
def test_cut_returns_true_segments(dvr, tmp_path):
    src = str(tmp_path / "program.ts")
    teststreams.program(src, 30, seed=3)
    dvr.start("g1", "9.1", "Test Show", seconds=30, source=src)
    dvr.grow("g1", 30)
    final = dvr.finish("g1", "cut", remove=[(10, 15)])
    truth = dvr.truth("g1")
    assert [(round(a), round(b), c) for a, b, c in truth] == [
        (0, 10, 0.0), (10, 25, 15.0)]
    assert abs(teststreams.duration(final) - truth[-1][1]) < 0.05
    # The clock proves the cut: the frame at 12 s of the result is the
    # source's 17 s.
    assert abs(teststreams.read_clock(teststreams.frame_at(final, 12.0)) - 17.0) < 0.15


@needs_ffmpeg
@pytest.mark.slow
def test_the_clock_reads_back(tmp_path):
    src = str(tmp_path / "program.ts")
    teststreams.program(src, 15, seed=1)
    for at in (0.5, 5.0, 12.3):
        read = teststreams.read_clock(teststreams.frame_at(src, at))
        assert abs(read - at) <= 0.05, (at, read)
    assert teststreams._codecs(src) == ("mpeg2video", "ac3")
    again = str(tmp_path / "again.ts")
    teststreams.reencode(src, again)
    assert teststreams._codecs(again) == ("h264", "aac")


def test_scheduled_shows_inprogress_then_complete(dvr, plex):
    dvr.start("g1", "9.1", "Test Show", seconds=60)
    [op] = plex.scheduled()
    assert op["status"] == "inprogress"
    assert op["Metadata"]["title"] == "Test Show"
    assert op["Metadata"]["Media"][0]["channelVcn"] == "9.1"
    dvr.grow("g1", 1)
    dvr.finish("g1", "rename")
    [op] = plex.scheduled()
    assert op["status"] == "complete"
    # A finished item has no title of its own in the schedule.
    assert "title" not in op["Metadata"]
    assert not any(k.startswith("_") for k in op)


def test_the_dvr_settings_are_served(plex):
    fake_plex.STATE.dvr_settings["comskipEnabled"] = "true"
    [d] = plex.dvrs()
    assert {s["id"]: s["value"] for s in d["Setting"]}["comskipEnabled"] == "true"


def test_items_page_and_delete(dvr, plex, plex_url):
    paths = {}
    for n in range(5):
        paths[f"g{n}"] = _finished(dvr, f"g{n}", title=f"Show {n}")
        fake_plex.STATE.items[dvr.item_for(f"g{n}")]["addedAt"] = 1000 + n
    got = []
    for start in (0, 2, 4):
        r = httpx.get(f"{plex_url}/library/sections/2/all",
                      params={"type": 4, "sort": "addedAt:desc"},
                      headers={"X-Plex-Container-Start": str(start),
                               "X-Plex-Container-Size": "2",
                               "Accept": "application/json"})
        mc = r.json()["MediaContainer"]
        assert mc["totalSize"] == 5
        got += [m["addedAt"] for m in mc["Metadata"]]
    assert got == [1004, 1003, 1002, 1001, 1000]
    # Another section holds none of them.
    r = httpx.get(f"{plex_url}/library/sections/1/all",
                  params={"type": 1, "sort": "addedAt:desc"})
    assert r.json()["MediaContainer"]["Metadata"] == []

    key = dvr.item_for("g2")
    assert httpx.get(f"{plex_url}/library/metadata/{key}").status_code == 200
    plex.delete_item(key)
    assert httpx.get(f"{plex_url}/library/metadata/{key}").status_code == 404
    assert not os.path.exists(paths["g2"])
    assert key in fake_plex.STATE.item_deleted
