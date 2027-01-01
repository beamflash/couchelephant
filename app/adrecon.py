"""Anonymous Chromaprint ad recon, implicit playback grading, and zero-PII sync."""

from __future__ import annotations

import base64
import contextlib
import gzip
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import threading
import time
from collections import OrderedDict
from typing import Any

import httpx
import numpy as np

from . import db, demo, recorder
from .plexrec import audiomap

log = logging.getLogger("couchelephant.adrecon")

FP_WINDOW = 64
FP_BYTES = FP_WINDOW * 4
FP_BITS = FP_WINDOW * 32
MAX_BER = 0.22
MIN_LEARN_BREAK_S = 15.0
MAX_LEARN_BREAK_S = 360.0
MAX_SIGNATURES = 20000
MERGE_GAP_S = 15.0
# Two known ads this close have another ad between them, not the program.
AD_JOIN_S = 30.0
PULL_INTERVAL_S = 24 * 3600
PUSH_INTERVAL_S = 6 * 3600
MAX_BUNDLE_BYTES = 8 * 1024 * 1024
_SYNC_BACKOFF_DELAYS = (15 * 60, 60 * 60, 6 * 60 * 60)
_MAX_TRACKERS = 128

ALLOWED_CONTRIB_KEYS = frozenset(
    {"sig_id", "fp_b64", "duration_s", "kind", "votes_pos", "votes_neg"}
)

_POPCOUNT_LUT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)
_SIG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_busy_lock = threading.Lock()
_busy_counts: dict[int, int] = {}

_tracker_lock = threading.Lock()
_trackers: OrderedDict[tuple[int, str], dict[str, Any]] = OrderedDict()

_sync_lock = threading.Lock()
_sync_backoff_until: float = 0.0
_sync_fail_count: int = 0
_stopping = threading.Event()
_worker_lock = threading.Lock()
_worker: threading.Thread | None = None
_active_rec_id: int | None = None
_refine_queue: OrderedDict[int, None] = OrderedDict()
_learn_queue: OrderedDict[int, dict[str, Any]] = OrderedDict()
_sync_pending = False


def _now() -> float:
    return time.time()


def busy(rec_id: int) -> bool:
    """True while recon is reading or queued to read this recording's file."""
    with _busy_lock:
        if _busy_counts.get(rec_id, 0) > 0:
            return True
    with _worker_lock:
        return (
            _active_rec_id == rec_id
            or rec_id in _refine_queue
            or rec_id in _learn_queue
        )


@contextlib.contextmanager
def _reading_file(rec_id: int):
    with _busy_lock:
        _busy_counts[rec_id] = _busy_counts.get(rec_id, 0) + 1
    try:
        yield
    finally:
        with _busy_lock:
            left = _busy_counts.get(rec_id, 0) - 1
            if left > 0:
                _busy_counts[rec_id] = left
            else:
                _busy_counts.pop(rec_id, None)


def recon_url() -> str:
    """Return configured base URL for anonymous community recon sync."""
    return os.environ.get(
        "COUCHELEPHANT_RECON_URL", "https://recon.couchelephant.app"
    ).strip().rstrip("/")


def _http_transport() -> httpx.BaseTransport | None:
    return None


def _enabled() -> bool:
    return (db.get_setting("adrecon_enabled") or "1") == "1"


def enabled() -> bool:
    """True when local ad recon is enabled."""
    return _enabled()


def has_signatures() -> bool:
    """Fast check for at least one trusted local or community signature."""
    try:
        row = db.one(
            "SELECT 1 FROM ad_recon_signatures "
            "WHERE (kind = 'ad' AND votes_pos >= 1 AND votes_pos > votes_neg) "
            "   OR (kind = 'not_ad' AND votes_pos >= 2 AND votes_pos >= 2 * votes_neg) "
            "LIMIT 1"
        )
        return row is not None
    except Exception:
        return False


def _share_enabled() -> bool:
    return (db.get_setting("adrecon_share") or "0") == "1"


# ---------- Implicit playback grader ----------


def _load_breaks(rec_id: int) -> list[tuple[float, float]]:
    rows = db.query(
        "SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rec_id,),
    )
    return [(float(r["start_s"]), float(r["end_s"])) for r in rows]


def _record_feedback(
    rec_id: int,
    break_start_s: float,
    break_end_s: float,
    outcome: str,
    implied_s: float | None,
    ts: float,
) -> bool:
    bs = round(float(break_start_s), 2)
    be = round(float(break_end_s), 2)
    imp = round(float(implied_s), 2) if implied_s is not None else None
    with db.tx() as c:
        if outcome != "over_skip":
            exists = c.execute(
                "SELECT 1 FROM ad_recon_feedback "
                "WHERE recording_id = ? AND ABS(break_start_s - ?) < 0.01 AND outcome = ? LIMIT 1",
                (rec_id, bs, outcome),
            ).fetchone()
            if exists:
                return False
        c.execute(
            "INSERT INTO ad_recon_feedback "
            "(recording_id, break_start_s, break_end_s, outcome, implied_s, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (rec_id, bs, be, outcome, imp, int(ts)),
        )
    return True


def _eval_pending_skip(
    ps: dict[str, Any], rec_id: int, seconds: float, ts: float
) -> tuple[bool, str | None]:
    """Evaluate an active pending_skip; returns (clear_pending, recorded_outcome)."""
    elapsed = ts - ps["landed_at"]
    if elapsed < 0:
        return True, None
    if 1.0 <= elapsed <= 15.0:
        if (ps["break_start"] - 10.0) <= seconds < (ps["break_end"] - 3.0):
            ok = _record_feedback(
                rec_id, ps["break_start"], ps["break_end"], "over_skip", seconds, ts
            )
            return True, ("over_skip" if ok else None)
        if (ps["landed_pos"] + elapsed + 8.0) < seconds <= (ps["landed_pos"] + elapsed + 180.0):
            ok = _record_feedback(
                rec_id, ps["break_start"], ps["break_end"], "under_skip", seconds, ts
            )
            return True, ("under_skip" if ok else None)
    if (
        elapsed >= 20.0
        and seconds >= ps["landed_pos"] + 25.0
        and abs((seconds - ps["landed_pos"]) - elapsed) <= 10.0
    ):
        ok = _record_feedback(
            rec_id, ps["break_start"], ps["break_end"], "clean_skip", None, ts
        )
        return True, ("clean_skip" if ok else None)
    if (
        seconds < ps["break_start"] - 10.0
        or seconds > ps["landed_pos"] + elapsed + 180.0
        or elapsed > 120.0
    ):
        return True, None
    return False, None


def _eval_pending_missed(
    pm: dict[str, Any], rec_id: int, seconds: float, ts: float
) -> tuple[bool, str | None]:
    """Evaluate an active pending_missed; returns (clear_pending, recorded_outcome)."""
    elapsed = ts - pm["jumped_at"]
    adv = seconds - pm["jump_to"]
    if elapsed < 0 or seconds < pm["jump_to"] - 5.0 or elapsed > 120.0:
        return True, None
    if elapsed >= 35.0 and adv >= 40.0 and abs(adv - elapsed) <= 12.0:
        ok = _record_feedback(
            rec_id, pm["jump_from"], pm["jump_to"], "missed_break", pm["jump_to"], ts
        )
        return True, ("missed_break" if ok else None)
    return False, None


def _match_skip_break(
    breaks: list[tuple[float, float]],
    prev_pos: float | None,
    seconds: float,
    dt: float,
    event: str,
) -> tuple[float, float] | None:
    if event == "skip":
        for bs, be in breaks:
            if abs(seconds - be) <= 8.0:
                return bs, be
        for bs, be in breaks:
            if prev_pos is not None and (bs - 3.0) <= prev_pos <= (be + 3.0) and seconds >= be - 8.0:
                return bs, be
        return None
    if prev_pos is None or not (0.0 <= dt <= 20.0):
        return None
    if (seconds - prev_pos) <= dt + 2.5:
        return None
    for bs, be in breaks:
        if (bs - 3.0) <= prev_pos <= (be - 3.0) and abs(seconds - be) <= 8.0:
            return bs, be
    return None


def _in_any_break(pos: float, breaks: list[tuple[float, float]]) -> bool:
    return any(bs <= pos <= be for bs, be in breaks)


def observe_position(
    rec_id: int,
    seconds: float,
    *,
    event: str = "",
    client_key: str = "default",
    now: float | None = None,
) -> str | None:
    """Track playback position updates to grade ad break skips silently."""
    try:
        if not _enabled():
            return None
        pos = float(seconds)
        if not math.isfinite(pos) or pos < 0.0:
            return None
        ts = float(_now() if now is None else now)
        if not math.isfinite(ts):
            return None
        key = (int(rec_id), str(client_key or "default"))

        with _tracker_lock:
            tr = _trackers.get(key)
            if tr is None:
                tr = {"prev": None, "pending_skip": None, "pending_missed": None}
                _trackers[key] = tr
                while len(_trackers) > _MAX_TRACKERS:
                    _trackers.popitem(last=False)
            else:
                _trackers.move_to_end(key)
            prev = tr["prev"]
            ps = dict(tr["pending_skip"]) if tr["pending_skip"] else None
            pm = dict(tr["pending_missed"]) if tr["pending_missed"] else None

        outcome: str | None = None
        clear_ps = False
        clear_pm = False

        if ps is not None:
            clear_ps, outcome = _eval_pending_skip(ps, rec_id, pos, ts)
        if outcome is None and pm is not None:
            clear_pm, outcome = _eval_pending_missed(pm, rec_id, pos, ts)

        new_ps: dict[str, Any] | None = None
        new_pm: dict[str, Any] | None = None
        prev_pos = prev[0] if prev is not None else None
        dt = max(0.0, ts - prev[1]) if prev is not None else 0.0
        dp = (pos - prev_pos) if prev_pos is not None else 0.0

        need_breaks = (event == "skip") or (
            prev is not None and 0.0 <= dt <= 25.0 and (dp > dt + 2.5 or 45.0 <= dp <= 240.0)
        )
        if outcome is None and need_breaks:
            breaks = _load_breaks(rec_id)
            if ps is None or clear_ps:
                matched = _match_skip_break(breaks, prev_pos, pos, dt, event)
                if matched is not None:
                    new_ps = {
                        "break_start": matched[0],
                        "break_end": matched[1],
                        "landed_at": ts,
                        "landed_pos": pos,
                    }
                    clear_pm = True
            if (
                new_ps is None
                and (ps is None or clear_ps)
                and (pm is None or clear_pm)
                and prev_pos is not None
                and 0.0 <= dt <= 25.0
                and 45.0 <= dp <= 240.0
                and not _in_any_break(prev_pos, breaks)
                and not _in_any_break(pos, breaks)
            ):
                new_pm = {"jump_from": prev_pos, "jump_to": pos, "jumped_at": ts}

        with _tracker_lock:
            cur = _trackers.get(key)
            if cur is not None:
                cur["prev"] = (pos, ts)
                if new_ps is not None:
                    cur["pending_skip"] = new_ps
                elif clear_ps:
                    cur["pending_skip"] = None
                if new_pm is not None:
                    cur["pending_missed"] = new_pm
                elif clear_pm:
                    cur["pending_missed"] = None

        return outcome
    except Exception:
        log.debug("observe_position ignored error", exc_info=True)
        return None


# ---------- Chromaprint extraction, vectorized matching & refinement ----------


def _has_bit_variation(win: np.ndarray) -> bool:
    ones = int(np.bitwise_count(win).sum())
    if min(ones, FP_BITS - ones) / float(FP_BITS) < 0.20:
        return False
    varied = int(np.bitwise_or.reduce(win) ^ np.bitwise_and.reduce(win)).bit_count()
    return (varied / 32.0) >= 0.20


def _band_keys(win: np.ndarray) -> tuple[int, int, int, int]:
    return (
        (int(win[0]) >> 16) & 0xFFFF,
        (int(win[16]) >> 16) & 0xFFFF,
        (int(win[32]) >> 16) & 0xFFFF,
        (int(win[48]) >> 16) & 0xFFFF,
    )


def extract_signatures(
    fp_arr: np.ndarray, breaks: list[tuple[float, float]], *, kind: str = "ad"
) -> list[dict[str, Any]]:
    """Extract representative 64-frame Chromaprint windows from breaks."""
    if kind not in ("ad", "not_ad"):
        raise ValueError(f"invalid kind: {kind!r}")
    fp = np.asarray(fp_arr, dtype=np.uint32)
    n_frames = len(fp)
    if n_frames < FP_WINDOW or not breaks:
        return []

    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    kind_bytes = kind.encode("utf-8")

    for start_s, end_s in breaks:
        dur = float(end_s) - float(start_s)
        if dur < MIN_LEARN_BREAK_S or dur > MAX_LEARN_BREAK_S:
            continue
        f0 = max(0, int(round((float(start_s) + 2.0) / audiomap.STEP)))
        f1 = min(n_frames, int(round((float(end_s) - 2.0) / audiomap.STEP)))
        avail = f1 - f0
        if avail < FP_WINDOW:
            continue

        w_start = f0
        w_end = f1 - FP_WINDOW
        w_mid = f0 + (avail - FP_WINDOW) // 2
        if avail < FP_WINDOW * 2:
            offsets = [w_start]
        elif avail < FP_WINDOW * 3:
            offsets = [w_start, w_end] if (w_end - w_start) >= (FP_WINDOW // 2) else [w_start]
        else:
            offsets = [w_start, w_mid, w_end]

        dur_clamped = max(10, min(240, int(round(dur))))
        for off in dict.fromkeys(offsets):
            win = fp[off : off + FP_WINDOW]
            if len(win) != FP_WINDOW or not _has_bit_variation(win):
                continue
            raw = np.ascontiguousarray(win, dtype="<u4").tobytes()
            sig_id = hashlib.sha256(raw + kind_bytes).hexdigest()[:16]
            if sig_id in seen_ids:
                continue
            seen_ids.add(sig_id)
            b0, b1, b2, b3 = _band_keys(win)
            out.append(
                {
                    "sig_id": sig_id,
                    "fp_b64": base64.b64encode(raw).decode("ascii"),
                    "band0": b0,
                    "band1": b1,
                    "band2": b2,
                    "band3": b3,
                    "duration_s": dur_clamped,
                    "kind": kind,
                }
            )
    return out


def _decode_sig_u8(fp_b64: str) -> np.ndarray | None:
    try:
        raw = base64.b64decode(fp_b64.encode("ascii"), validate=True)
    except Exception:
        return None
    if len(raw) != FP_BYTES:
        return None
    return np.frombuffer(raw, dtype=np.uint8)


def _prefilter_candidates(
    all_wins_u8: np.ndarray, sigs_u8: np.ndarray, max_ber: float
) -> list[np.ndarray]:
    """Use two-half float32 GEMM pigeonhole screen for large signature sets."""
    half_bits = FP_BITS // 2
    min_dot = half_bits * (1.0 - 2.0 * max_ber) - 1e-3
    n_wins = len(all_wins_u8)
    n_sigs = len(sigs_u8)
    hits_per_sig: list[list[np.ndarray]] = [[] for _ in range(n_sigs)]

    s_h0 = (np.unpackbits(sigs_u8[:, :128], axis=1).astype(np.float32) * 2.0 - 1.0).T
    s_h1 = (np.unpackbits(sigs_u8[:, 128:], axis=1).astype(np.float32) * 2.0 - 1.0).T
    chunk = 4096
    for start in range(0, n_wins, chunk):
        end = min(n_wins, start + chunk)
        w_blk = np.ascontiguousarray(all_wins_u8[start:end])
        w_h0 = np.unpackbits(w_blk[:, :128], axis=1).astype(np.float32) * 2.0 - 1.0
        w_h1 = np.unpackbits(w_blk[:, 128:], axis=1).astype(np.float32) * 2.0 - 1.0
        mask = ((w_h0 @ s_h0) >= min_dot) | ((w_h1 @ s_h1) >= min_dot)
        if mask.any():
            win_idx, sig_idx = np.nonzero(mask)
            for si in np.unique(sig_idx):
                hits_per_sig[int(si)].append(start + win_idx[sig_idx == si])
    return [np.concatenate(parts) if parts else np.empty(0, dtype=np.int64) for parts in hits_per_sig]


def match_fingerprints(
    fp_arr: np.ndarray,
    signatures: list[dict[str, Any]],
    *,
    max_ber: float = MAX_BER,
) -> list[dict[str, Any]]:
    """Slide candidate Chromaprint signatures over fp_arr and merge overlapping hits."""
    fp_u32 = np.asarray(fp_arr, dtype=np.uint32)
    if len(fp_u32) < FP_WINDOW or not signatures:
        return []

    parsed: list[tuple[dict[str, Any], np.ndarray]] = []
    for sig in signatures:
        b64 = sig.get("fp_b64")
        if not isinstance(b64, str):
            continue
        arr_u8 = _decode_sig_u8(b64)
        if arr_u8 is not None:
            parsed.append((sig, arr_u8))
    if not parsed:
        return []

    fp_u8 = np.ascontiguousarray(fp_u32.astype("<u4")).view(np.uint8)
    all_wins_u8 = np.lib.stride_tricks.sliding_window_view(fp_u8, FP_BYTES)[::4]
    n_wins = len(all_wins_u8)
    max_bits_err = int(math.floor(max_ber * FP_BITS + 1e-9))

    if len(parsed) > 64:
        sigs_mat = np.stack([p[1] for p in parsed], axis=0)
        cand_lists = _prefilter_candidates(all_wins_u8, sigs_mat, max_ber)
    else:
        all_wins_u64 = np.lib.stride_tricks.sliding_window_view(
            np.ascontiguousarray(fp_u32, dtype="<u4"), FP_WINDOW
        ).view(np.uint64).reshape(-1, FP_WINDOW // 2)
        cand_lists = []
        for _, sig_u8 in parsed:
            sig_u64 = np.ascontiguousarray(sig_u8).view(np.uint64)
            dists = np.bitwise_count(np.bitwise_xor(all_wins_u64, sig_u64)).sum(axis=1)
            cand_lists.append(np.flatnonzero(dists <= max_bits_err))

    raw_hits: list[dict[str, Any]] = []
    step_s = audiomap.STEP
    win_s = FP_WINDOW * step_s
    nms_radius = FP_WINDOW // 2

    for (sig, sig_u8), cand in zip(parsed, cand_lists):
        if len(cand) == 0:
            continue
        xor_u8 = np.bitwise_xor(all_wins_u8[cand], sig_u8)
        bit_errs = _POPCOUNT_LUT[xor_u8].sum(axis=1)
        valid = bit_errs <= max_bits_err
        if not valid.any():
            continue
        cand_v = cand[valid]
        bers_v = bit_errs[valid] / float(FP_BITS)

        # Keep local minimum BER per neighborhood to avoid duplicate adjacent hits.
        order = np.argsort(bers_v)
        suppressed = np.zeros(n_wins, dtype=bool)
        kind = sig.get("kind") or "ad"
        # An ad claims only what was heard. `duration_s` is the break it was
        # learned from, and ads move: claiming that much from here ran into
        # the program (12 minutes of a football game, 2026-12-31).
        dur = win_s if kind == "ad" else float(sig.get("duration_s") or win_s)
        sig_id = str(sig.get("sig_id") or "")
        for pos_i in order:
            idx = int(cand_v[pos_i])
            if suppressed[idx]:
                continue
            lo = max(0, idx - nms_radius)
            hi = min(n_wins, idx + nms_radius + 1)
            suppressed[lo:hi] = True
            ber = float(bers_v[pos_i])
            raw_hits.append(
                {
                    "t_hit": idx * step_s,
                    "dur": max(win_s, dur),
                    "kind": kind,
                    "ber": round(ber, 4),
                    "confidence": round(max(0.0, min(1.0, 1.0 - ber)), 4),
                    "sig_id": sig_id,
                }
            )

    if not raw_hits:
        return []

    merged: list[dict[str, Any]] = []
    for kind in ("ad", "not_ad"):
        khits = sorted((h for h in raw_hits if h["kind"] == kind), key=lambda h: h["t_hit"])
        if not khits:
            continue
        cur_start = max(0.0, khits[0]["t_hit"] - 2.0)
        cur_end = max(khits[0]["t_hit"] + win_s + 2.0, cur_start + khits[0]["dur"])
        cur_ber = khits[0]["ber"]
        cur_conf = khits[0]["confidence"]
        cur_sig = khits[0]["sig_id"]
        join = AD_JOIN_S if kind == "ad" else 0.0
        for h in khits[1:]:
            if h["t_hit"] <= cur_end + join:
                cur_end = max(cur_end, h["t_hit"] + win_s + 2.0)
                if h["ber"] < cur_ber:
                    cur_ber = h["ber"]
                    cur_conf = h["confidence"]
                    cur_sig = h["sig_id"]
            else:
                merged.append(
                    {
                        "start_s": round(cur_start, 2),
                        "end_s": round(cur_end, 2),
                        "kind": kind,
                        "ber": cur_ber,
                        "confidence": cur_conf,
                        "sig_id": cur_sig,
                    }
                )
                cur_start = max(0.0, h["t_hit"] - 2.0)
                cur_end = max(h["t_hit"] + win_s + 2.0, cur_start + h["dur"])
                cur_ber = h["ber"]
                cur_conf = h["confidence"]
                cur_sig = h["sig_id"]
        merged.append(
            {
                "start_s": round(cur_start, 2),
                "end_s": round(cur_end, 2),
                "kind": kind,
                "ber": cur_ber,
                "confidence": cur_conf,
                "sig_id": cur_sig,
            }
        )

    merged.sort(key=lambda m: m["start_s"])
    return merged


def _prune_signatures(conn, max_signatures: int = MAX_SIGNATURES) -> int:
    row = conn.execute("SELECT COUNT(*) AS cnt FROM ad_recon_signatures").fetchone()
    total = int(row["cnt"]) if row else 0
    excess = total - int(max_signatures)
    if excess <= 0:
        return 0
    conn.execute(
        "DELETE FROM ad_recon_signatures WHERE sig_id IN ("
        "  SELECT sig_id FROM ad_recon_signatures "
        "  ORDER BY (votes_pos - votes_neg) ASC, updated_at ASC, last_matched_at ASC "
        "  LIMIT ?"
        ")",
        (excess,),
    )
    return excess


def learn_from_recording(
    rec_id: int,
    src_path: str,
    breaks: list[tuple[float, float]],
    *,
    source: str = "ai",
    kind: str = "ad",
    weight: int = 1,
) -> int:
    """Fingerprint src_path and store representative signatures for breaks."""
    try:
        if not _enabled() or not breaks:
            return 0
        eligible = [
            (float(s), float(e))
            for s, e in breaks
            if MIN_LEARN_BREAK_S <= (float(e) - float(s)) <= MAX_LEARN_BREAK_S
        ]
        if not eligible:
            return 0
        with _reading_file(rec_id):
            fp_arr = audiomap.fingerprint(src_path)
        sigs = extract_signatures(fp_arr, eligible, kind=kind)
        if not sigs:
            return 0

        now = int(time.time())
        pos_inc = max(0, int(weight)) if weight >= 0 else 0
        neg_inc = max(0, -int(weight)) if weight < 0 else 0
        share = _share_enabled()

        with db.tx() as c:
            for s in sigs:
                c.execute(
                    "INSERT INTO ad_recon_signatures "
                    "(sig_id, fp_b64, band0, band1, band2, band3, duration_s, kind, source, "
                    "votes_pos, votes_neg, created_at, updated_at, last_matched_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0) "
                    "ON CONFLICT(sig_id) DO UPDATE SET "
                    "votes_pos = votes_pos + excluded.votes_pos, "
                    "votes_neg = votes_neg + excluded.votes_neg, "
                    "duration_s = excluded.duration_s, "
                    "updated_at = excluded.updated_at",
                    (
                        s["sig_id"],
                        s["fp_b64"],
                        s["band0"],
                        s["band1"],
                        s["band2"],
                        s["band3"],
                        s["duration_s"],
                        s["kind"],
                        source,
                        pos_inc,
                        neg_inc,
                        now,
                        now,
                    ),
                )
                if share:
                    c.execute(
                        "INSERT INTO ad_recon_outbox "
                        "(sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg, queued_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(sig_id) DO UPDATE SET "
                        "votes_pos = votes_pos + excluded.votes_pos, "
                        "votes_neg = votes_neg + excluded.votes_neg, "
                        "queued_at = excluded.queued_at",
                        (
                            s["sig_id"],
                            s["fp_b64"],
                            s["duration_s"],
                            s["kind"],
                            pos_inc,
                            neg_inc,
                            now,
                        ),
                    )
            _prune_signatures(c)
        return len(sigs)
    except Exception:
        log.warning("learn_from_recording failed for rec_id=%s", rec_id, exc_info=True)
        return 0


def _trusted_signatures() -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg "
        "FROM ad_recon_signatures "
        "WHERE (kind = 'ad' AND votes_pos >= 1 AND votes_pos > votes_neg) "
        "   OR (kind = 'not_ad' AND votes_pos >= 2 AND votes_pos >= 2 * votes_neg)"
    )
    return [dict(r) for r in rows]


def _overlap_seconds(a0: float, a1: float, spans: list[dict[str, Any]]) -> float:
    return sum(max(0.0, min(a1, float(sp["end_s"])) - max(a0, float(sp["start_s"]))) for sp in spans)


def _source_path(rec) -> str:
    if not rec:
        return ""
    if rec["state"] in ("scheduled", "recording"):
        src = recorder.broadcast_path(rec["uid"])
        return src if os.path.isfile(src) else ""
    if rec["recorded_by"] == "plex" and rec["state"] == "in_plex":
        src = rec["plex_path"] or rec["plex_final_path"] or ""
    else:
        src = recorder.broadcast_path(rec["uid"])
    if not src or not os.path.isfile(src):
        src = rec["library_path"] or rec["plex_path"] or rec["plex_final_path"] or ""
    return src if src and os.path.isfile(src) else ""


def _match_with_sigs(
    src_path: str,
    sigs: list[dict[str, Any]],
    *,
    rec_id: int | None = None,
) -> list[dict[str, Any]] | None:
    ctx = _reading_file(rec_id) if rec_id is not None else contextlib.nullcontext()
    with ctx:
        fp_arr = audiomap.fingerprint(src_path)
    if fp_arr is None or len(fp_arr) < FP_WINDOW:
        return None
    hits = match_fingerprints(fp_arr, sigs)
    if hits:
        now = int(_now())
        matched_ids = sorted({h["sig_id"] for h in hits if h.get("sig_id")})
        if matched_ids:
            with db.tx() as c:
                c.executemany(
                    "UPDATE ad_recon_signatures SET last_matched_at = ? WHERE sig_id = ?",
                    [(now, sid) for sid in matched_ids],
                )
    return hits


def match_recording(src_path: str, *, rec_id: int | None = None) -> list[dict[str, Any]]:
    """Fingerprint src_path and return matched recon hits, or [] if disabled/empty."""
    try:
        if not _enabled():
            return []
        sigs = _trusted_signatures()
        if not sigs:
            return []
        hits = _match_with_sigs(src_path, sigs, rec_id=rec_id)
        return hits if hits is not None else []
    except Exception:
        log.debug("match_recording failed for rec_id=%s", rec_id, exc_info=True)
        return []


def refine_breaks(
    src_path: str,
    comskip_breaks: list[tuple[float, float]],
    *,
    duration_s: float = 0.0,
    rec_id: int | None = None,
) -> tuple[list[tuple[float, float, str]], dict[str, Any]]:
    """Refine comskip breaks using local/community Chromaprint signatures."""
    fallback = [(float(s), float(e), "comskip") for s, e in comskip_breaks]
    meta_noop = {"used": False, "added": 0, "suppressed": 0}
    try:
        if not _enabled():
            return fallback, meta_noop
        sigs = _trusted_signatures()
        if not sigs:
            return fallback, meta_noop

        hits = _match_with_sigs(src_path, sigs, rec_id=rec_id)
        if hits is None:
            return fallback, meta_noop

        not_ad_hits = [h for h in hits if h["kind"] == "not_ad"]
        ad_hits = [h for h in hits if h["kind"] == "ad"]

        kept_comskip: list[tuple[float, float]] = []
        suppressed = 0
        for s, e in comskip_breaks:
            fs, fe = float(s), float(e)
            dur = max(1e-6, fe - fs)
            if not_ad_hits and (_overlap_seconds(fs, fe, not_ad_hits) / dur) >= 0.60:
                suppressed += 1
            else:
                kept_comskip.append((fs, fe))

        added = 0
        combined: list[tuple[float, float, str]] = [(s, e, "comskip") for s, e in kept_comskip]
        kept_dicts = [{"start_s": s, "end_s": e} for s, e in kept_comskip]
        for h in ad_hits:
            hs = max(0.0, float(h["start_s"]))
            he = float(h["end_s"])
            if duration_s > 0.0:
                he = min(he, float(duration_s))
            if he <= hs:
                continue
            if _overlap_seconds(hs, he, kept_dicts) < 0.80 * (he - hs):
                added += 1
            combined.append((hs, he, "recon"))

        combined.sort(key=lambda item: item[0])
        merged: list[tuple[float, float, str]] = []
        for s, e, src in combined:
            if not merged:
                merged.append((round(s, 2), round(e, 2), src))
                continue
            ps, pe, psrc = merged[-1]
            if s <= pe + MERGE_GAP_S:
                merged[-1] = (
                    ps,
                    round(max(pe, e), 2),
                    "recon" if (psrc == "recon" or src == "recon") else "comskip",
                )
            else:
                merged.append((round(s, 2), round(e, 2), src))

        return merged, {"used": True, "added": added, "suppressed": suppressed}
    except Exception:
        log.warning("refine_breaks failed, keeping comskip output", exc_info=True)
        return fallback, meta_noop


# ---------- Strict zero-PII bundle validation & sync ----------


def validate_signature_item(item: Any) -> dict[str, Any] | None:
    """Strictly validate one anonymous signature dict; reject any extra keys or bad shapes."""
    if not isinstance(item, dict):
        return None
    if not set(item.keys()).issubset(ALLOWED_CONTRIB_KEYS):
        return None
    if not {"sig_id", "fp_b64", "duration_s", "kind"}.issubset(item.keys()):
        return None

    sig_id = item["sig_id"]
    if not isinstance(sig_id, str) or not _SIG_ID_RE.fullmatch(sig_id):
        return None

    kind = item["kind"]
    if kind not in ("ad", "not_ad"):
        return None

    dur_raw = item["duration_s"]
    if isinstance(dur_raw, bool) or not isinstance(dur_raw, (int, float)):
        return None
    if not math.isfinite(float(dur_raw)):
        return None
    duration_s = max(10, min(240, int(round(float(dur_raw)))))

    fp_b64 = item["fp_b64"]
    if not isinstance(fp_b64, str) or not fp_b64:
        return None
    arr_u8 = _decode_sig_u8(fp_b64)
    if arr_u8 is None:
        return None
    canonical_b64 = base64.b64encode(arr_u8.tobytes()).decode("ascii")

    vpos = item.get("votes_pos", 1)
    vneg = item.get("votes_neg", 0)
    if isinstance(vpos, bool) or not isinstance(vpos, int) or vpos < 0 or vpos > 1_000_000:
        return None
    if isinstance(vneg, bool) or not isinstance(vneg, int) or vneg < 0 or vneg > 1_000_000:
        return None

    return {
        "sig_id": sig_id,
        "fp_b64": canonical_b64,
        "duration_s": duration_s,
        "kind": kind,
        "votes_pos": vpos,
        "votes_neg": vneg,
    }


def export_bundle() -> bytes:
    """Export validated zero-PII signatures as gzip-compressed JSON."""
    rows = db.query(
        "SELECT sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg "
        "FROM ad_recon_signatures WHERE votes_pos > votes_neg "
        "ORDER BY (votes_pos - votes_neg) DESC, updated_at DESC LIMIT ?",
        (MAX_SIGNATURES,),
    )
    items: list[dict[str, Any]] = []
    for r in rows:
        clean = validate_signature_item(dict(r))
        if clean is not None:
            items.append(clean)
    payload = json.dumps({"version": 1, "signatures": items}, separators=(",", ":")).encode("utf-8")
    return gzip.compress(payload)


def _safe_decompress(raw: bytes, max_bytes: int) -> bytes:
    if len(raw) > max_bytes:
        raise ValueError("bundle payload exceeds max_bytes")
    if raw[:2] != b"\x1f\x8b":
        return raw
    chunks: list[bytes] = []
    total = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as gz:
            while True:
                blk = gz.read(65536)
                if not blk:
                    break
                total += len(blk)
                if total > max_bytes:
                    raise ValueError("decompressed bundle exceeds max_bytes")
                chunks.append(blk)
    except OSError as exc:
        raise ValueError("invalid gzip bundle") from exc
    return b"".join(chunks)


def import_bundle(raw_gz_or_json: bytes, *, max_bytes: int = MAX_BUNDLE_BYTES) -> int:
    """Validate and merge a community bundle safely into ad_recon_signatures."""
    if not isinstance(raw_gz_or_json, (bytes, bytearray)):
        raise ValueError("bundle must be bytes")
    data_bytes = _safe_decompress(bytes(raw_gz_or_json), max_bytes)
    try:
        doc = json.loads(data_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("malformed bundle JSON") from exc

    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("signatures"), list):
        raise ValueError("invalid bundle schema")

    now = int(time.time())
    imported = 0
    with db.tx() as c:
        for raw_item in doc["signatures"]:
            clean = validate_signature_item(raw_item)
            if clean is None:
                continue
            arr_u8 = _decode_sig_u8(clean["fp_b64"])
            if arr_u8 is None:
                continue
            win = np.frombuffer(arr_u8.tobytes(), dtype="<u4")
            b0, b1, b2, b3 = _band_keys(win)
            c.execute(
                "INSERT INTO ad_recon_signatures "
                "(sig_id, fp_b64, band0, band1, band2, band3, duration_s, kind, source, "
                "votes_pos, votes_neg, created_at, updated_at, last_matched_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'community', ?, ?, ?, ?, 0) "
                "ON CONFLICT(sig_id) DO UPDATE SET "
                "votes_pos = MAX(votes_pos, excluded.votes_pos), "
                "votes_neg = MAX(votes_neg, excluded.votes_neg), "
                "duration_s = excluded.duration_s, "
                "updated_at = excluded.updated_at",
                (
                    clean["sig_id"],
                    clean["fp_b64"],
                    b0,
                    b1,
                    b2,
                    b3,
                    clean["duration_s"],
                    clean["kind"],
                    clean["votes_pos"],
                    clean["votes_neg"],
                    now,
                    now,
                ),
            )
            imported += 1
        _prune_signatures(c)
    return imported


def build_contribution_batch(limit: int = 200) -> list[dict[str, Any]]:
    """Return a randomly shuffled, strictly zero-PII contribution batch from outbox."""
    rows = db.query(
        "SELECT sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg "
        "FROM ad_recon_outbox LIMIT ?",
        (max(1, int(limit)),),
    )
    batch: list[dict[str, Any]] = []
    for r in rows:
        clean = validate_signature_item(dict(r))
        if clean is not None:
            batch.append(clean)
    random.SystemRandom().shuffle(batch)
    return batch


def _has_outbox() -> bool:
    try:
        return db.one("SELECT 1 FROM ad_recon_outbox LIMIT 1") is not None
    except Exception:
        return False


def _record_sync_failure(now_ts: float) -> None:
    global _sync_fail_count, _sync_backoff_until
    _sync_fail_count += 1
    delay = _SYNC_BACKOFF_DELAYS[min(_sync_fail_count - 1, len(_SYNC_BACKOFF_DELAYS) - 1)]
    _sync_backoff_until = float(now_ts) + delay


def _reset_sync_backoff() -> None:
    global _sync_fail_count, _sync_backoff_until
    _sync_fail_count = 0
    _sync_backoff_until = 0.0


def sync_once(*, force: bool = False) -> dict[str, Any]:
    """Pull community bundle (if enabled) and push outbox (only if adrecon_share=='1')."""
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "pulled": 0, "pushed": 0, "note": "Sync already in progress."}

    try:
        enabled = _enabled()
        share = _share_enabled()
        if not enabled and not force:
            return {"ok": True, "pulled": 0, "pushed": 0, "note": "disabled"}

        now_f = float(_now())
        now = int(now_f)
        if not force and now_f < _sync_backoff_until:
            return {"ok": False, "pulled": 0, "pushed": 0, "note": "backoff"}

        base = recon_url()
        if not base:
            if not force:
                _record_sync_failure(now_f)
            return {"ok": False, "pulled": 0, "pushed": 0, "note": "no recon url"}

        last_sync = int(db.get_setting("adrecon_last_sync") or "0")
        last_push = int(db.get_setting("adrecon_last_push") or "0")
        etag = (db.get_setting("adrecon_etag") or "").strip()

        do_pull = (enabled or force) and (force or (now - last_sync) >= PULL_INTERVAL_S)
        do_push = share and (force or (now - last_push) >= PUSH_INTERVAL_S) and _has_outbox()
        batch = build_contribution_batch(limit=200) if do_push else []
        if not do_pull and not batch:
            return {"ok": True, "pulled": 0, "pushed": 0, "note": ""}

        pulled = 0
        pushed = 0
        ok = True
        did_sync = False
        notes: list[str] = []

        try:
            with httpx.Client(
                transport=_http_transport(),
                timeout=15.0,
                follow_redirects=False,
                headers={"User-Agent": "CouchElephant-Recon/1"},
            ) as client:
                if do_pull:
                    req_headers = {"If-None-Match": etag} if etag else {}
                    client.cookies.clear()
                    try:
                        with client.stream(
                            "GET", f"{base}/v1/bundle.json.gz", headers=req_headers
                        ) as resp:
                            if resp.status_code == 304:
                                db.set_setting("adrecon_last_sync", str(now))
                                did_sync = True
                            elif resp.status_code == 200:
                                total = 0
                                chunks: list[bytes] = []
                                for chunk in resp.iter_bytes():
                                    if not chunk:
                                        continue
                                    total += len(chunk)
                                    if total > MAX_BUNDLE_BYTES:
                                        raise ValueError("bundle exceeds MAX_BUNDLE_BYTES")
                                    chunks.append(chunk)
                                pulled = import_bundle(
                                    b"".join(chunks), max_bytes=MAX_BUNDLE_BYTES
                                )
                                new_etag = (resp.headers.get("etag") or "").strip()
                                if new_etag:
                                    db.set_setting("adrecon_etag", new_etag)
                                db.set_setting("adrecon_last_sync", str(now))
                                did_sync = True
                            else:
                                ok = False
                                notes.append(f"pull HTTP {resp.status_code}")
                    except Exception as exc:
                        ok = False
                        notes.append(f"pull failed: {type(exc).__name__}")

                if batch:
                    client.cookies.clear()
                    try:
                        resp = client.post(
                            f"{base}/v1/contribute",
                            json={"version": 1, "signatures": batch},
                        )
                        if 200 <= resp.status_code < 300:
                            sids = [(item["sig_id"],) for item in batch]
                            with db.tx() as c:
                                c.executemany(
                                    "DELETE FROM ad_recon_outbox WHERE sig_id = ?", sids
                                )
                            db.set_setting("adrecon_last_push", str(now))
                            pushed = len(batch)
                            did_sync = True
                        else:
                            ok = False
                            notes.append(f"push HTTP {resp.status_code}")
                    except Exception as exc:
                        ok = False
                        notes.append(f"push failed: {type(exc).__name__}")
        except Exception as exc:
            ok = False
            notes.append(f"sync failed: {type(exc).__name__}")

        if ok and did_sync:
            _reset_sync_backoff()
        elif not ok and not force:
            _record_sync_failure(now_f)

        return {"ok": ok, "pulled": pulled, "pushed": pushed, "note": "; ".join(notes)}
    finally:
        _sync_lock.release()


def stats() -> dict[str, Any]:
    """Return local recon counts and settings summary."""
    try:
        sig_row = db.one(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN kind = 'ad' THEN 1 ELSE 0 END) AS ads, "
            "SUM(CASE WHEN kind = 'not_ad' THEN 1 ELSE 0 END) AS not_ads "
            "FROM ad_recon_signatures"
        )
        out_row = db.one("SELECT COUNT(*) AS cnt FROM ad_recon_outbox")
        fb_row = db.one("SELECT COUNT(*) AS cnt FROM ad_recon_feedback")
        return {
            "enabled": _enabled(),
            "share": _share_enabled(),
            "signatures": int(sig_row["total"] or 0) if sig_row else 0,
            "ad_signatures": int(sig_row["ads"] or 0) if sig_row else 0,
            "not_ad_signatures": int(sig_row["not_ads"] or 0) if sig_row else 0,
            "outbox": int(out_row["cnt"] or 0) if out_row else 0,
            "feedback": int(fb_row["cnt"] or 0) if fb_row else 0,
            "last_sync": int(db.get_setting("adrecon_last_sync") or "0"),
            "last_push": int(db.get_setting("adrecon_last_push") or "0"),
        }
    except Exception:
        return {
            "enabled": False,
            "share": False,
            "signatures": 0,
            "ad_signatures": 0,
            "not_ad_signatures": 0,
            "outbox": 0,
            "feedback": 0,
            "last_sync": 0,
            "last_push": 0,
        }


def clear_local() -> int:
    """Delete all stored recon signatures, feedback, and outbox rows."""
    with _tracker_lock:
        _trackers.clear()
    with db.tx() as c:
        sigs = c.execute("DELETE FROM ad_recon_signatures").rowcount
        c.execute("DELETE FROM ad_recon_feedback")
        c.execute("DELETE FROM ad_recon_outbox")
    db.set_setting("adrecon_etag", "")
    db.set_setting("adrecon_last_sync", "0")
    db.set_setting("adrecon_last_push", "0")
    _reset_sync_backoff()
    return max(0, int(sigs))


def _has_promotable_feedback() -> bool:
    try:
        clean = db.one(
            "SELECT 1 FROM ad_recon_feedback WHERE learned = 0 AND outcome = 'clean_skip' LIMIT 1"
        )
        if clean is not None:
            return True
        over = db.one(
            "SELECT 1 FROM ad_recon_feedback WHERE learned = 0 AND outcome = 'over_skip' "
            "GROUP BY recording_id, ROUND(break_start_s, 1), ROUND(break_end_s, 1) "
            "HAVING COUNT(*) >= 2 LIMIT 1"
        )
        return over is not None
    except Exception:
        return False


def _mark_feedback_learned(ids: list[int]) -> None:
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    with db.tx() as c:
        c.execute(f"UPDATE ad_recon_feedback SET learned = 1 WHERE id IN ({marks})", ids)


def _promote_feedback() -> None:
    """Promote un-learned clean_skip and >=2 over_skip rows into signatures."""
    if _stopping.is_set() or not _enabled():
        return
    clean_rows = db.query(
        "SELECT id, recording_id, break_start_s, break_end_s "
        "FROM ad_recon_feedback WHERE learned = 0 AND outcome = 'clean_skip' "
        "ORDER BY id LIMIT 100"
    )
    by_rec: dict[int, list[Any]] = {}
    for r in clean_rows:
        by_rec.setdefault(int(r["recording_id"]), []).append(r)
    for rec_id, rows in by_rec.items():
        if _stopping.is_set():
            return
        src = _source_path(recorder.get(rec_id))
        if src:
            learn_from_recording(
                rec_id,
                src,
                [(float(r["break_start_s"]), float(r["break_end_s"])) for r in rows],
                source="feedback",
                kind="ad",
                weight=1,
            )
        _mark_feedback_learned([int(r["id"]) for r in rows])

    over_rows = db.query(
        "SELECT id, recording_id, break_start_s, break_end_s "
        "FROM ad_recon_feedback WHERE learned = 0 AND outcome = 'over_skip' "
        "ORDER BY id"
    )
    groups: dict[tuple[int, float, float], list[Any]] = {}
    for r in over_rows:
        gk = (int(r["recording_id"]), round(float(r["break_start_s"]), 1), round(float(r["break_end_s"]), 1))
        groups.setdefault(gk, []).append(r)
    for (rec_id, _, _), grp in groups.items():
        if len(grp) < 2:
            continue
        if _stopping.is_set():
            return
        src = _source_path(recorder.get(rec_id))
        if src:
            learn_from_recording(
                rec_id,
                src,
                [(float(grp[0]["break_start_s"]), float(grp[0]["break_end_s"]))],
                source="feedback",
                kind="not_ad",
                weight=len(grp),
            )
        _mark_feedback_learned([int(r["id"]) for r in grp])


def _run_refine(rec_id: int) -> None:
    if _stopping.is_set() or not _enabled():
        return
    rec = recorder.get(rec_id)
    if not rec or rec["ads_ai_state"] == "done":
        return
    src = _source_path(rec)
    if not src:
        return
    comskip_breaks = _load_breaks(rec_id)
    dur = 0.0
    if rec["ended_at"] and rec["started_at"] and rec["ended_at"] > rec["started_at"]:
        dur = float(rec["ended_at"] - rec["started_at"])
    refined, meta = refine_breaks(src, comskip_breaks, duration_s=dur, rec_id=rec_id)
    if not meta.get("used") or _stopping.is_set():
        return
    with db.tx() as c:
        row = c.execute("SELECT ads_ai_state FROM recordings WHERE id = ?", (rec_id,)).fetchone()
        if not row or row["ads_ai_state"] == "done":
            return
        c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
            "VALUES (?, ?, ?, 1, ?)",
            [(rec_id, s, e, bsrc) for s, e, bsrc in refined],
        )


def _run_learn(job: dict[str, Any]) -> None:
    if _stopping.is_set() or not _enabled():
        return
    rec_id = int(job["rec_id"])
    breaks = job.get("breaks") or []
    if breaks:
        src = _source_path(recorder.get(rec_id))
        if src:
            learn_from_recording(
                rec_id,
                src,
                breaks,
                source=str(job.get("source") or "ai"),
                kind="ad",
                weight=1,
            )


def _run_sync_if_due(ts: int) -> None:
    if _stopping.is_set() or not _enabled() or demo.enabled():
        return
    if ts < _sync_backoff_until:
        return
    try:
        last_sync = int(db.get_setting("adrecon_last_sync") or "0")
        last_push = int(db.get_setting("adrecon_last_push") or "0")
        due_pull = (ts - last_sync) >= PULL_INTERVAL_S
        due_push = _share_enabled() and (ts - last_push) >= PUSH_INTERVAL_S and _has_outbox()
        if due_pull or due_push:
            prev_fails = _sync_fail_count
            res = sync_once(force=False)
            note = str(res.get("note") or "")
            if note in ("Sync already in progress.", "backoff", "disabled"):
                return
            if not res.get("ok"):
                if _sync_fail_count == prev_fails:
                    _record_sync_failure(ts)
                else:
                    # Keep backoff aligned with caller clock when tick(now=...) is used.
                    delay = _SYNC_BACKOFF_DELAYS[
                        min(_sync_fail_count - 1, len(_SYNC_BACKOFF_DELAYS) - 1)
                    ]
                    globals()["_sync_backoff_until"] = float(ts) + delay
            else:
                _reset_sync_backoff()
    except Exception:
        log.debug("adrecon sync error ignored", exc_info=True)


def _worker_loop() -> None:
    global _worker, _active_rec_id, _sync_pending
    while not _stopping.is_set():
        refine_id: int | None = None
        learn_job: dict[str, Any] | None = None
        do_sync = False
        with _worker_lock:
            if _stopping.is_set():
                _worker = None
                return
            if _refine_queue:
                refine_id = next(iter(_refine_queue))
                _active_rec_id = refine_id
                _refine_queue.pop(refine_id, None)
            elif _learn_queue:
                lk = next(iter(_learn_queue))
                learn_job = _learn_queue.pop(lk)
                _active_rec_id = lk
            elif _sync_pending:
                _sync_pending = False
                do_sync = True
            else:
                if not _has_promotable_feedback():
                    _worker = None
                    return

        try:
            if refine_id is not None:
                _run_refine(refine_id)
            elif learn_job is not None:
                _run_learn(learn_job)
                _promote_feedback()
            elif do_sync:
                _run_sync_if_due(int(_now()))
            else:
                _promote_feedback()
                # Exit if feedback had nothing left to promote (e.g. disabled).
                if not _has_promotable_feedback():
                    with _worker_lock:
                        if not (_refine_queue or _learn_queue or _sync_pending):
                            _worker = None
                            return
                else:
                    # Avoid tight loop if disabled mid-run.
                    if not _enabled():
                        with _worker_lock:
                            _worker = None
                            return
        except Exception:
            log.debug("adrecon worker job failed", exc_info=True)
        finally:
            if refine_id is not None or learn_job is not None:
                with _worker_lock:
                    _active_rec_id = None


def _start_worker_locked() -> None:
    global _worker
    if _stopping.is_set():
        return
    if _worker is not None and _worker.is_alive():
        return
    _worker = threading.Thread(target=_worker_loop, daemon=True, name="ce-adrecon")
    _worker.start()


def queue_refine(rec_id: int) -> bool:
    """Queue background non-AI recon refinement for a finished recording."""
    if _stopping.is_set() or not _enabled():
        return False
    rid = int(rec_id)
    with _worker_lock:
        if _stopping.is_set():
            return False
        _refine_queue[rid] = None
        _start_worker_locked()
    return True


def queue_learn(
    rec_id: int,
    *,
    source: str = "ai",
    breaks: list[tuple[float, float]] | None = None,
) -> bool:
    """Queue background Chromaprint signature extraction for verified breaks."""
    if _stopping.is_set() or not _enabled():
        return False
    rid = int(rec_id)
    clean_breaks = [(float(s), float(e)) for s, e in (breaks or [])]
    with _worker_lock:
        if _stopping.is_set():
            return False
        _learn_queue[rid] = {"rec_id": rid, "source": str(source), "breaks": clean_breaks}
        _start_worker_locked()
    return True


def tick(now: int | None = None) -> None:
    """Periodic hook to promote feedback, run queued jobs, and sync when due."""
    global _sync_pending
    if _stopping.is_set() or not _enabled() or demo.enabled():
        return
    try:
        ts = int(_now() if now is None else now)
        if ts >= _sync_backoff_until:
            last_sync = int(db.get_setting("adrecon_last_sync") or "0")
            last_push = int(db.get_setting("adrecon_last_push") or "0")
            due_sync = (ts - last_sync) >= PULL_INTERVAL_S or (
                _share_enabled()
                and (ts - last_push) >= PUSH_INTERVAL_S
                and _has_outbox()
            )
            if due_sync:
                if now is not None:
                    _run_sync_if_due(ts)
                else:
                    with _worker_lock:
                        _sync_pending = True
                        _start_worker_locked()

        if _has_promotable_feedback():
            with _worker_lock:
                _start_worker_locked()
    except Exception:
        log.debug("adrecon tick error ignored", exc_info=True)


def shutdown() -> None:
    """Stop the background worker thread and reset in-memory trackers."""
    global _worker, _active_rec_id, _sync_pending
    _stopping.set()
    with _worker_lock:
        _refine_queue.clear()
        _learn_queue.clear()
        _sync_pending = False
        w = _worker
    if w is not None and w.is_alive() and w is not threading.current_thread():
        w.join(timeout=5.0)
    with _worker_lock:
        if _worker is w and (w is None or not w.is_alive()):
            _worker = None
        _active_rec_id = None
    with _tracker_lock:
        _trackers.clear()
    _reset_sync_backoff()
    _stopping.clear()
