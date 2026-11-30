"""A playlist's address and its stream links never leave the server."""
import json
import logging
import re

import httpx
import pytest

from app import db, logring, playlist, reportbuild
from tests.test_playlist import _add, _put

LOC = "http://user:pass@host.example/get.php?username=u&password=p"
STREAM = "http://host.example/live/u/p/123.ts"
NEEDLES = ("user:pass", "password=p", "/live/u/p/", "username=u")


def _refuse(request):
    raise httpx.ConnectError("boom " + str(request.url))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(playlist, "_transport", httpx.MockTransport(_refuse))


@pytest.fixture(autouse=True)
def ring():
    logring.install()
    logring.clear()
    yield
    logring.clear()


def _seed():
    pid = _add(location=LOC, name="Provider")
    _put(pid, "a", "Alpha", url=STREAM, number="5")
    playlist._sync_box(pid)
    return pid


def _gone(text):
    for n in NEEDLES:
        assert n not in text, n


def test_a_playlist_url_with_credentials_is_never_in_a_report(no_plex):
    _seed()
    logging.getLogger("couchelephant").warning("trying %s then %s", LOC, STREAM)
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid, kind, state, title, error) VALUES "
                  "('u1', 'recording', 'failed', 'Game', ?)", (f"ffmpeg said {STREAM} failed",))
    scrub = reportbuild.make_scrubber()
    part = reportbuild.server_part(scrub)
    rep = reportbuild.build_report(
        source="web", app={"v": "1"}, trigger={"kind": "manual"},
        app_log=[f"line {LOC}"], server=part, server_note=None, message="m", email="",
        scrub=scrub)
    _gone(json.dumps(rep))
    assert rep["server"]["playlists"] == {"count": 1, "channels": 1, "last_codes": ["not_run"]}


def test_it_is_not_in_the_app_log_ring(no_plex):
    pid = _seed()
    playlist.refresh(pid)          # a download that cannot connect
    assert any("Provider" in ln for ln in logring.recent())
    _gone("\n".join(logring.recent()))


# Routes that stream bytes, hit the network or take a secret of their own.
# Everything else is found from the app, so a new route is covered by itself.
SKIP = {
    "/openapi.json": "the schema, no data",
    "/api/update": "asks the internet for a release",
    "/api/away/check": "probes the network from outside",
    "/settings/plex/signin/{pin}": "polls plex.tv",
    "/api/connect.svg": "a picture",
    "/api/tv/art/{key}": "an image",
    "/logo/{vcn}": "an image",
    "/api/tv/recordings/{rec_id}/stream": "video bytes",
    "/hls/{uid}/{segment}": "video bytes",
    "/hlsk/{token}/{uid}/{segment}": "video bytes",
}


def _fill(path, pid):
    vals = {"pid": pid, "source_id": 1, "rec_id": 1, "rule_id": 1, "vcn": "1000",
            "uid": "u1", "token": "tok", "segment": "s0.ts", "pin": 1, "key": "k"}
    return re.sub(r"\{(\w+)\}", lambda m: str(vals.get(m.group(1), "1")), path)


def test_it_is_not_in_any_api_reply(client, no_plex):
    from app.web import app
    pid = _seed()
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid, kind, state, title, error, channel_vcn) VALUES "
                  "('u1', 'recording', 'failed', 'Game', ?, '5')",
                  ("the stream stopped (the recorder never keeps its link)",))
    seen, paths = [], []
    for r in app.routes:
        if "GET" not in getattr(r, "methods", ()) or r.path in SKIP:
            continue
        paths.append(r.path)
        got = client.get(_fill(r.path, pid))
        seen.append(got.text)
        for n in NEEDLES:
            assert n not in got.text, (r.path, n)
        _gone(got.headers.get("location", ""))
    assert len(paths) > 40, "the route list was not found"
    seen.append(client.post(f"/api/playlists/{pid}/refresh").text)
    _gone("\n".join(seen))


def test_it_is_not_in_a_notice(client, no_plex):
    pid = _seed()
    client.post(f"/api/playlists/{pid}/refresh")
    assert db.one("SELECT last_error FROM playlists WHERE id = ?", (pid,))["last_error"]
    _gone(client.get("/api/notices").text)
