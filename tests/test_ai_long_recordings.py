"""AI ad checks must finish on recordings of any length (owner, 2026-12-16).

The first backfill failed 3 of 23 recordings, each on a single bad step: a
4-second tail that gave ffmpeg no frame, one AI reply that was not JSON, and
one database write that met a busy database. A long recording makes many
steps, so one bad step must never throw away the whole check.
"""
import os
import sqlite3
import time

import pytest

from app import adskip, advision, aiservices, db, recorder
from tests.test_advision import (
    _add_provider,
    _frames_for,
    _insert_recording,
    _jpeg_bytes,
    _near,
    _tiles_oracle,
)


@pytest.fixture(autouse=True)
def _cleanup():
    yield
    advision.shutdown()


def _setup(uid, duration):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_recorded_model", "auto:fast")
    rec_id = _insert_recording(uid=uid, ads_final=1)
    src = recorder.broadcast_path(uid)
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"fake-ts")
    return rec_id


_no_ads = _tiles_oracle([])


@pytest.mark.parametrize("duration", [15364.0, 8 * 3600 + 7.0, 24 * 60 + 3.0])
def test_a_tail_shorter_than_one_step_is_not_read(monkeypatch, duration):
    # ffmpeg fails when its window holds no frame to sample (recording 11,
    # 2026-12-16: 15364 s long, last piece 4 s).
    rec_id = _setup(f"u-tail-{int(duration)}", duration)
    monkeypatch.setattr(advision, "_probe_duration", lambda s: duration)

    def fake_extract(rid, path, t0, dur, step_s, *, nokey=True):
        if dur < step_s:
            raise RuntimeError("ffmpeg exited 234: Invalid frame dimensions 0x0.")
        return [_jpeg_bytes() for _ in range(max(1, int(dur // step_s)))]

    monkeypatch.setattr(advision, "_extract_frames", fake_extract)
    monkeypatch.setattr(aiservices, "analyze_vision", _no_ads)
    assert advision._run_next(now=1_700_001_000) is True
    assert recorder.get(rec_id)["ads_ai_state"] == "done"


def test_one_unreadable_piece_keeps_the_rest_and_its_standard_break(monkeypatch):
    rec_id = _setup("u-bad-piece", 3 * 3600.0)
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 3 * 3600.0)
    # The standard detector found a break inside the piece that cannot be read.
    adskip._store(rec_id, [(4000.0, 4120.0)], final=True, source="comskip")

    def fake_extract(rid, path, t0, dur, step_s, *, nokey=True):
        if nokey and t0 <= 4000.0 < t0 + dur:
            raise RuntimeError("ffmpeg exited 1: damaged stream")
        return [_jpeg_bytes() for _ in range(max(1, int(dur // step_s)))]

    fake_analyze = _tiles_oracle([(4000, 4120)])

    monkeypatch.setattr(advision, "_extract_frames", fake_extract)
    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)
    assert advision._run_next(now=1_700_001_000) is True
    assert recorder.get(rec_id)["ads_ai_state"] == "done"
    rows = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ?", (rec_id,))
    assert [(r["start_s"], r["end_s"]) for r in rows] == [(4000.0, 4120.0)]


def test_a_recording_with_no_readable_piece_still_fails(monkeypatch):
    rec_id = _setup("u-all-bad", 3600.0)
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 3600.0)

    def fake_extract(rid, path, t0, dur, step_s, *, nokey=True):
        raise RuntimeError("ffmpeg exited 1: no such file")

    monkeypatch.setattr(advision, "_extract_frames", fake_extract)
    monkeypatch.setattr(aiservices, "analyze_vision", _no_ads)
    advision._run_next(now=1_700_001_000)
    rec = recorder.get(rec_id)
    assert rec["ads_ai_state"] == "failed"
    assert "ffmpeg" in rec["ads_ai_error"]


def test_a_failed_edge_check_keeps_the_standard_break(monkeypatch):
    rec_id = _setup("u-edge-fail", 3600.0)
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 3600.0)
    adskip._store(rec_id, [(600.0, 720.0)], final=True, source="comskip")
    monkeypatch.setattr(advision, "_extract_frames", _frames_for)
    oracle = _tiles_oracle([(600, 720)])

    def fake_analyze(provider_id, chosen_model, image_bytes, prompt, schema, role="fast", timeout=90.0):
        if "PASS 1" in prompt:
            return oracle(provider_id, chosen_model, image_bytes, prompt, schema)
        raise aiservices.BadReplyError("Gemini returned non-JSON output.", kind="runtime", provider="gemini")

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)
    assert advision._run_next(now=1_700_001_000) is True
    assert recorder.get(rec_id)["ads_ai_state"] == "done"
    rows = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ?", (rec_id,))
    assert [(r["start_s"], r["end_s"]) for r in rows] == [(600.0, 720.0)]


def test_a_signed_out_service_still_fails_the_check(monkeypatch):
    # Only a bad step is skipped. A service that cannot answer at all fails.
    rec_id = _setup("u-auth", 3600.0)
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 3600.0)
    monkeypatch.setattr(advision, "_extract_frames",
                        lambda rid, p, t0, dur, step_s, *, nokey=True:
                        [_jpeg_bytes() for _ in range(max(1, int(dur // step_s)))])

    def fake_analyze(*a, **k):
        raise aiservices.AIError("Gemini sign-in expired.", kind="auth_expired", provider="gemini")

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)
    advision._run_next(now=1_700_001_000)
    assert recorder.get(rec_id)["ads_ai_state"] == "failed"


def test_a_reply_that_is_not_json_is_asked_again_once(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    monkeypatch.setattr(aiservices, "_resolve_for_call", lambda p, m, r: "gemini-flash")
    replies = ["I looked at the frames and", '{"breaks": []}']
    calls = []

    def fake_http(provider_id, row, model, image_bytes, prompt, schema, timeout):
        calls.append(model)
        text = replies.pop(0)
        return aiservices._extract_json_dict(text, provider_id), 10, 5

    monkeypatch.setattr(aiservices, "_call_http_vision", fake_http)
    out = aiservices.analyze_vision("gemini", "auto:fast", _jpeg_bytes(), "PASS 1", {})
    assert out == {"breaks": []}
    assert len(calls) == 2


def test_two_bad_replies_in_a_row_still_raise(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    monkeypatch.setattr(aiservices, "_resolve_for_call", lambda p, m, r: "gemini-flash")

    def fake_http(provider_id, row, model, image_bytes, prompt, schema, timeout):
        return aiservices._extract_json_dict("no json here", provider_id), 10, 5

    monkeypatch.setattr(aiservices, "_call_http_vision", fake_http)
    with pytest.raises(aiservices.AIError, match="non-JSON"):
        aiservices.analyze_vision("gemini", "auto:fast", _jpeg_bytes(), "PASS 1", {})


def test_a_busy_database_is_waited_out(monkeypatch):
    tries = []

    def write():
        tries.append(1)
        if len(tries) < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    monkeypatch.setattr(advision, "DB_RETRY_PAUSE_S", 0.01)
    assert advision._retry_locked(write) == "ok"
    assert len(tries) == 3


def test_other_database_errors_are_not_retried(monkeypatch):
    tries = []

    def write():
        tries.append(1)
        raise sqlite3.OperationalError("no such table: nope")

    with pytest.raises(sqlite3.OperationalError):
        advision._retry_locked(write)
    assert len(tries) == 1


def test_a_long_transaction_names_its_holder(monkeypatch, caplog):
    # The 2026-12-16 lock had no culprit in the log. The next one will.
    monkeypatch.setattr(db, "SLOW_TX_S", 0.0)
    with caplog.at_level("WARNING", logger="couchelephant.db"):
        with db.tx() as c:
            c.execute("SELECT 1")
            time.sleep(0.01)
    assert any("held the database" in r.getMessage() and "test_ai_long_recordings" in r.getMessage()
               for r in caplog.records)


def test_a_lone_ad_tile_gets_no_edge_check(monkeypatch):
    # A banner over the program fooled Pass 1 on single tiles; each cost a call.
    rec_id = _setup("u-lone", 1800.0)
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 1800.0)
    monkeypatch.setattr(advision, "_extract_frames", _frames_for)
    seen = []
    monkeypatch.setattr(aiservices, "analyze_vision", _tiles_oracle([(600, 615), (900, 1020)], seen))
    assert advision._run_next(now=1_700_001_000) is True
    assert sum("PASS 2" in p for *_, p in seen) == 1
    rows = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ?", (rec_id,))
    assert _near([(r["start_s"], r["end_s"]) for r in rows], [(900, 1020)])
    assert recorder.get(rec_id)["ads_ai_state"] == "done"


def _live_rec(uid, monkeypatch, length):
    """A recording in progress whose file holds length[0] seconds."""
    _setup(uid, length[0])
    db.set_setting("adskip_ai_live", "1")
    with db.tx() as c:
        c.execute("UPDATE recordings SET kind = 'recording', state = 'recording' WHERE uid = ?", (uid,))
    monkeypatch.setattr(recorder, "view_info", lambda u: {"seconds": length[0]})
    return db.one("SELECT id FROM recordings WHERE uid = ?", (uid,))["id"]


def test_a_check_that_ends_inside_a_break_looks_again_soon(monkeypatch):
    # Skip ad came 3 to 10 minutes after live breaks ended (2026-12-16): a
    # check that ends inside a break now looks again in 2.5 minutes.
    length = [900.0]
    rec_id = _live_rec("u-open", monkeypatch, length)
    monkeypatch.setattr(advision, "_extract_frames", _frames_for)
    monkeypatch.setattr(aiservices, "analyze_vision", _tiles_oracle([(700, 1000)]))
    assert advision._run_next(now=1_700_001_000, lane="live") is True    # 0..840, ends in the break
    assert advision._break_open(rec_id) is True
    length[0] = 900.0 + 100     # 100 s more: not yet
    assert advision._next_live_candidate() is None
    length[0] = 900.0 + 160     # 2.5 minutes more: look again
    cand = advision._next_live_candidate()
    assert cand is not None and cand[1] == 840.0
    assert advision._run_next(now=1_700_001_200, lane="live") is True
    rows = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? AND source = 'ai'", (rec_id,))
    assert _near([(r["start_s"], r["end_s"]) for r in rows], [(700, 1000)], tol=20)


def test_a_standard_break_that_ended_starts_a_check(monkeypatch):
    length = [900.0]
    rec_id = _live_rec("u-std-end", monkeypatch, length)
    monkeypatch.setattr(advision, "_extract_frames", _frames_for)
    monkeypatch.setattr(aiservices, "analyze_vision", _tiles_oracle([]))
    assert advision._run_next(now=1_700_001_000, lane="live") is True    # 0..840, no break
    length[0] = 900.0 + 200
    assert advision._next_live_candidate() is None      # 200 s is less than a regular check
    adskip._store(rec_id, [(880.0, 980.0)], final=False, source="comskip")
    cand = advision._next_live_candidate()
    assert cand is not None and cand[1:] == (840.0, 1040.0)


def test_a_watched_recording_is_checked_in_short_pieces(monkeypatch):
    length = [900.0]
    rec_id = _live_rec("u-watched", monkeypatch, length)
    monkeypatch.setattr(advision, "_extract_frames", _frames_for)
    monkeypatch.setattr(aiservices, "analyze_vision", _tiles_oracle([]))
    assert advision._run_next(now=1_700_001_000, lane="live") is True    # 0..840
    length[0] = 900.0 + 300
    assert advision._next_live_candidate() is None      # nobody watching: 12-minute pieces
    recorder.watching(rec_id, 500.0)
    cand = advision._next_live_candidate()
    assert cand is not None and cand[1:] == (840.0, 1140.0)


def test_a_piece_that_timed_out_is_read_once_more(monkeypatch):
    rec_id = _setup("u-slow", 1800.0)
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 1800.0)
    tries = {}

    def slow_once(rid, path, t0, dur, step_s, *, nokey=True):
        tries[(t0, nokey)] = tries.get((t0, nokey), 0) + 1
        if nokey and t0 == 720.0 and tries[(t0, nokey)] == 1:
            raise RuntimeError("ffmpeg frame extraction timed out")
        return _frames_for(rid, path, t0, dur, step_s)

    monkeypatch.setattr(advision, "_extract_frames", slow_once)
    seen = []
    monkeypatch.setattr(aiservices, "analyze_vision", _tiles_oracle([(900, 1020)], seen))
    assert advision._run_next(now=1_700_001_000) is True
    assert tries[(720.0, True)] == 2
    rows = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ?", (rec_id,))
    assert _near([(r["start_s"], r["end_s"]) for r in rows], [(900, 1020)])
