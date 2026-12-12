"""Setting up Schedules Direct from the web: sign in, find, add, remove.
Only the fake server, never the real one."""
import json
import logging

import pytest

from app import db
from app.guides import sd, sd_client
from tests import fake_sd

PASSWORD = "hunter22pw-plain"


@pytest.fixture
def srv(monkeypatch, no_plex):
    base, stop, state = fake_sd.start()
    monkeypatch.setattr(sd, "SD_BASE", base)
    sd_client.reset()
    from app.routes import settings
    settings._HEADENDS.clear()
    for k in ("sd_backoff_until", "sd_stop_for", "sd_images_until", "sd_backoff_for",
              "sd_token_requests_day", "sd_last_attempt"):
        db.set_setting(k, "")
    try:
        yield state
    finally:
        stop()
        sd_client.reset()


def _signin(client, user="someone", pw=PASSWORD):
    return client.post("/api/guide-sources", data={"kind": "sd", "username": user,
                                                   "password": pw})


def _row():
    return db.one("SELECT * FROM guide_sources WHERE kind = 'sd'")


def test_signing_in_makes_the_source(srv, client):
    r = _signin(client)
    assert r.status_code == 200 and r.json()["ok"]
    src = r.json()["source"]
    assert src["kind"] == "sd" and src["lineups"] == {"used": 0, "max": 4,
                                                      "adds_left_today": 6}
    assert "username" not in json.dumps(r.json()) and "someone" not in json.dumps(r.json())


def test_the_password_is_never_stored(srv, client):
    assert _signin(client).status_code == 200
    s = json.loads(_row()["settings"])
    assert s["sha1"] == sd_client.sha1_of(PASSWORD)
    assert "password" not in s
    # Every table, every text column: the plain password is nowhere.
    tables = [r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for t in tables:
        for row in db.query(f'SELECT * FROM "{t}"'):
            for v in tuple(row):
                assert PASSWORD not in str(v), t


def test_a_wrong_password_makes_no_source_and_logs_nothing_secret(srv, client, caplog):
    caplog.set_level(logging.DEBUG)
    srv.fail(4003, on="/token")
    r = _signin(client)
    assert r.status_code == 400 and not r.json()["ok"]
    assert _row() is None
    out = json.dumps(r.json()) + caplog.text
    assert PASSWORD not in out and sd_client.sha1_of(PASSWORD) not in out
    assert "someone" not in out


def test_a_bad_login_costs_a_single_sign_in(srv, client):
    srv.fail(4003, on="/token")
    _signin(client)
    n = len([x for x in srv.requests if x["path"] == "/token"])
    assert n == 1


def test_a_missing_login_is_asked_for(srv, client):
    r = client.post("/api/guide-sources", data={"kind": "sd", "username": "", "password": ""})
    assert r.status_code == 400
    assert "username and password" in r.json()["error"]
    assert not srv.requests


def test_sd_off_still_says_so(srv, client, monkeypatch):
    monkeypatch.setattr(sd, "SD_ENABLED", False)
    assert _signin(client).json()["error"] == sd.NOT_AVAILABLE


def test_an_account_that_already_has_lineups_is_counted(srv, client):
    srv.lineups[:] = ["USA-KS12345-X"]
    r = _signin(client)
    assert r.json()["source"]["lineups"]["used"] == 1


def test_headends_and_lineup_add_against_the_fake(srv, client):
    _signin(client)
    h = client.post("/api/sd/headends", data={"country": "USA", "postal": "66101"}).json()
    assert h["ok"]
    assert h["lineups"] == [{"id": "USA-KS12345-X", "name": "Local Broadcast Listings",
                             "location": "Kansas City", "transport": "Antenna"}]
    r = client.put("/api/sd/lineups/USA-KS12345-X").json()
    assert r["ok"] and r["lineups"] == {"used": 1, "max": 4, "adds_left_today": 5}
    assert srv.lineups == ["USA-KS12345-X"]
    got = client.get("/api/sd/lineups").json()
    assert got["ok"] and got["ids"] == ["USA-KS12345-X"]
    r = client.delete("/api/sd/lineups/USA-KS12345-X").json()
    assert r["ok"] and r["lineups"]["used"] == 0 and srv.lineups == []


def test_adds_left_today_is_shown(srv, client):
    _signin(client)
    for i in range(3):
        r = client.put(f"/api/sd/lineups/USA-KS1000{i}-X")
        assert r.status_code == 200, r.text
    r = client.get("/api/sd/lineups").json()
    assert r["lineups"] == {"used": 3, "max": 4, "adds_left_today": 3}


def test_a_fifth_lineup_is_refused_in_plain_words(srv, client):
    _signin(client)
    for i in range(4):
        assert client.put(f"/api/sd/lineups/USA-KS1000{i}-X").status_code == 200
    n = len(srv.requests)
    r = client.put("/api/sd/lineups/USA-KS10009-X")
    assert r.status_code == 400
    assert r.json()["error"] == "A Schedules Direct account holds 4 lineups. Remove one first."
    assert len(srv.requests) == n


def test_headends_need_a_country_and_postal_code(srv, client):
    _signin(client)
    n = len(srv.requests)
    for q in ({"country": "", "postal": "66101"}, {"country": "USA", "postal": ""},
              {"country": "US1", "postal": "66101"}, {"country": "USA", "postal": "a/b?c"}):
        assert client.post("/api/sd/headends", data=q).status_code == 400
    assert len(srv.requests) == n


def test_a_lineup_id_with_odd_characters_is_refused(srv, client):
    _signin(client)
    assert client.put("/api/sd/lineups/..%2Fx").status_code in (400, 404)
    assert client.put("/api/sd/lineups/a%20b").status_code == 400


def test_the_sd_routes_say_so_with_no_account(srv, client):
    for r in (client.post("/api/sd/headends", data={"country": "USA", "postal": "66101"}),
              client.put("/api/sd/lineups/USA-KS12345-X"),
              client.delete("/api/sd/lineups/USA-KS12345-X"),
              client.get("/api/sd/lineups")):
        assert r.status_code == 400
        assert r.json()["error"] == "Set up Schedules Direct first."


def test_only_an_administrator_changes_sd(srv, client, monkeypatch):
    from app.routes import settings
    _signin(client)
    monkeypatch.setattr(settings, "_may_change", lambda request: False)
    for r in (client.post("/api/sd/headends", data={"country": "USA", "postal": "66101"}),
              client.put("/api/sd/lineups/USA-KS12345-X"),
              client.delete("/api/sd/lineups/USA-KS12345-X"),
              client.get("/api/sd/lineups"), _signin(client, "x", "y")):
        assert r.status_code == 403
        assert "someone" not in r.text


def test_sd_terms_text_is_shown(srv, client):
    words = ("Make an account at schedulesdirect.org. It has a free 7-day trial, "
             "then costs US$35 a year. Then enter the username and password here.")
    for page in ("/welcome", "/settings"):
        body = client.get(page).text
        assert words in body, page
        assert 'id="sdchoice"' in body
    # Each user owns the account.
    assert "your own account" in client.get("/settings").text.lower()


def test_the_demo_server_hides_sd(srv, client, monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_DEMO", "1")
    for page in ("/welcome", "/settings"):
        assert 'id="sdchoice"' not in client.get(page).text
    # The demo refuses every change, and sd.available() says no on its own.
    assert not _signin(client).json()["ok"]
    assert not sd.available()
    assert client.post("/api/sd/headends",
                       data={"country": "USA", "postal": "66101"}).status_code in (400, 401, 403)
    assert not srv.requests


def test_no_plex_words_in_the_sd_steps(srv, client):
    body = client.get("/welcome").text
    i = body.index('id="sdchoice"')
    chunk = body[i:i + 3000]
    assert "plex" not in chunk.lower() and chr(0x2014) not in chunk


def test_a_picture_path_outside_the_folder_is_a_404(srv, client, monkeypatch):
    import os

    from app.routes import _sdpic
    with db.tx() as c:
        c.execute("INSERT INTO sd_images (program_key, path, fetched_at) VALUES "
                  "('EP000000010001', '/x/y.img', 1)")

    def boom(_paths):
        raise ValueError("Paths don't have the same drive")
    monkeypatch.setattr(os.path, "commonpath", boom)
    assert _sdpic.read("EP000000010001") is None
    assert client.get("/api/tv/art/sd/EP000000010001").status_code == 404


def test_headends_is_post_only(srv, client):
    _signin(client)
    r = client.get("/api/sd/headends", params={"country": "USA", "postal": "66101"})
    assert r.status_code == 405


def test_headends_answers_are_kept_for_ten_minutes(srv, client, monkeypatch):
    from app.routes import settings
    _signin(client)
    ask = {"country": "USA", "postal": "66101"}
    first = client.post("/api/sd/headends", data=ask).json()
    n = len([r for r in srv.requests if r["path"] == "/headends"])
    assert n == 1
    assert client.post("/api/sd/headends", data=ask).json() == first
    assert len([r for r in srv.requests if r["path"] == "/headends"]) == 1
    # Another place is another question.
    client.post("/api/sd/headends", data={"country": "USA", "postal": "10001"})
    assert len([r for r in srv.requests if r["path"] == "/headends"]) == 2
    # After ten minutes it asks again.
    real = settings.time.time
    monkeypatch.setattr(settings.time, "time", lambda: real() + 601)
    client.post("/api/sd/headends", data=ask)
    assert len([r for r in srv.requests if r["path"] == "/headends"]) == 3


def test_an_unreadable_lineups_answer_is_a_502_not_a_500(srv, client, monkeypatch):
    monkeypatch.setattr(sd_client.SdClient, "lineups", lambda self: ["nope"])
    r = _signin(client)
    assert r.status_code == 502
    assert r.json()["error"] == ("Schedules Direct sent an answer CouchElephant "
                                 "could not read.")
    assert _row() is None


def test_an_added_lineup_shows_its_name_not_its_id(srv, client):
    _signin(client)
    client.post("/api/sd/headends", data={"country": "USA", "postal": "66101"})
    assert client.put("/api/sd/lineups/USA-KS12345-X").json()["ok"]
    got = client.get("/api/sd/lineups").json()
    assert got["named"] == [{"id": "USA-KS12345-X", "name": "Local Broadcast Listings"}]
    client.delete("/api/sd/lineups/USA-KS12345-X")
    assert "USA-KS12345-X" not in (sd._settings(_row()).get("lineup_names") or {})


def test_a_lineup_added_without_a_name_gets_it_on_the_next_read(srv, client):
    _signin(client)
    # Added with no search first (or before names were kept): the ID shows.
    assert client.put("/api/sd/lineups/USA-KS12345-X").json()["ok"]
    assert client.get("/api/sd/lineups").json()["named"][0]["name"] == "USA-KS12345-X"
    sd.SdSource()._run(_row(), sd._settings(_row()))
    assert client.get("/api/sd/lineups").json()["named"][0]["name"] == "Local Broadcast Listings"
