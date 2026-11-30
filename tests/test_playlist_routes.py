"""Settings routes for playlists and the channel number rules around them."""
import json
import os
import threading

from app import db, guides, playlist, tunerbox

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


def test_a_plex_house_cannot_add_one(client, plex_url):
    r = _add(client)
    assert r.status_code == 400
    assert r.json()["error"] == "Adding a playlist to a Plex house comes in a later version."
    assert db.query("SELECT * FROM playlists") == []
    assert "Add a playlist" not in client.get("/partial/settings").text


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
    pid = _add(client).json()["playlist"]["id"]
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
    assert pid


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
        assert r.json()["error"] == "Change playlists in Settings, Playlists."
    assert "added by address" not in json.dumps(client.get("/api/tv/tuners").json())
    box = client.get("/api/tv/tuners").json()["boxes"][0]
    assert box["kind"] == "m3u" and "playlist" in box["address"] or box["address"] == ""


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
    assert playlist and tunerbox and threading
