"""The choice of recorder in the web app's own API, and what a television
client reads: the lists, the video, and how it is let in."""
import hmac
import json
import os
import time

import pytest

from app import auth, db, ondemand, paths, recorder
from app.routes import tv as tv_routes
from tests import fake_plex
from tests.test_recorder import _airing, _record, _until


def _live_airing():
    return db.one("SELECT id FROM airings WHERE premiere = 1 AND drm = 0")["id"]


# ---------- "Recorded by", in the booking ----------

def test_the_choice_is_offered_with_plex_as_the_default(client, synced, tuner):
    d = client.get("/api/record/options", params={"airing_id": _live_airing()}).json()
    assert d["recorder"] == {"available": True, "default": "plex"}


def test_the_default_setting_decides_what_a_plain_booking_does(client, synced, tuner):
    db.set_setting("recorder_default", "couchelephant")
    aid = _live_airing()
    d = client.get("/api/record/options", params={"airing_id": aid}).json()
    assert d["recorder"]["default"] == "couchelephant"
    r = client.post("/api/record", data={"airing_id": aid, "settings": "{}"}).json()
    assert r["recorder"] == "couchelephant"
    assert fake_plex.STATE.created == []


def test_recording_one_broadcast_with_couchelephant_and_cancelling_it(client, synced, tuner):
    aid = _live_airing()
    r = client.post("/api/record", data={"airing_id": aid, "settings": "{}",
                                         "recorder": "couchelephant"})
    assert r.json()["ok"] is True, r.json()
    assert db.one("SELECT state FROM recordings WHERE airing_id = ?", (aid,))["state"] \
        == "scheduled"
    assert fake_plex.STATE.created == [], "Plex was not asked to record it too"
    assert db.one("SELECT 1 FROM our_grabs WHERE airing_id = ?", (aid,)) is None

    r = client.post("/api/record/cancel", data={"airing_id": aid})
    assert r.json()["ok"] is True
    assert db.one("SELECT 1 FROM recordings WHERE airing_id = ?", (aid,)) is None


def test_a_broadcast_plex_already_has_is_not_recorded_twice(client, synced, tuner):
    aid = _live_airing()
    assert client.post("/api/record", data={"airing_id": aid, "settings": "{}"}).json()["ok"]
    r = client.post("/api/record", data={"airing_id": aid, "settings": "{}",
                                         "recorder": "couchelephant"})
    assert r.status_code == 409
    assert "already set to record" in r.json()["error"]
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0


def test_asking_for_our_recorder_where_it_cannot_run_says_why(client, synced, tuner,
                                                             monkeypatch):
    monkeypatch.setattr(recorder, "REC_DIR", "/nonexistent-ce-test")
    monkeypatch.setattr(recorder.paths, "_in_container", lambda: True)
    aid = _live_airing()
    d = client.get("/api/record/options", params={"airing_id": aid}).json()
    assert d["recorder"] == {"available": False, "default": "plex"}
    r = client.post("/api/record", data={"airing_id": aid, "settings": "{}",
                                         "recorder": "couchelephant"})
    assert r.status_code == 400
    assert "Mount one on the container" in r.json()["error"]


def test_a_pass_can_be_switched_to_our_recorder_and_says_so(client, synced, tuner):
    r = client.post("/api/rules", data={"kind": "series", "series": "Jeopardy!",
                                        "recorder": "couchelephant"})
    assert r.json()["ok"] is True, r.json()
    assert r.json()["ce_rule"] is True, "Plex cannot hold this rule"
    rule = [x for x in client.get("/api/rules").json()["rules"] if x["who"] == "ce"][0]
    assert rule["recorder"] == "couchelephant"
    assert fake_plex.STATE.created == []

    client.post(f"/api/rules/{rule['id']}", data={"recorder": "plex"})
    assert db.one("SELECT recorder FROM passes")["recorder"] == "plex"
    # Not sent means unchanged.
    client.post(f"/api/rules/{rule['id']}", data={"enabled": "1"})
    assert db.one("SELECT recorder FROM passes")["recorder"] == "plex"


# ---------- what a television reads ----------

def test_home_lists_what_is_recording_with_a_playlist_that_plays(client, tuner):
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "5.1", now - 60))
    recorder.tick()
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    uid = recorder.get(rec_id)["uid"]
    _until(lambda: recorder.view_info(uid)["segments"] > 0)

    home = client.get("/api/tv/home").json()
    card = home["live_now"][0]
    assert card["recorded_by"] == "couchelephant"
    assert (card["title"], card["subtitle"]) == ("Chiefs at Broncos", "NFL Football")
    assert card["playable"] is True and card["complete"] is False

    master = card["playlist"].replace("http://testserver", "")
    assert master.endswith("/master.m3u8")
    # The master playlist names the captions, or Apple's player never offers them.
    m = client.get(master)
    assert m.status_code == 200 and m.headers["cache-control"] == "no-store"
    assert 'INSTREAM-ID="CC1"' in m.text and 'CLOSED-CAPTIONS="cc"' in m.text
    assert "LANGUAGE=" not in m.text, "CC1 is in whatever language the station uses"
    assert m.text.rstrip().splitlines()[-1] == "index.m3u8"
    # "From the beginning" is carried through to the playlist it points at.
    assert client.get(master + "?start=0").text.rstrip().splitlines()[-1] \
        == "index.m3u8?start=0"

    path = master.replace("master.m3u8", "index.m3u8")
    pl = client.get(path)
    assert pl.status_code == 200
    assert pl.headers["cache-control"] == "no-store", "it changes while it records"
    assert "seg00000.ts" in pl.text and "#EXT-X-ENDLIST" not in pl.text
    assert client.get(path.replace("index.m3u8", "seg00000.ts")).status_code == 200
    # Asked to start at the beginning, the playlist says so itself. Apple's
    # player opens a growing playlist at its live end otherwise.
    assert "#EXT-X-START" not in pl.text
    first = client.get(path + "?start=0").text.splitlines()
    assert first[:2] == ["#EXTM3U", "#EXT-X-START:TIME-OFFSET=0,PRECISE=YES"]


def test_a_plex_recording_is_listed_and_never_playable(client, tuner):
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO plex_grabs (id, status, title, parent_title, channel_vcn, "
                  "begins_at, ends_at) VALUES ('g9', 'inprogress', 'Raiders at Chargers', "
                  "'NFL Football', '9.1', ?, ?)", (now - 600, now + 3000))
    card = client.get("/api/tv/home").json()["live_now"][0]
    assert card["recorded_by"] == "plex"
    assert card["playable"] is False
    assert card["note"] == "Cannot play while Plex is recording"


def test_the_video_paths_serve_nothing_but_the_viewing_copy(client, tuner):
    rec = _record()
    assert client.get(f"/hls/{rec['uid']}/index.m3u8").status_code == 200
    assert client.get(f"/hls/{rec['uid']}/broadcast.ts").status_code == 404
    assert client.get(f"/hls/{rec['uid']}/ffmpeg.log").status_code == 404
    assert client.get("/hls/../index.m3u8").status_code == 404
    assert client.get("/hls/" + "z" * 32 + "/index.m3u8").status_code == 404
    assert client.get("/hls/" + "z" * 32 + "/master.m3u8").status_code == 404


def test_what_is_on_now_follows_a_live_channel_into_the_next_programme(client, tuner):
    now = int(time.time())
    with db.tx() as c:
        for guid, title, summary, begins in (("p1", "First Show", "One.", now - 600),
                                             ("p2", "Second Show", "Two.", now + 600)):
            c.execute("INSERT INTO programs (guid, title, summary, type) "
                      "VALUES (?, ?, ?, 'episode')", (guid, title, summary))
            c.execute("INSERT INTO airings (id, program_guid, channel_vcn, channel_title, "
                      "begins_at, ends_at) VALUES (?, ?, '7.1', 'KTKA', ?, ?)",
                      ("air-" + guid, guid, begins, begins + 1200))
        cur = c.execute("INSERT INTO recordings (uid, kind, state, channel_vcn, "
                        "channel_title, started_at) VALUES (?, 'live', 'recording', "
                        "'7.1', 'KTKA', ?)", ("a" * 32, now))
        rec_id = cur.lastrowid
    d = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 0}).json()
    assert (d["program"]["title"], d["program"]["summary"]) == ("First Show", "One.")
    assert d["program"]["channel"]["number"] == "7.1"
    later = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 900}).json()
    assert later["program"]["title"] == "Second Show"


def test_a_live_channel_card_shows_the_picture_of_what_is_on(client, tuner):
    from app.routes import tv
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title, art, type) VALUES "
                  "('pa', 'Show', 'https://example.test/art.jpg', 'episode')")
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) "
                  "VALUES ('air-pa', 'pa', '8.1', ?, ?)", (now - 60, now + 600))
    assert tv._art_on_now("8.1") == "https://example.test/art.jpg"
    assert tv._art_on_now("99.1") == ""


def test_a_recording_the_guide_forgot_keeps_its_own_description(client, tuner):
    now = int(time.time())
    with db.tx() as c:
        cur = c.execute("INSERT INTO recordings (uid, kind, state, title, show_title, "
                        "summary, channel_vcn, channel_title, begins_at, ends_at, "
                        "started_at) VALUES (?, 'recording', 'finished', 'Pilot', "
                        "'The Show', 'Kept at booking.', '9.1', 'KMBC', ?, ?, ?)",
                        ("b" * 32, now - 9000, now - 7200, now - 9000))
        rec_id = cur.lastrowid
    d = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 60}).json()
    assert d["program"]["title"] == "The Show"
    assert d["program"]["summary"] == "Kept at booking."
    assert client.get("/api/tv/recordings/999999/now").status_code == 404


def test_a_position_is_kept_and_counts_as_watching(client, tuner):
    rec = _record()
    r = client.post(f"/api/tv/recordings/{rec['id']}/position", data={"seconds": "754.5"})
    assert r.json()["ok"] is True
    got = client.get(f"/api/tv/recordings/{rec['id']}").json()["recording"]
    assert got["position"] == 754.5
    assert recorder.watched_recently(recorder.get(rec["id"]))
    assert rec["id"] in [x["id"] for x in client.get("/api/tv/home").json()["recent"]]


def test_live_viewing_starts_a_session_and_keepalive_holds_it(client, tuner):
    r = client.post("/api/tv/live/9.1").json()
    assert r["ok"] is True
    rec_id = r["recording"]["id"]
    _until(lambda: tuner.live == ["9.1"])
    assert client.post(f"/api/tv/live/{rec_id}/keepalive").json()["ok"] is True
    assert r["recording"]["pause_limit"] == 30 * 60, "the players are told the limit"
    # A live session is not a recording, and is not listed as one.
    home = client.get("/api/tv/home").json()
    assert home["live_now"] == [] and home["recent"] == []
    assert client.post(f"/api/tv/live/{rec_id}/stop").json()["ok"] is True
    assert recorder.get(rec_id) is None


def test_live_tv_left_while_playing_gives_the_tuner_back_in_a_minute(client, tuner):
    """An app closed or put away while live TV plays sends nothing more. Only
    a pause the person made holds the tuner for the pause limit."""
    import time
    playing = client.post("/api/tv/live/9.1").json()["recording"]["id"]
    paused = client.post("/api/tv/live/5.1").json()["recording"]["id"]
    _until(lambda: len(tuner.live) == 2)
    # Both have been playing: the clock jump below is a viewer who left, not a
    # channel that never sent anything (which fails after a minute).
    _until(lambda: all(recorder._jobs.get(i) and recorder._jobs[i].capture
                       and recorder._jobs[i].capture.bytes for i in (playing, paused)))
    assert client.post(f"/api/tv/live/{playing}/keepalive", data={"paused": "0"}).json()["ok"]
    assert client.post(f"/api/tv/live/{paused}/keepalive", data={"paused": "1"}).json()["ok"]
    recorder.tick(now=int(time.time()) + recorder.LIVE_IDLE_SECONDS + 5)
    assert recorder.get(playing) is None, "the playing one was left: its tuner goes back"
    assert recorder.get(paused) is not None, "the paused one is held for the pause limit"
    _until(lambda: len(tuner.live) == 1)


def test_a_paused_channel_whose_app_went_quiet_gives_its_tuner_to_a_new_start(client, tuner):
    """A television paused, then closed or updated, sends nothing more and is
    held for the pause limit. Starting another channel that needs the one
    tuner takes it back, instead of "every tuner is in use" for half an hour."""
    tuner.total = 1
    held = client.post("/api/tv/live/9.1").json()["recording"]["id"]
    _until(lambda: tuner.live == ["9.1"])
    _until(lambda: recorder._jobs.get(held) and recorder._jobs[held].capture
           and recorder._jobs[held].capture.bytes)
    assert client.post(f"/api/tv/live/{held}/keepalive", data={"paused": "1"}).json()["ok"]
    recorder._set(held, watched_at=int(time.time()) - recorder.LIVE_IDLE_SECONDS - 5)
    r = client.post("/api/tv/live/5.1")
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert recorder.get(held) is None
    assert "another channel needed the tuner" in recorder.ended_why(held)
    _until(lambda: tuner.live == ["5.1"])


def test_a_paused_channel_still_heard_from_keeps_its_tuner(client, tuner):
    """A pause on a television still sending keepalives is someone coming
    back: another start does not take its tuner."""
    tuner.total = 1
    held = client.post("/api/tv/live/9.1").json()["recording"]["id"]
    _until(lambda: tuner.live == ["9.1"])
    _until(lambda: recorder._jobs.get(held) and recorder._jobs[held].capture
           and recorder._jobs[held].capture.bytes)
    assert client.post(f"/api/tv/live/{held}/keepalive", data={"paused": "1"}).json()["ok"]
    r = client.post("/api/tv/live/5.1")
    assert r.status_code in (400, 409) and r.json()["ok"] is False
    assert recorder.get(held) is not None


def test_live_viewing_of_a_channel_we_cannot_decode_is_refused(client, tuner):
    tuner.extra = [{"GuideNumber": "109.1", "AudioCodec": "AC4", "URL": "x"}]
    r = client.post("/api/tv/live/109.1")
    assert r.status_code == 400 and "ATSC 3.0" in r.json()["error"]


# ---------- letting a television in ----------

def test_with_sign_in_off_a_television_needs_no_pairing(client, tuner):
    hello = client.get("/api/tv/hello").json()
    assert hello["pairing_required"] is False
    assert client.get("/api/tv/home").status_code == 200


def test_hello_carries_the_install_id_the_announcement_carries(client, tuner):
    from app import announce
    hello = client.get("/api/tv/hello").json()
    assert hello["id"] == paths.install_id() == announce.txt()["id"]


def test_with_sign_in_on_a_television_pairs_by_code(client, tuner):
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    assert client.get("/api/tv/home").status_code == 401
    assert client.get("/api/tv/hello").json()["pairing_required"] is True

    asked = client.post("/api/tv/pair", data={"name": "Living room"}).json()
    assert len(asked["code"]) == 6
    assert client.post("/api/tv/pair/poll",
                       data={"secret": asked["secret"]}).json()["approved"] is False
    # The television cannot approve itself.
    assert client.post("/api/tv/devices/approve",
                       data={"code": asked["code"]}).status_code == 401

    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    assert client.post("/api/tv/devices/approve",
                       data={"code": asked["code"].lower()}).json()["name"] == "Living room"
    client.cookies.clear()

    got = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]}).json()
    key = got["key"]
    # Handed over once. The secret is spent.
    assert client.post("/api/tv/pair/poll",
                       data={"secret": asked["secret"]}).status_code == 404

    tv = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/tv/home", headers=tv).status_code == 200
    assert client.get("/api/tv/hello", headers=tv).json()["paired"] is True
    # The key opens the television's own pages and nothing else.
    assert client.get("/api/schedule", headers=tv).status_code == 401
    assert client.get("/api/tv/devices", headers=tv).status_code == 401
    assert key not in str(db.query("SELECT * FROM tv_devices")[0]["key_hash"])


def test_a_viewer_account_cannot_approve_a_television(client, tuner):
    db.set_setting("auth_mode", "local")
    auth.create_user("owner", "a-good-password")
    kid = auth.create_user("kid", "a-good-password", role="user")
    asked = client.post("/api/tv/pair", data={"name": "Den"}).json()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(kid))
    assert client.post("/api/tv/devices/approve",
                       data={"code": asked["code"]}).status_code == 403


def test_a_removed_television_is_locked_out(client, tuner):
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    asked = client.post("/api/tv/pair", data={"name": "Den"}).json()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post("/api/tv/devices/approve", data={"code": asked["code"]})
    dev = client.get("/api/tv/devices").json()["devices"][0]["id"]
    client.cookies.clear()
    key = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]}).json()["key"]
    tv = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/tv/home", headers=tv).status_code == 200
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post(f"/api/tv/devices/{dev}/delete")
    client.cookies.clear()
    assert client.get("/api/tv/home", headers=tv).status_code == 401


# ---------- the guide, recording and deleting from a television ----------

def _pair(client, allow_delete=False):
    """A television let in, the way the app does it. Answers its headers."""
    asked = client.post("/api/tv/pair", data={"name": "Den"}).json()
    key = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]}).json()["key"]
    if allow_delete:
        dev = db.one("SELECT id FROM tv_devices ORDER BY id DESC")["id"]
        client.post(f"/api/tv/devices/{dev}/settings", data={"allow_delete": "1"})
    return {"Authorization": f"Bearer {key}"}


def test_with_sign_in_off_a_television_still_gets_a_key_of_its_own(client, tuner):
    """Its settings hang off it, so it registers even when nothing guards the door."""
    assert client.get("/api/tv/hello").json()["paired"] is False
    tv = _pair(client)
    hello = client.get("/api/tv/hello", headers=tv).json()
    assert hello["paired"] is True and hello["can_delete"] is False
    assert [d["name"] for d in client.get("/api/tv/devices").json()["devices"]] == ["Den"]


def test_the_guide_lists_channels_with_what_is_on_from_now(client, tuner):
    now = int(time.time())
    _airing("a-now", "g-now", "5.1", now - 600, title="On Now")
    _airing("a-next", "g-next", "5.1", now + 3000, title="On Next")
    _airing("a-old", "g-old", "5.1", now - 9000, title="Long Over")
    recorder.book(_airing("a-next", "g-next", "5.1", now + 3000, title="On Next"))
    g = client.get("/api/tv/guide").json()
    row = [c for c in g["channels"] if c["channel"]["number"] == "5.1"][0]
    assert [p["title"] for p in row["programs"]] == ["On Now", "On Next"]
    assert [p["recording"] for p in row["programs"]] == [None, "couchelephant"]
    assert row["watchable"] is True


def test_a_programme_says_what_recording_every_one_would_mean(client, tuner):
    now = int(time.time())
    _airing("a1", "g1", "5.1", now + 600)
    with db.tx() as c:
        c.execute("INSERT INTO teams (id, name) VALUES (236, 'Chiefs')")
    p = client.get("/api/tv/program", params={"airing_id": "a1"}).json()["program"]
    assert p["teams"] == [{"id": 236, "name": "Chiefs", "followed": False}]
    assert p["series"] == "", "a game is followed by its team, not by 'NFL Football'"
    assert p["recordable"] is True and p["recording"] is None


def test_a_television_records_one_broadcast_and_cancels_it(client, tuner, plex):
    now = int(time.time())
    _airing("a1", "g1", "5.1", now + 600)
    tv = _pair(client)
    r = client.post("/api/tv/record", data={"airing_id": "a1"}, headers=tv).json()
    assert r["ok"] is True and r["recorder"] == "couchelephant"
    up = client.get("/api/tv/recordings", headers=tv).json()["upcoming"]
    assert [(u["title"], u["booked_by"], u["recorder"]) for u in up] == \
        [("Chiefs at Broncos", "One recording", "couchelephant")]
    assert client.post("/api/tv/record/cancel", data={"airing_id": "a1"},
                       headers=tv).json()["ok"] is True
    assert client.get("/api/tv/recordings", headers=tv).json()["upcoming"] == []


def test_a_television_follows_a_team_and_the_list_names_the_pass(client, tuner, plex):
    now = int(time.time())
    _airing("a1", "g1", "5.1", now + 600)
    with db.tx() as c:
        c.execute("INSERT INTO teams (id, name) VALUES (236, 'Chiefs')")
    r = client.post("/api/tv/record", data={"airing_id": "a1", "scope": "team",
                                            "team_id": "236"}).json()
    assert r["ok"] is True, r
    up = client.get("/api/tv/recordings").json()["upcoming"]
    assert [(u["booked_by"], u["booked_kind"], u["recorder"]) for u in up] == \
        [("Chiefs pass", "pass", "couchelephant")]
    assert fake_plex.STATE.created == []


def test_following_from_a_television_keeps_an_existing_pass_and_its_limits(client, tuner, plex):
    with db.tx() as c:
        c.execute("INSERT INTO teams (id, name) VALUES (236, 'Chiefs')")
        c.execute("INSERT INTO passes (kind, team_id, team_name, uid, networks, enabled, "
                  "created_at) VALUES ('team', 236, 'Chiefs', 'u1', ?, 1, 0)", ('["CBS"]',))
    now = int(time.time())
    _airing("a1", "g1", "5.1", now + 600)
    client.post("/api/tv/record", data={"airing_id": "a1", "scope": "team", "team_id": "236"})
    p = db.one("SELECT * FROM passes")
    assert (p["recorder"], p["networks"]) == ("couchelephant", '["CBS"]')
    assert db.one("SELECT COUNT(*) c FROM passes")["c"] == 1


def test_recorded_is_sorted_by_programme_and_says_what_kind_each_is(client, tuner):
    _record("5.1", title="Zebra Hour", show="Zebra Hour")
    with db.tx() as c:
        c.execute("UPDATE programs SET section = 'sports' WHERE guid = 'g-9.1'")
    b = _record("9.1", title="Apples at Pears", show="Autumn Football")
    recs = client.get("/api/tv/recordings").json()["recorded"]
    assert [r["group"] for r in recs] == ["Autumn Football", "Zebra Hour"]
    assert recs[0]["id"] == b["id"]


def test_a_television_cannot_delete_until_its_own_setting_allows_it(client, tuner):
    rec = _record()
    tv = _pair(client)
    r = client.post(f"/api/tv/recordings/{rec['id']}/delete", headers=tv)
    assert r.status_code == 403 and "not allowed to delete" in r.json()["error"]
    assert recorder.get(rec["id"]) is not None
    dev = db.one("SELECT id FROM tv_devices")["id"]
    client.post(f"/api/tv/devices/{dev}/settings", data={"allow_delete": "1"})
    assert client.get("/api/tv/home", headers=tv).json()["can_delete"] is True
    assert client.post(f"/api/tv/recordings/{rec['id']}/delete", headers=tv).json()["ok"]
    assert recorder.get(rec["id"]) is None
    assert not os.path.exists(recorder.rec_dir(rec["uid"]))


def test_deleting_a_recording_plex_has_removes_it_from_plex_too(client, tuner, plex):
    from app import handover
    for k, v in (("recorder_shows_folder", "tv"), ("recorder_shows_section", "2")):
        db.set_setting(k, v)
    os.makedirs(os.path.join(handover.LIB_DIR, "tv"))
    rec = _record()
    handover.tick(wait=True)
    done = recorder.get(rec["id"])
    assert done["state"] == "in_plex" and os.path.exists(done["plex_path"])
    tv = _pair(client, allow_delete=True)
    assert client.post(f"/api/tv/recordings/{rec['id']}/delete", headers=tv).json()["ok"]
    assert fake_plex.STATE.library_deleted == [done["plex_rating_key"]]
    assert not os.path.exists(done["plex_path"]), "the file goes, not only the entry"
    assert recorder.get(rec["id"]) is None


def test_nothing_is_deleted_when_plex_cannot_be_reached(client, tuner, plex):
    from app import handover
    for k, v in (("recorder_shows_folder", "tv"), ("recorder_shows_section", "2")):
        db.set_setting(k, v)
    os.makedirs(os.path.join(handover.LIB_DIR, "tv"))
    rec = _record()
    handover.tick(wait=True)
    done = recorder.get(rec["id"])
    db.set_setting("plex_url", "http://127.0.0.1:1")
    r = client.post(f"/api/tv/recordings/{rec['id']}/delete")
    assert r.status_code == 409 and "Plex did not answer" in r.json()["error"]
    assert "nothing was deleted" in r.json()["error"]
    assert os.path.exists(done["plex_path"]) and recorder.get(rec["id"]) is not None


@pytest.mark.parametrize("status", [400, 403])
def test_plex_400_or_403_delete_refusal_explains_permissions_and_setting(
        client, tuner, plex, monkeypatch, status):
    from app import handover
    from app.plex import Plex, PlexError
    for k, v in (("recorder_shows_folder", "tv"), ("recorder_shows_section", "2")):
        db.set_setting(k, v)
    os.makedirs(os.path.join(handover.LIB_DIR, "tv"))
    rec = _record()
    handover.tick(wait=True)
    done = recorder.get(rec["id"])

    def refused(self, key):
        raise PlexError(f"delete of item {key} -> HTTP {status}", status)

    monkeypatch.setattr(Plex, "delete_item", refused)
    r = client.post(f"/api/tv/recordings/{rec['id']}/delete")
    assert r.status_code == 409
    err = r.json()["error"]
    assert f"Plex refused to delete it (HTTP {status})" in err
    assert "PUID" in err and "PGID" in err
    assert "Allow media deletion" in err
    assert "Plex did not answer" not in err
    assert os.path.exists(done["plex_path"]) and recorder.get(rec["id"]) is not None


def test_a_series_leads_with_its_name_and_sport_with_the_game(client, tuner):
    now = int(time.time())
    _airing("a-game", "g-game", "5.1", now - 600)             # sport, as _airing makes it
    _airing("a-ep", "g-ep", "9.1", now - 600, title="Eve of Destruction",
            show="Just Shoot Me")
    with db.tx() as c:
        c.execute("UPDATE programs SET section = 'tv' WHERE guid = 'g-ep'")
    rows = {c["channel"]["number"]: c["programs"][0]
            for c in client.get("/api/tv/guide").json()["channels"]}
    assert (rows["5.1"]["title"], rows["5.1"]["subtitle"]) == ("Chiefs at Broncos", "NFL Football")
    assert (rows["9.1"]["title"], rows["9.1"]["subtitle"]) == ("Just Shoot Me", "Eve of Destruction")


# ---------- which recorder a new recording starts with ----------

def test_the_recorder_is_the_default_wherever_it_is_on(client, synced, tuner, monkeypatch):
    db.set_setting("recorder_default", "auto")
    aid = _live_airing()
    assert client.get("/api/record/options",
                      params={"airing_id": aid}).json()["recorder"]["default"] == "couchelephant"
    monkeypatch.setattr(recorder, "REC_DIR", "/nonexistent-ce-test")
    assert client.get("/api/record/options",
                      params={"airing_id": aid}).json()["recorder"]["default"] == "plex"


def test_an_install_seeded_with_plex_moves_to_couchelephant_once_and_a_choice_sticks(clean_db):
    with db.tx() as c:
        c.execute("DELETE FROM settings WHERE key = 'recorder_default_auto'")
    db.set_setting("recorder_default", "plex")        # as 1.5.5 seeded it
    db.init()
    assert db.get_setting("recorder_default") == "couchelephant"
    db.set_setting("recorder_default", "auto")        # legacy 1.5.x value migrates too
    db.init()
    assert db.get_setting("recorder_default") == "couchelephant"
    db.set_setting("recorder_default", "plex")        # now somebody chose it
    db.init()
    assert db.get_setting("recorder_default") == "plex"


def test_recorder_default_normalizes_legacy_auto_on_read_and_save(client, monkeypatch):
    db.set_setting("recorder_default", "auto")
    assert client.get("/api/tv/settings").json()["values"]["recorder_default"] == "couchelephant"

    r = client.post("/api/tv/settings", data={"recorder_default": "auto"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert db.get_setting("recorder_default") == "couchelephant"

    r = client.post("/api/tv/settings", data={"recorder_default": "plex"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert db.get_setting("recorder_default") == "plex"

    r = client.post("/settings/recorder", data={"recorder_default": "auto"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert db.get_setting("recorder_default") == "couchelephant"

    assert client.post("/api/tv/settings", data={"recorder_default": "bogus"}).status_code == 400

    monkeypatch.setattr(recorder, "REC_DIR", "/nonexistent-ce-test")
    rec_list = client.get("/api/tv/recordings").json()
    assert rec_list["recorder_available"] is False
    assert "nonexistent-ce-test" in rec_list["recorder_note"]


# ---------- passes, from a television ----------

def _chiefs_pass(client):
    now = int(time.time())
    _airing("a1", "g1", "5.1", now + 600)
    with db.tx() as c:
        c.execute("INSERT INTO teams (id, name) VALUES (236, 'Chiefs')")
    client.post("/api/tv/record", data={"airing_id": "a1", "scope": "team", "team_id": "236"})
    return db.one("SELECT id FROM passes")["id"]


def test_the_passes_are_listed_by_the_tab_they_belong_in(client, tuner, plex):
    _chiefs_pass(client)
    client.post("/api/tv/record", data={"airing_id": "a1", "scope": "series"})
    got = client.get("/api/tv/recordings").json()
    tabs = {p["title"]: (p["tab"], p["recorder"], p["editable"]) for p in got["passes"]}
    assert tabs == {"Chiefs": ("sports", "couchelephant", True),
                    "NFL Football": ("season", "couchelephant", True)}
    assert got["recorder_available"] is True


def test_a_television_changes_one_thing_on_a_pass_and_nothing_else(client, tuner, plex):
    pid = _chiefs_pass(client)
    with db.tx() as c:
        c.execute("UPDATE passes SET networks = ?", ('["CBS"]',))
    r = client.post(f"/api/tv/passes/{pid}", data={"end_minutes": "30"}).json()
    assert r["ok"] is True
    p = db.one("SELECT * FROM passes")
    assert (p["recorder"], p["networks"], p["enabled"]) == ("couchelephant", '["CBS"]', 1)
    assert db.unjs(p["prefs"])["endOffsetMinutes"] == "30"
    client.post(f"/api/tv/passes/{pid}", data={"recorder": "plex", "enabled": "0"})
    p = db.one("SELECT * FROM passes")
    assert (p["recorder"], p["enabled"], p["networks"]) == ("plex", 0, '["CBS"]')
    listed = client.get("/api/tv/recordings").json()["passes"][0]
    assert (listed["end_minutes"], listed["enabled"], listed["networks"]) == (30, False, ["CBS"])


def test_padding_a_television_did_not_offer_is_not_stored(client, tuner, plex):
    pid = _chiefs_pass(client)
    client.post(f"/api/tv/passes/{pid}", data={"end_minutes": "7"})
    assert "endOffsetMinutes" not in (db.unjs(db.one("SELECT prefs FROM passes")["prefs"]) or {})


def test_removing_a_pass_leaves_what_it_booked(client, tuner, plex):
    pid = _chiefs_pass(client)
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 1
    assert client.post(f"/api/tv/passes/{pid}/delete").json()["ok"] is True
    assert db.one("SELECT COUNT(*) c FROM passes")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 1


def test_one_recording_moves_from_plex_to_couchelephant_and_back(client, synced, tuner):
    aid = _live_airing()
    assert client.post("/api/record", data={"airing_id": aid, "settings": "{}"}).json()["ok"]
    up = client.get("/api/tv/recordings").json()["upcoming"]
    assert [(u["recorder"], u["movable"]) for u in up] == [("plex", True)]

    r = client.post("/api/tv/record/move", data={"airing_id": aid, "recorder": "couchelephant"})
    assert r.json()["ok"] is True, r.json()
    assert db.one("SELECT 1 FROM recordings WHERE airing_id = ?", (aid,))
    assert db.one("SELECT 1 FROM our_grabs WHERE airing_id = ?", (aid,)) is None
    assert fake_plex.STATE.subscriptions == {}

    r = client.post("/api/tv/record/move", data={"airing_id": aid, "recorder": "plex"})
    assert r.json()["ok"] is True, r.json()
    assert db.one("SELECT 1 FROM recordings WHERE airing_id = ?", (aid,)) is None
    assert len(fake_plex.STATE.subscriptions) == 1


def test_a_recording_already_running_stays_with_couchelephant(client, tuner, plex):
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "5.1", now - 60))
    recorder.tick()
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    r = client.post("/api/tv/record/move", data={"airing_id": "a1", "recorder": "plex"})
    assert r.status_code == 409 and "already recording" in r.json()["error"]
    assert recorder.get(rec_id)["state"] == "recording"


def test_changing_who_records_a_pass_moves_what_it_already_booked(client, synced, tuner):
    """Seen on a live install: a team pass switched to CouchElephant kept its
    three booked games in Plex, still marked Recorded by Plex."""
    team = db.one("SELECT id, name FROM teams ORDER BY id LIMIT 1")
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, team_id, team_name, uid, enabled, created_at) "
                  "VALUES ('team', ?, ?, 'u1', 1, 0)", (team["id"], team["name"]))
    passes_mod = __import__("app.passes", fromlist=["x"])
    booked = [d for d in passes_mod.run_passes() if d["action"] == "scheduled"]
    assert booked, "the fixture guide has a game for this team"
    n = len(booked)
    assert len(fake_plex.STATE.subscriptions) == n
    pid = db.one("SELECT id FROM passes")["id"]

    r = client.post(f"/api/tv/passes/{pid}", data={"recorder": "couchelephant"}).json()
    assert r["ok"] is True and f"{n} booked recording(s) moved to CouchElephant" in r["message"]
    assert fake_plex.STATE.subscriptions == {}
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE pass_id = ?", (pid,))["c"] == n
    assert db.one("SELECT COUNT(*) c FROM our_grabs")["c"] == 0
    up = client.get("/api/tv/recordings").json()["upcoming"]
    assert {u["recorder"] for u in up} == {"couchelephant"}

    r = client.post(f"/api/tv/passes/{pid}", data={"recorder": "plex"}).json()
    assert f"{n} booked recording(s) moved to Plex" in r["message"]
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 0
    assert len(fake_plex.STATE.subscriptions) == n


def test_a_recording_that_has_started_does_not_move_with_its_pass(client, tuner, plex):
    pid = _chiefs_pass(client)
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'recording'")
    client.post(f"/api/tv/passes/{pid}", data={"recorder": "plex"})
    assert db.one("SELECT state FROM recordings")["state"] == "recording"


# ---------- settings and new passes, from the apps ----------

def test_the_apps_read_settings_without_any_secret(client, tuner):
    db.set_setting("plex_token", "the-real-token")
    db.set_setting("tmdb_key", "the-real-key")
    tv = _pair(client)
    d = client.get("/api/tv/settings", headers=tv).json()
    assert d["may_change"] is True, "sign-in off: anyone may, as in a browser"
    assert d["plex_token_set"] and d["tmdb_key_set"]
    assert "the-real-token" not in str(d) and "the-real-key" not in str(d)
    assert "plex_token" not in d["values"]
    assert d["values"]["live_pause_minutes"] == "30"


def test_the_apps_save_only_what_they_send_and_within_limits(client, tuner):
    tv = _pair(client)
    db.set_setting("recorder_trail_minutes", "3")
    r = client.post("/api/tv/settings", headers=tv,
                    data={"live_pause_minutes": "999", "timezone": "America/Chicago"})
    assert r.json()["ok"], r.json()
    assert db.get_setting("live_pause_minutes") == "240"
    assert db.get_setting("timezone") == "America/Chicago"
    assert db.get_setting("recorder_trail_minutes") == "3", "not sent, not changed"
    bad = client.post("/api/tv/settings", headers=tv, data={"recorder_encoder": "magic"})
    assert bad.status_code == 400
    # Never through here, whatever is sent.
    client.post("/api/tv/settings", headers=tv,
                data={"plex_token": "new", "auth_mode": "none"})
    assert db.get_setting("plex_token") != "new"


def test_with_sign_in_on_a_television_needs_leave_to_change_settings(client, tuner):
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    kid = auth.create_user("kid", "a-good-password", role="user")
    asked = client.post("/api/tv/pair", data={"name": "Den"}).json()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post("/api/tv/devices/approve", data={"code": asked["code"]})
    dev = client.get("/api/tv/devices").json()["devices"][0]["id"]
    client.cookies.clear()
    key = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]}).json()["key"]
    tv = {"Authorization": f"Bearer {key}"}

    assert client.get("/api/tv/settings", headers=tv).json()["may_change"] is False
    r = client.post("/api/tv/settings", headers=tv, data={"live_pause_minutes": "60"})
    assert r.status_code == 403
    assert db.get_setting("live_pause_minutes") != "60"

    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post(f"/api/tv/devices/{dev}/settings", data={"allow_settings": "1"})
    row = db.one("SELECT allow_delete, allow_settings FROM tv_devices")
    assert (row["allow_delete"], row["allow_settings"]) == (0, 1), "one flag at a time"
    # A viewer account in a browser is refused, as on the web page.
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(kid))
    assert client.post("/api/tv/settings",
                       data={"live_pause_minutes": "60"}).status_code == 403
    client.cookies.clear()

    assert client.get("/api/tv/hello", headers=tv).json()["can_change_settings"] is True
    assert client.post("/api/tv/settings", headers=tv,
                       data={"live_pause_minutes": "60"}).json()["ok"]
    assert db.get_setting("live_pause_minutes") == "60"


def test_the_web_forms_still_save_through_the_same_rules(client):
    client.post("/settings/recorder", data={"live_pause_minutes": "1",
                                            "recorder_shows_folder": "../etc/tv"})
    assert db.get_setting("live_pause_minutes") == "5"
    assert db.get_setting("recorder_shows_folder") == "etc/tv"


def test_the_plus_button_finds_a_show_and_follows_it(client, synced, tuner, monkeypatch):
    from app.sources import tmdb, tvmaze
    monkeypatch.setattr(tvmaze, "search", lambda q: [])
    monkeypatch.setattr(tmdb, "search", lambda q, key="": [])
    tv = _pair(client)
    found = client.get("/api/tv/passes/find", headers=tv,
                       params={"q": "quiz", "tab": "season"}).json()["results"]
    show = [f for f in found if f["kind"] == "series"][0]
    assert show["title"] == "Quiz Show" and not show["followed"]
    r = client.post("/api/tv/passes/new", headers=tv,
                    data={"kind": "series", "title": show["title"]}).json()
    assert r["ok"] and r["message"].startswith("Following Quiz Show")
    p = db.one("SELECT * FROM passes")
    assert p["series_title"] == "Quiz Show" and p["recorder"] == "couchelephant"
    assert client.get("/api/tv/passes/find", headers=tv).json()["results"] == []
    again = client.get("/api/tv/passes/find", headers=tv,
                       params={"q": "quiz"}).json()["results"]
    assert [f for f in again if f["title"] == "Quiz Show"][0]["followed"]
    assert "Already following" in client.post(
        "/api/tv/passes/new", headers=tv,
        data={"kind": "series", "title": "Quiz Show"}).json()["message"]


def test_the_plus_button_follows_a_team_from_the_catalogue(client, synced, tuner):
    tv = _pair(client)
    found = client.get("/api/tv/passes/find", headers=tv,
                       params={"q": "chiefs", "tab": "sports"}).json()["results"]
    assert found and found[0]["kind"] == "team"
    r = client.post("/api/tv/passes/new", headers=tv,
                    data={"kind": "team", "id": found[0]["id"],
                          "title": found[0]["title"]}).json()
    assert r["ok"], r
    assert db.one("SELECT kind, team_name FROM passes")["team_name"] == found[0]["title"]


def test_a_paired_devices_playlist_plays_with_no_headers_for_airplay(client, tuner):
    """A TV that gets the stream over AirPlay sends no Authorization header,
    so the playlist address asked for at play time carries its own pass."""
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "5.1", now - 60))
    recorder.tick()
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"))
    uid = recorder.get(rec_id)["uid"]
    _until(lambda: recorder.view_info(uid)["segments"] > 0)

    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    tv = _pair_signed_in(client, admin)
    # The list carries the plain address; the pass comes when play starts.
    card = client.get("/api/tv/home", headers=tv).json()["live_now"][0]
    assert "/hlsk/" not in card["playlist"]
    # An unpaired client gets nothing, from this route or the new ones.
    client.cookies.clear()
    assert client.get(f"/api/tv/recordings/{rec_id}/stream").status_code == 401
    assert client.get("/api/tv/schedule").status_code == 401
    assert client.get("/api/tv/expectations").status_code == 401
    got = client.get(f"/api/tv/recordings/{rec_id}/stream", headers=tv).json()
    assert "/hlsk/" in got["playlist"]
    master = got["playlist"].replace("http://testserver", "")

    assert client.get(master).status_code == 200            # no headers at all
    base = master.rsplit("/", 1)[0]
    assert "seg00000.ts" in client.get(base + "/index.m3u8").text
    assert client.get(base + "/seg00000.ts").status_code == 200

    def refused(path):
        return client.get(path, follow_redirects=False).status_code in (303, 401)
    # Another recording with this pass, a changed pass, and the plain address.
    assert refused(base.rsplit("/", 1)[0] + f"/{'0' * 32}/master.m3u8")
    assert refused(master.replace("/hlsk/", "/hlsk/8."))
    assert refused(f"/hls/{uid}/master.m3u8")
    # An old pass signed the way 1.5.20 first did (with the stored key hash
    # alone) fails closed.
    dev = db.one("SELECT id, key_hash FROM tv_devices")
    exp = int(time.time()) + 3600
    old = hmac.new(dev["key_hash"].encode(), f"{uid}.{exp}".encode(),
                   "sha256").hexdigest()[:32]
    assert refused(f"/hlsk/{dev['id']}.{exp}.{old}/{uid}/master.m3u8")
    # An expired pass, correctly signed, is refused.
    past = int(time.time()) - 5
    sig = tv_routes._stream_sig(dev["id"], dev["key_hash"], uid, past)
    assert refused(f"/hlsk/{dev['id']}.{past}.{sig}/{uid}/master.m3u8")
    # A device given a new key, then a deleted device, loses its passes.
    with db.tx() as c:
        c.execute("UPDATE tv_devices SET key_hash = 'rekeyed' WHERE id = ?", (dev["id"],))
    assert refused(master)
    with db.tx() as c:
        c.execute("UPDATE tv_devices SET key_hash = ? WHERE id = ?",
                  (dev["key_hash"], dev["id"]))
    assert client.get(master).status_code == 200
    with db.tx() as c:
        c.execute("DELETE FROM tv_devices WHERE id = ?", (dev["id"],))
    assert refused(master)


def test_the_access_log_hides_a_video_pass():
    from app.web import hide_pass
    assert hide_pass("/hlsk/3.1795.abcdef/aa/seg00001.ts") == "/hlsk/-/aa/seg00001.ts"
    assert hide_pass("/hls/aa/seg00001.ts") == "/hls/aa/seg00001.ts"


def _pair_signed_in(client, admin):
    asked = client.post("/api/tv/pair", data={"name": "Phone"}).json()
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    client.post("/api/tv/devices/approve", data={"code": asked["code"]})
    client.cookies.clear()
    key = client.post("/api/tv/pair/poll", data={"secret": asked["secret"]}).json()["key"]
    return {"Authorization": f"Bearer {key}"}


def test_the_schedule_and_what_is_awaited_are_open_to_a_television(client, tuner):
    """The apps' Agenda and Calendar read the web page's own rows."""
    now = int(time.time())
    recorder.book(_airing("a1", "g1", "5.1", now + 3600))
    got = client.get("/api/tv/schedule?limit=10").json()
    assert got["ok"] and got["more"] is False
    row = got["rows"][0]
    assert row["who"] == "ce" and row["channel"]["number"] == "5.1"
    # A window, as a month asks for it.
    assert client.get(f"/api/tv/schedule?start={now + 7200}&end={now + 9000}").json()["rows"] == []
    assert client.get("/api/tv/expectations").json()["ok"] is True
    # No failure recorded for an airing nobody tried: the web's own answer.
    assert client.get("/api/tv/schedule/failure?airing_id=nope").status_code == 404
    assert client.post("/api/tv/schedule/retry", data={"airing_id": "nope"}).status_code in (400, 404)


def test_a_recorded_schedule_row_names_its_recording_and_an_aged_out_one_has_no_details(client, tuner):
    """A row that has recorded opens the recording, not the guide, which
    forgets a broadcast soon after it airs."""
    now = int(time.time())
    with db.tx() as c:
        cur = c.execute("INSERT INTO recordings (uid, kind, state, title, show_title, "
                        "channel_vcn, channel_title, begins_at, ends_at, airing_id) "
                        "VALUES (?, 'recording', 'finished', 'Old One', 'Old One', '9.1', "
                        "'KMBC', ?, ?, 'long-gone')", ("c" * 32, now - 9000, now - 7200))
        rec_id = cur.lastrowid
    rows = client.get("/api/tv/schedule?limit=50").json()["rows"]
    row = next(r for r in rows if r["id"] == f"ce:{rec_id}")
    assert row["recording_id"] == rec_id
    assert client.get("/api/tv/program?airing_id=long-gone").status_code == 404
    rec = next(r for r in client.get("/api/tv/recordings").json()["recorded"] if r["id"] == rec_id)
    assert rec["guide_airing_id"] is None
    # One still in the guide says which airing its Details open.
    live = recorder.book(_airing("a9", "g9", "5.1", now + 3600))
    rec = client.get(f"/api/tv/recordings/{live}").json()["recording"]
    assert rec["guide_airing_id"] == "a9"


def test_the_pass_secret_is_made_once_even_when_asked_at_the_same_time(client, tuner):
    import threading
    path = os.path.join(os.path.dirname(db.DB_PATH), "stream.secret")
    if os.path.exists(path):
        os.unlink(path)
    tv_routes._secret_cache.clear()
    got = []

    def ask():
        tv_routes._secret_cache.clear()      # as if each were a fresh process
        got.append(tv_routes._stream_secret())
    threads = [threading.Thread(target=ask) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with open(path, "rb") as f:
        assert len(set(got)) == 1 and got[0] == f.read()
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    assert not [n for n in os.listdir(os.path.dirname(path)) if n.endswith(".tmp")]


def test_an_unreadable_pass_secret_is_a_handled_error_not_a_500(client, tuner):
    now = int(time.time())
    rec_id = recorder.book(_airing("a1", "g1", "5.1", now - 60))
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    tv = _pair_signed_in(client, admin)
    client.cookies.clear()
    path = os.path.join(os.path.dirname(db.DB_PATH), "stream.secret")
    if os.path.exists(path):
        os.unlink(path)
    tv_routes._secret_cache.clear()
    os.makedirs(path)                       # a folder where the file should be
    try:
        got = client.get(f"/api/tv/recordings/{rec_id}/stream", headers=tv)
        assert got.status_code == 503 and "AirPlay" in got.json()["error"]
        dev = db.one("SELECT id, key_hash FROM tv_devices")
        exp = int(time.time()) + 600
        assert client.get(f"/hlsk/{dev['id']}.{exp}.{'0' * 32}/{'0' * 32}/master.m3u8",
                          follow_redirects=False).status_code in (303, 401)
    finally:
        os.rmdir(path)
        tv_routes._secret_cache.clear()


# ---------- "Record every episode" with the web's options, from an app ----------

def _series_airing():
    return db.one("SELECT a.id FROM airings a JOIN programs p ON p.guid = a.program_guid "
                  "WHERE a.drm = 0 AND (p.teams IS NULL OR p.teams IN ('', '[]')) "
                  "AND p.grandparent_title IS NOT NULL AND p.grandparent_title != '' "
                  "LIMIT 1")["id"]


def _game():
    """A broadcast with a team in it, and that team."""
    for r in db.query("SELECT a.id, p.teams FROM airings a "
                      "JOIN programs p ON p.guid = a.program_guid WHERE a.drm = 0"):
        teams = [t for t in db.unjs(r["teams"]) or [] if t.get("name")]
        if teams:
            t = db.one("SELECT id, name FROM teams WHERE name = ?", (teams[0]["name"],))
            if t:
                return r["id"], t
    raise AssertionError("the synced guide has no game with a known team")


def test_record_every_episode_offers_plex_s_recurring_choices_first(client, synced, tuner):
    d = client.get("/api/tv/record/options",
                   params={"airing_id": _series_airing(), "scope": "series"}).json()
    assert d["ok"] is True, d
    assert d["templates"] and all(not t["one_shot"] for t in d["templates"])
    picked = [t for t in d["templates"] if t["index"] == d["pick"]][0]
    assert picked["title"] == "All Episodes"
    ids = [s["id"] for s in picked["settings"]]
    assert "minVideoQuality" in ids and "oneShot" not in ids
    assert d["recorder"] == {"available": True, "default": "couchelephant"}
    assert d["networks"] and d["channels"]


def test_record_every_game_picks_the_team_s_rule_not_the_league_s(client, synced, tuner):
    aid, team = _game()
    d = client.get("/api/tv/record/options",
                   params={"airing_id": aid, "scope": "team",
                           "team_id": str(team["id"])}).json()
    assert d["ok"] is True, d
    picked = [t for t in d["templates"] if t["index"] == d["pick"]][0]
    assert team["name"] in picked["title"]


def test_record_all_keeps_the_chosen_settings_and_sources(client, synced, tuner):
    aid = _series_airing()
    d = client.get("/api/tv/record/options",
                   params={"airing_id": aid, "scope": "series"}).json()
    net = d["networks"][0]["name"]
    r = client.post("/api/tv/record/all", data={
        "airing_id": aid, "template": str(d["pick"]),
        "settings": '{"startOffsetMinutes": "5", "endOffsetMinutes": "30"}',
        "networks": f'["{net}"]', "channels": "[]", "recorder": "couchelephant"}).json()
    assert r["ok"] is True, r
    p = db.one("SELECT * FROM passes")
    assert p["kind"] == "series" and p["recorder"] == "couchelephant"
    assert db.unjs(p["networks"]) == [net]
    prefs = db.unjs(p["prefs"])
    assert (prefs["startOffsetMinutes"], prefs["endOffsetMinutes"]) == ("5", "30")
    assert fake_plex.STATE.created == [], "CouchElephant keeps the rule"


def test_record_all_with_plex_and_no_limit_is_plex_s_own_rule(client, synced, tuner):
    aid = _series_airing()
    d = client.get("/api/tv/record/options",
                   params={"airing_id": aid, "scope": "series"}).json()
    r = client.post("/api/tv/record/all", data={
        "airing_id": aid, "template": str(d["pick"]), "settings": "{}",
        "recorder": "plex"}).json()
    assert r["ok"] is True, r
    assert fake_plex.STATE.created, "Plex was asked to follow it"
    assert db.one("SELECT COUNT(*) c FROM passes")["c"] == 0


# ---------- The + button asks how first, with the web's Add options ----------

def test_a_new_series_pass_offers_the_web_s_options(client, synced, tuner):
    tv = _pair(client)
    d = client.get("/api/tv/passes/options", headers=tv,
                   params={"kind": "series", "title": "Quiz Show"}).json()
    assert d["ok"] is True, d
    assert d["templates"] and all(not t["one_shot"] for t in d["templates"])
    assert d["pick"] == d["templates"][0]["index"]
    assert d["recorder"] == {"available": True, "default": "couchelephant"}
    assert d["networks"] and d["channels"]


def test_a_new_series_pass_keeps_the_chosen_sources_and_settings(client, synced, tuner):
    tv = _pair(client)
    d = client.get("/api/tv/passes/options", headers=tv,
                   params={"kind": "series", "title": "Quiz Show"}).json()
    net = d["networks"][0]["name"]
    r = client.post("/api/tv/passes/create", headers=tv, data={
        "kind": "series", "title": "Quiz Show", "template": str(d["pick"]),
        "settings": '{"startOffsetMinutes": "5"}', "networks": f'["{net}"]',
        "channels": "[]", "recorder": "couchelephant"}).json()
    assert r["ok"] is True, r
    p = db.one("SELECT * FROM passes")
    assert p["series_title"] == "Quiz Show" and p["recorder"] == "couchelephant"
    assert db.unjs(p["networks"]) == [net]
    assert db.unjs(p["prefs"])["startOffsetMinutes"] == "5"
    again = client.post("/api/tv/passes/create", headers=tv, data={
        "kind": "series", "title": "Quiz Show", "template": str(d["pick"]),
        "recorder": "couchelephant"})
    assert again.status_code == 409 and "already follow" in again.json()["error"]


def test_a_new_team_pass_from_the_catalogue_gets_sports_padding(client, synced, tuner):
    tv = _pair(client)
    found = client.get("/api/tv/passes/find", headers=tv,
                       params={"q": "chiefs", "tab": "sports"}).json()["results"][0]
    d = client.get("/api/tv/passes/options", headers=tv,
                   params={"kind": "team", "id": found["id"],
                           "title": found["title"]}).json()
    assert d["ok"] is True, d
    end = [s for t in d["templates"] for s in t["settings"]
           if s["id"] == "endOffsetMinutes"]
    assert end and end[0]["value"] == "30"
    r = client.post("/api/tv/passes/create", headers=tv, data={
        "kind": "team", "id": found["id"], "title": found["title"],
        "template": str(d["pick"]), "recorder": "couchelephant"}).json()
    assert r["ok"] is True, r
    assert db.one("SELECT team_name FROM passes")["team_name"] == found["title"]


def test_an_announced_series_pass_keeps_its_options(client, synced, tuner, monkeypatch):
    from app.sources import tmdb, tvmaze
    monkeypatch.setattr(tvmaze, "search", lambda q: [])
    monkeypatch.setattr(tmdb, "search", lambda q, key="": [])
    tv = _pair(client)
    d = client.get("/api/tv/passes/options", headers=tv,
                   params={"kind": "announced", "title": "Not Yet Aired"}).json()
    assert d["ok"] is True, d
    net = d["networks"][0]["name"]
    r = client.post("/api/tv/passes/create", headers=tv, data={
        "kind": "announced", "id": "tvmaze:123", "title": "Not Yet Aired",
        "template": str(d["pick"]), "networks": f'["{net}"]',
        "recorder": "couchelephant"}).json()
    assert r["ok"] is True, r
    p = db.one("SELECT * FROM passes")
    assert p["series_title"] == "Not Yet Aired" and p["recorder"] == "couchelephant"
    assert db.unjs(p["networks"]) == [net]


def test_settings_endpoints_work_without_a_library_mount(client, tuner, monkeypatch):
    from app import handover
    monkeypatch.setattr(handover, "LIB_DIR", None)
    tv = _pair(client)
    lib = client.get("/api/tv/settings", headers=tv).json()["library"]
    assert lib["mounted"] is False
    r = client.get("/api/recorder/status")
    assert r.status_code == 200
    assert r.json()["library"]["mounted"] is False


def test_a_paired_tv_cannot_turn_the_announcement_off(client, tuner):
    tv = _pair(client)
    db.set_setting("announce", "1")
    client.post("/api/tv/settings", headers=tv, data={"announce": "0"})
    assert db.get_setting("announce") == "1"


# ---------- the notification test says whether it passed ----------

def test_the_notification_test_says_passed_only_when_it_was_sent(client, tuner, monkeypatch):
    from app import notify
    tv = _pair(client)
    for said, passed in [("OK, sent to Phone.", True),
                         ("Failed: connection refused", False),
                         ("That destination no longer exists.", False),
                         ("Needs a webhook address.", False)]:
        monkeypatch.setattr(notify, "test", lambda dest_id, said=said: said)
        r = client.post("/api/tv/settings/notify/1/test", headers=tv).json()
        assert r == {"ok": True, "passed": passed, "message": said}, said


def test_a_destination_that_is_gone_fails_the_notification_test(client, tuner):
    tv = _pair(client)
    r = client.post("/api/tv/settings/notify/999/test", headers=tv).json()
    assert r["passed"] is False and "no longer exists" in r["message"]


def test_tv_endpoints_upgrade_urls_behind_https_reverse_proxy(client, tuner):
    from app.guides import index as guide_index

    rec = _record()
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "UPDATE channels SET logo_path = 'logo.png', title = 'Proxy Channel', shown = 1 WHERE vcn = ?",
            (rec["channel_vcn"],),
        )
        c.execute("UPDATE recordings SET title = 'Proxy Recording' WHERE id = ?", (rec["id"],))
        c.execute(
            "INSERT OR IGNORE INTO programs (guid, title, section) VALUES ('p-proxy', 'Proxy Show', 'shows')"
        )
        c.execute(
            "INSERT OR IGNORE INTO airings (id, program_guid, channel_vcn, channel_title, begins_at, ends_at) "
            "VALUES ('air-proxy', 'p-proxy', ?, 'Proxy Chan', ?, ?)",
            (rec["channel_vcn"], now - 300, now + 3600),
        )
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)

    proxy_headers = [
        {"X-Forwarded-Proto": "https"},
        {"X-Forwarded-Proto": "https, http"},
        {"CF-Visitor": '{"scheme":"https"}'},
        {"Forwarded": "for=1.2.3.4;proto=https"},
        {"Referer": "https://testserver/home"},
        {"Origin": "https://testserver"},
    ]

    for hdrs in proxy_headers:
        home = client.get("/api/tv/home", headers=hdrs).json()
        recent = home["recent"][0]
        assert recent["art"].startswith("https://testserver/"), hdrs
        assert recent["channel"]["logo"].startswith("https://testserver/"), hdrs
        assert recent["playlist"].startswith("https://testserver/"), hdrs

        recs = client.get("/api/tv/recordings", headers=hdrs).json()
        rcard = recs["recorded"][0]
        assert rcard["art"].startswith("https://testserver/"), hdrs
        assert rcard["channel"]["logo"].startswith("https://testserver/"), hdrs
        assert rcard["playlist"].startswith("https://testserver/"), hdrs

        guide = client.get("/api/tv/guide", params={"paged": 1, "start": now}, headers=hdrs).json()
        gch = next(ch for ch in guide["channels"] if ch["channel"]["number"] == rec["channel_vcn"])
        assert gch["channel"]["logo"].startswith("https://testserver/"), hdrs

        search = client.get(
            "/api/tv/guide/search", params={"q": "Proxy"}, headers=hdrs
        ).json()
        assert search["airings"], hdrs
        assert search["airings"][0]["channel"]["logo"].startswith("https://testserver/"), hdrs
        assert search["recordings"][0]["art"].startswith("https://testserver/"), hdrs
        assert search["recordings"][0]["playlist"].startswith("https://testserver/"), hdrs

    # Cross-host Referer or Origin must not upgrade plain HTTP requests.
    cross = client.get("/api/tv/home", headers={"Referer": "https://other.example/home"}).json()
    assert cross["recent"][0]["art"].startswith("http://testserver/")
    assert cross["recent"][0]["playlist"].startswith("http://testserver/")


# ---------- the live scrub bar: the program's own window ----------

def _live_session(newest_end, held, vcn="7.1", uid="c" * 32, kind="live", stall=None,
                  state="recording"):
    """A session whose viewing copy holds `held` seconds in 6-second segments,
    the newest written at `newest_end` (epoch). `stall` = (after_segment,
    seconds): the tuner sent nothing for that long there, so every segment
    before it was written that much earlier."""
    with db.tx() as c:
        cur = c.execute("INSERT INTO recordings (uid, kind, state, channel_vcn, "
                        "channel_title, started_at) VALUES (?, ?, ?, "
                        "?, 'KTKA', ?)", (uid, kind, state, vcn, newest_end - held))
        rec_id = cur.lastrowid
    view = recorder.view_dir(uid)
    os.makedirs(view, exist_ok=True)
    count = held // 6
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:6"]
    for i in range(count):
        name = f"seg{i:05d}.ts"
        lines += ["#EXTINF:6.0,", name]
        end = newest_end - (count - 1 - i) * 6
        if stall and i <= stall[0]:
            end -= stall[1]
        with open(os.path.join(view, name), "wb") as f:
            f.write(b"x")
        os.utime(os.path.join(view, name), (end, end))
    with open(recorder.playlist_path(uid), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return rec_id


def _guide(vcn, guid, begins, ends):
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title, type) VALUES (?, ?, 'episode')",
                  (guid, "Show " + guid))
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, channel_title, "
                  "begins_at, ends_at) VALUES (?, ?, ?, 'KTKA', ?, ?)",
                  ("air-" + guid, guid, vcn, begins, ends))


def _near(got, want, slack=2.0):
    return all(abs(a - b) <= slack for a, b in zip(got, want)) and len(got) == len(want)


def test_the_live_scrub_spans_the_program_and_marks_only_what_was_captured(client, tuner):
    now = int(time.time())
    # A 30-minute show that began 10 minutes ago; tuned in 2 minutes ago.
    _guide("7.1", "s1", now - 600, now + 1200)
    rec_id = _live_session(now, 120)
    s = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 60}).json()["scrub"]
    assert s["fallback"] is False
    assert (s["begins_at"], s["ends_at"], s["duration"]) == (now - 600, now + 1200, 1800)
    assert abs(s["player_offset"] - 480) <= 2
    assert abs(s["position"] - 540) <= 2
    assert len(s["captured"]) == 1 and _near(s["captured"][0], [480, 600])
    assert _near(s["player_captured"][0], [0, 120], 0.2)
    assert abs(s["live_edge"] - 600) <= 2
    assert s["title"] == "Show s1"


def test_the_live_scrub_leaves_a_hole_only_where_the_copy_really_skipped(client, tuner):
    now = int(time.time())
    _guide("7.1", "s2", now - 600, now + 1200)
    # 20 segments; the tuner stalled for 30 seconds after the 8th.
    rec_id = _live_session(now, 120, uid="d" * 32, stall=(7, 30))
    s = client.get(f"/api/tv/recordings/{rec_id}/now").json()["scrub"]
    assert len(s["captured"]) == 2
    assert _near(s["captured"][0], [450, 498]) and _near(s["captured"][1], [528, 600])
    # The copy has no hole in player time: the two runs are back to back.
    assert _near(s["player_captured"][0], [0, 48], 0.2)
    assert _near(s["player_captured"][1], [48, 120], 0.2)
    # And the playhead lands by the run it is in, not by one offset.
    later = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 100}).json()
    assert abs(later["scrub"]["position"] - 580) <= 2


def test_a_recording_bar_spans_its_own_padded_window_whatever_the_guide_has(client, tuner):
    """Started a minute before the program (lead padding): the bar is the
    padded start to the booked end before and after the program begins, never
    the neighbor program's window."""
    now = int(time.time())
    _guide("7.1", "p1", now - 1860, now - 60)
    _guide("7.1", "p2", now - 60, now + 1740)
    rec_id = _live_session(now, 120, uid="a1" * 16, kind="recording")
    with db.tx() as c:
        c.execute("UPDATE recordings SET title = 'Show p2', show_title = 'Show p2', "
                  "begins_at = ?, ends_at = ?, starts_at = ?, stops_at = ?, "
                  "recorded_by = 'couchelephant' WHERE id = ?",
                  (now - 60, now + 1740, now - 120, now + 1800, rec_id))
    seen = []
    for secs in (10, 50, 70, 110):      # before and after the program starts
        d = client.get(f"/api/tv/recordings/{rec_id}/now",
                       params={"seconds": secs, "live": 1}).json()
        s = d["scrub"]
        seen.append((s["begins_at"], s["ends_at"], s["duration"], s["title"]))
        assert s["fallback"] is False
    assert len(set(seen)) == 1, seen
    assert seen[0] == (now - 120, now + 1800, 1920, "Show p2")


def test_the_live_scrub_with_no_guide_data_is_the_time_on_the_channel(client, tuner):
    now = int(time.time())
    rec_id = _live_session(now, 60, vcn="99.9", uid="e" * 32)
    s = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 30}).json()["scrub"]
    assert s["fallback"] is True
    assert abs(s["begins_at"] - (now - 60)) <= 2 and abs(s["ends_at"] - now) <= 2
    assert abs(s["player_offset"]) <= 2 and abs(s["position"] - 30) <= 2
    assert len(s["captured"]) == 1 and _near(s["captured"][0], [0, 60])


def test_the_live_scrub_moves_to_the_next_program_and_clips_what_was_captured(client, tuner):
    now = int(time.time())
    # First show ends 60 seconds before the newest picture; the next starts there.
    _guide("7.1", "s3", now - 900, now - 60)
    _guide("7.1", "s4", now - 60, now + 1740)
    rec_id = _live_session(now, 120, uid="f" * 32)
    first = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 30}).json()
    assert first["program"]["title"] == "Show s3"
    assert _near(first["scrub"]["captured"][0], [780, 840])
    assert first["scrub"]["duration"] == 840
    later = client.get(f"/api/tv/recordings/{rec_id}/now", params={"seconds": 90}).json()
    assert later["program"]["title"] == "Show s4"
    assert later["scrub"]["begins_at"] == now - 60
    assert abs(later["scrub"]["player_offset"] - -60) <= 2
    assert _near(later["scrub"]["captured"][0], [0, 60])
    assert abs(later["scrub"]["position"] - 30) <= 2


def test_a_live_scrub_reads_the_live_session_not_the_game_in_overtime(client, tuner):
    """A game running past its slot answers for the program, but the bar still
    reads the live session's own copy."""
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid, kind, state, title, show_title, "
                  "channel_vcn, channel_title, begins_at, ends_at, starts_at, stops_at, "
                  "ot_state, ot_base) VALUES (?, 'recording', 'recording', 'Chiefs', "
                  "'NFL', '7.1', 'KTKA', ?, ?, ?, ?, 'in', ?)",
                  ("1" * 32, now - 10800, now - 600, now - 10800, now + 3600, now - 600))
    rec_id = _live_session(now, 120, uid="2" * 32)
    d = client.get(f"/api/tv/recordings/{rec_id}/now").json()
    assert d["program"]["title"] == "NFL"
    s = d["scrub"]
    assert s["fallback"] is False and s["begins_at"] == now - 10800
    assert s["ends_at"] >= now - 120
    assert len(s["captured"]) == 1 and s["live_edge"] - s["captured"][0][0] > 100


def test_a_recording_has_no_live_scrub_unless_a_live_tune_joined_it(client, tuner):
    rec = _record()
    assert "scrub" not in client.get(f"/api/tv/recordings/{rec['id']}/now").json()
    assert "scrub" not in client.get(f"/api/tv/recordings/{rec['id']}/now",
                                     params={"live": 1}).json()
    now = int(time.time())
    rec_id = _live_session(now, 60, uid="3" * 32, kind="recording")
    assert "scrub" not in client.get(f"/api/tv/recordings/{rec_id}/now").json()
    got = client.get(f"/api/tv/recordings/{rec_id}/now", params={"live": 1}).json()
    assert got["scrub"]["captured"]


def test_a_plex_recording_in_progress_has_no_live_scrub(client, tuner):
    """Plex records it, so there is no copy of ours to read, even when a
    player asks with live=1."""
    now = int(time.time())
    rec_id = _live_session(now, 60, uid="4" * 32, kind="recording")
    with db.tx() as c:
        c.execute("UPDATE recordings SET recorded_by = 'plex' WHERE id = ?", (rec_id,))
    got = client.get(f"/api/tv/recordings/{rec_id}/now", params={"live": 1},
                     headers={"X-Forwarded-Proto": "https"}).json()
    assert "scrub" not in got


def test_the_live_scrub_answers_a_paired_tv_behind_an_https_proxy(client, tuner):
    now = int(time.time())
    _guide("7.1", "s5", now - 600, now + 1200)
    rec_id = _live_session(now, 120, uid="9" * 32)
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    tv = {**_pair_signed_in(client, admin), "X-Forwarded-Proto": "https"}
    client.cookies.clear()
    assert client.get(f"/api/tv/recordings/{rec_id}/now").status_code == 401
    d = client.get(f"/api/tv/recordings/{rec_id}/now", headers=tv).json()
    assert _near(d["scrub"]["captured"][0], [480, 600])


def test_the_copy_clock_reads_each_segment_once_and_starts_over_after_a_restart(client, tuner,
                                                                              monkeypatch):
    now = int(time.time())
    uid = "8" * 32
    _live_session(now, 120, uid=uid)
    run = os.path.join(recorder.view_dir(uid), "run")
    with open(run, "w") as f:
        f.write("one")
    reads = []
    real = os.path.getmtime
    monkeypatch.setattr(os.path, "getmtime", lambda p: (reads.append(p), real(p))[1])
    first = recorder.copy_wall_map(uid)
    assert len(reads) == 20
    again = recorder.copy_wall_map(uid)
    assert again == first and len(reads) == 20, "old segments were read again"
    # A new segment costs one read.
    with open(recorder.playlist_path(uid), "a", encoding="utf-8") as f:
        f.write("#EXTINF:6.0,\nseg00020.ts\n")
    with open(os.path.join(recorder.view_dir(uid), "seg00020.ts"), "wb") as f:
        f.write(b"x")
    recorder.copy_wall_map(uid)
    assert len(reads) == 21
    # The converter wiped the folder and started again: read everything anew.
    with open(run, "w") as f:
        f.write("two")
    recorder.copy_wall_map(uid)
    assert len(reads) == 21 + 21


def test_the_copy_clock_drops_a_copy_that_is_deleted_or_replaced(client, tuner):
    now = int(time.time())
    uid = "7" * 32
    rec_id = _live_session(now, 60, uid=uid)
    recorder.copy_wall_map(uid)
    assert uid in recorder._wall_times
    # Replaced: the view is forgotten, so are its segment times.
    recorder.forget_view(uid)
    assert uid not in recorder._wall_times
    # Deleted without a word: the next ask finds no copy and lets it go.
    recorder.copy_wall_map(uid)
    os.remove(recorder.playlist_path(uid))
    assert recorder.copy_wall_map(uid) == []
    assert uid not in recorder._wall_times
    # The live session ends: its copy goes, and so does its entry.
    _live_session(now, 60, uid=uid)
    with db.tx() as c:
        c.execute("DELETE FROM recordings WHERE id = ?", (rec_id,))
    rec_id = db.one("SELECT id FROM recordings WHERE uid = ?", (uid,))["id"]
    recorder.copy_wall_map(uid)
    recorder._end_live(db.one("SELECT * FROM recordings WHERE id = ?", (rec_id,)), force=True)
    assert uid not in recorder._wall_times
    # The cap still holds.
    for i in range(66):
        other = f"{i:032x}"
        _live_session(now, 6, uid=other)
        recorder.copy_wall_map(other)
    assert len(recorder._wall_times) == 64


# ---------- a device allowing deletes for itself ----------

def test_with_no_sign_in_a_paired_device_may_allow_deleting_itself(client, tuner):
    rec = _record()
    tv = _pair(client)
    d = client.get("/api/tv/device/can-delete", headers=tv).json()
    assert d == {"ok": True, "allowed": False, "can_change": True}
    assert client.post(f"/api/tv/recordings/{rec['id']}/delete", headers=tv).status_code == 403
    assert client.post("/api/tv/device/can-delete", data={"allow": "1"},
                       headers=tv).json()["allowed"] is True
    assert client.get("/api/tv/home", headers=tv).json()["can_delete"] is True
    assert client.post(f"/api/tv/recordings/{rec['id']}/delete", headers=tv).json()["ok"]
    # And back off again.
    assert client.post("/api/tv/device/can-delete", data={"allow": "0"},
                       headers=tv).json()["allowed"] is False
    assert db.one("SELECT allow_delete FROM tv_devices")["allow_delete"] == 0


def test_it_only_changes_the_device_that_asked(client, tuner):
    a = _pair(client)
    b = _pair(client)
    client.post("/api/tv/device/can-delete", data={"allow": "1"}, headers=a)
    rows = {r["id"]: r["allow_delete"] for r in db.query("SELECT * FROM tv_devices")}
    assert sorted(rows.values()) == [0, 1]
    assert client.get("/api/tv/device/can-delete", headers=b).json()["allowed"] is False


def test_with_sign_in_on_a_device_key_alone_cannot_allow_deleting(client, tuner):
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    tv = _pair_signed_in(client, admin)
    d = client.get("/api/tv/device/can-delete", headers=tv).json()
    assert d["can_change"] is False
    r = client.post("/api/tv/device/can-delete", data={"allow": "1"}, headers=tv)
    assert r.status_code == 403 and "administrator" in r.json()["error"]
    assert db.one("SELECT allow_delete FROM tv_devices")["allow_delete"] == 0


def test_with_sign_in_on_a_signed_in_administrator_may(client, tuner):
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    tv = _pair_signed_in(client, admin)
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin))
    assert client.get("/api/tv/device/can-delete", headers=tv).json()["can_change"] is True
    assert client.post("/api/tv/device/can-delete", data={"allow": "1"},
                       headers=tv).json()["allowed"] is True


def test_with_sign_in_on_a_signed_in_ordinary_user_may_not(client, tuner):
    db.set_setting("auth_mode", "local")
    admin = auth.create_user("owner", "a-good-password")
    kid = auth.create_user("kid", "a-good-password", role="user")
    tv = _pair_signed_in(client, admin)
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(kid))
    r = client.post("/api/tv/device/can-delete", data={"allow": "1"}, headers=tv)
    assert r.status_code == 403


def test_an_unpaired_caller_cannot_use_it(client, tuner):
    assert client.post("/api/tv/device/can-delete", data={"allow": "1"}).status_code == 401
    assert client.get("/api/tv/device/can-delete").status_code == 401


def test_recording_json_has_watched_and_bytes(client, tuner):
    a = _record("5.1", title="Seen", show="Seen")
    b = _record("9.1", title="Unseen", show="Unseen")
    with db.tx() as c:
        c.execute("UPDATE recordings SET watched_through_at = 100, bytes = 5000 WHERE id = ?",
                  (a["id"],))
        c.execute("UPDATE recordings SET watched_through_at = NULL, bytes = 7 WHERE id = ?",
                  (b["id"],))
    recs = {r["id"]: r for r in client.get("/api/tv/recordings").json()["recorded"]}
    assert recs[a["id"]]["watched"] is True and recs[a["id"]]["bytes"] == 5000
    assert recs[b["id"]]["watched"] is False and recs[b["id"]]["bytes"] == 7


def test_a_recording_still_recording_has_no_size_yet(client, tuner):
    a = _record("5.1", title="Live now", show="Live now")
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'recording', bytes = 99 WHERE id = ?", (a["id"],))
    recs = client.get("/api/tv/recordings").json()["recorded"]
    assert [r["bytes"] for r in recs if r["id"] == a["id"]] == [None]


# ---------- thousands of recordings ----------

def _fill_recordings(n):
    now = int(time.time())
    with db.tx() as c:
        for i in range(n):
            c.execute(
                "INSERT INTO recordings (uid, kind, state, title, show_title, section, ptype, "
                "channel_vcn, channel_title, begins_at, ends_at, bytes) "
                "VALUES (?, 'recording', 'finished', ?, ?, 'shows', 'episode', '7.1', 'Seven', ?, ?, 5)",
                (f"bulk-{i}", f"Episode {i}", f"Show {i % 300}", now - 86400 - i * 60,
                 now - 86400 - i * 60 + 1800))


def test_home_rows_are_capped_at_10(client, tuner):
    _fill_recordings(25)
    d = client.get("/api/tv/home").json()
    assert len(d["recent"]) == 10 and d["recent_more"] is True
    assert len(d["on_now"]) <= 10 and isinstance(d["on_now_more"], bool)
    for k in ("live_now", "recorder", "recorder_note", "can_delete", "now"):
        assert k in d
    # Exactly ten is not "more".
    with db.tx() as c:
        c.execute("DELETE FROM recordings WHERE id NOT IN "
                  "(SELECT id FROM recordings ORDER BY begins_at DESC LIMIT 10)")
    d = client.get("/api/tv/home").json()
    assert len(d["recent"]) == 10 and d["recent_more"] is False


@pytest.fixture
def no_loops(monkeypatch):
    """The app without its background loops. Their first pass over 5,000
    recordings that were never handed to Plex (a house that has none of those)
    would run beside the list and time it too."""
    monkeypatch.setenv("COUCHELEPHANT_NO_SYNC_LOOP", "1")


@pytest.mark.serial   # a timing test: it needs the machine to itself
@pytest.mark.parametrize("kind,limit", [("finished", 1.0), ("handed_over", 0.5)])
def test_recordings_api_with_5000_is_quick(no_loops, client, tuner, monkeypatch,
                                           tmp_path, kind, limit):
    """5,000 recordings as a server that has recorded for years has them.
    finished: each with a real 900-segment viewing playlist on disk.
    handed_over: each handed to Plex, its copy tidied away, its on-demand
    length on disk (the common case where Plex takes the recordings).
    The startup fill keeps each one's summary on its row; after that a list
    opens no playlist and no length file, on the first call of a fresh
    process or any later one. The one file a handed-over row still checks
    is whether Plex's file is there."""
    _fill_recordings(5000)
    roots = recorder.rec_roots()
    uids = [r["uid"] for r in db.query("SELECT uid FROM recordings WHERE uid LIKE 'bulk-%'")]
    if kind == "finished":
        body = "#EXTM3U\n" + "#EXTINF:4.000,\nseg.ts\n" * 900 + "#EXT-X-ENDLIST\n"
        for uid in uids:
            d = os.path.join(recorder.rec_dir(uid, roots), "view")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "index.m3u8"), "w") as f:
                f.write(body)
    else:
        in_plex = tmp_path / "episode.ts"
        in_plex.write_bytes(b"x")
        with db.tx() as c:
            c.execute("UPDATE recordings SET state = 'in_plex', plex_path = ?, moved_at = 1",
                      (str(in_plex),))
        for uid in uids:
            d = os.path.join(recorder.rec_dir(uid, roots), "od")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "duration"), "w") as f:
                f.write("3600.0")
    recorder._view_cache.clear()
    t = time.perf_counter()
    assert recorder.fill_views(pause=0) == 5000
    ondemand.check_all_sources()
    fill = time.perf_counter() - t

    def no_file(*a, **k):
        raise AssertionError("the list read a recording's file")
    monkeypatch.setattr(recorder, "read_view", no_file)
    monkeypatch.setattr(recorder, "od_seconds", no_file)
    monkeypatch.setattr(ondemand, "_source", no_file)
    t = time.perf_counter()
    d = client.get("/api/tv/recordings").json()
    cold = time.perf_counter() - t
    assert len(d["recorded"]) == 5000
    assert d["recorded"][0]["seconds"] == 3600 and d["recorded"][0]["complete"] is True
    assert d["recorded"][0]["playable"] is True
    warm = 99.0
    for _ in range(3):   # the best of three, so a busy machine's one slow call is not the verdict
        t = time.perf_counter()
        client.get("/api/tv/recordings")
        warm = min(warm, time.perf_counter() - t)
    print(f"5000 {kind}: fill {fill:.2f} s (background, once), "
          f"cold {cold:.2f} s, warm {warm:.2f} s")
    # A shared CI runner is slower and noisy: there the spec's own number
    # (2 s for 5,000) is the verdict; this box keeps the tighter one.
    if os.environ.get("CI"):
        limit = 2.0
    assert cold < limit, f"cold {cold:.2f} s (warm {warm:.2f} s)"
    assert warm < limit, f"warm {warm:.2f} s (cold {cold:.2f} s)"


# ---------- what a viewing copy holds, kept on the row ----------

def _playlist(uid, segments, closed=True):
    d = os.path.join(recorder.rec_dir(uid), "view")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "index.m3u8"), "w") as f:
        f.write("#EXTM3U\n" + "#EXTINF:4.004,\nseg.ts\n" * segments
                + ("#EXT-X-ENDLIST\n" if closed else ""))


def _kept(rec_id):
    return db.one("SELECT view_seconds, view_complete, view_segments, view_stamp "
                  "FROM recordings WHERE id = ?", (rec_id,))


def test_a_finished_recording_keeps_what_its_copy_holds(no_loops, client, tuner):
    rec = _record()
    view = recorder.view_info(rec["uid"])
    kept = _kept(rec["id"])
    assert view["complete"] and view["segments"] > 0
    assert (kept["view_seconds"], bool(kept["view_complete"]), kept["view_segments"]) \
        == (view["seconds"], True, view["segments"])


def test_the_list_is_the_same_from_the_row_as_from_the_file(no_loops, client, tuner,
                                                              monkeypatch):
    """Every kind of row the list shows, built the old way (each playlist read,
    each guide broadcast asked for alone) and the new way (kept on the row,
    asked once), gives the very same JSON."""
    done = _record("5.1", title="Done", show="Done")          # finished, in the guide
    holes = _record("9.1", title="Holes", show="Holes")      # finished, with gaps
    with db.tx() as c:
        c.execute("UPDATE recordings SET gaps = ? WHERE id = ?",
                  ('[{"at": 600, "seconds": 12}]', holes["id"]))
        now = int(time.time())
        # Still recording: its playlist is open and growing.
        c.execute("INSERT INTO recordings (uid, kind, state, title, show_title, section, "
                  "ptype, channel_vcn, channel_title, begins_at, ends_at, started_at, bytes) "
                  "VALUES ('rec-now', 'recording', 'recording', 'Now', 'Now', 'shows', "
                  "'episode', '7.1', 'Seven', ?, ?, ?, 9)", (now - 300, now + 3000, now - 300))
        # Handed over to Plex: one with its copy still here, one tidied away.
        for uid in ("plex-kept", "plex-tidied", "plex-gone"):
            c.execute("INSERT INTO recordings (uid, kind, state, recorded_by, title, "
                      "show_title, section, ptype, channel_vcn, channel_title, begins_at, "
                      "ends_at, started_at, ended_at, bytes, plex_path, moved_at) "
                      "VALUES (?, 'recording', 'in_plex', 'couchelephant', ?, ?, 'shows', "
                      "'episode', '7.1', 'Seven', ?, ?, ?, ?, 5, ?, ?)",
                      (uid, uid, uid, now - 9000, now - 7200, now - 9000, now - 7200,
                       "/nowhere/gone.ts" if uid == "plex-gone"
                       else recorder.broadcast_path(done["uid"]), now - 7000))
    _playlist("rec-now", 40, closed=False)
    _playlist("plex-kept", 900)
    od = os.path.join(recorder.rec_dir("plex-tidied"), "od")
    os.makedirs(od)
    with open(os.path.join(od, "duration"), "w") as f:
        f.write("1234.5")       # the length its on-demand stream lists
    with db.tx() as c:
        c.execute("UPDATE recordings SET view_seconds = NULL, view_complete = NULL, "
                  "view_segments = NULL, view_stamp = NULL")
    recorder._view_cache.clear()

    # The old way.
    with monkeypatch.context() as m:
        m.setattr(recorder, "stored_view", lambda rec: None)
        m.setattr(tv_routes, "_guide_airings", lambda where: {})
        m.setattr(ondemand, "source_found", lambda rec: bool(ondemand._source(rec)))
        old = client.get("/api/tv/recordings").json()["recorded"]
    assert [r["guide_airing_id"] for r in old if r["title"] == "Done"] == ["a-5.1"]
    assert {r["title"]: r["gaps"] for r in old}["Holes"] == [{"at": 600, "seconds": 12}]

    # Read once from the files, so kept now; then the files are not read again.
    first = client.get("/api/tv/recordings").json()["recorded"]
    kept = {r["uid"]: r["view_segments"] for r in db.query(
        "SELECT uid, view_segments FROM recordings")}
    assert kept["plex-kept"] == 900 and kept["plex-tidied"] == 0
    assert db.one("SELECT od_seconds FROM recordings WHERE uid = 'plex-tidied'")[0] == 1234.5
    assert kept["rec-now"] is None, "a recording still being made is not kept"
    real = recorder.read_view

    def only_recording(uid, roots=None):
        assert uid == "rec-now", f"{uid}'s playlist was read"
        return real(uid, roots)
    monkeypatch.setattr(recorder, "read_view", only_recording)
    ondemand.check_all_sources()
    assert {r["uid"]: r["source_found"] for r in db.query(
        "SELECT uid, source_found FROM recordings WHERE state = 'in_plex'")} \
        == {"plex-kept": 1, "plex-tidied": 1, "plex-gone": 0}

    def no_disk(*a):
        raise AssertionError("a handed-over row asked the disk")
    monkeypatch.setattr(ondemand, "_source", no_disk)
    monkeypatch.setattr(recorder, "od_seconds", lambda uid, roots=None: no_disk())
    new = client.get("/api/tv/recordings").json()["recorded"]
    assert json.dumps(old) == json.dumps(first) == json.dumps(new)
    by_title = {r["title"]: r for r in new}
    assert by_title["Now"]["seconds"] == 160.2
    assert by_title["plex-tidied"]["seconds"] == 1234.5 and by_title["plex-tidied"]["playable"]
    assert by_title["plex-gone"]["playable"] is False
    assert "not in Plex's folder" in by_title["plex-gone"]["note"]


def test_a_rebuilt_copy_shows_its_new_length(no_loops, client, tuner):
    rec = _record()
    uid = rec["uid"]

    def listed():
        return [r for r in client.get("/api/tv/recordings").json()["recorded"]
                if r["id"] == rec["id"]][0]
    before = listed()
    assert before["seconds"] == round(recorder.view_info(uid)["seconds"], 1) > 0
    # The copy is made over from a shorter broadcast (an ad cut, a new conversion).
    _playlist(uid, 3)
    with recorder._lock:
        job = recorder.Job(recorder.get(rec["id"]))
        recorder._jobs[rec["id"]] = job
    recorder.forget_view(uid)
    assert _kept(rec["id"])["view_segments"] is None
    assert listed()["seconds"] == 12.0, "while it is made, the file is read"
    _playlist(uid, 5)
    with recorder._lock:
        recorder._jobs.pop(rec["id"])
    recorder.view_changed(uid)
    assert _kept(rec["id"])["view_segments"] == 5
    assert listed()["seconds"] == 20.0


def test_a_save_read_before_a_rebuild_is_not_kept(no_loops, client, tuner):
    rec = _record()
    uid = rec["uid"]
    gen = recorder.view_gen(uid)
    stale, stamp = recorder.read_view(uid)
    recorder.forget_view(uid)      # the copy changes after it was read
    assert recorder.save_views([(rec["id"], uid, gen, stale, stamp, None)]) == 0
    assert _kept(rec["id"])["view_segments"] is None


def test_a_removed_copy_is_kept_as_empty(no_loops, client, tuner):
    import shutil
    rec = _record()
    shutil.rmtree(recorder.view_dir(rec["uid"]))
    recorder.view_changed(rec["uid"])
    kept = _kept(rec["id"])
    assert (kept["view_segments"], kept["view_complete"], kept["view_stamp"]) == (0, 0, "")


def test_the_startup_fill_puts_right_a_copy_changed_behind_its_back(no_loops, client, tuner):
    _fill_recordings(3)
    for r in db.query("SELECT uid FROM recordings"):
        _playlist(r["uid"], 10)
    assert recorder.fill_views(pause=0) == 3
    assert recorder.fill_views(pause=0) == 0, "an unchanged copy is not read again"
    one = db.one("SELECT id, uid FROM recordings ORDER BY id LIMIT 1")
    _playlist(one["uid"], 20)
    assert recorder.fill_views(pause=0) == 1
    assert _kept(one["id"])["view_segments"] == 20


def test_a_file_deleted_in_plex_shows_once_the_loop_looks(no_loops, client, tuner, tmp_path):
    _fill_recordings(1)
    f = tmp_path / "in-plex.ts"
    f.write_bytes(b"x")
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'in_plex', plex_path = ?", (str(f),))
    ondemand.check_all_sources()

    def listed():
        return client.get("/api/tv/recordings").json()["recorded"][0]
    assert listed()["playable"] is True
    f.unlink()
    assert ondemand.check_sources() == 1
    assert listed()["playable"] is False


def test_the_on_demand_length_is_kept_when_it_is_worked_out(no_loops, client, tuner,
                                                             tmp_path, monkeypatch):
    probe = tmp_path / "ffprobe"
    probe.write_text("#!/bin/sh\necho 99.5\n")
    probe.chmod(0o755)
    monkeypatch.setattr(recorder, "FFPROBE", str(probe))
    rec = _record()
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'in_plex', plex_path = ? WHERE id = ?",
                  (recorder.broadcast_path(rec["uid"]), rec["id"]))
    d = ondemand.duration(recorder.get(rec["id"]))     # probes the file, once
    assert d == 99.5
    assert db.one("SELECT od_seconds FROM recordings WHERE id = ?", (rec["id"],))[0] == d


# ---------- the tidy pass looks at Plex's disk a slice at a time ----------

def _handed_over(n, tmp_path):
    _fill_recordings(n)
    f = tmp_path / "in-plex.ts"
    f.write_bytes(b"x")
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'in_plex', recorded_by = 'couchelephant', "
                  "plex_path = ?, moved_at = 1", (str(f),))
    return str(f)


def test_a_tidy_pass_looks_at_most_a_slice_of_plex_files(no_loops, client, tuner,
                                                          tmp_path, monkeypatch):
    from app import handover
    path = _handed_over(5000, tmp_path)
    looks = []
    real = os.path.exists
    monkeypatch.setattr(os.path, "exists",
                        lambda p: (looks.append(p) if p == path else None, real(p))[1])
    handover.tidy()
    ondemand.check_sources()
    assert 0 < len(looks) <= handover.TIDY_BATCH + ondemand.SOURCE_BATCH
    # Round and round: 20 passes reach every row once.
    looks.clear()
    for _ in range(19):
        handover.tidy()
    assert len(looks) == 5000 - handover.TIDY_BATCH


def test_a_new_plex_path_is_looked_at_afresh(no_loops, client, tuner, tmp_path):
    _handed_over(1, tmp_path)
    ondemand.check_all_sources()
    rid = db.one("SELECT id FROM recordings")["id"]
    assert db.one("SELECT source_found FROM recordings")[0] == 1
    recorder._set(rid, plex_path="/nowhere/moved.ts")
    assert db.one("SELECT source_found FROM recordings")[0] is None
    ondemand.check_all_sources()
    assert db.one("SELECT source_found FROM recordings")[0] == 0
    recorder._set(rid, plex_path=str(tmp_path / "in-plex.ts"), position=5)
    assert db.one("SELECT source_found FROM recordings")[0] is None
    recorder._set(rid, position=9)          # an unrelated change keeps the answer
    ondemand.check_all_sources()
    recorder._set(rid, position=10)
    assert db.one("SELECT source_found FROM recordings")[0] == 1


def test_the_source_check_runs_with_the_recorder_off(no_loops, client, tuner, tmp_path):
    from app import handover
    _handed_over(3, tmp_path)
    for r in db.query("SELECT uid FROM recordings"):
        _playlist(r["uid"], 5)
    handover.tidy_in_background(recorder_on=False)
    handover._tidier.join(10)
    assert [r[0] for r in db.query("SELECT source_found FROM recordings")] == [1, 1, 1]
    # The recorder's own tidy did not run: the copies are still there.
    assert all(os.path.isdir(recorder.view_dir(r["uid"]))
               for r in db.query("SELECT uid FROM recordings"))


def test_a_stuck_plex_share_never_holds_the_loop(no_loops, client, tuner, tmp_path,
                                                 monkeypatch):
    import threading

    from app import handover
    path = _handed_over(1, tmp_path)
    stuck, reached = threading.Event(), threading.Event()
    real = os.path.exists

    def exists(p):
        if p == path:
            reached.set()
            stuck.wait(10)       # a share that does not answer
        return real(p)
    monkeypatch.setattr(os.path, "exists", exists)
    t = time.perf_counter()
    handover.tidy_in_background(True)
    assert time.perf_counter() - t < 0.5, "the loop waited on the share"
    first = handover._tidier
    assert reached.wait(5)
    handover.tidy_in_background(True)     # still stuck: no second pass starts
    assert handover._tidier is first and first.is_alive()
    assert sum(t.name == "ce-tidy" for t in threading.enumerate()) == 1
    stuck.set()
    first.join(5)
    assert not first.is_alive()


def test_home_recent_leaves_out_failed_ones(no_loops, client, tuner):
    _fill_recordings(3)
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'failed' WHERE uid = 'bulk-0'")
    d = client.get("/api/tv/home").json()
    assert sorted(r["subtitle"] or r["title"] for r in d["recent"]) == ["Episode 1", "Episode 2"]


def test_home_recording_now_row_stops_at_10(no_loops, client, tuner):
    _fill_recordings(12)
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'recording'")
    d = client.get("/api/tv/home").json()
    assert len(d["live_now"]) == 10 and d["live_now_more"] is True
    with db.tx() as c:
        c.execute("DELETE FROM recordings WHERE uid IN ('bulk-0', 'bulk-1')")
    d = client.get("/api/tv/home").json()
    assert len(d["live_now"]) == 10 and d["live_now_more"] is False


def test_a_summary_that_could_not_be_cleared_is_not_believed(no_loops, client, tuner,
                                                             monkeypatch):
    import sqlite3
    rec = _record()
    assert _kept(rec["id"])["view_segments"] > 0
    real_tx = db.tx

    def locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(db, "tx", locked)
    recorder._quietly(recorder.forget_view, rec["uid"])     # the clear fails
    monkeypatch.setattr(db, "tx", real_tx)
    row = recorder.get(rec["id"])
    assert row["view_segments"] is not None, "the old summary is still on the row"
    assert recorder.stored_view(row) is None, "and it is not believed"
    # The next list reads the file and keeps a fresh one, which is believed.
    client.get("/api/tv/recordings")
    assert recorder.stored_view(recorder.get(rec["id"])) is not None
