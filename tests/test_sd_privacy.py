"""Schedules Direct data stays on this server, and is gone when removed."""
import json
import time

import pytest

from app import db, dbstore, purge, reportbuild
from app.guides import sd, sd_client
from app.guides.sd import SdSource
from tests import fake_sd

PASSWORD = "hunter22pw-plain"
KEPT = {"sd_token_requests_day", "sd_last_attempt"}


@pytest.fixture
def srv(monkeypatch, no_plex):
    base, stop, state = fake_sd.start()
    monkeypatch.setattr(sd, "SD_BASE", base)
    sd_client.reset()
    for k in ("sd_backoff_until", "sd_stop_for", "sd_images_until", "sd_backoff_for",
              "sd_token_requests_day", "sd_last_attempt"):
        db.set_setting(k, "")
    try:
        yield state
    finally:
        stop()
        sd_client.reset()


def _filled(srv, client):
    """Sign in through the page's route, add the lineup, read it once."""
    srv.lineups[:] = []
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO channels (vcn, title) VALUES ('5.1', 'Local')")
    assert client.post("/api/guide-sources", data={
        "kind": "sd", "username": "someone", "password": PASSWORD}).json()["ok"]
    assert client.put("/api/sd/lineups/USA-KS12345-X").json()["ok"]
    row = db.one("SELECT * FROM guide_sources WHERE kind = 'sd'")
    ok, detail = SdSource().run(row)
    assert ok, detail
    return row["id"]


def test_sd_data_is_not_in_a_report(srv, client):
    _filled(srv, client)
    out = json.dumps(reportbuild.server_part(reportbuild.make_scrubber()))
    for secret in ("someone", sd_client.sha1_of(PASSWORD), PASSWORD, "USA-KS12345-X",
                   fake_sd.STATION, fake_sd.PROGRAM_ID, "sd_last_attempt"):
        assert secret not in out, secret
    assert '"sd": 1' in out or '"sd":1' in out


def test_sd_data_is_not_in_the_backing_store_sync(srv, client):
    _filled(srv, client)
    snap = dbstore.snapshot(include_secrets=True)
    assert not [n for n in snap if "guide" in n or "sd" in n.split("_")]
    out = json.dumps(snap)
    for secret in ("someone", sd_client.sha1_of(PASSWORD), "USA-KS12345-X",
                   fake_sd.PROGRAM_ID, "sd_last_attempt", "sd_token_requests_day"):
        assert secret not in out, secret


def test_the_sd_counters_sit_with_the_stores_that_never_travel():
    from app import reportscrub
    for k in KEPT:
        assert k in dbstore.TRANSIENT_SETTINGS
        assert k in reportscrub.NEVER_SENT_PLAIN


def _walk_for(needles, skip=()):
    """Every text column of every table, looking for these strings."""
    hits = []
    tables = [r[0] for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for t in tables:
        for row in db.query(f'SELECT * FROM "{t}"'):
            for k in row.keys():
                v = str(row[k])
                if t == "settings" and row["key"] in skip:
                    continue
                for n in needles:
                    if n in v:
                        hits.append((t, k, n))
    return hits


def test_purge_leaves_no_sd_trace_in_any_table_or_file(srv, client):
    sid = _filled(srv, client)
    pics = purge.pictures_dir(sid)
    assert pics.is_dir() and list(pics.iterdir())
    done = client.request("DELETE", f"/api/guide-sources/{sid}", data={"confirm": "1"}).json()
    assert done["ok"]
    # Only the two counters that guard the account may stay.
    left = {r["key"] for r in db.query("SELECT key FROM settings WHERE key LIKE 'sd\\_%' ESCAPE '\\'")}
    assert left <= KEPT
    for t in ("sd_days", "sd_programs", "sd_images", "guide_sources", "guide_channels"):
        assert db.one(f"SELECT COUNT(*) n FROM {t}")["n"] == 0, t
    assert db.one("SELECT COUNT(*) n FROM programs WHERE guid LIKE 'sd:%'")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM airings WHERE program_guid LIKE 'sd:%'")["n"] == 0
    assert _walk_for(["someone", sd_client.sha1_of(PASSWORD), PASSWORD, "USA-KS12345-X",
                      fake_sd.PROGRAM_ID, "/api/tv/art/sd/", "sd:"], skip=KEPT) == []
    assert not pics.exists()
    assert not sd_client._tokens


def test_a_remove_and_re_add_does_not_reset_the_guards(srv, client):
    sid = _filled(srv, client)
    stamp = db.get_setting("sd_last_attempt")
    count = db.get_setting("sd_token_requests_day")
    assert stamp and count
    assert client.request("DELETE", f"/api/guide-sources/{sid}", data={"confirm": "1"}).json()["ok"]
    assert db.get_setting("sd_last_attempt") == stamp
    assert db.get_setting("sd_token_requests_day") == count


def test_remove_preview_counts_lineups_days_and_pictures(srv, client):
    sid = _filled(srv, client)
    r = client.get(f"/api/guide-sources/{sid}/remove-preview").json()
    assert r["lineups"] == 1 and r["pictures"] == 2 and r["days_of_guide"] >= 1
    assert "1 lineup" in r["text"] and "2 pictures" in r["text"] and "day" in r["text"]
    assert "plex" not in r["text"].lower()


def test_a_running_wait_survives_remove_and_re_add(srv, client):
    sid = _filled(srv, client)
    until = str(time.time() + 3600)
    for k, v in (("sd_backoff_until", until), ("sd_backoff_code", "4009"),
                 ("sd_backoff_message", "Too many logins."), ("sd_backoff_step", "2"),
                 ("sd_stop_code", "4004")):
        db.set_setting(k, v)
    assert client.request("DELETE", f"/api/guide-sources/{sid}", data={"confirm": "1"}).json()["ok"]
    assert db.get_setting("sd_backoff_until") == until
    assert db.get_setting("sd_backoff_code") == "4009"
    assert db.get_setting("sd_backoff_step") == "2"
    # The rest still goes.
    assert not db.get_setting("sd_stop_code")


def test_a_wait_that_is_over_is_cleared_by_the_purge(srv, client):
    sid = _filled(srv, client)
    db.set_setting("sd_backoff_until", str(time.time() - 5))
    db.set_setting("sd_backoff_code", "3000")
    assert client.request("DELETE", f"/api/guide-sources/{sid}", data={"confirm": "1"}).json()["ok"]
    assert not db.get_setting("sd_backoff_until") and not db.get_setting("sd_backoff_code")
