"""The kill-switch: when SD_ENABLED is turned off, a leftover sd row in the
database makes no call, links nothing and shows nothing."""
import json
import time

import httpx
import pytest

from app import db, guides
from app.guides import sd, sd_client


@pytest.fixture
def sd_row(no_plex, monkeypatch):
    monkeypatch.setattr(sd, "SD_ENABLED", False)
    monkeypatch.delitem(guides.KINDS, "sd", raising=False)
    assert sd.SD_ENABLED is False and "sd" not in guides.KINDS

    def boom(*a, **k):
        raise AssertionError("SD was called while switched off")
    monkeypatch.setattr(sd_client.SdClient, "_http", boom)
    monkeypatch.setattr(httpx.Client, "request", boom)
    monkeypatch.setattr(httpx.Client, "send", boom)
    now = int(time.time())
    with db.tx() as c:
        for t in ("airings", "programs", "channels", "guide_channels", "guide_sources"):
            c.execute(f"DELETE FROM {t}")
        sid = c.execute("INSERT INTO guide_sources (kind, name, settings, enabled) VALUES "
                        "('sd', 'Schedules Direct', ?, 1)",
                        (json.dumps({"username": "u", "sha1": "x"}),)).lastrowid
        gid = c.execute("INSERT INTO guide_channels (source_id, ext_id, name, callsign, "
                        "number_hint) VALUES (?, 'st1', 'Local', 'KCTV', '5.1')",
                        (sid,)).lastrowid
        c.execute("INSERT INTO channels (vcn, title, call_sign) VALUES ('5.1', 'Local', 'KCTV')")
        c.execute("INSERT INTO programs (guid, title, source_id) VALUES ('sd:P1', 'Show', ?)",
                  (sid,))
        c.execute("INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) "
                  "VALUES ('sd-a1', 'sd:P1', '5.1', ?, ?)", (now + 600, now + 4200))
    return sid, gid


def test_run_due_and_refresh_make_no_call(sd_row):
    sid, _ = sd_row
    assert guides.run_due() == []
    assert guides.refresh(sid)[0] is False
    assert guides.refresh_all() == []


def test_linking_ignores_the_off_source(sd_row):
    from app.guides import linking
    linking.link_all()
    assert db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '5.1'")["g"] is None


def test_the_guide_shows_nothing_from_it(sd_row):
    n = db.one("SELECT COUNT(*) n FROM airings a JOIN programs p ON p.guid = a.program_guid "
               "WHERE " + guides.HIDDEN_OFF)["n"]
    assert n == 0


def test_sd_ships_enabled():
    assert sd.SD_ENABLED is True and "sd" in guides.KINDS
