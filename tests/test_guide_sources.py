"""Guide sources: the table, the registry, and Plex as the first kind."""
import asyncio

from app import db, guides, passes, sync, web


def _rows():
    return db.query("SELECT * FROM guide_sources")


def _fake_kind(monkeypatch, name, run):
    class Fake(guides.Source):
        kind = name

        def run(self, row):
            return run()

        def interval_seconds(self, row):
            return 600
    monkeypatch.setitem(guides.KINDS, name, Fake)


def _add(kind, name="x", enabled=1):
    with db.tx() as c:
        return c.execute("INSERT INTO guide_sources (kind, name, enabled) "
                         "VALUES (?, ?, ?)", (kind, name, enabled)).lastrowid


def test_a_plex_house_gets_one_plex_source_row():
    db.init()
    db.init()
    rows = _rows()
    assert [r["kind"] for r in rows] == ["plex"]


def test_a_house_with_no_plex_gets_no_row():
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    db.init()
    assert _rows() == []
    assert guides.run_due() == []


def test_run_due_runs_a_due_source_and_sets_next_run(monkeypatch):
    db.set_setting("plex_url", "")
    _fake_kind(monkeypatch, "fake", lambda: (True, "fine"))
    sid = _add("fake")
    assert guides.run_due(now=1000) == [(sid, True, "fine")]
    row = db.one("SELECT * FROM guide_sources WHERE id = ?", (sid,))
    assert (row["last_ok_at"], row["last_error"], row["next_run_at"]) == (1000, None, 1600)
    assert guides.run_due(now=1100) == [], "not due yet"


def test_one_failing_source_does_not_stop_the_next(monkeypatch):
    db.set_setting("plex_url", "")

    def boom():
        raise RuntimeError("secret detail")
    _fake_kind(monkeypatch, "bad", boom)
    _fake_kind(monkeypatch, "good", lambda: (True, "ok"))
    bad, good = _add("bad"), _add("good")
    out = guides.run_due(now=50)
    assert [(i, ok) for i, ok, _ in out] == [(bad, False), (good, True)]
    row = db.one("SELECT * FROM guide_sources WHERE id = ?", (bad,))
    assert row["last_error"] and "secret" not in row["last_error"]


def test_a_disabled_source_is_skipped(monkeypatch):
    db.set_setting("plex_url", "")
    calls = []
    _fake_kind(monkeypatch, "fake", lambda: calls.append(1) or (True, "ok"))
    _add("fake", enabled=0)
    assert guides.run_due(now=1) == []
    assert calls == []


def test_the_plex_kind_calls_full_sync_once(monkeypatch):
    calls = []
    monkeypatch.setattr(sync, "full_sync", lambda: calls.append(1) or (True, "4 programs"))
    guides.ensure_plex_source()
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET next_run_at = 0")
    out = guides.run_due(now=10)
    assert calls == [1]
    assert [(ok, d) for _, ok, d in out] == [(True, "4 programs")]


def test_a_source_a_few_seconds_early_still_runs(monkeypatch):
    # The loop wakes a hair before next_run_at; it must not lose the cycle.
    db.set_setting("plex_url", "")
    _fake_kind(monkeypatch, "fake", lambda: (True, "ok"))
    sid = _add("fake")
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET next_run_at = 1005 WHERE id = ?", (sid,))
    assert [i for i, _, _ in guides.run_due(now=1000)] == [sid]
    assert guides.run_due(now=1100) == [], "a whole interval away is still not due"


def test_sync_loop_still_runs_passes_after_a_good_sync(monkeypatch):
    monkeypatch.setattr(sync, "full_sync", lambda: (True, "ok"))
    ran = []
    monkeypatch.setattr(passes, "run_passes", lambda: ran.append(1) or [])

    async def go():
        async def stop(_secs):
            raise asyncio.CancelledError
        monkeypatch.setattr(asyncio, "sleep", lambda s: stop(s) if s > 10 else _noop())
        try:
            await web.sync_loop()
        except asyncio.CancelledError:
            pass

    async def _noop():
        return None
    asyncio.run(go())
    assert ran == [1]


def test_a_failing_final_update_does_not_make_run_due_raise(monkeypatch):
    db.set_setting("plex_url", "")
    _fake_kind(monkeypatch, "fake", lambda: (True, "ok"))
    _add("fake")
    real_tx = db.tx

    class Boom:
        def __enter__(self):
            raise RuntimeError("database is locked")

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(guides.db, "tx", lambda: Boom())
    out = guides.run_due(now=1000)
    monkeypatch.setattr(guides.db, "tx", real_tx)
    assert len(out) == 1, "the run still counts, only the bookkeeping failed"


def test_sync_loop_survives_a_raise_and_runs_again(monkeypatch):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("disk full")
    monkeypatch.setattr(guides, "run_due", boom)
    sleeps = []

    async def go():
        async def fake_sleep(s):
            sleeps.append(s)
            if s > 10 and len(sleeps) > 3:
                raise asyncio.CancelledError
        monkeypatch.setattr(asyncio, "sleep", fake_sleep)
        try:
            await web.sync_loop()
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    assert len(calls) >= 2, "the loop must go round again after a raise"


def test_ensure_plex_source_twice_leaves_one_row():
    db.init()
    guides.ensure_plex_source()
    guides.ensure_plex_source()
    assert [r["kind"] for r in _rows()] == ["plex"]


def test_the_database_refuses_a_second_plex_row():
    import sqlite3

    import pytest
    db.init()
    with pytest.raises(sqlite3.IntegrityError):
        _add("plex", "again")


def test_init_collapses_a_pre_existing_duplicate_plex_row():
    db.init()
    with db.tx() as c:
        c.execute("DROP INDEX IF EXISTS guide_sources_one_plex")
        c.execute("INSERT INTO guide_sources (kind, name) VALUES ('plex', 'dup')")
    assert len(_rows()) == 2
    keep = min(r["id"] for r in _rows())
    db.init()
    rows = _rows()
    assert [r["id"] for r in rows] == [keep]


def test_a_clock_that_jumped_back_does_not_stall_the_source(monkeypatch):
    db.set_setting("plex_url", "")
    _fake_kind(monkeypatch, "fake", lambda: (True, "ok"))
    sid = _add("fake")
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET next_run_at = 5000 WHERE id = ?", (sid,))
    assert [i for i, _, _ in guides.run_due(now=1000)] == [sid]
