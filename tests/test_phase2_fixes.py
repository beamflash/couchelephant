"""Phase 2 fix wave: sync without Plex, no XMLTV in a Plex house yet, the
setup flag, hidden channels, and the smaller review findings."""
import asyncio
import os
import time

import pytest

from app import db, guides, recorder, sync
from app.guides import xmltv
from app.routes import tv_settings
from tests import fake_xmltv as fx

NOW = int(time.time())
H = 3600


def _file(tmp_path, name="g.xml"):
    body = (fx.channel("kctv.us", "KCTV 5")
            + fx.programme("kctv.us", NOW + H, NOW + 2 * H, "Evening News"))
    return fx.write(str(tmp_path / name), body)


def _xmltv_source(tmp_path):
    with db.tx() as c:
        return c.execute(
            "INSERT INTO guide_sources (kind, name, settings, added_at, next_run_at) "
            "VALUES ('xmltv', 'Cable', ?, ?, 0)",
            (db.js({"location": _file(tmp_path), "hours": 6}), NOW)).lastrowid


# ---- 1. the sync button without Plex ----

def test_sync_button_without_plex_runs_the_guides_and_logs_no_failure(
        client, no_plex, tmp_path):
    sid = _xmltv_source(tmp_path)
    r = client.post("/sync", follow_redirects=False)
    assert r.status_code == 303
    assert db.one("SELECT COUNT(*) c FROM sync_log")["c"] == 0
    assert not [n for n in db.query("SELECT * FROM notices")]
    assert db.one("SELECT last_ok_at FROM guide_sources WHERE id = ?", (sid,))["last_ok_at"]
    assert "Last sync failed" not in client.get("/settings").text


def test_full_sync_with_no_plex_is_a_no_op(no_plex):
    sync.full_sync()
    assert db.one("SELECT COUNT(*) c FROM sync_log")["c"] == 0
    assert db.one("SELECT COUNT(*) c FROM notices")["c"] == 0


def test_sync_button_says_409_when_a_guide_run_is_going(client, no_plex, tmp_path):
    _xmltv_source(tmp_path)
    with guides.RUN_LOCK:
        assert client.post("/sync", follow_redirects=False).status_code == 409


def test_the_apps_sync_without_plex_runs_the_guides(no_plex, tmp_path):
    sid = _xmltv_source(tmp_path)
    asyncio.run(tv_settings._sync_in_background())
    assert db.one("SELECT COUNT(*) c FROM sync_log")["c"] == 0
    assert db.one("SELECT last_ok_at FROM guide_sources WHERE id = ?", (sid,))["last_ok_at"]


def test_the_apps_sync_is_409_when_a_guide_run_is_going(client, no_plex):
    with guides.RUN_LOCK:
        assert client.post("/api/tv/settings/sync").status_code == 409


def test_the_apps_sync_in_a_plex_house_still_runs_full_sync(synced, monkeypatch):
    calls = []
    monkeypatch.setattr(sync, "full_sync", lambda: calls.append(1))
    asyncio.run(tv_settings._sync_in_background())
    assert calls == [1]


# ---- 2. no XMLTV added to a Plex house yet ----

def test_a_plex_house_cannot_add_an_xmltv_guide(client, synced, tmp_path):
    before = db.query("SELECT vcn, guide_channel_id FROM channels ORDER BY vcn")
    r = client.post("/api/guide-sources", data={
        "kind": "xmltv", "name": "Cable", "location": _file(tmp_path)})
    assert r.status_code == 400
    assert r.json()["error"] == "Adding a guide to a Plex house comes in a later version."
    assert db.one("SELECT COUNT(*) c FROM guide_sources WHERE kind = 'xmltv'")["c"] == 0
    assert db.query("SELECT vcn, guide_channel_id FROM channels ORDER BY vcn") == before


def test_a_plex_house_settings_has_no_add_xmltv_button(client, synced):
    assert 'id="gsrcadd"' not in client.get("/settings").text


def test_a_no_plex_house_still_adds_xmltv(client, no_plex, tmp_path):
    r = client.post("/api/guide-sources", data={
        "kind": "xmltv", "name": "Cable", "location": _file(tmp_path)})
    assert r.status_code == 200, r.text
    assert 'id="gsrcadd"' in client.get("/settings").text


# ---- 3. the setup flag ----

def test_upgrade_sets_the_setup_flag_for_a_plex_house():
    with db.tx() as c:
        c.execute("DELETE FROM settings WHERE key = 'setup_done'")
    db.init()
    assert db.get_setting("setup_done") == "1"


def test_upgrade_sets_the_flag_for_a_tuner_and_guide_house(no_plex, tuner, tmp_path):
    from app import tunerbox
    tunerbox.sync_channels()
    _xmltv_source(tmp_path)
    with db.tx() as c:
        c.execute("DELETE FROM settings WHERE key = 'setup_done'")
    db.init()
    assert db.get_setting("setup_done") == "1"


def test_losing_the_last_guide_does_not_reopen_welcome(client, no_plex, tmp_path):
    db.set_setting("setup_done", "1")
    r = client.get("/guide", follow_redirects=False)
    assert r.status_code != 303 or "/welcome" not in r.headers["location"]
    assert client.get("/welcome", follow_redirects=False).status_code == 303
    assert "Nothing is set up yet" in client.get("/settings").text


def test_an_unconfigured_new_house_still_gets_welcome(client, no_plex):
    r = client.get("/guide", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/welcome"


def test_welcome_posts_are_403_once_set_up(client, no_plex, plex_url):
    db.set_setting("setup_done", "1")
    assert client.post("/welcome", data={"plex_url": plex_url,
                                         "plex_token": "t"}).status_code == 403
    for p in ("/welcome/no-plex", "/welcome/no-plex/find", "/welcome/no-plex/pull"):
        assert client.post(p, data={"timezone": "UTC"}).status_code == 403, p
    assert db.get_setting("plex_url") == ""


def test_finishing_no_plex_setup_sets_the_flag(client, no_plex):
    assert db.get_setting("setup_done") != "1"
    assert client.post("/welcome/no-plex/pull").json()["ok"] is True
    assert db.get_setting("setup_done") == "1"


# ---- 4. a tuner channel hidden before Plex stays hidden only if Plex skips it ----

def test_a_hidden_tuner_channel_shows_once_plex_maps_it(plex):
    ident = {}
    for dvr in plex.dvrs():
        for dev in dvr.get("Device") or []:
            for ch in dev.get("ChannelMapping") or []:
                ident[ch["deviceIdentifier"]] = ch["channelKey"]
    mapped, other = list(ident)[:2]
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, made_by, hidden, updated_at) "
                  "VALUES (?, 'tuner', 1, 0)", (mapped,))
        # A Plex row the user hid themselves stays hidden.
        c.execute("INSERT INTO channels (vcn, hidden, updated_at) VALUES (?, 1, 0)",
                  (other,))
    sync.sync_channels(plex)
    row = db.one("SELECT hidden, made_by FROM channels WHERE vcn = ?", (mapped,))
    assert (row["hidden"], row["made_by"]) == (0, None)
    assert db.one("SELECT hidden FROM channels WHERE vcn = ?", (other,))["hidden"] == 1


# ---- 5. keep rules wait for the move into Plex ----

def test_keep_last_n_leaves_a_recording_waiting_to_move_into_plex(synced, tmp_path):
    from tests.test_keep_rules import _pass, _rec
    for k in ("shows", "movies", "sports", "other"):
        db.set_setting(f"recorder_{k}_folder", "tv")
        db.set_setting(f"recorder_{k}_section", "2")
    pid = _pass("last_n", 1)
    older = _rec(pid, age_days=5, title="Older")
    newer = _rec(pid, age_days=1, title="Newer")
    assert recorder.tidy_keep() == []
    filed = tmp_path / "older.ts"
    filed.write_bytes(b"x")
    recorder._set(older, library_path=str(filed))
    assert recorder.tidy_keep() == [older]
    assert recorder.get(newer)


# ---- 6. library folder is checked before it is made ----

@pytest.mark.parametrize("bad", ["../escape-one", "a/../../escape-two", "..\\escape-three"])
def test_library_folder_refuses_dotdot_and_makes_nothing(client, bad):
    parent = os.path.dirname(os.path.abspath(recorder.REC_DIR))
    before = set(os.listdir(parent))
    r = client.post("/api/library-folder", data={"folder": bad})
    assert r.json()["ok"] is False
    assert set(os.listdir(parent)) == before
    assert not db.get_setting("library_folder")


def test_library_folder_still_takes_a_plain_name(client):
    r = client.post("/api/library-folder", data={"folder": "shows-here"})
    assert r.json()["ok"] is True
    assert os.path.isdir(os.path.join(recorder.REC_DIR, "shows-here"))


# ---- 7. the XMLTV download has a size cap ----

def test_an_oversize_xmltv_download_fails_and_leaves_no_file(monkeypatch):
    import httpx

    class Resp:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_raw(self, n):
            for _ in range(10):
                yield b"x" * 400

    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Resp())
    monkeypatch.setattr(xmltv, "MAX_DOWNLOAD_BYTES", 1000)
    with pytest.raises(xmltv.Failed, match="the guide file is larger than 2 GB"):
        xmltv._fetch("http://guide.invalid/x.xml")
    tmpdir = xmltv.paths.data_dir() / "xmltv-tmp"
    assert not list(tmpdir.iterdir())


# ---- 8. Refresh now on a Plex row after Plex is removed ----

def test_refresh_now_on_the_plex_row_is_refused_when_plex_is_gone(client, no_plex):
    with db.tx() as c:
        sid = c.execute("INSERT INTO guide_sources (kind, name, settings, added_at) "
                        "VALUES ('plex', 'Plex', '{}', 0)").lastrowid
    r = client.post(f"/api/guide-sources/{sid}/refresh")
    assert r.status_code == 400
    assert r.json()["error"] == "This guide is not active."
    assert db.one("SELECT COUNT(*) c FROM sync_log")["c"] == 0


# ---- 9. record options leave hidden channels out ----

def test_record_options_do_not_list_hidden_channels(client, synced):
    aid = db.one("SELECT id FROM airings WHERE premiere = 1 AND drm = 0")["id"]
    vcns = [c["vcn"] for c in db.query("SELECT vcn FROM channels")]
    with db.tx() as c:
        c.execute("UPDATE channels SET hidden = 1 WHERE vcn = ?", (vcns[0],))
    d = client.get("/api/record/options", params={"airing_id": aid}).json()
    listed = {c["vcn"] for c in d["channels"]}
    assert vcns[0] not in listed and listed
