"""Tests for audio stream picking, chromaprint fingerprints, anchors and segments."""
import shutil
import subprocess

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


def _map_from_files(copy_path: str, final_path: str):
    copy_s, final_s = audiomap.pick_streams(copy_path, final_path)
    copy_fp = audiomap.fingerprint(copy_path, copy_s)
    final_fp = audiomap.fingerprint(final_path, final_s)
    ancs = audiomap.anchors(final_fp, copy_fp)
    return ancs, audiomap.segments_from(ancs)


@_needs_tools
def test_no_cut_is_one_segment(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 30, seed=7)
    shutil.copy2(copy, final)

    ancs, segs = _map_from_files(copy, final)
    assert len(ancs) >= 5
    assert len(segs) == 1
    fs, fe, cs = segs[0]
    assert fs == pytest.approx(0.0, abs=audiomap.STEP)
    assert abs((cs - fs) - 0.0) < audiomap.STEP
    assert fe > 20.0


@_needs_tools
def test_one_cut_is_found_within_a_fingerprint_step(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 35, seed=11)
    truth = teststreams.cut(copy, final, [(12, 18)])

    _, segs = _map_from_files(copy, final)
    assert len(segs) == 2
    for (fs, fe, cs), (t_fs, _, t_cs) in zip(segs, truth):
        assert fs < fe
        assert abs((cs - fs) - (t_cs - t_fs)) < audiomap.STEP
    assert segs[0][1] <= segs[1][0] + 1e-6


@_needs_tools
def test_three_cuts(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 80, seed=7)
    truth = teststreams.cut(copy, final, [(12, 18), (32, 38), (52, 58)])

    _, segs = _map_from_files(copy, final)
    assert len(segs) == 4
    for (fs, fe, cs), (t_fs, _, t_cs) in zip(segs, truth):
        assert fs < fe
        assert abs((cs - fs) - (t_cs - t_fs)) < audiomap.STEP


@_needs_tools
def test_cut_at_the_very_start(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 30, seed=13)
    teststreams.cut(copy, final, [(0, 10)])

    _, segs = _map_from_files(copy, final)
    assert len(segs) == 1
    fs, fe, cs = segs[0]
    assert fs == pytest.approx(0.0, abs=audiomap.STEP)
    assert abs((cs - fs) - 10.0) < audiomap.STEP
    assert fe > 12.0


@_needs_tools
def test_cut_at_the_very_end(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 30, seed=15)
    teststreams.cut(copy, final, [(20, 30)])

    _, segs = _map_from_files(copy, final)
    assert len(segs) == 1
    fs, fe, cs = segs[0]
    assert fs == pytest.approx(0.0, abs=audiomap.STEP)
    assert abs((cs - fs) - 0.0) < audiomap.STEP
    assert fe <= 20.5


@_needs_tools
def test_a_reencoded_track_still_anchors(tmp_path):
    copy = str(tmp_path / "copy.ts")
    final = str(tmp_path / "final.ts")
    teststreams.program(copy, 30, seed=17)
    teststreams.reencode(copy, final)

    ancs, segs = _map_from_files(copy, final)
    assert len(ancs) >= 5
    assert len(segs) == 1
    fs, _, cs = segs[0]
    assert abs((cs - fs) - 0.0) <= audiomap.STEP


@_needs_tools
def test_music_and_silence_do_not_make_false_anchors(tmp_path):
    # Programs >= 40 s include 20 s of melodic music and 10 s of pure silence.
    p1 = str(tmp_path / "p1.ts")
    p2 = str(tmp_path / "p2.ts")
    silent_a = str(tmp_path / "silent_a.ts")
    silent_b = str(tmp_path / "silent_b.ts")
    teststreams.program(p1, 60, seed=7)
    teststreams.program(p2, 60, seed=99)

    fp1 = audiomap.fingerprint(p1, 0)
    fp2 = audiomap.fingerprint(p2, 0)
    assert audiomap.anchors(fp2, fp1) == []

    # Pure silence against pure silence must not match either.
    for out in (silent_a, silent_b):
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
             "-t", "25", "-c:a", "ac3", "-b:a", "128k", "-f", "mpegts", out],
            check=True,
        )
    assert audiomap.anchors(audiomap.fingerprint(silent_a, 0),
                            audiomap.fingerprint(silent_b, 0)) == []


@_needs_tools
def test_a_reordered_audio_track_is_picked_by_language(tmp_path):
    eng = str(tmp_path / "eng.ts")
    spa = str(tmp_path / "spa.ts")
    teststreams.program(eng, 24, seed=21)
    teststreams.program(spa, 24, seed=88)

    copy = str(tmp_path / "copy.ts")
    final_codec = str(tmp_path / "final_codec.ts")
    final_lang = str(tmp_path / "final_lang.ts")
    final_none = str(tmp_path / "final_none.ts")

    # Copy: stream 0 is ac3 eng, stream 1 is aac spa.
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", eng, "-i", spa,
         "-map", "0:v", "-map", "0:a", "-map", "1:a",
         "-c:v", "copy", "-c:a:0", "ac3", "-metadata:s:a:0", "language=eng",
         "-c:a:1", "aac", "-metadata:s:a:1", "language=spa", "-f", "mpegts", copy],
        check=True,
    )
    # Final with both aac eng (1) and ac3 eng (2): pick index 2 (same language + codec).
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", spa, "-i", eng,
         "-map", "1:v", "-map", "0:a", "-map", "1:a", "-map", "1:a",
         "-c:v", "copy",
         "-c:a:0", "ac3", "-metadata:s:a:0", "language=spa",
         "-c:a:1", "aac", "-metadata:s:a:1", "language=eng",
         "-c:a:2", "ac3", "-metadata:s:a:2", "language=eng", "-f", "mpegts", final_codec],
        check=True,
    )
    # Final with only aac eng at index 1: pick index 1 (same language).
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", spa, "-i", eng,
         "-map", "1:v", "-map", "0:a", "-map", "1:a",
         "-c:v", "copy",
         "-c:a:0", "ac3", "-metadata:s:a:0", "language=spa",
         "-c:a:1", "aac", "-metadata:s:a:1", "language=eng", "-f", "mpegts", final_lang],
        check=True,
    )
    # Final with neither matching language: fall back to 0.
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", spa, "-i", eng,
         "-map", "1:v", "-map", "0:a", "-map", "1:a",
         "-c:v", "copy",
         "-c:a:0", "ac3", "-metadata:s:a:0", "language=fra",
         "-c:a:1", "aac", "-metadata:s:a:1", "language=deu", "-f", "mpegts", final_none],
        check=True,
    )

    assert audiomap.pick_streams(copy, final_codec) == (0, 2)
    assert audiomap.pick_streams(copy, final_lang) == (0, 1)
    assert audiomap.pick_streams(copy, final_none) == (0, 0)

    # Confirm the picked streams match the English program.
    cs, fs = audiomap.pick_streams(copy, final_codec)
    segs = audiomap.segments_from(
        audiomap.anchors(audiomap.fingerprint(final_codec, fs), audiomap.fingerprint(copy, cs)),
    )
    assert len(segs) == 1
    assert abs(segs[0][2] - segs[0][0]) < audiomap.STEP


def test_an_offset_that_goes_down_is_dropped():
    # Pure unit test of segments_from; runs even without media tools if needed.
    anchors = [
        (0.0, 0.0, 0.02),
        (4.0, 4.0, 0.02),
        (8.0, 18.0, 0.02),     # offset jumps to +10 s
        (12.0, 22.0, 0.02),
        (16.0, 18.0, 0.20),    # offset drops to +2 s -> spurious, dropped
        (20.0, 30.0, 0.02),    # back on +10 s segment
    ]
    segs = audiomap.segments_from(anchors)
    assert len(segs) == 2
    assert segs[0][0] == pytest.approx(0.0)
    assert segs[0][2] == pytest.approx(0.0)
    assert segs[0][1] <= segs[1][0]
    assert segs[1][2] - segs[1][0] == pytest.approx(10.0)
    assert segs[1][1] > 20.0

    # A spurious downward jump inside a single segment is also ignored.
    one = audiomap.segments_from([
        (0.0, 10.0, 0.02),
        (4.0, 14.0, 0.02),
        (8.0, 12.0, 0.25),
        (12.0, 22.0, 0.02),
    ])
    assert len(one) == 1
    assert one[0][2] - one[0][0] == pytest.approx(10.0)
