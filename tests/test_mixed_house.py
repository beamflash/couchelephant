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
                  "(?, 'plex://x', 'Quiz Night', ?, ?, 'manual', ?, ?)",
                  ("pg-" + key, vcn, at, key, NOW))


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
    assert "/" not in note[0]["detail"] and ".xml" not in note[0]["detail"]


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


def test_plex_guide_channels_behave_as_today(client, synced, tuner):
    row = db.one("SELECT a.*, p.title FROM airings a JOIN programs p ON "
                 "p.guid = a.program_guid WHERE a.channel_vcn = '5.1' LIMIT 1")
    assert passes.plex_can_record(row) is True
    fut = db.one("SELECT a.id FROM airings a WHERE a.begins_at > ? AND COALESCE(a.drm, 0) = 0 "
                 "ORDER BY a.begins_at LIMIT 1", (NOW,))
    # The guide: Plex rows only, none of them "No guide".
    g = client.get("/api/grid", params={"start": NOW - 86400, "end": NOW + 5 * 86400}).json()
    assert g["airings"] and not any(c["no_guide"] for c in g["channels"])
    # Booking options still come from Plex.
    opts = client.get("/api/record/options", params={"airing_id": fut["id"]})
    assert opts.status_code == 200 and opts.json(), opts.text
    # A pass still books through Plex.
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, team_id, team_name, enabled, created_at) "
                  "VALUES ('team', 236, 'Kansas City Chiefs', 1, ?)", (NOW,))
    before = len(fake_plex.STATE.created)
    out = passes.run_passes()
    assert [d["action"] for d in out] == ["scheduled"]
    assert len(fake_plex.STATE.created) == before + 1
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0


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
    assert r.status_code == 400 and r.json()["ok"] is False
    assert "Plex records this channel" in r.json()["error"]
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
    monkeypatch.setattr(tn, "check", lambda vcn, later=False: None)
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


# ======== Fix round 1 ========

from app.plex import PlexError  # noqa: E402


def _vcn_row(vcn, made_by=None, identifier=None):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO channels (vcn, call_sign, title, made_by, identifier) "
                  "VALUES (?, 'KXYZ', 'KXYZ', ?, ?)", (vcn, made_by, identifier))


# ---- A: Plex-guided does not depend on a key ----

def test_a_keyless_plex_row_and_a_tuner_row_in_a_plex_house_are_plex_guided(
        client, synced, tuner, tmp_path):
    _vcn_row("21.1", None, None)            # Plex maps it, no key
    _vcn_row("22.1", "tuner", None)         # a box row in a Plex house
    g = client.get("/api/grid", params={"start": NOW, "end": NOW + H}).json()
    mine = {c["vcn"]: c for c in g["channels"] if c["vcn"] in ("21.1", "22.1")}
    assert set(mine) == {"21.1", "22.1"} and not any(c["no_guide"] for c in mine.values())
    # Not auto-linked even when a guide names them.
    with db.tx() as c:
        c.execute("UPDATE channels SET title = 'KQCCDT', call_sign = 'KQCCDT' "
                  "WHERE vcn IN ('21.1', '22.1')")
    _add_xmltv(client, tmp_path)
    assert db.one("SELECT COUNT(*) c FROM channels WHERE guide_channel_id IS NOT NULL")["c"] == 0
    for v in ("21.1", "22.1"):
        r = _manual(client, vcn=v)
        assert r.status_code == 400 and "Plex records this channel" in r.json()["error"]


def test_a_channel_the_person_linked_is_not_plex_guided(client, synced, tuner, tmp_path):
    _add_xmltv(client, tmp_path)
    gid = db.one("SELECT id FROM guide_channels WHERE ext_id = 'kqcc.us'")["id"]
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    g = client.get("/api/grid", params={"start": NOW, "end": NOW + H}).json()
    assert [c for c in g["channels"] if c["vcn"] == "5.1"][0]["no_guide"] is False
    assert _manual(client, vcn="5.1").status_code == 200


# ---- B: book with CouchElephant first, then let Plex go ----

def _moved_setup(client, tmp_path, at=None, with_sub=True):
    _add_xmltv(client, tmp_path)
    gid = db.one("SELECT id FROM guide_channels WHERE ext_id = 'kqcc.us'")["id"]
    _grab(at=at)
    if with_sub:
        fake_plex.STATE.subscriptions["sub-1"] = {"key": "sub-1"}
    fake_plex.STATE.deleted.clear()
    return gid


def test_a_failed_ce_booking_leaves_the_plex_booking(client, synced, tuner, tmp_path, monkeypatch):
    gid = _moved_setup(client, tmp_path)

    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(recorder, "book", boom)
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert fake_plex.STATE.deleted == [] and "sub-1" in fake_plex.STATE.subscriptions
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 1
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0


def test_a_plex_delete_that_times_out_after_acting_keeps_one_booking(
        client, synced, tuner, tmp_path, monkeypatch):
    gid = _moved_setup(client, tmp_path)
    from app.plex import Plex
    real = Plex.delete_subscription

    def acts_then_times_out(self, key):
        real(self, key)
        raise PlexError("timed out", None)
    monkeypatch.setattr(Plex, "delete_subscription", acts_then_times_out)
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert "sub-1" not in fake_plex.STATE.subscriptions
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE kind = 'recording'")["c"] == 1
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 0


def test_a_plex_delete_that_fails_without_acting_undoes_ours(
        client, synced, tuner, tmp_path, monkeypatch):
    gid = _moved_setup(client, tmp_path)
    from app.plex import Plex

    def refuses(self, key):
        raise PlexError("unreachable", None)
    monkeypatch.setattr(Plex, "delete_subscription", refuses)
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert "sub-1" in fake_plex.STATE.subscriptions
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE kind = 'recording'")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 1
    note = [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"][0]
    assert "could not be reached" in note["detail"] or "did not answer" in note["detail"]


# ---- C: a kept booking Plex dropped is not "booked" ----

def test_a_kept_booking_plex_dropped_is_booked_by_ce_on_the_next_pass(
        client, synced, tuner, tmp_path):
    _add_xmltv(client, tmp_path)
    gid = db.one("SELECT id FROM guide_channels WHERE ext_id = 'kqcc.us'")["id"]
    _grab(at=NOW + 5 * H)
    with db.tx() as c:
        c.execute("UPDATE our_grabs SET created_at = 0")      # an old note
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 1     # kept: unmatched
    row = _airing("late", "xmltv:9:late", "5.1", NOW + 5 * H, title="Late", show="Late")
    # Plex still lists it: handled.
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO plex_subscriptions (key, title) VALUES ('sub-1', 'x')")
    assert passes.already_handled(row["program_guid"], 10)
    # Plex dropped it: not handled, and a pass books it with CouchElephant.
    with db.tx() as c:
        c.execute("DELETE FROM plex_subscriptions WHERE key = 'sub-1'")
    assert not passes.already_handled(row["program_guid"], 10)
    with db.tx() as c:
        c.execute("UPDATE programs SET rating_key = 'series-late' WHERE guid = 'xmltv:9:late'")
        c.execute("INSERT INTO passes (kind, series_title, series_guid, uid, recorder, "
                  "enabled, created_at) VALUES ('series', 'Late', 'Late', 'u-l', "
                  "'couchelephant', 1, 0)")
    out = passes.run_passes()
    assert "scheduled" in [d["action"] for d in out]


# ---- D: honest counts, a busy guide, retries ----

def _note():
    return [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"][0]


def test_unmatched_and_unreachable_are_told_apart(client, synced, tuner, tmp_path, monkeypatch):
    gid = _moved_setup(client, tmp_path, at=NOW + 5 * H)          # no match in the guide
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert "not in the new guide yet" in _note()["detail"]
    assert "could not be reached" not in _note()["detail"]


def test_a_busy_guide_defers_the_move_to_the_next_guide_run(client, synced, tuner, tmp_path):
    gid = _moved_setup(client, tmp_path)
    src = db.one("SELECT source_id s FROM guide_channels WHERE id = ?", (gid,))["s"]
    assert guides.RUN_LOCK.acquire(blocking=False)
    try:
        client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    finally:
        guides.RUN_LOCK.release()
    # Nothing moved, nothing called unmatched.
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 1
    assert not [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"
                and "not in the new guide" in n["detail"]]
    guides.refresh(src)
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE kind = 'recording'")["c"] == 1


def test_a_kept_booking_is_retried_until_the_guide_lists_it(client, synced, tuner, tmp_path):
    at = NOW + 5 * H
    gid = _moved_setup(client, tmp_path, at=at)
    src = db.one("SELECT source_id s FROM guide_channels WHERE id = ?", (gid,))["s"]
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 1
    fx.write(str(tmp_path / "g.xml"), fx.channel("kqcc.us", "KQCCDT")
             + fx.programme("kqcc.us", at, at + H, "Quiz Night"))
    guides.refresh(src)
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE kind = 'recording'")["c"] == 1


# ---- E: a moved channel hides its Plex listings ----

def test_a_moved_channel_hides_its_plex_listings_and_blocks_a_slot_if_moved_back(
        client, synced, tuner, tmp_path):
    _add_xmltv(client, tmp_path)
    gid = db.one("SELECT id FROM guide_channels WHERE ext_id = 'kqcc.us'")["id"]
    plex_air = db.one("SELECT * FROM airings WHERE channel_vcn = '5.1' AND "
                      "program_guid LIKE 'plex://%' AND begins_at > ? LIMIT 1", (NOW,))
    assert plex_air
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    g = client.get("/api/grid", params={"start": NOW - 86400, "end": NOW + 30 * 86400}).json()
    ids = {a["id"] for a in g["airings"] if a["vcn"] == "5.1"}
    assert plex_air["id"] not in ids and ids                   # the new guide's are there
    assert plex_air["id"] not in {a["id"] for a in passes.candidate_airings(None, 30, "Kansas City Chiefs")}
    assert db.one("SELECT COUNT(*) c FROM airings WHERE id = ?", (plex_air["id"],))["c"] == 1
    # CouchElephant holds a slot, and the person moves the channel back.
    xml_air = db.one("SELECT a.*, p.title, p.grandparent_title, p.rating_key, p.teams FROM airings a "
                     "JOIN programs p ON p.guid = a.program_guid WHERE a.channel_vcn = '5.1' "
                     "AND a.program_guid LIKE 'xmltv:%' LIMIT 1")
    recorder.book(xml_air, "manual")
    client.post("/api/channels/5.1", data={"guide_channel_id": ""})
    assert db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '5.1'")["g"] is None
    slot = _airing("slotted", "plex://slot", "5.1", xml_air["begins_at"], title="Quiz Night")
    assert passes.already_handled(slot["program_guid"], 0)


# ---- F: manual times ----

def test_manual_times_are_checked_strictly(client, no_plex, tuner):
    _bare_channel()
    db.set_setting("timezone", "UTC")
    soon = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW + H))
    later = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW + 2 * H))
    ok = client.post("/api/record/manual", data={
        "vcn": "5.1", "starts_at": soon + "+00:00", "stops_at": later + "+00:00"})
    assert ok.status_code == 200, ok.text
    for bad in ({"starts_at": "9" * 400, "stops_at": "9" * 401},
                {"starts_at": "99999999999999", "stops_at": "99999999999999999"},
                {"starts_at": str(NOW + 31 * 86400), "stops_at": str(NOW + 31 * 86400 + H)},
                {"starts_at": "0001-01-01T00:00", "stops_at": "9999-12-31T23:59"}):
        r = client.post("/api/record/manual", data={"vcn": "5.1", **bad})
        assert r.status_code == 400 and r.json()["ok"] is False, (bad, r.status_code)


# ---- G: notices add up ----

def test_two_moves_share_one_notice_and_a_new_one_returns_after_dismissal(
        client, synced, tuner, tmp_path):
    gid = _moved_setup(client, tmp_path)
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    _vcn_row("9.1", None, "id-9-1")
    with db.tx() as c:
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) "
                  "SELECT source_id, 'other.us', 'Other' FROM guide_channels WHERE id = ?", (gid,))
    gid2 = db.one("SELECT id FROM guide_channels WHERE ext_id = 'other.us'")["id"]
    _grab(vcn="9.1", at=NOW + 7 * H, key="sub-2")
    client.post("/api/channels/9.1", data={"guide_channel_id": str(gid2)})
    d = _note()["detail"]
    assert "5.1" in d and "9.1" in d
    client.post("/api/notices/rebooked_off_plex/dismiss")
    assert not [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"]
    _grab(vcn="5.1", at=NOW + 9 * H, key="sub-3")
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    client.post("/api/channels/5.1", data={"guide_channel_id": ""})
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert _note()   # shown again


# ---- I: the channel's own prefer wins ----

def test_a_channels_own_prefer_beats_the_house_setting(no_plex, tuner):
    _two_rows()
    db.set_setting("prefer_kind", "hdhr")
    with db.tx() as c:
        c.execute("UPDATE channels SET prefer = 'iptv' WHERE vcn = '5.1'")
    _pass("one")
    passes.run_passes()
    assert _booked_vcns() == ["1000"]


# ---- J: new risks ----

def test_a_plex_pass_with_a_playlist_channel_on_the_same_game_books_once_with_plex(
        client, synced, tuner):
    game = db.one("SELECT a.*, p.teams, p.title FROM airings a JOIN programs p ON "
                  "p.guid = a.program_guid WHERE p.teams LIKE '%236%' AND a.begins_at > ? "
                  "ORDER BY a.begins_at LIMIT 1", (NOW,))
    gid = _gc()
    _bare_channel("1000", "m3u")
    with db.tx() as c:
        c.execute("UPDATE channels SET guide_channel_id = ? WHERE vcn = '1000'", (gid,))
    _airing("pl-game", "xmltv:9:game", "1000", game["begins_at"], title=game["title"],
            show="NFL Football")
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, team_id, team_name, enabled, created_at) "
                  "VALUES ('team', 236, 'Kansas City Chiefs', 1, ?)", (NOW,))
    before = len(fake_plex.STATE.created)
    out = passes.run_passes()
    assert len(fake_plex.STATE.created) == before + 1, out
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0


def test_a_plex_mapping_that_takes_a_playlist_number_wins_and_the_playlist_moves(
        client, synced, tuner):
    # A playlist holds 77.1 before Plex maps it.
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, added_at) VALUES (1, 'P', 'x', 0)")
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, vcn, enabled) "
                  "VALUES (1, 'k', 'Pone', 'http://x.example/1', '77.1', 1)")
    from app import playlist
    playlist._write_channels(1)
    assert db.one("SELECT made_by m FROM channels WHERE vcn = '77.1'")["m"] == "m3u"
    fake_plex.CHANNELS["77.1"] = ("KNEW", "77.1 KNEW (NBC)", "id-77-1")
    try:
        from app import sync
        sync.full_sync()
    finally:
        fake_plex.CHANNELS.pop("77.1", None)
    row = db.one("SELECT made_by m, identifier i FROM channels WHERE vcn = '77.1'")
    assert row["m"] is None and row["i"] == "id-77-1"            # Plex wins the number
    e = db.one("SELECT vcn, number_clash c FROM playlist_channels WHERE ext_key = 'k'")
    assert e["vcn"] != "77.1" and e["c"] == 1                    # the playlist moved, marked
    moved = db.one("SELECT made_by m FROM channels WHERE vcn = ?", (e["vcn"],))
    assert moved["m"] == "m3u"


# ======== Fix round 2 ========

def test_a_plex_pass_keeps_its_game_with_plex_when_a_playlist_lists_it_earlier(
        client, synced, tuner):
    game = db.one("SELECT a.*, p.title FROM airings a JOIN programs p ON "
                  "p.guid = a.program_guid WHERE p.teams LIKE '%236%' AND a.begins_at > ? "
                  "ORDER BY a.begins_at LIMIT 1", (NOW,))
    gid = _gc()
    _bare_channel("1000", "m3u")
    with db.tx() as c:
        c.execute("UPDATE channels SET guide_channel_id = ? WHERE vcn = '1000'", (gid,))
        c.execute("UPDATE airings SET premiere = 1 WHERE id = ?", (game["id"],))
    _airing("pl-early", "xmltv:9:early", "1000", game["begins_at"] - 120, title=game["title"],
            show="NFL Football")
    with db.tx() as c:
        c.execute("UPDATE programs SET teams = (SELECT teams FROM programs WHERE guid = ?) "
                  "WHERE guid = 'xmltv:9:early'", (game["program_guid"],))
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, team_id, team_name, enabled, created_at) "
                  "VALUES ('team', 236, 'Kansas City Chiefs', 1, ?)", (NOW,))
    before = len(fake_plex.STATE.created)
    passes.run_passes()
    assert len(fake_plex.STATE.created) == before + 1
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0


def test_plex_taking_a_playlist_number_moves_the_persons_settings_and_bookings(
        client, synced, tuner):
    from app import playlist, sync
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, added_at) VALUES (1, 'P', 'x', 0)")
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, vcn, enabled) "
                  "VALUES (1, 'k', 'Pone', 'http://x.example/1', '77.1', 1)")
    playlist._write_channels(1)
    gid = _gc()
    with db.tx() as c:
        c.execute("UPDATE channels SET hidden = 1, guide_channel_id = ?, guide_link_by = 'user', "
                  "prefer = 'iptv', language_override = 'es' WHERE vcn = '77.1'", (gid,))
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES ('77.1', 0)")
        c.execute("INSERT INTO passes (kind, series_title, series_guid, uid, recorder, channels, "
                  "enabled, created_at) VALUES ('series', 'Q', 'Q', 'u-q', 'couchelephant', "
                  "'[\"77.1\"]', 1, 0)")
    row = _airing("pl1", "xmltv:9:pl1", "77.1", NOW + 2 * H, title="Quiz", show="Quiz")
    rec = recorder.book(row, "manual")
    fake_plex.CHANNELS["77.1"] = ("KNEW", "77.1 KNEW (NBC)", "id-77-1")
    try:
        sync.full_sync()
    finally:
        fake_plex.CHANNELS.pop("77.1", None)
    new = db.one("SELECT vcn FROM playlist_channels WHERE ext_key = 'k'")["vcn"]
    assert new != "77.1"
    mine = db.one("SELECT * FROM channels WHERE vcn = ?", (new,))
    assert (mine["hidden"], mine["guide_link_by"], mine["prefer"], mine["language_override"]) \
        == (1, "user", "iptv", "es") and mine["guide_channel_id"] == gid
    assert recorder.get(rec)["channel_vcn"] == new
    assert db.one("SELECT 1 FROM favorite_channels WHERE vcn = ?", (new,))
    assert not db.one("SELECT 1 FROM favorite_channels WHERE vcn = '77.1'")
    assert db.unjs(db.one("SELECT channels FROM passes")["channels"]) == [new]
    plex_row = db.one("SELECT * FROM channels WHERE vcn = '77.1'")
    assert plex_row["made_by"] is None and not plex_row["hidden"] and not plex_row["guide_channel_id"]
    assert not db.query("SELECT 1 FROM airings WHERE channel_vcn = '77.1' "
                        "AND program_guid LIKE 'xmltv:%'")
    note = [n for n in health.open_notices() if n["code"] == "playlist_number_taken"]
    assert note and f"Plex took channel 77.1. Your playlist channel is now {new}." in note[0]["detail"]


def test_a_delete_that_acted_and_cannot_be_checked_keeps_our_booking(
        client, synced, tuner, tmp_path, monkeypatch):
    gid = _moved_setup(client, tmp_path)
    from app.plex import Plex
    real = Plex.delete_subscription

    def acts_then_errors(self, key):
        real(self, key)
        raise PlexError("timed out", None)
    monkeypatch.setattr(Plex, "delete_subscription", acts_then_errors)
    monkeypatch.setattr(Plex, "subscription_exists", lambda self, key: None)
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE kind = 'recording'")["c"] == 1


def test_the_notice_settles_to_final_counts_and_a_dismissal_holds(
        client, synced, tuner, tmp_path):
    at = NOW + 5 * H
    gid = _moved_setup(client, tmp_path, at=at)
    _grab(vcn="5.1", at=NOW + 2 * H, key="sub-2")
    fake_plex.STATE.subscriptions["sub-2"] = {"key": "sub-2"}
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    d = _note()["detail"]
    assert "moved from Plex" in d and "not in the new guide yet" in d
    # The waiting one passes without a match: final counts, no waiting words.
    with db.tx() as c:
        c.execute("UPDATE our_grabs SET begins_at = ? WHERE subscription = 'sub-1'", (NOW - 10,))
    linking.retry_moves()
    d = _note()["detail"]
    assert "moved from Plex" in d and "not in the new guide yet" not in d
    # Dismissed: the same counts do not bring it back; new counts do.
    client.post("/api/notices/rebooked_off_plex/dismiss")
    linking.retry_moves()
    linking.rebook_off_plex("5.1")
    assert not [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"]
    _grab(vcn="5.1", at=NOW + 2 * H + 1800, key="sub-4")
    linking.rebook_off_plex("5.1")
    assert [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"]


def test_a_dismissed_waiting_notice_does_not_reopen_and_expiry_closes_it(
        client, synced, tuner, tmp_path):
    gid = _moved_setup(client, tmp_path, at=NOW + 5 * H)
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert "not in the new guide yet" in _note()["detail"]
    client.post("/api/notices/rebooked_off_plex/dismiss")
    linking.retry_moves()
    assert not [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"]
    # Nothing was ever moved and the waiting one passes: nothing left to say.
    with db.tx() as c:
        c.execute("UPDATE our_grabs SET begins_at = ?", (NOW - 10,))
    linking.retry_moves()
    assert not [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"]


def test_an_open_waiting_notice_closes_when_the_last_one_passes_unmatched(
        client, synced, tuner, tmp_path):
    gid = _moved_setup(client, tmp_path, at=NOW + 5 * H)
    client.post("/api/channels/5.1", data={"guide_channel_id": str(gid)})
    assert _note()
    with db.tx() as c:
        c.execute("UPDATE our_grabs SET begins_at = ?", (NOW - 10,))
    linking.retry_moves()
    assert not [n for n in health.open_notices() if n["code"] == "rebooked_off_plex"]


# ======== Fix round 3 ========

def test_a_running_capture_reconnects_to_the_recordings_current_channel(no_plex, tuner):
    from tests.test_recorder import _until
    _bare_channel("5.1")
    _bare_channel("9.1")
    row = _airing("run1", "xmltv:9:run", "5.1", NOW - 60, title="Quiz", show="Quiz")
    rec_id = recorder.book(row, "manual")
    recorder.tick()
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    job = recorder._jobs[rec_id]
    assert job.capture.picker()[0][1].endswith("v5.1")
    # The channel is renumbered mid-recording; the next reconnect follows it.
    with db.tx() as c:
        c.execute("UPDATE recordings SET channel_vcn = '9.1' WHERE id = ?", (rec_id,))
    assert job.capture.picker()[0][1].endswith("v9.1")
    recorder.cancel(rec_id)


def test_the_next_free_number_for_a_moved_playlist_channel_never_collides(
        client, synced, tuner):
    from app import sync
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, added_at) VALUES (1, 'P', 'x', 0)")
        c.execute("INSERT INTO playlists (id, name, location, added_at) VALUES (2, 'Q', 'x', 0)")
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, vcn, enabled) "
                  "VALUES (1, 'k', 'Pone', 'http://x.example/1', '77.1', 1)")
        # Playlist 1's whole range (1000-1999) is taken, and playlist 2 holds 2000.
        for n in range(1000, 2000):
            c.execute("INSERT INTO channels (vcn, title, made_by) VALUES (?, 'f', 'tuner')", (str(n),))
        c.execute("INSERT INTO channels (vcn, title, made_by) VALUES ('2000', 'f', 'tuner')")
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, vcn, enabled) "
                  "VALUES (2, 'q', 'Qone', 'http://x.example/2', '2000', 1)")
    from app import playlist
    playlist._write_channels(1)
    fake_plex.CHANNELS["77.1"] = ("KNEW", "77.1 KNEW (NBC)", "id-77-1")
    try:
        sync.full_sync()
    finally:
        fake_plex.CHANNELS.pop("77.1", None)
    new = db.one("SELECT vcn FROM playlist_channels WHERE ext_key = 'k'")["vcn"]
    assert new not in {str(n) for n in range(1000, 2001)} | {"77.1"}
    assert db.one("SELECT COUNT(*) c FROM channels WHERE vcn = ?", (new,))["c"] == 1
    assert db.one("SELECT COUNT(*) c FROM playlist_channels WHERE vcn = ?", (new,))["c"] == 1


def test_plex_first_reads_the_shared_guid_helper():
    import inspect
    assert "guid_source(" in inspect.getsource(passes._plex_first)
    assert 'startswith("plex://")' not in inspect.getsource(passes._plex_first)


# ---- phase 3 fixes: bookings, times ----

def _busy_playlist(vcn="1000"):
    from app import playlist, tuner
    with db.tx() as c:
        pid = c.execute("INSERT INTO playlists (name, location, max_streams, enabled) "
                        "VALUES ('P', 'x', 1, 1)").lastrowid
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, number, "
                  "vcn, enabled) VALUES (?, 'k', 'P1', 'http://x.example/1', ?, ?, 1)",
                  (pid, vcn, vcn))
    playlist._sync_box(pid)
    _bare_channel(vcn, "m3u")
    box = db.one("SELECT * FROM tuner_boxes WHERE address = ?", (f"playlist:{pid}",))
    tuner.hold(4242, box["id"], vcn)
    return tuner


def test_a_booking_for_later_is_taken_while_every_playlist_stream_is_busy(
        client, no_plex):
    tn = _busy_playlist()
    try:
        r = _manual(client, vcn="1000")
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
    finally:
        tn.release(4242)


def test_watching_now_still_refuses_while_every_playlist_stream_is_busy(no_plex):
    import pytest

    from app import tuner as tn
    tuner = _busy_playlist()
    try:
        with pytest.raises(tn.NoTunerFree):
            tn.check("1000")
        tn.check("1000", later=True)
    finally:
        tuner.release(4242)


def test_a_manual_time_with_the_browsers_offset_is_that_moment(client, no_plex, tuner):
    _bare_channel()
    db.set_setting("timezone", "UTC")
    s = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW + H))
    e = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW + 2 * H))
    # The same two moments, said in a zone five hours east of the house.
    east = lambda t: time.strftime("%Y-%m-%dT%H:%M", time.gmtime(t + 5 * 3600)) + "+05:00"  # noqa: E731
    r = client.post("/api/record/manual", data={
        "vcn": "5.1", "starts_at": east(NOW + H), "stops_at": east(NOW + 2 * H)})
    assert r.status_code == 200, r.text
    rec = db.one("SELECT starts_at, stops_at FROM recordings WHERE kind = 'recording'")
    assert (rec["starts_at"], rec["stops_at"]) == (
        int(time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M")) - time.timezone),
        int(time.mktime(time.strptime(e, "%Y-%m-%dT%H:%M")) - time.timezone))


def test_the_same_manual_booking_twice_is_refused(client, no_plex, tuner):
    _bare_channel()
    assert _manual(client).status_code == 200
    again = _manual(client)
    assert again.status_code == 409 and again.json()["ok"] is False
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 1
    assert _manual(client, start=NOW + 3 * H).status_code == 200


HTTPS = {"X-Forwarded-Proto": "https"}


def _signed_in_house(client):
    """Sign-in on, one owner, and a television paired with its own key."""
    from app import auth
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    asked = client.post("/api/tv/pair", data={"name": "Den"}, headers=HTTPS).json()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post("/api/tv/devices/approve", data={"code": asked["code"]}, headers=HTTPS)
    client.cookies.clear()
    key = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]},
                      headers=HTTPS).json()["key"]
    return {"Authorization": f"Bearer {key}", **HTTPS}


def _by_time_form():
    return {"vcn": "5.1", "starts_at": str(NOW + H), "stops_at": str(NOW + 2 * H),
            "title": "Late show"}


def test_a_paired_app_records_by_time_through_its_own_route(client, no_plex, tuner):
    _bare_channel()
    tv = _signed_in_house(client)
    r = client.post("/api/tv/record/manual", headers=tv, data=_by_time_form())
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert db.one("SELECT title FROM recordings WHERE kind = 'recording'")["title"] == "Late show"
    bad = client.post("/api/tv/record/manual", headers=tv, data={
        **_by_time_form(), "starts_at": str(NOW + 2 * H), "stops_at": str(NOW + H)})
    assert bad.status_code == 400


def test_by_time_booking_needs_a_key_and_a_device_key_stays_on_its_own_route(client, no_plex, tuner):
    _bare_channel()
    tv = _signed_in_house(client)
    for headers in (HTTPS, {**HTTPS, "Authorization": "Bearer not-a-real-key"}):
        r = client.post("/api/tv/record/manual", headers=headers, data=_by_time_form())
        assert r.status_code in (401, 403), r.text
    # A television's key opens /api/tv/ and nothing else.
    r = client.post("/api/record/manual", headers=tv, data=_by_time_form())
    assert r.status_code in (401, 403), r.text
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0
