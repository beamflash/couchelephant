"""Fixes from the Phase 4 review: a wait mid-pictures, signing in again, the
report scrub, recordings keeping their pictures, and the picture fetch caps."""
import json
import os
import time

import httpx
import pytest

from app import db, guides, recart, recorder
from app.guides import sd, sd_client
from app.guides.sd import SdSource
from tests import fake_sd
from tests.test_sd_source import _later, _row, _run, _source, _tuner

PASSWORD = "hunter22pw-plain"


@pytest.fixture
def srv(monkeypatch, no_plex):
    base, stop, state = fake_sd.start()
    monkeypatch.setattr(sd, "SD_BASE", base)
    sd_client.reset()
    for k in ("sd_backoff_until", "sd_stop_for", "sd_images_until", "sd_backoff_for",
              "sd_token_requests_day", "sd_last_attempt"):
        db.set_setting(k, "")
    try:
        yield state
    finally:
        stop()
        sd_client.reset()


def _due():
    return db.one("SELECT COUNT(*) n FROM sd_programs WHERE picture_due = 1")["n"]


# ----- 1. a wait mid-pictures leaves the rest due

@pytest.mark.parametrize("err", [
    sd_client.SdError(3000, "offline", "retry_30m"),
    sd_client.SdError(4009, "too many", "backoff"),
    sd_client.SdNetworkError(0, "no network", "show"),
])
def test_a_wait_during_the_pictures_leaves_the_rest_due(srv, monkeypatch, err):
    sid = _source(srv)
    _tuner()

    def boom(self, uri):
        raise err
    monkeypatch.setattr(sd_client.SdClient, "image", boom)
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM sd_images")["n"] == 0
    assert _due() == 2


def test_a_refused_picture_alone_is_settled(srv, monkeypatch):
    sid = _source(srv)
    _tuner()

    def refuse(self, uri):
        raise sd_client.SdError(5000, "no such picture", "show")
    monkeypatch.setattr(sd_client.SdClient, "image", refuse)
    assert _run(sid)[0]
    assert _due() == 0


# ----- 2. sign in again

def _stopped(srv, client):
    sid = _source(srv)
    _tuner()
    srv.fail(4001, on="/lineups")
    ok, _ = _run(sid)
    assert not ok and _row(sid)["enabled"] == 0
    srv.clear()
    return sid


def test_sign_in_again_turns_a_stopped_source_back_on(srv, client):
    sid = _stopped(srv, client)
    assert db.get_setting("sd_stop_for", "")
    r = client.post("/api/sd/signin", data={"username": "someone", "password": PASSWORD})
    assert r.json()["ok"], r.text
    row = _row(sid)
    assert row["enabled"] == 1 and row["next_run_at"] == 0
    st = json.loads(row["settings"])
    assert st["sha1"] == sd_client.sha1_of(PASSWORD) and st["lineups"] == ["USA-KS12345-X"]
    assert PASSWORD not in row["settings"] and PASSWORD not in r.text
    assert not db.get_setting("sd_stop_for", "")
    assert db.one("SELECT COUNT(*) n FROM notices WHERE code LIKE 'sd_stopped_%' "
                  "AND resolved_at IS NULL")["n"] == 0
    _later(sid)
    assert _run(sid)[0]


def test_sign_in_again_with_a_new_name_replaces_the_login(srv, client):
    sid = _stopped(srv, client)
    r = client.post("/api/sd/signin", data={"username": "other", "password": "newpw12345"})
    assert r.json()["ok"]
    st = json.loads(_row(sid)["settings"])
    assert st["username"] == "other" and st["sha1"] == sd_client.sha1_of("newpw12345")


def test_sign_in_again_needs_both_and_leaves_the_source_off_on_a_bad_login(srv, client):
    sid = _stopped(srv, client)
    assert not client.post("/api/sd/signin", data={"username": "someone"}).json()["ok"]
    srv.fail(4001, on="/token")
    r = client.post("/api/sd/signin", data={"username": "someone", "password": PASSWORD})
    assert not r.json()["ok"]
    assert _row(sid)["enabled"] == 0
    assert PASSWORD not in r.text


def test_sign_in_again_without_a_source_is_refused(srv, client):
    r = client.post("/api/sd/signin", data={"username": "someone", "password": PASSWORD})
    assert not r.json()["ok"]


def test_the_stop_notice_points_at_sign_in_again(srv):
    sid = _source(srv)
    _tuner()
    srv.fail(4001, on="/lineups")
    _run(sid)
    n = db.one("SELECT * FROM notices WHERE code = 'sd_stopped_4001'")
    assert "Sign in again" in n["hint"] and "turn the source" not in n["hint"]


# ----- 3. the report scrub keeps plain words

def test_sd_bookkeeping_does_not_eat_words_in_a_report(srv, client):
    from app import reportbuild, reportscrub
    sid = _source(srv)
    for k, v in (("sd_backoff_action", "backoff"), ("sd_backoff_code", "4009"),
                 ("sd_backoff_message", "too many logins"), ("sd_backoff_step", "3600")):
        db.set_setting(k, v)
    s = reportbuild.make_scrubber()
    out = s.text("sd will backoff after error 4009, and too many logins")
    assert "backoff" in out and "4009" in out and "too many logins" in out
    # The login itself is still a secret.
    assert "someone" not in s.text("signed in as someone")
    assert sd_client.sha1_of("hunter22pw") not in s.text(sd_client.sha1_of("hunter22pw"))
    for k in reportscrub.NEVER_SENT_PLAIN:
        assert k not in reportscrub.SECRET_SETTINGS_ALL
    assert sid


# ----- 4. a recording keeps the picture

def _booked_sd_recording(srv):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    a = db.one("SELECT a.*, p.title, p.grandparent_title, p.rating_key, p.teams "
               "FROM airings a JOIN programs p ON p.guid = a.program_guid "
               "WHERE p.guid LIKE 'sd:%' AND a.ends_at > ? ORDER BY a.begins_at",
               (time.time(),))
    assert a, "the fake has no future airing"
    return sid, recorder.book(a)


def test_a_recording_from_sd_keeps_its_own_picture(srv, client):
    sid, rid = _booked_sd_recording(srv)
    rec = db.one("SELECT * FROM recordings WHERE id = ?", (rid,))
    own = recart.kept_file(rec["uid"])
    assert own and own.read_bytes() == fake_sd.PNG
    # The guide tidies its file away after the programme aired.
    for r in db.query("SELECT path FROM sd_images"):
        os.remove(r["path"])
    with db.tx() as c:
        c.execute("DELETE FROM sd_images")
    recart.keep_sd_pictures()
    assert recart.kept_file(rec["uid"])
    r = client.get(f"/api/tv/art/{rec['uid']}")
    assert r.status_code == 200 and r.content == fake_sd.PNG


def test_a_picture_that_arrives_after_booking_is_copied_by_the_sweep(srv):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid, kind, state, program_guid, title, "
                  "created_at, updated_at) VALUES (?, 'recording', 'finished', ?, 't', 1, 1)",
                  ("a" * 32, "sd:" + fake_sd.PROGRAM_ID))
    assert recart.kept_file("a" * 32) is None
    recart.refresh_from_guide()
    assert recart.kept_file("a" * 32)
    with db.tx() as c:
        c.execute("DELETE FROM recordings WHERE uid = ?", ("a" * 32,))
    recart.refresh_from_guide()
    assert recart.kept_file("a" * 32) is None


# ----- 5. the whole-URL picture fetch is capped

def _client():
    return sd_client.SdClient("someone", sd_client.sha1_of("x"), sd.SD_BASE)


def _serve(monkeypatch, handler):
    real = httpx.Client

    class Fake(real):
        def __init__(self, *a, **k):
            k["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **k)
    monkeypatch.setattr(sd_client.httpx, "Client", Fake)


def test_a_huge_absolute_picture_is_refused(srv, monkeypatch):
    big = b"\x89PNG\r\n\x1a\n" + b"0" * (sd_client.IMAGE_MAX + 10)
    _serve(monkeypatch, lambda req: httpx.Response(200, content=big,
                                                   headers={"content-type": "image/png"}))
    with pytest.raises(sd_client.SdError) as e:
        _client().image("https://example.test/p.png")
    assert e.value.action == "show"


def test_a_normal_absolute_picture_is_read(srv, monkeypatch):
    _serve(monkeypatch, lambda req: httpx.Response(200, content=fake_sd.PNG,
                                                   headers={"content-type": "image/png"}))
    assert _client().image("https://example.test/p.png") == fake_sd.PNG


def test_picture_redirects_are_capped_and_stay_on_http(srv, monkeypatch):
    def loop(req):
        return httpx.Response(302, headers={"location": "https://example.test/next"})
    _serve(monkeypatch, loop)
    with pytest.raises(sd_client.SdError):
        _client().image("https://example.test/p.png")

    def ftp(req):
        return httpx.Response(302, headers={"location": "ftp://example.test/x"})
    _serve(monkeypatch, ftp)
    with pytest.raises(sd_client.SdError):
        _client().image("https://example.test/p.png")


def test_a_few_redirects_are_followed(srv, monkeypatch):
    def hop(req):
        n = int(req.url.path.strip("/") or 0)
        if n < 2:
            return httpx.Response(302, headers={"location": f"https://example.test/{n + 1}"})
        return httpx.Response(200, content=fake_sd.PNG, headers={"content-type": "image/png"})
    _serve(monkeypatch, hop)
    assert _client().image("https://example.test/0") == fake_sd.PNG


# ----- 6. a kind that cannot be built does not stop the run

def test_a_source_that_cannot_be_built_is_recorded_not_raised(srv, monkeypatch):
    sid = _source(srv)

    class Broken(SdSource):
        def __init__(self):
            raise RuntimeError("no")
    monkeypatch.setitem(guides.KINDS, "sd", Broken)
    ok, detail = guides._run_row(_row(sid), int(time.time()), 3600)
    assert not ok and "RuntimeError" in detail
    assert _row(sid)["last_error"]


# ----- 7. hours on an SD row

def test_hours_on_an_sd_row_do_not_mention_plex(srv, client):
    sid = _source(srv)
    r = client.post(f"/api/guide-sources/{sid}", data={"hours": "6"})
    assert not r.json()["ok"]
    assert "Plex" not in r.json()["error"] and "Schedules Direct" in r.json()["error"]
