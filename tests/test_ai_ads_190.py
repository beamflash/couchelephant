"""1.5.90 AI ad detection: live TV sessions are checked, a break is offered
only whole, automatic skipping, and the quiet log and verdict."""
import json
import logging
import os
import time

from app import adskip, advision, db, recorder


def _rec(kind="live", state="recording", uid="u190", live_source=None, title="News"):
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, title, section, begins_at, ends_at, "
            "starts_at, stops_at, started_at, created_at, updated_at, live_source) "
            "VALUES (?, ?, ?, ?, 'shows', ?, ?, ?, ?, ?, ?, ?, ?)",
            (uid, kind, state, title, now, now + 3600, now, now + 3600, now, now, now, live_source))
        return c.execute("SELECT last_insert_rowid()").fetchone()[0]


def _file(uid):
    p = recorder.broadcast_path(uid)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"ts")


def _ai_on(monkeypatch, seconds):
    from app import aiservices
    aiservices.save_provider("gemini", api_key="k")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_live", "1")
    monkeypatch.setattr(advision, "_probe_duration", lambda s: seconds)
    monkeypatch.setattr(recorder, "view_info", lambda uid: {"seconds": seconds, "segments": 1})


def test_a_live_tv_session_is_checked_in_four_minute_pieces(monkeypatch):
    rid = _rec(uid="u-tv")
    _file("u-tv")
    _ai_on(monkeypatch, 60 + 3 * 60)          # three settled minutes: not yet
    assert advision._next_live_candidate() is None
    _ai_on(monkeypatch, 60 + 4 * 60)
    rec, start, end = advision._next_live_candidate()
    assert rec["id"] == rid and start == 0 and end == 4 * 60


def test_a_second_size_of_a_channel_is_not_read_twice(monkeypatch):
    src = _rec(uid="u-src")
    _rec(uid="u-small", live_source=src)
    _file("u-src")
    _file("u-small")
    _ai_on(monkeypatch, 60 + 6 * 60)
    rec, _, _ = advision._next_live_candidate()
    assert rec["id"] == src


def test_with_ai_on_only_ai_confirmed_whole_breaks_are_offered(monkeypatch):
    """Owner, 2026-12-16: the standard detector ended a Bob's Burgers break at
    3:57; the AI, a few minutes later, at the real 4:26. Skip ad must wait for
    the AI, and for the show to be seen running after the break."""
    rid = _rec(uid="u-edge")
    _ai_on(monkeypatch, 900)
    db.set_setting("adskip_live", "1")
    with db.tx() as c:
        c.executemany("INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                      "VALUES (?, ?, ?, 0, ?)",
                      [(rid, 86.0, 266.0, "ai"), (rid, 300.0, 340.0, "ai"),
                       (rid, 500.0, 560.0, "comskip")])
    advision._set_progress(rid, 360.0, (0.0, 360.0), ok=True)
    try:
        got = [(b["start"], b["end"]) for b in adskip.breaks_for(recorder.get(rid))["breaks"]]
        # 300-340 ends too close to 6:00, how far the AI has checked; the
        # standard break past the checks waits for the AI too.
        assert got == [(86.0, 266.0)]
        advision._set_progress(rid, 720.0, (360.0, 720.0), ok=True)
        got = [(b["start"], b["end"]) for b in adskip.breaks_for(recorder.get(rid))["breaks"]]
        assert got == [(86.0, 266.0), (300.0, 340.0)]
    finally:
        advision._set_progress(rid, None)


def test_where_an_ai_check_failed_the_standard_breaks_stand(monkeypatch):
    """Owner, 2026-12-16: a failed check on a news stream wiped the standard
    detector's two breaks, and Skip ad vanished on the Apple TV."""
    rid = _rec(uid="u-failed")
    _ai_on(monkeypatch, 900)
    db.set_setting("adskip_live", "1")
    advision._set_progress(rid, 364.0, (0.0, 364.0), ok=False)
    try:
        adskip._store_live(rid, [(12.0, 141.0), (239.0, 358.0)], edge=400.0)
        rows = [(r["start_s"], r["end_s"], r["source"]) for r in db.query(
            "SELECT start_s, end_s, COALESCE(source, 'comskip') AS source FROM ad_breaks "
            "WHERE recording_id = ? ORDER BY start_s", (rid,))]
        assert rows == [(12.0, 141.0, "comskip"), (239.0, 358.0, "comskip")]
        got = [(b["start"], b["end"]) for b in adskip.breaks_for(recorder.get(rid))["breaks"]]
        assert got == [(12.0, 141.0), (239.0, 358.0)]
    finally:
        advision._set_progress(rid, None)


def test_a_live_piece_may_be_mostly_ads():
    """A 6-minute piece of news can be 4 minutes of ads; only a whole show is
    held to the 55% limit."""
    import inspect
    src = inspect.getsource(advision.scan_recording)
    assert "live_window is None and win_dur > 0" in src


def test_skip_ads_automatically_reaches_the_player(client):
    rid = _rec(kind="recording", state="finished", uid="u-auto")
    assert adskip.breaks_for(recorder.get(rid))["auto"] is False
    r = client.post("/settings/recorder", data={"adskip_auto": "1"}, follow_redirects=False)
    assert r.status_code in (200, 303)
    assert db.get_setting("adskip_auto") == "1"
    assert adskip.breaks_for(recorder.get(rid))["auto"] is True
    # A form that does not send it leaves it alone.
    client.post("/settings/recorder", data={"adskip_live": "1"}, follow_redirects=False)
    assert db.get_setting("adskip_auto") == "1"


def test_compare_names_what_the_ai_changed():
    base = [(100.0, 200.0), (600.0, 700.0), (900.0, 960.0)]
    ai = [(102.0, 198.0), (580.0, 760.0), (1500.0, 1600.0)]
    assert advision._compare(base, ai) == {"kept": 1, "moved": 1, "added": 1, "removed": 1}


def test_each_check_logs_one_line_and_the_summary_gives_a_verdict(caplog):
    rec = {"id": 7, "title": "Chiefs at Bills"}
    caplog.set_level(logging.INFO, logger="couchelephant")
    advision._note_check(rec, "recording", True, 41.0, [(100.0, 200.0)], [(100.0, 200.0), (900.0, 1000.0)])
    line = [r.getMessage() for r in caplog.records if "AI ad check" in r.getMessage()]
    assert line and "2 breaks" in line[0] and "1 same" in line[0] and "1 added" in line[0]
    s = advision.summary()
    assert s["verdict"] == "ok" and s["checks"] == 1 and s["added"] == 1
    assert advision.summary_line().startswith("AI ad detection, last 24 hours: OK.")


def test_the_verdict_says_tune_when_the_ai_never_changes_anything():
    now = int(time.time())
    same = [{"at": now, "ok": True, "kind": "recording", "secs": 30, "breaks": 3,
             "kept": 3, "moved": 0, "added": 0, "removed": 0} for _ in range(8)]
    db.set_setting("adskip_ai_stats", json.dumps(same))
    assert advision.summary()["verdict"] == "tune"


def test_the_verdict_says_failing_when_most_checks_fail():
    now = int(time.time())
    rows = [{"at": now, "ok": False, "kind": "live", "secs": 5, "breaks": 0,
             "kept": 0, "moved": 0, "added": 0, "removed": 0, "error": "x"} for _ in range(3)]
    rows.append({"at": now, "ok": True, "kind": "live", "secs": 5, "breaks": 1,
                 "kept": 0, "moved": 0, "added": 1, "removed": 0})
    db.set_setting("adskip_ai_stats", json.dumps(rows))
    assert advision.summary()["verdict"] == "failing"


def test_the_summary_is_logged_every_six_hours_not_more(caplog):
    caplog.set_level(logging.INFO, logger="couchelephant")
    t = 1_800_000_000
    advision._maybe_log_summary(t)                     # first tick: only remembers
    advision._maybe_log_summary(t + 3600)
    assert not [r for r in caplog.records if "AI ad detection" in r.getMessage()]
    advision._maybe_log_summary(t + advision.SUMMARY_EVERY_S)
    assert len([r for r in caplog.records if "AI ad detection" in r.getMessage()]) == 1


def test_the_app_log_also_goes_to_stdout(monkeypatch):
    from app import logring
    lg = logging.getLogger("couchelephant")
    saved = list(lg.handlers)
    try:
        lg.handlers = []
        monkeypatch.setenv("COUCHELEPHANT_LOG_STDOUT", "1")
        # pytest's own capture handler sits on the root logger here; a server has none.
        monkeypatch.setattr(logring, "_has_other_handler", lambda name: False)
        logring.install()
        assert logring._stdout in lg.handlers
    finally:
        lg.handlers = saved


def test_live_progress_survives_a_restart(monkeypatch):
    rid = _rec(uid="u-restart")
    advision._set_progress(rid, 720.0)
    with advision._live_lock:
        advision._live_progress.clear()           # what a restart does
    assert advision.live_frontier(rid) == 720.0
    advision._set_progress(rid, None)
    with advision._live_lock:
        advision._live_progress.clear()
    assert advision.live_frontier(rid) == 0.0


def test_live_tv_has_a_lane_of_its_own(monkeypatch):
    """Owner, 2026-12-16: a backfill of old recordings must never make a live
    stream wait for its AI checks."""
    tv = _rec(uid="u-lane-tv")
    _file("u-lane-tv")
    _ai_on(monkeypatch, 60 + 6 * 60)
    done = _rec(kind="recording", state="finished", uid="u-lane-old")
    _file("u-lane-old")
    with db.tx() as c:
        c.execute("UPDATE recordings SET ads_ai_state = 'queued' WHERE id = ?", (done,))
    seen = []
    monkeypatch.setattr(advision, "_process_finished", lambda rec, now: seen.append(("recorded", rec["id"])))
    monkeypatch.setattr(advision, "_process_live", lambda rec, a, b, now: seen.append(("live", rec["id"])))
    assert advision._run_next(lane="live") is True
    assert seen == [("live", tv)]
    assert advision._run_next(lane="recorded") is True
    assert seen[-1] == ("recorded", done)


def test_two_recorded_lanes_never_take_the_same_recording(monkeypatch):
    _ai_on(monkeypatch, 900)
    rid = _rec(kind="recording", state="finished", uid="u-claim")
    _file("u-claim")
    with db.tx() as c:
        c.execute("UPDATE recordings SET ads_ai_state = 'queued' WHERE id = ?", (rid,))
    first = advision._take_finished()
    assert first is not None and first["id"] == rid
    assert advision._take_finished() is None          # taken by the first lane
    with advision._claim_lock:
        advision._claimed.discard(rid)


def test_tick_starts_the_live_lane_while_the_recorded_lane_is_busy(monkeypatch):
    _ai_on(monkeypatch, 60 + 6 * 60)
    _rec(uid="u-tick-tv")
    _file("u-tick-tv")

    class Alive:
        def is_alive(self):
            return True
    monkeypatch.setattr(advision, "_worker", Alive())
    started = []
    monkeypatch.setattr(advision, "_start_live_worker", lambda: started.append("live"))
    monkeypatch.setattr(advision, "_last_auth_check", int(time.time()))
    advision.tick()
    assert started == ["live"]
    advision._worker = None


def test_recorded_lanes_setting_is_kept_between_1_and_4(client):
    for sent, kept in (("3", "3"), ("9", "4"), ("0", "1"), ("x", "1")):
        r = client.post("/settings/ai-ads", json={"adskip_ai_recorded_lanes": sent})
        assert r.json()["ok"]
        assert db.get_setting("adskip_ai_recorded_lanes") == kept
