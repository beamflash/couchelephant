"""A playlist's address and its stream links never leave the server."""
import json
import logging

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


def test_it_is_not_in_any_api_reply(client, no_plex):
    pid = _seed()
    seen = []
    for path in ("/api/playlists", f"/api/playlists/{pid}/groups",
                 f"/api/playlists/{pid}/groups?group=", f"/api/playlists/{pid}/remove-preview",
                 "/api/channels", "/api/tv/tuners", "/api/guide-sources",
                 "/api/notices", "/api/recorder/status", "/settings", "/partial/settings"):
        r = client.get(path)
        assert r.status_code in (200, 400), path
        seen.append(r.text)
    r = client.post(f"/api/playlists/{pid}/refresh")
    seen.append(r.text)
    _gone("\n".join(seen))


def test_it_is_not_in_a_notice(client, no_plex):
    pid = _seed()
    client.post(f"/api/playlists/{pid}/refresh")
    assert db.one("SELECT last_error FROM playlists WHERE id = ?", (pid,))["last_error"]
    _gone(client.get("/api/notices").text)
