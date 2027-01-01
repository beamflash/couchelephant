"""Where a break starts and ends: read from real video, not from fakes.

2026-12-31, measured on real recordings: every Pass 1 picture was 7 to 9 s later
than the time printed on it, so the edge check looked in the wrong place, and
breaks started 4 to 10 s early. The exact cut is a black frame in silence."""
import io
import shutil
import subprocess

import pytest
from PIL import Image

from app import advision, aiservices, recorder
from tests.test_advision import _insert_recording, _tiles_oracle

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def clock(tmp_path_factory):
    """A broadcast-like clip whose brightness is its own time in seconds."""
    path = str(tmp_path_factory.mktemp("clock") / "clock.ts")
    _ffmpeg("-f", "lavfi", "-i", "color=black:s=160x90:r=30:d=200",
            "-vf", "geq=lum='16+T':cb=128:cr=128", "-c:v", "mpeg2video", "-g", "15",
            "-qscale:v", "1", "-f", "mpegts", path)
    return path


def _shown_at(frame):
    """The time in the clip a picture was really taken at."""
    with Image.open(io.BytesIO(frame)) as im:
        return im.convert("L").resize((1, 1)).getpixel((0, 0)) * 219 / 255


@pytest.mark.parametrize("t0,dur,step,nokey", [(20, 150, 15, True), (20, 160, 20, True),
                                               (40, 20, 2, False), (41.3, 20, 2, False)])
def test_a_picture_is_from_the_time_printed_on_it(clock, t0, dur, step, nokey):
    frames = advision._extract_frames(1, clock, t0, dur, step, nokey=nokey)
    assert len(frames) == dur // step
    for i, frame in enumerate(frames):
        assert abs(_shown_at(frame) - (t0 + i * step)) <= 1.2, i


# Cuts (black and silent): 60.0 to 60.5 and 120.0 to 120.5. A black scene with
# sound at 64, and a pause in the sound at 116, are both the program.
@pytest.fixture(scope="module")
def cuts(tmp_path_factory):
    path = str(tmp_path_factory.mktemp("cuts") / "cuts.ts")
    black = "between(t,60,60.5)+between(t,120,120.5)+between(t,64,64.5)"
    quiet = "between(t,60,60.5)+between(t,120,120.5)+between(t,116,116.5)"
    _ffmpeg("-f", "lavfi", "-i", "color=gray:s=160x90:r=30:d=180",
            "-f", "lavfi", "-i", "sine=f=440:r=48000:d=180",
            "-vf", f"drawbox=color=black:t=fill:enable='{black}'",
            "-af", f"volume=0:enable='{quiet}'",
            "-c:v", "mpeg2video", "-g", "15", "-c:a", "ac3", "-f", "mpegts", path)
    return path


def test_the_cut_is_where_black_and_silence_meet(cuts):
    got = advision._cut_near(1, cuts, 62.5)
    assert got and abs(got[0] - 60.0) < 0.2 and abs(got[1] - 60.5) < 0.2


def test_black_alone_or_silence_alone_is_not_a_cut(cuts):
    assert advision._cut_near(1, cuts, 66.0, reach=3.0) is None
    assert advision._cut_near(1, cuts, 115.0, reach=3.0) is None


def test_a_file_with_no_sound_has_no_cut_and_no_error(clock):
    assert advision._cut_near(1, clock, 50.0) is None


# ---- settling: the cuts and the standard detector catch the AI's slips ----

_CUT_BREAKS = [(t, t + 120.5) for t in (500.0, 1000.0, 1500.0, 2000.0)]
_CUT_TIMES = [t for s, e in _CUT_BREAKS for t in (s, e - 0.5)]


def _settle(monkeypatch, breaks, std, at):
    """_settle with the recording's cuts given as times."""
    at = [(t, t + 0.5) for t in at]
    monkeypatch.setattr(advision, "_cuts", lambda rid, src, a, b: [c for c in at if c[1] > a and c[0] < b])
    return advision._settle(1, "x.ts", breaks, std, 0.0, 9000.0)


def test_an_end_with_no_cut_moves_to_the_standard_end_that_has_one(monkeypatch):
    """Chiefs game: the AI ended a break at 7420, the game was back at 7387."""
    got = _settle(monkeypatch, [(7267.0, 7420.0)], [(7266.0, 7386.5)], [7267, 7387])
    assert got == [(7267.0, 7387.5)]


def test_an_end_on_its_own_cut_stays_past_an_early_standard_end(monkeypatch):
    """The standard detector often ends one ad early, and that is a cut too."""
    got = _settle(monkeypatch, [(1000.0, 1180.5)], [(1000.0, 1150.0)], [1000, 1150, 1180])
    assert got == [(1000.0, 1180.5)]


def test_an_end_far_from_the_standard_one_stays(monkeypatch):
    got = _settle(monkeypatch, [(1233.0, 1414.0)], [(1232.4, 1307.4)], [1233, 1307])
    assert got == [(1233.0, 1414.0)]


def test_a_promo_just_before_the_break_belongs_to_it(monkeypatch):
    """A 10 s promo made of scenes looks like the program to the AI. It sits
    between two cuts."""
    got = _settle(monkeypatch, [(2447.0, 2688.5)], [], [2437, 2447, 2688])
    assert got == [(2437.0, 2688.5)]


def test_a_start_inside_a_promo_moves_to_its_cut_where_breaks_have_cuts(monkeypatch):
    got = _settle(monkeypatch, [*_CUT_BREAKS, (4682.0, 4927.5)], [], [*_CUT_TIMES, 4671, 4927])
    assert got[-1] == (4671.0, 4927.5)


def test_it_stays_put_on_a_channel_that_cuts_without_black(monkeypatch):
    breaks = [(500.0, 620.0), (1000.0, 1120.0), (1500.0, 1620.0), (4682.0, 4927.0)]
    assert _settle(monkeypatch, breaks, [], [4671]) == breaks


def test_a_longer_piece_before_the_break_is_the_program(monkeypatch):
    got = _settle(monkeypatch, [(2447.0, 2688.5)], [], [2420, 2447, 2688])
    assert got == [(2447.0, 2688.5)]


def test_a_short_hole_inside_one_standard_break_is_filled(monkeypatch):
    got = _settle(monkeypatch, [(66.0, 162.0), (206.0, 363.5)], [(66.7, 362.4)], [66, 363])
    assert got == [(66.0, 363.5)]


def test_a_hole_long_enough_to_be_program_is_not_filled(monkeypatch):
    got = _settle(monkeypatch, [(66.0, 162.0), (290.0, 363.5)], [(66.7, 362.4)], [66, 363])
    assert got == [(66.0, 162.0), (290.0, 363.5)]


def test_a_short_hit_with_no_cut_is_dropped_where_breaks_have_cuts(monkeypatch):
    got = _settle(monkeypatch, [*_CUT_BREAKS, (3972.0, 4020.0)], [], _CUT_TIMES)
    assert got == _CUT_BREAKS


def test_it_stays_on_a_channel_that_cuts_without_black(monkeypatch):
    breaks = [(500.0, 620.0), (1000.0, 1120.0), (1500.0, 1620.0), (3972.0, 4020.0)]
    assert _settle(monkeypatch, breaks, [], [500]) == breaks


def test_it_stays_when_the_standard_detector_saw_it_too(monkeypatch):
    got = _settle(monkeypatch, [*_CUT_BREAKS, (3972.0, 4020.0)], [(3970.0, 4022.0)], _CUT_TIMES)
    assert (3972.0, 4020.0) in got


def _scan(cuts, monkeypatch, std, breaks, ai_start=0.0):
    """The whole check over the clip, with an AI that sees ads 60 to 120 s."""
    seen = []
    monkeypatch.setattr(aiservices, "analyze_vision", _tiles_oracle(breaks, seen))
    rec_id = _insert_recording(uid="u-cuts", ads_final=1)
    got = advision._scan_tiles(recorder.get(rec_id), "gemini", "auto:fast", cuts, 0.0, 180.0,
                               std, "Show", "shows")
    return got, sum("PASS 2" in p for *_, p in seen)


@pytest.fixture(autouse=True)
def _real_ffmpeg(monkeypatch):
    monkeypatch.setattr(recorder, "FFMPEG", shutil.which("ffmpeg"))
    monkeypatch.setattr(advision, "_resolve_current_src", lambda rec, src: src)


def test_a_break_ends_up_on_the_exact_cuts(cuts, monkeypatch):
    # The AI is 2 s off at each end, as it is with tiles 2 s apart.
    got, _ = _scan(cuts, monkeypatch, [], [(62, 122)])
    assert len(got) == 1
    assert abs(got[0][0] - 60.0) < 0.3 and abs(got[0][1] - 120.5) < 0.3


def _missing_first(ads, seen):
    """Right about every tile but the first of Pass 1: an ad with no name on it
    yet looks like a show."""
    right = _tiles_oracle(ads, seen)

    def fake(provider_id, chosen_model, image_bytes, prompt, schema, **kw):
        got = right(provider_id, chosen_model, image_bytes, prompt, schema, **kw)
        if "PASS 1" in prompt:
            got["ad_tiles"] = [t for t in got["ad_tiles"] if t != 0]
        return got
    return fake


def test_one_ad_picture_at_the_start_of_a_recording_is_looked_at(cuts, monkeypatch):
    """Murder, She Wrote opened on 60 s of ads, and only one 20 s tile of them
    looked like an ad (2026-12-31)."""
    monkeypatch.setattr(aiservices, "analyze_vision", _missing_first([(0, 29)], []))
    rec_id = _insert_recording(uid="u-first", ads_final=1)
    got = advision._scan_tiles(recorder.get(rec_id), "gemini", "auto:fast", cuts, 0.0, 180.0,
                               [], "Show", "shows")
    assert len(got) == 1 and got[0][0] == 0.0 and abs(got[0][1] - 29) <= 2


def test_one_ad_picture_in_the_middle_is_still_dropped(cuts, monkeypatch):
    got, edge_calls = _scan(cuts, monkeypatch, [], [(89, 95)])
    assert got == [] and edge_calls == 0


def test_one_ad_picture_the_standard_detector_saw_too_is_looked_at(cuts, monkeypatch):
    _, edge_calls = _scan(cuts, monkeypatch, [(80.0, 118.0)], [(89, 95)])
    assert edge_calls == 1


def test_an_end_too_late_by_more_than_a_minute_comes_back_to_the_show(monkeypatch):
    got = _settle(monkeypatch, [*_CUT_BREAKS, (8268.0, 8440.0)], [(8266.0, 8386.8)],
                  [*_CUT_TIMES, 8268, 8388])
    assert got[-1] == (8268.0, 8388.5)


def test_a_late_end_stays_on_a_channel_that_cuts_without_black(monkeypatch):
    """Judge Judy: a dark moment between two ads is not the end of the break."""
    breaks = [(500.0, 620.0), (1000.0, 1120.0), (1233.0, 1390.0)]
    assert _settle(monkeypatch, breaks, [(1232.0, 1307.0)], [1307]) == breaks


def test_no_edge_call_when_the_standard_detector_and_the_cuts_agree(cuts, monkeypatch):
    got, edge_calls = _scan(cuts, monkeypatch, [(59.0, 119.0)], [(60, 120)])
    assert edge_calls == 0
    assert abs(got[0][0] - 60.0) < 0.3 and abs(got[0][1] - 120.5) < 0.3


def test_the_edges_are_still_checked_when_only_one_end_agrees(cuts, monkeypatch):
    """The standard detector often ends a break one ad early."""
    got, edge_calls = _scan(cuts, monkeypatch, [(59.0, 90.0)], [(60, 120)])
    assert edge_calls == 1
    assert abs(got[0][1] - 120.5) < 0.3
