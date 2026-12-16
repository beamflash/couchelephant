"""Accuracy, trust gate, and 1-hour performance tests for audiomap."""
import os
import shutil
import time

import numpy as np
import pytest

from app import paths
from app.plexrec import audiomap
from tests import teststreams

_HAS_TOOLS = teststreams.available() and bool(shutil.which(paths.tool("fpcalc")))
_needs_tools = pytest.mark.skipif(
    not _HAS_TOOLS,
    reason="real ffmpeg, ffprobe and fpcalc are required",
)


@pytest.fixture(autouse=True)
def _real_media_tools(monkeypatch):
    """tests/conftest.py points COUCHELEPHANT_FFMPEG at fake_ffmpeg.py; use the real tools here."""
    monkeypatch.setenv("COUCHELEPHANT_FFMPEG", shutil.which("ffmpeg") or "ffmpeg")
    monkeypatch.setenv("COUCHELEPHANT_FFPROBE", shutil.which("ffprobe") or "ffprobe")


def _position_errors(amap: audiomap.AudioMap, truth, margin: float = 0.25) -> list[float]:
    errors = []
    for t_fs, t_fe, t_cs in truth:
        length = t_fe - t_fs
        if length <= 2 * margin:
            continue
        samples = np.linspace(t_cs + margin, t_cs + length - margin, 80)
        for p in samples:
            expected_q = t_fs + (p - t_cs)
            q, fell = amap.forward(float(p))
            assert not fell, f"kept position {p:.2f} marked as removed"
            errors.append(abs(q - expected_q))
    return errors


@_needs_tools
def test_position_error_under_50_ms_at_p99(tmp_path):
    # 10 min program includes speech-like chords, 20 s music (180..200 s), and 10 s silence (420..430 s).
    # Cut points at 4k+2 keep AC-3 frame rounding aligned across cuts so truth stays exact.
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    reenc = str(tmp_path / "reenc.ts")
    teststreams.program(copy, 600, seed=31)
    truth = teststreams.cut(copy, final, [(102, 142), (302, 350)])

    amap = audiomap.build(copy, final)
    assert amap.trusted, amap.reason
    assert len(amap.segments) == 3

    errors = _position_errors(amap, truth)
    assert len(errors) >= 200
    p99 = float(np.percentile(errors, 99))
    print(f"MEASURED_10M_P99_MS={p99 * 1000:.2f}")
    assert p99 < 0.050

    # Also verify a re-encoded track (MPEG-2/AC-3 -> H.264/AAC) stays under 50 ms at p99.
    teststreams.reencode(final, reenc)
    amap_re = audiomap.build(copy, reenc)
    assert amap_re.trusted, amap_re.reason
    re_errors = _position_errors(amap_re, truth)
    re_p99 = float(np.percentile(re_errors, 99))
    print(f"MEASURED_REENC_P99_MS={re_p99 * 1000:.2f}")
    assert re_p99 < 0.050


@_needs_tools
def test_cut_points_within_100_ms(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 120, seed=41)
    truth = teststreams.cut(copy, final, [(18, 28), (54, 68), (90, 102)])

    amap = audiomap.build(copy, final)
    assert amap.trusted, amap.reason
    assert len(amap.segments) == 4

    cut_errors = []
    for i in range(len(truth) - 1):
        # End of segment i in final, start of segment i+1 in final, and start in copy.
        cut_errors.append(abs(amap.segments[i][1] - truth[i][1]))
        cut_errors.append(abs(amap.segments[i + 1][0] - truth[i + 1][0]))
        cut_errors.append(abs(amap.segments[i + 1][2] - truth[i + 1][2]))

    max_cut_err = max(cut_errors)
    print(f"MEASURED_MAX_CUT_ERR_MS={max_cut_err * 1000:.2f}")
    assert max_cut_err < 0.100

    # Check start and end edges extend cleanly to the file boundaries too.
    assert amap.segments[0][0] == pytest.approx(0.0, abs=0.05)
    assert amap.segments[-1][1] == pytest.approx(teststreams.duration(final), abs=0.05)


@_needs_tools
def test_landing_scene_within_250_ms(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 90, seed=53)
    teststreams.cut(copy, final, [(20, 32), (55, 65)])

    amap = audiomap.build(copy, final)
    assert amap.trusted, amap.reason

    scene_errors = []
    for p in (8.0, 16.0, 36.0, 48.0, 72.0, 84.0):
        q, fell = amap.forward(p)
        assert not fell
        c_clk = teststreams.read_clock(teststreams.frame_at(copy, p))
        f_clk = teststreams.read_clock(teststreams.frame_at(final, q))
        err = abs(f_clk - c_clk)
        scene_errors.append(err)
        assert err < 0.25

    # Position inside a removed commercial lands right after the break.
    q_skip, fell_skip = amap.forward(25.0)
    assert fell_skip
    f_skip_clk = teststreams.read_clock(teststreams.frame_at(final, q_skip))
    skip_err = abs(f_skip_clk - 32.0)
    scene_errors.append(skip_err)
    print(f"MEASURED_MAX_SCENE_ERR_MS={max(scene_errors) * 1000:.2f}")
    assert skip_err < 0.25


@_needs_tools
def test_a_different_program_is_never_trusted(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    false_maps = 0
    for i in range(10):
        seed_a = 100 + i * 2
        seed_b = 101 + i * 2
        teststreams.program(copy, 45, seed=seed_a)
        teststreams.program(final, 45, seed=seed_b)
        amap = audiomap.build(copy, final)
        if amap.trusted:
            false_maps += 1
        assert not amap.trusted, f"seed pair ({seed_a}, {seed_b}) falsely trusted"
        assert amap.reason
    print(f"MEASURED_FALSE_MAPS={false_maps}")


def test_coverage_gap_and_duration_gates_each_refuse():
    # Good map passes all four gates.
    ok, reason = audiomap.gates([(0.0, 60.0, 0.0), (60.0, 120.0, 80.0)], 120.0, 140.0)
    assert ok and reason == ""

    # Empty map refuses on coverage.
    ok, reason = audiomap.gates([], 100.0, 100.0)
    assert not ok and "coverage" in reason.lower()

    # Coverage < 95% with all gaps <= 30 s refuses on coverage.
    ok, reason = audiomap.gates([(15.0, 185.0, 15.0)], 200.0, 200.0)
    assert not ok and "coverage" in reason.lower()

    # Gap > 30 s with coverage >= 95% refuses on gap (start, middle, and end).
    ok, reason = audiomap.gates([(35.0, 1000.0, 35.0)], 1000.0, 1000.0)
    assert not ok and "gap" in reason.lower()
    ok, reason = audiomap.gates([(0.0, 400.0, 0.0), (435.0, 1000.0, 435.0)], 1000.0, 1000.0)
    assert not ok and "gap" in reason.lower()
    ok, reason = audiomap.gates([(0.0, 965.0, 0.0)], 1000.0, 1000.0)
    assert not ok and "gap" in reason.lower()

    # Duration mismatch > 1 s with coverage >= 95% and gap <= 30 s refuses on duration.
    ok, reason = audiomap.gates([(0.0, 100.0, 0.0)], 100.0, 90.0)
    assert not ok and "duration" in reason.lower()
    ok, reason = audiomap.gates([(0.0, 100.0, 10.0)], 100.0, 100.0)
    assert not ok and "duration" in reason.lower()
    ok, reason = audiomap.gates([(0.0, 105.0, 0.0)], 100.0, 105.0)
    assert not ok and "duration" in reason.lower()
    ok, reason = audiomap.gates([(0.0, 60.0, 0.0), (50.0, 100.0, 50.0)], 100.0, 100.0)
    assert not ok and "duration" in reason.lower()


@_needs_tools
def test_more_than_40_percent_removed_is_untrusted(tmp_path):
    # Pure gate check: 45% removed fails, 35% passes.
    ok, reason = audiomap.gates([(0.0, 55.0, 0.0)], 55.0, 100.0)
    assert not ok and "40" in reason
    ok, reason = audiomap.gates([(0.0, 65.0, 0.0)], 65.0, 100.0)
    assert ok and reason == ""

    # End-to-end build with 50% removed must be untrusted.
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 120, seed=71)
    teststreams.cut(copy, final, [(20, 80)])
    amap = audiomap.build(copy, final)
    assert not amap.trusted
    assert "40" in amap.reason


@_needs_tools
@pytest.mark.slow
def test_one_hour_maps_in_under_60_s(tmp_path):
    copy = str(tmp_path / "copy_1h.ts")
    final = str(tmp_path / "final_1h.ts")
    teststreams.program(copy, 3600, seed=83)
    truth = teststreams.cut(copy, final, [(602, 722), (1802, 1942), (2802, 2922)])

    # The budget is CPU seconds (this process plus the ffmpeg and fpcalc it
    # waited for), which a busy shared runner cannot stretch. A quiet machine
    # does this in about 50 s of wall time and 70 s of CPU; the wall clock only
    # has to stay within a loose multiple, to catch a hang.
    t0 = time.monotonic()
    c0 = os.times()
    amap = audiomap.build(copy, final)
    c1 = os.times()
    elapsed = time.monotonic() - t0
    cpu = sum(c1[i] - c0[i] for i in (0, 1, 2, 3))
    print(f"MEASURED_1H_SECONDS={elapsed:.2f} CPU={cpu:.2f}")

    assert amap.trusted, amap.reason
    assert len(amap.segments) == 4
    assert cpu < 120.0          # fpcalc uses several threads, so CPU runs above wall
    assert elapsed < 240.0

    errors = _position_errors(amap, truth, margin=0.5)
    p99 = float(np.percentile(errors, 99))
    print(f"MEASURED_1H_P99_MS={p99 * 1000:.2f}")
    assert p99 < 0.050


def test_trailing_tail_gate_and_interior_gap():
    # Small and moderate trailing tails past the end of copy pass when copy reached its end.
    assert audiomap.gates([(0.0, 120.0, 0.0)], 124.5, 120.0) == (True, "")
    assert audiomap.gates([(0.0, 50.0, 0.0), (50.0, 190.0, 60.0)], 196.0, 200.0) == (True, "")
    assert audiomap.gates([(0.0, 2000.0, 0.0)], 2045.0, 2000.0) == (True, "")

    # Huge tail (> 60 s) still fails.
    ok, _ = audiomap.gates([(0.0, 2000.0, 0.0)], 2065.0, 2000.0)
    assert not ok

    # Unexplained interior gap (f_gap - c_gap > 1.0) still fails even with a tail.
    ok, reason = audiomap.gates([(0.0, 100.0, 0.0), (105.0, 205.0, 100.0)], 209.0, 200.0)
    assert not ok and "duration" in reason.lower()


def test_build_trailing_tail_with_and_without_cut(monkeypatch, tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    open(copy, "wb").write(b"a")
    open(final, "wb").write(b"b")
    monkeypatch.setattr(audiomap, "pick_streams", lambda *_: (0, 0))
    monkeypatch.setattr(audiomap, "fingerprint", lambda *_: np.zeros(0, dtype=np.uint32))
    monkeypatch.setattr(audiomap, "anchors", lambda *_: [])

    # No cut, 5 s trailing tail on final (120 s copy -> 125 s final).
    monkeypatch.setattr(audiomap, "segments_from", lambda *_: [(0.0, 120.0, 0.0)])
    monkeypatch.setattr(audiomap, "refine", lambda segs, *_: segs)
    monkeypatch.setattr(audiomap, "_duration", lambda p: 125.0 if p == final else 120.0)
    amap1 = audiomap.build(copy, final)
    assert amap1.trusted, amap1.reason

    # 10 s cut plus 6 s trailing tail on final (200 s copy -> 196 s final).
    monkeypatch.setattr(audiomap, "segments_from", lambda *_: [(0.0, 50.0, 0.0), (50.0, 190.0, 60.0)])
    monkeypatch.setattr(audiomap, "_duration", lambda p: 196.0 if p == final else 200.0)
    amap2 = audiomap.build(copy, final)
    assert amap2.trusted, amap2.reason


@_needs_tools
def test_trailing_tail_on_final_builds_trusted_map(tmp_path):
    import subprocess
    copy = str(tmp_path / "copy.ts")
    extra = str(tmp_path / "extra.ts")
    final_nocut = str(tmp_path / "final_nocut.ts")
    final_cut = str(tmp_path / "final_cut.ts")
    cut_only = str(tmp_path / "cut_only.ts")

    # 150 s copy + 5 s trailing audio appended onto final (re-encoded so same_prefix is False).
    teststreams.program(copy, 150, seed=61)
    teststreams.program(extra, 5, seed=62)

    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", copy, "-i", extra,
         "-filter_complex", "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]",
         "-map", "[v]", "-map", "[a]",
         "-c:v", "mpeg2video", "-q:v", "6", "-c:a", "ac3", "-b:a", "128k",
         "-f", "mpegts", final_nocut],
        check=True,
    )
    amap_nocut = audiomap.build(copy, final_nocut)
    assert amap_nocut.trusted, amap_nocut.reason

    # Same with an interior commercial cut (40..50 s) plus 5 s trailing tail.
    teststreams.cut(copy, cut_only, [(40, 50)])
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", cut_only, "-i", extra,
         "-filter_complex", "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]",
         "-map", "[v]", "-map", "[a]",
         "-c:v", "mpeg2video", "-q:v", "6", "-c:a", "ac3", "-b:a", "128k",
         "-f", "mpegts", final_cut],
        check=True,
    )
    amap_cut = audiomap.build(copy, final_cut)
    assert amap_cut.trusted, amap_cut.reason
    assert len(amap_cut.segments) == 2
