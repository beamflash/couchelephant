"""Stand-in settlement and cleanup when CouchElephant's own recorder books."""
import json
import time

from app import db, expectations, passes, recorder, sync
from app.routes import passes as pass_routes

HOUR = 3600
GENERIC_GUID = "sd:EP000000000001"
NAMED_GUID = "sd:EP000000000002"
OTHER_NAMED_GUID = "sd:EP000000000003"
MATCHUP = "Cincinnati Bengals vs Kansas City Chiefs"


def _kickoff(days=5):
    return (int(time.time()) // 1800) * 1800 + days * 86400 + 1500


def _seed_channel(vcn="4.1", network="FOX", call_sign="WDAF"):
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO channels (vcn, network, call_sign, title) "
            "VALUES (?, ?, ?, ?)",
            (vcn, network, call_sign, f"{vcn} {call_sign} ({network})"),
        )


def _seed_tagged_nfl_kin():
    """Another tagged NFL Football program so stand_in_candidates trusts the league."""
    with db.tx() as c:
        c.execute(
            "INSERT OR IGNORE INTO programs "
            "(guid, title, grandparent_title, section, type, teams) "
            "VALUES ('sd:kin', 'Buffalo Bills at Miami Dolphins', 'NFL Football', "
            "'sports', 'episode', ?)",
            (json.dumps([{"id": 1, "name": "Buffalo Bills"}]),),
        )


def _seed_airing(aid, guid, vcn, begins, title="NFL Football", show="NFL Football",
                 teams=None, summary=None, art=None, thumb=None, genres=None,
                 content_rating=None, length=10800):
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO programs "
            "(guid, title, grandparent_title, section, type, teams, summary, "
            "art, thumb, genres, content_rating) "
            "VALUES (?, ?, ?, 'sports', 'episode', ?, ?, ?, ?, ?, ?)",
            (guid, title, show, json.dumps(teams) if teams is not None else None,
             summary, art, thumb, json.dumps(genres) if genres is not None else None,
             content_rating),
        )
        c.execute(
            "INSERT OR REPLACE INTO airings "
            "(id, program_guid, channel_vcn, channel_identifier, channel_title, "
            "begins_at, ends_at, premiere, drm) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0)",
            (aid, guid, vcn, f"id-{vcn}", f"{vcn} CH", begins, begins + length),
        )
    return db.one(
        "SELECT a.*, p.title, p.grandparent_title, p.rating_key, p.teams "
        "FROM airings a JOIN programs p ON p.guid = a.program_guid WHERE a.id = ?",
        (aid,),
    )


def _chiefs_pass(networks=(), channels=(), recorder_name="couchelephant"):
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT OR IGNORE INTO teams (id, name, league, in_guide, last_seen, updated_at) "
            "VALUES (134936, 'Kansas City Chiefs', 'NFL', 1, ?, ?)", (now, now),
        )
        c.execute(
            "INSERT INTO passes (kind, team_id, team_name, networks, channels, "
            "prefs, uid, recorder, enabled, created_at) "
            "VALUES ('team', 134936, 'Kansas City Chiefs', ?, ?, '{}', 'u-kc', ?, 1, ?)",
            (db.js(list(networks)), db.js(list(channels)), recorder_name, now),
        )
    return db.one("SELECT * FROM passes WHERE uid = 'u-kc'")


def _expect(pass_id, when, precision="time", network=None, source_id="evt-kc"):
    with db.tx() as c:
        c.execute(
            "INSERT INTO expectations (pass_id, source, source_id, title, subtitle, "
            "network, expected_at, precision, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (pass_id, "thesportsdb", source_id, "Kansas City Chiefs", MATCHUP,
             network, when, precision, int(time.time())),
        )
    return db.one("SELECT * FROM expectations WHERE source_id = ?", (source_id,))


def test_recorder_stand_in_records_expectation_id_and_hides_from_waiting(no_plex, tuner, client):
    when = _kickoff()
    _seed_channel("4.1", "FOX", "WDAF")
    _seed_tagged_nfl_kin()
    _seed_airing("gen-1", GENERIC_GUID, "4.1", when, title="NFL Football")
    p = _chiefs_pass()
    item = _expect(p["id"], when)

    passes.run_passes()

    rows = db.query("SELECT * FROM recordings WHERE kind = 'recording'")
    assert len(rows) == 1
    rec = rows[0]
    assert rec["expectation_id"] == item["id"]
    assert rec["recorded_by"] == "couchelephant"

    # Shifting the generic slot by 10m within STAND_IN_SLACK must not double-book.
    with db.tx() as c:
        c.execute("DELETE FROM airings WHERE id = 'gen-1'")
    shifted = _seed_airing("gen-shifted", GENERIC_GUID, "4.1", when + 600, title="NFL Football")
    assert passes.stand_in_held(dict(item), dict(shifted), 0) is not None
    passes.run_passes()
    rows = db.query("SELECT * FROM recordings WHERE kind = 'recording'")
    assert len(rows) == 1
    rec = rows[0]
    assert rec["expectation_id"] == item["id"]
    assert rec["begins_at"] == when + 600

    # Waiting expectations omit the held stand-in.
    waiting = client.get("/api/expectations").json()["rows"]
    assert not [e for e in waiting if e["id"] == item["id"]]

    # Both _schedule_rows() and /api/tv/schedule show matchup title and stand_in_note.
    sched = pass_routes._schedule_rows()
    ce_row = next(r for r in sched if r["id"] == f"ce:{rec['id']}")
    assert ce_row["title"] == MATCHUP
    assert ce_row["listed_as"] == "NFL Football"
    assert "has not named the teams yet" in ce_row["stand_in_note"]

    tv_rows = client.get("/api/tv/schedule?limit=100").json()["rows"]
    tv_row = next(r for r in tv_rows if r["id"] == f"ce:{rec['id']}")
    assert tv_row["title"] == MATCHUP
    assert tv_row["listed_as"] == "NFL Football"
    assert "has not named the teams yet" in tv_row["stand_in_note"]


def test_recorder_stand_in_replaced_when_guide_names_game_on_different_slot(no_plex, tuner):
    # Reproduces Dec 13: stand-in booked at 3:25 PM FOX, then guide names Chiefs at 12:00 PM FOX.
    slot_325 = _kickoff() + 3 * HOUR + 1500
    slot_1200 = slot_325 - (3 * HOUR + 1500)
    _seed_channel("4.1", "FOX", "WDAF")
    _seed_tagged_nfl_kin()
    _seed_airing("gen-325", GENERIC_GUID, "4.1", slot_325, title="NFL Football")
    p = _chiefs_pass()
    item = _expect(p["id"], slot_325)

    passes.run_passes()
    rec_old = db.one("SELECT * FROM recordings WHERE expectation_id = ?", (item["id"],))
    assert rec_old is not None

    # Guide adds named 12:00 PM Chiefs at Bengals game; generic 3:25 PM slot remains in guide.
    _seed_airing(
        "named-1200", NAMED_GUID, "4.1", slot_1200,
        title="Kansas City Chiefs at Cincinnati Bengals",
        teams=[{"id": 1, "name": "Kansas City Chiefs"},
               {"id": 2, "name": "Cincinnati Bengals"}],
    )

    expectations.promote()
    out = sync.check_recorder_bookings()
    assert out["repaired"] == 1, out

    assert recorder.get(rec_old["id"]) is None
    recs = db.query("SELECT * FROM recordings WHERE kind = 'recording'")
    assert len(recs) == 1
    assert recs[0]["airing_id"] == "named-1200"
    assert recs[0]["begins_at"] == slot_1200
    assert recs[0]["expectation_id"] is None
    assert db.one(
        "SELECT 1 FROM pass_actions WHERE pass_id = ? AND action = 'repaired'",
        (p["id"],),
    )

    # Verify running passes.run_passes() directly (without separate sync call) handles this too.
    with db.tx() as c:
        c.execute("DELETE FROM recordings")
        c.execute("DELETE FROM pass_actions")
        c.execute("DELETE FROM expectations")
        c.execute("DELETE FROM airings")
    _seed_airing("gen-325-b", GENERIC_GUID, "4.1", slot_325, title="NFL Football")
    item2 = _expect(p["id"], slot_325, source_id="evt-kc-2")
    passes.run_passes()
    rec_old2 = db.one("SELECT * FROM recordings WHERE expectation_id = ?", (item2["id"],))
    assert rec_old2 is not None
    _seed_airing(
        "named-1200-b", OTHER_NAMED_GUID, "4.1", slot_1200,
        title="Kansas City Chiefs at Cincinnati Bengals",
        teams=[{"id": 1, "name": "Kansas City Chiefs"},
               {"id": 2, "name": "Cincinnati Bengals"}],
    )
    passes.run_passes()
    assert recorder.get(rec_old2["id"]) is None
    recs2 = db.query("SELECT * FROM recordings WHERE kind = 'recording'")
    assert len(recs2) == 1
    assert recs2[0]["airing_id"] == "named-1200-b"
    assert recs2[0]["expectation_id"] is None
    assert db.one(
        "SELECT 1 FROM pass_actions WHERE pass_id = ? AND action = 'repaired'",
        (p["id"],),
    )


def test_recorder_stand_in_updated_in_place_when_named_in_same_slot(no_plex, tuner):
    for initial_state in ("scheduled", "recording"):
        with db.tx() as c:
            c.execute("DELETE FROM recordings")
            c.execute("DELETE FROM pass_actions")
            c.execute("DELETE FROM expectations")
            c.execute("DELETE FROM airings")
            c.execute("DELETE FROM passes")

        when = _kickoff()
        _seed_channel("4.1", "FOX", "WDAF")
        _seed_tagged_nfl_kin()
        _seed_airing("gen-slot", GENERIC_GUID, "4.1", when, title="NFL Football")
        p = _chiefs_pass()
        item = _expect(p["id"], when, source_id=f"evt-{initial_state}")

        passes.run_passes()
        rec_before = db.one("SELECT * FROM recordings WHERE expectation_id = ?", (item["id"],))
        assert rec_before is not None
        if initial_state == "recording":
            with db.tx() as c:
                c.execute("UPDATE recordings SET state = 'recording' WHERE id = ?",
                          (rec_before["id"],))

        # Guide replaces same (channel_vcn, begins_at) slot with named game + full metadata.
        with db.tx() as c:
            c.execute("DELETE FROM airings WHERE id = 'gen-slot'")
        _seed_airing(
            "named-slot", NAMED_GUID, "4.1", when,
            title="Kansas City Chiefs at Cincinnati Bengals",
            teams=[{"id": 1, "name": "Kansas City Chiefs"},
                   {"id": 2, "name": "Cincinnati Bengals"}],
            summary="AFC showdown in Cincinnati.",
            art="https://images.example.com/art.jpg",
            thumb="https://images.example.com/thumb.jpg",
            genres=["Football", "Sports"],
            content_rating="TV-PG",
            length=11700,
        )

        expectations.promote()
        out = sync.check_recorder_bookings()
        assert out["repaired"] == 1, (initial_state, out)

        rec_after = recorder.get(rec_before["id"])
        assert rec_after is not None
        assert rec_after["id"] == rec_before["id"]
        assert rec_after["expectation_id"] is None
        assert rec_after["title"] == "Kansas City Chiefs at Cincinnati Bengals"
        assert rec_after["summary"] == "AFC showdown in Cincinnati."
        assert "Kansas City Chiefs" in (rec_after["teams"] or "")
        assert rec_after["art"] == "https://images.example.com/art.jpg"
        assert rec_after["thumb"] == "https://images.example.com/thumb.jpg"
        assert "Football" in (rec_after["genres"] or "")
        assert rec_after["content_rating"] == "TV-PG"
        assert rec_after["program_guid"] == NAMED_GUID
        assert rec_after["airing_id"] == "named-slot"


def test_recorder_stand_in_canceled_when_game_already_booked_or_disallowed_channel(no_plex, tuner):
    # (a) Named game already booked on another recording row -> cancels leftover stand-in.
    slot_325 = _kickoff() + 3 * HOUR
    slot_1200 = _kickoff()
    _seed_channel("4.1", "FOX", "WDAF")
    _seed_channel("5.1", "CBS", "KCTV")
    _seed_tagged_nfl_kin()
    _seed_airing("gen-a", GENERIC_GUID, "4.1", slot_325, title="NFL Football")
    p = _chiefs_pass()
    item = _expect(p["id"], slot_325, source_id="evt-a")
    passes.run_passes()
    rec_old = db.one("SELECT * FROM recordings WHERE expectation_id = ?", (item["id"],))
    assert rec_old is not None

    named = _seed_airing(
        "named-a", NAMED_GUID, "5.1", slot_1200,
        title="Kansas City Chiefs at Cincinnati Bengals",
        teams=[{"id": 1, "name": "Kansas City Chiefs"},
               {"id": 2, "name": "Cincinnati Bengals"}],
    )
    rec_real_id = recorder.book(named, "pass", pass_id=p["id"], pass_uid=p["uid"])

    expectations.promote()
    out = sync.check_recorder_bookings()
    assert out["cancelled"] == 1, out
    assert recorder.get(rec_old["id"]) is None
    assert recorder.get(rec_real_id) is not None
    assert db.one(
        "SELECT 1 FROM pass_actions WHERE pass_id = ? AND action = 'cancelled'",
        (p["id"],),
    )

    # (b) Named game lands on a channel excluded by pass allowlist -> cancels stand-in.
    with db.tx() as c:
        c.execute("DELETE FROM recordings")
        c.execute("DELETE FROM pass_actions")
        c.execute("DELETE FROM expectations")
        c.execute("DELETE FROM airings")
        c.execute("DELETE FROM passes")

    _seed_airing("gen-b", GENERIC_GUID, "4.1", slot_325, title="NFL Football")
    p_fox = _chiefs_pass(networks=["FOX"])
    item_b = _expect(p_fox["id"], slot_325, source_id="evt-b")
    passes.run_passes()
    rec_old_b = db.one("SELECT * FROM recordings WHERE expectation_id = ?", (item_b["id"],))
    assert rec_old_b is not None

    # Named game arrives on CBS (5.1), excluded by FOX-only pass.
    _seed_airing(
        "named-cbs", NAMED_GUID, "5.1", slot_1200,
        title="Kansas City Chiefs at Cincinnati Bengals",
        teams=[{"id": 1, "name": "Kansas City Chiefs"},
               {"id": 2, "name": "Cincinnati Bengals"}],
    )
    expectations.promote()
    out_b = sync.check_recorder_bookings()
    assert out_b["cancelled"] == 1, out_b
    assert recorder.get(rec_old_b["id"]) is None
    assert db.one(
        "SELECT 1 FROM pass_actions WHERE pass_id = ? AND action = 'cancelled'",
        (p_fox["id"],),
    )


def test_recorder_stand_in_follows_moved_generic_slot_and_cancels_when_gone(no_plex, tuner):
    when = _kickoff()
    _seed_channel("4.1", "FOX", "WDAF")
    _seed_tagged_nfl_kin()
    _seed_airing("gen-orig", GENERIC_GUID, "4.1", when, title="NFL Football")
    p = _chiefs_pass()
    item = _expect(p["id"], when)

    passes.run_passes()
    rec_orig = db.one("SELECT * FROM recordings WHERE expectation_id = ?", (item["id"],))
    assert rec_orig is not None

    # Generic slot disappears and another NFL Football slot exists 3h later on same channel.
    # recorder._follow_guide must NOT jump the stand-in onto that unrelated generic game.
    with db.tx() as c:
        c.execute("DELETE FROM airings WHERE id = 'gen-orig'")
    _seed_airing("gen-later", GENERIC_GUID, "4.1", when + 3 * HOUR, title="NFL Football")
    recorder._follow_guide(int(time.time()))
    still = recorder.get(rec_orig["id"])
    assert still["airing_id"] == "gen-orig"
    assert still["begins_at"] == when

    # A matching generic slot appears within STAND_IN_SLACK (10m shift) -> moves stand-in.
    _seed_airing("gen-moved", GENERIC_GUID, "4.1", when + 600, title="NFL Football")
    out_move = sync.check_recorder_bookings()
    assert out_move["repaired"] == 1, out_move
    assert recorder.get(rec_orig["id"]) is None
    rec_moved = db.one("SELECT * FROM recordings WHERE expectation_id = ?", (item["id"],))
    assert rec_moved is not None
    assert rec_moved["airing_id"] == "gen-moved"
    assert rec_moved["begins_at"] == when + 600

    # Generic slot disappears with NO matching generic slot within slack -> cancels stand-in.
    with db.tx() as c:
        c.execute("DELETE FROM airings WHERE id = 'gen-moved'")
    out_gone = sync.check_recorder_bookings()
    assert out_gone["cancelled"] == 1, out_gone
    assert recorder.get(rec_moved["id"]) is None
    assert db.one(
        "SELECT 1 FROM pass_actions WHERE pass_id = ? AND action = 'cancelled'",
        (p["id"],),
    )


def test_migration_backfills_expectation_id_for_existing_recorder_stand_ins(no_plex, tuner):
    slot_325 = _kickoff() + 3 * HOUR + 1500
    slot_1200 = slot_325 - (3 * HOUR + 1500)
    _seed_channel("4.1", "FOX", "WDAF")
    _seed_tagged_nfl_kin()
    p = _chiefs_pass()
    # Expectation expected_at shifted 3.5h from the 3:25 PM generic slot (like Dec 13).
    item = _expect(p["id"], slot_1200)
    _seed_airing("gen-pre", GENERIC_GUID, "4.1", slot_325, title="NFL Football")

    now = int(time.time())
    with db.tx() as c:
        c.execute(
            """INSERT INTO recordings
               (uid, kind, state, airing_id, program_guid, title, show_title,
                channel_vcn, channel_title, begins_at, ends_at, starts_at, stops_at,
                source, pass_id, pass_uid, recorded_by, created_at, updated_at)
               VALUES ('u-pre', 'recording', 'scheduled', 'gen-pre', ?, 'NFL Football',
                       'NFL Football', '4.1', '4.1 FOX', ?, ?, ?, ?,
                       'pass', ?, ?, 'couchelephant', ?, ?)""",
            (GENERIC_GUID, slot_325, slot_325 + 10800, slot_325 - 60, slot_325 + 10980,
             p["id"], p["uid"], now, now),
        )
        rec_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute(
            """INSERT INTO pass_actions
               (pass_id, program_guid, airing_id, program_title, channel_vcn, begins_at,
                action, reason, dry_run, created_at)
               VALUES (?, ?, 'gen-pre', 'NFL Football', '4.1', ?, 'scheduled', ?, 0, ?)""",
            (p["id"], GENERIC_GUID, slot_325,
             f"stand-in for {MATCHUP}: the guide lists this slot as \"NFL Football\" "
             "and has not named the teams yet", now),
        )

    assert recorder.get(rec_id)["expectation_id"] is None
    db._backfill_recording_stand_ins(db.connect())
    assert recorder.get(rec_id)["expectation_id"] == item["id"]

    # Idempotent on repeated db.init().
    db.init()
    assert recorder.get(rec_id)["expectation_id"] == item["id"]

    # Now guide names the game at 12:00 PM; check_recorder_bookings settles it.
    _seed_airing(
        "named-post", NAMED_GUID, "4.1", slot_1200,
        title="Kansas City Chiefs at Cincinnati Bengals",
        teams=[{"id": 1, "name": "Kansas City Chiefs"},
               {"id": 2, "name": "Cincinnati Bengals"}],
    )
    expectations.promote()
    out = sync.check_recorder_bookings()
    assert out["repaired"] == 1, out
    assert recorder.get(rec_id) is None
    final_rec = db.one("SELECT * FROM recordings WHERE kind = 'recording'")
    assert final_rec["airing_id"] == "named-post"
    assert final_rec["expectation_id"] is None
