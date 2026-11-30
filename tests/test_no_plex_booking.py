"""Booking, passes and cancelling with no Plex, and in a mixed house."""
import time

from app import db, health, passes, recorder
from tests import fake_plex
from tests.test_recorder import _airing

SOON = 7200


def _xmltv(aid="x1", vcn="5.1", title="Quiz Night", at=None, key="s1"):
    """An airing from an XMLTV guide. Its rating_key is a series key."""
    row = _airing(aid, f"xmltv:1:{key}", vcn, at or int(time.time()) + SOON,
                  title=title, show=title)
    with db.tx() as c:
        c.execute("UPDATE programs SET rating_key = ? WHERE guid = ?",
                  ("series-" + key, f"xmltv:1:{key}"))
    return row


def _link(vcn, source_id, kind="xmltv"):
    """A guide source and a guide channel, and the tuner channel linked to it."""
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO guide_sources (id, kind, name, settings, "
                  "enabled, added_at) VALUES (?, ?, 'G', '{}', 1, 0)", (source_id, kind))
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?, ?, 'G')",
                  (source_id, f"ch{source_id}{vcn}"))
        gid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.execute("UPDATE channels SET guide_channel_id = ? WHERE vcn = ?", (gid, vcn))


def _series_pass(title="Quiz Night", recorder_name="couchelephant", **extra):
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, series_title, series_guid, uid, recorder, "
                  "enabled, created_at) VALUES ('series', ?, ?, 'u-q', ?, 1, 0)",
                  (title, title, recorder_name))
    return db.one("SELECT * FROM passes WHERE uid = 'u-q'")


def test_a_one_off_books_with_no_plex_call(no_plex, tuner, client):
    db.set_setting("dry_run", "1")      # the shipped default, and it must not matter
    row = _xmltv()
    r = client.post("/api/record", data={"airing_id": row["id"]})
    assert r.status_code == 200 and r.json()["ok"] is True, r.text
    assert recorder.booked(row)
    assert recorder.default_choice() == "couchelephant"


def test_a_series_pass_books_with_no_plex_call(no_plex, tuner):
    db.set_setting("dry_run", "1")
    _xmltv("x1")
    _xmltv("x2", at=int(time.time()) + SOON * 2, key="s2")
    _series_pass()
    out = passes.run_passes()
    assert [d["action"] for d in out] == ["scheduled"] * 2
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 2


def test_a_plex_recorder_pass_books_with_us_when_plex_is_gone(no_plex, tuner):
    _xmltv()
    p = _series_pass(recorder_name="plex")
    assert passes.pass_recorder(p) == "couchelephant"
    out = passes.run_passes()
    assert [d["action"] for d in out] == ["scheduled"]
    assert db.one("SELECT COUNT(*) c FROM recordings")["c"] == 1


def test_a_pass_survives_a_move_to_another_guide_source(no_plex, tuner):
    # Booked once from the old guide.
    old = _xmltv("old", at=int(time.time()) - 86400, key="old")
    p = _series_pass()
    recorder.book(old, "pass", pass_id=p["id"], pass_uid=p["uid"])
    # The new source: same title, a new key, and no show-name column.
    _airing("new", "sd:EP1", "5.1", int(time.time()) + SOON, title="Ep 9",
             show="Quiz Night")
    with db.tx() as c:
        c.execute("UPDATE passes SET series_guid = 'xmltv:1:gone' WHERE id = ?", (p["id"],))
    p = db.one("SELECT * FROM passes WHERE id = ?", (p["id"],))
    assert [a["id"] for a in passes.match_airings(p)] == ["new"]


def test_a_pass_with_no_airing_for_14_days_gets_a_notice(no_plex, tuner):
    old = _xmltv("old", at=int(time.time()) - 15 * 86400, key="old")
    p = _series_pass()
    recorder.book(old, "pass", pass_id=p["id"], pass_uid=p["uid"])
    # The channel now takes its guide from another source.
    _link("5.1", 2)
    passes.run_passes()
    codes = [n["code"] for n in health.open_notices()]
    assert "pass_no_match_after_source_change" in codes
    # An airing turns up: the notice clears.
    _xmltv("fresh")
    passes.run_passes()
    codes = [n["code"] for n in health.open_notices()]
    assert "pass_no_match_after_source_change" not in codes


def test_plex_recorder_is_refused_for_a_non_plex_channel(plex_house, client):
    row = _xmltv("x1", vcn="9.1")
    _link("9.1", 2)
    before = len(fake_plex.STATE.created)
    r = client.post("/api/record", data={"airing_id": row["id"], "recorder": "plex"})
    assert r.status_code == 400
    assert r.json() == {"ok": False, "error": "Only CouchElephant can record this channel."}
    assert len(fake_plex.STATE.created) == before


def test_a_non_plex_series_key_never_reaches_plex(plex_house, client):
    row = _xmltv("x1", vcn="9.1")
    _link("9.1", 2)
    asked = []
    from app.plex import Plex
    real = Plex.template
    Plex.template = lambda self, key, *a, **k: (asked.append(key), real(self, key, *a, **k))[1]
    try:
        client.get("/api/record/options", params={"airing_id": row["id"]})
        client.post("/api/record", data={"airing_id": row["id"]})
        p = _series_pass(recorder_name="plex")
        assert passes.pass_recorder(p) == "plex"
        passes.run_passes()
    finally:
        Plex.template = real
    assert "series-s1" not in asked
    assert not fake_plex.STATE.created or all(
        "series-s1" not in str(c) for c in fake_plex.STATE.created)
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE program_guid LIKE 'xmltv:%'")["c"]


def test_cancel_a_booking_with_no_plex(no_plex, tuner, client):
    row = _xmltv()
    assert client.post("/api/record", data={"airing_id": row["id"]}).status_code == 200
    r = client.post("/api/record/cancel", data={"airing_id": row["id"]})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert not recorder.booked(row)


def test_no_booking_route_fails_for_want_of_plex(no_plex, tuner, client):
    row = _xmltv()
    # A stale note of a Plex booking, and a failed one to retry.
    with db.tx() as c:
        c.execute("INSERT INTO our_grabs (airing_id, program_guid, title, channel_vcn, "
                  "begins_at, source, subscription, created_at) VALUES "
                  "('stale','xmltv:1:zz','Q','5.1',?, 'manual','k1',0)", (row["begins_at"] + 99999,))
    calls = [
        ("get", "/api/record/options", {"params": {"airing_id": row["id"]}}),
        ("post", "/api/record", {"data": {"airing_id": row["id"], "recorder": "plex"}}),
        ("post", "/api/record/cancel", {"data": {"airing_id": "stale"}}),
        ("get", "/api/rules/options", {"params": {"kind": "series", "series": "Quiz Night"}}),
        ("post", "/api/rules", {"data": {"kind": "series", "series": "Quiz Night"}}),
        ("post", "/api/plexrule/k1/delete", {}),
        ("post", "/api/tv/record/move", {"data": {"airing_id": row["id"],
                                                  "recorder": "plex"}}),
    ]
    for how, url, kw in calls:
        r = getattr(client, how)(url, **kw)
        assert r.status_code < 400, (url, r.status_code, r.text)


def test_retrying_a_failed_booking_books_with_us_with_no_plex(no_plex, tuner, client):
    row = _xmltv()
    p = _series_pass()
    passes._log(p["id"], row, "failed", "tuner busy", False)
    r = client.post("/api/schedule/retry", data={"airing_id": row["id"]})
    assert r.status_code < 400, r.text
    assert recorder.booked(row)


def _plex_house_pass_that_missed(title="NFL Football"):
    """A Plex-house pass that booked once and whose key now finds nothing."""
    old = _airing("old", "plex://old", "5.1", int(time.time()) - 20 * 86400,
                  title="Old game", show=title)
    p = _series_pass(title, recorder_name="plex")
    recorder.book(old, "pass", pass_id=p["id"], pass_uid=p["uid"])
    with db.tx() as c:
        c.execute("UPDATE passes SET series_guid = 'plex://gone' WHERE id = ?", (p["id"],))
        c.execute("DELETE FROM airings WHERE program_guid IN "
                  "(SELECT guid FROM programs WHERE grandparent_title = ?)", (title,))
    return db.one("SELECT * FROM passes WHERE id = ?", (p["id"],))


def test_a_plex_house_pass_never_falls_back_to_a_same_titled_airing(plex_house):
    p = _plex_house_pass_that_missed()
    # A movie with the series name, and an episode on another channel.
    _airing("film", "plex://film", "5.1", int(time.time()) + SOON, title="NFL Football",
            show="")
    _airing("other", "plex://other", "9.1", int(time.time()) + SOON, title="Ep",
            show="NFL Football")
    assert passes.match_airings(p) == []
    before = len(fake_plex.STATE.created)
    assert not [d for d in passes.run_passes() if d["action"] == "scheduled"]
    assert len(fake_plex.STATE.created) == before


def test_a_plex_house_off_season_pass_raises_no_notice(plex_house):
    _plex_house_pass_that_missed()
    passes.run_passes()
    assert "pass_no_match_after_source_change" not in [
        n["code"] for n in health.open_notices()]


def test_a_rule_for_a_show_not_in_the_guide_waits_with_no_plex(no_plex, tuner, client):
    r = client.post("/api/rules", data={"kind": "series", "series": "Quiz Night"})
    assert r.status_code < 400, r.text
    assert db.one("SELECT recorder FROM passes WHERE series_title = 'Quiz Night'")[
        "recorder"] == "couchelephant"


def test_a_pass_on_the_same_xmltv_source_is_not_a_guide_change(no_plex, tuner):
    old = _xmltv("old", at=int(time.time()) - 20 * 86400, key="old")
    p = _series_pass()
    recorder.book(old, "pass", pass_id=p["id"], pass_uid=p["uid"])
    _link("5.1", 1)                     # linked, but to the guide it booked from
    # Off-season: a same-show airing under a new key exists on another channel
    # of the same guide, and the key matches nothing.
    _airing("odd", "xmltv:1:other", "5.1", int(time.time()) + SOON, title="Ep",
            show="Quiz Night")
    with db.tx() as c:
        c.execute("UPDATE passes SET series_guid = 'xmltv:1:gone' WHERE id = ?", (p["id"],))
        c.execute("DELETE FROM airings WHERE id = 'odd'")
    p = db.one("SELECT * FROM passes WHERE id = ?", (p["id"],))
    assert passes.guide_changed(p) is False
    passes.run_passes()
    assert "pass_no_match_after_source_change" not in [
        n["code"] for n in health.open_notices()]


def test_a_pass_that_booked_from_plex_and_now_uses_xmltv_falls_back(no_plex, tuner):
    old = _airing("old", "plex://old", "5.1", int(time.time()) - 20 * 86400,
                  title="Old", show="Quiz Night")
    p = _series_pass()
    recorder.book(old, "pass", pass_id=p["id"], pass_uid=p["uid"])
    with db.tx() as c:
        c.execute("UPDATE passes SET series_guid = 'plex://gone' WHERE id = ?", (p["id"],))
    _link("5.1", 2)
    p = db.one("SELECT * FROM passes WHERE id = ?", (p["id"],))
    assert passes.guide_changed(p) is True
    passes.run_passes()
    assert "pass_no_match_after_source_change" in [
        n["code"] for n in health.open_notices()]
    _airing("new", "xmltv:2:k", "5.1", int(time.time()) + SOON, title="Ep 9",
            show="Quiz Night")
    assert [a["id"] for a in passes.match_airings(p)] == ["new"]
