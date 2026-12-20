"""Each recording says which detector found its ad breaks, and why an AI
check failed, in words a person can read."""
import subprocess

from app import adskip, advision, aiservices, recorder
from tests.test_advision import _add_provider, _insert_recording
from tests.test_recording_art import _finished


def _card(client, rec_id):
    rows = client.get("/api/tv/recordings").json()["recorded"]
    return next(r for r in rows if r["id"] == rec_id)


# ---------- the plain reason ----------

def test_the_reason_is_plain_words_never_the_error_text():
    key = "sk-secret-123"
    cases = [
        (aiservices.AIError(f"Gemini returned HTTP 500: {key} at http://10.0.0.5", kind="runtime"),
         "the AI service returned an error"),
        (aiservices.AIError("Gemini sign-in expired.", kind="auth_expired"),
         "the AI service sign-in expired"),
        (aiservices.AIError("Gemini network error: http://10.0.0.5:8080", kind="network"),
         "the AI service could not be reached"),
        (aiservices.AIError("daily input token limit reached.", kind="limit"),
         "the daily token limit was reached"),
        (aiservices.BadReplyError("unexpected JSON shape", kind="runtime"),
         "the AI service gave an answer that could not be read"),
        (FileNotFoundError("No media file found for recording 4"),
         "the recording's file was not found"),
        (RuntimeError("ffmpeg exited 1: /data/x.ts: Invalid data"), "the video could not be read"),
        (ValueError("AI commercial ratio 70% exceeds 55% sanity limit"),
         "the AI marked too much of it as ads"),
        (KeyError("boom"), "something went wrong"),
    ]
    for exc, want in cases:
        got = advision.plain_reason(exc)
        assert got == want, (exc, got)
        assert key not in got and "http" not in got


def test_too_many_failed_steps_name_the_last_steps_own_reason():
    try:
        try:
            raise aiservices.AIError("sign-in expired", kind="auth_expired")
        except aiservices.AIError as inner:
            raise RuntimeError("5 of 6 steps could not be checked; last: x") from inner
    except RuntimeError as exc:
        assert advision.plain_reason(exc) == "the AI service sign-in expired"
    # A timed-out ffmpeg is the video, not the timeout's own words.
    try:
        try:
            raise subprocess.TimeoutExpired("ffmpeg", 5)
        except subprocess.TimeoutExpired as inner:
            raise RuntimeError("ffmpeg frame extraction timed out") from inner
    except RuntimeError as exc:
        assert advision.plain_reason(exc) == "the video could not be read"


# ---------- stored where the checks end ----------

def test_a_failed_whole_recording_check_stores_why_and_a_good_one_clears_it(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    rec_id = _insert_recording(uid="u-why")
    adskip._store(rec_id, [(50.0, 120.0)], final=True, source="comskip")

    def expired(rec, live_window=None):
        raise aiservices.AIError("Gemini sign-in expired (token key-123).", kind="auth_expired")
    monkeypatch.setattr(advision, "scan_recording", expired)
    advision._process_finished(recorder.get(rec_id), now=1_700_001_000)
    row = recorder.get(rec_id)
    assert row["ads_ai_state"] == "failed"
    assert row["ads_ai_reason"] == "the AI service sign-in expired"

    monkeypatch.setattr(advision, "scan_recording", lambda rec, live_window=None: [(60.0, 118.0)])
    advision._process_finished(recorder.get(rec_id), now=1_700_002_000)
    row = recorder.get(rec_id)
    assert row["ads_ai_state"] == "done" and row["ads_ai_reason"] is None


def test_a_failed_live_piece_stores_why_and_a_later_good_piece_keeps_it(monkeypatch):
    _add_provider("gemini", api_key="key-123")
    rec_id = _insert_recording(uid="u-live-why", state="recording", ads_final=0)
    adskip._store(rec_id, [(60.0, 150.0)], final=False, source="comskip")

    def down(rec, live_window=None):
        raise aiservices.AIError("network error: http://192.168.1.9", kind="network")
    monkeypatch.setattr(advision, "scan_recording", down)
    advision._process_live(recorder.get(rec_id), 0.0, 360.0, now=1_700_005_000)
    assert recorder.get(rec_id)["ads_ai_reason"] == "the AI service could not be reached"

    # The standard breaks of the failed piece still stand, so the reason does too.
    monkeypatch.setattr(advision, "scan_recording", lambda rec, live_window=None: [(400.0, 460.0)])
    advision._process_live(recorder.get(rec_id), 360.0, 720.0, now=1_700_005_400)
    assert recorder.get(rec_id)["ads_ai_reason"] == "the AI service could not be reached"


# ---------- in the recordings API ----------

def test_each_recording_says_which_detector_found_its_breaks(client):
    none_id = _finished("ads-none", state="finished")
    std_id = _finished("ads-std", state="finished")
    ai_id = _finished("ads-ai", state="finished")
    mixed_id = _finished("ads-mixed", state="finished",
                         ads_ai_reason="the AI service sign-in expired")
    adskip._store(std_id, [(100.0, 200.0)], final=True, source="comskip")
    adskip._store(ai_id, [(100.0, 200.0)], final=True, source="ai")
    adskip._store_with_sources(mixed_id, [(100.0, 200.0, "ai"), (900.0, 1000.0, "comskip")],
                               final=True)

    got = {i: _card(client, i) for i in (none_id, std_id, ai_id, mixed_id)}
    assert (got[none_id]["ads_found_by"], got[none_id]["ads_ai_reason"]) == (None, None)
    assert (got[std_id]["ads_found_by"], got[std_id]["ads_ai_reason"]) == ("standard", None)
    assert (got[ai_id]["ads_found_by"], got[ai_id]["ads_ai_reason"]) == ("ai", None)
    assert got[mixed_id]["ads_found_by"] == "ai"
    assert got[mixed_id]["ads_ai_reason"] == "the AI service sign-in expired"
    # The old fields are all still there for older apps.
    for k in ("error", "handover_error", "note", "gap_note", "playlist"):
        assert k in got[std_id]

    # One recording asked for on its own says the same.
    one = client.get(f"/api/tv/recordings/{mixed_id}").json()["recording"]
    assert one["ads_found_by"] == "ai"
    assert one["ads_ai_reason"] == "the AI service sign-in expired"
