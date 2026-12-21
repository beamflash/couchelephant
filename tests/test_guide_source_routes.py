"""Settings routes for guide sources and channels."""
import json
import threading
import time

from app import auth, db, guides, passes
from app.guides import keys, linking
from app.routes import guide as guide_routes
from app.routes import record
from tests import fake_xmltv as fx

NOW = int(time.time())
H = 3600


def _file(tmp_path, name="g.xml"):
    body = (fx.channel("kctv.us", "KCTV 5")
            + fx.programme("kctv.us", NOW + H, NOW + 2 * H, "Evening News", dd="EP0123456700.0001"))
    return fx.write(str(tmp_path / name), body)


def _add(client, tmp_path, **kw):
    data = {"kind": "xmltv", "name": "Cable", "location": _file(tmp_path),
            "hours": "6", "offset_hours": "0", **kw}
    return client.post("/api/guide-sources", data=data)


def test_the_list_never_shows_a_location(client, no_plex, tmp_path):
    r = _add(client, tmp_path)
    assert r.status_code == 200, r.text
    got = client.get("/api/guide-sources")
    assert got.status_code == 200
    s = got.json()["sources"][0]
    assert set(s) >= {"id", "kind", "name", "enabled", "last_ok_at", "last_error",
                      "interval_hours", "next_run_at"}
    assert s["interval_hours"] == 6
    assert str(tmp_path) not in got.text and "location" not in got.text
    assert str(tmp_path) not in r.text


def test_a_bad_path_is_a_plain_400_and_saves_nothing(client, no_plex, tmp_path):
    bad = str(tmp_path / "secret-name" / "nope.xml")
    r = client.post("/api/guide-sources", data={"kind": "xmltv", "name": "X", "location": bad})
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert "secret-name" not in r.text, "the error never echoes the location"
    assert db.query("SELECT * FROM guide_sources") == []


def test_rename_interval_and_keeping_the_location(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    before = json.loads(db.one("SELECT settings FROM guide_sources WHERE id = ?",
                               (sid,))["settings"])["location"]
    r = client.post(f"/api/guide-sources/{sid}",
                    data={"name": "Renamed", "hours": "24", "offset_hours": "-1",
                          "location": ""})
    assert r.json()["source"]["name"] == "Renamed"
    assert r.json()["source"]["interval_hours"] == 24
    st = json.loads(db.one("SELECT settings FROM guide_sources WHERE id = ?",
                           (sid,))["settings"])
    assert st["location"] == before and st["offset_hours"] == -1
    bad = client.post(f"/api/guide-sources/{sid}", data={"location": "/nowhere/x.xml"})
    assert bad.status_code == 400 and "/nowhere" not in bad.text
    assert json.loads(db.one("SELECT settings FROM guide_sources WHERE id = ?",
                             (sid,))["settings"])["location"] == before


def test_refresh_now_runs_and_reports(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    r = client.post(f"/api/guide-sources/{sid}/refresh")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert r.json()["source"]["last_ok_at"]
    assert str(tmp_path) not in r.text


def test_a_refresh_during_a_run_is_a_409(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    got = []
    started = threading.Event()
    done = threading.Event()

    def hold():
        with guides.RUN_LOCK:
            started.set()
            done.wait(5)
    t = threading.Thread(target=hold)
    t.start()
    started.wait(5)
    try:
        r = client.post(f"/api/guide-sources/{sid}/refresh")
        got.append(r)
    finally:
        done.set()
        t.join()
    assert got[0].status_code == 409
    assert got[0].json()["error"] == "A guide refresh is already running"


def test_run_due_waits_for_a_manual_refresh(no_plex):
    """The sync loop takes the same lock, so the two never run together."""
    order = []

    class Slow(guides.Source):
        kind = "slow"

        def run(self, row):
            order.append("run")
            return True, "ok"
    guides.KINDS["slow"] = Slow
    try:
        with db.tx() as c:
            c.execute("INSERT INTO guide_sources (kind, name) VALUES ('slow', 's')")
        with guides.RUN_LOCK:
            t = threading.Thread(target=guides.run_due)
            t.start()
            time.sleep(0.2)
            assert order == [], "run_due waited for the lock"
        t.join(5)
        assert order == ["run"]
    finally:
        guides.KINDS.pop("slow", None)


def _seed_airing(sid, vcn="7.1"):
    guid = keys.make_xmltv(sid, "p1")
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO channels (vcn, call_sign, title) VALUES (?,?,?)",
                  (vcn, "KCTV", "7.1 KCTV"))
        c.execute("INSERT INTO programs (guid, title, section, source_id) VALUES (?,?,?,?)",
                  (guid, "Evening News", "shows", sid))
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, "
                  "drm) VALUES (?,?,?,?,?,0)",
                  (f"{guid}#{vcn}@1", guid, vcn, NOW + H, NOW + 2 * H))
    return f"{guid}#{vcn}@1"


def test_turning_a_source_off_hides_its_airings_and_on_shows_them(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    aid = _seed_airing(sid)

    def seen():
        return [r["id"] for r in guide_routes._airings_query(
            "", "", 0, "Evening", 0, 10)]

    def bookable():
        return record._airing_row(aid) is not None and any(
            a["id"] == aid for a in passes._future())
    assert seen() == [aid] and bookable()
    client.post(f"/api/guide-sources/{sid}", data={"enabled": "0"})
    assert seen() == [] and not bookable()
    assert db.one("SELECT COUNT(*) n FROM airings")["n"] == 1, "hidden, not purged"
    client.post(f"/api/guide-sources/{sid}", data={"enabled": "1"})
    assert seen() == [aid] and bookable()


def test_a_user_link_into_a_disabled_source_stays(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    with db.tx() as c:
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?,?,?)",
                  (sid, "kctv.us", "KCTV 5"))
        c.execute("INSERT INTO channels (vcn, title) VALUES ('7.1', 'KCTV')")
    gid = db.one("SELECT id FROM guide_channels")["id"]
    assert client.post("/api/channels/7.1", data={"guide_channel_id": str(gid)}).status_code == 200
    client.post(f"/api/guide-sources/{sid}", data={"enabled": "0"})
    linking.link_all()
    row = db.one("SELECT guide_channel_id, guide_link_by FROM channels WHERE vcn = '7.1'")
    assert (row["guide_channel_id"], row["guide_link_by"]) == (gid, "user")


def test_edit_a_channel_number_and_link(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    with db.tx() as c:
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?,?,?)",
                  (sid, "kctv.us", "KCTV 5"))
        c.execute("INSERT INTO channels (vcn, title) VALUES ('7.1', 'KCTV')")
    gid = db.one("SELECT id FROM guide_channels")["id"]
    r = client.post("/api/channels/7.1", data={
        "number": "12", "hidden": "1", "favorite": "1", "prefer": "iptv",
        "guide_channel_id": str(gid)})
    ch = r.json()["channel"]
    assert (ch["user_number"], ch["hidden"], ch["favorite"], ch["prefer"]) == \
        ("12", True, True, "iptv")
    assert ch["guide_name"] == "KCTV 5" and ch["guide_link_by"] == "user"
    listed = client.get("/api/channels").json()["channels"]
    assert listed[0]["user_number"] == "12"
    assert client.post("/api/channels/7.1", data={"number": "abc"}).status_code == 400
    assert client.post("/api/channels/7.1", data={"guide_channel_id": "none"}).status_code == 200
    row = db.one("SELECT guide_channel_id, guide_link_by FROM channels WHERE vcn = '7.1'")
    assert row["guide_channel_id"] is None and row["guide_link_by"] == "user"
    assert client.post("/api/channels/99", data={"number": "1"}).status_code == 404
    found = client.get("/api/guide-channels?q=kctv").json()["channels"]
    assert found[0]["name"] == "KCTV 5"


def test_a_viewer_cannot_change_guide_sources_or_channels(client, no_plex, tmp_path):
    db.set_setting("auth_mode", "local")
    auth.create_user("owner", "a-good-password")
    viewer = auth.create_user("kid", "a-good-password", role="user")
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(viewer))
    for r in (client.get("/api/guide-sources"),
              client.post("/api/guide-sources", data={"kind": "xmltv", "location": "x"}),
              client.post("/api/guide-sources/1", data={"name": "x"}),
              client.post("/api/guide-sources/1/refresh"),
              client.get("/api/channels"),
              client.post("/api/channels/7.1", data={"number": "9"}),
              client.get("/api/guide-channels")):
        assert r.status_code == 403
    assert db.query("SELECT * FROM guide_sources") == []


def test_a_half_set_house_says_where_shows_go(client):
    db.set_setting("recorder_shows_folder", "tv")
    db.set_setting("recorder_shows_section", "")
    body = client.get("/settings").text
    assert "Shows are saved in the CouchElephant library because no Plex library is chosen." in body
    assert "Movies are saved in the CouchElephant library" not in body


# ---- off and hidden mean off and hidden everywhere ----

def _on_air(client, tmp_path, vcn="7.1"):
    sid = _add(client, tmp_path).json()["source"]["id"]
    guid = keys.make_xmltv(sid, "now")
    aid = f"{guid}#{vcn}@1"
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO channels (vcn, call_sign, title) VALUES (?,?,?)",
                  (vcn, "KCTV", f"{vcn} KCTV"))
        c.execute("INSERT INTO programs (guid, title, section, source_id, genres) "
                  "VALUES (?,?,?,?,?)", (guid, "Evening News", "sports", sid, '["News"]'))
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, "
                  "drm) VALUES (?,?,?,?,?,0)", (aid, guid, vcn, NOW - 600, NOW + H))
        # A later showing too, for the lists that only look ahead.
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, "
                  "drm) VALUES (?,?,?,?,?,0)", (aid + "2", guid, vcn, NOW + 2 * H, NOW + 3 * H))
    return sid, aid


def _everywhere(client, aid, vcn="7.1"):
    """What each listing returns for this one airing: True when it shows."""
    grid = client.get("/api/grid", params={"start": NOW - H, "end": NOW + 2 * H}).json()
    out = {
        "grid": any(a["id"] == aid for a in grid["airings"]),
        "grid_sports": any(c["vcn"] == vcn for c in client.get(
            "/api/grid", params={"start": NOW - H, "end": NOW + 2 * H, "sports": 1}
        ).json()["channels"]),
        "program": client.get("/api/program", params={"airing_id": aid}).status_code == 200,
        "tvprogram": client.get("/api/tv/program", params={"airing_id": aid}
                                ).status_code == 200,
        "tvguide": any(r["id"] == aid for ch in client.get("/api/tv/guide").json()["channels"]
                       for r in ch["programs"]),
        "search": any(r["id"] == aid for r in guide_routes._airings_query(
            "", "", 0, "Evening", 0, 10)),
        "series": any(s["name"] == "Evening News" for s in client.get(
            "/api/series", params={"q": "Evening"}).json()["series"]),
        "facet_genre": any(r["id"] == "genre:News" for sec in client.get(
            "/api/facets").json() for r in sec["rows"]),
        "booking": record._airing_row(aid) is not None,
    }
    home = client.get("/api/tv/home").json()
    out["onnow"] = any(r["channel"]["number"] == vcn for r in home.get("on_now", []))
    return out


def test_a_source_off_hides_the_airing_in_every_listing(client, no_plex, tmp_path, tuner):
    sid, aid = _on_air(client, tmp_path)
    shown = _everywhere(client, aid)
    assert all(shown.values()), shown
    client.post(f"/api/guide-sources/{sid}", data={"enabled": "0"})
    assert not any(_everywhere(client, aid).values()), _everywhere(client, aid)
    client.post(f"/api/guide-sources/{sid}", data={"enabled": "1"})
    assert all(_everywhere(client, aid).values())


def test_a_hidden_channel_is_gone_from_every_listing_but_not_from_passes(
        client, no_plex, tmp_path, tuner):
    _, aid = _on_air(client, tmp_path)
    client.post("/api/channels/7.1", data={"hidden": "1"})
    got = _everywhere(client, aid)
    assert not any(got.values()), got
    # An existing pass still sees it, and a live start by number still answers.
    assert any(a["id"] == aid + "2" for a in passes._future())
    assert client.post("/api/tv/live/7.1").status_code != 404
    client.post("/api/channels/7.1", data={"hidden": "0"})
    assert all(_everywhere(client, aid).values())


def test_odd_digits_are_a_400_not_a_500(client, no_plex):
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, title) VALUES ('7.1', 'K')")
    assert client.post("/api/channels/7.1", data={"guide_channel_id": "²"}
                       ).status_code == 400
    assert client.post("/api/channels/7.1", data={"number": "٤٢"}
                       ).status_code == 400


def test_a_pipe_is_not_a_guide_file(client, no_plex, tmp_path):
    import os
    fifo = str(tmp_path / "pipe.xml")
    os.mkfifo(fifo)
    r = client.post("/api/guide-sources", data={"kind": "xmltv", "location": fifo})
    assert r.status_code == 400 and "not a file" in r.text


def test_a_booking_on_a_channel_hidden_later_can_still_be_handed_over(
        client, no_plex, tmp_path, tuner):
    _, aid = _on_air(client, tmp_path)
    row = record._airing_row(aid)
    assert row is not None
    client.post("/api/channels/7.1", data={"hidden": "1"})
    assert record._airing_row(aid) is None, "no new booking from a hidden channel"
    assert record._airing_row(aid, booked=True) is not None
    r = client.post("/api/tv/record/move", data={"airing_id": aid,
                                                 "recorder": "couchelephant"})
    assert r.status_code != 404, r.text


def test_hiding_one_channel_keeps_airings_with_no_channel(client, no_plex, tmp_path):
    sid, _ = _on_air(client, tmp_path)
    guid = keys.make_xmltv(sid, "nochan")
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title, section, source_id) "
                  "VALUES (?, 'Orphan Show', 'shows', ?)", (guid, sid))
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, "
                  "drm) VALUES (?, ?, NULL, ?, ?, 0)", (guid + "#x", guid, NOW + H, NOW + 2 * H))
    client.post("/api/channels/7.1", data={"hidden": "1"})
    assert [r["id"] for r in guide_routes._airings_query("", "", 0, "Orphan", 0, 10)] \
        == [guid + "#x"]


def test_the_guide_link_picker_lists_only_live_rows(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    off = _add(client, tmp_path, name="Antenna").json()["source"]["id"]
    with db.tx() as c:
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?,?,?)",
                  (sid, "live.us", "KLIV Live"))
        # Dropped by the feed, kept only for a hand-set link.
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name, stale) "
                  "VALUES (?,?,?,1)", (sid, "gone.us", "KGON Gone"))
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?,?,?)",
                  (off, "off.us", "KOFF Off"))
    client.post(f"/api/guide-sources/{off}", data={"enabled": "0"})
    names = {g["name"] for g in client.get("/api/guide-channels?limit=200").json()["channels"]}
    assert "KLIV Live" in names
    assert "KGON Gone" not in names and "KOFF Off" not in names


def test_a_hand_set_link_to_a_dropped_row_still_shows_and_can_move(client, no_plex, tmp_path):
    sid = _add(client, tmp_path).json()["source"]["id"]
    with db.tx() as c:
        gone = c.execute("INSERT INTO guide_channels (source_id, ext_id, name, stale) "
                         "VALUES (?,?,?,1)", (sid, "gone.us", "KGON Gone")).lastrowid
        live = c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?,?,?)",
                         (sid, "live.us", "KLIV Live")).lastrowid
        c.execute("INSERT OR REPLACE INTO channels (vcn, title) VALUES ('7.1', 'Seven')")
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'user' "
                  "WHERE vcn = '7.1'", (gone,))
    ch = next(c for c in client.get("/api/channels?q=7.1").json()["channels"]
              if c["vcn"] == "7.1")
    assert ch["guide_channel_id"] == gone and ch["guide_name"] == "KGON Gone"
    assert ch["guide_stale"] is True and ch["guide_link_by"] == "user"
    got = client.post("/api/channels/7.1", data={"guide_channel_id": str(live)}).json()
    assert got["channel"]["guide_channel_id"] == live
    assert got["channel"]["guide_stale"] is False
