"""Team pass unmatched notice is dismissible per team with seasonal reset."""
import json
import struct
import time
from pathlib import Path

from app import db, health, sync

ROOT = Path(__file__).resolve().parent.parent


def _team_pass(team_id: int, name: str, *, enabled: int = 1) -> int:
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO passes (kind, team_id, team_name, enabled, created_at, "
            "networks, channels, uid) VALUES ('team',?,?,?,?,'[]','[]',?)",
            (team_id, name, enabled, int(time.time()), f"uid-{team_id}-{name}"),
        )
        return int(cur.lastrowid)


def _game(team_id: int, name: str, guid: str, airing_id: str) -> None:
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO programs (guid, title, rating_key, teams, "
            "grandparent_title, section) VALUES (?,?,?,?,?,?)",
            (guid, f"Match for {name}", "rk",
             json.dumps([{"id": team_id, "name": name}]),
             "Sports", "sports"),
        )
        c.execute(
            "INSERT OR REPLACE INTO airings (id, program_guid, channel_vcn, "
            "channel_identifier, begins_at, ends_at, premiere) "
            "VALUES (?,?,?,?,?,?,1)",
            (airing_id, guid, "41.1", "id-41.1", now + 3600, now + 7200),
        )


def _drop_games() -> None:
    with db.tx() as c:
        c.execute("DELETE FROM airings")
        c.execute("DELETE FROM programs")


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", data[16:24])
    return w, h


def test_dismiss_team_pass_unmatched_via_api_and_stay_hidden(client):
    _team_pass(101, "Kansas City Chiefs")
    assert sync.check_team_passes() == 1
    open_ = health.open_notices()
    assert [n["code"] for n in open_] == [health.TEAM_PASS_UNMATCHED]
    assert "spelled as the guide spells it" in open_[0]["hint"]

    res = client.post(f"/api/notices/{health.TEAM_PASS_UNMATCHED}/dismiss")
    assert res.status_code == 200
    assert res.json() == {"ok": True}
    assert health.open_notices() == []

    # Next sync while the team still has no games keeps it hidden.
    assert sync.check_team_passes() == 0
    assert health.open_notices() == []


def test_dismissing_team_a_still_opens_notice_for_team_b(client):
    _team_pass(101, "Kansas City Chiefs")
    assert sync.check_team_passes() == 1
    assert client.post(f"/api/notices/{health.TEAM_PASS_UNMATCHED}/dismiss").status_code == 200
    assert health.open_notices() == []

    # Team B is added with no games while Team A remains dismissed.
    _team_pass(102, "Kansas City Royals")
    assert sync.check_team_passes() == 1
    open_ = health.open_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == health.TEAM_PASS_UNMATCHED
    assert "Kansas City Royals" in open_[0]["detail"]
    assert "Kansas City Chiefs" not in open_[0]["detail"]


def test_seasonal_reset_reopens_notice_next_offseason(client):
    _team_pass(101, "Kansas City Chiefs")
    assert sync.check_team_passes() == 1
    assert client.post(f"/api/notices/{health.TEAM_PASS_UNMATCHED}/dismiss").status_code == 200
    assert health.open_notices() == []

    # In season again: a game appears in the guide, resetting the dismissal.
    _game(101, "Kansas City Chiefs", "plex://episode/g1", "a1")
    assert sync.check_team_passes() == 0
    assert health.open_notices() == []

    # Next off-season: games leave the guide, and the notice reopens.
    _drop_games()
    assert sync.check_team_passes() == 1
    open_ = health.open_notices()
    assert len(open_) == 1
    assert open_[0]["code"] == health.TEAM_PASS_UNMATCHED
    assert "Kansas City Chiefs" in open_[0]["detail"]


def test_non_dismissible_faults_still_refuse_dismissal(client):
    health.record(
        [{
            "code": health.EPG_STALE,
            "severity": "bad",
            "title": "Stale",
            "detail": "Guide is stale",
            "hint": "Refresh",
        }],
        100,
        owns=frozenset({health.EPG_STALE}),
    )
    assert health.dismiss(health.EPG_STALE) is False
    res = client.post(f"/api/notices/{health.EPG_STALE}/dismiss")
    assert res.status_code == 400
    assert res.json()["ok"] is False
    assert health.EPG_STALE in {n["code"] for n in health.open_notices()}


def test_disabled_pass_is_pruned_from_dismissed_unmatched_teams(client):
    pid = _team_pass(101, "Kansas City Chiefs")
    sync.check_team_passes()
    assert client.post(f"/api/notices/{health.TEAM_PASS_UNMATCHED}/dismiss").status_code == 200
    assert pid in db.unjs(db.get_setting("dismissed_unmatched_teams"), [])

    with db.tx() as c:
        c.execute("UPDATE passes SET enabled = 0 WHERE id = ?", (pid,))
    sync.check_team_passes()
    assert pid not in db.unjs(db.get_setting("dismissed_unmatched_teams"), [])


def test_rendered_html_has_dismiss_button_and_highres_intro_mark(client):
    _team_pass(101, "Kansas City Chiefs")
    sync.check_team_passes()

    html = client.get("/guide").text
    assert f'data-dismiss="{health.TEAM_PASS_UNMATCHED}"' in html
    assert ">Dismiss</button>" in html
    assert 'class="ci-mark" src="/static/mark-intro.png?v=' in html
    assert 'src="/static/mark.png" alt="" class="mark"' in html

    mark_intro = ROOT / "app" / "static" / "mark-intro.png"
    assert mark_intro.is_file()
    w, h = _png_size(mark_intro)
    assert w >= 822 and h >= 536


def test_dismiss_preupgrade_notice_persists_before_first_sync(client):
    """Dismissing a notice raised by <=1.5.82 (no open-ids setting yet) sticks."""
    _team_pass(101, "Kansas City Royals")
    health.record(
        [{
            "code": health.TEAM_PASS_UNMATCHED,
            "severity": "warn",
            "title": "A team you follow has no games in the guide",
            "detail": "Nothing in the guide matches Kansas City Royals.",
            "hint": "Check the team is spelled as the guide spells it.",
        }],
        int(time.time()),
        owns=health.TEAM_CODES,
    )
    assert client.post(f"/api/notices/{health.TEAM_PASS_UNMATCHED}/dismiss").status_code == 200
    assert sync.check_team_passes() == 0
    assert health.open_notices() == []
