"""The fake Schedules Direct server, and the switch that turns SD off."""
import gzip
import hashlib
import json
import threading

import httpx
import pytest

from app.guides import sd
from tests import fake_sd


@pytest.fixture
def srv(monkeypatch):
    base, stop, state = fake_sd.start()
    monkeypatch.setattr(sd, "SD_BASE", base)
    try:
        yield base, state
    finally:
        stop()


def _token(base, state=None):
    pw = hashlib.sha1(b"secret").hexdigest()
    r = httpx.post(base + "/token", json={"username": "u", "password": pw, "newToken": False})
    return r


def _h(tok):
    return {"token": tok, "User-Agent": "CouchElephant/test"}


def _tok(base):
    return _token(base).json()["token"]


def test_constants():
    assert sd.SD_ENABLED is True
    assert sd.SD_BASE == "https://json.schedulesdirect.org/20141201"
    assert sd.SD_HOURLY_FLOOR == 3600


def test_token_shape(srv):
    base, state = srv
    j = _token(base).json()
    assert j["code"] == 0 and j["message"] == "OK" and len(j["token"]) == 32
    assert {"serverID", "datetime", "tokenExpires", "serverTime"} <= set(j)
    assert state.requests[0]["path"] == "/token"
    assert state.requests[0]["headers"]["user-agent"]


def test_bad_hash_is_4002(srv):
    base, _ = srv
    j = httpx.post(base + "/token", json={"username": "u", "password": "nope"}).json()
    assert j["code"] == 4002 and j["response"] == "INVALID_HASH"


def test_headends_and_lineups(srv):
    base, state = srv
    t = _tok(base)
    heads = httpx.get(base + "/headends?country=USA&postalcode=66101", headers=_h(t)).json()
    assert heads[0]["headend"] and heads[0]["lineups"][0]["lineup"].startswith("USA-")
    lid = heads[0]["lineups"][0]["lineup"]
    put = httpx.put(base + "/lineups/" + lid, headers=_h(t)).json()
    assert put["code"] == 0 and put["changesRemaining"] == 5
    again = httpx.put(base + "/lineups/" + lid, headers=_h(t)).json()
    assert again["code"] == 2100
    mine = httpx.get(base + "/lineups", headers=_h(t)).json()
    assert [x["lineup"] for x in mine["lineups"]] == [lid]
    gone = httpx.delete(base + "/lineups/" + lid, headers=_h(t)).json()
    assert gone["code"] == 0
    assert httpx.delete(base + "/lineups/" + lid, headers=_h(t)).json()["code"] == 2103


def test_lineup_limits(srv):
    base, _ = srv
    t = _tok(base)
    for i in range(4):
        assert httpx.put(f"{base}/lineups/USA-L{i}-X", headers=_h(t)).json()["code"] == 0
    assert httpx.put(f"{base}/lineups/USA-L9-X", headers=_h(t)).json()["code"] == 4100


def test_station_map(srv):
    base, _ = srv
    t = _tok(base)
    lid = "USA-KC1-X"
    httpx.put(f"{base}/lineups/{lid}", headers=_h(t))
    j = httpx.get(f"{base}/lineups/{lid}", headers=_h(t)).json()
    assert j["map"][0]["stationID"] and j["map"][0]["channel"]
    st = j["stations"][0]
    assert {"stationID", "name", "callsign"} <= set(st)
    assert j["metadata"]["lineup"] == lid


def test_schedules_md5_programs(srv):
    base, _ = srv
    t = _tok(base)
    sid = fake_sd.STATION
    sch = httpx.post(base + "/schedules", headers=_h(t),
                     json=[{"stationID": sid, "date": ["2026-12-01"]}]).json()
    prog = sch[0]["programs"][0]
    assert sch[0]["stationID"] == sid
    assert {"programID", "airDateTime", "duration", "md5"} <= set(prog)
    assert sch[0]["metadata"]["startDate"] == "2026-12-01"
    md5 = httpx.post(base + "/schedules/md5", headers=_h(t),
                     json=[{"stationID": sid, "date": ["2026-12-01"]}]).json()
    assert md5[sid]["2026-12-01"]["md5"] and md5[sid]["2026-12-01"]["code"] == 0
    progs = httpx.post(base + "/programs", headers=_h(t), json=[prog["programID"]]).json()
    assert progs[0]["programID"] == prog["programID"]
    assert progs[0]["titles"][0]["title120"]
    bad = httpx.post(base + "/programs", headers=_h(t), json=["XX0"]).json()
    assert bad[0]["code"] == 6000


def test_chunk_limit_is_1006(srv):
    base, _ = srv
    t = _tok(base)
    r = httpx.post(base + "/programs", headers=_h(t), json=["EP0"] * 5001).json()
    assert r["code"] == 1006


def test_art_and_image_redirect(srv):
    base, _ = srv
    t = _tok(base)
    art = httpx.post(base + "/metadata/programs", headers=_h(t),
                     json=[fake_sd.PROGRAM_ID]).json()
    uri = art[0]["data"][0]["uri"]
    r = httpx.get(base + "/image/" + uri, headers=_h(t), follow_redirects=False)
    assert r.status_code == 303 and "/pic/" in r.headers["location"]
    pic = httpx.get(r.headers["location"])
    assert pic.content[:4] == b"\x89PNG"


def test_gzip_when_asked(srv):
    base, state = srv
    t = _tok(base)
    with httpx.Client() as c:
        r = c.send(c.build_request("GET", base + "/lineups",
                                   headers={**_h(t), "Accept-Encoding": "gzip"}))
    assert r.headers.get("content-encoding") == "gzip"
    assert json.loads(r.content)["code"] == 0
    raw = httpx.get(base + "/lineups", headers={**_h(t), "Accept-Encoding": "identity"})
    assert "content-encoding" not in raw.headers
    assert gzip  # imported for the check above


def test_error_injection_returns_the_documented_body(srv):
    base, state = srv
    t = _tok(base)
    state.fail(code=4006, on="/schedules")
    j = httpx.post(base + "/schedules", headers=_h(t), json=[]).json()
    assert j["code"] == 4006 and j["response"] == "TOKEN_EXPIRED"
    assert {"serverID", "message", "datetime", "serverTime"} <= set(j)


def test_token_expiry(srv):
    base, state = srv
    t = _tok(base)
    state.expire_token()
    j = httpx.get(base + "/lineups", headers=_h(t)).json()
    assert j["code"] == 4006
    assert httpx.get(base + "/lineups", headers=_h(_tok(base))).json()["code"] == 0


def test_missing_token_is_1004(srv):
    base, _ = srv
    assert httpx.get(base + "/lineups").json()["code"] == 1004


def test_stop_leaves_nothing_running():
    before = threading.active_count()
    base, stop, _ = fake_sd.start()
    stop()
    assert threading.active_count() <= before
    with pytest.raises(httpx.TransportError):
        httpx.get(base + "/lineups", timeout=1)


def test_binds_loopback_only(srv):
    assert srv[0].startswith("http://127.0.0.1:")


def test_register_follows_the_switch(monkeypatch):
    from app import guides
    monkeypatch.setattr(guides, "KINDS", {})
    monkeypatch.setattr(sd, "SD_ENABLED", False)
    sd.register_if_enabled(object)
    assert "sd" not in guides.KINDS
    monkeypatch.setattr(sd, "SD_ENABLED", True)
    sd.register_if_enabled(object)
    assert guides.KINDS["sd"] is object


def test_sd_off_hides_the_choice_and_refuses_the_kind(client, no_plex, monkeypatch):
    monkeypatch.setattr(sd, "SD_ENABLED", False)
    r = client.post("/api/guide-sources", data={"kind": "sd", "name": "SD"})
    assert r.status_code == 400
    assert r.json()["error"] == "Schedules Direct is not available in this version. Use XMLTV."
    for url in ("/welcome", "/settings"):
        page = client.get(url)
        assert 'id="sdchoice"' not in page.text, url


def test_sd_on_places_the_choice(client, no_plex, monkeypatch):
    monkeypatch.setattr(sd, "SD_ENABLED", True)
    # Task 23 fills this slot; the gate is what is tested here.
    assert 'id="sdchoice"' in client.get("/welcome").text
    assert 'id="sdchoice"' in client.get("/settings").text
