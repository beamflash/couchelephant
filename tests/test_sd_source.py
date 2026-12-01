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
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET last_ok_at = ? WHERE id = ?",
                  (int(time.time()) - 60, sid))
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
