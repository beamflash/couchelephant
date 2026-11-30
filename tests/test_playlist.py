"""M3U playlists: parsing, numbering, refresh."""
import json
import os

import pytest

from app import db, playlist

SAMPLE = os.path.join(os.path.dirname(__file__), "data", "sample.m3u")


def _add(location=SAMPLE, name="List", **kw):
    cols = {"name": name, "location": location, **kw}
    with db.tx() as c:
        return c.execute(
            f"INSERT INTO playlists ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            list(cols.values())).lastrowid


def _entries(pid):
    return {r["name"]: r for r in db.query(
        "SELECT * FROM playlist_channels WHERE playlist_id = ?", (pid,))}


def _put(pid, key, name, **kw):
    cols = {"playlist_id": pid, "ext_key": key, "name": name,
            "url": "http://s.example/" + key, **kw}
    with db.tx() as c:
        c.execute(f"INSERT INTO playlist_channels ({', '.join(cols)}) "
                  f"VALUES ({', '.join('?' * len(cols))})", list(cols.values()))


def test_parse_every_attribute_form():
    stats = {}
    got = list(playlist.parse(open(SAMPLE), stats))
    by = {e["name"]: e for e in got}
    a = by["News One HD"]
    assert (a["tvg_id"], a["tvg_name"], a["chno"], a["logo_url"], a["group_title"]) == (
        "news.one", "News One", "12", "http://logo.example/n1.png", "News")
    b = by["Sports Two"]          # single quotes, a comma inside the quotes
    assert (b["tvg_id"], b["channel_number"], b["group_title"]) == (
        "sports.two", "7", "Sports, Live")
    c = by["Movie Three"]         # unquoted
    assert (c["tvg_id"], c["tvg_name"], c["group_title"]) == ("plain.three", "Three", "Movies")
    assert by["After"]["group_title"] == "Misc"      # #EXTGRP


def test_entries_missing_a_url_are_counted_not_fatal():
    stats = {}
    got = list(playlist.parse(open(SAMPLE), stats))
    assert stats["skipped"] == 1
    assert "No Link" not in {e["name"] for e in got}
    assert len(got) == 5


def test_numbering_rules_in_order():
    pid = _add(number_from_name=1)
    _put(pid, "a", "A", number="9")          # tvg-chno
    _put(pid, "b", "B", number="8")
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, made_by, user_number) VALUES ('8', 'm3u', '55')")
        c.execute("UPDATE playlist_channels SET vcn = '8' WHERE name = 'B'")
    _put(pid, "c", "C")                      # nothing: range
    _put(pid, "d", "D", tvg_id=None)
    out = playlist.assign_numbers(pid)
    e = _entries(pid)
    assert e["B"]["vcn"] == "55"             # the user's own number wins
    assert e["A"]["vcn"] == "9"
    assert e["C"]["vcn"] == "1000" and e["D"]["vcn"] == "1001"
    assert out["clashes"] == 0


def test_a_clash_keeps_the_first_and_moves_the_other():
    pid = _add()
    _put(pid, "a", "First", number="12")
    _put(pid, "b", "Second", number="12")
    out = playlist.assign_numbers(pid)
    e = _entries(pid)
    assert e["First"]["vcn"] == "12" and not e["First"]["number_clash"]
    assert e["Second"]["vcn"] == "1000" and e["Second"]["number_clash"] == 1
    assert out["clashes"] == 1


def test_a_clash_with_an_hdhomerun_guide_number_moves_the_playlist_channel(no_plex):
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, made_by, title) VALUES ('4.1', 'tuner', 'KCTV')")
    pid = _add()
    _put(pid, "a", "Mine", number="4.1")
    playlist.assign_numbers(pid)
    e = _entries(pid)
    assert e["Mine"]["vcn"] == "1000" and e["Mine"]["number_clash"] == 1
    assert db.one("SELECT title FROM channels WHERE vcn = '4.1'")["title"] == "KCTV"


def test_second_playlist_starts_at_2000():
    first = _add(name="One")
    second = _add(name="Two")
    _put(first, "a", "A")
    _put(second, "b", "B")
    playlist.assign_numbers(first)
    playlist.assign_numbers(second)
    assert _entries(first)["A"]["vcn"] == "1000"
    assert _entries(second)["B"]["vcn"] == "2000"


def test_a_set_start_number_is_used():
    pid = _add(number_start=300)
    _put(pid, "a", "A")
    playlist.assign_numbers(pid)
    assert _entries(pid)["A"]["vcn"] == "300"


def test_numbers_stay_put_on_a_second_run():
    pid = _add()
    _put(pid, "a", "A")
    _put(pid, "b", "B")
    playlist.assign_numbers(pid)
    with db.tx() as c:
        c.execute("DELETE FROM playlist_channels WHERE name = 'A'")
    playlist.assign_numbers(pid)
    assert _entries(pid)["B"]["vcn"] == "1001"


def test_number_from_name_only_when_the_knob_is_on():
    off = _add(name="Off")
    _put(off, "a", "Comedy", tvg_name="205 Comedy")
    playlist.assign_numbers(off)
    assert _entries(off)["Comedy"]["vcn"] == "1000"
    on = _add(name="On", number_from_name=1)
    _put(on, "a", "Comedy", tvg_name="205 Comedy")
    playlist.assign_numbers(on)
    assert _entries(on)["Comedy"]["vcn"] == "205"


def test_refresh_writes_channels_without_plex(no_plex):
    pid = _add()
    out = playlist.refresh(pid)
    assert out["ok"] and out["entries"] == 5 and out["skipped"] == 1
    rows = db.query("SELECT * FROM channels WHERE made_by = 'm3u' ORDER BY vcn")
    assert len(rows) == 5
    assert "7" in {r["vcn"] for r in rows} and "12" in {r["vcn"] for r in rows}
    assert db.one("SELECT last_ok_at FROM playlists WHERE id = ?", (pid,))["last_ok_at"]


def test_a_plex_house_gets_no_channels_rows():
    assert db.get_setting("plex_url") and db.get_setting("plex_token")
    pid = _add()
    playlist.refresh(pid)
    assert db.one("SELECT count(*) AS n FROM channels")["n"] == 0
    assert len(_entries(pid)) == 5


def test_a_big_playlist_starts_with_groups_off(no_plex, tmp_path):
    f = tmp_path / "big.m3u"
    f.write_text("#EXTM3U\n" + "".join(
        f'#EXTINF:-1 tvg-name="C{i}" group-title="G",C{i}\nhttp://s.example/{i}\n'
        for i in range(playlist.BIG_PLAYLIST + 1)))
    pid = _add(str(f))
    playlist.refresh(pid)
    assert db.one("SELECT count(*) AS n FROM playlist_channels WHERE enabled = 1")["n"] == 0
    assert db.one("SELECT count(*) AS n FROM channels")["n"] == 0


def test_a_small_playlist_starts_on():
    pid = _add()
    playlist.refresh(pid)
    assert db.one("SELECT count(*) AS n FROM playlist_channels WHERE enabled = 0")["n"] == 0


def test_a_bad_download_keeps_the_old_channels(tmp_path):
    pid = _add()
    playlist.refresh(pid)
    before = db.one("SELECT count(*) AS n FROM channels")["n"]
    with db.tx() as c:
        c.execute("UPDATE playlists SET location = ? WHERE id = ?",
                  (str(tmp_path / "gone.m3u"), pid))
    out = playlist.refresh(pid)
    assert not out["ok"]
    assert db.one("SELECT count(*) AS n FROM channels")["n"] == before
    row = db.one("SELECT * FROM playlists WHERE id = ?", (pid,))
    assert row["last_error"] and str(tmp_path) not in row["last_error"]


def test_a_file_without_extm3u_is_a_bad_download(tmp_path):
    f = tmp_path / "x.m3u"
    f.write_text("<html>nope</html>")
    pid = _add(str(f))
    assert not playlist.refresh(pid)["ok"]


def test_a_removed_entry_is_turned_off_not_forgotten(no_plex, tmp_path):
    f = tmp_path / "p.m3u"
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-name="A",A\nhttp://s/a\n'
                 '#EXTINF:-1 tvg-name="B",B\nhttp://s/b\n')
    pid = _add(str(f))
    playlist.refresh(pid)
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-name="A",A\nhttp://s/a\n')
    playlist.refresh(pid)
    e = _entries(pid)
    assert e["A"]["enabled"] == 1 and e["B"]["enabled"] == 0
    assert db.one("SELECT hidden FROM channels WHERE vcn = ?", (e["B"]["vcn"],))["hidden"] == 1


def test_headers_and_agent_reach_the_request(monkeypatch):
    seen = {}

    class R:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_lines(self):
            return iter(["#EXTM3U", '#EXTINF:-1 tvg-name="A",A', "http://s/a"])

    def fake(method, url, **kw):
        seen.update(kw, url=url)
        return R()
    monkeypatch.setattr(playlist.httpx, "stream", fake)
    pid = _add("http://user:pw@host.example/get.php", user_agent="Agent/1",
               headers=json.dumps({"X-Key": "v"}))
    assert playlist.refresh(pid)["ok"]
    assert seen["headers"]["User-Agent"] == "Agent/1" and seen["headers"]["X-Key"] == "v"


def test_the_location_never_appears_in_an_error(monkeypatch, caplog):
    def boom(*a, **k):
        raise OSError("failed for http://user:pw@host.example/get.php")
    monkeypatch.setattr(playlist.httpx, "stream", boom)
    pid = _add("http://user:pw@host.example/get.php")
    out = playlist.refresh(pid)
    row = db.one("SELECT last_error FROM playlists WHERE id = ?", (pid,))
    assert "pw" not in json.dumps(out) + row["last_error"] + caplog.text


@pytest.mark.parametrize("key", ["location", "url"])
def test_playlist_secret_keys_are_scrubbed(key):
    from app.reportscrub import SECRET_SOURCE_KEYS
    assert key in SECRET_SOURCE_KEYS
