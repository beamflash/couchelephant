"""Settings, Recording, Storage: where recordings go, and the apps' address."""
import json
import os

from app import db, recorder
from app.routes import settings as settings_routes
from app.routes import tv as tv_routes


def _root(monkeypatch, tmp_path):
    base = tmp_path / "recordings"
    base.mkdir()
    monkeypatch.setattr(recorder, "REC_DIR", str(base))
    # The test runs in a container, where a folder on the container's own disk
    # is refused. These folders stand for mounted ones.
    monkeypatch.setattr(settings_routes, "_on_a_mount", lambda p: True)
    return base


def test_new_recordings_go_to_the_chosen_folder(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    new = tmp_path / "bigdisk" / "tv"
    r = client.post("/api/storage/recordings", data={"folder": str(new)}).json()
    assert r["ok"] and r["folder"] == str(new)
    assert new.is_dir()
    assert recorder.rec_root() == str(new)
    assert recorder.rec_dir("abc") == os.path.join(str(new), "abc")


def test_old_recordings_still_play_after_a_change(client, monkeypatch, tmp_path):
    base = _root(monkeypatch, tmp_path)
    (base / "oldone").mkdir()
    first = tmp_path / "first"
    client.post("/api/storage/recordings", data={"folder": str(first)})
    (first / "middle").mkdir()
    second = tmp_path / "second"
    r = client.post("/api/storage/recordings", data={"folder": str(second)}).json()
    assert r["ok"]
    assert recorder.rec_dir("oldone") == str(base / "oldone")
    assert recorder.rec_dir("middle") == str(first / "middle")
    assert recorder.rec_dir("new") == str(second / "new")
    assert str(first) in r["older"]


def test_back_to_the_standard_folder(client, monkeypatch, tmp_path):
    base = _root(monkeypatch, tmp_path)
    client.post("/api/storage/recordings", data={"folder": str(tmp_path / "x")})
    r = client.post("/api/storage/recordings", data={"folder": ""}).json()
    assert r["ok"] and r["is_default"] and r["folder"] == str(base)
    assert db.get_setting("recordings_folder") == ""
    assert str(tmp_path / "x") in json.loads(db.get_setting("recordings_old_folders"))


def test_a_relative_path_or_a_whole_disk_is_refused(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    assert not client.post("/api/storage/recordings", data={"folder": "tv"}).json()["ok"]
    assert not client.post("/api/storage/recordings", data={"folder": "/"}).json()["ok"]
    assert recorder.rec_root() == recorder.REC_DIR


def test_an_unwritable_folder_is_refused_and_nothing_changes(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    monkeypatch.setattr(settings_routes, "_writable", lambda p: "CouchElephant cannot write to that folder.")
    r = client.post("/api/storage/recordings", data={"folder": str(tmp_path / "ro")}).json()
    assert not r["ok"] and "cannot write" in r["error"]
    assert recorder.rec_root() == recorder.REC_DIR


def test_in_docker_a_folder_off_the_mounts_is_refused(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    monkeypatch.setattr(settings_routes, "_on_a_mount", lambda p: False)
    r = client.post("/api/storage/recordings", data={"folder": str(tmp_path / "inside")}).json()
    assert not r["ok"] and "lost" in r["error"]


def test_storage_says_how_much_room_is_left(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    r = client.get("/api/storage").json()
    assert r["ok"] and r["free"] > 0 and r["total"] >= r["free"]
    monkeypatch.setattr(settings_routes, "LOW_SPACE_BYTES", 10 ** 18)
    assert client.get("/api/storage").json()["low"] is True


def test_browse_lists_folders_and_the_way_up(client, monkeypatch, tmp_path):
    base = _root(monkeypatch, tmp_path)
    (base / "b").mkdir()
    (base / "a").mkdir()
    (base / ".hidden").mkdir()
    (base / "file.ts").write_text("x")
    r = client.get("/api/storage/browse", params={"path": str(base)}).json()
    assert r["folders"] == [str(base / "a"), str(base / "b")]
    assert r["up"] == str(tmp_path)


def test_the_leftover_sweep_looks_in_old_folders_too(client, monkeypatch, tmp_path):
    """A stray recording folder left in an old folder is still cleaned up, and
    a folder of the owner's own in the new one is never touched."""
    from app.plexrec import tidy
    base = _root(monkeypatch, tmp_path)
    stray = base / ("0" * 32)
    stray.mkdir()
    new = tmp_path / "new"
    client.post("/api/storage/recordings", data={"folder": str(new)})
    (new / "Holiday photos").mkdir()
    tidy.orphans(0)
    assert not stray.exists()
    assert (new / "Holiday photos").is_dir()


def test_split_address():
    s = tv_routes._split_address
    assert s("192.168.1.20") == ("192.168.1.20", None)
    assert s("192.168.1.20:9000") == ("192.168.1.20", 9000)
    assert s("http://tv.local:8710/x") == ("tv.local", 8710)
    assert s("fe80::1") == ("fe80::1", None)
    assert s("[fe80::1]:8710") == ("[fe80::1]", 8710)


def test_a_saved_address_goes_into_the_app_address(client):
    from types import SimpleNamespace
    r = client.post("/settings/app-address", data={"address": "10.9.8.7:9000"}).json()
    assert r["ok"]
    assert db.get_setting("app_address") == "10.9.8.7:9000"
    # Reached by a name that is not on the home network, so the saved one is used.
    req = SimpleNamespace(url=SimpleNamespace(hostname="localhost", scheme="http", port=8710))
    assert tv_routes.lan_url(req) == "http://10.9.8.7:9000"
    assert not client.post("/settings/app-address", data={"address": "a b"}).json()["ok"]


# ---------- the storage bar and the biggest recordings ----------

import shutil
from collections import namedtuple

from app import auth

_Usage = namedtuple("usage", "total used free")


def _disk(monkeypatch, total, free):
    monkeypatch.setattr(shutil, "disk_usage", lambda p: _Usage(total, total - free, free))


def test_tv_storage_hidden_by_default(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    _disk(monkeypatch, 100, 25)
    r = client.get("/api/tv/storage")
    assert r.status_code == 200 and r.json()["show"] is False


def test_tv_storage_shows_percent_when_on(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    client.post("/settings/recorder", data={"storage_bar": "1"})
    _disk(monkeypatch, 100, 25)
    j = client.get("/api/tv/storage").json()
    assert j == {"show": True, "used_percent": 75, "free": 25, "total": 100, "low": True}
    _disk(monkeypatch, 1000 * 1024 ** 3, 333 * 1024 ** 3)
    j = client.get("/api/tv/storage").json()
    assert j["used_percent"] == 67 and j["low"] is False


def test_tv_storage_zero_total_is_hidden(client, monkeypatch, tmp_path):
    _root(monkeypatch, tmp_path)
    client.post("/settings/recorder", data={"storage_bar": "1"})
    _disk(monkeypatch, 0, 0)
    r = client.get("/api/tv/storage")
    assert r.status_code == 200 and r.json()["show"] is False


def test_tv_storage_missing_folder_is_hidden(client, monkeypatch, tmp_path):
    base = _root(monkeypatch, tmp_path)
    client.post("/settings/recorder", data={"storage_bar": "1"})
    base.rmdir()
    r = client.get("/api/tv/storage")
    assert r.status_code == 200 and r.json()["show"] is False


def test_storage_bar_save_is_partial(client):
    client.post("/settings/recorder", data={"storage_bar": "1"})
    assert db.get_setting("storage_bar") == "1"
    client.post("/settings/recorder", data={"recorder_keep_days": "3"})
    assert db.get_setting("storage_bar") == "1"
    client.post("/settings/recorder", data={"storage_bar": "0"})
    assert db.get_setting("storage_bar") == "0"


def _row(uid, state, size, title="T", kind="recording"):
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid, kind, state, title, show_title, begins_at, bytes) "
                  "VALUES (?, ?, ?, ?, 'Show', 1000, ?)", (uid, kind, state, title, size))


def test_biggest_orders_by_size_and_skips_recording(client):
    _row("a", "finished", 100, "Small")
    _row("b", "finished", 900, "Large")
    _row("c", "recording", 5000, "Busy")
    items = client.get("/api/storage/biggest").json()["items"]
    assert [i["subtitle"] for i in items] == ["Large", "Small"]
    assert items[0]["title"] == "Show"
    assert [i["bytes"] for i in items] == [900, 100]
    assert set(items[0]) == {"id", "title", "subtitle", "bytes", "begins_at", "delete_confirm"}


def test_biggest_is_at_most_twenty(client):
    for n in range(25):
        _row(f"r{n}", "finished", n + 1)
    items = client.get("/api/storage/biggest").json()["items"]
    assert len(items) == 20 and items[0]["bytes"] == 25


def test_biggest_is_admin_only(client):
    db.set_setting("auth_mode", "local")
    auth.create_user("owner", "a-good-password")
    kid = auth.create_user("kid", "a-good-password", role="user")
    client.cookies.set(auth.SESSION_COOKIE, auth.create_session(kid))
    assert client.get("/api/storage/biggest").status_code == 403
    assert client.get("/api/tv/storage").status_code == 200


def test_biggest_lists_only_files_on_our_own_disk(client):
    """One handed to Plex has its file in Plex's library, and one Plex
    recorded is Plex's: deleting either frees nothing the bar measures."""
    _row("ours", "finished", 100, "Ours")
    _row("moving", "moving", 200, "Moving")
    _row("handed", "in_plex", 9000, "Handed over")
    _row("plexs", "finished", 8000, "Plex made it")
    with db.tx() as c:
        c.execute("UPDATE recordings SET recorded_by = 'plex' WHERE uid = 'plexs'")
    items = client.get("/api/storage/biggest").json()["items"]
    assert [i["subtitle"] for i in items] == ["Moving", "Ours"]


def test_biggest_asks_with_the_recordings_tabs_words(client):
    _row("a", "finished", 100, "The Pilot")
    item = client.get("/api/storage/biggest").json()["items"][0]
    listed = [r for r in client.get("/api/tv/recordings").json()["recorded"]
              if r["id"] == item["id"]][0]
    assert item["delete_confirm"] == listed["delete_confirm"] == "Deletes The Pilot for good."
