"""Following Plex's schedule every minute, and a row for each recording in progress."""
import json
import time

from app import db, passes, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import rows
from tests import fake_plex


def _plex():
    return Plex(db.get_setting("plex_url"), db.get_setting("plex_token"))


def _plex_rows():
    return [dict(r) for r in db.query(
        "SELECT * FROM recordings WHERE recorded_by = 'plex' ORDER BY id")]


def _insert_grab(gid="g1", *, status="inprogress", sub="900", title="Chiefs at Bills",
                 parent_title="NFL Football", vcn="9.1", begins=None, ends=None,
                 guid="plex://episode/g1", part_file=None):
    now = int(time.time())
    begins = now - 60 if begins is None else begins
    ends = now + 600 if ends is None else ends
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO plex_grabs "
            "(id, subscription, status, title, parent_title, channel_vcn, "
            "begins_at, ends_at, guid, part_file, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, sub, status, title, parent_title, vcn, begins, ends, guid, part_file, now))
    return begins, ends


def _insert_sub(key="900", target_section="2", start_pad=0, end_pad=0):
    now = int(time.time())
    settings = {"startOffsetMinutes": str(start_pad), "endOffsetMinutes": str(end_pad)}
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO plex_subscriptions "
            "(key, title, type, target_section, settings, created_at, updated_at, owned_by_us) "
            "VALUES (?, 'Rule', '4', ?, ?, ?, ?, 0)",
            (key, target_section, json.dumps(settings), now, now))


def test_an_inprogress_grab_becomes_a_recording_row(mode1):
    now = int(time.time())
    _insert_sub("900", target_section="2")
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO programs "
            "(guid, title, grandparent_title, type, season, episode, year, section, "
            "summary, content_rating, teams, genres) "
            "VALUES ('plex://episode/g1', 'Chiefs at Bills', 'NFL Football', 'episode', "
            "2026, 5, 2026, 'sports', 'AFC game.', 'TV-G', "
            "'[{\"name\":\"Kansas City Chiefs\"}]', '[\"Sports\"]')")
    mode1.start("g1", "9.1", "Test Show", seconds=120)
    fake_plex.STATE.grabs["g1"]["mediaSubscriptionID"] = "900"
    fake_plex.STATE.grabs["g1"]["Metadata"].update({
        "guid": "plex://episode/g1",
        "title": "Chiefs at Bills",
        "grandparentTitle": "NFL Football",
    })
    fake_plex.STATE.grabs["g1"]["Metadata"]["Media"][0]["Part"] = [
        {"file": "/media/video/tv/.grab/abc/0.ts"}]

    plexrec.slow_tick(now)

    g = db.one("SELECT * FROM plex_grabs WHERE id = 'g1'")
    assert g["guid"] == "plex://episode/g1"
    assert g["part_file"] == "/media/video/tv/.grab/abc/0.ts"
    (r,) = _plex_rows()
    assert (r["state"], r["recorded_by"], r["plex_grab_id"]) == ("recording", "plex", "g1")
    assert r["plex_section"] == "2"
    assert r["plex_copy_state"] == "looking"
    assert r["title"] == "Chiefs at Bills"
    assert r["show_title"] == "NFL Football"
    assert r["channel_vcn"] == "9.1"
    assert r["section"] == "sports"
    assert r["season"] == 2026 and r["episode"] == 5 and r["year"] == 2026
    assert r["summary"] == "AFC game." and r["content_rating"] == "TV-G"
    # A second call does not make a second row.
    assert rows.from_grabs(now) == []
    assert len(_plex_rows()) == 1


def test_a_grab_booked_through_plex_by_a_pass_is_followed(mode1):
    now = int(time.time())
    cand = [r for r in passes.candidate_airings(236) if r["program_guid"] == fake_plex.GAME_GUID]
    pick, _ = passes.choose_airing(cand)
    with _plex() as plex:
        passes._schedule(plex, pick, None, "manual")
        sync.sync_recordings(plex)
    g = db.one("SELECT * FROM plex_grabs")
    assert db.one("SELECT owned_by_us FROM plex_subscriptions")["owned_by_us"] == 1
    with db.tx() as c:
        c.execute("UPDATE plex_grabs SET status = 'inprogress' WHERE id = ?", (g["id"],))

    made = rows.from_grabs(now)
    assert len(made) == 1
    (r,) = _plex_rows()
    assert r["id"] == made[0] and r["plex_grab_id"] == g["id"]


def test_a_grab_with_a_ce_recording_row_is_skipped(mode1):
    now = int(time.time())
    begins, ends = _insert_grab("g-ce", vcn="9.1", begins=now - 30, ends=now + 600)
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, channel_vcn, "
            "begins_at, ends_at, created_at, updated_at) "
            "VALUES ('ce1', 'recording', 'recording', 'couchelephant', '9.1', ?, ?, ?, ?)",
            (begins, ends, now, now))
    assert rows.from_grabs(now) == []
    assert _plex_rows() == []


def test_a_hidden_grab_is_not_made_again(mode1, client):
    now = int(time.time())
    _insert_grab("g-hide", begins=now - 30, ends=now + 600)
    with db.tx() as c:
        c.execute("INSERT INTO plex_hidden (key, hidden_at) VALUES ('grab:g-hide', ?)", (now,))
    assert rows.from_grabs(now) == []
    assert _plex_rows() == []
    live = client.get("/api/tv/home").json()["live_now"]
    assert not [c for c in live if c["id"] == "plex:g-hide"]


def test_scheduled_grabs_make_no_row(mode1):
    now = int(time.time())
    _insert_grab("g-sched", status="scheduled", begins=now + 300, ends=now + 900)
    _insert_grab("g-done", status="complete", begins=now - 900, ends=now - 300)
    assert rows.from_grabs(now) == []
    assert _plex_rows() == []


def test_padding_comes_from_the_subscription(mode1):
    now = int(time.time())
    _insert_sub("901", target_section="2", start_pad=2, end_pad=15)
    begins, ends = _insert_grab("g-pad", sub="901", begins=now - 60, ends=now + 1800)
    rows.from_grabs(now)
    (r,) = _plex_rows()
    assert r["starts_at"] == begins - 120
    assert r["stops_at"] == ends + 900


def test_copy_off_makes_an_off_row(mode1):
    db.set_setting("plexrec_copy", "0")
    now = int(time.time())
    _insert_grab("g-off")
    rows.from_grabs(now)
    (r,) = _plex_rows()
    assert r["plex_copy_state"] == "off"


def test_home_shows_one_card_not_a_locked_one(mode1, client):
    now = int(time.time())
    _insert_grab("g-home", begins=now - 60, ends=now + 600)
    rows.from_grabs(now)
    live = client.get("/api/tv/home").json()["live_now"]
    cards = [c for c in live if c["recorded_by"] == "plex"]
    assert len(cards) == 1
    assert isinstance(cards[0]["id"], int)
    assert cards[0]["locked"] is False


def test_grab_end_complete_and_canceled(mode1):
    now = int(time.time())
    begins, ends = _insert_grab("g-end", begins=now - 60, ends=now + 600)
    rows.from_grabs(now)
    rec = _plex_rows()[0]

    assert rows.grab_end(rec, now) is None

    with db.tx() as c:
        c.execute("UPDATE plex_grabs SET status = 'complete' WHERE id = 'g-end'")
    assert rows.grab_end(rec, now) == "complete"

    with db.tx() as c:
        c.execute("UPDATE plex_grabs SET status = 'error' WHERE id = 'g-end'")
    assert rows.grab_end(rec, now) == "canceled"

    with db.tx() as c:
        c.execute("DELETE FROM plex_grabs WHERE id = 'g-end'")
    assert rows.grab_end(rec, now) == "canceled"
    assert rows.grab_end(rec, ends) is None

    recorder._set(rec["id"], plex_rating_key="7001")
    rec = recorder.get(rec["id"])
    assert rows.grab_end(rec, now) == "canceled"
    assert rows.grab_end(rec, ends) == "complete"

    recorder._set(rec["id"], plex_final_path="/media/video/tv/Show/Season 1/Show.ts")
    rec = recorder.get(rec["id"])
    assert rows.grab_end(rec, now) == "complete"


def test_sync_recordings_still_mirrors_everything(mode1):
    opts = _plex().template(fake_plex.EPISODE_GUID)
    rule = [s for t in opts for s in t["MediaSubscription"]
            if s["title"] == "All Episodes"][0]
    with _plex() as plex:
        plex.create_recording(rule["parameters"], 2, 2, {"oneShot": "0"})
        mode1.start("g-sync", "9.1", "Test Show", seconds=60)
        fake_plex.STATE.grabs["g-sync"]["Metadata"]["Media"][0]["Part"] = [
            {"file": "/media/video/tv/.grab/s/0.ts"}]
        sync.sync_recordings(plex)

    assert db.one("SELECT title, target FROM plex_subscriptions WHERE title = 'All Episodes'")
    grab = db.one("SELECT * FROM plex_grabs WHERE id = 'g-sync'")
    assert grab["guid"] == "plex://episode/g-sync"
    assert grab["part_file"] == "/media/video/tv/.grab/s/0.ts"

    # Completing the grab drops Metadata.title on Plex; refresh_grabs keeps the title.
    mode1.finish("g-sync", "rename")
    with _plex() as plex:
        sync.refresh_grabs(plex)
    grab = db.one("SELECT * FROM plex_grabs WHERE id = 'g-sync'")
    assert grab["status"] == "complete" and grab["title"] == "Test Show"


def test_rating_key_exposed_on_grab_or_item_is_recorded(mode1):
    now = int(time.time())
    db.set_setting("recorder_shows_section", "2")
    with _plex() as plex:
        from app.plexrec import places
        places.learn(plex)
    mode1.start("g-rk", "9.1", "Test Show", seconds=120)
    fake_plex.STATE.grabs["g-rk"]["Metadata"]["ratingKey"] = "8001"
    plexrec.slow_tick(now)
    (r,) = _plex_rows()
    assert r["plex_rating_key"] == "8001"

    # Also test item_inprogress in recently_added while .grab is still active.
    mode1.start("g-item", "9.1", "Other Show", seconds=120)
    with _plex() as plex:
        sync.refresh_grabs(plex)
    rows.from_grabs(now)
    fake_plex.STATE.items["8002"] = {
        "ratingKey": "8002", "type": "episode", "guid": "plex://episode/g-item",
        "title": "Other Show", "grandparentTitle": "Other Show",
        "addedAt": now, "duration": 120000, "viewCount": 0,
        "Media": [{"container": "mpegts", "origin": "dvr",
                   "Part": [{"file": "/media/video/tv/.grab/x/0.ts", "container": "mpegts"}]}],
        "_section": "2",
    }
    with _plex() as plex:
        assert rows.scan_finished(plex, now) == 0
    r2 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-item'")
    assert r2["plex_rating_key"] == "8002"
    assert len(_plex_rows()) == 2


def test_epg_rating_key_is_ignored_and_find_final_saves_library_key(mode1):
    now = int(time.time())
    db.set_setting("recorder_shows_section", "2")
    with _plex() as plex:
        from app.plexrec import places
        places.learn(plex)
    mode1.start("g-epg", "9.1", "EPG Key Show", seconds=120)
    fake_plex.STATE.grabs["g-epg"]["Metadata"]["ratingKey"] = "plex%3A%2F%2Fepisode%2Fabc"
    plexrec.slow_tick(now)
    (r,) = _plex_rows()
    assert r["plex_rating_key"] is None

    # Finish the recording into a library item with numeric ratingKey "249486".
    import os
    final = os.path.join(mode1.library, "tv", "EPG Key Show", "Season 1", "ep.ts")
    os.makedirs(os.path.dirname(final), exist_ok=True)
    with open(final, "wb") as f:
        f.write(b"\x47" * 188)
    fake_plex.STATE.items["249486"] = {
        "ratingKey": "249486", "type": "episode", "guid": "plex://episode/g-epg",
        "title": "EPG Key Show", "grandparentTitle": "EPG Key Show",
        "originallyAvailableAt": time.strftime("%Y-%m-%d", time.localtime(now)),
        "addedAt": now + 10, "duration": 120000, "viewCount": 0,
        "Media": [{"container": "mpegts", "origin": "dvr",
                   "Part": [{"file": "/media/video/tv/EPG Key Show/Season 1/ep.ts",
                             "container": "mpegts"}]}],
        "_section": "2",
    }
    # Even if an EPG key had been stored previously, find_final replaces it and scan_finished makes no duplicate.
    recorder._set(r["id"], state="finished", plex_rating_key="plex%3A%2F%2Fepisode%2Fabc")
    with _plex() as plex:
        got = rows.find_final(plex, recorder.get(r["id"]), now + 20)
        assert got is not None and str(got["ratingKey"]) == "249486"
        assert recorder.get(r["id"])["plex_rating_key"] == "249486"
        assert rows.scan_finished(plex, now + 20) == 0
    assert len(_plex_rows()) == 1
