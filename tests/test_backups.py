"""Snapshot backups: jobs, archives, retention, encryption, restore."""
import io
import os
import time
import zipfile

import pytest

from app import backups, db, guides, portable, setupcopy
from app.routes import record as record_routes


@pytest.fixture
def dest(tmp_path):
    return str(tmp_path / "backups")


def _job(dest, **kw):
    kw.setdefault("name", "Nightly")
    kw.setdefault("dest_path", dest)
    kw.setdefault("enabled", True)
    kw.setdefault("retention", 3)
    kw.setdefault("every_hours", 24)
    return backups.save_job(None, **kw)


def test_a_job_can_be_made_changed_and_removed(dest):
    jid = _job(dest)
    jobs = backups.jobs()
    assert len(jobs) == 1 and jobs[0]["name"] == "Nightly"
    backups.save_job(jid, name="Weekly", dest_path=dest, every_hours=168,
                     retention=4, enabled=True)
    assert backups.jobs()[0]["name"] == "Weekly"
    backups.delete_job(jid)
    assert backups.jobs() == []


def test_a_passphrase_is_never_handed_back(dest):
    _job(dest, passphrase="open sesame")
    job = backups.jobs()[0]
    assert "passphrase" not in job
    assert job["encrypted"] is True


def test_a_blank_passphrase_leaves_the_old_one_alone(dest):
    jid = _job(dest, passphrase="open sesame")
    backups.save_job(jid, name="Nightly", dest_path=dest, passphrase="")
    assert backups.jobs()[0]["encrypted"] is True
    backups.save_job(jid, name="Nightly", dest_path=dest, passphrase="off")
    assert backups.jobs()[0]["encrypted"] is False


def test_running_a_job_writes_an_archive(dest, client, synced):
    client.post("/api/pass", data={"team_id": "236"})
    out = backups.run_job(_job(dest))
    assert out["ok"]
    assert os.path.isfile(os.path.join(dest, out["file"]))
    job = backups.jobs()[0]
    assert job["last_ok"] == 1 and job["last_file"] == out["file"]


def test_the_archive_holds_both_the_export_and_the_database_files(dest, synced):
    out = backups.run_job(_job(dest, raw_db=True))
    with zipfile.ZipFile(os.path.join(dest, out["file"])) as z:
        names = z.namelist()
    assert portable.MANIFEST in names
    assert "sqlite/couchelephant.db" in names
    assert "sqlite/auth.db" in names


def test_the_database_copy_is_consistent_with_a_connection_open(dest, synced):
    """SQLite's own online backup, not a file copy, so a snapshot taken
    mid-write is a database rather than a torn page."""
    out = backups.run_job(_job(dest, raw_db=True))
    with zipfile.ZipFile(os.path.join(dest, out["file"])) as z:
        blob = z.read("sqlite/couchelephant.db")
    import sqlite3
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        f.write(blob)
        path = f.name
    con = sqlite3.connect(path)
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert con.execute("SELECT COUNT(*) FROM settings").fetchone()[0] > 0
    con.close()
    os.unlink(path)


def test_a_job_with_nowhere_to_write_says_so_and_is_recorded(dest):
    jid = _job(dest, dest_path="")
    out = backups.run_job(jid)
    assert out["ok"] is False and "nowhere to write" in out["error"]
    assert backups.jobs()[0]["last_ok"] == 0
    assert "nowhere to write" in backups.jobs()[0]["last_error"]


def test_retention_removes_the_oldest(dest, synced):
    jid = _job(dest, retention=2)
    for _ in range(3):
        backups.run_job(jid)
        time.sleep(1.05)          # the name carries a one-second stamp
    assert len(backups.archives(dest)) == 2


def test_retention_only_touches_its_own_job(dest, synced):
    """Two jobs writing to one folder must not delete each other's work."""
    a = _job(dest, name="Alpha", retention=1)
    b = _job(dest, name="Beta", retention=1)
    backups.run_job(a)
    time.sleep(1.05)
    backups.run_job(b)
    time.sleep(1.05)
    backups.run_job(a)
    names = [x["name"] for x in backups.archives(dest)]
    assert any("beta" in n for n in names), "Beta's archive survived Alpha's prune"
    assert sum(1 for n in names if "alpha" in n) == 1


def test_an_encrypted_archive_needs_its_passphrase(dest, synced):
    pytest.importorskip("pyzipper")
    jid = _job(dest, passphrase="open sesame")
    out = backups.run_job(jid)
    assert out["ok"], out.get("error")
    inner = backups.read_archive(dest, out["file"], "open sesame")
    with zipfile.ZipFile(io.BytesIO(inner)) as z:
        assert portable.MANIFEST in z.namelist()
    with pytest.raises((RuntimeError, ValueError)):
        backups.read_archive(dest, out["file"], "wrong")


def test_restoring_an_archive_puts_the_data_back(dest, client, synced):
    client.post("/api/pass", data={"team_id": "236"})
    out = backups.run_job(_job(dest))
    with db.tx() as c:
        c.execute("DELETE FROM passes")
    report = backups.restore(dest, out["file"])
    assert report["ok"]
    assert db.one("SELECT team_name FROM passes")["team_name"] == "Kansas City Chiefs"


def test_a_restore_takes_a_safety_copy_of_what_was_there(dest, client, synced):
    client.post("/api/pass", data={"team_id": "236"})
    out = backups.run_job(_job(dest))
    record_routes._make_pass("series", series="Quiz Show")
    report = backups.restore(dest, out["file"], replace=True)
    assert report["safety_copy"], "the state before the restore was kept"
    safety = os.path.join(dest, "before-restore", report["safety_copy"])
    assert os.path.isfile(safety)
    with zipfile.ZipFile(safety) as z:
        import json
        m = json.loads(z.read(portable.MANIFEST))
    titles = {r.get("series_title") for r in m["stores"]["passes"]}
    assert "Quiz Show" in titles, "the safety copy holds what the restore replaced"


def test_an_archive_name_cannot_walk_out_of_the_folder(dest, synced):
    backups.run_job(_job(dest))
    for bad in ("../secret.zip", "sub/dir.zip", "notazip"):
        with pytest.raises(ValueError):
            backups.read_archive(dest, bad)


def test_the_archive_list_is_newest_first(dest, synced):
    jid = _job(dest, retention=0)
    backups.run_job(jid)
    time.sleep(1.05)
    backups.run_job(jid)
    got = backups.archives(dest)
    assert len(got) == 2
    assert got[0]["at"] >= got[1]["at"]


def test_a_folder_that_is_not_there_lists_nothing_rather_than_failing():
    assert backups.archives("/no/such/folder") == []


def _seed_secrets():
    """A playlist, a guide and settings that all carry something private."""
    import json
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO playlists (name, location, headers, enabled) VALUES (?,?,?,1)",
            ("Mine", "http://bob:hunter2@iptv.example/list.m3u",
             json.dumps({"Authorization": "Bearer HEADERTOKEN99"}))).lastrowid
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url) "
                  "VALUES (?, 'k', 'One', 'http://iptv.example/live/STREAMKEY77.ts')", (pid,))
        c.execute("INSERT INTO guide_sources (kind, name, settings) VALUES ('xmltv','G',?)",
                  (json.dumps({"location": "http://g.example/x.xml?key=XMLTVKEY55",
                               "sha1": "SDSHA1VALUE33", "username": "sduser88",
                               "password": "sdpass66", "keep": "visible"}),))
    db.set_setting("plex_token", "PLEXTOKEN123")
    db.set_setting("tmdb_key", "TMDBKEY44")


SECRETS = ["hunter2", "HEADERTOKEN99", "STREAMKEY77", "XMLTVKEY55", "SDSHA1VALUE33",
           "sduser88", "sdpass66", "PLEXTOKEN123", "TMDBKEY44"]


def _archive_db(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        return z.read("sqlite/couchelephant.db")


def test_a_backup_without_secrets_carries_none_in_its_database_copy(synced):
    _seed_secrets()
    raw = _archive_db(backups.build(raw_db=True, with_secrets=False))
    for s in SECRETS:
        assert s.encode() not in raw, s
    assert b"visible" in raw                       # only secrets go
    # The live database is untouched.
    assert db.get_setting("plex_token") == "PLEXTOKEN123"
    assert "hunter2" in db.one("SELECT location FROM playlists")["location"]
    assert "STREAMKEY77" in db.one("SELECT url FROM playlist_channels")["url"]


def test_a_backup_with_secrets_keeps_them(synced):
    _seed_secrets()
    raw = _archive_db(backups.build(raw_db=True, with_secrets=True))
    assert b"PLEXTOKEN123" in raw and b"STREAMKEY77" in raw


# ---- restoring also brings the sources back from the database copy (1.5.104) ----

def _seed_sources():
    """A tuner, a playlist, a guide, and the choices made on channels."""
    _seed_secrets()
    with db.tx() as c:
        c.execute("INSERT INTO tuner_boxes (device_id, address, name, found_by, enabled) "
                  "VALUES ('ABCD1234', '192.0.2.10', 'Attic', 'typed', 1)")
        sid = c.execute("SELECT id FROM guide_sources WHERE kind = 'xmltv'").fetchone()[0]
        gid = c.execute("INSERT INTO guide_channels (source_id, ext_id, name) "
                        "VALUES (?, 'news.example', 'News')", (sid,)).lastrowid
        c.execute("INSERT INTO channels (vcn, title, guide_channel_id, guide_link_by, "
                  "hidden, prefer) VALUES ('900.1', 'News', ?, 'user', 0, 'iptv')", (gid,))
        c.execute("INSERT INTO channels (vcn, title, hidden) VALUES ('900.2', 'Shop', 1)")
        c.execute("INSERT INTO ai_providers (id, api_key) VALUES ('openai', 'AIKEY22')")


def _wipe_sources():
    with db.tx() as c:
        for t in ("tuner_boxes", "playlists", "playlist_channels", "guide_sources",
                  "guide_channels", "ai_providers"):
            c.execute(f"DELETE FROM {t}")
        c.execute("DELETE FROM channels WHERE vcn LIKE '900.%'")


def _link(vcn):
    return db.one("SELECT g.ext_id, s.name FROM channels ch "
                  "JOIN guide_channels g ON g.id = ch.guide_channel_id "
                  "JOIN guide_sources s ON s.id = g.source_id WHERE ch.vcn = ?", (vcn,))


def test_a_restore_brings_back_the_sources_and_channel_choices(dest):
    _seed_sources()
    out = backups.run_job(_job(dest, raw_db=True, with_secrets=True))
    _wipe_sources()
    # Something else took the first row number meanwhile, as on a new machine.
    with db.tx() as c:
        c.execute("INSERT INTO guide_sources (kind, name) VALUES ('xmltv', 'Newer')")
        c.execute("INSERT INTO playlists (name, location) VALUES ('Newer', 'http://n.example/a')")
    report = backups.restore(dest, out["file"])
    assert report["ok"]
    assert db.one("SELECT address FROM tuner_boxes WHERE device_id = 'ABCD1234'")
    pl = db.one("SELECT * FROM playlists WHERE name = 'Mine'")
    assert "hunter2" in pl["location"]
    assert db.one("SELECT url FROM playlist_channels WHERE playlist_id = ?",
                  (pl["id"],))["url"].endswith("STREAMKEY77.ts")
    assert db.one("SELECT 1 FROM tuner_boxes WHERE kind = 'm3u' AND address = ?",
                  (f"playlist:{pl['id']}",)), "the playlist has its tuner row"
    assert dict(_link("900.1")) == {"ext_id": "news.example", "name": "G"}
    assert db.one("SELECT prefer FROM channels WHERE vcn = '900.1'")["prefer"] == "iptv"
    assert db.one("SELECT hidden FROM channels WHERE vcn = '900.2'")["hidden"] == 1
    assert db.one("SELECT api_key FROM ai_providers WHERE id = 'openai'")["api_key"] == "AIKEY22"
    assert report["missing_links"] == []
    # What was added since stays.
    assert db.one("SELECT 1 FROM playlists WHERE name = 'Newer'")
    assert db.one("SELECT 1 FROM guide_sources WHERE name = 'Newer'")


def test_a_restore_onto_the_same_server_undoes_a_channel_change_and_adds_no_twins(dest):
    _seed_sources()
    out = backups.run_job(_job(dest, raw_db=True, with_secrets=True))
    with db.tx() as c:
        c.execute("UPDATE channels SET guide_channel_id = NULL, hidden = 1 WHERE vcn = '900.1'")
        c.execute("UPDATE playlists SET hours = 99")
    backups.restore(dest, out["file"])
    assert _link("900.1")["ext_id"] == "news.example"
    assert db.one("SELECT hidden FROM channels WHERE vcn = '900.1'")["hidden"] == 0
    assert [r["hours"] for r in db.query("SELECT hours FROM playlists")] == [24]
    for table in ("playlist_channels", "guide_channels"):
        assert db.one(f"SELECT COUNT(*) n FROM {table}")["n"] == 1, table
    assert db.one("SELECT COUNT(*) n FROM guide_sources WHERE kind = 'xmltv'")["n"] == 1
    assert db.one("SELECT COUNT(*) n FROM tuner_boxes WHERE kind = 'hdhr'")["n"] == 1


def test_a_restore_without_secrets_keeps_the_links_held_here(dest):
    _seed_sources()
    out = backups.run_job(_job(dest, raw_db=True, with_secrets=False))
    report = backups.restore(dest, out["file"])
    assert "hunter2" in db.one("SELECT location FROM playlists")["location"]
    assert "HEADERTOKEN99" in db.one("SELECT headers FROM playlists")["headers"]
    assert "STREAMKEY77" in db.one("SELECT url FROM playlist_channels")["url"]
    assert "XMLTVKEY55" in db.one("SELECT settings FROM guide_sources "
                                  "WHERE kind = 'xmltv'")["settings"]
    assert db.one("SELECT api_key FROM ai_providers")["api_key"] == "AIKEY22"
    assert report["missing_links"] == []


def test_a_restore_without_secrets_on_a_new_server_says_what_to_type_again(dest):
    _seed_sources()
    out = backups.run_job(_job(dest, raw_db=True, with_secrets=False))
    _wipe_sources()
    report = backups.restore(dest, out["file"])
    assert report["missing_links"] == ["G", "Mine"]


def test_a_restore_of_an_archive_with_no_database_copy_leaves_the_sources_alone(dest):
    _seed_sources()
    out = backups.run_job(_job(dest, raw_db=False))
    report = backups.restore(dest, out["file"])
    assert report["ok"]
    assert "hunter2" in db.one("SELECT location FROM playlists")["location"]


def test_a_damaged_database_copy_is_refused_before_anything_changes(dest, client, synced):
    client.post("/api/pass", data={"team_id": "236"})
    os.makedirs(dest, exist_ok=True)
    blob = portable.export_bytes()
    with zipfile.ZipFile(os.path.join(dest, "couchelephant-bad.zip"), "w") as z:
        with zipfile.ZipFile(io.BytesIO(blob)) as src:
            z.writestr(portable.MANIFEST, src.read(portable.MANIFEST))
        z.writestr("sqlite/couchelephant.db", b"this is not a database" * 500)
    with db.tx() as c:
        c.execute("DELETE FROM passes")
    with pytest.raises(portable.ImportError_):
        backups.restore(dest, "couchelephant-bad.zip")
    assert not db.query("SELECT 1 FROM passes")


def test_an_archive_larger_than_an_upload_may_be_still_restores(dest, monkeypatch, synced):
    """The limit is for a file somebody uploads. A big guide's own archive is
    larger, and it is already on this server."""
    out = backups.run_job(_job(dest, raw_db=True))
    monkeypatch.setattr(portable, "MAX_IMPORT", 100)
    assert backups.restore(dest, out["file"])["ok"]


def test_a_backup_without_secrets_hides_the_ai_keys_and_backup_passphrases(dest):
    with db.tx() as c:
        c.execute("INSERT INTO ai_providers (id, api_key) VALUES ('openai', 'AIKEY22')")
    _job(dest, passphrase="open sesame")
    raw = _archive_db(backups.build(raw_db=True, with_secrets=False))
    assert b"AIKEY22" not in raw
    assert b"open sesame" not in raw
    assert db.one("SELECT api_key FROM ai_providers")["api_key"] == "AIKEY22"


def test_two_playlists_with_one_name_both_come_back(dest):
    with db.tx() as c:
        for n in ("a", "b"):
            c.execute("INSERT INTO playlists (name, location) VALUES ('IPTV', ?)",
                      (f"http://iptv.example/{n}",))
    out = backups.run_job(_job(dest, raw_db=True, with_secrets=True))
    _wipe_sources()
    backups.restore(dest, out["file"])
    assert sorted(r["location"] for r in db.query("SELECT location FROM playlists")) == [
        "http://iptv.example/a", "http://iptv.example/b"]


def test_a_restore_during_a_guide_refresh_changes_nothing_and_says_so(
        dest, client, synced, monkeypatch):
    client.post("/api/pass", data={"team_id": "236"})
    out = backups.run_job(_job(dest, raw_db=True))
    with db.tx() as c:
        c.execute("DELETE FROM passes")
    monkeypatch.setattr(setupcopy, "LOCK_WAIT", 0.05)
    with guides.RUN_LOCK, pytest.raises(portable.ImportError_, match="guide refresh"):
        backups.restore(dest, out["file"])
    assert not db.query("SELECT 1 FROM passes")
