"""The Schedules Direct source against the fake server. Never the real one."""
import json
import logging
import os
import time

import pytest

from app import db, guides
from app.guides import sd, sd_client
from app.guides.sd import SdSource
from tests import fake_sd


@pytest.fixture
def srv(monkeypatch):
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    base, stop, state = fake_sd.start()
    monkeypatch.setattr(sd, "SD_BASE", base)
    sd_client.reset()
    for k in ("sd_backoff_until", "sd_stop_for", "sd_images_until", "sd_backoff_for"):
        db.set_setting(k, "")
    try:
        yield state
    finally:
        stop()
        sd_client.reset()


def _source(state, lineups=("USA-KS12345-X",), account=True):
    if account:
        state.lineups[:] = list(lineups)
    settings = {"username": "someone", "sha1": sd_client.sha1_of("hunter22pw"),
                "lineups": list(lineups), "adds": []}
    with db.tx() as c:
        sid = c.execute("INSERT INTO guide_sources (kind, name, settings) VALUES "
                        "('sd', 'Schedules Direct', ?)", (json.dumps(settings),)).lastrowid
    return sid


def _tuner(vcn="5.1"):
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO channels (vcn, title) VALUES (?, 'Local')", (vcn,))


def _row(sid):
    return db.one("SELECT * FROM guide_sources WHERE id = ?", (sid,))


def _run(sid):
    return SdSource().run(_row(sid))


def _later(sid, seconds=7200):
    db.set_setting("sd_last_attempt", time.time() - seconds)
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET last_ok_at = ? WHERE id = ?",
                  (int(time.time()) - seconds, sid))


def _posts(state, path):
    return [r for r in state.requests if r["path"] == path and r["method"] == "POST"]


def test_a_first_run_fills_channels_programs_airings(srv):
    sid = _source(srv)
    _tuner()
    ok, detail = _run(sid)
    assert ok, detail
    g = db.one("SELECT * FROM guide_channels WHERE source_id = ?", (sid,))
    assert g["ext_id"] == fake_sd.STATION and g["number_hint"] == "5.1"
    assert g["lineup_id"] == "USA-KS12345-X" and g["name"] == "KCTV"
    ch = db.one("SELECT guide_channel_id FROM channels WHERE vcn = '5.1'")
    assert ch["guide_channel_id"] == g["id"]
    p = db.one("SELECT * FROM programs WHERE guid = ?", ("sd:" + fake_sd.PROGRAM_ID,))
    assert p["title"] == "Tonight" and p["grandparent_title"] == "Evening News"
    assert p["source_id"] == sid
    assert db.one("SELECT COUNT(*) n FROM airings WHERE channel_vcn = '5.1'")["n"] >= 14


def test_a_second_run_inside_an_hour_is_refused(srv):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    _later(sid, 60)
    n = len(srv.requests)
    assert _run(sid) == (False, "Schedules Direct was read less than an hour ago.")
    assert len(srv.requests) == n, "a refusal makes no request"
    # a manual refresh goes through the same door
    ok, detail = guides.refresh(sid)
    assert (ok, detail) == (False, "Schedules Direct was read less than an hour ago.")


def test_md5_unchanged_skips_the_schedule_fetch(srv):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    assert len(_posts(srv, "/schedules")) == 1
    _later(sid)
    assert _run(sid)[0]
    assert len(_posts(srv, "/schedules")) == 1
    assert len(_posts(srv, "/schedules/md5")) == 2


def test_only_changed_station_days_are_fetched(srv, monkeypatch):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    changed = fake_sd.days_from_today()[3]
    real = fake_sd.md5_22
    monkeypatch.setattr(fake_sd, "md5_22",
                        lambda t: real(t + "x") if t == changed else real(t))
    _later(sid)
    assert _run(sid)[0]
    last = _posts(srv, "/schedules")[-1]["body"]
    assert last == [{"stationID": fake_sd.STATION, "date": [changed]}]


def test_images_are_downloaded_at_once_and_the_file_is_cached(srv):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    row = db.one("SELECT * FROM sd_images WHERE program_key = ?", (fake_sd.PROGRAM_ID,))
    assert row and os.path.isfile(row["path"])
    assert open(row["path"], "rb").read() == fake_sd.PNG
    assert "http" not in row["path"]
    n = sum(1 for r in srv.requests if r["path"].startswith("/image/"))
    _later(sid)
    assert _run(sid)[0]
    assert sum(1 for r in srv.requests if r["path"].startswith("/image/")) == n


def test_a_4001_stops_the_source_with_a_notice(srv):
    sid = _source(srv)
    _tuner()
    srv.fail(4001, on="/lineups")
    ok, detail = _run(sid)
    assert not ok
    assert _row(sid)["enabled"] == 0
    n = db.one("SELECT * FROM notices WHERE code = 'sd_stopped_4001'")
    assert n and n["resolved_at"] is None
    assert "hunter22pw" not in detail


def test_a_3000_retries_in_30_minutes(srv):
    sid = _source(srv)
    _tuner()
    srv.fail(3000, on="/lineups")
    now = int(time.time())
    ok, _ = guides.refresh(sid)
    assert not ok
    row = _row(sid)
    assert row["enabled"] == 1
    assert 1700 <= row["next_run_at"] - now <= 1900


def test_lineup_add_limit_6_per_24h(srv):
    sid = _source(srv, lineups=())
    assert sd.lineup_slots(_row(sid)) == {"used": 0, "max": 4, "adds_left_today": 6}
    for i in range(6):
        lid = f"USA-KS1000{i}-X"
        sd.add_lineup(sid, lid)
        sd.remove_lineup(sid, lid)
    puts = [r for r in srv.requests if r["method"] == "PUT"]
    assert len(puts) == 6
    with pytest.raises(sd_client.SdError) as e:
        sd.add_lineup(sid, "USA-KS10009-X")
    assert e.value.code == 4100
    assert len([r for r in srv.requests if r["method"] == "PUT"]) == 6
    assert sd.lineup_slots(_row(sid))["adds_left_today"] == 0


def test_the_fifth_lineup_is_refused_here(srv):
    sid = _source(srv, lineups=())
    for i in range(4):
        sd.add_lineup(sid, f"USA-KS1000{i}-X")
    assert sd.lineup_slots(_row(sid))["used"] == 4
    with pytest.raises(sd_client.SdError) as e:
        sd.add_lineup(sid, "USA-KS10009-X")
    assert e.value.code == 4101


def test_station_and_program_ids_are_not_in_the_log(srv, caplog):
    sid = _source(srv)
    _tuner()
    caplog.set_level(logging.DEBUG)
    assert _run(sid)[0]
    srv.fail(4001, on="/lineups")
    _later(sid)
    _run(sid)
    text = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (fake_sd.STATION, fake_sd.PROGRAM_ID, "SH000000010000",
                   "hunter22pw", "someone", sd_client.sha1_of("hunter22pw")):
        assert secret not in text


def test_sd_airing_ids_are_source_neutral(srv):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    a = db.one("SELECT * FROM airings WHERE program_guid = ? ORDER BY begins_at",
               ("sd:" + fake_sd.PROGRAM_ID,))
    assert a["id"] == f"{a['program_guid']}#5.1@{a['begins_at']}"
    assert fake_sd.STATION not in a["id"] and str(sid) not in a["id"].split("#")[0]


def test_a_bad_program_is_skipped_not_fatal(srv, monkeypatch):
    sid = _source(srv)
    _tuner()
    real = fake_sd._day_programs

    def day(d):
        return real(d) + [fake_sd._program("XX00000000", 0)]
    monkeypatch.setattr(fake_sd, "_day_programs", day)
    assert _run(sid)[0]
    assert db.one("SELECT 1 FROM programs WHERE guid = 'sd:XX00000000'") is None


def test_an_unlinked_station_costs_no_schedule(srv):
    sid = _source(srv)
    assert _run(sid)[0]
    assert not _posts(srv, "/schedules/md5")
    assert db.one("SELECT COUNT(*) n FROM guide_channels WHERE source_id = ?", (sid,))["n"] == 1


# ----- Fix round 1

def _sid_dir(sid):
    from app import purge
    return purge.pictures_dir(sid)


def test_a_picture_shows_through_the_local_route(srv, client):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    p = db.one("SELECT thumb FROM programs WHERE guid = ?", ("sd:" + fake_sd.PROGRAM_ID,))
    assert p["thumb"] and not p["thumb"].startswith("http")
    row = db.one("SELECT path FROM sd_images WHERE program_key = ?", (fake_sd.PROGRAM_ID,))
    assert os.path.dirname(row["path"]) == str(_sid_dir(sid))
    r = client.get(p["thumb"])
    assert r.status_code == 200 and r.content == fake_sd.PNG
    assert r.headers["content-type"] == "image/png"
    assert client.get("/api/tv/art/sd/NOPE").status_code == 404
    assert client.get("/api/tv/art/sd/..%2f..%2fetc").status_code in (400, 404)


def test_removing_the_source_wipes_everything_of_it(srv, client, no_plex):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    srv.fail(3000, on="/schedules/md5")
    _later(sid)
    _run(sid)
    assert db.get_setting("sd_backoff_until")
    from app import purge
    purge.purge(_row(sid))
    # The two counters stay, and the wait SD's 3000 started is still running.
    left = {r["key"] for r in db.query(
        "SELECT key FROM settings WHERE key LIKE 'sd\\_%' ESCAPE '\\'")}
    assert {k for k in left if not k.startswith("sd_backoff_")} <= {
        "sd_token_requests_day", "sd_last_attempt"}
    assert "sd_backoff_until" in left
    for t in ("sd_days", "sd_programs", "sd_images"):
        assert db.one(f"SELECT COUNT(*) n FROM {t}")["n"] == 0
    assert not _sid_dir(sid).exists()
    assert _row(sid) is None
    assert not sd_client._tokens


def test_removing_still_works_when_sd_is_switched_off(srv, no_plex, monkeypatch):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    monkeypatch.setattr(sd, "SD_ENABLED", False)
    monkeypatch.delitem(guides.KINDS, "sd")
    from app import purge
    purge.purge(_row(sid))
    assert db.one("SELECT COUNT(*) n FROM sd_images")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM programs WHERE guid LIKE 'sd:%'")["n"] == 0
    assert {r["key"] for r in db.query(
        "SELECT key FROM settings WHERE key LIKE 'sd\\_%' ESCAPE '\\'")} <= {
        "sd_token_requests_day", "sd_last_attempt"}


def test_the_remove_preview_counts_lineups_and_pictures(srv, client, no_plex):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    r = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert r["lineups"] == 1 and r["pictures"] == 2
    assert "1 lineup" in r["text"] and "2 pictures" in r["text"]


def test_only_one_sd_source_per_house(srv, client, no_plex):
    _source(srv)
    r = client.post("/api/guide-sources", data={"kind": "sd", "name": "again"})
    assert r.status_code == 400
    assert r.json()["error"] == ("Schedules Direct is already set up. "
                                 "Change its lineups instead.")


def test_a_failed_run_then_refresh_now_is_refused_without_a_call(srv):
    sid = _source(srv)
    _tuner()
    srv.fail(9999, on="/lineups")
    ok, _ = guides.refresh(sid)
    assert not ok and _row(sid)["last_ok_at"] is None
    srv.clear()
    n = len(srv.requests)
    assert guides.refresh(sid) == (False, REFUSED_TEXT)
    assert len(srv.requests) == n


REFUSED_TEXT = "Schedules Direct was read less than an hour ago."


def test_pictures_cut_off_by_the_cap_come_on_later_runs(srv, monkeypatch):
    sid = _source(srv)
    _tuner()
    monkeypatch.setattr(sd, "IMAGE_RUN_MAX", 1)
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM sd_images")["n"] == 1
    _later(sid)
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM sd_images")["n"] == 2
    n = sum(1 for r in srv.requests if r["path"].startswith("/image/"))
    _later(sid)
    assert _run(sid)[0]
    assert sum(1 for r in srv.requests if r["path"].startswith("/image/")) == n


def test_pictures_stopped_by_the_daily_limit_come_back(srv):
    sid = _source(srv)
    _tuner()
    srv.fail(5002, on="/image")
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM sd_images")["n"] == 0
    srv.clear()
    db.set_setting("sd_images_until", "")
    _later(sid)
    assert _run(sid)[0]
    assert db.one("SELECT COUNT(*) n FROM sd_images")["n"] == 2


def test_a_dropped_station_keeps_a_hand_set_link_on_a_stale_row(srv):
    # Same as XMLTV: an automatic link to a dropped station is cleared and its
    # row goes, but the person's own link stays, on a row marked stale.
    sid = _source(srv)
    _tuner()
    _tuner("7.1")
    _tuner("8.1")
    with db.tx() as c:
        gid = c.execute("INSERT INTO guide_channels (source_id, ext_id, name, lineup_id) "
                        "VALUES (?, '99999', 'Old', 'USA-KS00000-X')", (sid,)).lastrowid
        auto = c.execute("INSERT INTO guide_channels (source_id, ext_id, name, lineup_id) "
                         "VALUES (?, '88888', 'Gone', 'USA-KS00000-X')", (sid,)).lastrowid
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'user' "
                  "WHERE vcn = '7.1'", (gid,))
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'name' "
                  "WHERE vcn = '8.1'", (auto,))
    assert _run(sid)[0]
    assert db.one("SELECT stale FROM guide_channels WHERE id = ?", (gid,))["stale"] == 1
    ch = db.one("SELECT guide_channel_id g, guide_link_by b FROM channels WHERE vcn = '7.1'")
    assert (ch["g"], ch["b"]) == (gid, "user")
    assert db.one("SELECT 1 FROM guide_channels WHERE id = ?", (auto,)) is None
    ch = db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '8.1'")
    assert ch["g"] != auto


def test_a_station_back_in_the_lineup_is_live_again(srv):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    with db.tx() as c:
        c.execute("UPDATE guide_channels SET stale = 1 WHERE source_id = ?", (sid,))
    _later(sid)
    assert _run(sid)[0]
    assert db.one("SELECT stale FROM guide_channels WHERE source_id = ?", (sid,))["stale"] == 0


def test_one_bad_lineup_map_skips_that_lineup_only(srv):
    sid = _source(srv, lineups=("USA-KS12345-X", "USA-KS55555-X"))
    _tuner()
    srv.fail(2101, on="/lineups/USA-KS55555-X")
    ok, detail = _run(sid)
    assert ok, detail
    assert db.one("SELECT COUNT(*) n FROM guide_channels WHERE source_id = ?", (sid,))["n"] == 1


def test_the_username_is_masked_in_sd_messages():
    c = sd_client.SdClient("someone", sd_client.sha1_of("x"), "http://127.0.0.1:9")
    assert "someone" not in c._mask("Account someone is locked")


# ----- the apps show SD pictures too

def test_the_program_payload_carries_the_sd_art_path(srv, client, no_plex):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    a = db.one("SELECT id FROM airings WHERE program_guid = ? ORDER BY begins_at",
               ("sd:" + fake_sd.PROGRAM_ID,))
    got = client.get("/api/tv/program", params={"airing_id": a["id"]}).json()
    assert got["program"]["art"] == f"http://testserver/api/tv/art/sd/{fake_sd.PROGRAM_ID}"
    assert client.get(got["program"]["art"].replace("http://testserver", "")).content == fake_sd.PNG


def test_only_our_own_picture_paths_pass_besides_https():
    from app import recart
    base = "http://testserver"
    assert recart.shown(base, None, "/api/tv/art/sd/EP000000010001") == \
        base + "/api/tv/art/sd/EP000000010001"
    assert recart.shown(base, "https://img.example/a.jpg") == "https://img.example/a.jpg"
    for bad in ("http://img.example/a.jpg", "/api/tv/art/sd/../../x", "/other/path",
                "//evil.example/api/tv/art/sd/X", "/api/tv/art/sd/a b"):
        assert recart.shown(base, bad) == ""
    assert recart.best("/api/tv/art/sd/EP000000010001") == "", "fetch paths stay https only"


@pytest.mark.parametrize("payload,expected_due", [
    ({"code": 6001, "response": "PROGRAMID_QUEUED", "message": "Queued."}, 1),
    ({"code": 6000, "response": "INVALID_PROGRAMID", "message": "Unknown."}, 0),
    ([{"code": 6001, "response": "PROGRAMID_QUEUED"}], 1),
])
def test_pictures_handles_sd_data_error_shapes(srv, monkeypatch, payload, expected_due):
    sid = _source(srv)
    _tuner()
    assert _run(sid)[0]
    pid = fake_sd.PROGRAM_ID
    with db.tx() as c:
        c.execute("UPDATE sd_programs SET picture_due = 1 WHERE program_id = ?", (pid,))

    class FakeClient:
        def program_images(self, ids):
            return [{"programID": pid, "data": payload}]

        def image(self, uri):
            raise AssertionError("image() should not be called for error payload")

    got = sd._pictures(FakeClient(), sid, int(time.time()))
    assert got == 0
    row = db.one("SELECT picture_due FROM sd_programs WHERE program_id = ?", (pid,))
    assert row["picture_due"] == expected_due


def test_a_dropped_station_kept_for_a_link_is_not_asked_for(srv):
    """A hand-set link keeps a dropped station's row, but Schedules Direct is
    not asked for its schedule: it is in no lineup, and asking could fail the
    whole refresh (review of 1.5.100)."""
    sid = _source(srv)
    _tuner()
    _tuner("7.1")
    with db.tx() as c:
        gid = c.execute("INSERT INTO guide_channels (source_id, ext_id, name, lineup_id, stale) "
                        "VALUES (?, '99999', 'Old', 'USA-KS00000-X', 1)", (sid,)).lastrowid
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'user' "
                  "WHERE vcn = '7.1'", (gid,))
    assert _run(sid)[0]
    asked = [str(r["body"]) for r in srv.requests if r["path"].startswith("/schedules")]
    assert asked, "the live stations were asked for"
    assert not any("99999" in b for b in asked), asked
