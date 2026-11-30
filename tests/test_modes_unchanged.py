"""The Plex house, pinned. Later work adds guide sources and a no-Plex mode;
none of it may change what a house with Plex sees or does."""
import time

from app import db, passes, recorder
from tests import fake_plex


def test_plex_guide_counts_are_pinned(synced):
    counts = {t: db.one(f"SELECT count(*) AS n FROM {t}")["n"]
              for t in ("programs", "airings", "channels")}
    assert counts == {"programs": 4, "airings": 5, "channels": 4}
    assert synced.startswith("4 programs, 5 airings")


def test_a_pass_books_through_plex_template(plex, synced):
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, team_id, team_name, enabled, created_at) "
                  "VALUES ('team', 236, 'Kansas City Chiefs', 1, ?)", (int(time.time()),))
        row = c.execute("SELECT * FROM passes").fetchone()
    assert passes.pass_recorder(row) == "plex"
    out = passes.run_passes()
    assert [d["action"] for d in out] == ["scheduled"]
    assert len(fake_plex.STATE.created) == 1, "Plex took the booking"
    grab = db.one("SELECT * FROM our_grabs")
    assert grab["subscription"]
    # A sync mirrors Plex's subscription back into our table.
    from app import sync
    ok, _ = sync.full_sync()
    assert ok
    assert db.one("SELECT 1 FROM plex_subscriptions WHERE key = ?",
                  (grab["subscription"],))


def test_a_ce_recording_hands_over_to_plex(plex_house):
    rec = recorder.get(plex_house)
    assert rec["state"] == "in_plex"


def test_settings_page_names_plex(client):
    r = client.get("/settings")
    assert r.status_code == 200
    assert "Plex server" in r.text


def test_the_no_plex_guard_refuses_a_plex_client(no_plex_guard):
    import pytest

    from app.plex import Plex
    with pytest.raises(AssertionError, match="no Plex"):
        Plex("http://x", "t")
