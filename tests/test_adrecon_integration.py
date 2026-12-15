"""Integration tests for ad recon playback telemetry, adskip, advision, handover, and lifecycle."""

import io
import json
import os
import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import adrecon, adskip, advision, aiservices, db, handover, library, recorder
from app.plexrec import audiomap
from app.web import app
from tests.test_recorder import _until


def _synth_fp(n_frames: int, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 2**32, size=n_frames, dtype=np.uint32)


def _flip_bits(arr: np.ndarray, frac: float, seed: int = 99) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = arr.copy()
    bits = rng.random((len(out), 32)) < frac
    masks = np.packbits(bits, axis=1, bitorder="little").view(np.uint32).ravel()
    return out ^ masks


def _jpeg_bytes(color=(30, 90, 160), size=(240, 135)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _insert_recording(
    *,
    uid: str,
    state: str = "finished",
    recorded_by: str = "couchelephant",
    title: str = "Show Recon",
    show_title: str = "Show Recon",
    section: str = "shows",
    ads_final: int = 0,
    ads_ai_state: str | None = None,
    ended_at: int = 1_700_000_000,
) -> int:
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, recorded_by, title, show_title, section, ptype, "
            "ads_final, ads_ai_state, begins_at, ends_at, starts_at, stops_at, started_at, ended_at, "
            "created_at, updated_at) "
            "VALUES (?, 'recording', ?, ?, ?, ?, ?, 'episode', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid,
                state,
                recorded_by,
                title,
                show_title,
                section,
                ads_final,
                ads_ai_state,
                ended_at - 1800,
                ended_at,
                ended_at - 1860,
                ended_at + 60,
                ended_at - 1800,
                ended_at,
                now,
                now,
            ),
        )
        return c.execute("SELECT last_insert_rowid()").fetchone()[0]


@pytest.fixture(autouse=True)
def _cleanup():
    adrecon.shutdown()
    advision.shutdown()
    yield
    adrecon.shutdown()
    advision.shutdown()


def test_position_endpoint_grades_skip_and_is_backward_compatible(monkeypatch):
    clk = [1000.0]
    monkeypatch.setattr(adrecon, "_now", lambda: clk[0])

    rec_id = _insert_recording(uid="u-pos-1", ads_final=1)
    adskip._store(rec_id, [(60.0, 180.0), (300.0, 420.0), (600.0, 720.0)], final=True)

    client = TestClient(app)

    # 1. Existing Apple TV style POST without 'event' field -> clean_skip via implicit jump.
    hdrs = {"X-Device-Key": "secret-apple-tv-token"}
    r1 = client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "70.0"}, headers=hdrs)
    assert r1.status_code == 200 and r1.json()["ok"] is True

    clk[0] = 1003.0
    r2 = client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "182.0"}, headers=hdrs)
    assert r2.status_code == 200

    clk[0] = 1031.0
    r3 = client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "210.0"}, headers=hdrs)
    assert r3.status_code == 200

    # Raw token must never be stored in tracker keys.
    assert all("secret-apple-tv-token" not in k[1] for k in adrecon._trackers.keys())

    # 2. Web explicit event="skip" followed by rewind -> over_skip.
    clk[0] = 2000.0
    client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "310.0"})
    clk[0] = 2002.0
    r_skip = client.post(
        f"/api/tv/recordings/{rec_id}/position",
        data={"seconds": "421.0", "event": "skip"},
    )
    assert r_skip.status_code == 200 and r_skip.json()["ok"] is True
    clk[0] = 2007.0
    client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "406.0"})

    # 3. Web explicit event="skip" followed by second jump -> under_skip.
    clk[0] = 3000.0
    client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "610.0"})
    clk[0] = 3002.0
    client.post(
        f"/api/tv/recordings/{rec_id}/position",
        data={"seconds": "721.0", "event": "skip"},
    )
    clk[0] = 3007.0
    client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "755.0"})

    # 4. Missed break outside known breaks -> missed_break.
    clk[0] = 4000.0
    client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "900.0"})
    clk[0] = 4008.0
    client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "990.0"})
    clk[0] = 4050.0
    client.post(f"/api/tv/recordings/{rec_id}/position", data={"seconds": "1032.0"})

    # 5. Cut playback never creates recon feedback.
    clk[0] = 5000.0
    r_cut = client.post(
        f"/api/tv/recordings/{rec_id}/position",
        data={"seconds": "70.0", "cut": "1", "event": "skip"},
    )
    assert r_cut.status_code == 200

    fb = [
        (r["break_start_s"], r["outcome"], r["implied_s"])
        for r in db.query(
            "SELECT break_start_s, outcome, implied_s FROM ad_recon_feedback "
            "WHERE recording_id = ? ORDER BY id",
            (rec_id,),
        )
    ]
    assert fb == [
        (60.0, "clean_skip", None),
        (300.0, "over_skip", 406.0),
        (600.0, "under_skip", 755.0),
        (900.0, "missed_break", 990.0),
    ]


def test_adskip_final_triggers_recon_refine_and_never_clobbers_ai(tmp_path, monkeypatch):
    # Seed local signatures: [40, 80] is not_ad (2 votes), [200, 260] is ad (1 vote).
    fp = _synth_fp(int(500.0 / audiomap.STEP), seed=101)
    sample = tmp_path / "sample.ts"
    sample.write_bytes(b"sample")
    monkeypatch.setattr(audiomap, "fingerprint", lambda _p: fp)
    adrecon.learn_from_recording(1, str(sample), [(40.0, 80.0)], source="local", kind="not_ad", weight=2)
    adrecon.learn_from_recording(1, str(sample), [(200.0, 260.0)], source="ai", kind="ad", weight=1)

    # Set up fake comskip finding [40, 80] (false positive) and [400, 460] (real break).
    fake_comskip = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_comskip.py")
    monkeypatch.setattr(adskip, "COMSKIP", fake_comskip)
    plan_path = tmp_path / "plan.json"
    stop_path = tmp_path / "stop"
    plan_path.write_text(json.dumps({
        "stop": str(stop_path),
        "reached": 0,
        "live": [],
        "final": [[40.0, 80.0], [400.0, 460.0]],
    }))
    monkeypatch.setenv("FAKE_COMSKIP_PLAN", str(plan_path))

    rec_id = _insert_recording(uid="u-adskip-recon", state="finished", ads_final=0)
    src = recorder.broadcast_path("u-adskip-recon")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts-data")

    noisy_fp = _flip_bits(fp, 0.12, seed=102)
    monkeypatch.setattr(audiomap, "fingerprint", lambda _p: noisy_fp)

    adskip.tick()
    _until(lambda: (adskip.tick() or recorder.get(rec_id)["ads_final"] == 1))

    # Wait for background adrecon refine job to finish updating ad_breaks.
    _until(
        lambda: not adrecon.busy(rec_id)
        and any(
            r["source"] == "recon"
            for r in db.query("SELECT source FROM ad_breaks WHERE recording_id = ?", (rec_id,))
        )
    )

    rows = [
        (float(r["start_s"]), float(r["end_s"]), r["source"])
        for r in db.query(
            "SELECT start_s, end_s, source FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
            (rec_id,),
        )
    ]
    # [40, 80] false positive suppressed; [200, 260] added with source='recon'; [400, 460] kept as 'comskip'.
    assert len(rows) == 2
    assert rows[0][2] == "recon"
    assert 196.0 <= rows[0][0] <= 204.0 and 256.0 <= rows[0][1] <= 264.0
    assert rows[1] == (400.0, 460.0, "comskip")

    # Recording with ads_ai_state='done' must never be overwritten by queued refine.
    rec_ai_id = _insert_recording(uid="u-ai-done", state="finished", ads_final=1, ads_ai_state="done")
    src_ai = recorder.broadcast_path("u-ai-done")
    os.makedirs(os.path.dirname(src_ai), exist_ok=True)
    with open(src_ai, "wb") as f:
        f.write(b"ts-ai")
    adskip._store(rec_ai_id, [(500.0, 560.0)], final=True, source="ai")

    adrecon.queue_refine(rec_ai_id)
    _until(lambda: not adrecon.busy(rec_ai_id))
    ai_rows = db.query("SELECT start_s, end_s, source FROM ad_breaks WHERE recording_id = ?", (rec_ai_id,))
    assert [(float(r["start_s"]), float(r["end_s"]), r["source"]) for r in ai_rows] == [
        (500.0, 560.0, "ai")
    ]


def test_advision_skips_pass2_for_high_conf_recon_and_learns_on_done(tmp_path, monkeypatch):
    aiservices.save_provider("gemini", api_key="key-test")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "gemini")
    db.set_setting("adskip_ai_recorded_model", "auto:fast")

    fp = _synth_fp(int(1200.0 / audiomap.STEP), seed=201)
    monkeypatch.setattr(audiomap, "fingerprint", lambda _p: fp)

    # Seed high-confidence recon signature for break [120, 210].
    seed_media = tmp_path / "seed.ts"
    seed_media.write_bytes(b"seed")
    adrecon.learn_from_recording(2, str(seed_media), [(120.0, 210.0)], source="ai", kind="ad", weight=3)
    sigs_before = {
        r["sig_id"] for r in db.query("SELECT sig_id FROM ad_recon_signatures")
    }

    rec_id = _insert_recording(uid="u-vision-recon", state="finished", ads_final=1)
    src = recorder.broadcast_path("u-vision-recon")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts-vision")

    monkeypatch.setattr(advision, "_probe_duration", lambda _s: 1200.0)
    monkeypatch.setattr(
        advision,
        "_extract_frames",
        lambda rid, path, t0, dur, step_s, nokey=True: [
            _jpeg_bytes() for _ in range(max(1, min(48, int(round(dur / step_s)))))
        ],
    )

    pass2_prompts = []

    def fake_analyze(provider_id, chosen_model, image_bytes, prompt, schema, role="fast", timeout=90.0):
        if "PASS 1" in prompt:
            if "0..720" in prompt:
                return {
                    "breaks": [
                        # Covered tightly by recon [120, 210] -> Pass 2 should be skipped!
                        {"start_s": 118.0, "end_s": 212.0, "continues_left": False, "continues_right": False},
                        # Novel break -> Pass 2 MUST run!
                        {"start_s": 500.0, "end_s": 580.0, "continues_left": False, "continues_right": False},
                    ]
                }
            return {"breaks": []}
        if "PASS 2" in prompt:
            pass2_prompts.append(prompt)
            return {
                "is_ad": True,
                "start_s": 504.0,
                "end_s": 576.0,
                "needs_expand_left": False,
                "needs_expand_right": False,
            }
        raise AssertionError(f"Unexpected prompt: {prompt}")

    monkeypatch.setattr(aiservices, "analyze_vision", fake_analyze)

    rec = recorder.get(rec_id)
    advision._process_finished(rec, int(time.time()))

    # Only ONE Pass 2 call should happen (for 500..580s), NOT for 118..212s!
    assert len(pass2_prompts) == 1
    assert "500..580s" in pass2_prompts[0]
    assert "118..212s" not in pass2_prompts[0]

    stored = db.query(
        "SELECT start_s, end_s, source FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rec_id,),
    )
    assert len(stored) == 2
    assert 116.0 <= stored[0]["start_s"] <= 122.0
    assert 208.0 <= stored[0]["end_s"] <= 214.0
    assert stored[1]["start_s"] == 504.0 and stored[1]["end_s"] == 576.0

    # Background learn job should store signatures from the newly AI-verified [504, 576] break.
    _until(
        lambda: not adrecon.busy(rec_id)
        and len(db.query("SELECT sig_id FROM ad_recon_signatures")) > len(sigs_before)
    )
    new_sigs = db.query(
        "SELECT sig_id, source, kind FROM ad_recon_signatures WHERE sig_id NOT IN ({})".format(
            ",".join("?" * len(sigs_before))
        ),
        tuple(sigs_before),
    )
    assert any(r["source"] == "ai" and r["kind"] == "ad" for r in new_sigs)


def test_feedback_promotion_clean_skip_and_double_over_skip(monkeypatch):
    fp = _synth_fp(int(400.0 / audiomap.STEP), seed=301)
    monkeypatch.setattr(audiomap, "fingerprint", lambda _p: fp)

    rec_id = _insert_recording(uid="u-fb-promote", state="finished", ads_final=1)
    src = recorder.broadcast_path("u-fb-promote")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts-fb")

    adskip._store(rec_id, [(60.0, 120.0), (200.0, 260.0)], final=True)

    # clean_skip on [60, 120], single over_skip on [200, 260].
    clk = [1000.0]
    monkeypatch.setattr(adrecon, "_now", lambda: clk[0])
    adrecon.observe_position(rec_id, 70.0, now=clk[0])
    adrecon.observe_position(rec_id, 121.0, event="skip", now=clk[0] + 2.0)
    adrecon.observe_position(rec_id, 150.0, now=clk[0] + 31.0)  # clean_skip

    adrecon.observe_position(rec_id, 210.0, now=clk[0] + 100.0)
    adrecon.observe_position(rec_id, 261.0, event="skip", now=clk[0] + 102.0)
    adrecon.observe_position(rec_id, 245.0, now=clk[0] + 106.0)  # 1st over_skip

    adrecon.tick()
    _until(
        lambda: not adrecon.busy(rec_id)
        and len(db.query("SELECT * FROM ad_recon_signatures WHERE kind = 'ad'")) >= 1
    )

    # Single over_skip must NOT create a not_ad signature yet.
    assert db.query("SELECT * FROM ad_recon_signatures WHERE kind = 'not_ad'") == []

    # 2nd over_skip on [200, 260] -> >= 2 over_skips promotes to trusted not_ad signature.
    adrecon.observe_position(rec_id, 215.0, now=clk[0] + 200.0)
    adrecon.observe_position(rec_id, 261.0, event="skip", now=clk[0] + 202.0)
    adrecon.observe_position(rec_id, 248.0, now=clk[0] + 206.0)

    adrecon.tick()
    _until(
        lambda: not adrecon.busy(rec_id)
        and len(db.query("SELECT * FROM ad_recon_signatures WHERE kind = 'not_ad'")) >= 1
    )
    not_ad = db.query("SELECT votes_pos, source FROM ad_recon_signatures WHERE kind = 'not_ad'")
    assert all(r["votes_pos"] >= 2 and r["source"] == "feedback" for r in not_ad)


def test_adrecon_busy_blocks_handover_and_library_moves(plex_url, tmp_path):
    db.set_setting("plex_url", plex_url)
    db.set_setting("plex_token", "tok")
    db.set_setting("recorder_shows_folder", str(tmp_path / "plex_shows"))
    db.set_setting("recorder_shows_section", "TV Shows")

    old_ended = int(time.time()) - 7200
    rec_id = _insert_recording(
        uid="u-busy-1",
        state="finished",
        ads_final=1,
        ended_at=old_ended,
    )
    src = recorder.broadcast_path("u-busy-1")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts-move")

    now = int(time.time())
    assert any(r["id"] == rec_id for r in handover.due(now))

    with adrecon._reading_file(rec_id):
        assert adrecon.busy(rec_id) is True
        assert not any(r["id"] == rec_id for r in handover.due(now))
        rec = recorder.get(rec_id)
        assert library.ready(rec, now) is False

    assert adrecon.busy(rec_id) is False
    assert any(r["id"] == rec_id for r in handover.due(now))

    # Also test library.ready when Plex handover is off.
    db.set_setting("recorder_shows_folder", "")
    db.set_setting("recorder_shows_section", "")
    rec = recorder.get(rec_id)
    assert library.ready(rec, now) is True
    with adrecon._reading_file(rec_id):
        assert library.ready(rec, now) is False


def test_adrecon_shutdown_stops_worker_cleanly(monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def slow_fp(_path):
        entered.set()
        release.wait(timeout=2.0)
        return _synth_fp(int(100.0 / audiomap.STEP), seed=401)

    monkeypatch.setattr(audiomap, "fingerprint", slow_fp)
    rec_id = _insert_recording(uid="u-shut-1", state="finished", ads_final=1)
    src = recorder.broadcast_path("u-shut-1")
    os.makedirs(os.path.dirname(src), exist_ok=True)
    with open(src, "wb") as f:
        f.write(b"ts-shut")

    adrecon.queue_learn(rec_id, source="ai", breaks=[(10.0, 50.0)])
    assert entered.wait(timeout=2.0)
    release.set()
    adrecon.shutdown()
    assert adrecon._worker is None or not adrecon._worker.is_alive()
    assert not adrecon.busy(rec_id)
