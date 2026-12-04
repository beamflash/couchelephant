"""Finished Plex DVR recordings: a row each, listed, and played from Plex's file."""
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app import db, ondemand, plexrec, recorder
from app.plex import Plex
from app.plexrec import places, rows
from app.web import app
from tests import fake_plex, teststreams

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_ffmpeg_od.py")
LIB = lambda: os.environ["COUCHELEPHANT_LIBRARY"]  # noqa: E731


def _ready(mode1):
    """Plex's two sections known here, as the hourly look does."""
    db.set_setting("recorder_shows_section", "2")
    db.set_setting("recorder_movies_section", "1")
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        places.learn(p)


def _scan() -> int:
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        return rows.scan_finished(p, int(time.time()))


def _recorded(dvr, gid, title="Test Show", seconds=12, source=None):
    dvr.start(gid, "9.1", title, seconds=seconds, source=source)
    dvr.grow(gid, seconds)
    dvr.finish(gid, "rename")
    return dvr.item_for(gid)


def _item(key, added, path=None, section="2", **kw):
    path = path or f"/media/video/tv/Show {key}/Season 1/Show {key} - {key}.ts"
    item = {"ratingKey": str(key), "type": "episode", "title": f"T{key}",
            "grandparentTitle": f"Show {key}", "parentIndex": 1, "index": 1,
            "addedAt": added, "duration": 60000, "viewCount": 0,
            "guid": f"plex://episode/{key}",
            "Media": [{"container": "mpegts", "origin": "dvr",
                       "Part": [{"file": path, "container": "mpegts"}]}],
            "_section": section}
    item.update(kw)
    fake_plex.STATE.items[str(key)] = item
    return item


def _rows():
    return [dict(r) for r in db.query("SELECT * FROM recordings WHERE recorded_by = 'plex'")]


def test_a_finished_dvr_item_becomes_an_in_plex_row(mode1):
    _ready(mode1)
    key = _recorded(mode1, "g1", "Chiefs Game")
    assert _scan() == 1
    (r,) = _rows()
    assert (r["state"], r["recorded_by"], r["plex_copy_state"]) == ("in_plex", "plex", "none")
    assert r["plex_rating_key"] == key and r["show_title"] == "Chiefs Game"
    assert r["plex_path"].startswith(os.path.join(LIB(), "tv"))
    assert os.path.isfile(r["plex_path"])
    assert r["ends_at"] - r["begins_at"] == 12


def test_a_movie_a_position_and_a_watched_item_carry_over(mode1):
    _ready(mode1)
    _item(1, 1000, "/media/video/films/F/F.ts", section="1", type="movie",
          title="A Film", viewOffset=90000)
    _item(2, 1100, viewCount=1)
    _scan()
    by = {r["plex_rating_key"]: r for r in _rows()}
    assert by["1"]["ptype"] == "movie" and by["1"]["position"] == 90
    assert by["1"]["show_title"] == "A Film" and by["1"]["watched_through_at"] is None
    assert by["2"]["watched_through_at"] and by["2"]["position"] == 0


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_it_plays_on_demand_from_plex_file(mode1, plex_folder_guard, tmp_path, monkeypatch):
    src = str(tmp_path / "program.ts")
    teststreams.program(src, 12, seed=5)
    _ready(mode1)
    _recorded(mode1, "g1", "Chiefs Game", seconds=12, source=src)
    _scan()
    (r,) = _rows()
    wrapper = tmp_path / "ffmpeg"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setattr(recorder, "FFMPEG", str(wrapper))
    monkeypatch.setenv("FAKE_FFMPEG_LOG", str(tmp_path / "ff.log"))
    ondemand.allow()
    db.set_setting("recorder_encoder", "software")
    try:
        with plex_folder_guard(LIB()):
            c = TestClient(app)
            got = c.get(f"/hls/{r['uid']}/index.m3u8")
            assert got.status_code == 200, got.text
            assert "#EXT-X-ENDLIST" in got.text and got.text.count("#EXTINF") >= 3
            assert c.get(f"/hls/{r['uid']}/seg00000.ts").status_code == 200
    finally:
        ondemand.shutdown()


def test_a_non_dvr_item_is_not_listed(mode1):
    _ready(mode1)
    it = _item(1, 1000)
    it["Media"][0].pop("origin", None)
    it["Media"][0]["container"] = "mkv"
    it["Media"][0]["Part"][0]["file"] = "/media/video/tv/X/a.mkv"
    _item(2, 1001)
    _scan()
    assert [r["plex_rating_key"] for r in _rows()] == ["2"]


def test_non_dvr_ts_item_is_ignored(mode1):
    _ready(mode1)
    non_dvr = _item(1, 1000, "/media/video/tv/Napoleon/Napoleon HDTV-1080p.ts")
    non_dvr["Media"][0].pop("origin", None)
    dvr_item = _item(2, 1001)
    empty_part = _item(3, 1002)
    empty_part["Media"][0]["Part"] = [{"file": "", "container": "mpegts"}]

    assert not rows.is_dvr_item(non_dvr)
    assert rows.is_dvr_item(dvr_item)
    assert not rows.is_dvr_item(empty_part)
    assert _scan() == 1
    assert [r["plex_rating_key"] for r in _rows()] == ["2"]


def test_first_scan_pages_and_skips_our_own_handovers(mode1):
    _ready(mode1)
    for i in range(450):
        _item(100 + i, 10000 + i)
    # Three of them are what CouchElephant handed to Plex: one by Plex's key,
    # two by the file.
    now = int(time.time())
    with db.tx() as c:
        for n, (rk, path) in enumerate((
                ("100", None),
                (None, os.path.join(LIB(), "tv", "Show 101", "Season 1", "Show 101 - 101.ts")),
                (None, os.path.join(LIB(), "tv", "Show 102", "Season 1", "Show 102 - 102.ts")))):
            c.execute("INSERT INTO recordings (uid, kind, state, recorded_by, "
                      "plex_rating_key, plex_path, created_at, updated_at) "
                      "VALUES (?, 'recording', 'in_plex', 'couchelephant', ?, ?, ?, ?)",
                      (f"ce{n}", rk, path, now, now))
    fake_plex.STATE.requests.clear()
    assert _scan() == 447
    pages = [p for m, p in fake_plex.STATE.requests if p.startswith("/library/sections/2/all")]
    assert len(pages) >= 5
    assert len(_rows()) == 447
    assert _scan() == 0


def test_a_newer_scan_stops_at_what_the_last_one_saw(mode1):
    _ready(mode1)
    for i in range(5):
        _item(100 + i, 10000 + i)
    assert _scan() == 5
    _item(200, 20000)
    assert _scan() == 1


def test_hidden_items_stay_hidden(mode1):
    _ready(mode1)
    _item(1, 1000)
    _item(2, 1001)
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO plex_hidden (key, hidden_at) VALUES ('item:1', 5)")
    _scan()
    assert [r["plex_rating_key"] for r in _rows()] == ["2"]


def test_scan_off_makes_no_rows(mode1):
    _ready(mode1)
    _item(1, 1000)
    db.set_setting("plexrec_scan_finished", "0")
    assert _scan() == 0 and _rows() == []


def test_a_section_with_no_sure_folder_lists_nothing(mode1):
    os.makedirs(os.path.join(LIB(), "a", "tv"))
    os.makedirs(os.path.join(LIB(), "b", "tv"))
    _ready(mode1)
    _item(1, 1000)
    assert _scan() == 0


def test_slow_tick_scans_once_an_hour(mode1):
    _item(1, 1000)
    plexrec.slow_tick(10000)
    assert len(_rows()) == 1
    _item(2, 2000)
    plexrec.slow_tick(10100)
    assert len(_rows()) == 1
    plexrec.slow_tick(10000 + 3600)
    assert len(_rows()) == 2


def _recorded_list(client):
    return client.get("/api/tv/recordings").json()["recorded"]


def test_rows_leave_the_list_in_mode_2_and_with_list_off(mode1, client):
    _ready(mode1)
    _item(1, 1000)
    _scan()
    assert [r["recorded_by"] for r in _recorded_list(client)
            if r["recorded_by"] == "plex"] == ["plex"]
    db.set_setting("plexrec_list", "0")
    assert not [r for r in _recorded_list(client) if r["recorded_by"] == "plex"]
    db.set_setting("plexrec_list", "1")
    db.set_setting("recorder_default", "couchelephant")
    assert not [r for r in _recorded_list(client) if r["recorded_by"] == "plex"]
    home = client.get("/api/tv/home").json()
    assert not [r for r in home["recent"] if r["recorded_by"] == "plex"]


def test_no_in_plex_pill_on_a_plex_row(mode1, client):
    """The list's JSON is what the pill is drawn from: a Plex row says who made
    it, and the pages draw the In Plex pill only for CouchElephant's own."""
    _ready(mode1)
    _recorded(mode1, "g1")
    _scan()
    (r,) = [r for r in _recorded_list(client) if r["recorded_by"] == "plex"]
    assert r["state"] == "in_plex" and r["locked"] is False and r["playable"]
    for page in ("recordings.html", "home.html"):
        text = open(os.path.join("app", "templates", page)).read()
        assert "r.recorded_by !== 'plex'" in text


def test_a_row_whose_file_cannot_be_read_says_so(mode1, client):
    _ready(mode1)
    _item(1, 1000)
    _scan()
    (r,) = [r for r in _recorded_list(client) if r["recorded_by"] == "plex"]
    assert r["playable"] is False and r["locked"] is True and r["note"]


def test_the_old_plex_cards_are_locked(mode1, client):
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO plex_grabs (id, status, title, parent_title, channel_vcn, "
                  "begins_at, ends_at) VALUES ('gx', 'inprogress', 'T', 'Show', '9.1', ?, ?)",
                  (now - 60, now + 600))
    live = client.get("/api/tv/home").json()["live_now"]
    assert [c["locked"] for c in live if c["recorded_by"] == "plex"] == [True]


def test_now_card_skips_a_grab_that_has_a_plex_row(mode1, client):
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO plex_grabs (id, status, title, parent_title, channel_vcn, "
                  "begins_at, ends_at) VALUES ('gx', 'inprogress', 'T', 'Show', '9.1', ?, ?)",
                  (now - 60, now + 600))
        c.execute("INSERT INTO recordings (uid, kind, state, recorded_by, plex_grab_id, "
                  "created_at, updated_at) VALUES ('p1', 'recording', 'recording', 'plex', 'gx', ?, ?)",
                  (now, now))
    live = client.get("/api/tv/home").json()["live_now"]
    assert not [c for c in live if c["id"] == "plex:gx"]
