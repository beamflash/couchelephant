"""SiliconDust's own guide for HDHomeRun owners (their XMLTV-Guide-Data page):
DeviceAuth read fresh from the tuners each time, gzip, and the next download 20
to 28 hours later at a random moment."""
import json
import time

import pytest

from app import db, guides, passes, tunerbox
from app.guides import xmltv
from tests import fake_xmltv as fx

NOW = int(time.time())
H = 3600


@pytest.fixture
def box(no_plex, monkeypatch):
    """One HDHomeRun and one emulator, and a stand-in for the web."""
    with db.tx() as c:
        c.execute("DELETE FROM tuner_boxes")
        for addr in ("http://192.0.2.10", "http://192.0.2.11"):
            c.execute("INSERT INTO tuner_boxes (address, device_id, found_by, enabled) "
                      "VALUES (?, ?, 'typed', 1)", (addr, addr[-2:]))
        c.execute("INSERT INTO tuner_boxes (address, found_by, kind, enabled) "
                  "VALUES ('playlist:1', 'playlist', 'm3u', 1)")
    auth = {"http://192.0.2.10": "AAA/one+", "http://192.0.2.11": None}
    monkeypatch.setattr(tunerbox, "_probe", lambda a: (
        {"DeviceID": a[-2:], **({"DeviceAuth": auth[a]} if auth[a] else {})}, None))
    return auth


@pytest.fixture
def web(box, tmp_path, monkeypatch):
    """What was asked for, and the guide that comes back."""
    asked = []
    body = ('<channel id="US1.hdhomerun.com"><display-name>WDAFDT</display-name>'
            '<display-name>104.1 WDAF</display-name><display-name>104.1</display-name></channel>'
            + fx.programme("US1.hdhomerun.com", NOW + H, NOW + 2 * H, "Game", dd="EP0123456700.0001"))
    path = fx.write(str(tmp_path / "g.xml"), body)

    def fetch(location):
        asked.append(location)
        return path, False
    monkeypatch.setattr(xmltv, "_fetch", fetch)
    return asked


def _add(client):
    return client.post("/api/guide-sources", data={"kind": "hdhomerun"})


def _row():
    return db.one("SELECT * FROM guide_sources WHERE kind = 'hdhomerun'")


def _tuner_channel(vcn="104.1", title="Fox 4", **cols):
    cols = {"vcn": vcn, "title": title, "made_by": "tuner", **cols}
    with db.tx() as c:
        c.execute(f"INSERT OR REPLACE INTO channels ({', '.join(cols)}) "
                  f"VALUES ({', '.join('?' * len(cols))})", list(cols.values()))


def test_one_press_adds_it_and_nothing_secret_is_kept(client, web):
    r = _add(client)
    assert r.status_code == 200, r.text
    assert r.json()["source"]["kind"] == "hdhomerun"
    assert "AAA" not in r.text
    assert "AAA" not in json.dumps(dict(_row())), "the key changes daily and is never stored"


def test_it_is_added_once(client, web):
    _add(client)
    r = _add(client)
    assert r.status_code == 400 and "already" in r.json()["error"]


def test_with_no_hdhomerun_it_says_so(client, web, box):
    box["http://192.0.2.10"] = None
    r = _add(client)
    assert r.status_code == 400 and "HDHomeRun" in r.json()["error"]
    assert _row() is None


def test_a_run_reads_the_key_from_the_tuners_again_each_time(client, web, box):
    _add(client)
    _tuner_channel()
    guides.refresh(_row()["id"])
    box["http://192.0.2.10"] = "BBB"
    box["http://192.0.2.11"] = "CCC"
    guides.refresh(_row()["id"])
    assert web == ["https://api.hdhomerun.com/api/xmltv?DeviceAuth=AAA%2Fone%2B",
                   "https://api.hdhomerun.com/api/xmltv?DeviceAuth=BBBCCC"]


def test_channels_link_by_number_and_get_their_programs(client, web):
    _add(client)
    _tuner_channel()
    ok, detail = guides.refresh(_row()["id"])
    assert ok, detail
    ch = db.one("SELECT guide_link_by FROM channels WHERE vcn = '104.1'")
    assert ch["guide_link_by"] == "number"
    assert db.one("SELECT COUNT(*) n FROM airings WHERE channel_vcn = '104.1'")["n"] == 1


def test_a_playlist_channel_with_the_same_number_is_not_linked(client, web):
    _add(client)
    _tuner_channel(made_by="m3u")
    guides.refresh(_row()["id"])
    assert db.one("SELECT guide_channel_id g FROM channels WHERE vcn = '104.1'")["g"] is None


def test_a_pass_sees_one_guide_for_the_channel_and_its_programs(client, web):
    """Else every pass would say its channels changed guide."""
    _add(client)
    _tuner_channel()
    guides.refresh(_row()["id"])
    guid = db.one("SELECT program_guid g FROM airings WHERE channel_vcn = '104.1'")["g"]
    assert passes._channel_guide("104.1") == passes._guide_of(guid)


def test_the_next_download_is_20_to_28_hours_away_and_never_the_same(client, web):
    _add(client)
    waits = set()
    for _ in range(12):
        guides.refresh(_row()["id"])
        waits.add(_row()["next_run_at"] - int(time.time()))
    assert all(20 * H - 5 <= w <= 28 * H + 5 for w in waits), waits
    assert len(waits) > 3


def test_the_loop_waits_for_that_time(client, web):
    _add(client)
    guides.refresh(_row()["id"])
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET next_run_at = ? WHERE kind = 'hdhomerun'",
                  (NOW + 27 * H,))
    n = len(web)
    guides._run_due(NOW + 21 * H)
    assert len(web) == n
    guides._run_due(NOW + 27 * H + 60)
    assert len(web) == n + 1


def test_a_restart_or_refresh_everything_does_not_download_again(client, web):
    """Every other source is due at start-up. SiliconDust asks for a day between."""
    _add(client)
    guides.refresh(_row()["id"])
    n, at = len(web), _row()["next_run_at"]
    db.init()
    assert _row()["next_run_at"] == at
    guides.refresh_all()
    assert len(web) == n


def test_a_failed_download_is_tried_again_in_an_hour_or_two(client, web, monkeypatch):
    _add(client)

    def broken(location):
        raise xmltv.Failed("download failed (HTTP 403)")
    monkeypatch.setattr(xmltv, "_fetch", broken)
    ok, detail = guides.refresh(_row()["id"])
    assert not ok and "SiliconDust" in detail and "AAA" not in detail
    assert H - 5 <= _row()["next_run_at"] - int(time.time()) <= 2 * H + 5


def test_removing_it_removes_its_programs(client, web):
    _add(client)
    _tuner_channel()
    guides.refresh(_row()["id"])
    sid = _row()["id"]
    r = client.request("DELETE", f"/api/guide-sources/{sid}", data={"confirm": "1"})
    assert r.status_code == 200, r.text
    assert _row() is None
    assert db.one("SELECT COUNT(*) n FROM programs WHERE source_id = ?", (sid,))["n"] == 0


@pytest.mark.parametrize("tags,want", [
    ("<live/>", 1), ("<new/>", 1), ("<premiere/>", 1), ("", 0), ("<previously-shown/>", 0),
    ("<new/><previously-shown/>", 0), ("<live/><previously-shown/>", 1)])
def test_live_and_new_mark_the_first_showing(tags, want):
    """This is how the live game wins over its replay."""
    from defusedxml.ElementTree import fromstring
    el = fromstring('<programme start="20270101000000 +0000" stop="20270101030000 +0000" '
                    f'channel="a"><title>Game</title>{tags}</programme>')
    assert xmltv._programme(el, 0)["premiere"] == want
