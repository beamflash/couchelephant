"""Removing a guide source: real counts, a full purge, and what must stay."""
import json
import time

from app import db, guides, paths, purge, recorder
from app.guides import Source, keys
from tests.test_recorder import _airing

NOW = int(time.time())
H = 3600


class _Lineups(Source):
    """A kind with lineups, the way Schedules Direct will have."""
    kind = "lined"

    def purge_counts(self, row):
        return {"lineups": 2}


def _source(kind="xmltv", name="Guide", **settings):
    with db.tx() as c:
        return c.execute("INSERT INTO guide_sources (kind, name, settings) VALUES (?,?,?)",
                         (kind, name, json.dumps(settings))).lastrowid


def _row(sid):
    return db.one("SELECT * FROM guide_sources WHERE id = ?", (sid,))


def _air(sid, key, vcn, begins, pic=None):
    """One programme and its airing, owned by source `sid`."""
    guid = keys.make_xmltv(sid, key)
    a = _airing(f"{guid}#{vcn}@{begins}", guid, vcn, begins)
    with db.tx() as c:
        c.execute("UPDATE programs SET source_id = ?, thumb = ?, art = ? WHERE guid = ?",
                  (sid, pic, pic, guid))
    return a


def _seed(sid, n=3):
    """n airings on two days, a picture each, a guide channel linked to a tuner."""
    with db.tx() as c:
        gid = c.execute("INSERT INTO guide_channels (source_id, ext_id, name, logo_url) "
                        "VALUES (?, 'k', 'KCTV', 'http://x/logo.png')", (sid,)).lastrowid
        c.execute("INSERT OR IGNORE INTO channels (vcn, call_sign) VALUES ('5.1', 'K')")
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'user' "
                  "WHERE vcn = '5.1'", (gid,))
    for i in range(n):
        _air(sid, f"p{i}", "5.1", NOW + 2 * H + i * 30 * H, pic=f"http://x/{i}.jpg")
    return gid


def _del(client, sid, confirm="1"):
    return client.request("DELETE", f"/api/guide-sources/{sid}", data={"confirm": confirm})


def _traces(sid):
    like = keys.make_xmltv(sid, "") + "%"
    return {
        "programs": db.one("SELECT COUNT(*) FROM programs WHERE source_id = ?", (sid,))[0],
        "airings": db.one("SELECT COUNT(*) FROM airings WHERE program_guid LIKE ?", (like,))[0],
        "channels": db.one("SELECT COUNT(*) FROM guide_channels WHERE source_id = ?",
                           (sid,))[0],
        "row": db.one("SELECT COUNT(*) FROM guide_sources WHERE id = ?", (sid,))[0],
    }


def _book(sid, key, vcn, begins, state="scheduled"):
    guid = keys.make_xmltv(sid, key)
    a = db.one("SELECT a.*, p.title, p.grandparent_title, p.rating_key, p.teams FROM airings a "
               "JOIN programs p ON p.guid = a.program_guid WHERE a.program_guid = ?", (guid,))
    rec_id = recorder.book(a)
    if state != "scheduled":
        recorder._set(rec_id, state=state)
    return rec_id


def test_preview_counts_are_real(client, monkeypatch):
    monkeypatch.setitem(guides.KINDS, "lined", _Lineups)
    sid = _source("lined")
    _seed(sid, 3)
    a = _book(sid, "p0", "5.1", NOW + 2 * H)
    b = _book(sid, "p1", "5.1", NOW + 32 * H)
    recorder._set(b, state="finished", starts_at=NOW - H)
    _book(sid, "p2", "5.1", NOW + 62 * H)
    j = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert j["lineups"] == 2
    assert j["days_of_guide"] == 3
    assert j["pictures"] == 3 + 1          # three programme pictures and the logo
    assert j["cancels"] == 2
    assert j["recordings_stay"] == 1
    assert j["text"] == ("Removes 2 lineups, 3 days of guide, 4 pictures, and cancels "
                         "2 upcoming recordings. Your 1 recording stays.")
    assert recorder.get(a)


def test_zero_parts_are_left_out(client):
    sid = _source()
    j = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert j["text"] == "Removes this guide source."
    _seed(sid, 1)
    j = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert j["text"] == "Removes 1 day of guide and 2 pictures."


def test_delete_without_confirm_changes_nothing(client):
    sid = _source()
    _seed(sid)
    for kw in ({}, {"data": {"confirm": "0"}}):
        r = client.request("DELETE", f"/api/guide-sources/{sid}", **kw)
        assert r.status_code == 400
    assert _traces(sid)["row"] == 1 and _traces(sid)["airings"] == 3


def test_purge_removes_every_trace(client, tmp_path):
    sid = _source(location="http://user:pw@host/guide.xml")
    gid = _seed(sid)
    cache = paths.data_dir() / "pictures" / str(sid)
    cache.mkdir(parents=True)
    (cache / "a.jpg").write_bytes(b"x")
    r = _del(client, sid)
    assert r.status_code == 200 and r.json()["ok"]
    assert "pw@host" not in r.text
    assert _traces(sid) == {"programs": 0, "airings": 0, "channels": 0, "row": 0}
    assert not cache.exists()
    ch = db.one("SELECT guide_channel_id, guide_link_by FROM channels WHERE vcn = '5.1'")
    assert ch["guide_channel_id"] is None and ch["guide_link_by"] is None
    assert db.one("SELECT COUNT(*) FROM guide_channels WHERE id = ?", (gid,))[0] == 0
    assert db.one("SELECT 1 FROM channels WHERE vcn = '5.1'")      # the channel stays


def test_recordings_titles_and_files_stay(client):
    sid = _source()
    _seed(sid, 2)
    rec_id = _book(sid, "p0", "5.1", NOW + 2 * H)
    recorder._set(rec_id, state="finished", starts_at=NOW - H, plex_path="/lib/a.mkv")
    _del(client, sid)
    rec = recorder.get(rec_id)
    assert rec and rec["state"] == "finished"
    assert rec["title"] == "Chiefs at Broncos" and rec["plex_path"] == "/lib/a.mkv"


def test_recording_art_falls_back_to_the_title_card(client):
    sid = _source()
    _seed(sid, 1)
    rec_id = _book(sid, "p0", "5.1", NOW + 2 * H)
    recorder._set(rec_id, art="http://x/0.jpg", thumb="http://x/0.jpg",
                  state="finished", starts_at=NOW - H)
    uid = recorder.get(rec_id)["uid"]
    _del(client, sid)
    rec = recorder.get(rec_id)
    assert not rec["art"] and not rec["thumb"]
    r = client.get(f"/api/tv/art/{uid}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"


def test_a_running_recording_is_not_stopped(client):
    sid = _source()
    _seed(sid, 1)
    rec_id = _book(sid, "p0", "5.1", NOW + 2 * H)
    recorder._set(rec_id, state="recording", starts_at=NOW - 60)
    j = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert j["cancels"] == 0 and j["recordings_stay"] == 1
    _del(client, sid)
    assert recorder.get(rec_id)["state"] == "recording"


def test_a_booking_found_only_through_this_source_is_cancelled_and_one_also_in_another_source_is_not(client):
    sid, other = _source(), _source(name="Other")
    _seed(sid, 2)
    only = _book(sid, "p0", "5.1", NOW + 2 * H)
    both = _book(sid, "p1", "5.1", NOW + 32 * H)
    # The other guide carries the second broadcast too.
    _air(other, "q1", "5.1", NOW + 32 * H)
    j = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert j["cancels"] == 1
    _del(client, sid)
    assert recorder.get(only) is None
    kept = recorder.get(both)
    assert kept and kept["state"] == "scheduled"
    assert kept["airing_id"].startswith(keys.make_xmltv(other, "q1"))


def test_a_disabled_other_source_does_not_save_a_booking(client):
    sid, other = _source(), _source(name="Other")
    _seed(sid, 1)
    rec_id = _book(sid, "p0", "5.1", NOW + 2 * H)
    _air(other, "q0", "5.1", NOW + 2 * H)
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET enabled = 0 WHERE id = ?", (other,))
    _del(client, sid)
    assert recorder.get(rec_id) is None


def test_passes_stay_and_match_again_after_another_guide_covers_the_channel(client):
    sid = _source()
    _seed(sid, 1)
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, series_guid, series_title, uid) "
                  "VALUES ('series', 'g', 'Chiefs at Broncos', 'u1')")
    _del(client, sid)
    assert db.one("SELECT COUNT(*) FROM passes")[0] == 1
    other = _source(name="Other")
    _air(other, "z", "5.1", NOW + 5 * H)
    assert db.one("SELECT COUNT(*) FROM airings WHERE channel_vcn = '5.1'")[0] == 1
    assert db.one("SELECT COUNT(*) FROM passes")[0] == 1


def test_plex_cannot_be_removed_this_way(client):
    guides.ensure_plex_source()
    sid = db.one("SELECT id FROM guide_sources WHERE kind = 'plex'")["id"]
    for r in (client.get(f"/api/guide-sources/{sid}/remove-preview"),
              _del(client, sid)):
        assert r.status_code == 400
        assert r.json()["error"] == "Plex is removed in Settings, Channel sources, Plex server"
    assert _row(sid)


def test_no_location_in_the_preview_or_the_list(client):
    sid = _source(location="http://user:pw@secret.example/g.xml")
    for url in (f"/api/guide-sources/{sid}/remove-preview", "/api/guide-sources"):
        assert "secret.example" not in client.get(url).text
    assert "pw@" not in purge.preview(_row(sid))["text"]


def test_a_failed_file_delete_does_not_undo_the_purge(client, monkeypatch):
    sid = _source()
    _seed(sid, 1)
    from app.routes import art

    def boom(urls, lib_keys=()):
        raise OSError("/secret/path")
    monkeypatch.setattr(art, "forget", boom)
    r = _del(client, sid)
    assert r.status_code == 200 and _traces(sid)["row"] == 0


def _plex_air(begins, title="Chiefs at Broncos"):
    """A Plex guide airing: its program has no xmltv source."""
    a = _airing(f"plex://x#5.1@{begins}", "plex://x", "5.1", begins, title=title)
    with db.tx() as c:
        c.execute("UPDATE programs SET source_id = NULL WHERE guid = 'plex://x'")
    return a


def test_plex_house_repoints_only_the_same_show(client):
    sid = _source()
    _seed(sid, 1)
    rec_id = _book(sid, "p0", "5.1", NOW + 2 * H)
    _plex_air(NOW + 2 * H)
    _del(client, sid)
    kept = recorder.get(rec_id)
    assert kept and kept["airing_id"].startswith("plex://x")


def test_plex_house_cancels_when_the_title_differs(client):
    sid = _source()
    _seed(sid, 1)
    rec_id = _book(sid, "p0", "5.1", NOW + 2 * H)
    _plex_air(NOW + 2 * H, title="Local News")
    with db.tx() as c:
        c.execute("UPDATE programs SET grandparent_title = 'News' WHERE guid = 'plex://x'")
    j = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert j["cancels"] == 1
    _del(client, sid)
    assert recorder.get(rec_id) is None


def test_the_logos_leave_the_picture_cache_too(client):
    from app.routes import art
    sid = _source()
    _seed(sid, 1)
    art._reset()
    with art._lock:
        art._cache["pub:http://x/logo.png"] = (b"png", "image/png")
        art._bytes[0] = 3
    _del(client, sid)
    assert "pub:http://x/logo.png" not in art._cache and art._bytes[0] == 0
