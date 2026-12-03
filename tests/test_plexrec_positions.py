"""Where you stopped, both ways, for a finished Plex recording."""
import time

from app import db, handover, recorder
from app.plex import Plex
from app.plexrec import rows
from tests import fake_plex
from tests.test_plexrec_rows import _item, _ready, _rows, _scan


def _read(now=None) -> int:
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as p:
        return rows.read_positions(p, now or int(time.time()))


def _one(mode1, **item):
    _ready(mode1)
    _item(1, 1000, **item)
    _scan()
    (r,) = _rows()
    return r


def _viewed(key, seconds, when, count=1):
    it = fake_plex.STATE.items[str(key)]
    it.update(viewOffset=int(seconds * 1000), lastViewedAt=when, viewCount=count)


def _fresh(r):
    return dict(db.one("SELECT * FROM recordings WHERE id = ?", (r["id"],)))


def test_plex_position_newer_is_taken(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=30.0, watched_at=now - 5000)
    _viewed(1, 600, now - 1000)
    assert _read(now) == 1
    got = _fresh(r)
    assert got["position"] == 600 and got["plex_position"] == 600


def test_ours_newer_is_kept(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=30.0, watched_at=now - 1000)
    _viewed(1, 600, now - 5000)
    assert _read(now) == 0
    assert _fresh(r)["position"] == 30


def test_a_small_difference_is_ignored(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=100.0, watched_at=now - 5000)
    _viewed(1, 103, now - 1000)
    assert _read(now) == 0
    assert _fresh(r)["position"] == 100


def test_not_read_while_watching(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=30.0, watched_at=now - 20)
    _viewed(1, 600, now + 5)
    fake_plex.STATE.requests.clear()
    assert _read(now) == 0
    assert not [p for m, p in fake_plex.STATE.requests if p.startswith("/library/metadata/")]
    assert _fresh(r)["position"] == 30


def test_read_at_most_once_an_hour(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=30.0, watched_at=now - 5000)
    _viewed(1, 600, now - 1000)
    assert _read(now) == 1
    _viewed(1, 900, now - 500)
    fake_plex.STATE.requests.clear()
    assert _read(now + 600) == 0
    assert not [p for m, p in fake_plex.STATE.requests if p.startswith("/library/metadata/")]
    assert _read(now + 3601) == 1
    assert _fresh(r)["position"] == 900


def test_watched_in_plex_marks_it_watched(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=30.0, watched_at=now - 5000)
    _viewed(1, 0, now - 1000, count=1)
    assert _read(now) == 1
    got = _fresh(r)
    assert got["watched_through_at"] and got["position"] == 0


def test_our_position_reaches_plex_for_a_finished_plex_row(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=253.0, watched_at=now - 100)
    handover.send_positions(now)
    assert fake_plex.STATE.positions[r["plex_rating_key"]] == 253_000
    assert _fresh(r)["plex_position"] == 253


def test_a_taken_position_is_not_sent_back(mode1):
    r = _one(mode1)
    now = int(time.time())
    recorder._set(r["id"], position=30.0, watched_at=now - 5000)
    _viewed(1, 600, now - 1000)
    _read(now)
    fake_plex.STATE.positions.clear()
    handover.send_positions(now + 120)
    assert fake_plex.STATE.positions == {}


def test_send_positions_never_sends_a_copy_timeline_row(mode1):
    now = int(time.time())
    with db.tx() as c:
        for n, state in enumerate(("recording", "finished")):
            c.execute("INSERT INTO recordings (uid, kind, state, recorded_by, "
                      "plex_rating_key, position, watched_at, created_at, updated_at) "
                      "VALUES (?, 'recording', ?, 'plex', ?, 500, ?, ?, ?)",
                      (f"cp{n}", state, f"9{n}", now - 500, now, now))
    handover.send_positions(now)
    assert fake_plex.STATE.positions == {}
