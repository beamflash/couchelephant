"""Tests for app.adrecon: DB schema, implicit playback grader, Chromaprint matching, and sync."""

import base64
import gzip
import hashlib
import json

import httpx
import numpy as np
import pytest

from app import adrecon, db, reportscrub
from app.plexrec import audiomap


@pytest.fixture(autouse=True)
def _clean_adrecon_state():
    adrecon.shutdown()
    yield
    adrecon.shutdown()


def _seed_breaks(rec_id: int, breaks: list[tuple[float, float]]) -> None:
    with db.tx() as c:
        for start_s, end_s in breaks:
            c.execute(
                "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                "VALUES (?, ?, ?, 1, 'comskip')",
                (rec_id, start_s, end_s),
            )


def _feedback_rows(rec_id: int) -> list[dict]:
    return [
        dict(r)
        for r in db.query(
            "SELECT recording_id, break_start_s, break_end_s, outcome, implied_s "
            "FROM ad_recon_feedback WHERE recording_id = ? ORDER BY id",
            (rec_id,),
        )
    ]


def _synth_fp(n_frames: int, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 2**32, size=n_frames, dtype=np.uint32)


def _flip_bits(arr: np.ndarray, frac: float, seed: int = 99) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = arr.copy()
    bits = rng.random((len(out), 32)) < frac
    masks = np.packbits(bits, axis=1, bitorder="little").view(np.uint32).ravel()
    return out ^ masks


# ---------- 1. Schema, defaults, and scrubber ----------


def test_db_defaults_and_tables_exist():
    assert db.DEFAULTS["adrecon_enabled"] == "1"
    assert db.DEFAULTS["adrecon_share"] == "0"
    assert db.DEFAULTS["adrecon_last_sync"] == "0"
    assert db.DEFAULTS["adrecon_last_push"] == "0"
    assert db.DEFAULTS["adrecon_etag"] == ""

    assert db.get_setting("adrecon_enabled") == "1"
    assert db.get_setting("adrecon_share") == "0"

    tables = {
        r["name"]
        for r in db.query("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"ad_recon_signatures", "ad_recon_feedback", "ad_recon_outbox"} <= tables


def test_reportscrub_settings_allow_only_non_sensitive_adrecon_keys():
    assert "adrecon_enabled" in reportscrub.SETTINGS_ALLOW
    assert "adrecon_share" in reportscrub.SETTINGS_ALLOW
    for hidden in ("adrecon_last_sync", "adrecon_last_push", "adrecon_etag"):
        assert hidden not in reportscrub.SETTINGS_ALLOW

    scrubbed = reportscrub.Scrubber().settings(db.all_settings())
    assert scrubbed["adrecon_enabled"] == "1"
    assert scrubbed["adrecon_share"] == "0"
    assert "adrecon_last_sync" not in scrubbed
    assert "adrecon_last_push" not in scrubbed
    assert "adrecon_etag" not in scrubbed


# ---------- 2. Implicit playback grader ----------


def test_grader_clean_skip_via_explicit_event():
    rec_id = 101
    _seed_breaks(rec_id, [(60.0, 180.0)])

    assert adrecon.observe_position(rec_id, 70.0, now=1000.0) is None
    assert adrecon.observe_position(rec_id, 181.0, event="skip", now=1005.0) is None
    assert adrecon.observe_position(rec_id, 195.0, now=1019.0) is None

    outcome = adrecon.observe_position(rec_id, 208.0, now=1031.0)
    assert outcome == "clean_skip"

    rows = _feedback_rows(rec_id)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "clean_skip"
    assert rows[0]["break_start_s"] == 60.0
    assert rows[0]["break_end_s"] == 180.0
    assert rows[0]["implied_s"] is None


def test_grader_clean_skip_via_implicit_jump_and_dedup():
    rec_id = 102
    _seed_breaks(rec_id, [(60.0, 180.0)])

    adrecon.observe_position(rec_id, 75.0, now=2000.0)
    # Implicit jump from inside break to near break_end within 20s wall time.
    assert adrecon.observe_position(rec_id, 182.0, now=2002.0) is None
    assert adrecon.observe_position(rec_id, 210.0, now=2030.0) == "clean_skip"

    # Repeating the exact same skip for the same break deduplicates.
    adrecon.observe_position(rec_id, 75.0, now=2100.0)
    adrecon.observe_position(rec_id, 182.0, now=2102.0)
    assert adrecon.observe_position(rec_id, 210.0, now=2130.0) is None
    assert len(_feedback_rows(rec_id)) == 1


def test_grader_over_skip_rewind():
    rec_id = 103
    _seed_breaks(rec_id, [(100.0, 220.0)])

    adrecon.observe_position(rec_id, 110.0, now=3000.0)
    adrecon.observe_position(rec_id, 221.0, event="skip", now=3002.0)

    # User rewinds within 15s into the end of the break (e.g. show resumed early).
    outcome = adrecon.observe_position(rec_id, 205.5, now=3008.0)
    assert outcome == "over_skip"

    rows = _feedback_rows(rec_id)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "over_skip"
    assert rows[0]["implied_s"] == 205.5


def test_grader_under_skip_second_forward_jump():
    rec_id = 104
    _seed_breaks(rec_id, [(100.0, 200.0)])

    adrecon.observe_position(rec_id, 110.0, now=4000.0)
    adrecon.observe_position(rec_id, 201.0, event="skip", now=4002.0)

    # User lands on remaining ads and jumps forward again within 15s wall time.
    outcome = adrecon.observe_position(rec_id, 232.0, now=4006.0)
    assert outcome == "under_skip"

    rows = _feedback_rows(rec_id)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "under_skip"
    assert rows[0]["implied_s"] == 232.0


def test_grader_missed_break_forward_cluster():
    rec_id = 105
    _seed_breaks(rec_id, [(60.0, 120.0)])

    # Outside any known break, user watches to 400s then jumps 90s forward to 490s.
    assert adrecon.observe_position(rec_id, 400.0, now=5000.0) is None
    assert adrecon.observe_position(rec_id, 490.0, now=5008.0) is None
    # Steady playback >= 40s over >= 35s wall clock confirms missed break.
    outcome = adrecon.observe_position(rec_id, 535.0, now=5052.0)
    assert outcome == "missed_break"

    rows = _feedback_rows(rec_id)
    assert len(rows) == 1
    assert rows[0]["break_start_s"] == 400.0
    assert rows[0]["break_end_s"] == 490.0
    assert rows[0]["implied_s"] == 490.0


def test_grader_respects_disabled_setting_and_never_raises():
    rec_id = 106
    _seed_breaks(rec_id, [(60.0, 180.0)])
    db.set_setting("adrecon_enabled", "0")

    assert adrecon.observe_position(rec_id, 70.0, now=1000.0) is None
    assert adrecon.observe_position(rec_id, 181.0, event="skip", now=1005.0) is None
    assert adrecon.observe_position(rec_id, 210.0, now=1035.0) is None
    assert _feedback_rows(rec_id) == []

    # Invalid inputs never raise.
    assert adrecon.observe_position(rec_id, float("nan"), now=1040.0) is None


# ---------- 3. Chromaprint extraction, matching, learning & refinement ----------


def test_extract_and_match_with_noise_and_silence_rejection():
    n_frames = int(400.0 / audiomap.STEP)
    fp = _synth_fp(n_frames, seed=7)

    # Put silence in [20, 50] so it must be ignored.
    s_start = int(20.0 / audiomap.STEP)
    s_end = int(50.0 / audiomap.STEP)
    fp[s_start:s_end] = 0
    assert adrecon.extract_signatures(fp, [(20.0, 50.0)], kind="ad") == []

    # Extract from a 45s ad break at [120, 165].
    sigs = adrecon.extract_signatures(fp, [(120.0, 165.0)], kind="ad")
    assert 1 <= len(sigs) <= 3
    for s in sigs:
        assert s["kind"] == "ad"
        assert s["duration_s"] == 45
        assert len(s["sig_id"]) == 16
        assert len(base64.b64decode(s["fp_b64"])) == adrecon.FP_WINDOW * 4

    # Simulate broadcast re-encoding with 15% bit flips: matches cleanly.
    noisy_fp = _flip_bits(fp, 0.15, seed=11)
    hits = adrecon.match_fingerprints(noisy_fp, sigs)
    assert len(hits) == 1
    assert hits[0]["kind"] == "ad"
    assert hits[0]["ber"] <= adrecon.MAX_BER
    assert 116.0 <= hits[0]["start_s"] <= 124.0
    assert 158.0 <= hits[0]["end_s"] <= 169.0

    # Unrelated random noise produces zero false matches.
    unrelated_fp = _synth_fp(n_frames, seed=999)
    assert adrecon.match_fingerprints(unrelated_fp, sigs) == []


def test_refine_breaks_noop_when_empty_and_handles_fpcalc_failure(monkeypatch, tmp_path):
    media = tmp_path / "show.ts"
    media.write_bytes(b"fake")

    called = {"fp": 0}

    def fail_fp(_path):
        called["fp"] += 1
        raise RuntimeError("fpcalc missing")

    monkeypatch.setattr(audiomap, "fingerprint", fail_fp)

    # Empty signatures table: must not invoke fpcalc.
    breaks, meta = adrecon.refine_breaks(str(media), [(50.0, 110.0)], rec_id=1)
    assert breaks == [(50.0, 110.0, "comskip")]
    assert meta["used"] is False
    assert called["fp"] == 0

    # Even with a stored signature, fpcalc failure never crashes refine_breaks.
    fp = _synth_fp(int(200.0 / audiomap.STEP), seed=12)
    sig = adrecon.extract_signatures(fp, [(50.0, 90.0)], kind="ad")[0]
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_recon_signatures "
            "(sig_id, fp_b64, band0, band1, band2, band3, duration_s, kind, source, "
            "votes_pos, votes_neg, created_at, updated_at, last_matched_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'ad', 'local', 2, 0, 1, 1, 0)",
            (sig["sig_id"], sig["fp_b64"], sig["band0"], sig["band1"],
             sig["band2"], sig["band3"], sig["duration_s"]),
        )

    breaks2, meta2 = adrecon.refine_breaks(str(media), [(50.0, 110.0)], rec_id=1)
    assert called["fp"] == 1
    assert breaks2 == [(50.0, 110.0, "comskip")]
    assert meta2["used"] is False


def test_learn_and_refine_adds_missed_merges_split_and_suppresses_not_ad(monkeypatch, tmp_path):
    media = tmp_path / "ep.ts"
    media.write_bytes(b"fake")
    fp = _synth_fp(int(500.0 / audiomap.STEP), seed=21)

    monkeypatch.setattr(audiomap, "fingerprint", lambda _path: fp)

    # Learn a confirmed false positive theme song [40, 80] with 2 positive votes.
    learned_not_ad = adrecon.learn_from_recording(
        10, str(media), [(40.0, 80.0)], source="local", kind="not_ad", weight=2
    )
    assert learned_not_ad >= 1

    # Learn a missed ad break [200, 260] (share is 0, so outbox stays empty).
    learned_ad = adrecon.learn_from_recording(
        10, str(media), [(200.0, 260.0)], source="ai", kind="ad", weight=1
    )
    assert learned_ad >= 1
    assert db.query("SELECT * FROM ad_recon_outbox") == []

    # Learn another break [320, 380] to test merging split comskip breaks [320, 340] & [360, 380].
    adrecon.learn_from_recording(
        10, str(media), [(320.0, 380.0)], source="ai", kind="ad", weight=1
    )

    # New recording re-encoding with 12% bit flips.
    noisy = _flip_bits(fp, 0.12, seed=22)
    monkeypatch.setattr(audiomap, "fingerprint", lambda _path: noisy)

    comskip_breaks = [
        (40.0, 80.0),    # false positive theme song -> should be suppressed
        (320.0, 340.0),  # split break half 1 (20s gap to half 2)
        (360.0, 380.0),  # split break half 2
    ]
    refined, meta = adrecon.refine_breaks(str(media), comskip_breaks, duration_s=500.0, rec_id=11)
    assert meta["used"] is True
    assert meta["suppressed"] == 1
    assert meta["added"] >= 1
    assert not adrecon.busy(11)

    # Theme song suppressed; missed [200, 260] added; split [320..380] merged.
    assert len(refined) == 2
    assert refined[0][2] == "recon"
    assert 196.0 <= refined[0][0] <= 204.0 and 256.0 <= refined[0][1] <= 264.0
    assert refined[1][2] == "recon"
    assert 316.0 <= refined[1][0] <= 324.0 and 376.0 <= refined[1][1] <= 384.0


def test_max_signatures_cap_evicts_oldest_lowest_votes():
    fp = _synth_fp(int(100.0 / audiomap.STEP), seed=31)
    sigs = adrecon.extract_signatures(fp, [(10.0, 50.0)], kind="ad")
    base_sig = sigs[0]

    with db.tx() as c:
        for i in range(10):
            sid = f"{i:016x}"
            c.execute(
                "INSERT INTO ad_recon_signatures "
                "(sig_id, fp_b64, band0, band1, band2, band3, duration_s, kind, source, "
                "votes_pos, votes_neg, created_at, updated_at, last_matched_at) "
                "VALUES (?, ?, 0, 0, 0, 0, 30, 'ad', 'local', ?, 0, ?, ?, 0)",
                (sid, base_sig["fp_b64"], i + 1, 100 + i, 100 + i),
            )
        adrecon._prune_signatures(c, max_signatures=5)

    kept = [r["sig_id"] for r in db.query("SELECT sig_id FROM ad_recon_signatures")]
    assert len(kept) == 5
    # Highest votes (5..9) must survive.
    assert set(kept) == {f"{i:016x}" for i in range(5, 10)}


# ---------- 4. Strict zero-PII bundle sync ----------


def test_zero_pii_outbox_export_and_validation(monkeypatch, tmp_path):
    db.set_setting("adrecon_share", "1")
    media = tmp_path / "private_show_name_S01E01.ts"
    media.write_bytes(b"fake")
    fp = _synth_fp(int(120.0 / audiomap.STEP), seed=41)
    monkeypatch.setattr(audiomap, "fingerprint", lambda _path: fp)

    adrecon.learn_from_recording(99, str(media), [(20.0, 60.0)], source="ai", kind="ad")
    batch = adrecon.build_contribution_batch()
    assert len(batch) >= 1
    for item in batch:
        assert set(item.keys()) == adrecon.ALLOWED_CONTRIB_KEYS

    bundle_gz = adrecon.export_bundle()
    payload = json.loads(gzip.decompress(bundle_gz).decode("utf-8"))
    assert payload["version"] == 1
    for item in payload["signatures"]:
        assert set(item.keys()) == adrecon.ALLOWED_CONTRIB_KEYS
    assert "private_show_name" not in json.dumps(payload)

    # Extra keys, bad base64, wrong length, bad kind, bool duration must be rejected.
    valid = dict(batch[0])
    assert adrecon.validate_signature_item(valid) is not None
    assert adrecon.validate_signature_item({**valid, "filename": "leak.ts"}) is None
    assert adrecon.validate_signature_item({**valid, "fp_b64": "not-base64!!!"}) is None
    assert adrecon.validate_signature_item({**valid, "fp_b64": base64.b64encode(b"short").decode()}) is None
    assert adrecon.validate_signature_item({**valid, "kind": "promo"}) is None
    assert adrecon.validate_signature_item({**valid, "duration_s": True}) is None
    assert adrecon.validate_signature_item({**valid, "votes_pos": -1}) is None


def test_import_bundle_rejects_malformed_and_decompression_bombs():
    with pytest.raises(ValueError):
        adrecon.import_bundle(b"not-json-at-all")

    with pytest.raises(ValueError):
        adrecon.import_bundle(json.dumps({"version": 99, "signatures": []}).encode())

    # Decompression bomb: compresses huge zeros down tiny, exceeds max_bytes when inflated.
    bomb = gzip.compress(b" " * (200 * 1024))
    with pytest.raises(ValueError):
        adrecon.import_bundle(bomb, max_bytes=32 * 1024)


def test_sync_once_respects_share_opt_in_and_degrades_silently(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "https://recon.test.invalid")

    fp = _synth_fp(int(120.0 / audiomap.STEP), seed=51)
    sig = adrecon.extract_signatures(fp, [(20.0, 55.0)], kind="ad")[0]
    remote_item = {
        "sig_id": sig["sig_id"],
        "fp_b64": sig["fp_b64"],
        "duration_s": sig["duration_s"],
        "kind": "ad",
        "votes_pos": 4,
        "votes_neg": 0,
    }
    remote_gz = gzip.compress(json.dumps({"version": 1, "signatures": [remote_item]}).encode())

    # Enqueue one outbox item manually.
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_recon_outbox "
            "(sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg, queued_at) "
            "VALUES (?, ?, 35, 'ad', 1, 0, 100)",
            (hashlib.sha256(b"x").hexdigest()[:16], sig["fp_b64"]),
        )

    calls = []

    def fake_handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), dict(request.headers)))
        if request.method == "GET":
            return httpx.Response(200, content=remote_gz, headers={"ETag": '"v1"'})
        if request.method == "POST":
            return httpx.Response(200, json={"accepted": 1})
        return httpx.Response(404)

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(fake_handler))

    # With adrecon_share == "0", sync_once pulls ONLY and never pushes.
    res = adrecon.sync_once(force=True)
    assert res["ok"] is True
    assert res["pulled"] == 1
    assert res["pushed"] == 0
    assert [m for m, _, _ in calls] == ["GET"]
    assert db.get_setting("adrecon_etag") == '"v1"'
    assert len(db.query("SELECT * FROM ad_recon_outbox")) == 1

    # Verify zero cookies / install IDs / auth headers sent.
    _, _, hdrs = calls[0]
    assert "cookie" not in hdrs
    assert "authorization" not in hdrs

    # Turn sharing ON -> pushes outbox and clears pushed rows.
    calls.clear()
    db.set_setting("adrecon_share", "1")
    res2 = adrecon.sync_once(force=True)
    assert res2["ok"] is True
    assert res2["pushed"] == 1
    assert [m for m, _, _ in calls] == ["GET", "POST"]
    assert calls[0][2].get("if-none-match") == '"v1"'
    assert db.query("SELECT * FROM ad_recon_outbox") == []

    # 404 or network failure degrades silently without raising.
    def fail_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(fail_handler))
    res3 = adrecon.sync_once(force=True)
    assert res3["ok"] is False
    assert res3["pulled"] == 0
    assert res3["pushed"] == 0


def test_match_fingerprints_large_set_prefilter():
    n_frames = int(200.0 / audiomap.STEP)
    fp = _synth_fp(n_frames, seed=61)
    target = adrecon.extract_signatures(fp, [(60.0, 90.0)], kind="ad")
    assert len(target) >= 1

    # Exceed 64 signatures to exercise the vectorized two-half GEMM prefilter path.
    decoys = []
    for i in range(80):
        decoy_fp = _synth_fp(adrecon.FP_WINDOW, seed=1000 + i)
        raw = np.ascontiguousarray(decoy_fp, dtype="<u4").tobytes()
        decoys.append(
            {
                "sig_id": f"{i:016x}",
                "fp_b64": base64.b64encode(raw).decode("ascii"),
                "duration_s": 30,
                "kind": "ad",
            }
        )

    noisy = _flip_bits(fp, 0.15, seed=62)
    hits = adrecon.match_fingerprints(noisy, decoys + target)
    assert len(hits) == 1
    assert hits[0]["kind"] == "ad"
    assert hits[0]["ber"] <= adrecon.MAX_BER


def test_tracker_lru_eviction():
    for i in range(adrecon._MAX_TRACKERS + 20):
        adrecon.observe_position(1000 + i, 10.0, client_key=f"c{i}", now=100.0 + i)
    assert len(adrecon._trackers) == adrecon._MAX_TRACKERS


def test_stats_clear_local_and_tick(monkeypatch, tmp_path):
    db.set_setting("adrecon_share", "1")
    media = tmp_path / "show.ts"
    media.write_bytes(b"fake")
    fp = _synth_fp(int(120.0 / audiomap.STEP), seed=71)
    monkeypatch.setattr(audiomap, "fingerprint", lambda _path: fp)

    adrecon.learn_from_recording(55, str(media), [(20.0, 55.0)], source="ai", kind="ad")
    adrecon.observe_position(55, 10.0, now=100.0)

    st = adrecon.stats()
    assert st["enabled"] is True
    assert st["share"] is True
    assert st["signatures"] >= 1
    assert st["ad_signatures"] >= 1
    assert st["outbox"] >= 1

    sync_calls = {"n": 0}

    def fake_sync(*, force: bool = False):
        sync_calls["n"] += 1
        return {"ok": True, "pulled": 0, "pushed": 0, "note": ""}

    monkeypatch.setattr(adrecon, "sync_once", fake_sync)
    adrecon.tick(now=100)
    assert sync_calls["n"] == 0
    adrecon.tick(now=adrecon.PULL_INTERVAL_S + 10)
    assert sync_calls["n"] == 1

    deleted = adrecon.clear_local()
    assert deleted >= 1
    st2 = adrecon.stats()
    assert st2["signatures"] == 0
    assert st2["outbox"] == 0
    assert st2["feedback"] == 0


def test_sync_backoff_on_failure_and_force_bypass(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "https://recon.test.invalid")
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(404)

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(handler))

    t0 = 1_700_000_000
    # 1st failure -> 15 min backoff.
    adrecon.tick(now=t0)
    assert len(calls) == 1
    assert adrecon._sync_fail_count == 1

    # 5 seconds later: backed off, no retry.
    adrecon.tick(now=t0 + 5)
    assert len(calls) == 1

    # After 15 min -> 2nd failure -> 1 h backoff.
    adrecon.tick(now=t0 + 15 * 60)
    assert len(calls) == 2
    assert adrecon._sync_fail_count == 2
    adrecon.tick(now=t0 + 15 * 60 + 5)
    assert len(calls) == 2

    # After 1 h -> 3rd failure -> 6 h backoff.
    adrecon.tick(now=t0 + 15 * 60 + 60 * 60)
    assert len(calls) == 3
    assert adrecon._sync_fail_count == 3
    adrecon.tick(now=t0 + 15 * 60 + 60 * 60 + 5)
    assert len(calls) == 3

    # force=True bypasses backoff and resets on success.
    def ok_handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"ok-{request.method}")
        return httpx.Response(304)

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(ok_handler))
    res = adrecon.sync_once(force=True)
    assert res["ok"] is True
    assert adrecon._sync_fail_count == 0
    assert adrecon._sync_backoff_until == 0.0

    # Failure followed by clear_local() / shutdown() also resets backoff.
    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(handler))
    db.set_setting("adrecon_last_sync", "0")
    adrecon.tick(now=t0 + 100_000)
    assert adrecon._sync_fail_count == 1
    adrecon.clear_local()
    assert adrecon._sync_fail_count == 0
    assert adrecon._sync_backoff_until == 0.0

    adrecon.tick(now=t0 + 200_000)
    assert adrecon._sync_fail_count == 1
    adrecon.shutdown()
    assert adrecon._sync_fail_count == 0
    assert adrecon._sync_backoff_until == 0.0


def test_empty_outbox_with_share_on_does_not_spawn_worker_or_client(monkeypatch):
    now = int(adrecon._now())
    db.set_setting("adrecon_enabled", "1")
    db.set_setting("adrecon_share", "1")
    db.set_setting("adrecon_last_sync", str(now))
    db.set_setting("adrecon_last_push", "0")
    assert db.query("SELECT * FROM ad_recon_outbox") == []

    spawns = {"n": 0}
    orig_start = adrecon._start_worker_locked

    def spy_start():
        spawns["n"] += 1
        orig_start()

    clients = {"n": 0}
    orig_client = httpx.Client

    def spy_client(*args, **kwargs):
        clients["n"] += 1
        return orig_client(*args, **kwargs)

    monkeypatch.setattr(adrecon, "_start_worker_locked", spy_start)
    monkeypatch.setattr(httpx, "Client", spy_client)

    adrecon.tick()
    adrecon.tick(now=now + 5)
    adrecon._run_sync_if_due(now + 10)
    res = adrecon.sync_once(force=False)
    assert res["ok"] is True
    assert spawns["n"] == 0
    assert clients["n"] == 0


def test_demo_mode_suppresses_background_sync(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_DEMO", "1")
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "https://recon.test.invalid")
    db.set_setting("adrecon_last_sync", "0")

    called = {"n": 0}
    monkeypatch.setattr(adrecon, "sync_once", lambda **_kw: (called.__setitem__("n", called["n"] + 1) or {"ok": True}))

    adrecon.tick(now=adrecon.PULL_INTERVAL_S + 100)
    adrecon.tick()
    adrecon._run_sync_if_due(adrecon.PULL_INTERVAL_S + 200)
    assert called["n"] == 0
    assert adrecon._sync_pending is False


def test_sync_once_clears_cookies_and_disables_redirects(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "https://recon.test.invalid")
    db.set_setting("adrecon_share", "1")

    fp = _synth_fp(int(120.0 / audiomap.STEP), seed=88)
    sig = adrecon.extract_signatures(fp, [(20.0, 55.0)], kind="ad")[0]
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_recon_outbox "
            "(sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg, queued_at) "
            "VALUES (?, ?, 35, 'ad', 1, 0, 100)",
            (sig["sig_id"], sig["fp_b64"]),
        )

    bundle_gz = gzip.compress(json.dumps({"version": 1, "signatures": []}).encode())
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, dict(request.headers)))
        if request.method == "GET":
            return httpx.Response(
                200,
                content=bundle_gz,
                headers={"Set-Cookie": "__cf_bm=edge_track_123; Path=/; HttpOnly", "ETag": '"v2"'},
            )
        if request.method == "POST":
            return httpx.Response(200, json={"ok": True, "accepted": 1})
        return httpx.Response(404)

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(handler))
    res = adrecon.sync_once(force=True)
    assert res["ok"] is True
    assert res["pushed"] == 1
    assert [m for m, _ in seen] == ["GET", "POST"]
    for _, hdrs in seen:
        lower_keys = {k.lower() for k in hdrs}
        assert "cookie" not in lower_keys

    # Redirects must NOT be followed.
    def redir_handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, dict(request.headers)))
        return httpx.Response(302, headers={"Location": "https://evil.example/leak"})

    seen.clear()
    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(redir_handler))
    res_redir = adrecon.sync_once(force=True)
    assert res_redir["ok"] is False
    assert "HTTP 302" in res_redir["note"]
    assert len(seen) == 1


def test_sync_once_enforces_8mb_compressed_ceiling(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "https://recon.test.invalid")
    oversized = b"x" * (adrecon.MAX_BUNDLE_BYTES + 1024)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=oversized)

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(handler))
    res = adrecon.sync_once(force=True)
    assert res["ok"] is False
    assert res["pulled"] == 0
    assert "pull failed" in res["note"]


def test_concurrent_sync_once_does_not_double_push(monkeypatch):
    import threading

    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "https://recon.test.invalid")
    db.set_setting("adrecon_share", "1")
    fp = _synth_fp(int(120.0 / audiomap.STEP), seed=91)
    sig = adrecon.extract_signatures(fp, [(20.0, 55.0)], kind="ad")[0]
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_recon_outbox "
            "(sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg, queued_at) "
            "VALUES (?, ?, 35, 'ad', 1, 0, 100)",
            (sig["sig_id"], sig["fp_b64"]),
        )

    in_post = threading.Event()
    release_post = threading.Event()
    post_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(304)
        if request.method == "POST":
            post_count["n"] += 1
            in_post.set()
            release_post.wait(timeout=2.0)
            return httpx.Response(200, json={"ok": True, "accepted": 1})
        return httpx.Response(404)

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(handler))

    results = {}

    def run_first():
        results["first"] = adrecon.sync_once(force=True)

    t1 = threading.Thread(target=run_first)
    t1.start()
    assert in_post.wait(timeout=2.0)

    second = adrecon.sync_once(force=True)
    assert second == {
        "ok": True,
        "pulled": 0,
        "pushed": 0,
        "note": "Sync already in progress.",
    }

    release_post.set()
    t1.join(timeout=2.0)
    assert results["first"]["ok"] is True
    assert results["first"]["pushed"] == 1
    assert post_count["n"] == 1


def test_grader_ignores_immediate_keyframe_snap_under_1s():
    rec_id = 107
    _seed_breaks(rec_id, [(100.0, 220.0)])

    adrecon.observe_position(rec_id, 110.0, now=3000.0)
    adrecon.observe_position(rec_id, 221.0, event="skip", now=3002.0)

    # HLS keyframe snap 200 ms after clicking Skip ad must NOT record over_skip.
    assert adrecon.observe_position(rec_id, 215.0, now=3002.2) is None
    assert _feedback_rows(rec_id) == []

    # Subsequent steady playback still grades clean_skip.
    assert adrecon.observe_position(rec_id, 248.0, now=3031.0) == "clean_skip"
    rows = _feedback_rows(rec_id)
    assert len(rows) == 1
    assert rows[0]["outcome"] == "clean_skip"


def test_a_known_ad_claims_only_what_was_heard():
    """Ads move between breaks. The middle of an old 3-minute break, heard
    alone, used to claim 3 minutes from there: on football that was 12 minutes
    of the game marked as ads (2026-12-31)."""
    fp = _synth_fp(int(900.0 / audiomap.STEP), seed=77)
    sigs = adrecon.extract_signatures(fp, [(100.0, 280.0)], kind="ad")
    assert len(sigs) == 3
    other = _synth_fp(int(900.0 / audiomap.STEP), seed=78).copy()
    at = int(500.0 / audiomap.STEP)
    mid = int(round(102.0 / audiomap.STEP)) + (int(round(278.0 / audiomap.STEP))
                                               - int(round(102.0 / audiomap.STEP)) - adrecon.FP_WINDOW) // 2
    other[at:at + adrecon.FP_WINDOW] = fp[mid:mid + adrecon.FP_WINDOW]
    hits = adrecon.match_fingerprints(other, sigs)
    assert len(hits) == 1
    assert abs(hits[0]["start_s"] - 498.0) < 1.5 and hits[0]["end_s"] - hits[0]["start_s"] < 15.0
