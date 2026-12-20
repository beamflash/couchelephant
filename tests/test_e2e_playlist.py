"""A house with no Plex records from a playlist and from a Threadfin-shaped
box at the same time, start to end, through its own routes."""
import os
import shutil
import time

import pytest

from app import db, handover, library, plex, recorder
from tests import fake_iptv, fake_tuner
from tests import fake_xmltv as fx
from tests.test_recorder import _until

H = 3600


def _real_ffmpeg():
    ff = shutil.which("ffmpeg")
    if not ff:
        pytest.skip("no real ffmpeg here")
    return ff


@pytest.fixture(autouse=True)
def in_scratch(tmp_path, monkeypatch):
    """Nothing a stray ffmpeg writes can land in the repo."""
    monkeypatch.chdir(tmp_path)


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


def _airing(title):
    return db.one("SELECT a.id FROM airings a JOIN programs p ON p.guid = a.program_guid "
                  "WHERE p.title = ? ORDER BY a.begins_at", (title,))


def _finish(rec_id):
    _until(lambda: (recorder.tick() or recorder.get(rec_id)["state"] == "recording"), 20)
    _until(lambda: os.path.getsize(recorder.broadcast_path(recorder.get(rec_id)["uid"])) > 5000)


def test_e2e_playlist_no_plex(fired, client, tmp_path, monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_CAPTURE_FFMPEG", _real_ffmpeg())
    monkeypatch.setattr(recorder, "NO_DATA_SECONDS", 10)
    monkeypatch.setattr(recorder, "PLAYLIST_FIRST_DATA_SECONDS", 10)
    monkeypatch.setattr(recorder, "PLAYLIST_QUIET_SECONDS", 10)
    db.set_setting("recorder_encoder", "software")
    # The box sends a real (small) picture, so the file can be made watchable.
    monkeypatch.setattr(fake_tuner, "VIDEO", True)
    monkeypatch.setattr(fake_tuner, "SIZE", "160x120")
    monkeypatch.setattr(fake_tuner, "RATE", "15")
    monkeypatch.setattr(fake_tuner, "BITRATE", "200k")
    iptv, stop_iptv, _ = fake_iptv.start()
    # A Threadfin box: it never answers the HDHomeRun status call.
    box_url, stop_box, box = fake_tuner.start_box(
        device_id="THREADFIN", status=False, lineup=[("9.1", "KMBC")], total=2)
    try:
        r = client.post("/welcome/no-plex", data={"timezone": "UTC", "preferred_language": "en"})
        assert r.json()["ok"] is True, r.text
        assert client.post("/api/tv/tuners", data={"address": box_url}).json()["ok"] is True

        m3u = tmp_path / "list.m3u"
        m3u.write_text('#EXTM3U\n#EXTINF:-1 tvg-id="game.one" tvg-chno="201" '
                       'tvg-name="Game One" group-title="Sports",Game One\n'
                       f"{iptv}/live.ts\n")
        r = client.post("/api/playlists", data={"name": "Mine", "location": str(m3u)})
        assert r.json()["ok"] is True, r.text

        now = int(time.time())
        body = (fx.channel("game.one", "Game One")
                + fx.programme("game.one", now - 60, now + H, "Playlist Show")
                + fx.channel("kmbc.us", "KMBC")
                + fx.programme("kmbc.us", now - 60, now + H, "Threadfin Show"))
        guide = fx.write(str(tmp_path / "guide.xml"), body)
        r = client.post("/api/guide-sources", data={"kind": "xmltv", "name": "Cable",
                                                    "location": guide})
        assert r.json()["ok"] is True, r.text
        r = client.post("/api/library-folder", data={"folder": "library"})
        assert r.json()["ok"] is True, r.text
        assert client.post("/welcome/no-plex/pull").json()["ok"] is True
        _until(lambda: client.get("/api/guide-progress").json()["done"] or None)

        # The playlist's channel linked to the guide by its tvg-id.
        link = db.one("SELECT guide_link_by AS b FROM channels WHERE tvg_id = 'game.one'")
        assert link["b"] == "tvg-id"

        pl, tf = _airing("Playlist Show"), _airing("Threadfin Show")
        assert pl and tf, "both shows are in the guide"
        for a in (pl, tf):
            assert client.post("/api/record", data={"airing_id": a["id"]}).json()["ok"] is True
        recs = {r["title"]: r for r in db.query("SELECT * FROM recordings")}
        p, t = recs["Playlist Show"], recs["Threadfin Show"]

        # Both at once.
        _finish(p["id"])
        _finish(t["id"])
        assert recorder.get(p["id"])["tuner_box"] != recorder.get(t["id"])["tuner_box"]
        for x in (p, t):
            recorder.tick(now=recorder.get(x["id"])["stops_at"] + 1)
        for x in (p, t):
            _until(lambda x=x: (recorder.tick() or not recorder.busy(x["id"])), 30)
            assert recorder.get(x["id"])["state"] == "finished"

        # One handover at a time: file both.
        for _ in range(2):
            handover.tick(wait=True)
        for x in (p, t):
            done = recorder.get(x["id"])
            assert done["library_path"].startswith(library.library_dir())
            assert os.path.getsize(done["library_path"]) > 5000
            assert client.get(f"/hls/{done['uid']}/index.m3u8").status_code == 200
        assert fired == [], "something built a Plex client"
        assert box.streams, "the Threadfin box was streamed"
    finally:
        recorder.shutdown()
        stop_box()
        stop_iptv()

