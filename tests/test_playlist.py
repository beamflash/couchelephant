"""M3U playlists: parsing, numbering, refresh."""
import json
import logging
import os

import httpx
import pytest

from app import db, guides, logring, playlist, reportbuild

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


def test_numbering_rules_in_order(no_plex):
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
    playlist._write_channels(pid)
    live = {r["vcn"] for r in db.query("SELECT vcn FROM playlist_channels")}
    assert {r["vcn"] for r in db.query("SELECT vcn FROM channels WHERE made_by = 'm3u' AND hidden = 0")} <= live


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


def test_a_plex_house_gets_its_playlist_channels():
    assert db.get_setting("plex_url") and db.get_setting("plex_token")
    pid = _add()
    playlist.refresh(pid)
    assert db.one("SELECT count(*) AS n FROM channels WHERE made_by = 'm3u'")["n"] == 5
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


def test_a_removed_entry_is_turned_off_and_its_channel_goes(no_plex, tmp_path):
    f = tmp_path / "p.m3u"
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-name="A",A\nhttp://s/a\n'
                 '#EXTINF:-1 tvg-name="B",B\nhttp://s/b\n'
                 '#EXTINF:-1 tvg-name="C",C\nhttp://s/c\n')
    pid = _add(str(f))
    playlist.refresh(pid)
    b_vcn = _entries(pid)["B"]["vcn"]
    c_vcn = _entries(pid)["C"]["vcn"]
    with db.tx() as c:      # a recording leans on C
        c.execute("INSERT INTO recordings (uid, channel_vcn) VALUES ('u1', ?)", (c_vcn,))
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-name="A",A\nhttp://s/a\n')
    playlist.refresh(pid)
    e = _entries(pid)
    assert e["A"]["enabled"] == 1 and e["B"]["enabled"] == 0
    assert db.one("SELECT 1 FROM channels WHERE vcn = ?", (b_vcn,)) is None
    # Kept for the recording, left out of listings by query; hidden stays the person's.
    assert db.one("SELECT hidden FROM channels WHERE vcn = ?", (c_vcn,))["hidden"] == 0
    assert db.one("SELECT 1 FROM channels c WHERE c.vcn = ? AND NOT " + guides.dead_ch("c."),
                  (c_vcn,)) is None


def test_a_changed_number_leaves_no_ghost_channel(no_plex, tmp_path):
    f = tmp_path / "p.m3u"
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-chno="30",A\nhttp://s/a\n')
    pid = _add(str(f))
    playlist.refresh(pid)
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-chno="31",A\nhttp://s/a\n')
    playlist.refresh(pid)
    assert [r["vcn"] for r in db.query(
        "SELECT vcn FROM channels WHERE made_by = 'm3u' AND hidden = 0")] == ["31"]
    assert db.one("SELECT 1 FROM channels WHERE vcn = '30'") is None


def test_a_user_number_equal_to_an_hdhomerun_number_yields(no_plex):
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, made_by, title) VALUES ('4.1', 'tuner', 'KCTV')")
        c.execute("INSERT INTO channels (vcn, made_by, user_number) VALUES ('1000', 'm3u', '4.1')")
    pid = _add()
    _put(pid, "a", "Mine", vcn="1000")
    playlist.assign_numbers(pid)
    e = _entries(pid)["Mine"]
    assert e["vcn"] == "1000" and e["number_clash"] == 1
    assert db.one("SELECT title FROM channels WHERE vcn = '4.1'")["title"] == "KCTV"


def test_an_empty_download_after_a_good_one_is_a_failure(no_plex, tmp_path):
    f = tmp_path / "p.m3u"
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-name="A",A\nhttp://s/a\n')
    pid = _add(str(f))
    playlist.refresh(pid)
    f.write_text("#EXTM3U\n")
    out = playlist.refresh(pid)
    assert not out["ok"]
    assert db.one("SELECT last_error FROM playlists WHERE id = ?", (pid,))[
        "last_error"] == "The playlist came back empty"
    assert _entries(pid)["A"]["enabled"] == 1
    assert db.one("SELECT count(*) AS n FROM channels")["n"] == 1


def test_numbers_are_compared_in_one_spelling():
    assert playlist._norm("04") == "4" and playlist._norm("4.0") == "4"
    assert playlist._norm("4.1") == "4.1" and playlist._norm("4.10") == "4.10"
    pid = _add()
    _put(pid, "a", "A", number="04")
    _put(pid, "b", "B", number="4.0")
    _put(pid, "c", "C", number="4.1")
    playlist.assign_numbers(pid)
    e = _entries(pid)
    assert e["A"]["vcn"] == "4" and e["C"]["vcn"] == "4.1"
    assert e["B"]["number_clash"] == 1


def test_an_hdhomerun_number_is_matched_across_spellings(no_plex):
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, made_by) VALUES ('4', 'tuner')")
    pid = _add()
    _put(pid, "a", "A", number="04")
    playlist.assign_numbers(pid)
    assert _entries(pid)["A"]["vcn"] == "1000"


def test_a_disabled_entry_holds_no_number():
    pid = _add()
    _put(pid, "a", "Off", number="12", enabled=0)
    _put(pid, "b", "On", number="12")
    playlist.assign_numbers(pid)
    e = _entries(pid)
    assert e["On"]["vcn"] == "12" and e["On"]["number_clash"] == 0


def test_two_refreshes_give_identical_numbers(no_plex, tmp_path):
    f = tmp_path / "p.m3u"
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-chno="5",A\nhttp://s/a\n'
                 '#EXTINF:-1 tvg-chno="5",B\nhttp://s/b\n'
                 '#EXTINF:-1,C\nhttp://s/c\n#EXTINF:-1,D\nhttp://s/d\n')
    pid = _add(str(f))
    playlist.refresh(pid)
    first = {n: (r["vcn"], r["number_clash"]) for n, r in _entries(pid).items()}
    playlist.refresh(pid)
    playlist.refresh(pid)
    assert {n: (r["vcn"], r["number_clash"]) for n, r in _entries(pid).items()} == first
    assert len({v for v, _ in first.values()}) == 4


def _mock(monkeypatch, handler):
    monkeypatch.setattr(playlist, "_transport", httpx.MockTransport(handler))


BODY = '#EXTM3U\n#EXTINF:-1 tvg-name="A",A\nhttp://s/a\n'


def test_headers_and_agent_reach_the_request(monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, text=BODY)
    _mock(monkeypatch, handler)
    pid = _add("http://user:pw@host.example/get.php", user_agent="Agent/1",
               headers=json.dumps({"X-Key": "v"}))
    assert playlist.refresh(pid)["ok"]
    assert seen[0].headers["User-Agent"] == "Agent/1" and seen[0].headers["X-Key"] == "v"


def test_headers_are_not_sent_to_another_host_on_redirect(monkeypatch):
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.host == "host.example":
            return httpx.Response(302, headers={"location": "http://cdn.example/list.m3u"})
        return httpx.Response(200, text=BODY)
    _mock(monkeypatch, handler)
    pid = _add("http://host.example/get.php", user_agent="Agent/1",
               headers=json.dumps({"X-Key": "secret-value"}))
    assert playlist.refresh(pid)["ok"]
    assert seen[0].headers["X-Key"] == "secret-value"
    assert "X-Key" not in seen[1].headers and seen[1].headers["User-Agent"] == "Agent/1"


def test_a_user_number_survives_many_refreshes(no_plex, tmp_path):
    f = tmp_path / "p.m3u"
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-chno="8",A\nhttp://s/a\n'
                 '#EXTINF:-1,B\nhttp://s/b\n')
    pid = _add(str(f))
    playlist.refresh(pid)
    assert _entries(pid)["A"]["vcn"] == "8"
    with db.tx() as c:
        c.execute("UPDATE channels SET user_number = '55' WHERE vcn = '8'")
    seen = []
    for _ in range(5):
        playlist.refresh(pid)
        seen.append(_entries(pid)["A"]["vcn"])
    assert seen == ["55"] * 5
    assert _entries(pid)["A"]["user_number"] == "55"
    assert db.one("SELECT count(*) AS n FROM channels WHERE user_number IS NOT NULL "
                  "AND user_number != ''")["n"] == 0
    assert db.one("SELECT 1 FROM channels WHERE vcn = '8'") is None


def test_headers_follow_an_http_to_https_upgrade_but_not_a_downgrade(monkeypatch):
    assert playlist._same_host("http://h.example/a", "https://h.example/b")
    assert not playlist._same_host("https://h.example/a", "http://h.example/b")
    assert not playlist._same_host("http://h.example:8080/a", "https://h.example/b")
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.scheme == "http":
            return httpx.Response(301, headers={"location": "https://h.example/l.m3u"})
        return httpx.Response(200, text=BODY)
    _mock(monkeypatch, handler)
    pid = _add("http://h.example/l.m3u", headers=json.dumps({"X-Key": "v"}))
    assert playlist.refresh(pid)["ok"]
    assert seen[1].headers["X-Key"] == "v"


def test_a_redirect_loop_gives_up(monkeypatch):
    _mock(monkeypatch, lambda req: httpx.Response(302, headers={"location": "http://host.example/x"}))
    pid = _add("http://host.example/x")
    out = playlist.refresh(pid)
    assert not out["ok"] and "redirect" in out["error"]


def test_the_location_never_appears_in_an_error_or_a_log(monkeypatch, caplog):
    def boom(req):
        raise OSError("failed for http://user:pw@host.example/get.php")
    _mock(monkeypatch, boom)
    caplog.set_level(logging.DEBUG)
    pid = _add("http://user:pw@host.example/get.php")
    out = playlist.refresh(pid)
    row = db.one("SELECT last_error FROM playlists WHERE id = ?", (pid,))
    blob = json.dumps(out) + row["last_error"] + caplog.text
    assert "pw" not in blob and "host.example" not in blob
    assert "playlist List" in caplog.text


def test_a_report_holds_no_playlist_secret(client, caplog):
    loc = "http://anna:hunter2pass@iptv.example/get.php?username=anna&password=hunter2pass"
    stream = "http://edge.example/live/anna/hunter2pass/42.ts"
    pid = _add(loc, headers=json.dumps({"Authorization": "Bearer tok-abcdef123456"}))
    _put(pid, "a", "A")
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET url = ?", (stream,))
    caplog.set_level(logging.INFO)
    logring.install()
    logring.clear()
    logging.getLogger("couchelephant").info("fetched %s then %s with %s", loc, stream,
                                            "Bearer tok-abcdef123456")
    scrub = reportbuild.make_scrubber()
    report = reportbuild.build_report(
        source="web", app={"note": loc}, trigger={"kind": "manual"},
        app_log=logring.recent(),
        server=reportbuild.server_part(scrub), server_note=None,
        message="hi", email="", scrub=scrub)
    out = json.dumps(report)
    for secret in (loc, stream, "hunter2pass", "tok-abcdef123456", "iptv.example"):
        assert secret not in out


@pytest.mark.parametrize("key", ["location", "url"])
def test_playlist_secret_keys_are_scrubbed(key):
    from app.reportscrub import SECRET_SOURCE_KEYS
    assert key in SECRET_SOURCE_KEYS


def _kept_setup():
    pid = _add(name="K")
    _put(pid, "a", "A", number="1000")
    _put(pid, "b", "B", number="1000")
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET enabled = 0 WHERE ext_key = 'b'")
    playlist.assign_numbers(pid)
    playlist._write_channels(pid)
    return pid


def test_an_auto_linked_row_is_deleted_when_its_entry_goes(no_plex):
    pid = _kept_setup()
    with db.tx() as c:
        c.execute("INSERT INTO guide_sources (kind, name) VALUES ('xmltv', 'G')")
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (1, 'g', 'G')")
        c.execute("UPDATE channels SET guide_channel_id = 1, guide_link_by = 'tvg_id' "
                  "WHERE vcn = '1000'")
        c.execute("UPDATE playlist_channels SET enabled = 0 WHERE ext_key = 'a'")
    playlist._write_channels(pid)
    assert db.one("SELECT 1 FROM channels WHERE vcn = '1000'") is None


def test_a_kept_customised_row_is_never_handed_to_another_entry(no_plex):
    pid = _kept_setup()
    a_vcn = _entries(pid)["A"]["vcn"]
    with db.tx() as c:
        c.execute("UPDATE channels SET prefer = 'iptv', hidden = 1 WHERE vcn = ?", (a_vcn,))
        c.execute("UPDATE playlist_channels SET enabled = 0 WHERE ext_key = 'a'")
        c.execute("UPDATE playlist_channels SET enabled = 1 WHERE ext_key = 'b'")
    playlist.assign_numbers(pid)
    playlist._write_channels(pid)
    b = _entries(pid)["B"]
    assert b["vcn"] != a_vcn
    kept = db.one("SELECT * FROM channels WHERE vcn = ?", (a_vcn,))
    assert (kept["prefer"], kept["hidden"]) == ("iptv", 1)
    nb = db.one("SELECT * FROM channels WHERE vcn = ?", (b["vcn"],))
    assert (nb["prefer"], nb["hidden"]) == (None, 0)
    # A comes back and gets its own number and settings again.
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET enabled = 1 WHERE ext_key = 'a'")
    playlist.assign_numbers(pid)
    assert _entries(pid)["A"]["vcn"] == a_vcn


def test_a_web_playlist_only_names_network_streams():
    lines = ["#EXTM3U"]
    for i, u in enumerate(["http://a.example/1", "https://a.example/2", "rtmp://a.example/3",
                           "udp://@1.2.3.4:5", "file:///etc/passwd", "concat:/etc/passwd|x",
                           "subfile,,start,0:/etc/passwd", "tcp://127.0.0.1:22",
                           "/etc/passwd", "pipe:0"]):
        lines += [f"#EXTINF:-1,Ch{i}", u]
    stats = {}
    got = [e["url"] for e in playlist.parse(lines, stats, web=True)]
    assert got == ["http://a.example/1", "https://a.example/2", "rtmp://a.example/3",
                   "udp://@1.2.3.4:5"]
    assert stats["skipped"] == 6


def test_a_file_playlist_may_also_name_plain_paths():
    lines = ["#EXTM3U", "#EXTINF:-1,A", "/media/a.ts", "#EXTINF:-1,B", "file:///etc/passwd",
             "#EXTINF:-1,C", "http://a.example/c"]
    got = [e["url"] for e in playlist.parse(lines, {}, web=False)]
    assert got == ["/media/a.ts", "http://a.example/c"]


def test_big_playlist_tvg_id_shift_preserves_enabled_and_numbers(no_plex, tmp_path):
    """Regression: Dispatcharr shifting tvg-id by 1 after an early channel must
    adopt every existing row in place by stream URL without disabling the lineup."""
    n = playlist.BIG_PLAYLIST + 20
    f = tmp_path / "disp.m3u"

    def write_m3u(shift: int, drop_idx: int | None = None):
        out = ["#EXTM3U"]
        for i in range(n):
            if i == drop_idx:
                continue
            num = 1000 + i + (shift if i >= 5 else 0)
            grp = "US| NEWS" if i % 2 == 0 else "US| SPORT"
            out.append(f'#EXTINF:-1 tvg-id="{num}" tvg-chno="{num}" group-title="{grp}",Ch {i}')
            out.append(f"http://172.25.1.12:9191/proxy/ts/stream/uuid-{i}")
        f.write_text("\n".join(out) + "\n")

    write_m3u(shift=0)
    pid = _add(str(f))
    playlist.refresh(pid)
    # Big new playlist starts off; user turns on every channel and sets a custom number.
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET enabled = 1 WHERE playlist_id = ?", (pid,))
        c.execute("UPDATE playlist_channels SET user_number = '777' WHERE name = 'Ch 10'")
    playlist.assign_numbers(pid)
    playlist._write_channels(pid)
    assert db.one("SELECT count(*) FROM channels WHERE made_by = 'm3u'")[0] == n

    # Drop Ch 5 and shift every subsequent tvg-id/tvg-chno down by 1.
    write_m3u(shift=-1, drop_idx=5)
    out = playlist.refresh(pid)
    assert out["ok"] and out["clashes"] == 0
    # Zero duplicate rows created; every remaining channel stays enabled.
    assert db.one("SELECT count(*) FROM playlist_channels WHERE playlist_id = ?", (pid,))[0] == n
    assert db.one("SELECT count(*) FROM playlist_channels WHERE playlist_id = ? AND enabled = 1",
                  (pid,))[0] == n - 1
    assert db.one("SELECT count(*) FROM channels WHERE made_by = 'm3u' AND shown = 1")[0] == n - 1
    # Custom number on shifted row survives in place.
    ch10 = db.one("SELECT vcn, user_number, enabled FROM playlist_channels WHERE name = 'Ch 10'")
    assert (ch10["vcn"], ch10["user_number"], ch10["enabled"]) == ("777", "777", 1)
    # Truly removed Ch 5 is disabled.
    assert db.one("SELECT enabled FROM playlist_channels WHERE name = 'Ch 5'")[0] == 0


def test_refresh_adopts_by_name_and_group_when_url_and_tvg_id_both_rotate(no_plex, tmp_path):
    f = tmp_path / "rot.m3u"
    f.write_text(
        '#EXTM3U\n'
        '#EXTINF:-1 tvg-id="100" tvg-chno="100" group-title="News",MSNBC\nhttp://old.example/1.ts\n'
        '#EXTINF:-1 tvg-id="101" tvg-chno="101" group-title="News",CNN\nhttp://old.example/2.ts\n'
    )
    pid = _add(str(f))
    playlist.refresh(pid)
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET user_number = '500' WHERE name = 'MSNBC'")
        c.execute("UPDATE playlist_channels SET enabled = 0 WHERE name = 'CNN'")
    playlist.assign_numbers(pid)
    playlist._write_channels(pid)

    # Rotate stream host AND tvg-id at the same time.
    f.write_text(
        '#EXTM3U\n'
        '#EXTINF:-1 tvg-id="200" tvg-chno="200" group-title="News",MSNBC\nhttp://new.example/1.ts\n'
        '#EXTINF:-1 tvg-id="201" tvg-chno="201" group-title="News",CNN\nhttp://new.example/2.ts\n'
    )
    out = playlist.refresh(pid)
    assert out["ok"]
    assert db.one("SELECT count(*) FROM playlist_channels WHERE playlist_id = ?", (pid,))[0] == 2
    msnbc = db.one("SELECT enabled, vcn, user_number, url FROM playlist_channels WHERE name = 'MSNBC'")
    cnn = db.one("SELECT enabled, url FROM playlist_channels WHERE name = 'CNN'")
    assert (msnbc["enabled"], msnbc["vcn"], msnbc["user_number"]) == (1, "500", "500")
    assert msnbc["url"] == "http://new.example/1.ts"
    # User's disabled choice on CNN stays disabled.
    assert (cnn["enabled"], cnn["url"]) == (0, "http://new.example/2.ts")


def test_big_playlist_new_channels_inherit_enabled_groups(no_plex, tmp_path):
    n = playlist.BIG_PLAYLIST + 10
    f = tmp_path / "grp.m3u"
    lines = ["#EXTM3U"]
    for i in range(n):
        grp = "KeepOn" if i < 20 else "KeepOff"
        lines.append(f'#EXTINF:-1 tvg-id="id{i}" group-title="{grp}",Ch {i}')
        lines.append(f"http://s.example/{i}")
    f.write_text("\n".join(lines) + "\n")
    pid = _add(str(f))
    playlist.refresh(pid)
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET enabled = 1 WHERE group_title = 'KeepOn'")
    playlist.assign_numbers(pid)
    playlist._write_channels(pid)

    # Add one new channel to KeepOn and one new channel to KeepOff.
    lines += [
        '#EXTINF:-1 tvg-id="new_on" group-title="KeepOn",New On', "http://s.example/new_on",
        '#EXTINF:-1 tvg-id="new_off" group-title="KeepOff",New Off', "http://s.example/new_off",
    ]
    f.write_text("\n".join(lines) + "\n")
    assert playlist.refresh(pid)["ok"]
    assert db.one("SELECT enabled FROM playlist_channels WHERE name = 'New On'")[0] == 1
    assert db.one("SELECT enabled FROM playlist_channels WHERE name = 'New Off'")[0] == 0


def test_refresh_prefers_enabled_row_over_stale_disabled_key_collision(no_plex, tmp_path):
    f = tmp_path / "dup.m3u"
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-id="2057" tvg-chno="2057" group-title="News",MSNBC\nhttp://s/msnbc\n')
    pid = _add(str(f))
    playlist.refresh(pid)
    # Seed a stale disabled duplicate that already holds the ext_key for tvg-id=2056.
    target_key = next(playlist.parse([
        "#EXTM3U",
        '#EXTINF:-1 tvg-id="2056" tvg-chno="2056" group-title="News",MSNBC',
        "http://s/msnbc",
    ]))["ext_key"]
    with db.tx() as c:
        c.execute(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, tvg_id, group_title, url, enabled) "
            "VALUES (?, ?, 'MSNBC', '2056', 'News', 'http://s/msnbc', 0)",
            (pid, target_key),
        )
    f.write_text('#EXTM3U\n#EXTINF:-1 tvg-id="2056" tvg-chno="2056" group-title="News",MSNBC\nhttp://s/msnbc\n')
    out = playlist.refresh(pid)
    assert out["ok"]
    enabled = db.query("SELECT id, vcn, tvg_id, ext_key FROM playlist_channels WHERE playlist_id = ? AND enabled = 1", (pid,))
    assert len(enabled) == 1
    assert enabled[0]["tvg_id"] == "2056" and enabled[0]["vcn"] == "2056"


def test_a_number_shared_by_a_161_handover_stays_with_the_live_channel(no_plex):
    """1.5.61 left a switched-off entry on the number it handed on. The live,
    starred channel keeps it; the switched-off entry lets go."""
    pid = _add(name="P", location="x")
    _put(pid, "x", "Old", number=105, vcn="105", enabled=0)
    _put(pid, "y", "New", number=105, vcn="105", enabled=1)
    _put(pid, "z", "Other", number=106, vcn="106", enabled=1)
    with db.tx() as c:
        for vcn, title in (("105", "New"), ("106", "Other")):
            c.execute("INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, "
                      "playlist_id, updated_at) VALUES (?, ?, ?, 'm3u', 'm3u', ?, 0)",
                      (vcn, title[0], title, pid))
        c.execute("INSERT INTO favorite_channels (vcn) VALUES ('105')")
    playlist.assign_numbers(pid)
    e = _entries(pid)
    assert (e["New"]["vcn"], e["New"]["number_clash"]) == ("105", 0)
    assert e["Old"]["vcn"] is None
    assert db.one("SELECT 1 FROM favorite_channels WHERE vcn = '105'") is not None
