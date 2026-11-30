"""Mixed houses and channels with no guide: Plex stays with Plex, everything
else is CouchElephant's."""
import os
import time

from app import db, guides, health, passes, recorder
from app.guides import linking
from tests import fake_plex
from tests import fake_xmltv as fx
from tests.test_recorder import _airing

NOW = int(time.time())
H = 3600
SAMPLE = os.path.join(os.path.dirname(__file__), "data", "sample.m3u")


def _xml(tmp_path, cid="kqcc.us", name="KQCCDT", at=None):
    at = at or NOW + 2 * H
    return fx.write(str(tmp_path / "g.xml"), fx.channel(cid, name)
                    + fx.programme(cid, at, at + H, "Quiz Night"))


def _add_xmltv(client, tmp_path, **kw):
    r = client.post("/api/guide-sources", data={
        "kind": "xmltv", "name": "Cable", "location": _xml(tmp_path, **kw)})
    assert r.status_code == 200, r.text
    # The sync loop runs a new source soon after; do it now.
    ok, detail = guides.refresh(db.one("SELECT MAX(id) i FROM guide_sources")["i"])
    assert ok, detail
    return r


def _gc(source_id=9, ext="g1", name="G"):
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO guide_sources (id, kind, name, settings, enabled, "
                  "added_at) VALUES (?, 'xmltv', 'G', '{}', 1, 0)", (source_id,))
        return c.execute("INSERT INTO guide_channels (source_id, ext_id, name) "
                         "VALUES (?, ?, ?)", (source_id, ext, name)).lastrowid


def _state():
    return (db.query("SELECT vcn, guide_channel_id, guide_link_by FROM channels ORDER BY vcn"),
            db.one("SELECT COUNT(*) c FROM recordings")["c"],
            db.one("SELECT COUNT(*) c FROM our_grabs")["c"],
            list(fake_plex.STATE.created), list(fake_plex.STATE.deleted))


# ---- the danger: automatic linking never moves a Plex channel ----

def test_adding_xmltv_to_a_plex_house_changes_no_plex_channel(client, synced, tuner, tmp_path):
    before = _state()
    _add_xmltv(client, tmp_path)               # "KQCCDT" matches Plex's 5.1 by name
    assert _state() == before
    ch = db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '5.1'")
    assert ch["g"] is None
    passes.run_passes()
    assert _state() == before
    assert not db.query("SELECT 1 FROM airings WHERE program_guid LIKE 'xmltv:%'")


def test_automatic_linking_still_links_a_playlist_channel_in_a_plex_house(synced):
    gid = _gc(ext="news.one")
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, title, tvg_id, made_by) "
                  "VALUES ('1000', 'News One', 'news.one', 'm3u')")
    linking.link_all()
    assert db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '1000'")["g"] == gid
    assert db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '5.1'")["g"] is None


# ---- decision 2: the person's own link rebooks with CouchElephant ----

def _grab(vcn="5.1", at=None, key="sub-1"):
    at = at or NOW + 2 * H
    with db.tx() as c:
        c.execute("INSERT INTO our_grabs (airing_id, program_guid, title, channel_vcn, "
                  "begins_at, source, subscription, created_at) VALUES "
                  "('pg1', 'plex://x', 'Quiz Night', ?, ?, 'manual', ?, ?)",
                  (vcn, at, key, NOW))


def test_relinking_a_plex_channel_rebooks_with_ce_and_posts_a_notice(
        client, synced, tuner, tmp_path):
    _add_xmltv(client, tmp_path)
    gid = db.one("SELECT id FROM guide_channels WHERE ext_id = 'kqcc.us'")["id"]
    _grab()
    fake_plex.STATE.subscriptions["sub-1"] = {"key": "sub-1"}
    fake_plex.STATE.deleted.clear()
    r = client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert r.status_code == 200, r.text
    assert db.one("SELECT guide_link_by b FROM channels WHERE vcn = '5.1'")["b"] == "user"
    assert fake_plex.STATE.deleted == ["sub-1"]
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 0
    rec = db.one("SELECT * FROM recordings WHERE kind = 'recording'")
    assert rec["channel_vcn"] == "5.1" and rec["state"] == "scheduled"
    assert rec["program_guid"].startswith("xmltv:")
    note = [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"]
    assert len(note) == 1 and "1 " in note[0]["detail"]
    assert "kqcc" not in note[0]["detail"].lower() and "/" not in note[0]["detail"]


def test_a_booking_with_no_match_in_the_new_guide_stays_with_plex(
        client, synced, tuner, tmp_path):
    _add_xmltv(client, tmp_path)
    gid = db.one("SELECT id FROM guide_channels WHERE ext_id = 'kqcc.us'")["id"]
    _grab(at=NOW + 5 * H)                      # nothing in the new guide then
    fake_plex.STATE.deleted.clear()
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert fake_plex.STATE.deleted == []
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 1
    # And a later CE pass cannot book the same slot a second time.
    row = _airing("late", "xmltv:9:late", "5.1", NOW + 5 * H, title="Late")
    assert passes.already_handled(row["program_guid"], 0, None)


def test_plex_guide_channels_behave_as_today(synced, tuner):
    row = db.one("SELECT a.*, p.title FROM airings a JOIN programs p ON "
                 "p.guid = a.program_guid WHERE a.channel_vcn = '5.1' LIMIT 1")
    assert passes.plex_can_record(row) is True


# ---- a playlist in a Plex house ----

def test_a_plex_house_can_add_a_playlist_and_keeps_its_plex_channels(client, synced):
    plex_before = db.query("SELECT * FROM channels WHERE made_by IS NOT 'm3u' ORDER BY vcn")
    r = client.post("/api/playlists", data={"name": "Mine", "location": SAMPLE,
                                            "hours": "12", "max_streams": "2"})
    assert r.status_code == 200, r.text
    assert db.one("SELECT COUNT(*) c FROM channels WHERE made_by = 'm3u'")["c"] == 5
    assert db.query("SELECT * FROM channels WHERE made_by IS NOT 'm3u' ORDER BY vcn") \
        == plex_before
    assert "Add a playlist" in client.get("/partial/settings").text


def test_a_plex_house_settings_offers_both_add_buttons(client, synced):
    page = client.get("/settings").text
    assert 'id="gsrcadd"' in page and 'id="plstadd"' in page


# ---- No guide ----

def _bare_channel(vcn="5.1", made_by="tuner"):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO channels (vcn, call_sign, title, made_by) "
                  "VALUES (?, 'KCTV', 'KCTV', ?)", (vcn, made_by))


def test_an_unlinked_channel_shows_no_guide_and_plays_live(client, no_plex, tuner):
    _bare_channel()
    s, e = NOW - H, NOW + 4 * H
    g = client.get("/api/grid", params={"start": s, "end": e}).json()
    ch = [c for c in g["channels"] if c["vcn"] == "5.1"][0]
    assert ch["no_guide"] is True
    t = client.get("/api/tv/guide").json()
    row = [c for c in t["channels"] if c["channel"]["number"] == "5.1"][0]
    assert row["no_guide"] is True and row["programs"] == [] and row["watchable"]
    r = client.post("/api/tv/live/5.1")
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert r.json()["recording"]["kind"] == "live"


def test_a_plex_channel_is_never_no_guide(client, synced, tuner):
    s, e = NOW - H, NOW + 4 * H
    g = client.get("/api/grid", params={"start": s, "end": e}).json()
    assert g["channels"] and not any(c["no_guide"] for c in g["channels"])


def test_a_hidden_or_off_channel_stays_out_of_the_no_guide_rows(client, no_plex, tuner):
    _bare_channel()
    with db.tx() as c:
        c.execute("UPDATE channels SET hidden = 1 WHERE vcn = '5.1'")
    g = client.get("/api/grid", params={"start": NOW, "end": NOW + H}).json()
    assert [c["vcn"] for c in g["channels"]] == []


# ---- manual recording by time ----

def _manual(client, vcn="5.1", start=None, stop=None, title="Late show", **kw):
    start = NOW + H if start is None else start
    stop = start + H if stop is None else stop
    return client.post("/api/record/manual", data={
        "vcn": vcn, "starts_at": str(start), "stops_at": str(stop), "title": title, **kw})


def test_a_manual_recording_by_time_records(client, no_plex, tuner):
    _bare_channel()
    r = _manual(client)
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    rec = db.one("SELECT * FROM recordings WHERE kind = 'recording'")
    assert (rec["channel_vcn"], rec["state"], rec["title"]) == ("5.1", "scheduled", "Late show")
    assert rec["starts_at"] == NOW + H and rec["stops_at"] == NOW + 2 * H
    assert rec["source"] == "manual"
    assert recorder.get(rec["id"])


def test_a_manual_recording_refuses_nonsense(client, no_plex, tuner):
    _bare_channel()
    _bare_channel("7.1")
    with db.tx() as c:
        c.execute("UPDATE channels SET hidden = 1 WHERE vcn = '7.1'")
    bad = [
        _manual(client, start=NOW + 2 * H, stop=NOW + H),            # backwards
        _manual(client, start=NOW + H, stop=NOW + H),                # empty
        _manual(client, start=NOW + H, stop=NOW + H + 13 * H),       # too long
        _manual(client, start=NOW - 3600, stop=NOW + 600),           # in the past
        _manual(client, vcn="99.9"),                                 # no such channel
        _manual(client, vcn="7.1"),                                  # hidden
        client.post("/api/record/manual", data={"vcn": "5.1", "starts_at": "soon",
                                                "stops_at": "later"}),
    ]
    for r in bad:
        assert r.status_code == 400 and r.json()["ok"] is False, r.text
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0


def test_a_manual_recording_is_refused_for_a_plex_guide_channel(client, synced, tuner):
    r = _manual(client)
    assert r.status_code == 400
    assert "Plex" not in r.text or "plex" in r.text.lower()
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0


def test_a_manual_recording_works_in_a_plex_house_for_a_playlist_channel(
        client, synced, tuner, monkeypatch):
    _bare_channel("1000", "m3u")
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, added_at) "
                  "VALUES (1, 'P', 'x', 0)")
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, vcn, "
                  "enabled) VALUES (1, 'k', 'P1', 'http://x.example/1', '1000', 1)")
    from app import tuner as tn
    monkeypatch.setattr(tn, "check", lambda vcn: None)
    r = _manual(client, vcn="1000")
    assert r.status_code == 200, r.text


def test_manual_recording_is_post_only_and_guarded(client, no_plex, tuner):
    assert client.get("/api/record/manual").status_code in (404, 405)
    r = client.post("/api/record/manual", headers={"Origin": "http://evil.example"},
                    data={"vcn": "5.1", "starts_at": "1", "stops_at": "2"})
    assert r.status_code in (400, 403)


# ---- one game on a box and a playlist ----

def _two_rows(guid="xmltv:9:k", title="Quiz Night"):
    gid = _gc()
    for vcn, by in (("5.1", "tuner"), ("1000", "m3u")):
        _bare_channel(vcn, by)
        with db.tx() as c:
            c.execute("UPDATE channels SET guide_channel_id = ? WHERE vcn = ?", (gid, vcn))
        _airing(f"a-{vcn}", guid, vcn, NOW + 2 * H, title=title, show=title)
    with db.tx() as c:
        c.execute("UPDATE programs SET rating_key = 'series-k' WHERE guid = ?", (guid,))


def _pass(mode="one"):
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, series_title, series_guid, uid, recorder, "
                  "enabled, created_at, channels_per_game) "
                  "VALUES ('series', 'Quiz Night', 'Quiz Night', 'u-q', 'couchelephant', 1, 0, ?)",
                  (mode,))


def _booked_vcns():
    return sorted(r["channel_vcn"] for r in db.query(
        "SELECT channel_vcn FROM recordings WHERE kind = 'recording'"))


def test_a_game_on_a_box_and_a_playlist_books_once(no_plex, tuner):
    _two_rows()
    for mode in ("one", "preferred", "any"):
        with db.tx() as c:
            c.execute("DELETE FROM recordings")
            c.execute("DELETE FROM passes")
        _pass(mode)
        passes.run_passes()
        assert len(_booked_vcns()) == 1, mode


def test_prefer_kind_picks_the_playlist_when_asked(no_plex, tuner):
    _two_rows()
    db.set_setting("prefer_kind", "iptv")
    for mode in ("one", "any"):
        with db.tx() as c:
            c.execute("DELETE FROM recordings")
            c.execute("DELETE FROM passes")
        _pass(mode)
        passes.run_passes()
        assert _booked_vcns() == ["1000"], mode


def test_prefer_kind_picks_the_box_when_asked(no_plex, tuner):
    _two_rows()
    db.set_setting("prefer_kind", "hdhr")
    for mode in ("one", "any"):
        with db.tx() as c:
            c.execute("DELETE FROM recordings")
            c.execute("DELETE FROM passes")
        _pass(mode)
        passes.run_passes()
        assert _booked_vcns() == ["5.1"], mode
