"""A house with no Plex, set up and used through its own routes, start to end."""
import os
import re
import time

import pytest

from app import db, handover, library, plex, recorder
from tests import fake_xmltv as fx
from tests.test_recorder import _until

H = 3600


@pytest.fixture
def fired(no_plex, monkeypatch):
    """The no-Plex guard, counted: it must never have gone off."""
    hits = []
    refuse = plex.Plex.__init__

    def spy(self, *a, **k):
        hits.append(a)
        refuse(self, *a, **k)
    monkeypatch.setattr(plex.Plex, "__init__", spy)
    return hits


def _guide_file(tmp_path):
    now = int(time.time())
    body = (fx.channel("kctv.us", "KCTV")
            + fx.programme("kctv.us", now - 60, now + H, "Game Night")
            + fx.programme("kctv.us", now + 2 * H, now + 3 * H, "Quiz Night", sub="One")
            + fx.programme("kctv.us", now + 4 * H, now + 5 * H, "Quiz Night", sub="Two")
            + fx.programme("kctv.us", now + 6 * H, now + 7 * H, "Late Movie"))
    return fx.write(str(tmp_path / "guide.xml"), body)


def _airing(title):
    return db.one("SELECT a.id FROM airings a JOIN programs p ON p.guid = a.program_guid "
                  "WHERE p.grandparent_title = ? OR p.title = ? "
                  "ORDER BY a.begins_at", (title, title))


def test_e2e_no_plex(fired, tuner_url, client, tmp_path):
    db.set_setting("recorder_encoder", "software")
    # The choice, and the first step: where and what language.
    assert client.get("/welcome").status_code == 200
    r = client.post("/welcome/no-plex", data={"timezone": "UTC", "preferred_language": "en"})
    assert r.json()["ok"] is True, r.text
    assert db.get_setting("timezone") == "UTC"

    # Tuners, guide, library folder: each its own route.
    assert client.post("/api/tv/tuners", data={"address": tuner_url}).json()["ok"] is True
    r = client.post("/api/guide-sources", data={
        "kind": "xmltv", "name": "Cable", "location": _guide_file(tmp_path)})
    assert r.json()["ok"] is True, r.text
    r = client.post("/api/library-folder", data={"folder": "library"})
    assert r.json()["ok"] is True and r.json()["writable"] is True, r.text

    # The house is set up now, so setup is closed, as in a Plex house.
    assert client.get("/welcome", follow_redirects=False).status_code == 303
    again = client.post("/welcome/no-plex", data={"timezone": "UTC"})
    assert again.status_code == 403

    # The guide pull, and the line the guide reads while it runs.
    assert client.post("/welcome/no-plex/pull").json()["ok"] is True
    prog = _until(lambda: (lambda j: j if j["done"] else None)(
        client.get("/api/guide-progress").json()))
    assert [s["state"] for s in prog["sources"]] == ["fine"], prog
    assert "guide.xml" not in str(prog)

    # A one-off that is on now, a pass on a series, and one more airing.
    now_row = _airing("Game Night")
    assert now_row, "the guide has the show that is on now"
    r = client.post("/api/record", data={"airing_id": now_row["id"]})
    assert r.json()["ok"] is True, r.text
    r = client.post("/api/rules", data={"kind": "series", "series": "Quiz Night",
                                        "recorder": "couchelephant"})
    assert r.json()["ok"] is True, r.text
    recs = db.query("SELECT * FROM recordings ORDER BY begins_at")
    assert len(recs) == 3

    # The one that is on records from the fake tuner and finishes.
    rec = next(x for x in recs if "Game Night" in (x["title"] or ""))
    _until(lambda: (recorder.tick() or recorder.get(rec["id"])["state"] == "recording"))
    _until(lambda: recorder.view_info(recorder.get(rec["id"])["uid"])["segments"] > 0)
    recorder.tick(now=recorder.get(rec["id"])["stops_at"] + 1)
    _until(lambda: (recorder.tick() or not recorder.busy(rec["id"])))
    assert recorder.get(rec["id"])["state"] == "finished"

    # It files into the library the setup chose, and plays from there.
    handover.tick(wait=True)
    done = recorder.get(rec["id"])
    assert done["library_path"].startswith(library.library_dir())
    assert os.path.isfile(done["library_path"])
    assert client.get(f"/hls/{done['uid']}/index.m3u8").status_code == 200
    assert client.get(f"/api/tv/recordings/{done['id']}").status_code == 200
    assert fired == [], "something built a Plex client"


def _panel(html):
    """The inside of the No Plex panel, from its first step to its script."""
    start = html.index('id="nstep0"')
    return html[start:html.index("<script>", start)]


def test_the_no_plex_panel_has_no_plex_words(no_plex, client):
    from tests.test_plex_words import _words
    html = client.get("/welcome").text
    assert ">I use Plex<" in html and ">No Plex<" in html
    text = _words(_panel(html))
    assert not re.search(r"plex", text, re.I)
    assert "Playlists arrive in a later version" in text
    assert re.search(r'id="nplay"[^>]*disabled', html)


def test_the_guide_reads_progress_after_setup_with_no_plex(no_plex, tuner, client, tmp_path):
    from tests.test_no_plex_start import _guide_source
    _guide_source()
    html = client.get("/guide?setup=1").text
    assert 'id="gsetup"' in html
    assert 'id="gsetup"' not in client.get("/guide").text
    j = client.get("/api/guide-progress").json()
    assert j["sources"][0]["state"] == "waiting" and j["done"] is False


def _channel_count():
    return db.one("SELECT COUNT(*) c FROM channels")["c"]


def test_a_plex_house_makes_no_tuner_channels(plex_house, client):
    from app import tunerbox
    before = _channel_count()
    assert tunerbox.sync_channels() == 0
    for path in ("/welcome/no-plex/find", "/welcome/no-plex/pull"):
        assert client.post(path).status_code == 403, path
    assert _channel_count() == before


def test_tuner_channels_plex_does_not_map_are_hidden_once_plex_is_added(
        tuner, plex_url):
    from app import sync, tunerbox
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    assert tunerbox.sync_channels() > 0
    assert db.one("SELECT COUNT(*) c FROM channels WHERE made_by = 'tuner'")["c"] > 0
    db.set_setting("plex_url", plex_url)
    db.set_setting("plex_token", "test-token")
    ok, detail = sync.full_sync()
    assert ok, detail
    left = db.query("SELECT vcn, hidden, identifier FROM channels WHERE made_by = 'tuner'")
    assert all(r["hidden"] == 1 and r["identifier"] is None for r in left)


def test_guide_progress_is_for_administrators(no_plex, client, monkeypatch):
    from app.routes import account
    monkeypatch.setattr(account, "_may_change", lambda request: False)
    assert client.get("/api/guide-progress").status_code == 403
