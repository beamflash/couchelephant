"""What a recording says about its genres and its channel, for the filter."""
import json

import pytest

from app import db
from app.guides.index import CURATED_GENRES

ORDER = [name for _, name in CURATED_GENRES]


class _Listing:
    def __init__(self, client):
        self.client, self.n = client, 0

    def put(self, title, genres=None, section="shows", ptype="episode", vcn=None):
        self.n += 1
        with db.tx() as c:
            c.execute(
                "INSERT INTO recordings (uid, kind, state, title, show_title, section, "
                "ptype, channel_vcn, genres, begins_at, bytes) "
                "VALUES (?, 'recording', 'finished', ?, ?, ?, ?, ?, ?, 1000, 5)",
                (f"f{self.n}", title, title, section, ptype, vcn,
                 json.dumps(genres) if genres is not None else None))

    def get(self):
        return {r["title"]: r for r in self.client.get("/api/tv/recordings").json()["recorded"]}


@pytest.fixture
def listing(client):
    return _Listing(client)


def test_raw_genres_become_curated_names_in_curated_order(listing):
    listing.put("A", ["Talk Show", "Comedy", "Late Night"])
    got = listing.get()["A"]["genres"]
    assert got == ["Comedy", "Talk"]
    assert got == [n for n in ORDER if n in got]


def test_a_movie_with_no_genre_data_is_in_movies(listing):
    listing.put("M", None, section="movies", ptype="movie")
    assert listing.get()["M"]["genres"] == ["Movies"]


def test_a_sports_row_with_no_genre_data_is_in_sports(listing):
    listing.put("S", None, section="sports")
    assert listing.get()["S"]["genres"] == ["Sports"]


def test_sports_fallback_adds_to_the_raw_ones(listing):
    listing.put("S", ["Drama"], section="sports")
    assert listing.get()["S"]["genres"] == ["Sports", "Drama"]


def test_no_genre_at_all_is_an_empty_list(listing):
    listing.put("N", None)
    listing.put("E", [])
    listing.put("U", ["Zzz Unknown"])
    got = listing.get()
    assert got["N"]["genres"] == got["E"]["genres"] == got["U"]["genres"] == []


def test_old_category_field_is_kept(listing):
    listing.put("M", None, section="movies", ptype="movie")
    assert listing.get()["M"]["category"] == "movies"


def test_unknown_channel_has_no_source_or_group(listing):
    listing.put("X", None, vcn="404")
    listing.put("Y", None, vcn=None)
    got = listing.get()
    for t in ("X", "Y"):
        assert got[t]["source"] is None
        assert got[t]["channel_group"] is None
        assert got[t]["favorite"] is False


def test_channel_facts_come_with_each_recording(listing):
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (7, 'IPTV', 'x', 1)")
        c.execute("INSERT INTO channels (vcn, title, source_kind, is_favorite) "
                  "VALUES ('4.1', 'Four', 'antenna', 1)")
        c.execute("INSERT INTO channels (vcn, title, source_kind, playlist_id, group_title) "
                  "VALUES ('m1', 'Net', 'm3u', 7, 'US | Sports')")
        c.execute("INSERT INTO channels (vcn, title, source_kind, playlist_id, group_title) "
                  "VALUES ('m2', 'Bare', 'm3u', 7, '')")
    listing.put("Ant", None, vcn="4.1")
    listing.put("Iptv", None, vcn="m1")
    listing.put("Bare", None, vcn="m2")
    got = listing.get()
    assert (got["Ant"]["source"], got["Ant"]["channel_group"], got["Ant"]["favorite"]) == \
        ("antenna", None, True)
    assert (got["Iptv"]["source"], got["Iptv"]["channel_group"], got["Iptv"]["favorite"]) == \
        ("m3u:7", "US | Sports", False)
    assert got["Bare"]["channel_group"] is None
    # The show name the apps group by is not touched.
    assert got["Ant"]["group"] == "Ant"


def test_the_list_names_the_sources(client):
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (7, 'IPTV', 'x', 1)")
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (8, 'Off', 'y', 0)")
    j = client.get("/api/tv/recordings").json()
    assert {"id": "m3u:7", "name": "IPTV"} in j["sources"]
    assert {"id": "antenna", "name": "Antenna"} in j["sources"]
    assert all(s["id"] != "m3u:8" for s in j["sources"])


@pytest.mark.serial
def test_five_thousand_recordings_list_quickly(client):
    import time
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, title, source_kind) VALUES ('4.1', 'Four', 'antenna')")
        c.executemany(
            "INSERT INTO recordings (uid, kind, state, title, show_title, section, ptype, "
            "channel_vcn, genres, begins_at, bytes) "
            "VALUES (?, 'recording', 'finished', ?, ?, 'shows', 'episode', '4.1', ?, ?, 5)",
            [(f"n{i}", f"Ep {i}", f"Show {i % 300}", json.dumps(["Comedy", f"Mood {i % 40}"]), 1000 + i)
             for i in range(5000)])
    t0 = time.time()
    j = client.get("/api/tv/recordings").json()
    assert time.time() - t0 < 2
    assert len(j["recorded"]) == 5000
    assert j["recorded"][0]["genres"] == ["Comedy"] and j["recorded"][0]["source"] == "antenna"
