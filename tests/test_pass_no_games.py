"""A sports pass for a team with nothing in the guide (off-season) is always
allowed. It says "Added", never names Plex, and picks games up later."""
import time

from app import db, passes
from tests.test_passes import _airing_with_teams

TEAM = "Kansas City Royals"


def _team_row():
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO teams (id, name) VALUES (9001, ?)", (TEAM,))


def _offered(client, **kw):
    return client.get("/api/rules/options", params=kw).json()


def test_options_for_a_team_with_no_games_are_not_an_error(client, synced):
    _team_row()
    d = _offered(client, kind="team", team_id="9001")
    assert d["ok"] is True, d
    d = _offered(client, kind="team", team_id="9001", ce_pass=1)
    assert d["ok"] is True and d["templates"], "the settings stand in"
    d = client.get("/api/tv/passes/options", params={"kind": "team", "id": "9001",
                                                     "title": TEAM}).json()
    assert d["ok"] is True


def test_options_for_a_series_with_no_airings_are_not_an_error(client, synced):
    d = _offered(client, kind="series", series="Nothing Like It Airs")
    assert d["ok"] is True


def test_an_empty_guide_still_answers_ok(client):
    d = _offered(client, kind="team", team_id="9001", ce_pass=1)
    assert d["ok"] is True and d["templates"] == [] and d["sporty"] is True
    d = _offered(client, kind="series", series="Anything")
    assert d["ok"] is True and d["templates"] == []


def _add(client, recorder_name):
    r = client.post("/api/tv/passes/create", data={
        "kind": "team", "id": "9001", "title": TEAM, "recorder": recorder_name})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True, d
    return d


def test_adding_a_team_with_no_games_says_added_and_never_plex(client, synced, tuner):
    _team_row()
    for who in ("couchelephant", "plex"):
        with db.tx() as c:
            c.execute("DELETE FROM passes")
        d = _add(client, who)
        assert d["message"] == (f"Added. CouchElephant will record every {TEAM} game "
                                "as soon as it shows up in the guide.")
        assert "plex" not in d["message"].lower()
        assert db.one("SELECT COUNT(*) c FROM passes")["c"] == 1


def test_the_web_add_says_the_same(client, synced):
    _team_row()
    d = client.post("/api/rules", data={"kind": "team", "team_id": "9001"}).json()
    assert d["ok"] is True and d["message"].startswith("Added. ")
    assert "plex" not in d["message"].lower()
    # A catalog team the guide has never heard of says it too.
    d = client.post("/api/rules", data={"kind": "team", "team": "Detroit Tigers"}).json()
    assert d["ok"] is True and d["message"].startswith("Added. ")
    assert "plex" not in d["message"].lower()


def test_a_series_with_nothing_in_the_guide_can_be_added(client, synced):
    d = client.post("/api/tv/passes/new", data={"kind": "series",
                                                "title": "Not On Yet"}).json()
    assert d["ok"] is True
    assert "every Not On Yet episode" in d["message"]


def test_a_game_that_appears_later_is_booked(client, synced, tuner):
    db.set_setting("dry_run", "1")
    _team_row()
    _add(client, "couchelephant")
    assert not [d for d in passes.run_passes() if d["action"] == "scheduled"]
    _airing_with_teams("later1", "plex://royals-later", "5.1", int(time.time()) + 7200,
                       [{"id": 77, "name": TEAM}, {"id": 78, "name": "Detroit Tigers"}],
                       "Royals at Tigers", "MLB Baseball")
    done = passes.run_passes()
    assert [d for d in done if d["action"] in ("scheduled", "would schedule")], done


def test_a_house_with_no_plex_can_add_it_too(no_plex, tuner, client):
    d = client.post("/api/tv/passes/create", data={
        "kind": "team", "title": TEAM, "id": ""}).json()
    assert d["ok"] is True, d
    assert d["message"].startswith("Added. ")
    o = client.get("/api/tv/passes/options", params={"kind": "team", "title": TEAM})
    assert o.json()["ok"] is True
