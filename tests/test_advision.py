"""Tests for two-pass AI vision commercial detection, backfill, and handover coordination."""
import io
import os
import sys
import threading
import time

import pytest
from PIL import Image

from app import adskip, advision, aiservices, db, handover, library, recorder
from app.plexrec import audiomap, switch
from tests.test_recorder import _until


def _jpeg_bytes(color=(30, 90, 160), size=(240, 135)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _mjpeg_stream(count: int, color=(30, 90, 160)) -> bytes:
    return b"".join(_jpeg_bytes(color=color) for _ in range(count))


@pytest.fixture(autouse=True)
def _advision_cleanup():
    yield
    advision.shutdown()


def _add_provider(
    provider_id="gemini",
    api_key="test-key",
    base_url="",
    cli_path="",
    daily_in=0,
    daily_out=0,
):
    aiservices.save_provider(
        provider_id,
        api_key=api_key,
        base_url=base_url,
        cli_path=cli_path,
        daily_tokens_in_limit=daily_in,
        daily_tokens_out_limit=daily_out,
    )


def _insert_recording(
    *,
    uid="u-ai-1",
    kind="recording",
    state="finished",
    recorded_by="couchelephant",
    title="Show A",
    show_title="Show A",
    section="shows",
    ptype="episode",
    library_path=None,
    plex_path=None,
    ads_final=1,
    ads_ai_state=None,
    ads_ai_tried_at=None,
    ads_ai_error=None,
    ended_at=1_700_000_000,
) -> int:
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, title, show_title, section, ptype, "
            "library_path, plex_path, ads_final, ads_ai_state, ads_ai_tried_at, ads_ai_error, "
            "begins_at, ends_at, starts_at, stops_at, started_at, ended_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid, kind, state, recorded_by, title, show_title, section, ptype,
                library_path, plex_path, ads_final, ads_ai_state, ads_ai_tried_at, ads_ai_error,
                ended_at - 1800, ended_at, ended_at - 1860, ended_at + 60,
                ended_at - 1800, ended_at, now, now,
            ),
        )
        return c.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_build_sheet_and_pair_sheet_dimensions():
    frames = [_jpeg_bytes(color=(i * 4 % 255, 80, 120)) for i in range(48)]
    sheet = advision.build_sheet(frames, start_s=0, step_s=15, cols=6, title="Test Show")
    with Image.open(io.BytesIO(sheet)) as im:
        assert im.format == "JPEG"
        assert im.size == (1468, 1142)

    pair = advision.build_pair_sheet(
        [_jpeg_bytes() for _ in range(20)],
        start_t0=800,
        end_frames=[_jpeg_bytes() for _ in range(20)],
        end_t0=940,
        step_s=2,
        cols=5,
        title="Candidate 820..960",
    )
    with Image.open(io.BytesIO(pair)) as im:
        assert im.format == "JPEG"
        assert im.size[0] > 1000 and im.size[1] > 500


def test_two_pass_pipeline_stitches_sheets_unions_comskip_expands_and_swaps(tmp_path, monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_recorded_model", "auto:fast")

    rec_id = _insert_recording(uid="u-two-pass", ads_final=1)
    src = recorder.broadcast_path("u-two-pass")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"fake-ts")

    # Seed baseline comskip breaks: one real (120..210) and one false positive (300..360).
    adskip._store(rec_id, [(120.0, 210.0), (300.0, 360.0)], final=True, source="comskip")
    row_src = db.one("SELECT source FROM ad_breaks WHERE recording_id = ? ORDER BY start_s LIMIT 1", (rec_id,))
    assert row_src["source"] == "comskip"

    # Duration is 1200s (2 Pass-1 sheets: 0..720 and 720..1200 at step 15s).
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 1200.0)

    extract_calls = []

    def fake_extract(rid, path, t0, dur, step_s, *, nokey=True):
        extract_calls.append((rid, t0, dur, step_s, nokey))
        n = max(1, min(48, int(round(dur / step_s))))
        return [_jpeg_bytes() for _ in range(n)]

    monkeypatch.setattr(advision, "_extract_frames", fake_extract)

    vision_calls = []

    def fake_analyze(provider_id, chosen_model, image_bytes, prompt, schema, role="fast", timeout=90.0):
        vision_calls.append((provider_id, chosen_model, role, prompt))
        if "PASS 1" in prompt:
            if "0..720" in prompt or "0s to 720s" in prompt or "00:00" in prompt and "12:00" in prompt:
                return {
                    "breaks": [
                        {"start_s": 700, "end_s": 720, "continues_left": False, "continues_right": True},
                    ]
                }
            return {
                "breaks": [
                    {"start_s": 720, "end_s": 810, "continues_left": True, "continues_right": False},
                ]
            }
        if "EXPAND" in prompt:
            if "LEFT" in prompt:
                return {"edge_s": 680.0, "still_in_ad": False}
            return {"edge_s": 830.0, "still_in_ad": False}
        # Pass 2 pair sheet:
        if "300" in prompt and "360" in prompt:
            return {
                "is_ad": False,
                "start_s": 300.0,
                "end_s": 360.0,
                "needs_expand_left": False,
                "needs_expand_right": False,
            }
        if "120" in prompt and "210" in prompt:
            return {
                "is_ad": True,
                "start_s": 118.0,
                "end_s": 212.0,
                "needs_expand_left": False,
                "needs_expand_right": False,
            }
        # Stitched candidate 700..810: first pass needs left expansion, final snap locks 682..814.
        if "680" in prompt:
            return {
                "is_ad": True,
                "start_s": 682.0,
                "end_s": 814.0,
                "needs_expand_left": False,
                "needs_expand_right": False,
            }
        return {
            "is_ad": True,
            "start_s": 700.0,
            "end_s": 810.0,
            "needs_expand_left": True,
            "needs_expand_right": False,
        }

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)

    processed = advision._run_next(now=1_700_001_000)
    assert processed is True

    rows = db.query(
        "SELECT start_s, end_s, final, source FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rec_id,),
    )
    assert [(r["start_s"], r["end_s"], r["final"], r["source"]) for r in rows] == [
        (118.0, 212.0, 1, "ai"),
        (682.0, 814.0, 1, "ai"),
    ]
    rec = recorder.get(rec_id)
    assert rec["ads_ai_state"] == "done"
    assert rec["ads_ai_error"] is None
    assert all(role == "fast" for _, _, role, _ in vision_calls)
    # Pass 1 used nokey=True, Pass 2 and expand used nokey=False.
    assert any(nokey for *_, nokey in extract_calls)
    assert any(not nokey for *_, nokey in extract_calls)


def test_sanity_guardrails_and_crash_isolation_preserve_comskip(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")

    # 1. >55% commercial ratio rejected, comskip breaks preserved.
    rec1 = _insert_recording(uid="u-ratio", ads_final=1, ended_at=1_700_000_200)
    src1 = recorder.broadcast_path("u-ratio")
    os.makedirs(os.path.dirname(src1), exist_ok=True)
    with open(src1, "wb") as f:
        f.write(b"ts")
    adskip._store(rec1, [(100.0, 200.0)], final=True, source="comskip")

    # 2. Malformed / RuntimeError in vision call also preserves comskip breaks and doesn't kill worker.
    rec2 = _insert_recording(uid="u-err", ads_final=1, ended_at=1_700_000_100)
    src2 = recorder.broadcast_path("u-err")
    os.makedirs(os.path.dirname(src2), exist_ok=True)
    with open(src2, "wb") as f:
        f.write(b"ts")
    adskip._store(rec2, [(50.0, 120.0)], final=True, source="comskip")

    monkeypatch.setattr(advision, "_probe_duration", lambda s: 600.0)
    monkeypatch.setattr(
        advision,
        "_extract_frames",
        lambda rid, path, t0, dur, step_s, *, nokey=True: [_jpeg_bytes() for _ in range(10)],
    )

    def fake_analyze(provider_id, chosen_model, image_bytes, prompt, schema, role="fast", timeout=90.0):
        if "u-err" in prompt or "Show" in prompt:
            # First recording processed (newest ended_at=1_700_000_200) is rec1, second is rec2.
            pass
        if "REC_ERR" in prompt:
            raise RuntimeError("boom inside vision")
        if "PASS 1" in prompt:
            return {
                "breaks": [
                    {"start_s": 0, "end_s": 400, "continues_left": False, "continues_right": False},
                ]
            }
        return {
            "is_ad": True,
            "start_s": 0.0,
            "end_s": 400.0,  # 400 / 600 = 66.7% > 55%
            "needs_expand_left": False,
            "needs_expand_right": False,
        }

    with db.tx() as c:
        c.execute("UPDATE recordings SET title = 'REC_ERR' WHERE id = ?", (rec2,))

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)

    # First run fails on ratio guardrail -> comskip untouched, marked failed.
    advision._run_next(now=1_700_001_000)
    assert recorder.get(rec1)["ads_ai_state"] == "failed"
    r1_breaks = db.query("SELECT start_s, end_s, source FROM ad_breaks WHERE recording_id = ?", (rec1,))
    assert [(r["start_s"], r["end_s"], r["source"]) for r in r1_breaks] == [(100.0, 200.0, "comskip")]

    # Second run raises RuntimeError -> comskip untouched, marked failed, tick() never raises.
    advision._run_next(now=1_700_001_005)
    assert recorder.get(rec2)["ads_ai_state"] == "failed"
    r2_breaks = db.query("SELECT start_s, end_s, source FROM ad_breaks WHERE recording_id = ?", (rec2,))
    assert [(r["start_s"], r["end_s"], r["source"]) for r in r2_breaks] == [(50.0, 120.0, "comskip")]

    # Even if _run_next itself raises unexpectedly, tick() catches everything.
    monkeypatch.setattr(advision, "_has_work", lambda: (_ for _ in ()).throw(RuntimeError("tick boom")))
    advision.tick(now=1_700_001_010)


def test_handover_and_library_do_not_wait_on_ai_state_but_wait_on_ffmpeg_busy(tmp_path, monkeypatch):
    # Configure Plex + handover folders so handover.due() considers finished recordings.
    db.set_setting("recorder_shows_folder", "TV")
    db.set_setting("recorder_shows_section", "2")
    monkeypatch.setattr(handover, "plex_connected", lambda: True)

    rec_q = _insert_recording(uid="u-q", ads_final=1, ads_ai_state="queued")
    rec_f = _insert_recording(uid="u-f", ads_final=1, ads_ai_state="failed")

    due_ids = {r["id"] for r in handover.due(int(time.time()) + 3600)}
    assert rec_q in due_ids and rec_f in due_ids

    # For library.ready(), broadcast.ts must exist and Plex handover must be off by config.
    src_q = recorder.broadcast_path("u-q")
    os.makedirs(os.path.dirname(src_q), exist_ok=True)
    with open(src_q, "wb") as f:
        f.write(b"ts")
    monkeypatch.setattr(library, "off_by_config", lambda r: True)
    now = int(time.time()) + 3600
    assert library.ready(recorder.get(rec_q), now) is True

    # Simulate ffmpeg actively reading rec_q.
    with advision._reading_file(rec_q):
        assert advision.busy(rec_q) is True
        assert rec_q not in {r["id"] for r in handover.due(now)}
        assert rec_f in {r["id"] for r in handover.due(now)}
        assert library.ready(recorder.get(rec_q), now) is False
    assert advision.busy(rec_q) is False

    # Verify advision resolves library_path after move when broadcast.ts is gone.
    lib_file = str(tmp_path / "Show A - S01E01.ts")
    with open(lib_file, "wb") as f:
        f.write(b"moved-ts")
    rec_lib = _insert_recording(uid="u-lib", state="finished", library_path=lib_file)
    assert advision._source_path(recorder.get(rec_lib)) == lib_file


def test_plex_recording_scanned_from_plex_path_and_switch_resets_ads_ai_state(tmp_path, monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")

    plex_file = str(tmp_path / "Plex Show - S01E01.ts")
    with open(plex_file, "wb") as f:
        f.write(b"plex-ts")

    rec_id = _insert_recording(
        uid="u-plex-rec",
        recorded_by="plex",
        state="in_plex",
        plex_path=plex_file,
        ads_final=1,
        ads_ai_state="done",
    )
    assert advision._source_path(recorder.get(rec_id)) == plex_file

    # map_breaks resets ads_ai_state=None when map is non-identity.
    adskip._store(rec_id, [(100.0, 180.0)], final=True, source="ai")
    amap = audiomap.AudioMap([(0.0, 200.0, 10.0)], True)
    switch.map_breaks(rec_id, amap)
    assert recorder.get(rec_id)["ads_ai_state"] is None

    # recheck resets ads_ai_state=None when Plex replaces the final file with no copy on disk.
    with db.tx() as c:
        c.execute(
            "UPDATE recordings SET ads_ai_state = 'done', plex_switched_at = ?, "
            "plex_final_stat = ? WHERE id = ?",
            (1_700_000_000, '{"size": 1, "mtime": 1, "since": 1700000000}', rec_id),
        )
    switch.recheck(recorder.get(rec_id), now=1_700_000_100)
    assert recorder.get(rec_id)["ads_ai_state"] is None


def test_live_ai_runs_on_recordings_and_live_tv_using_live_provider(monkeypatch):
    """Live TV is checked too (owner, 2026-12-16: the standard detector found 1
    of 3 breaks on a live session the AI was never shown)."""
    _add_provider("gemini", api_key="key-rec")
    _add_provider("openai", api_key="key-live")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_live", "1")
    db.set_setting("adskip_ai_live_provider", "openai")
    db.set_setting("adskip_ai_live_model", "gpt-5-mini")

    live_tv_id = _insert_recording(uid="u-live-tv", kind="live", state="recording", ads_final=0)
    live_rec_id = _insert_recording(uid="u-live-rec", kind="recording", state="recording", ads_final=0)
    for uid in ("u-live-tv", "u-live-rec"):
        p = recorder.broadcast_path(uid)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"live-ts")

    # Seed an earlier settled break that must not be wiped by live AI chunk merge.
    adskip._store(live_rec_id, [(60.0, 150.0)], final=False, source="comskip")

    # File is at 900s -> settled frontier is 900 - 60 = 840s (>= 720s chunk).
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 900.0)
    monkeypatch.setattr(
        advision,
        "_extract_frames",
        lambda rid, path, t0, dur, step_s, *, nokey=True: [_jpeg_bytes() for _ in range(10)],
    )

    used_providers = []

    def fake_analyze(provider_id, chosen_model, image_bytes, prompt, schema, role="fast", timeout=90.0):
        used_providers.append((provider_id, chosen_model, role))
        if "PASS 1" in prompt:
            return {
                "breaks": [
                    {"start_s": 400, "end_s": 500, "continues_left": False, "continues_right": False},
                ]
            }
        return {
            "is_ad": True,
            "start_s": 402.0,
            "end_s": 504.0,
            "needs_expand_left": False,
            "needs_expand_right": False,
        }

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)

    assert advision._run_next(now=1_700_001_000) is True
    assert advision._run_next(now=1_700_001_001) is True
    # Both ran, using openai / gpt-5-mini / role="fast".
    assert used_providers
    assert all(p == "openai" and m == "gpt-5-mini" and r == "fast" for p, m, r in used_providers)
    tv = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ?", (live_tv_id,))
    assert [(r["start_s"], r["end_s"]) for r in tv] == [(402.0, 504.0)]
    got = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? ORDER BY start_s", (live_rec_id,))
    # The AI checked 0 to 840 s and its answer replaces the standard break there.
    assert [(r["start_s"], r["end_s"]) for r in got] == [(402.0, 504.0)]

    # Nothing more until another piece has settled.
    assert advision._run_next(now=1_700_001_005) is False


def test_backfill_helpers_and_midnight_rollover_auto_backfill(monkeypatch):
    _add_provider("gemini", api_key="key-123", daily_in=100)
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_auto_backfill_failed", "1")

    day1 = 1_700_000_000  # 2023-11-14 UTC
    day2 = day1 + 86400   # next UTC day

    r_skip = _insert_recording(uid="u-skip", ads_ai_state="skipped")
    r_fail = _insert_recording(
        uid="u-fail-limit",
        ads_ai_state="failed",
        ads_ai_tried_at=day1,
        ads_ai_error="Daily token limit reached",
    )
    r_done = _insert_recording(uid="u-done", ads_ai_state="done")

    assert advision.backfill_counts() == {"existing": 1, "failed": 1, "queued": 0}
    assert advision.queue_backfill("existing") == 1
    assert recorder.get(r_skip)["ads_ai_state"] == "queued"
    assert advision.backfill_counts() == {"existing": 0, "failed": 1, "queued": 1}

    assert advision.queue_recording(r_done) is True
    assert recorder.get(r_done)["ads_ai_state"] == "queued"
    assert advision.queue_recording(999999) is False

    assert advision.queue_backfill("failed") == 1
    assert recorder.get(r_fail)["ads_ai_state"] == "queued"

    # Re-mark r_fail as failed from day1 to test midnight rollover auto-backfill.
    recorder._set(r_fail, ads_ai_state="failed", ads_ai_tried_at=day1, ads_ai_error="Daily token limit reached")

    # Midnight rollover clears limit-failed recordings to 'queued' when auto-backfill is enabled.
    auth_checks = []
    monkeypatch.setattr(aiservices, "check_auth", lambda pid: (auth_checks.append(pid), {"auth_state": "ready"})[1])
    monkeypatch.setattr(advision, "_start_worker", lambda: None)
    advision.tick(now=day2)
    assert recorder.get(r_fail)["ads_ai_state"] == "queued"
    assert "gemini" in auth_checks


def test_cli_sequential_vs_http_concurrent_and_two_step_expand(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    _add_provider("cli_claude", cli_path="/usr/bin/true")
    monkeypatch.setattr(aiservices, "_find_cli_binary", lambda pid, cp="": "/usr/bin/true")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")

    rec_id = _insert_recording(uid="u-conc", ads_final=1)
    src = recorder.broadcast_path("u-conc")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts")

    monkeypatch.setattr(advision, "_probe_duration", lambda s: 1800.0)  # 3 Pass 1 sheets
    monkeypatch.setattr(
        advision,
        "_extract_frames",
        lambda rid, path, t0, dur, step_s, *, nokey=True: [_jpeg_bytes() for _ in range(10)],
    )

    active = 0
    peak = 0
    lock = threading.Lock()
    expand_calls = []

    def fake_analyze(provider_id, chosen_model, image_bytes, prompt, schema, role="fast", timeout=90.0):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.03)
            if "PASS 1" in prompt:
                if "0..720" in prompt:
                    return {"breaks": [{"start_s": 300, "end_s": 400, "continues_left": False, "continues_right": False}]}
                return {"breaks": []}
            if "EXPAND LEFT" in prompt:
                expand_calls.append(prompt)
                if len(expand_calls) == 1:
                    return {"edge_s": 190.0, "still_in_ad": True}
                return {"edge_s": 140.0, "still_in_ad": False}
            if len(expand_calls) >= 2:
                return {"is_ad": True, "start_s": 142.0, "end_s": 402.0, "needs_expand_left": False, "needs_expand_right": False}
            return {"is_ad": True, "start_s": 300.0, "end_s": 400.0, "needs_expand_left": True, "needs_expand_right": False}
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)

    # HTTP provider allows up to 3 concurrent calls during Pass 1 (3 sheets).
    breaks = advision.scan_recording(recorder.get(rec_id))
    assert breaks == [(142.0, 402.0)]
    assert len(expand_calls) == 2
    assert peak >= 2

    # CLI provider runs strictly sequentially (max_workers=1).
    db.set_setting("adskip_ai_recorded_provider", "cli_claude")
    active = 0
    peak = 0
    expand_calls.clear()
    advision.scan_recording(recorder.get(rec_id))
    assert peak == 1


def test_live_same_provider_and_extract_frames_busy_tracking(tmp_path, monkeypatch):
    _add_provider("gemini", api_key="key-rec")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_recorded_model", "gemini-4-carbon-medium")
    db.set_setting("adskip_ai_live", "1")
    db.set_setting("adskip_ai_live_provider", "same")
    db.set_setting("adskip_ai_live_model", "auto:fast")

    assert advision._provider_for(is_live=True) == ("gemini", "gemini-4-carbon-medium")

    # Fake ffmpeg script that logs argv, sleeps briefly so busy(rec_id) is observable, and outputs 2 JPEGs.
    log_file = tmp_path / "ff_args.txt"
    jpg_hex = _mjpeg_stream(2).hex()
    fake_ff = tmp_path / "fake_ff.py"
    fake_ff.write_text(
        "import sys, time\n"
        f"open({str(log_file)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "time.sleep(0.08)\n"
        f"sys.stdout.buffer.write(bytes.fromhex({jpg_hex!r}))\n"
    )
    wrapper = tmp_path / "ffmpeg"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake_ff} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setattr(recorder, "FFMPEG", str(wrapper))

    rec_id = _insert_recording(uid="u-ff", ads_final=1)
    src = recorder.broadcast_path("u-ff")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts")

    observed_busy = []
    done_ev = threading.Event()

    def _run():
        try:
            frames = advision._extract_frames(rec_id, src, 0, 30, 15, nokey=True)
            assert len(frames) == 2
        finally:
            done_ev.set()

    t = threading.Thread(target=_run)
    t.start()
    _until(lambda: advision.busy(rec_id) or done_ev.is_set(), seconds=5)
    observed_busy.append(advision.busy(rec_id))
    t.join(timeout=5)
    assert any(observed_busy)
    assert advision.busy(rec_id) is False

    frames_exact = advision._extract_frames(rec_id, src, 10, 20, 2, nokey=False)
    assert len(frames_exact) == 2

    lines = log_file.read_text().splitlines()
    assert "-skip_frame nokey" in lines[0]
    assert "-skip_frame nokey" not in lines[1]


def test_adskip_tick_wakes_advision_worker_and_shutdown_stops_cleanly(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")

    rec_id = _insert_recording(uid="u-tick", ads_final=1)
    src = recorder.broadcast_path("u-tick")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts")

    monkeypatch.setattr(advision, "_probe_duration", lambda s: 600.0)
    monkeypatch.setattr(
        advision,
        "_extract_frames",
        lambda rid, path, t0, dur, step_s, *, nokey=True: [_jpeg_bytes() for _ in range(10)],
    )
    monkeypatch.setattr(aiservices, "check_auth", lambda pid: {"auth_state": "ready"})
    monkeypatch.setattr(
        aiservices,
        "analyze_vision",
        lambda pid, model, img, prompt, schema, role="fast", timeout=90.0: (
            {"breaks": [{"start_s": 100, "end_s": 200, "continues_left": False, "continues_right": False}]}
            if "PASS 1" in prompt
            else {"is_ad": True, "start_s": 102.0, "end_s": 198.0, "needs_expand_left": False, "needs_expand_right": False}
        ),
    )

    adskip.tick(now=1_700_002_000)
    _until(lambda: recorder.get(rec_id)["ads_ai_state"] == "done", seconds=10)
    advision.shutdown()
    assert advision._worker is None


def test_scan_recording_reresolves_source_after_move_between_passes(tmp_path, monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")

    rec_id = _insert_recording(uid="u-move-mid", ads_final=1)
    src = recorder.broadcast_path("u-move-mid")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"broadcast-ts")

    lib_file = str(tmp_path / "Show A - S01E01.ts")
    monkeypatch.setattr(advision, "_probe_duration", lambda s: 600.0)

    seen_paths = []

    def fake_extract(rid, path, t0, dur, step_s, *, nokey=True):
        assert os.path.isfile(path)
        seen_paths.append((nokey, path))
        return [_jpeg_bytes() for _ in range(10)]

    monkeypatch.setattr(advision, "_extract_frames", fake_extract)

    def fake_analyze(provider_id, chosen_model, image_bytes, prompt, schema, role="fast", timeout=90.0):
        if "PASS 1" in prompt:
            # Simulate library/handover moving broadcast.ts while Pass 1 AI call is running.
            with open(lib_file, "wb") as f:
                f.write(b"moved-ts")
            recorder._set(rec_id, library_path=lib_file)
            os.remove(src)
            return {
                "breaks": [
                    {"start_s": 120, "end_s": 210, "continues_left": False, "continues_right": False},
                ]
            }
        return {
            "is_ad": True,
            "start_s": 118.0,
            "end_s": 212.0,
            "needs_expand_left": False,
            "needs_expand_right": False,
        }

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)

    assert advision._run_next(now=1_700_003_000) is True
    assert seen_paths[0] == (True, src)
    assert any(not nokey and p == lib_file for nokey, p in seen_paths)
    assert recorder.get(rec_id)["ads_ai_state"] == "done"
    rows = db.query("SELECT start_s, end_s, source FROM ad_breaks WHERE recording_id = ?", (rec_id,))
    assert [(r["start_s"], r["end_s"], r["source"]) for r in rows] == [(118.0, 212.0, "ai")]


def test_shutdown_interruption_keeps_state_and_timed_out_join_preserves_stopping(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")

    r_null = _insert_recording(uid="u-int-null", ads_final=1, ads_ai_state=None)
    r_queued = _insert_recording(uid="u-int-q", ads_final=1, ads_ai_state="queued")

    def interrupt_and_raise(rec, *, live_window=None):
        advision._stopping.set()
        raise RuntimeError("ffmpeg killed on shutdown")

    monkeypatch.setattr(advision, "scan_recording", interrupt_and_raise)

    advision._process_finished(recorder.get(r_null), now=1_700_004_000)
    assert recorder.get(r_null)["ads_ai_state"] is None
    assert recorder.get(r_null)["ads_ai_error"] is None

    advision._process_finished(recorder.get(r_queued), now=1_700_004_005)
    assert recorder.get(r_queued)["ads_ai_state"] == "queued"
    assert recorder.get(r_queued)["ads_ai_error"] is None

    # Reset _stopping and verify shutdown() does not clear _stopping if join() times out on an active worker.
    advision._stopping.clear()

    class StubAliveWorker:
        def is_alive(self):
            return True

        def join(self, timeout=None):
            pass

    advision._worker = StubAliveWorker()
    advision.shutdown()
    assert advision._stopping.is_set() is True
    assert advision._worker is not None

    # Once worker reports dead, shutdown() clears both _stopping and _worker cleanly.
    advision._worker.is_alive = lambda: False
    advision.shutdown()
    assert advision._stopping.is_set() is False
    assert advision._worker is None


def test_process_live_preserves_future_comskip_hints_past_win_end(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_live", "1")
    db.set_setting("adskip_ai_live_provider", "gemini")

    rec_id = _insert_recording(uid="u-live-hints", kind="recording", state="recording", ads_final=0)
    adskip._store(rec_id, [(60.0, 150.0), (950.0, 1040.0)], final=False, source="comskip")
    monkeypatch.setattr(advision, "scan_recording", lambda rec, live_window=None: [(402.0, 504.0)])

    advision._process_live(recorder.get(rec_id), 0.0, 840.0, now=1_700_005_000)

    assert advision.live_frontier(rec_id) == 840.0
    rows = db.query(
        "SELECT start_s, end_s, source FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rec_id,),
    )
    # Inside the checked piece the AI's answer replaces the standard
    # detector's (60-150 was not an ad to the AI); past it, the standard
    # break stays, still labeled as the standard detector's.
    assert [(r["start_s"], r["end_s"], r["source"]) for r in rows] == [
        (402.0, 504.0, "ai"),
        (950.0, 1040.0, "comskip"),
    ]


def test_stitch_pass1_skips_degenerate_first_item():
    sheets = [
        (
            0.0,
            720.0,
            [{"start_s": 700.0, "end_s": 720.0, "continues_left": False, "continues_right": True}],
        ),
        (
            720.0,
            1440.0,
            [
                {"start_s": 730.0, "end_s": 730.0, "continues_left": False, "continues_right": False},
                {"start_s": 720.0, "end_s": 810.0, "continues_left": True, "continues_right": False},
            ],
        ),
    ]
    assert advision._stitch_pass1(sheets, step_s=15) == [(700.0, 810.0)]


def test_tick_skips_has_work_when_worker_alive_and_live_prefers_view_info(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_live", "1")
    db.set_setting("adskip_ai_live_provider", "gemini")

    # 1. tick() skips _has_work() while worker is alive.
    class _AliveWorker:
        def is_alive(self):
            return True

        def join(self, timeout=None):
            pass

    has_work_calls = 0

    def _counting_has_work():
        nonlocal has_work_calls
        has_work_calls += 1
        return False

    monkeypatch.setattr(advision, "_has_work", _counting_has_work)
    monkeypatch.setattr(advision, "_last_auth_check", 1_700_005_000)
    monkeypatch.setattr(advision, "_worker", _AliveWorker())
    try:
        advision.tick(now=1_700_005_010)
        assert has_work_calls == 0
    finally:
        advision._worker = None

    # 2. _next_live_candidate() reads recorder.view_info() before _probe_duration().
    rec_id = _insert_recording(uid="u-live-vi", kind="recording", state="recording", ads_final=0)
    src = recorder.broadcast_path("u-live-vi")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts")

    probe_calls = 0

    def _counting_probe(path):
        nonlocal probe_calls
        probe_calls += 1
        return 900.0

    monkeypatch.setattr(advision, "_probe_duration", _counting_probe)
    monkeypatch.setattr(recorder, "view_info", lambda uid: {"seconds": 900.0, "complete": False, "segments": 90})
    cand = advision._next_live_candidate()
    assert cand is not None and cand[0]["id"] == rec_id and cand[1:] == (0.0, 840.0)
    assert probe_calls == 0

    # Fallback to _probe_duration when view_info returns 0.
    monkeypatch.setattr(recorder, "view_info", lambda uid: {"seconds": 0.0, "complete": False, "segments": 0})
    cand2 = advision._next_live_candidate()
    assert cand2 is not None and cand2[0]["id"] == rec_id and cand2[1:] == (0.0, 840.0)
    assert probe_calls == 1


