"""Keep rules: a pass or the one-off setting says how long finished recordings
stay. The default keeps everything, so nothing is deleted until somebody asks."""
import time

from app import db, handover, passes, recorder

DAY = 86400


def _pass(keep="all", n=None):
    uid = f"u-k{db.one('SELECT COUNT(*) c FROM passes')['c']}"
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, series_title, uid, recorder, enabled, "
                  "created_at, keep, keep_n) VALUES ('series', 'Show', ?, "
                  "'couchelephant', 1, 0, ?, ?)", (uid, keep, n))
    return db.one("SELECT id FROM passes ORDER BY id DESC")["id"]


def _rec(pass_id=None, age_days=0, watched_days=None, state="finished", title="Ep"):
    """A finished recording row, aired age_days ago."""
    now = int(time.time())
    begin = now - age_days * DAY
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO recordings (uid, kind, state, title, channel_vcn, begins_at, "
            "ends_at, starts_at, stops_at, ended_at, pass_id, watched_through_at, "
            "created_at, updated_at) VALUES (?, 'recording', ?, ?, '5.1', ?, ?, ?, ?, ?, "
            "?, ?, ?, ?)",
            (f"uid-{begin}-{title}-{pass_id}", state, title, begin, begin + 3600,
             begin, begin + 3600, begin + 3600, pass_id,
             None if watched_days is None else now - watched_days * DAY, now, now))
    return cur.lastrowid


def _ids():
    return {r["id"] for r in db.query("SELECT id FROM recordings")}


def test_the_migration_defaults_every_pass_to_keep_all():
    pid = _pass()
    assert db.one("SELECT keep FROM passes WHERE id = ?", (pid,))["keep"] == "all"
    with db.tx() as c:
        c.execute("INSERT INTO passes (kind, series_title, uid, recorder, enabled, "
                  "created_at) VALUES ('series', 'Old', 'u-old', 'couchelephant', 1, 0)")
    assert {r["keep"] for r in db.query("SELECT keep FROM passes")} == {"all"}


def test_keep_all_deletes_nothing():
    pid = _pass("all")
    ids = {_rec(pid, age_days=d, watched_days=100, title=f"E{d}") for d in range(5)}
    one_off = _rec(None, age_days=50, watched_days=50, title="one")
    assert recorder.tidy_keep() == []
    assert _ids() == ids | {one_off}


def test_keep_last_3_deletes_the_oldest_beyond_three(no_plex):
    pid = _pass("last_n", 3)
    made = [_rec(pid, age_days=d, title=f"E{d}") for d in (5, 4, 3, 2, 1)]
    gone = recorder.tidy_keep()
    assert set(gone) == set(made[:2])
    assert _ids() == set(made[2:])


def test_delete_n_days_after_watched(no_plex):
    pid = _pass("days_after_watched", 7)
    old = _rec(pid, age_days=30, watched_days=8, title="old")
    fresh = _rec(pid, age_days=30, watched_days=2, title="fresh")
    assert recorder.tidy_keep() == [old]
    assert _ids() == {fresh}


def test_an_unwatched_recording_is_not_deleted_by_days_after_watched(no_plex):
    pid = _pass("days_after_watched", 1)
    rec = _rec(pid, age_days=400, watched_days=None)
    assert recorder.tidy_keep() == []
    assert _ids() == {rec}


def test_one_offs_follow_the_house_setting(no_plex):
    db.set_setting("oneoff_keep", "days_after_watched")
    db.set_setting("oneoff_keep_days", "3")
    old = _rec(None, age_days=30, watched_days=5, title="old")
    new = _rec(None, age_days=30, watched_days=1, title="new")
    assert recorder.tidy_keep() == [old]
    assert _ids() == {new}


def test_one_offs_are_kept_by_default(no_plex):
    rec = _rec(None, age_days=30, watched_days=30)
    assert recorder.tidy_keep() == []
    assert _ids() == {rec}


def test_a_recording_in_plex_is_never_deleted_by_a_keep_rule(no_plex):
    pid = _pass("days_after_watched", 1)
    rec = _rec(pid, age_days=30, watched_days=30, state="in_plex")
    assert recorder.tidy_keep() == []
    assert _ids() == {rec}


def test_one_being_watched_or_moving_is_left_alone(no_plex):
    pid = _pass("days_after_watched", 1)
    playing = _rec(pid, age_days=30, watched_days=30, title="playing")
    moving = _rec(pid, age_days=30, watched_days=30, state="moving", title="moving")
    recorder._set(playing, watched_at=int(time.time()))
    assert recorder.tidy_keep() == []
    assert _ids() == {playing, moving}


def test_a_pass_page_says_what_it_will_delete_next(client):
    pid = _pass("last_n", 1)
    older = _rec(pid, age_days=4, title="Older")
    _rec(pid, age_days=1, title="Newer")
    rules = client.get("/api/rules").json()["rules"]
    mine = next(r for r in rules if r["id"] == pid)
    assert mine["keep"] == "last_n" and mine["keep_n"] == 1
    assert [k["id"] for k in mine["keep_next"]] == [older]
    assert mine["keep_next"][0]["title"] == "Older"
    assert passes.keep_next_delete(db.one("SELECT * FROM passes WHERE id = ?", (pid,)))


def test_a_keep_rule_can_be_set_from_the_web(client):
    pid = _pass()
    r = client.post(f"/api/rules/{pid}", data={"keep": "last_n", "keep_n": "4"})
    assert r.status_code == 200
    row = db.one("SELECT keep, keep_n FROM passes WHERE id = ?", (pid,))
    assert (row["keep"], row["keep_n"]) == ("last_n", 4)
    bad = client.post(f"/api/rules/{pid}", data={"keep": "everything"})
    assert bad.status_code == 400


def test_manual_delete_with_no_plex_builds_no_plex(no_plex):
    rec = recorder.get(_rec(None, age_days=1))
    handover.delete(rec)                      # the guard fails the test on any Plex client
    assert _ids() == set()


def test_reaching_the_end_marks_it_watched(no_plex):
    rid = _rec(None, age_days=1)
    recorder.watching(rid, 100)
    assert recorder.get(rid)["watched_through_at"] is None
    recorder.watching(rid, 3590)
    first = recorder.get(rid)["watched_through_at"]
    assert first
    recorder.watching(rid, 3595)
    assert recorder.get(rid)["watched_through_at"] == first


def test_the_loop_tidies_at_most_every_ten_minutes(no_plex, monkeypatch):
    calls = []
    monkeypatch.setattr(recorder, "tidy_keep", lambda now=None: calls.append(now) or [])
    monkeypatch.setattr(recorder, "_tidied_at", 0)
    now = int(time.time())
    recorder.tick(now=now)
    recorder.tick(now=now + 60)
    recorder.tick(now=now + 601)
    assert len(calls) == 2


def test_one_played_two_hours_ago_is_not_deleted_even_beyond_n(no_plex):
    pid = _pass("last_n", 1)
    old = _rec(pid, age_days=5, title="Old")
    _rec(pid, age_days=1, title="New")
    recorder._set(old, watched_at=int(time.time()) - 2 * 3600)   # paused, app silent
    assert recorder.tidy_keep() == []
    assert old in _ids()
    recorder._set(old, watched_at=int(time.time()) - 7 * 3600)
    assert recorder.tidy_keep() == [old]


def test_two_passes_never_touch_each_others_recordings(no_plex):
    a, b = _pass("last_n", 1), _pass("all")
    a_old = _rec(a, age_days=3, title="A old")
    a_new = _rec(a, age_days=1, title="A new")
    b_all = {_rec(b, age_days=d, title=f"B{d}") for d in (9, 8, 7)}
    assert recorder.tidy_keep() == [a_old]
    assert _ids() == {a_new} | b_all


def test_recordings_on_several_channels_each_take_a_place(no_plex):
    pid = _pass("last_n", 2)
    made = []
    for i, vcn in enumerate(("5.1", "5.2", "9.1")):
        rid = _rec(pid, age_days=3 - i, title=f"Game {vcn}")
        recorder._set(rid, channel_vcn=vcn)
        made.append(rid)
    assert recorder.tidy_keep() == [made[0]]


def test_recordings_in_plex_do_not_count_toward_n(no_plex):
    pid = _pass("last_n", 2)
    in_plex = [_rec(pid, age_days=d, state="in_plex", title=f"P{d}") for d in (1, 2, 3)]
    a = _rec(pid, age_days=6, title="a")
    b = _rec(pid, age_days=5, title="b")
    c = _rec(pid, age_days=4, title="c")
    assert recorder.tidy_keep() == [a]
    assert _ids() == set(in_plex) | {b, c}
