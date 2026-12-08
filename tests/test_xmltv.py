"""The XMLTV source: a file in, channels, programs and airings out."""
import gzip
import io
import json
import logging
import resource
import time

import pytest

from app import db, guides
from app.guides import linking, xmltv
from tests import fake_xmltv as fx

NOW = int(time.time())
H = 3600


@pytest.fixture(autouse=True)
def _no_plex():
    """Reading a guide and linking channels by rule is a no-Plex house's job:
    a Plex house's channels are never linked by a rule (tests/test_mixed_house.py)."""
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")


def _source(location="", **settings):
    s = {"location": location, **settings}
    with db.tx() as c:
        return c.execute("INSERT INTO guide_sources (kind, name, settings) "
                         "VALUES ('xmltv', 'Guide', ?)", (json.dumps(s),)).lastrowid


def _row(sid):
    return db.one("SELECT * FROM guide_sources WHERE id = ?", (sid,))


def _tuner(vcn, tvg_id=None, title=None):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO channels (vcn, title, tvg_id, call_sign) "
                  "VALUES (?, ?, ?, ?)", (vcn, title, tvg_id, None))


def _small(tmp_path, gz=False, extra=""):
    body = (fx.channel("kctv.us", "KCTV 5", icon="http://x/l.png", extra=["KCTV"])
            + fx.programme("kctv.us", NOW + H, NOW + 2 * H, "News", dd="EP0123456700.0001")
            + fx.programme("kctv.us", NOW + 2 * H, NOW + 3 * H, "Game", sub="Week 3")
            + extra)
    return fx.write(tmp_path / ("g.xml.gz" if gz else "g.xml"), body, gz=gz)


def _unlink():
    with db.tx() as c:
        c.execute("UPDATE channels SET guide_channel_id = NULL, guide_link_by = NULL")
        # Two guides listing one id is a doubtful match and links nothing.
        c.execute("UPDATE guide_sources SET enabled = 0 WHERE id != (SELECT MAX(id) "
                  "FROM guide_sources)")


def _run(sid):
    return xmltv.XmltvSource().run(_row(sid))


def test_a_small_file_fills_channels_programs_airings(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source(str(_small(tmp_path)))
    ok, detail = _run(sid)
    assert ok, detail
    g = db.one("SELECT * FROM guide_channels WHERE source_id = ?", (sid,))
    assert (g["ext_id"], g["name"], g["logo_url"]) == ("kctv.us", "KCTV 5", "http://x/l.png")
    assert db.one("SELECT COUNT(*) n FROM programs WHERE source_id = ?", (sid,))["n"] == 2
    rows = db.query("SELECT * FROM airings WHERE channel_vcn = '5.1' ORDER BY begins_at")
    assert [r["begins_at"] for r in rows] == [NOW + H, NOW + 2 * H]
    assert db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '5.1'")["g"] == g["id"]


def test_parse_returns_the_counts(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source()
    with open(_small(tmp_path), "rb") as f:
        counts = xmltv.parse(f, sid, now=NOW)
    assert counts == {"channels": 1, "programs": 2, "airings": 2, "skipped": 0}


def test_only_programmes_on_linked_channels_are_written(tmp_path):
    _tuner("5.1", tvg_id="a")
    body = (fx.channel("a", "A") + fx.channel("b", "B")
            + fx.programme("a", NOW + H, NOW + 2 * H, "Mine")
            + fx.programme("b", NOW + H, NOW + 2 * H, "Not mine"))
    sid = _source()
    with open(fx.write(tmp_path / "g.xml", body), "rb") as f:
        counts = xmltv.parse(f, sid, now=NOW)
    assert counts["programs"] == 1 and counts["airings"] == 1 and counts["skipped"] == 0
    assert [r["title"] for r in db.query(
        "SELECT title FROM programs WHERE source_id = ?", (sid,))] == ["Mine"]


def test_no_links_means_no_programs_written(tmp_path):
    sid = _source()
    with open(_small(tmp_path), "rb") as f:
        counts = xmltv.parse(f, sid, now=NOW)
    assert counts["channels"] == 1 and counts["programs"] == 0
    assert db.one("SELECT COUNT(*) n FROM programs WHERE source_id = ?", (sid,))["n"] == 0


def test_old_downloads_in_the_temp_folder_are_swept(tmp_path):
    from app import paths
    tmp = paths.data_dir() / "xmltv-tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "left-by-a-crash.xml").write_bytes(b"x" * 10)
    good = _small(tmp_path).read_bytes()
    with fx.serve({"/g": good}) as base:
        assert _run(_source(base + "/g"))[0]
    assert list(tmp.glob("*")) == []


def test_impossible_times_are_skipped_not_rolled_over(tmp_path):
    assert xmltv._time("20261130990000") is None
    assert xmltv._time("20260231100000") is None
    assert xmltv._time("20261130235959") is not None
    _tuner("5.1", tvg_id="a")
    body = (fx.channel("a", "A")
            + '<programme start="20261130990000 +0000" stop="20261201000000 +0000" '
              'channel="a"><title>Bad</title></programme>\n')
    sid = _source()
    with open(fx.write(tmp_path / "g.xml", body), "rb") as f:
        assert xmltv.parse(f, sid, now=0)["skipped"] == 1


def test_a_corrupt_gzip_body_has_a_fixed_message(tmp_path):
    p = tmp_path / "x.gz"
    good = gzip.compress(b"<tv>" + b"<channel id='a'/>" * 5000 + b"</tv>")
    p.write_bytes(good[:60] + b"\xff" * 40 + good[100:])
    assert _run(_source(str(p))) == (False, "file is not valid gzip")


def test_an_httpx_error_that_holds_the_url_never_reaches_the_error_or_log(
        monkeypatch, caplog):
    import httpx
    caplog.set_level(logging.DEBUG)
    secret = "http://user:hunter2@example.invalid/guide.xml"

    def boom(*a, **k):
        logging.getLogger("httpx").info("HTTP Request: GET %s", secret)
        raise httpx.ConnectError(f"cannot reach {secret}")
    monkeypatch.setattr(httpx, "stream", boom)
    sid = _source(secret)
    ok, detail = _run(sid)
    assert not ok
    assert "hunter2" not in detail + caplog.text and "example.invalid" not in detail + caplog.text
    # The filter is gone again: a later httpx line is logged as before.
    logging.getLogger("httpx").info("plex-path line")
    assert "plex-path line" in caplog.text


def test_httpx_logging_is_untouched_after_a_run(tmp_path):
    before = [(n, logging.getLogger(n).level, list(logging.getLogger(n).filters))
              for n in xmltv._HTTP_LOGGERS]
    assert _run(_source(str(tmp_path / "nope")))[0] is False
    with fx.serve({}, status=404) as base:
        assert _run(_source(base + "/x"))[0] is False
    after = [(n, logging.getLogger(n).level, list(logging.getLogger(n).filters))
             for n in xmltv._HTTP_LOGGERS]
    assert before == after


def test_gzip_url_and_file_both_load(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    gz = _small(tmp_path, gz=True)
    # The name lies on purpose: gzip is found by its first bytes.
    plain_name = tmp_path / "noext"
    plain_name.write_bytes(gz.read_bytes())
    for loc in (str(gz), str(plain_name)):
        sid = _source(loc)
        _unlink()
        assert _run(sid)[0]
    with fx.serve({"/g": gz.read_bytes(), "/p": _small(tmp_path).read_bytes()}) as base:
        for path in ("/g", "/p"):
            sid = _source(base + path)
            _unlink()
            ok, detail = _run(sid)
            assert ok and "2 programs" in detail, detail


def test_dd_progid_is_the_key_when_present(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source()
    with open(_small(tmp_path), "rb") as f:
        xmltv.parse(f, sid, now=NOW)
    p = db.one("SELECT * FROM programs WHERE guid = ?", (f"xmltv:{sid}:EP0123456700.0001",))
    assert p["title"] == "News"
    assert p["rating_key"] == "EP01234567"      # the series part, for passes
    other = db.one("SELECT * FROM programs WHERE guid != ? AND source_id = ?",
                   (p["guid"], sid))
    assert other["grandparent_title"] == "Game" and other["rating_key"] == "Game"


def test_the_hash_key_is_stable_across_two_runs(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source()
    path = _small(tmp_path)
    keys = []
    for _ in range(2):
        with open(path, "rb") as f:
            xmltv.parse(f, sid, now=NOW)
        keys.append(sorted(r["guid"] for r in db.query(
            "SELECT guid FROM programs WHERE source_id = ?", (sid,))))
    assert keys[0] == keys[1] and len(keys[0]) == 2


def test_a_channel_without_an_id_is_skipped_and_counted(tmp_path):
    _tuner("5.1", tvg_id="a.us")
    body = (fx.channel(None, "Nameless") + fx.channel("a.us", "A")
            + fx.programme("a.us", NOW + H, NOW + 2 * H, "X")
            + '<programme start="garbage" stop="garbage" channel="a.us">'
              "<title>Bad</title></programme>\n")
    path = fx.write(tmp_path / "g.xml", body)
    sid = _source()
    with open(path, "rb") as f:
        counts = xmltv.parse(f, sid, now=NOW)
    assert counts["channels"] == 1 and counts["skipped"] == 2 and counts["programs"] == 1


def test_bad_offsets_are_fixed_by_offset_hours(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    # The file says +0100 but means the clock it was written in; shift by -3.
    body = (fx.channel("kctv.us", "K")
            + fx.programme("kctv.us", NOW + 10 * H, NOW + 11 * H, "Late", zone="+0000"))
    path = fx.write(tmp_path / "g.xml", body)
    sid = _source(str(path), offset_hours=-3)
    assert _run(sid)[0]
    a = db.one("SELECT begins_at FROM airings WHERE channel_vcn = '5.1'")
    assert a["begins_at"] == NOW + 10 * H - 3 * H
    # And a zone in the text is honoured: 18:00 at +0200 is 16:00 UTC.
    assert xmltv._time("20261130180000 +0200") == xmltv._time("20261130160000 +0000")
    assert xmltv._time("20261330180000") is None


def test_airings_that_ended_are_dropped(tmp_path):
    _tuner("5.1", tvg_id="k")
    body = (fx.channel("k", "K") + fx.programme("k", NOW - 3 * H, NOW - 2 * H, "Old")
            + fx.programme("k", NOW + H, NOW + 2 * H, "New"))
    sid = _source(str(fx.write(tmp_path / "g.xml", body)))
    assert _run(sid)[0]
    assert [r["title"] for r in db.query(
        "SELECT p.title FROM airings a JOIN programs p ON p.guid = a.program_guid")] == ["New"]


def test_a_later_link_gets_its_airings_on_the_next_run(tmp_path):
    sid = _source(str(_small(tmp_path)))
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM airings")["n"] == 0
    _tuner("9.1", tvg_id="kctv.us")
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM airings WHERE channel_vcn = '9.1'")["n"] == 2


def test_an_unlinked_channel_loses_its_airings_and_a_user_link_survives(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source(str(_small(tmp_path)))
    assert _run(sid)[0]
    with db.tx() as c:
        c.execute("UPDATE channels SET guide_channel_id = NULL, guide_link_by = 'user' "
                  "WHERE vcn = '5.1'")
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM airings")["n"] == 0
    assert db.one("SELECT guide_link_by b FROM channels WHERE vcn = '5.1'")["b"] == "user"


def test_a_file_that_drops_a_show_loses_it(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    path = tmp_path / "g.xml"
    _small(tmp_path)
    sid = _source(str(path))
    assert _run(sid)[0]
    fx.write(path, fx.channel("kctv.us", "K")
             + fx.programme("kctv.us", NOW + H, NOW + 2 * H, "News", dd="EP0123456700.0001"))
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM airings")["n"] == 1
    assert db.one("SELECT COUNT(*) n FROM programs WHERE source_id = ?", (sid,))["n"] == 1


def test_a_plex_sync_leaves_xmltv_airings_alone(tmp_path, plex_url):
    from app import sync
    # A Plex house: the person links the channel by hand, no rule does.
    db.set_setting("plex_url", plex_url)
    db.set_setting("plex_token", "test-token")
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source(str(_small(tmp_path)))
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM airings")["n"] == 0
    gid = db.one("SELECT id FROM guide_channels WHERE ext_id = 'kctv.us'")["id"]
    linking.set_link("5.1", gid)
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM airings")["n"] == 2

    class Empty:
        def section_all(self, *a, **k):
            return []
    sync.sync_guide(Empty(), "p", "1", None)
    assert db.one("SELECT COUNT(*) n FROM airings")["n"] == 2


def test_an_entity_bomb_is_refused_and_counts_as_a_failed_run(tmp_path):
    bomb = ('<?xml version="1.0"?><!DOCTYPE tv [<!ENTITY a "aaaaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
            '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><tv>'
            '<channel id="x"><display-name>&c;</display-name></channel></tv>')
    p = tmp_path / "bomb.xml"
    p.write_text(bomb)
    sid = _source(str(p))
    t = time.time()
    ok, detail = _run(sid)
    assert not ok and time.time() - t < 5
    assert str(tmp_path) not in detail
    ok2 = [r for r in guides.run_due(now=NOW) if r[0] == sid]
    assert ok2 == [(sid, False, detail)]
    assert _row(sid)["last_error"] == detail


def test_a_failed_download_sets_last_error_and_keeps_old_guide(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    good = _small(tmp_path).read_bytes()
    with fx.serve({"/g": good}) as base:
        sid = _source(base + "/g")
        assert _run(sid)[0]
    with fx.serve({}, status=401) as base:
        with db.tx() as c:
            c.execute("UPDATE guide_sources SET settings = ? WHERE id = ?",
                      (json.dumps({"location": base + "/g"}), sid))
        res = [r for r in guides.run_due(now=NOW + 99999) if r[0] == sid]
    assert res == [(sid, False, "download failed (HTTP 401)")]
    assert _row(sid)["last_error"] == "download failed (HTTP 401)"
    assert db.one("SELECT COUNT(*) n FROM airings WHERE program_guid LIKE 'xmltv:%'")["n"] == 2
    # Nothing left behind in the temp folder.
    from app import paths
    assert list((paths.data_dir() / "xmltv-tmp").glob("*")) == []


def test_a_missing_file_says_so(tmp_path):
    sid = _source(str(tmp_path / "nope.xml"))
    assert _run(sid) == (False, "file not found")


def test_the_location_never_shows_in_last_error_or_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "http://user:hunter2@127.0.0.1:9/guide.xml?token=abc"
    sid = _source(secret)
    res = [r for r in guides.run_due(now=NOW) if r[0] == sid]
    assert res[0][1] is False
    shown = _row(sid)["last_error"] + res[0][2] + caplog.text
    for bit in ("hunter2", "user:", "token=abc", "127.0.0.1:9"):
        assert bit not in shown
    # Same for a path.
    sid2 = _source(str(tmp_path / "secret-dir" / "g.xml"))
    assert _run(sid2)[1] == "file not found"
    assert "secret-dir" not in caplog.text


def test_a_bad_gzip_or_xml_is_a_failed_run_not_a_crash(tmp_path):
    p = tmp_path / "x.xml"
    p.write_bytes(b"\x1f\x8b not really")
    assert _run(_source(str(p)))[0] is False
    p.write_text("<tv><channel")
    assert _run(_source(str(p))) == (False, "the file is not valid XML")


def test_purge_removes_the_sources_rows(tmp_path):
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source(str(_small(tmp_path)))
    assert _run(sid)[0]
    src = xmltv.XmltvSource()
    assert src.purge_counts(_row(sid)) == {"programs": 2, "airings": 2, "channels": 1}
    src.purge(_row(sid))
    assert src.purge_counts(_row(sid)) == {"programs": 0, "airings": 0, "channels": 0}


def test_the_interval_follows_hours():
    sid = _source("x", hours=6)
    assert xmltv.XmltvSource().interval_seconds(_row(sid)) == 6 * 3600
    assert xmltv.XmltvSource().interval_seconds({"settings": "{}"}) == 12 * 3600


@pytest.mark.slow
def test_a_huge_file_is_streamed(tmp_path):
    _tuner("1", tvg_id="c1.test")
    path = tmp_path / "huge.xml"
    fx.write_huge(path, megabytes=300, now=NOW + H)
    sid = _source(str(path))
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    ok, detail = _run(sid)
    grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024
    print(f"peak RSS growth: {grew:.0f} MB, {detail}")
    assert ok, detail
    assert grew < 150
    assert db.one("SELECT COUNT(*) n FROM airings WHERE channel_vcn = '1'")["n"] > 1000


def test_gzip_helper_reads_a_bytesio():
    sid = _source()
    data = gzip.compress((fx.HEAD + fx.channel("z", "Z") + "</tv>").encode())
    assert xmltv.parse(io.BytesIO(data), sid, now=NOW)["channels"] == 1


def _link_of(vcn):
    return db.one("SELECT guide_channel_id g, guide_link_by b FROM channels WHERE vcn = ?",
                  (vcn,))


def test_a_name_link_to_a_channel_the_file_dropped_moves_to_the_live_same_name(tmp_path):
    f = tmp_path / "g.xml"
    fx.write(f, fx.channel("east", "KCTV 5") + fx.channel("other", "Other"))
    _tuner("5.1", title="KCTV 5")
    sid = _source(str(f))
    assert _run(sid)[0]
    old = _link_of("5.1")
    assert old["b"] == "name"
    # Upstream hides that entry and lists the same name under a new id.
    fx.write(f, fx.channel("west", "KCTV 5") + fx.channel("other", "Other"))
    assert _run(sid)[0]
    new = _link_of("5.1")
    live = db.one("SELECT id FROM guide_channels WHERE ext_id = 'west'")["id"]
    assert (new["g"], new["b"]) == (live, "name")
    assert db.one("SELECT 1 FROM guide_channels WHERE id = ?", (old["g"],)) is None


def test_a_name_link_with_no_live_match_is_dropped(tmp_path):
    f = tmp_path / "g.xml"
    fx.write(f, fx.channel("east", "KCTV 5") + fx.channel("other", "Other"))
    _tuner("5.1", title="KCTV 5")
    sid = _source(str(f))
    assert _run(sid)[0]
    fx.write(f, fx.channel("other", "Other"))
    assert _run(sid)[0]
    assert tuple(_link_of("5.1")) == (None, None)


def test_an_id_link_to_a_dropped_channel_is_dropped_too(tmp_path):
    f = tmp_path / "g.xml"
    fx.write(f, fx.channel("kctv.us", "KCTV 5") + fx.channel("other", "Other"))
    _tuner("5.1", tvg_id="kctv.us")
    sid = _source(str(f))
    assert _run(sid)[0]
    assert _link_of("5.1")["b"] == "tvg-id"
    fx.write(f, fx.channel("other", "Other"))
    assert _run(sid)[0]
    assert tuple(_link_of("5.1")) == (None, None)


def test_a_hand_set_link_survives_the_channel_leaving_the_file(tmp_path):
    f = tmp_path / "g.xml"
    fx.write(f, fx.channel("east", "KCTV 5") + fx.channel("other", "Other"))
    _tuner("5.1", title="Nothing Alike")
    sid = _source(str(f))
    assert _run(sid)[0]
    east = db.one("SELECT id FROM guide_channels WHERE ext_id = 'east'")["id"]
    linking.set_link("5.1", east)
    fx.write(f, fx.channel("west", "KCTV 5") + fx.channel("other", "Other"))
    assert _run(sid)[0]
    assert tuple(_link_of("5.1")) == (east, "user")


def test_an_empty_feed_does_not_wipe_channels_or_links(tmp_path):
    f = tmp_path / "g.xml"
    fx.write(f, fx.channel("east", "KCTV 5"))
    _tuner("5.1", title="KCTV 5")
    sid = _source(str(f))
    assert _run(sid)[0]
    fx.write(f, "")
    _run(sid)
    assert _link_of("5.1")["g"] is not None
    assert db.one("SELECT 1 FROM guide_channels WHERE ext_id = 'east'")


def test_a_row_kept_for_a_hand_link_is_never_a_rule_target(tmp_path):
    f = tmp_path / "g.xml"
    fx.write(f, fx.channel("east", "KCTV 5") + fx.channel("other", "Other"))
    _tuner("5.1", title="Nothing Alike")
    _tuner("5.2", tvg_id="east", title="KCTV 5")
    sid = _source(str(f))
    assert _run(sid)[0]
    east = db.one("SELECT id FROM guide_channels WHERE ext_id = 'east'")["id"]
    linking.set_link("5.1", east)
    assert _link_of("5.2")["g"] == east
    fx.write(f, fx.channel("west", "KCTV 5") + fx.channel("other", "Other"))
    assert _run(sid)[0]
    west = db.one("SELECT id FROM guide_channels WHERE ext_id = 'west'")["id"]
    assert tuple(_link_of("5.1")) == (east, "user")
    assert tuple(_link_of("5.2")) == (west, "name")
    # With no live match the auto channel goes to No guide, not the dead row.
    fx.write(f, fx.channel("other", "Other"))
    assert _run(sid)[0]
    assert tuple(_link_of("5.2")) == (None, None)
    # The row comes back in the feed: it is a candidate again.
    fx.write(f, fx.channel("east", "KCTV 5") + fx.channel("other", "Other"))
    assert _run(sid)[0]
    assert db.one("SELECT stale FROM guide_channels WHERE id = ?", (east,))["stale"] == 0
    assert _link_of("5.2")["g"] == east
