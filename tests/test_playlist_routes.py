"""Settings routes for playlists and the channel number rules around them."""
import json
import os
import time

from app import db, guides

SAMPLE = os.path.join(os.path.dirname(__file__), "data", "sample.m3u")


def _add(client, **kw):
    data = {"name": "Mine", "location": SAMPLE, "hours": "12", "max_streams": "2", **kw}
    return client.post("/api/playlists", data=data)


def test_add_list_and_edit_never_show_the_location(client, no_plex):
    r = _add(client, headers="Authorization: Bearer topsecret1")
    assert r.status_code == 200, r.text
    p = r.json()["playlist"]
    assert set(p) >= {"id", "name", "enabled", "hours", "max_streams", "user_agent",
                      "header_names", "number_start", "number_from_name", "last_ok_at",
                      "last_error", "channels", "total"}
    assert p["channels"] == 5 and p["total"] == 5
    assert p["header_names"] == ["Authorization"]
    got = client.get("/api/playlists")
    for body in (r.text, got.text):
        assert SAMPLE not in body and "topsecret1" not in body and "stream.example" not in body
    e = client.post(f"/api/playlists/{p['id']}", data={
        "name": "Renamed", "max_streams": "3", "hours": "6", "user_agent": "VLC",
        "number_start": "3000", "number_from_name": "1", "location": ""})
    assert e.json()["playlist"]["name"] == "Renamed"
    assert e.json()["playlist"]["max_streams"] == 3
    box = db.one("SELECT * FROM tuner_boxes WHERE kind = 'm3u'")
    assert (box["name"], box["tuner_count"]) == ("Renamed", 3)
    assert db.one("SELECT location FROM playlists")["location"] == SAMPLE


def test_a_bad_location_is_a_plain_400_and_saves_nothing(client, no_plex, tmp_path):
    r = client.post("/api/playlists", data={"name": "X", "location": str(tmp_path / "secret-dir" / "n.m3u")})
    assert r.status_code == 400 and r.json()["ok"] is False
    assert "secret-dir" not in r.text
    assert db.query("SELECT * FROM playlists") == []
    assert db.query("SELECT * FROM tuner_boxes WHERE kind = 'm3u'") == []


def test_a_plex_house_can_add_one(client, plex_url):
    r = _add(client)
    assert r.status_code == 200, r.text
    assert len(db.query("SELECT * FROM playlists")) == 1
    assert "Add a playlist" in client.get("/partial/settings").text


def test_admin_only(client, no_plex, monkeypatch):
    from app.routes import settings
    monkeypatch.setattr(settings, "_may_change", lambda request: False)
    for r in (client.get("/api/playlists"), _add(client),
              client.post("/api/playlists/1", data={"name": "x"}),
              client.post("/api/playlists/1/refresh"),
              client.get("/api/playlists/1/groups"),
              client.post("/api/playlists/1/groups", data={"group": "News", "enabled": "0"}),
              client.get("/api/playlists/1/remove-preview"),
              client.request("DELETE", "/api/playlists/1", data={"confirm": "1"})):
        assert r.status_code == 403


def test_refresh_during_a_guide_run_is_a_409(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    guides.RUN_LOCK.acquire()
    try:
        assert client.post(f"/api/playlists/{pid}/refresh").status_code == 409
    finally:
        guides.RUN_LOCK.release()
    assert client.post(f"/api/playlists/{pid}/refresh").json()["ok"] is True


def test_groups_turn_off_and_on_and_numbers_stay_steady(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    before = {r["name"]: r["vcn"] for r in db.query(
        "SELECT name, vcn FROM playlist_channels WHERE enabled = 1")}
    g = client.get(f"/api/playlists/{pid}/groups").json()
    assert {x["group"]: x["total"] for x in g["groups"]}["News"] == 1
    assert "http" not in json.dumps(g)
    r = client.post(f"/api/playlists/{pid}/groups", data={"group": "News", "enabled": "0"})
    assert r.json()["ok"] is True
    assert db.one("SELECT enabled FROM playlist_channels WHERE name = 'News One HD'")["enabled"] == 0
    client.post(f"/api/playlists/{pid}/groups", data={"group": "News", "enabled": "1"})
    after = {r["name"]: r["vcn"] for r in db.query(
        "SELECT name, vcn FROM playlist_channels WHERE enabled = 1")}
    assert after == before
    eid = db.one("SELECT id FROM playlist_channels WHERE name = 'Comedy'")["id"]
    client.post(f"/api/playlists/{pid}/groups", data={"entry": str(eid), "enabled": "0"})
    assert db.one("SELECT 1 FROM channels WHERE call_sign = 'Comedy'") is None
    ch = client.get(f"/api/playlists/{pid}/groups?group=News").json()["channels"]
    assert ch[0]["name"] == "News One HD" and "url" not in ch[0]


def test_a_user_number_goes_on_the_entry_and_antenna_numbers_are_refused(client, no_plex, tuner):
    _add(client)
    row = db.one("SELECT * FROM playlist_channels WHERE name = 'News One HD'")
    r = client.post(f"/api/channels/{row['vcn']}", data={"number": "88"})
    assert r.status_code == 200, r.text
    e = db.one("SELECT * FROM playlist_channels WHERE id = ?", (row["id"],))
    assert (e["user_number"], e["vcn"]) == ("88", "88")
    assert db.one("SELECT user_number FROM channels WHERE vcn = '88'")["user_number"] is None
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, call_sign, title, made_by) VALUES "
                  "('5.1', 'KABC', 'KABC', NULL)")
    r = client.post("/api/channels/88", data={"number": "5.1"})
    assert r.status_code == 400 and r.json()["error"] == "Channel 5.1 is your antenna's."
    assert db.one("SELECT user_number FROM playlist_channels WHERE id = ?",
                  (row["id"],))["user_number"] == "88"


def test_channels_list_marks_a_clash_and_the_kind(client, no_plex):
    _add(client)
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET number_clash = 1 WHERE name = 'News One HD'")
    chans = {c["title"]: c for c in client.get("/api/channels").json()["channels"]}
    assert chans["News One HD"]["clash"] is True and chans["News One HD"]["iptv"] is True
    assert chans["Comedy"]["clash"] is False


def test_remove_shows_counts_then_purges(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    p = client.get(f"/api/playlists/{pid}/remove-preview").json()
    assert p["ok"] and p["channels"] == 5 and "5 channels" in p["text"]
    assert p["recordings_stay"] == 0
    assert SAMPLE not in json.dumps(p)
    assert client.delete(f"/api/playlists/{pid}").status_code == 400
    r = client.request("DELETE", f"/api/playlists/{pid}", data={"confirm": "1"})
    assert r.json()["ok"] is True
    assert db.query("SELECT * FROM playlists") == []
    assert db.query("SELECT * FROM playlist_channels") == []
    assert db.query("SELECT * FROM tuner_boxes WHERE kind = 'm3u'") == []
    assert db.query("SELECT * FROM channels WHERE made_by = 'm3u'") == []


def test_disabling_turns_the_tuner_row_off(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    client.post(f"/api/playlists/{pid}", data={"enabled": "0"})
    assert db.one("SELECT enabled FROM tuner_boxes WHERE kind = 'm3u'")["enabled"] == 0
    client.post(f"/api/playlists/{pid}", data={"enabled": "1"})
    assert db.one("SELECT enabled FROM tuner_boxes WHERE kind = 'm3u'")["enabled"] == 1


def test_the_tv_api_will_not_toggle_or_remove_a_playlist_row(client, no_plex):
    _add(client)
    bid = db.one("SELECT id FROM tuner_boxes WHERE kind = 'm3u'")["id"]
    for r in (client.post(f"/api/tv/tuners/{bid}", data={"enabled": "0"}),
              client.delete(f"/api/tv/tuners/{bid}")):
        assert r.status_code == 400
        assert r.json()["error"] == "Change playlists in Settings, Channel sources, IPTV playlists."
    assert "added by address" not in json.dumps(client.get("/api/tv/tuners").json())
    box = client.get("/api/tv/tuners").json()["boxes"][0]
    assert box["kind"] == "m3u" and box["address"] == ""


def test_prefer_kind_is_saved(client, no_plex):
    assert client.post("/api/prefer-kind", data={"kind": "iptv"}).json()["ok"] is True
    assert db.get_setting("prefer_kind") == "iptv"
    assert client.post("/api/prefer-kind", data={"kind": "zzz"}).status_code == 400


def test_a_due_playlist_is_refreshed_by_the_guide_loop(client, no_plex):
    pid = _add(client, hours="1").json()["playlist"]["id"]
    with db.tx() as c:
        c.execute("UPDATE playlists SET last_ok_at = 1 WHERE id = ?", (pid,))
        c.execute("DELETE FROM playlist_channels")
    guides.run_due()
    assert db.one("SELECT COUNT(*) AS n FROM playlist_channels")["n"] == 5


def test_a_plex_house_settings_has_the_playlist_block(client, plex_url):
    html = client.get("/partial/settings").text
    assert "plstlist" in html and "plstadd" in html


def test_a_no_plex_house_settings_has_the_playlist_block(client, no_plex):
    html = client.get("/partial/settings").text
    assert "plstlist" in html and "preferkind" in html


def _channel_seen(client, vcn):
    return any(c["vcn"] == vcn for c in client.get("/api/channels").json()["channels"])


def test_a_disabled_playlist_hides_its_channels_everywhere(client, no_plex):
    import time
    pid = _add(client).json()["playlist"]["id"]
    vcn = db.one("SELECT vcn FROM playlist_channels WHERE name = 'News One HD'")["vcn"]
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title) VALUES ('xmltv:1:a', 'Show')")
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) "
                  "VALUES (?, 'xmltv:1:a', ?, ?, ?)", (f"xmltv:1:a#{vcn}@{now}", vcn, now, now + 900))
    assert _channel_seen(client, vcn)
    nums = {r["name"]: r["vcn"] for r in db.query("SELECT name, vcn FROM playlist_channels")}
    client.post(f"/api/playlists/{pid}", data={"enabled": "0"})
    assert not _channel_seen(client, vcn)
    assert "News One HD" not in client.get("/api/tv/settings/channels").text
    # Hidden by the query, not by a rewrite of the row.
    assert db.one("SELECT hidden FROM channels WHERE vcn = ?", (vcn,))["hidden"] == 0
    assert "News One HD" not in client.get("/api/grid").text
    client.post(f"/api/playlists/{pid}", data={"enabled": "1"})
    assert _channel_seen(client, vcn)
    assert {r["name"]: r["vcn"] for r in db.query(
        "SELECT name, vcn FROM playlist_channels")} == nums


def test_a_failed_address_change_saves_nothing(client, no_plex, tmp_path):
    pid = _add(client).json()["playlist"]["id"]
    before = dict(db.one("SELECT * FROM playlists WHERE id = ?", (pid,)))
    r = client.post(f"/api/playlists/{pid}", data={
        "name": "Other", "max_streams": "9", "hours": "99",
        "location": str(tmp_path / "nope.m3u")})
    assert r.status_code == 400
    assert dict(db.one("SELECT * FROM playlists WHERE id = ?", (pid,))) == before
    box = db.one("SELECT * FROM tuner_boxes WHERE kind = 'm3u'")
    assert (box["name"], box["tuner_count"]) == ("Mine", 2)


def test_remove_counts_every_entry_and_only_finished_recordings_stay(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    vcn = db.one("SELECT vcn FROM playlist_channels WHERE name = 'Comedy'")["vcn"]
    client.post(f"/api/playlists/{pid}/groups", data={"entry": str(
        db.one("SELECT id FROM playlist_channels WHERE name = 'Comedy'")["id"]), "enabled": "0"})
    with db.tx() as c:
        for i, st in enumerate(("finished", "failed", "recording")):
            c.execute("INSERT INTO recordings (uid, kind, state, title, channel_vcn) VALUES "
                      "(?, 'recording', ?, 'T', ?)", (f"r{i}", st, vcn))
    p = client.get(f"/api/playlists/{pid}/remove-preview").json()
    assert p["channels"] == 5
    assert p["recordings_stay"] == 1


def test_a_due_playlist_makes_the_loop_run_passes(client, no_plex):
    pid = _add(client, hours="1").json()["playlist"]["id"]
    with db.tx() as c:
        c.execute("UPDATE playlists SET last_ok_at = 1 WHERE id = ?", (pid,))
    done = guides.run_due()
    assert any(ok for _id, ok, _d in done)


def _vcn(name):
    return db.one("SELECT vcn FROM playlist_channels WHERE name = ?", (name,))["vcn"]


def test_a_channel_the_user_hid_stays_hidden_through_refreshes(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    a = _vcn("News One HD")
    client.post(f"/api/channels/{a}", data={"hidden": "1"})
    client.post(f"/api/playlists/{pid}/refresh")
    client.post(f"/api/playlists/{pid}/refresh")
    assert db.one("SELECT hidden FROM channels WHERE vcn = ?", (a,))["hidden"] == 1


def test_disable_then_enable_keeps_what_the_user_set(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    a, b = _vcn("News One HD"), _vcn("Comedy")
    client.post(f"/api/channels/{a}", data={"hidden": "1"})
    client.post(f"/api/channels/{b}", data={"prefer": "iptv"})
    with db.tx() as c:
        c.execute("UPDATE channels SET custom_logo = '/x/logo.png', "
                  "language_override = 'es' WHERE vcn = ?", (b,))
        c.execute("INSERT INTO guide_sources (kind, name) VALUES ('xmltv', 'G')")
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (1, 'g', 'G')")
        c.execute("UPDATE channels SET guide_channel_id = 1, guide_link_by = 'user' "
                  "WHERE vcn = ?", (b,))
    client.post(f"/api/playlists/{pid}", data={"enabled": "0"})
    client.post(f"/api/playlists/{pid}", data={"enabled": "1"})
    assert db.one("SELECT hidden FROM channels WHERE vcn = ?", (a,))["hidden"] == 1
    got = db.one("SELECT * FROM channels WHERE vcn = ?", (b,))
    assert (got["hidden"], got["prefer"], got["custom_logo"], got["language_override"],
            got["guide_channel_id"]) == (0, "iptv", "/x/logo.png", "es", 1)
    assert _channel_seen(client, b) and not any(
        c["vcn"] == a and not c["hidden"] for c in client.get("/api/channels").json()["channels"])


def test_a_disabled_playlist_is_absent_from_every_listing(client, no_plex):
    import time
    pid = _add(client).json()["playlist"]["id"]
    vcn = _vcn("News One HD")
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title) VALUES ('xmltv:1:a', 'Show')")
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) "
                  "VALUES (?, 'xmltv:1:a', ?, ?, ?)", (f"xmltv:1:a#{vcn}@{now}", vcn, now, now + 900))
    urls = ("/api/channels", "/api/grid", "/api/tv/guide", "/api/record/options",
            "/api/tv/record/options", "/api/tv/settings/channels")
    on = {u: client.get(u).text for u in urls}
    assert "News One HD" in on["/api/channels"]
    client.post(f"/api/playlists/{pid}", data={"enabled": "0"})
    for u in urls:
        assert "News One HD" not in client.get(u).text, u
    assert client.post(f"/api/channels/{vcn}", data={"hidden": "1"}).json()["error"] == \
        "Turn on its playlist first."
    assert client.post(f"/api/channels/{vcn}", data={"hidden": "1"}).status_code == 400


def test_shown_uses_the_vcn_index_on_playlist_channels():
    plan = " ".join(r[3] for r in db.connect().execute(
        "EXPLAIN QUERY PLAN SELECT 1 FROM airings a WHERE " + guides.HIDDEN_CH))
    assert "SCAN pc" not in plan and "SCAN playlist_channels" not in plan, plan


def test_the_playlist_error_only_when_no_enabled_playlist_holds_it(client, no_plex):
    a = _add(client).json()["playlist"]["id"]
    vcn = _vcn("News One HD")
    client.post(f"/api/playlists/{a}", data={"enabled": "0"})
    # A second, enabled playlist also holds that number.
    with db.tx() as c:
        c.execute("INSERT INTO playlists (name, location, enabled) VALUES ('Two', 'x', 1)")
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, vcn, enabled) "
                  "VALUES (2, 'z', 'Z', 'http://s/z', ?, 1)", (vcn,))
    r = client.post(f"/api/channels/{vcn}", data={"hidden": "1"})
    assert r.status_code == 200


def test_sources_and_smart_rule_lists_leave_out_hidden_and_disabled(client, no_plex):
    pid = _add(client).json()["playlist"]["id"]
    a, b = _vcn("News One HD"), _vcn("Comedy")
    client.post(f"/api/channels/{a}", data={"hidden": "1"})
    def seen():
        s = [c["vcn"] for c in client.get("/api/sources").json()["channels"]]
        o = client.get("/api/rules/options").text
        return s, o
    s, o = seen()
    assert a not in s and b in s
    client.post(f"/api/playlists/{pid}", data={"enabled": "0"})
    s, o = seen()
    assert b not in s


def test_a_new_playlist_does_not_inherit_a_deleted_ones_channel_settings(client, no_plex):
    a = _add(client, name="A").json()["playlist"]["id"]
    vcn = _vcn("News One HD")
    client.post(f"/api/channels/{vcn}", data={"hidden": "1", "prefer": "iptv"})
    client.request("DELETE", f"/api/playlists/{a}", data={"confirm": "1"})
    b = _add(client, name="B").json()["playlist"]["id"]
    row = db.one("SELECT * FROM channels WHERE vcn = ?", (_vcn("News One HD"),))
    assert (row["hidden"], row["prefer"]) == (0, None)
    assert b


def test_a_deleted_playlists_referenced_channel_is_kept_out_of_sight(client, no_plex):
    a = _add(client, name="A").json()["playlist"]["id"]
    vcn = _vcn("News One HD")
    client.post(f"/api/channels/{vcn}", data={"hidden": "1", "prefer": "iptv"})
    client.post(f"/api/channels/{vcn}", data={"hidden": "0"})
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid, kind, state, title, channel_vcn) VALUES "
                  "('r1', 'recording', 'finished', 'Kept show', ?)", (vcn,))
    client.request("DELETE", f"/api/playlists/{a}", data={"confirm": "1"})
    row = db.one("SELECT * FROM channels WHERE vcn = ?", (vcn,))
    assert row is not None and row["made_by"] == "m3u"
    for u in ("/api/channels", "/api/grid", "/api/record/options", "/api/sources"):
        assert "News One HD" not in client.get(u).text, u
    assert "Kept show" in client.get("/api/tv/recordings").text
    _add(client, name="B")
    new = _vcn("News One HD")
    assert new != vcn
    got = db.one("SELECT * FROM channels WHERE vcn = ?", (new,))
    assert (got["prefer"], got["hidden"]) == (None, 0)
    assert db.one("SELECT prefer FROM channels WHERE vcn = ?", (vcn,))["prefer"] == "iptv"


def _write(path, names, chno=True):
    """A playlist file: each channel asks for number 50 + its index."""
    path.write_text("#EXTM3U\n" + "".join(
        f'#EXTINF:-1 {f"tvg-chno=\"{50 + i}\" " if chno else ""}group-title="G",{n}\n'
        f"http://s.example/{n.replace(' ', '')}.ts\n" for i, n in enumerate(names)))


def _nums():
    return {r["name"]: r["vcn"] for r in db.query(
        "SELECT name, vcn FROM playlist_channels WHERE enabled = 1")}


def _wait(ok, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ok():
            return
        time.sleep(0.05)
    assert ok()


def _https(client):
    client.headers["X-Forwarded-Proto"] = "https"
    return client


def test_ignore_numbers_count_up_from_n_in_file_order_and_stay_stable(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta", "Gamma"])
    r = client.post("/api/playlists", data={
        "name": "P", "location": str(f), "ignore_tvg_chno": "1", "number_start": "300"})
    assert r.status_code == 200, r.text
    p = r.json()["playlist"]
    assert p["ignore_tvg_chno"] is True and p["number_start"] == 300
    assert _nums() == {"Alpha": "300", "Beta": "301", "Gamma": "302"}
    # Beta leaves and Delta arrives at the top of the file: Alpha and Gamma keep
    # their numbers, Delta goes after the highest held, never into Beta's 301.
    _write(f, ["Delta", "Alpha", "Gamma"])
    assert client.post(f"/api/playlists/{p['id']}/refresh").json()["ok"]
    assert _nums() == {"Alpha": "300", "Gamma": "302", "Delta": "303"}


def test_ignore_needs_a_start_number(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha"])
    r = client.post("/api/playlists", data={"name": "P", "location": str(f),
                                            "ignore_tvg_chno": "1"})
    assert r.status_code == 400 and "start at" in r.json()["error"]
    assert db.query("SELECT * FROM playlists") == []


def test_ignore_on_off_on_renumbers_each_time(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta", "Gamma"])
    pid = client.post("/api/playlists", data={"name": "P", "location": str(f)}
                      ).json()["playlist"]["id"]
    assert _nums() == {"Alpha": "50", "Beta": "51", "Gamma": "52"}
    on = client.post(f"/api/playlists/{pid}", data={"ignore_tvg_chno": "1",
                                                    "number_start": "700"})
    assert on.status_code == 200, on.text
    assert _nums() == {"Alpha": "700", "Beta": "701", "Gamma": "702"}
    client.post(f"/api/playlists/{pid}", data={"ignore_tvg_chno": "0"})
    assert _nums() == {"Alpha": "50", "Beta": "51", "Gamma": "52"}
    client.post(f"/api/playlists/{pid}", data={"ignore_tvg_chno": "1", "number_start": "10"})
    assert _nums() == {"Alpha": "10", "Beta": "11", "Gamma": "12"}
    # Changing N alone moves the whole run too.
    client.post(f"/api/playlists/{pid}", data={"number_start": "20"})
    assert _nums() == {"Alpha": "20", "Beta": "21", "Gamma": "22"}


def test_ignore_a_manual_number_wins_and_others_skip_it(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta", "Gamma"])
    pid = client.post("/api/playlists", data={
        "name": "P", "location": str(f), "ignore_tvg_chno": "1", "number_start": "100"}
    ).json()["playlist"]["id"]
    assert client.post("/api/channels/101", data={"number": "100"}).status_code == 200
    # Beta now holds 100 by hand; Alpha moves on to the next free number.
    assert _nums()["Beta"] == "100" and _nums()["Alpha"] != "100"
    client.post(f"/api/playlists/{pid}/refresh")
    assert _nums()["Beta"] == "100"
    assert len(set(_nums().values())) == 3


def test_ignore_skips_numbers_other_sources_hold(client, no_plex, tmp_path):
    _https(client)
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, call_sign, title) VALUES ('101', 'KANT', 'KANT')")
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta", "Gamma"])
    client.post("/api/playlists", data={
        "name": "P", "location": str(f), "ignore_tvg_chno": "1", "number_start": "100"})
    assert _nums() == {"Alpha": "100", "Beta": "102", "Gamma": "103"}
    assert db.one("SELECT COALESCE(SUM(number_clash), 0) AS n FROM playlist_channels")["n"] == 0


def _lean_on(vcn):
    """A star, a pass, a booking and a recording on one number."""
    with db.tx() as c:
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES (?, 1)", (vcn,))
        c.execute("INSERT INTO our_grabs (airing_id, channel_vcn) VALUES ('a1', ?)", (vcn,))


def test_a_removed_channels_number_is_not_reused_ignore_and_auto(client, no_plex, tmp_path):
    _https(client)
    for extra in ({"ignore_tvg_chno": "1", "number_start": "300"}, {}):
        with db.tx() as c:
            for t in ("playlists", "playlist_channels", "channels", "favorite_channels",
                      "our_grabs"):
                c.execute(f"DELETE FROM {t}")
        f = tmp_path / "l.m3u"
        _write(f, ["Alpha", "Beta", "Gamma"], chno=False)
        pid = client.post("/api/playlists", data={"name": "P", "location": str(f), **extra}
                          ).json()["playlist"]["id"]
        beta = _nums()["Beta"]
        _lean_on(beta)
        _write(f, ["Alpha", "Gamma", "Delta"], chno=False)
        assert client.post(f"/api/playlists/{pid}/refresh").json()["ok"]
        got = _nums()
        assert got["Delta"] != beta and beta not in got.values()
        assert db.one("SELECT 1 FROM favorite_channels WHERE vcn = ?", (beta,))
        assert db.one("SELECT 1 FROM our_grabs WHERE channel_vcn = ?", (beta,))


def test_a_mode_change_carries_every_setting_with_the_channel(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta", "Gamma", "Delta"])   # asks for 50, 51, 52, 53
    pid = client.post("/api/playlists", data={"name": "P", "location": str(f)}
                      ).json()["playlist"]["id"]
    n = _nums()
    star, hide, passed, booked = n["Alpha"], n["Beta"], n["Gamma"], n["Delta"]
    with db.tx() as c:
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES (?, 1)", (star,))
        c.execute("UPDATE channels SET hidden = 1, prefer = 'm3u', custom_logo = 'x' "
                  "WHERE vcn = ?", (hide,))
        c.execute("INSERT INTO passes (kind, channels) VALUES ('team', ?)", (db.js([passed]),))
        c.execute("INSERT INTO our_grabs (airing_id, channel_vcn) VALUES ('a1', ?)", (booked,))
        c.execute("INSERT INTO multiview_layouts (name, channels, created_at, updated_at) "
                  "VALUES ('L', ?, 1, 1)", (db.js([star, booked]),))

    def check(want):
        n = _nums()
        a, b, g, d = (n[k] for k in ("Alpha", "Beta", "Gamma", "Delta"))
        assert [a, b, g, d] == want
        assert db.one("SELECT 1 FROM favorite_channels WHERE vcn = ?", (a,))
        assert db.one("SELECT COUNT(*) AS n FROM favorite_channels")["n"] == 1
        h = db.one("SELECT * FROM channels WHERE vcn = ?", (b,))
        assert (h["hidden"], h["prefer"], h["custom_logo"]) == (1, "m3u", "x")
        assert db.query("SELECT 1 FROM channels WHERE hidden = 1 AND vcn != ?", (b,)) == []
        assert db.unjs(db.one("SELECT channels FROM passes")["channels"], []) == [g]
        assert db.one("SELECT channel_vcn FROM our_grabs")["channel_vcn"] == d
        assert db.unjs(db.one("SELECT channels FROM multiview_layouts")["channels"], []) == [a, d]

    check(["50", "51", "52", "53"])
    assert client.post(f"/api/playlists/{pid}", data={
        "ignore_tvg_chno": "1", "number_start": "700"}).status_code == 200
    check(["700", "701", "702", "703"])
    client.post(f"/api/playlists/{pid}", data={"ignore_tvg_chno": "0"})
    check(["50", "51", "52", "53"])


def test_turning_ignore_on_reads_the_file_order_first(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta"])
    pid = client.post("/api/playlists", data={"name": "P", "location": str(f)}
                      ).json()["playlist"]["id"]
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET position = NULL")
    _write(f, ["Beta", "Alpha"])
    client.post(f"/api/playlists/{pid}", data={"ignore_tvg_chno": "1", "number_start": "10"})
    assert _nums() == {"Beta": "10", "Alpha": "11"}


def test_ignore_turned_on_while_a_refresh_runs_renumbers_once_it_ends(
        client, no_plex, tmp_path):
    """The file order could not be read (a refresh held the lock), so the
    numbers stand in for now, and the read waits for that refresh to end and
    puts them in file order once. Nothing is dropped."""
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta"])
    pid = client.post("/api/playlists", data={"name": "P", "location": str(f)}
                      ).json()["playlist"]["id"]
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET position = NULL")
    _write(f, ["Beta", "Alpha"])
    assert guides.RUN_LOCK.acquire(blocking=False)
    try:
        client.post(f"/api/playlists/{pid}", data={"ignore_tvg_chno": "1", "number_start": "10"})
        assert _nums() == {"Alpha": "10", "Beta": "11"}
        assert db.one("SELECT numbers_applied FROM playlists WHERE id = ?", (pid,))[0] != "1:10"
    finally:
        guides.RUN_LOCK.release()
    # No refresh asked for: the waiting read runs as soon as the lock is free.
    _wait(lambda: _nums() == {"Beta": "10", "Alpha": "11"})
    assert db.one("SELECT numbers_applied FROM playlists WHERE id = ?", (pid,))[0] == "1:10"
    client.post(f"/api/playlists/{pid}/refresh")
    assert _nums() == {"Beta": "10", "Alpha": "11"}


def _star(vcn):
    with db.tx() as c:
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES (?, 1)", (vcn,))


def test_auto_a_number_handed_on_stays_with_its_new_channel(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta", "Gamma"], chno=False)
    pid = client.post("/api/playlists", data={"name": "P", "location": str(f)}).json()["playlist"]["id"]
    _write(f, ["Alpha", "Gamma"], chno=False)
    client.post(f"/api/playlists/{pid}/refresh")
    _write(f, ["Alpha", "Gamma", "Delta"], chno=False)
    client.post(f"/api/playlists/{pid}/refresh")
    d = _nums()["Delta"]
    _star(d)
    client.post(f"/api/playlists/{pid}/refresh")
    assert _nums()["Delta"] == d
    assert db.one("SELECT 1 FROM favorite_channels WHERE vcn = ?", (d,))


def test_ignore_new_channel_ignores_stale_and_manual_numbers(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta", "Gamma"])
    pid = client.post("/api/playlists", data={"name": "P", "location": str(f)}).json()["playlist"]["id"]
    _write(f, ["Alpha", "Gamma"])
    client.post(f"/api/playlists/{pid}/refresh")
    client.post(f"/api/playlists/{pid}", data={"ignore_tvg_chno": "1", "number_start": "10"})
    _write(f, ["Alpha", "Gamma", "Delta"])
    client.post(f"/api/playlists/{pid}/refresh")
    assert _nums() == {"Alpha": "10", "Gamma": "11", "Delta": "12"}


def test_ignore_a_manual_number_does_not_push_new_channels_to_9001(client, no_plex, tmp_path):
    _https(client)
    f = tmp_path / "l.m3u"
    _write(f, ["Alpha", "Beta"])
    pid = client.post("/api/playlists", data={
        "name": "P", "location": str(f), "ignore_tvg_chno": "1", "number_start": "100"}
    ).json()["playlist"]["id"]
    assert client.post("/api/channels/101", data={"number": "9000"}).status_code == 200
    _write(f, ["Alpha", "Beta", "Delta"])
    client.post(f"/api/playlists/{pid}/refresh")
    assert _nums()["Delta"] == "101"


def test_plex_taking_a_number_leaves_plex_grabs_alone(no_plex):
    from app import playlist
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, call_sign, title, made_by) VALUES ('7','X','X','m3u')")
        c.execute("INSERT INTO plex_grabs (channel_vcn) VALUES ('7')")
        c.execute("INSERT INTO our_grabs (airing_id, channel_vcn) VALUES ('a', '7')")
        playlist.rekey(c, "7", "8", plex_grabs=False)
    assert db.one("SELECT channel_vcn FROM plex_grabs")["channel_vcn"] == "7"
    assert db.one("SELECT channel_vcn FROM our_grabs")["channel_vcn"] == "8"
