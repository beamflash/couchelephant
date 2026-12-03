"""Plex recordings: where Plex's library folders are on this machine."""
import json
import os

import pytest

from app import db, handover, paths
from app.plex import Plex
from app.plexrec import places
from tests import fake_plex

LIB = lambda: os.environ["COUCHELEPHANT_LIBRARY"]  # noqa: E731


@pytest.fixture(autouse=True)
def _reset():
    yield
    fake_plex.STATE.sections = None
    fake_plex.STATE.dvr_settings = {"comskipEnabled": "false", "comskipMethod": "0"}


def _sections(*pairs):
    fake_plex.STATE.sections = [
        {"key": k, "type": t, "title": f"Section {k}",
         "Location": [{"id": int(k), "path": p} for p in paths]}
        for k, t, paths in pairs]


def _learn(plex_url):
    with Plex(plex_url, "test-token") as p:
        return places.learn(p)


def test_plex_path_maps_to_the_mount_by_its_tail(plex_url):
    os.makedirs(os.path.join(LIB(), "tv", "X"))
    db.set_setting("recorder_shows_section", "2")
    _learn(plex_url)
    assert places.local_root("/media/video/tv") == os.path.join(LIB(), "tv")
    assert places.to_local("/media/video/tv/X/a.ts") == os.path.join(LIB(), "tv", "X", "a.ts")
    assert places.to_local("/elsewhere/a.ts") is None


def test_the_longest_tail_wins(plex_url):
    os.makedirs(os.path.join(LIB(), "tv"))
    os.makedirs(os.path.join(LIB(), "video", "tv"))
    assert places.local_root("/media/video/tv") == os.path.join(LIB(), "video", "tv")


def test_a_native_install_uses_the_path_itself(plex_url, monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "_in_container", lambda: False)
    monkeypatch.setattr(handover, "LIB_DIR", None)
    monkeypatch.delenv("COUCHELEPHANT_LIBRARY")
    real = tmp_path / "Plex TV"
    real.mkdir()
    _sections(("2", "show", [str(real)]))
    db.set_setting("recorder_shows_section", "2")
    got = _learn(plex_url)
    assert got[0]["locations"] == [{"plex": str(real), "local": str(real)}]
    assert places.to_local(str(real / "a.ts")) == str(real / "a.ts")


def test_the_handover_folder_setting_is_the_fallback(plex_url):
    os.makedirs(os.path.join(LIB(), "recordings-tv"))
    _sections(("2", "show", ["/data/odd/place"]))
    db.set_setting("recorder_shows_section", "2")
    db.set_setting("recorder_shows_folder", "recordings-tv")
    got = _learn(plex_url)
    assert got[0]["locations"][0]["local"] == os.path.join(LIB(), "recordings-tv")


def test_two_matching_folders_map_to_none(plex_url):
    os.makedirs(os.path.join(LIB(), "a", "tv"))
    os.makedirs(os.path.join(LIB(), "b", "tv"))
    assert places.local_root("/media/video/tv") is None
    _sections(("2", "show", ["/media/video/tv"]))
    db.set_setting("recorder_shows_section", "2")
    _learn(plex_url)
    assert places.to_local("/media/video/tv/X/a.ts") is None
    assert [u["key"] for u in places.unreadable()] == ["2"]


def test_a_missing_mount_is_unreadable(plex_url):
    _sections(("2", "show", ["/media/video/tv"]))
    db.set_setting("recorder_shows_section", "2")
    got = _learn(plex_url)
    assert got[0]["locations"][0]["local"] is None
    bad = places.unreadable()
    assert bad == [{"key": "2", "title": "Section 2", "plex": "/media/video/tv"}]


def test_a_folder_that_cannot_be_read_is_unreadable(plex_url):
    os.makedirs(os.path.join(LIB(), "tv"))
    db.set_setting("recorder_shows_section", "2")
    _learn(plex_url)
    os.chmod(os.path.join(LIB(), "tv"), 0)
    try:
        if os.access(os.path.join(LIB(), "tv"), os.R_OK):
            pytest.skip("running as a user that ignores permissions")
        assert [u["key"] for u in places.unreadable()] == ["2"]
    finally:
        os.chmod(os.path.join(LIB(), "tv"), 0o755)


def test_dvr_sections_come_from_subscriptions_and_grab_folders(plex_url):
    _sections(("1", "movie", ["/media/video/films"]),
              ("2", "show", ["/media/video/tv"]),
              ("3", "show", ["/media/video/sports"]),
              ("4", "show", ["/media/video/other"]),
              ("5", "artist", ["/media/video/music"]))
    for sub in ("films", "tv", "sports", "other", "music"):
        os.makedirs(os.path.join(LIB(), sub))
    # 1: a subscription's target, 2: the handover setting, 3: holds .grab
    with db.tx() as c:
        c.execute("INSERT INTO plex_subscriptions (key, title, target_section) "
                  "VALUES ('9', 'x', '1')")
    db.set_setting("recorder_shows_section", "2")
    os.makedirs(os.path.join(LIB(), "sports", ".grab"))
    got = _learn(plex_url)
    assert sorted(s["key"] for s in got) == ["1", "2", "3"]
    assert json.loads(db.get_setting("plexrec_sections")) == got
    assert places.sections() == got
    assert places.grab_dirs() == [os.path.join(LIB(), "sports", ".grab")]
    assert places.grab_dirs("2") == []
    assert places.grab_dirs("3") == [os.path.join(LIB(), "sports", ".grab")]


def test_library_item_404_is_none(plex):
    assert plex.library_item("99999") is None


def test_library_item_reads_one(plex):
    fake_plex.STATE.items["7001"] = {"ratingKey": "7001", "title": "T"}
    assert plex.library_item("7001")["title"] == "T"


def test_recently_added_pages(plex):
    for i in range(7):
        fake_plex.STATE.items[str(8000 + i)] = {
            "ratingKey": str(8000 + i), "title": f"T{i}", "addedAt": 100 + i,
            "_section": "2"}
    first = plex.recently_added("2", 4, 0, 3)
    second = plex.recently_added("2", 4, 3, 3)
    assert [m["title"] for m in first] == ["T6", "T5", "T4"]
    assert [m["title"] for m in second] == ["T3", "T2", "T1"]


def test_dvr_settings_is_id_to_value(plex):
    fake_plex.STATE.dvr_settings = {"comskipEnabled": "true", "x": "1"}
    assert plex.dvr_settings() == {"comskipEnabled": "true", "x": "1"}


def test_slow_tick_learns_once_an_hour(plex_url):
    from app import plexrec
    os.makedirs(os.path.join(LIB(), "tv"))
    db.set_setting("recorder_default", "plex")
    db.set_setting("recorder_shows_section", "2")
    plexrec.slow_tick(10000)
    assert [s["key"] for s in places.sections()] == ["2"]
    db.set_setting("plexrec_sections", "[]")
    plexrec.slow_tick(10100)
    assert places.sections() == []
    plexrec.slow_tick(10000 + 3600)
    assert [s["key"] for s in places.sections()] == ["2"]
