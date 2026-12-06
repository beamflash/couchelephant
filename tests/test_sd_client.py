"""The Schedules Direct client against the fake server. Never the real one."""
import json
import time

import pytest

from app import db
from app.guides import sd_client
from app.guides.sd_client import ERROR_ACTIONS, SdClient, SdError, sha1_of
from app.version import VERSION
from tests import fake_sd


@pytest.fixture
def srv(monkeypatch):
    base, stop, state = fake_sd.start()
    state.base = base
    sd_client.reset()
    clock = {"t": time.time()}
    monkeypatch.setattr(sd_client, "_now", lambda: clock["t"])
    state.clock = clock
    try:
        yield base, state
    finally:
        stop()
        sd_client.reset()


def _client(base):
    return SdClient("u", sha1_of("secret"), base)


def _tokens(state):
    return [r for r in state.requests if r["path"] == "/token"]


def test_every_request_carries_the_user_agent_and_gzip(srv):
    base, state = srv
    c = _client(base)
    c.headends("USA", "66101")
    assert state.requests
    for r in state.requests:
        assert r["headers"]["user-agent"] == f"CouchElephant/{VERSION}"
        assert "gzip" in r["headers"]["accept-encoding"]


def test_token_is_reused_for_24_hours(srv):
    base, state = srv
    c = _client(base)
    c.headends("USA", "66101")
    c.headends("USA", "66101")
    _client(base).headends("USA", "66101")
    assert len(_tokens(state)) == 1
    state.clock["t"] += 23 * 3600
    c.headends("USA", "66101")
    assert len(_tokens(state)) == 1
    state.clock["t"] += 2 * 3600
    c.headends("USA", "66101")
    assert len(_tokens(state)) == 2


def test_a_4006_gets_one_new_token_and_retries_once(srv):
    base, state = srv
    c = _client(base)
    c.headends("USA", "66101")
    state.expire_token()
    assert c.headends("USA", "66101")
    assert len(_tokens(state)) == 2


def test_a_4006_that_keeps_coming_does_not_loop(srv):
    base, state = srv
    c = _client(base)
    c.headends("USA", "66101")
    state.fail(code=4006, on="/headends")
    with pytest.raises(SdError) as e:
        c.headends("USA", "66101")
    assert e.value.code == 4006
    assert len([r for r in state.requests if r["path"] == "/headends"]) == 3
    assert len(_tokens(state)) == 2


def test_100_token_requests_a_day_is_a_hard_stop(srv):
    base, state = srv
    db.set_setting("sd_token_requests_day", f"{state.clock['t']}:100")
    with pytest.raises(SdError) as e:
        _client(base).headends("USA", "66101")
    assert e.value.action == "backoff" and e.value.code == 0
    assert "tomorrow" in e.value.message
    assert state.requests == []
    state.clock["t"] += 23 * 3600
    with pytest.raises(SdError):
        _client(base).headends("USA", "66101")
    assert state.requests == []
    state.clock["t"] += 2 * 3600
    assert _client(base).headends("USA", "66101")


def test_the_token_counter_counts_and_rolls_over(srv):
    base, state = srv
    t0 = state.clock["t"]
    _client(base).headends("USA", "66101")
    assert db.get_setting("sd_token_requests_day") == f"{t0}:1"
    state.expire_token()
    state.clock["t"] += 3600
    sd_client.reset()
    _client(base).headends("USA", "66101")
    assert db.get_setting("sd_token_requests_day") == f"{t0}:2"
    state.clock["t"] = t0 + 86401
    state.expire_token()
    sd_client.reset()
    _client(base).headends("USA", "66101")
    assert db.get_setting("sd_token_requests_day") == f"{t0 + 86401}:1"


def test_ids_over_5000_are_batched(srv):
    base, state = srv
    ids = [f"EP{n:012d}" for n in range(12000)]
    out = _client(base).programs(ids)
    assert len(out) == 12000
    posts = [r for r in state.requests if r["path"] == "/programs"]
    assert [len(p["body"]) for p in posts] == [5000, 5000, 2000]
    sids = [str(n) for n in range(10001)]
    out = _client(base).schedule_md5(sids, ["2026-12-01"])
    assert len(out) == 10001
    posts = [r for r in state.requests if r["path"] == "/schedules/md5"]
    assert [len(p["body"]) for p in posts] == [5000, 5000, 1]


def test_image_art_is_batched_at_the_documented_500(srv):
    base, state = srv
    _client(base).program_images([f"EP{n:012d}" for n in range(1200)])
    posts = [r for r in state.requests if r["path"] == "/metadata/programs/"]
    assert [len(p["body"]) for p in posts] == [500, 500, 200]


def test_the_calls_return_what_the_server_sent(srv):
    base, state = srv
    c = _client(base)
    assert c.headends("USA", "66101")[0]["headend"] == "KS12345"
    with pytest.raises(SdError) as e:
        c.lineups()
    assert e.value.code == 4102
    c.add_lineup("USA-KS12345-X")
    assert c.lineups()["lineups"][0]["lineup"] == "USA-KS12345-X"
    assert c.schedules([fake_sd.STATION])[0]["stationID"] == fake_sd.STATION
    assert c.schedule_md5([fake_sd.STATION], ["2026-12-01"])[fake_sd.STATION]
    assert c.program_images([fake_sd.PROGRAM_ID])[0]["data"]
    img = c.image("assets/x.jpg")
    assert img == fake_sd.PNG
    c.remove_lineup("USA-KS12345-X")


def test_the_image_host_never_sees_the_token(srv):
    base, state = srv
    _client(base).image("assets/x.jpg")
    pic = [r for r in state.requests if r["path"].startswith("/pic/")]
    assert pic and "token" not in pic[0]["headers"]


# One per spec code: its action, and that it does not loop.
@pytest.mark.parametrize("code,action", [
    (4001, "stop"), (4004, "wait_15m"), (4006, "new_token"), (4007, "stop"),
    (4009, "backoff"), (4010, "backoff"), (4011, "stop"), (3000, "retry_30m"),
    (4100, "show"), (4101, "show")])
def test_each_spec_code_has_its_action_and_never_loops(srv, code, action):
    base, state = srv
    assert ERROR_ACTIONS[code] == action
    c = _client(base)
    state.fail(code=code, on="/headends")
    with pytest.raises(SdError) as e:
        c.headends("USA", "66101")
    assert (e.value.code, e.value.action) == (code, action)
    n = len(state.requests)
    assert n <= 4  # a token, the call, at most one 4006 retry with its token
    # Ask again right away: a blocking action stays off the network.
    if action not in ("show", "new_token"):
        with pytest.raises(SdError):
            c.headends("USA", "66101")
        assert len(state.requests) == n


def test_every_documented_code_maps_to_an_action():
    allowed = {"retry_30m", "wait_15m", "new_token", "stop", "backoff", "show"}
    assert set(fake_sd.ERRORS) <= set(ERROR_ACTIONS)
    assert set(ERROR_ACTIONS.values()) <= allowed


def test_an_unknown_code_backs_off_a_day_and_shows_the_message(srv):
    base, state = srv
    c = _client(base)
    state.failures["/headends"] = [
        {"response": "NEW_THING", "code": 8123, "message": "Something new."}, 1]
    with pytest.raises(SdError) as e:
        c.headends("USA", "66101")
    assert (e.value.code, e.value.action, e.value.message) == (8123, "backoff", "Something new.")
    assert float(db.get_setting("sd_backoff_until")) - state.clock["t"] == 86400
    n = len(state.requests)
    with pytest.raises(SdError):
        c.headends("USA", "66101")
    assert len(state.requests) == n
    state.clock["t"] += 86401
    assert c.headends("USA", "66101")


@pytest.mark.parametrize("code", [1001, 1003, 1012, 2055, 4000, 4002, 4003, 9999])
def test_bug_class_codes_never_stop_for_good(srv, code):
    base, state = srv
    assert ERROR_ACTIONS[code] == "backoff"
    state.fail(code=code, on="/headends", times=1)
    with pytest.raises(SdError) as e:
        _client(base).headends("USA", "66101")
    assert e.value.action == "backoff" and e.value.message
    assert db.get_setting("sd_stop_for", "") == ""
    assert float(db.get_setting("sd_backoff_until")) - state.clock["t"] == 86400
    # A changed login is not held back by it.
    assert SdClient("u", sha1_of("other"), base).headends("USA", "66101")


def test_only_the_account_codes_stop():
    assert {c for c, a in ERROR_ACTIONS.items() if a == "stop"} == {
        4001, 4005, 4007, 4008, 4011}


def test_4009_and_4010_back_off_and_never_hammer(srv):
    base, state = srv
    for code in (4009, 4010):
        sd_client.reset()
        db.set_setting("sd_backoff_until", "0")
        state.requests.clear()
        state.fail(code=code, on="/token", times=1)
        with pytest.raises(SdError):
            _client(base).headends("USA", "66101")
        n = len(state.requests)
        for _ in range(5):
            with pytest.raises(SdError) as e:
                _client(base).headends("USA", "66101")
            assert e.value.code == code and e.value.action == "backoff"
        assert len(state.requests) == n
    # After the backoff, one try goes out again.
    state.clock["t"] += 25 * 3600
    assert _client(base).headends("USA", "66101")


def test_the_backoff_survives_a_restart(srv):
    base, state = srv
    state.fail(code=4009, on="/token", times=1)
    with pytest.raises(SdError):
        _client(base).headends("USA", "66101")
    n = len(state.requests)
    sd_client.reset()  # a new process: only the settings remain
    with pytest.raises(SdError) as e:
        _client(base).headends("USA", "66101")
    assert e.value.code == 4009 and len(state.requests) == n


def test_repeated_backoffs_grow_up_to_a_day(srv):
    base, state = srv
    waits = []
    for _ in range(5):
        state.fail(code=4009, on="/token", times=1)
        with pytest.raises(SdError):
            _client(base).headends("USA", "66101")
        waits.append(float(db.get_setting("sd_backoff_until")) - state.clock["t"])
        state.clock["t"] += waits[-1] + 1
    assert waits == sorted(waits) and waits[-1] == 24 * 3600


def test_3000_offline_waits_30_minutes_then_tries_again(srv):
    base, state = srv
    state.fail(code=3000, on="/headends", times=1)
    c = _client(base)
    with pytest.raises(SdError) as e:
        c.headends("USA", "66101")
    assert e.value.action == "retry_30m"
    state.clock["t"] += 29 * 60
    with pytest.raises(SdError):
        c.headends("USA", "66101")
    state.clock["t"] += 2 * 60
    assert c.headends("USA", "66101")


def test_4004_lockout_waits_15_minutes(srv):
    base, state = srv
    state.fail(code=4004, on="/token", times=1)
    with pytest.raises(SdError):
        _client(base).headends("USA", "66101")
    state.clock["t"] += 14 * 60
    with pytest.raises(SdError):
        _client(base).headends("USA", "66101")
    state.clock["t"] += 2 * 60
    assert _client(base).headends("USA", "66101")


def test_a_network_failure_is_an_error_not_a_crash():
    sd_client.reset()
    with pytest.raises(SdError) as e:
        SdClient("u", sha1_of("x"), "http://127.0.0.1:9").headends("USA", "1")
    assert e.value.action == "retry_30m"


def test_the_password_never_appears_in_a_request_log(srv):
    base, state = srv
    c = _client(base)
    c.headends("USA", "66101")
    blob = json.dumps(state.requests)
    assert "secret" not in blob
    assert sha1_of("secret") in blob
    assert sha1_of("secret") == __import__("hashlib").sha1(b"secret").hexdigest()


def test_the_token_is_masked_in_errors_and_reprs(srv):
    base, state = srv
    c = _client(base)
    c.headends("USA", "66101")
    tok = next(iter(state.tokens))
    state.failures["/headends"] = [
        {"response": "X", "code": 8124, "message": f"bad token {tok} here"}, None]
    with pytest.raises(SdError) as e:
        c.headends("USA", "66101")
    assert tok not in str(e.value) and tok not in e.value.message
    assert tok not in repr(c) and sha1_of("secret") not in repr(c)


def test_a_full_image_url_is_fetched_directly_without_the_token(srv):
    base, state = srv
    c = _client(base)
    assert c.image(base + "/pic/logo") == fake_sd.PNG
    assert state.paths() == ["/pic/logo"]
    h = state.requests[0]["headers"]
    assert "token" not in h and h["user-agent"] == f"CouchElephant/{VERSION}"
    # A bare asset name still goes to SD's image path with the token.
    c.image("assets/x.jpg")
    assert any(r["path"] == "/image/assets/x.jpg" and r["headers"].get("token")
               for r in state.requests)


def test_six_threads_ask_for_one_token(srv):
    import threading
    base, state = srv
    out = []

    def go():
        out.append(_client(base).headends("USA", "66101"))
    ts = [threading.Thread(target=go) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(out) == 6 and len(_tokens(state)) == 1


def _fake_token(c, monkeypatch, issued_server_offset, ttl):
    real = c._send

    def send(method, path, *a, **k):
        if path == "/token":
            now = sd_client._now()
            srv_now = now + issued_server_offset
            return {"code": 0, "token": "t" * 32, "tokenExpires": srv_now + ttl,
                    "serverTime": srv_now}
        return real(method, path, *a, **k)
    monkeypatch.setattr(c, "_send", send)


def test_token_expiry_follows_the_server_clock(srv, monkeypatch):
    base, state = srv
    c = _client(base)
    _fake_token(c, monkeypatch, -7200, 86400)   # server clock 2 h behind
    c.token()
    state.clock["t"] += 23.5 * 3600
    c.token()
    assert len(_tokens(state)) == 0 and db.get_setting("sd_token_requests_day").endswith(":1")


def test_a_token_is_never_called_expired_in_its_first_hour(srv, monkeypatch):
    base, state = srv
    c = _client(base)
    _fake_token(c, monkeypatch, 0, 60)           # SD says it dies in a minute
    c.token()
    state.clock["t"] += 1800
    c.token()
    assert db.get_setting("sd_token_requests_day").endswith(":1")
    state.clock["t"] += 3600
    c.token()
    assert db.get_setting("sd_token_requests_day").endswith(":2")


def test_a_stop_is_remembered_until_the_login_changes(srv):
    base, state = srv
    state.fail(code=4001, on="/headends")
    with pytest.raises(SdError):
        _client(base).headends("USA", "66101")
    n = len(state.requests)
    sd_client.reset()
    with pytest.raises(SdError) as e:
        _client(base).headends("USA", "66101")
    assert e.value.code == 4001 and len(state.requests) == n
    state.clear()
    assert SdClient("u", sha1_of("new password"), base).headends("USA", "66101")


def test_5002_blocks_images_until_midnight_and_nothing_else(srv):
    base, state = srv
    c = _client(base)
    state.fail(code=5002, on="/image", times=1)
    with pytest.raises(SdError) as e:
        c.image("assets/x.jpg")
    assert e.value.code == 5002
    n = len(state.requests)
    with pytest.raises(SdError):
        c.image("assets/y.jpg")
    assert len(state.requests) == n
    assert c.schedules([fake_sd.STATION]) and c.programs([fake_sd.PROGRAM_ID])
    from datetime import UTC, datetime, timedelta
    t = datetime.fromtimestamp(state.clock["t"], UTC)
    midnight = (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    state.clock["t"] = midnight.timestamp() + 1
    assert c.image("assets/y.jpg") == fake_sd.PNG


def test_5004_blocks_images_for_a_day(srv):
    base, state = srv
    c = _client(base)
    state.fail(code=5004, on="/image", times=1)
    with pytest.raises(SdError):
        c.image("assets/x.jpg")
    state.clock["t"] += 23 * 3600
    with pytest.raises(SdError) as e:
        c.image("assets/y.jpg")
    assert e.value.code == 5004
    assert c.schedules([fake_sd.STATION])
    state.clock["t"] += 2 * 3600
    assert c.image("assets/y.jpg") == fake_sd.PNG


def test_a_303_without_a_location_is_an_error_not_a_crash(srv, monkeypatch):
    import httpx
    base, state = srv
    c = _client(base)
    c.token()
    monkeypatch.setattr(c, "_http", lambda *a, **k: httpx.Response(303))
    with pytest.raises(SdError):
        c.image("assets/x.jpg")


def test_headends_arguments_are_url_encoded(srv):
    base, state = srv
    _client(base).headends("USA", "A1A 1A&x=1")
    q = next(r["query"] for r in state.requests if r["path"] == "/headends")
    assert " " not in q and "&x=1" not in q


def test_a_dead_image_host_never_blocks_the_sd_calls(srv):
    base, state = srv
    c = _client(base)
    with pytest.raises(SdError) as e:
        c.image("http://127.0.0.1:9/pic.png")
    assert e.value.action == "show"
    # A host that answers with something that is not a picture, or an error.
    with pytest.raises(SdError) as e:
        c.image(base + "/lineups")
    assert e.value.action == "show"
    for k in ("sd_backoff_until", "sd_images_until", "sd_stop_for"):
        assert float(db.get_setting(k, "0") or 0) == 0 if k.endswith("until") else \
            not db.get_setting(k, "")
    n = len(state.requests)
    assert c.schedules([fake_sd.STATION])
    assert len(state.requests) > n


def test_program_images_uses_trailing_slash_required_by_live_api(srv):
    import httpx
    base, state = srv
    c = _client(base)
    got = c.program_images([fake_sd.PROGRAM_ID])
    assert got[0]["programID"] == fake_sd.PROGRAM_ID
    assert got[0]["data"][0]["uri"] == f"assets/{fake_sd.PROGRAM_ID}.jpg"
    posts = [r for r in state.requests if r["path"] == "/metadata/programs/"]
    assert len(posts) == 1
    tok = c.token()
    no_slash = httpx.post(
        base + "/metadata/programs",
        headers={"token": tok, "User-Agent": "CouchElephant/test"},
        json=[fake_sd.PROGRAM_ID],
    )
    assert no_slash.status_code == 400
    assert no_slash.json()["code"] == 1008
