"""Mode 2: CouchElephant records, Plex DVR rules left over get a notice, and
no Plex recording is listed or copied."""
import os
import time

from app import db, health, plexrec

TITLE = ("Plex DVR still has recording rules. CouchElephant records for you, "
         "so you can remove them in Plex.")


def _rule(key, owned):
    with db.tx() as c:
        c.execute("INSERT INTO plex_subscriptions (key, owned_by_us) VALUES (?, ?)",
                  (key, owned))


def _open():
    return [n for n in db.query("SELECT * FROM notices WHERE code = ? AND resolved_at IS NULL",
                                (health.PLEX_DVR_RULES,))]


def _mode2():
    db.set_setting("recorder_default", "couchelephant")
    assert plexrec.mode() == 2


def test_mode_2_with_plex_rules_raises_the_notice(plex_house):
    _mode2()
    _rule("r1", 0)
    plexrec.rules_notice(int(time.time()))
    (n,) = _open()
    assert n["severity"] == "warn" and n["title"] == TITLE


def test_it_clears_when_plex_has_no_rules_left(plex_house):
    _mode2()
    _rule("r1", 0)
    plexrec.rules_notice(int(time.time()))
    assert _open()
    with db.tx() as c:
        c.execute("DELETE FROM plex_subscriptions")
    plexrec.rules_notice(int(time.time()))
    assert not _open()


def test_rules_we_made_do_not_count(plex_house):
    _mode2()
    _rule("r1", 1)
    plexrec.rules_notice(int(time.time()))
    assert not _open()


def test_mode_1_never_raises_it(mode1):
    _rule("r1", 0)
    assert plexrec.mode() == 1
    plexrec.rules_notice(int(time.time()))
    assert not _open()


def test_mode_3_never_raises_it(no_plex):
    _rule("r1", 0)
    assert plexrec.mode() == 3
    plexrec.rules_notice(int(time.time()))
    assert not _open()


def test_mode_2_lists_and_copies_no_plex_recording(mode1):
    from app import recorder
    gid = "g1"
    mode1.start(gid, "9.1", "Test Show", seconds=12)
    mode1.grow(gid, 6)
    _mode2()
    plexrec.tick(int(time.time()))
    plexrec.slow_tick(int(time.time()))
    assert not db.query("SELECT 1 FROM recordings WHERE recorded_by = 'plex'")
    # No copy and no viewing segment was made under the recordings folder.
    assert not [d for d in os.listdir(recorder.REC_DIR)
                if os.path.exists(os.path.join(recorder.REC_DIR, d, "broadcast.ts"))
                and d.startswith("plex")]


def test_the_locked_plex_card_is_unchanged_in_mode_2(plex_house, client):
    _mode2()
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO plex_grabs (id, status, title, parent_title, channel_vcn, "
                  "begins_at, ends_at) VALUES ('gx', 'inprogress', 'T', 'Show', '9.1', ?, ?)",
                  (now - 60, now + 600))
    live = client.get("/api/tv/home").json()["live_now"]
    (card,) = [c for c in live if c["recorded_by"] == "plex"]
    assert card["locked"] is True and card["playable"] is False
    assert card["note"] == "Cannot play while Plex is recording"
