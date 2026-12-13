"""Deleting a Plex recording: the setting, Plex's own delete, and Plex deleting first."""
import os
import time

import pytest

from app import db, handover, recorder
from app.plex import Plex, PlexError
from app.plexrec import rows
from tests import fake_plex
from tests.test_plexrec_rows import LIB, _item, _ready, _rows, _scan
from tests.test_tv_api import _pair


def _plex(**kw):
    return Plex(db.get_setting("plex_url"), db.get_setting("plex_token"))


def _make(mode1, **item):
    """One scanned Plex row whose file is really in the fake library."""
    _ready(mode1)
    it = _item(1, 1000, **item)
    path = it["Media"][0]["Part"][0]["file"]
    local = os.path.join(LIB(), "tv", *path.split("/tv/", 1)[1].split("/"))
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local, "wb") as f:
        f.write(b"\x47" * 188)
    it["_local"] = local
    _scan()
    (r,) = _rows()
    return r, local


def _gone(r):
    return db.one("SELECT 1 FROM recordings WHERE id = ?", (r["id"],)) is None


def _hidden():
    return [x["key"] for x in db.query("SELECT key FROM plex_hidden")]


def test_delete_with_the_setting_on_deletes_in_plex_then_here(mode1):
    r, local = _make(mode1)
    rows.delete(recorder.get(r["id"]))
    assert fake_plex.STATE.item_deleted == ["1"]
    assert _gone(r) and not os.path.exists(local)


def test_delete_with_it_off_keeps_plex_and_hides_the_row(mode1):
    db.set_setting("plexrec_delete_in_plex", "0")
    r, local = _make(mode1)
    rows.delete(recorder.get(r["id"]))
    assert fake_plex.STATE.item_deleted == []
    assert os.path.exists(local) and _gone(r)
    assert _hidden() == ["item:1"]
    assert _scan() == 0 and _rows() == []


def test_delete_in_plex_too_button_deletes_in_plex(mode1, client):
    db.set_setting("plexrec_delete_in_plex", "0")
    r, local = _make(mode1)
    got = client.post(f"/api/tv/recordings/{r['id']}/delete", data={"in_plex": "1"}).json()
    assert got["ok"]
    assert fake_plex.STATE.item_deleted == ["1"]
    assert _gone(r) and not os.path.exists(local)


def test_the_form_can_keep_it_in_plex_with_the_setting_on(mode1, client):
    r, local = _make(mode1)
    assert client.post(f"/api/tv/recordings/{r['id']}/delete", data={"in_plex": "0"}).json()["ok"]
    assert fake_plex.STATE.item_deleted == [] and os.path.exists(local) and _gone(r)


def test_plex_not_answering_deletes_nothing(mode1, client, monkeypatch):
    r, local = _make(mode1)

    def down(self, key):
        raise PlexError("Plex is down", 503)
    monkeypatch.setattr(Plex, "delete_item", down)
    got = client.post(f"/api/tv/recordings/{r['id']}/delete")
    assert got.status_code == 409
    assert "Plex did not answer, so nothing was deleted" in got.json()["error"]
    assert not _gone(r) and os.path.exists(local) and _hidden() == []


@pytest.mark.parametrize("status", [400, 403])
def test_plex_400_or_403_refusal_deletes_nothing_and_says_why(mode1, client, monkeypatch, status):
    r, local = _make(mode1)

    def refused(self, key):
        raise PlexError(f"delete of item {key} -> HTTP {status}", status)
    monkeypatch.setattr(Plex, "delete_item", refused)
    got = client.post(f"/api/tv/recordings/{r['id']}/delete")
    assert got.status_code == 409
    err = got.json()["error"]
    assert f"Plex refused to delete it (HTTP {status})" in err
    assert "Allow media deletion" in err
    assert "Plex did not answer" not in err
    assert not _gone(r) and os.path.exists(local) and _hidden() == []


def test_delete_never_writes_in_a_plex_folder(mode1, plex_folder_guard):
    db.set_setting("plexrec_delete_in_plex", "0")
    r, local = _make(mode1)
    with plex_folder_guard(os.path.join(LIB(), "tv")):
        rows.delete(recorder.get(r["id"]))
    assert os.path.exists(local)


def test_handover_delete_still_refuses_a_plex_row(mode1):
    r, _ = _make(mode1)
    with pytest.raises(handover.HandoverError):
        handover.delete(recorder.get(r["id"]))


def _check(now=None) -> int:
    with _plex() as p:
        return rows.check_gone(p, now or int(time.time()))


def test_deleted_in_plex_removes_the_row(mode1):
    r, _ = _make(mode1)
    assert _check() == 0 and not _gone(r)
    fake_plex.STATE.items.pop("1")
    assert _check() == 0, "asked about once an hour"
    assert _check(int(time.time()) + 3601) == 1
    assert _gone(r)


def test_deleted_in_plex_while_watched_waits_and_says_so(mode1, client):
    r, _ = _make(mode1)
    now = int(time.time())
    recorder._set(r["id"], watched_at=now - 5)
    fake_plex.STATE.items.pop("1")
    _check(now)
    got = recorder.get(r["id"])
    assert got and got["plex_gone"] == "deleted"
    (shown,) = [x for x in client.get("/api/tv/recordings").json()["recorded"]
                if x["id"] == r["id"]]
    assert shown["end_note"] == "This recording was deleted in Plex."
    recorder._set(r["id"], watched_at=now - 600)
    _check(now + 600)
    assert _gone(r)


def test_a_missing_library_folder_is_not_a_delete(mode1):
    r, local = _make(mode1)
    fake_plex.STATE.items.pop("1")
    os.rename(os.path.join(LIB(), "tv"), os.path.join(LIB(), "tv-away"))
    try:
        assert _check() == 0 and not _gone(r)
    finally:
        os.rename(os.path.join(LIB(), "tv-away"), os.path.join(LIB(), "tv"))


def test_a_television_without_delete_is_refused(mode1, client):
    r, local = _make(mode1)
    tv = _pair(client)
    got = client.post(f"/api/tv/recordings/{r['id']}/delete", headers=tv)
    assert got.status_code == 403
    assert not _gone(r) and fake_plex.STATE.item_deleted == []


def _listed(client, r):
    (x,) = [x for x in client.get("/api/tv/recordings").json()["recorded"] if x["id"] == r["id"]]
    return x


def test_the_confirm_sentences(mode1, client):
    r, _ = _make(mode1)
    x = _listed(client, r)
    assert (x["delete_confirm"], x["delete_in_plex_too"]) == (
        "Deletes it from CouchElephant and from Plex.", None)
    db.set_setting("plexrec_delete_in_plex", "0")
    x = _listed(client, r)
    assert (x["delete_confirm"], x["delete_in_plex_too"]) == (
        "Removes it from CouchElephant. Plex still has it.", "Delete in Plex too")


def _recording_now(key="77", grab="g77"):
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO recordings (uid, kind, state, recorded_by, source, "
                  "plex_rating_key, plex_grab_id, title, begins_at, ends_at, created_at, "
                  "updated_at) VALUES ('ip1', 'recording', 'recording', 'plex', 'plex', ?, ?, "
                  "'Live Game', ?, ?, ?, ?)", (key, grab, now - 60, now + 600, now, now))
    fake_plex.STATE.items[key] = {"ratingKey": key, "type": "episode", "title": "Live Game"}
    return db.one("SELECT * FROM recordings WHERE uid = 'ip1'")


def test_deleting_while_plex_records_follows_the_setting(mode1, client):
    r = _recording_now()
    x = _listed_any(client, r)
    assert (x["delete_confirm"], x["delete_in_plex_too"]) == (
        "Stops and deletes it in Plex too.", None)
    rows.delete(recorder.get(r["id"]))
    assert fake_plex.STATE.item_deleted == ["77"] and _gone(r)


def test_deleting_while_plex_records_with_it_off_hides_the_grab(mode1, client):
    db.set_setting("plexrec_delete_in_plex", "0")
    r = _recording_now()
    assert _listed_any(client, r)["delete_confirm"] == (
        "Removes it from CouchElephant. Plex is still recording it.")
    rows.delete(recorder.get(r["id"]))
    assert fake_plex.STATE.item_deleted == [] and _gone(r)
    assert "grab:g77" in _hidden()


def _listed_any(client, r):
    for key in ("recorded", "recording", "scheduled", "upcoming"):
        for x in client.get("/api/tv/recordings").json().get(key, []):
            if x["id"] == r["id"]:
                return x
    raise AssertionError("not listed")
