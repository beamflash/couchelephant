"""Two-pass AI vision commercial detection, backfill queue, and handover coordination."""

from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import logging
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from . import adrecon, adskip, aiservices, db, health, recorder

log = logging.getLogger("couchelephant.advision")

TILE_W = 240
TILE_H = 135
TILE_GAP = 4
SHEET_PAD = 4
HEADER_H = 30

PASS1_COLS = 6
PASS1_ROWS = 8
PASS1_TILES = PASS1_COLS * PASS1_ROWS
PASS1_STEP_SHORT = 15
PASS1_STEP_LONG = 20
LONG_RECORDING_S = 5400

PASS2_COLS = 5
PASS2_STEP_S = 2
PASS2_WINDOW_S = 20

EXPAND_COLS = 6
EXPAND_STEP_S = 5
EXPAND_BACK_S = 120
EXPAND_PAST_S = 15
MAX_EXPAND_STEPS = 2

MIN_BREAK_S = 15.0
MAX_BREAK_S = 660.0
MAX_AD_RATIO = 0.55
MERGE_GAP_S = 15.0

LIVE_CHUNK_SECONDS = 12 * 60
# Someone is watching a live TV session now, so it is checked in shorter
# pieces: a break is found within minutes, not a quarter hour.
LIVE_SESSION_CHUNK_SECONDS = 6 * 60
# A break whose end is this close to how far the checks have reached may
# still be growing; players are not offered it yet. Two Pass 1 tiles of the
# program after it close it.
OPEN_EDGE_S = 40.0
# A check that ends inside a break looks again this soon, so Skip ad comes a
# few minutes after the break ends, not at the next regular check (owner,
# 2026-12-16: Skip came 3 to 10 minutes late on live tests).
FOLLOW_UP_S = 150.0
# A break the standard detector saw end starts a check once this much of the
# program after it is in.
STD_END_WAIT_S = 30.0
SUMMARY_EVERY_S = 6 * 3600
STATS_KEEP = 400
AUTH_CHECK_INTERVAL_S = 6 * 3600
FFMPEG_TIMEOUT_S = 120.0
# A long recording makes many steps, and one bad step (a damaged spot, a reply
# in prose) used to throw the whole check away. Now it is skipped, and the
# check fails only when more than this share of its steps fail.
MAX_FAILED_STEP_SHARE = 0.5
DB_RETRY_TRIES = 5
DB_RETRY_PAUSE_S = 2.0
FFPROBE_TIMEOUT_S = 30.0
HTTP_WORKERS = 3

PASS1_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "breaks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start_s": {"type": "number"},
                    "end_s": {"type": "number"},
                    "continues_left": {"type": "boolean"},
                    "continues_right": {"type": "boolean"},
                },
                "required": ["start_s", "end_s", "continues_left", "continues_right"],
            },
        }
    },
    "required": ["breaks"],
}

PASS2_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_ad": {"type": "boolean"},
        "start_s": {"type": "number"},
        "end_s": {"type": "number"},
        "needs_expand_left": {"type": "boolean"},
        "needs_expand_right": {"type": "boolean"},
    },
    "required": ["is_ad", "start_s", "end_s", "needs_expand_left", "needs_expand_right"],
}

EXPAND_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "edge_s": {"type": "number"},
        "still_in_ad": {"type": "boolean"},
    },
    "required": ["edge_s", "still_in_ad"],
}

_worker_lock = threading.Lock()
# Two lanes (owner, 2026-12-16): live TV always has its own, so a backfill of
# old recordings never makes a live stream wait; recorded media queues in 1 to
# 4 lanes (Settings: adskip_ai_recorded_lanes, default 1).
_worker: threading.Thread | None = None          # recorded lane 1
_worker_stop: threading.Event | None = None
_live_worker: threading.Thread | None = None
_live_stop: threading.Event | None = None
_extra_workers: list[tuple[threading.Thread, threading.Event]] = []   # recorded lanes 2 to 4
_claim_lock = threading.RLock()   # taken again inside _next_finished_recording
_claimed: set[int] = set()       # recordings a lane is working on now
MAX_RECORDED_LANES = 4
_stopping = threading.Event()

_busy_lock = threading.Lock()
_busy_counts: dict[int, int] = {}
_active_procs: set[subprocess.Popen] = set()

_live_lock = threading.Lock()
_live_progress: dict[int, float] = {}
_last_auth_check: int = 0
_last_day: str | None = None
_FONT = ImageFont.load_default()


def live_frontier(rec_id: int) -> float:
    """Return the furthest timestamp covered by live AI detection for rec_id.
    Kept in the database too, so a restart neither checks (and pays for) the
    same minutes again nor hides breaks already found."""
    with _live_lock:
        if rec_id not in _live_progress:
            _live_progress[rec_id] = _edge_of(_saved_progress().get(str(rec_id)))
        return float(_live_progress[rec_id])


def live_checks_on() -> bool:
    """True when AI checks run on live TV and recordings in progress now: on,
    a service chosen, and that service neither paused nor out of budget."""
    if db.get_setting("adskip_ai_enabled") != "1" or db.get_setting("adskip_ai_live") != "1":
        return False
    prov, _ = _provider_for(is_live=True)
    if not prov or prov not in aiservices.PROVIDERS or aiservices.is_paused(prov):
        return False
    try:
        aiservices.check_budget(prov)
    except aiservices.AIError:
        return False
    return True


def _break_open(rec_id: int) -> bool:
    """The last live check ended inside a break."""
    entry = _saved_progress().get(str(rec_id))
    return isinstance(entry, dict) and bool(entry.get("open"))


def _edge_of(entry: Any) -> float:
    if isinstance(entry, dict):
        return float(entry.get("edge", 0.0))
    return float(entry or 0.0)


def checked_windows(rec_id: int) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """The live pieces the AI checked: (finished, failed). Where it failed, the
    standard detector's breaks stand; where it finished, its own do."""
    entry = _saved_progress().get(str(rec_id))
    if not isinstance(entry, dict):
        return [], []
    def pairs(key):
        return [(float(a), float(b)) for a, b in entry.get(key, []) if b > a]
    return pairs("ok"), pairs("failed")


def _saved_progress() -> dict[str, float]:
    try:
        data = json.loads(db.get_setting("adskip_ai_live_progress") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _set_progress(rec_id: int, value: float | None,
                  window: tuple[float, float] | None = None, ok: bool = True,
                  open_end: bool = False) -> None:
    """Remember (or with None, forget) how far a recording's live checks reached,
    and whether the piece just checked finished or failed. Recordings that are
    gone are dropped on the way."""
    with _live_lock:
        if value is None:
            _live_progress.pop(rec_id, None)
        else:
            _live_progress[rec_id] = value
        saved = _saved_progress()
        if value is None:
            saved.pop(str(rec_id), None)
        else:
            entry = saved.get(str(rec_id))
            entry = entry if isinstance(entry, dict) else {"ok": [], "failed": []}
            entry["edge"] = value
            entry["open"] = bool(open_end)
            if window:
                entry.setdefault("ok" if ok else "failed", []).append([window[0], window[1]])
            saved[str(rec_id)] = entry
        live = {str(r["id"]) for r in db.query("SELECT id FROM recordings WHERE state IN ('scheduled', 'recording')")}
        saved = {k: v for k, v in saved.items() if k in live}
        db.set_setting("adskip_ai_live_progress", json.dumps(saved))


def busy(rec_id: int) -> bool:
    """True only while ffmpeg is actively reading this recording's file."""
    with _busy_lock:
        return _busy_counts.get(rec_id, 0) > 0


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


def _low_priority() -> tuple[list[str], dict[str, Any]]:
    if sys.platform == "win32":
        return [], {"creationflags": getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)}
    nice = shutil.which("nice")
    return ([nice, "-n", "19"] if nice else []), {}


def _fmt_stamp(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    mm, ss = divmod(secs, 60)
    return f"{mm:02d}:{ss:02d} ({secs}s)"


def _open_tile(frame: bytes | bytearray | Image.Image) -> Image.Image:
    if isinstance(frame, Image.Image):
        im = frame.convert("RGB")
    else:
        with Image.open(io.BytesIO(frame)) as raw:
            im = raw.convert("RGB")
    if im.size != (TILE_W, TILE_H):
        im = im.resize((TILE_W, TILE_H), Image.Resampling.BILINEAR)
    return im


def _draw_pill(draw: ImageDraw.ImageDraw, x: int, y: int, label: str) -> None:
    bbox = draw.textbbox((0, 0), label, font=_FONT)
    tw = max(1, bbox[2] - bbox[0])
    th = max(1, bbox[3] - bbox[1])
    pad_x, pad_y = 4, 2
    draw.rectangle(
        [x, y, x + tw + pad_x * 2, y + th + pad_y * 2],
        fill=(0, 0, 0),
    )
    draw.text((x + pad_x, y + pad_y - bbox[1]), label, fill=(255, 225, 0), font=_FONT)


def _paste_grid(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    frames: list[Any],
    *,
    start_s: float,
    step_s: float,
    cols: int,
    y_offset: int,
) -> None:
    for idx, frame in enumerate(frames):
        row = idx // cols
        col = idx % cols
        x = SHEET_PAD + col * (TILE_W + TILE_GAP)
        y = y_offset + row * (TILE_H + TILE_GAP)
        try:
            tile = _open_tile(frame)
            canvas.paste(tile, (x, y))
        except Exception:
            draw.rectangle([x, y, x + TILE_W - 1, y + TILE_H - 1], fill=(28, 28, 32))
        _draw_pill(draw, x + 4, y + 4, _fmt_stamp(start_s + idx * step_s))


def build_sheet(
    frames: list[Any],
    start_s: float,
    step_s: float,
    cols: int,
    title: str = "",
) -> bytes:
    """Stitch video frames into a timestamped JPEG contact sheet."""
    cols = max(1, int(cols))
    rows = max(1, math.ceil(len(frames) / cols)) if frames else 1
    width = SHEET_PAD * 2 + cols * TILE_W + (cols - 1) * TILE_GAP
    height = HEADER_H + rows * TILE_H + (rows - 1) * TILE_GAP + SHEET_PAD
    canvas = Image.new("RGB", (width, height), (14, 14, 18))
    draw = ImageDraw.Draw(canvas)
    if title:
        draw.text((SHEET_PAD + 4, 8), title[:140], fill=(235, 235, 240), font=_FONT)
    _paste_grid(
        canvas,
        draw,
        frames,
        start_s=float(start_s),
        step_s=float(step_s),
        cols=cols,
        y_offset=HEADER_H,
    )
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def build_pair_sheet(
    start_frames: list[Any],
    start_t0: float,
    end_frames: list[Any],
    end_t0: float,
    step_s: float = PASS2_STEP_S,
    cols: int = PASS2_COLS,
    title: str = "",
) -> bytes:
    """Build a two-section contact sheet showing START EDGE above END EDGE."""
    cols = max(1, int(cols))
    top_rows = max(1, math.ceil(len(start_frames) / cols)) if start_frames else 1
    bot_rows = max(1, math.ceil(len(end_frames) / cols)) if end_frames else 1
    sec_h = 22
    width = SHEET_PAD * 2 + cols * TILE_W + (cols - 1) * TILE_GAP
    top_grid_h = top_rows * TILE_H + (top_rows - 1) * TILE_GAP
    bot_grid_h = bot_rows * TILE_H + (bot_rows - 1) * TILE_GAP
    height = HEADER_H + sec_h + top_grid_h + TILE_GAP + sec_h + bot_grid_h + SHEET_PAD

    canvas = Image.new("RGB", (width, height), (14, 14, 18))
    draw = ImageDraw.Draw(canvas)
    if title:
        draw.text((SHEET_PAD + 4, 8), title[:140], fill=(235, 235, 240), font=_FONT)

    y_top_label = HEADER_H
    draw.text((SHEET_PAD + 4, y_top_label + 4), "START EDGE", fill=(140, 220, 255), font=_FONT)
    y_top_grid = y_top_label + sec_h
    _paste_grid(
        canvas,
        draw,
        start_frames,
        start_s=float(start_t0),
        step_s=float(step_s),
        cols=cols,
        y_offset=y_top_grid,
    )

    y_bot_label = y_top_grid + top_grid_h + TILE_GAP
    draw.text((SHEET_PAD + 4, y_bot_label + 4), "END EDGE", fill=(140, 220, 255), font=_FONT)
    y_bot_grid = y_bot_label + sec_h
    _paste_grid(
        canvas,
        draw,
        end_frames,
        start_s=float(end_t0),
        step_s=float(step_s),
        cols=cols,
        y_offset=y_bot_grid,
    )

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _split_mjpeg(data: bytes) -> list[bytes]:
    """Split an image2pipe MJPEG byte stream into individual JPEG frames."""
    frames: list[bytes] = []
    pos = 0
    n = len(data)
    while pos < n:
        soi = data.find(b"\xff\xd8", pos)
        if soi < 0:
            break
        nxt = data.find(b"\xff\xd8", soi + 2)
        chunk = data[soi:nxt] if nxt >= 0 else data[soi:]
        eoi = chunk.rfind(b"\xff\xd9")
        if eoi >= 0:
            frames.append(chunk[: eoi + 2])
        pos = nxt if nxt >= 0 else n
    return frames


def _extract_frames(
    rec_id: int,
    src: str,
    t0: float,
    dur: float,
    step_s: float,
    *,
    nokey: bool = True,
) -> list[bytes]:
    """Extract scaled JPEG frames from `src` using low-priority ffmpeg."""
    prefix, extra = _low_priority()
    cmd = [*prefix, recorder.FFMPEG, "-hide_banner", "-loglevel", "error"]
    if nokey:
        cmd += ["-skip_frame", "nokey"]
    cmd += [
        "-ss", f"{max(0.0, float(t0)):.3f}",
        "-t", f"{max(0.1, float(dur)):.3f}",
        "-i", src,
        "-vf", f"fps=1/{float(step_s):g},scale={TILE_W}:{TILE_H}",
        "-q:v", "6",
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "pipe:1",
    ]
    with _reading_file(rec_id):
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **extra,
        )
        with _busy_lock:
            _active_procs.add(proc)
        try:
            out, err = proc.communicate(timeout=FFMPEG_TIMEOUT_S)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
            raise RuntimeError("ffmpeg frame extraction timed out") from exc
        finally:
            with _busy_lock:
                _active_procs.discard(proc)
    frames = _split_mjpeg(out)
    if proc.returncode != 0:
        if frames:
            # A damaged spot late in the window: keep what was read.
            return frames
        # The last lines say why; the first ones are often harmless warnings.
        msg = (err or b"").decode("utf-8", "replace").strip()[-200:]
        raise RuntimeError(f"ffmpeg exited {proc.returncode}: {msg}")
    return frames


def _probe_duration(src: str) -> float | None:
    prefix, extra = _low_priority()
    cmd = [
        *prefix,
        recorder.FFPROBE,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1",
        src,
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=FFPROBE_TIMEOUT_S,
            **extra,
        )
        if res.returncode == 0 and res.stdout.strip():
            val = float(res.stdout.strip().splitlines()[0])
            if val > 0:
                return val
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    return None


def _source_path(rec) -> str:
    """Resolve the readable media file in the same order as adskip._start_final."""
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


def _resolve_current_src(rec, cached_src: str) -> str:
    """Return cached_src if still present on disk, else re-resolve after a move."""
    if cached_src and os.path.isfile(cached_src):
        return cached_src
    latest = recorder.get(rec["id"]) or rec
    fresh = _source_path(latest)
    if not fresh:
        raise FileNotFoundError(f"No media file found for recording {rec['id']}")
    return fresh


def _recording_duration(rec, src: str) -> float | None:
    with _reading_file(rec["id"]):
        dur = _probe_duration(src)
    if dur and dur > 0:
        return dur
    if rec["ended_at"] and rec["started_at"] and rec["ended_at"] > rec["started_at"]:
        return float(rec["ended_at"] - rec["started_at"])
    if rec["ends_at"] and rec["begins_at"] and rec["ends_at"] > rec["begins_at"]:
        return float(rec["ends_at"] - rec["begins_at"])
    return None


def _provider_for(is_live: bool) -> tuple[str, str]:
    rec_prov = (db.get_setting("adskip_ai_recorded_provider") or "").strip()
    rec_model = (db.get_setting("adskip_ai_recorded_model") or "").strip() or "auto:fast"
    if not is_live:
        return rec_prov, rec_model

    live_prov = (db.get_setting("adskip_ai_live_provider") or "same").strip()
    if not live_prov or live_prov == "same":
        return rec_prov, rec_model
    live_model = (db.get_setting("adskip_ai_live_model") or "").strip() or "auto:fast"
    return live_prov, live_model


def _num(val: Any, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Expected numeric {name}")
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"Non-finite {name}")
    return f


def _validate_pass1(resp: Any) -> list[dict[str, Any]]:
    if not isinstance(resp, dict) or not isinstance(resp.get("breaks"), list):
        raise ValueError("Pass 1 response missing breaks list")
    out: list[dict[str, Any]] = []
    for item in resp["breaks"]:
        if not isinstance(item, dict):
            raise ValueError("Pass 1 break entry must be an object")
        s = _num(item.get("start_s"), "start_s")
        e = _num(item.get("end_s"), "end_s")
        out.append({
            "start_s": s,
            "end_s": e,
            "continues_left": bool(item.get("continues_left", False)),
            "continues_right": bool(item.get("continues_right", False)),
        })
    out.sort(key=lambda b: (b["start_s"], b["end_s"]))
    return out


def _validate_pass2(resp: Any) -> tuple[bool, float, float, bool, bool]:
    if not isinstance(resp, dict) or not isinstance(resp.get("is_ad"), bool):
        raise ValueError("Pass 2 response missing boolean is_ad")
    if not resp["is_ad"]:
        return False, 0.0, 0.0, False, False
    s = _num(resp.get("start_s"), "start_s")
    e = _num(resp.get("end_s"), "end_s")
    return (
        True,
        s,
        e,
        bool(resp.get("needs_expand_left", False)),
        bool(resp.get("needs_expand_right", False)),
    )


def _validate_expand(resp: Any, side: str) -> tuple[float, bool]:
    if not isinstance(resp, dict):
        raise ValueError("Expand response must be an object")
    raw = resp.get("edge_s")
    if raw is None:
        raw = resp.get("start_s" if side == "LEFT" else "end_s")
    edge = _num(raw, "edge_s")
    return edge, bool(resp.get("still_in_ad", False))


def _stitch_pass1(
    sheets: list[tuple[float, float, list[dict[str, Any]]]],
    step_s: float,
) -> list[tuple[float, float]]:
    """Stitch breaks split across adjacent Pass 1 sheets."""
    stitched: list[dict[str, Any]] = []
    for sheet_idx, (t0, t1, items) in enumerate(sheets):
        valid = [b for b in items if b["end_s"] > b["start_s"]]
        for idx, brk in enumerate(valid):
            if (
                idx == 0
                and stitched
                and stitched[-1]["sheet_idx"] == sheet_idx - 1
            ):
                prev = stitched[-1]
                prev_touches = prev["continues_right"] or prev["end_s"] >= prev["t1"] - step_s
                cur_touches = brk["continues_left"] or brk["start_s"] <= t0 + step_s
                if prev_touches and cur_touches:
                    prev["end_s"] = max(prev["end_s"], brk["end_s"])
                    prev["continues_right"] = brk["continues_right"]
                    prev["t1"] = t1
                    prev["sheet_idx"] = sheet_idx
                    continue
            stitched.append({
                "start_s": brk["start_s"],
                "end_s": brk["end_s"],
                "continues_right": brk["continues_right"],
                "t1": t1,
                "sheet_idx": sheet_idx,
            })
    return [(b["start_s"], b["end_s"]) for b in stitched]


def _pass1_prompt(title: str, section: str, t0: float, t1: float, hints: list[tuple[float, float]]) -> str:
    hint_txt = ", ".join(f"{int(s)}..{int(e)}s" for s, e in hints) if hints else "none"
    return (
        f"PASS 1 coarse commercial sweep for '{title}' (section: {section}). "
        f"This contact sheet covers {int(t0)}..{int(t1)}s ({_fmt_stamp(t0)} to {_fmt_stamp(t1)}). "
        f"Existing comskip hints in this window: {hint_txt}. "
        "Verify any hints and report EVERY commercial break block visible in this sheet, "
        "including breaks comskip missed. Mark continues_left=true if a break starts at the "
        "very first tile or continues_right=true if it is still in ads at the last tile. "
        "Reply with JSON matching the schema."
    )


def _pass2_prompt(title: str, section: str, c_start: float, c_end: float) -> str:
    return (
        f"PASS 2 fine 2-second edge snap for '{title}' (section: {section}). "
        f"Candidate break is {int(c_start)}..{int(c_end)}s. "
        "Top half shows START EDGE frames at 2s steps; bottom half shows END EDGE frames at 2s steps. "
        "Confirm is_ad=true only if this is a real commercial break (not show/game content or a brief fade). "
        "Return exact start_s and end_s from tile timestamps. Set needs_expand_left=true if ads already "
        "fill the start edge, or needs_expand_right=true if ads continue past the end edge. "
        "Reply with JSON matching the schema."
    )


def _expand_prompt(title: str, side: str, t0: float, t1: float) -> str:
    direction = "earlier start" if side == "LEFT" else "later end"
    return (
        f"EXPAND {side} boundary for '{title}'. "
        f"Sheet covers {int(t0)}..{int(t1)}s at 5s steps. Find the {direction} edge timestamp (edge_s) "
        "where commercials meet the program, and set still_in_ad=true only if the break extends past "
        "the outer edge of this sheet. Reply with JSON matching the schema."
    )


# ---------- tile method: the AI says which frames are ads ----------
#
# The edge method asks the model for start and end times read off a sheet,
# and small models get that wrong at the edges of a show (2026-12-16 tests:
# Haiku missed 69 s and 140 s of ads on one Judge Judy). Here the model only
# says which tiles show an ad; the code finds the edges. Pass 1 at 15 or 20 s
# a tile finds the breaks, then one call per break looks at its two edges at
# 2 s a tile.
METHOD = os.environ.get("COUCHELEPHANT_AI_METHOD", "tiles")
EDGE_MARGIN_S = 4.0

TILES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ad_tiles": {"type": "array", "items": {"type": "number"}}},
    "required": ["ad_tiles"],
}

_WHAT_IS_AN_AD = (
    "An ad tile is full screen: a commercial, a promo for another show or channel, or a station ID. "
    "The program itself is never an ad: its opening titles, recaps, scenes, closing credits, "
    "and any other program that comes before or after it. A tile of the program with a banner, "
    "ticker, logo, score bar or sponsor name over it is the program. In sports, replays, "
    "graphics, studio shows and sponsored segments are the program. "
)
# The shortest break the AI may report. Real breaks run a minute or more;
# shorter hits in the 2026-12-16 tests were all the program with a promo
# banner or a sponsor's logo on it.
MIN_AI_BREAK_S = 30.0


def _stamps(times: list[float]) -> str:
    return ", ".join(f"{t:g}" for t in times)


def _tiles_prompt(title: str, section: str, times: list[float], step_s: float,
                  hints: list[tuple[float, float]]) -> str:
    hint_txt = ", ".join(f"{int(a)}..{int(b)}s" for a, b in hints) if hints else "none"
    return (
        f"PASS 1 commercial check for '{title}' (section: {section}). "
        f"Each tile is one frame, {step_s:g} s apart. The tiles are at: {_stamps(times)} s. "
        "Each tile's time in seconds is the number in brackets on it. "
        + _WHAT_IS_AN_AD +
        f"A simpler detector guessed ads at: {hint_txt}. It is often wrong; judge every tile yourself. "
        "Reply with JSON: ad_tiles lists the time in seconds of every ad tile, or is empty."
    )


def _edges_prompt(title: str, section: str, times: list[float]) -> str:
    return (
        f"PASS 2 commercial edges for '{title}' (section: {section}). "
        "Tiles are 2 s apart. The top half is where a commercial break starts; the bottom half "
        f"is where it ends. The tiles are at: {_stamps(times)} s. "
        "Each tile's time in seconds is the number in brackets on it. "
        + _WHAT_IS_AN_AD +
        "Reply with JSON: ad_tiles lists the time in seconds of every ad tile in both halves."
    )


def _ad_times(resp: Any, times: list[float], step_s: float) -> set[float]:
    """The tiles the model called ads, matched to the tiles that were shown."""
    if not isinstance(resp, dict) or not isinstance(resp.get("ad_tiles"), list):
        raise ValueError("reply has no ad_tiles list")
    out: set[float] = set()
    for raw in resp["ad_tiles"]:
        try:
            v = float(raw)
        except (TypeError, ValueError):
            continue
        near = min(times, key=lambda t: abs(t - v), default=None)
        if near is not None and abs(near - v) <= step_s / 2:
            out.add(near)
    return out


def _runs(times: list[float], ads: set[float], step_s: float) -> list[tuple[float, float]]:
    """Ad tiles in a row, as (first ad tile, last ad tile + one step)."""
    runs: list[tuple[float, float]] = []
    start = None
    prev = None
    for t in times:
        if t in ads:
            if start is None:
                start = t
            prev = t
        elif start is not None:
            runs.append((start, prev + step_s))
            start = None
    if start is not None:
        runs.append((start, prev + step_s))
    return runs


def _best_edge(times: list[float], ads: set[float], ad_after: bool) -> float | None:
    """The boundary that agrees with the most tiles: show then ads (a start),
    or ads then show (an end). None when the window shows no ad at all."""
    if not times or not any(t in ads for t in times):
        return None
    best_t, best_score = times[0], -1
    for i in range(len(times) + 1):
        before, after = times[:i], times[i:]
        if ad_after:
            score = sum(t not in ads for t in before) + sum(t in ads for t in after)
        else:
            score = sum(t in ads for t in before) + sum(t not in ads for t in after)
        if score > best_score:
            best_score = score
            best_t = times[i] if i < len(times) else times[-1] + PASS2_STEP_S
    return best_t


def _scan_tiles(rec, provider_id: str, chosen_model: str, src: str, win_start: float,
                win_end: float, comskip_breaks: list[tuple[float, float]], title: str,
                section: str) -> list[tuple[float, float]]:
    rec_id = rec["id"]
    win_dur = win_end - win_start
    step_s = PASS1_STEP_LONG if win_dur > LONG_RECORDING_S else PASS1_STEP_SHORT
    sheet_dur = PASS1_TILES * step_s
    steps = {"total": 0, "failed": 0, "last": ""}
    steps_lock = threading.Lock()

    def _step_failed(what: str, exc: Exception) -> None:
        with steps_lock:
            steps["failed"] += 1
            steps["last"] = str(exc)
        log.info("AI ad check, recording %s: skipped %s: %s", rec_id, what, exc)

    def _check_steps() -> None:
        if steps["total"] and steps["failed"] / steps["total"] > MAX_FAILED_STEP_SHARE:
            raise RuntimeError(
                f"{steps['failed']} of {steps['total']} steps could not be checked; last: {steps['last']}"
            )

    def _ask(img: bytes, prompt: str) -> Any:
        return aiservices.analyze_vision(provider_id, chosen_model, img, prompt, TILES_SCHEMA, role="fast")

    # Pass 1: every tile, ad or not.
    jobs: list[tuple[float, float, list[float], bytes, str]] = []
    unread: list[tuple[float, float]] = []     # pieces no sheet could check
    t0 = win_start
    while t0 < win_end - 1.0:
        t1 = min(win_end, t0 + sheet_dur)
        if t0 > win_start and t1 - t0 < step_s:
            break       # a tail shorter than one tile holds no frame
        steps["total"] += 1
        try:
            src = _resolve_current_src(rec, src)
            frames = _extract_frames(rec_id, src, t0, t1 - t0, step_s, nokey=True)
        except (RuntimeError, OSError) as exc:
            _step_failed(f"{_fmt_stamp(t0)}-{_fmt_stamp(t1)}", exc)
            unread.append((t0, t1))
            t0 = t1
            continue
        if not frames:
            if jobs:
                steps["total"] -= 1
                break
            _step_failed(f"{_fmt_stamp(t0)}-{_fmt_stamp(t1)}", RuntimeError("ffmpeg returned no frames"))
            unread.append((t0, t1))
            t0 = t1
            continue
        times = [t0 + i * step_s for i in range(len(frames))]
        img = build_sheet(frames, start_s=t0, step_s=step_s, cols=PASS1_COLS,
                          title=f"{title} ({_fmt_stamp(t0)} - {_fmt_stamp(t1)})")
        hints = [(max(t0, a), min(t1, b)) for a, b in comskip_breaks if b > t0 and a < t1]
        jobs.append((t0, t1, times, img, _tiles_prompt(title, section, times, step_s, hints)))
        t0 = t1
    if not jobs:
        raise RuntimeError(steps["last"] or f"ffmpeg returned no frames for recording {rec_id}")

    max_workers = 1 if provider_id in aiservices.CLI_PROVIDERS else HTTP_WORKERS

    def _pass1(job):
        jt0, jt1, times, img, pr = job
        try:
            return times, _ad_times(_ask(img, pr), times, step_s)
        except (aiservices.BadReplyError, ValueError) as exc:
            _step_failed(f"{_fmt_stamp(jt0)}-{_fmt_stamp(jt1)}", exc)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        labeled = [r for r in _map_ordered(pool, _pass1, jobs) if r is not None]
    _check_steps()

    all_times: list[float] = []
    all_ads: set[float] = set()
    labeled_spans = set()
    for times, ads in labeled:
        all_times += times
        all_ads |= ads
        labeled_spans.add(times[0])
    for jt0, jt1, times, _, _ in jobs:
        if times[0] not in labeled_spans:
            unread.append((jt0, jt1))
    # Spots no sheet could check keep the standard detector's breaks.
    kept = [(a, b) for a, b in comskip_breaks
            if any(a < u1 and b > u0 for u0, u1 in unread)]
    coarse = adskip.merge_breaks(_runs(all_times, all_ads, step_s), min_gap_s=MERGE_GAP_S)
    coarse = [(max(win_start, a), min(win_end, b)) for a, b in coarse]
    # One ad tile alone is almost always the program with a banner or a logo
    # on it (2026-12-16 tests), and an edge check costs a call: drop it,
    # unless it touches the window's edge, where a break may go on.
    coarse = [(a, b) for a, b in coarse if b - a > step_s or a <= win_start or b >= win_end]

    # Pass 2: each break's two edges at 2 s a tile, in one call.
    def _edges(cand: tuple[float, float]) -> tuple[float, float] | None:
        c0, c1 = cand
        s0 = max(win_start, c0 - step_s - EDGE_MARGIN_S)
        s1 = min(win_end, c0 + EDGE_MARGIN_S)
        e0 = max(win_start, c1 - step_s - EDGE_MARGIN_S)
        e1 = min(win_end, c1 + EDGE_MARGIN_S)
        try:
            cur = _resolve_current_src(rec, src)
            sf = _extract_frames(rec_id, cur, s0, max(1.0, s1 - s0), PASS2_STEP_S, nokey=False)
            ef = _extract_frames(rec_id, cur, e0, max(1.0, e1 - e0), PASS2_STEP_S, nokey=False)
            st = [s0 + i * PASS2_STEP_S for i in range(len(sf))]
            et = [e0 + i * PASS2_STEP_S for i in range(len(ef))]
            img = build_pair_sheet(sf, s0, ef, e0, step_s=PASS2_STEP_S, cols=PASS2_COLS,
                                   title=f"{title} ({int(c0)}..{int(c1)}s)")
            ads = _ad_times(_ask(img, _edges_prompt(title, section, st + et)), st + et, PASS2_STEP_S)
        except aiservices.AIError as exc:
            if not isinstance(exc, aiservices.BadReplyError):
                raise
            _step_failed(f"edges of {_fmt_stamp(c0)}-{_fmt_stamp(c1)}", exc)
            return cand
        except (RuntimeError, OSError, ValueError) as exc:
            _step_failed(f"edges of {_fmt_stamp(c0)}-{_fmt_stamp(c1)}", exc)
            return cand
        # A start at the window's own edge is the recording's start, not a guess.
        new_s = c0 if c0 <= win_start else _best_edge(st, ads, ad_after=True)
        new_e = c1 if c1 >= win_end else _best_edge(et, ads, ad_after=False)
        if new_s is None and new_e is None:
            return None     # no ad at either edge: Pass 1 was wrong
        s = c0 if new_s is None else new_s
        e = c1 if new_e is None else new_e
        return (round(s, 2), round(e, 2)) if e > s else None

    steps["total"] += len(coarse)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        refined = [r for r in _map_ordered(pool, _edges, coarse) if r is not None]
    _check_steps()

    merged = adskip.merge_breaks(refined + kept, min_gap_s=MERGE_GAP_S)
    # A short run that touches a live window's edge may be a break still
    # growing; the next window sees it whole.
    return [(s, e) for s, e in merged
            if (MIN_AI_BREAK_S <= (e - s) or s <= win_start or e >= win_end) and (e - s) <= MAX_BREAK_S]


def _map_ordered(pool: concurrent.futures.ThreadPoolExecutor | None, fn, items: list[Any]) -> list[Any]:
    if not items:
        return []
    if pool is None or len(items) == 1:
        return [fn(item) for item in items]
    futures = [pool.submit(fn, item) for item in items]
    return [f.result() for f in futures]


def _match_recon_candidate(
    c_start: float,
    c_end: float,
    ad_hits: list[dict[str, Any]],
    win_start: float,
    win_end: float,
) -> tuple[float, float] | None:
    c_dur = max(1e-6, c_end - c_start)
    best: tuple[float, float, float] | None = None
    for h in ad_hits:
        if h.get("kind") != "ad":
            continue
        conf = float(h.get("confidence", 0.0))
        if conf < 0.85:
            continue
        hs = max(win_start, float(h["start_s"]))
        he = min(win_end, float(h["end_s"]))
        h_dur = he - hs
        if h_dur <= 0:
            continue
        if abs(hs - c_start) > 10.0 or abs(he - c_end) > 10.0:
            continue
        overlap = max(0.0, min(c_end, he) - max(c_start, hs))
        if overlap < 0.80 * max(c_dur, h_dur):
            continue
        if best is None or conf > best[0]:
            best = (conf, round(hs, 2), round(he, 2))
    if best is None:
        return None
    return (best[1], best[2])


def scan_recording(
    rec,
    *,
    live_window: tuple[float, float] | None = None,
) -> list[tuple[float, float]]:
    """Run Pass 1 coarse sweep + Pass 2 fine 2s edge snap and return validated breaks."""
    is_live = live_window is not None
    provider_id, chosen_model = _provider_for(is_live)
    if not provider_id or provider_id not in aiservices.PROVIDERS:
        raise aiservices.AIError("AI service is not configured.", kind="config", provider=provider_id)

    paused = aiservices.is_paused(provider_id)
    if paused:
        raise aiservices.AIError(
            f"{aiservices.PROVIDER_LABELS.get(provider_id, provider_id)} is paused ({paused}).",
            kind=paused,
            provider=provider_id,
        )
    aiservices.check_budget(provider_id)

    src = _source_path(rec)
    if not src:
        raise FileNotFoundError(f"No media file found for recording {rec['id']}")

    if live_window is not None:
        win_start, win_end = float(live_window[0]), float(live_window[1])
    else:
        dur = _recording_duration(rec, src)
        if not dur or dur <= 0:
            raise RuntimeError(f"Could not determine duration for recording {rec['id']}")
        win_start, win_end = 0.0, float(dur)

    if win_end <= win_start:
        return []

    win_dur = win_end - win_start
    step_s = PASS1_STEP_LONG if win_dur > LONG_RECORDING_S else PASS1_STEP_SHORT
    sheet_dur = PASS1_TILES * step_s
    title = rec["show_title"] or rec["title"] or "Recording"
    section = rec["section"] or "shows"
    rec_id = rec["id"]

    existing_rows = db.query(
        "SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? "
        "AND COALESCE(source, 'comskip') != 'ai' ORDER BY start_s",
        (rec_id,),
    )
    comskip_breaks = [
        (max(win_start, float(r["start_s"])), min(win_end, float(r["end_s"])))
        for r in existing_rows
        if float(r["end_s"]) > win_start and float(r["start_s"]) < win_end
    ]

    if METHOD == "tiles":
        merged = _scan_tiles(rec, provider_id, chosen_model, src, win_start, win_end,
                             comskip_breaks, title, section)
        total_ad = sum(e - s for s, e in merged)
        if live_window is None and win_dur > 0 and (total_ad / win_dur) > MAX_AD_RATIO:
            raise ValueError(
                f"AI commercial ratio {total_ad / win_dur:.0%} exceeds {int(MAX_AD_RATIO * 100)}% sanity limit"
            )
        return merged

    # Steps that could not be checked. One is skipped; too many fail the check.
    steps = {"total": 0, "failed": 0, "last": ""}
    steps_lock = threading.Lock()

    def _step_failed(what: str, exc: Exception) -> None:
        with steps_lock:
            steps["failed"] += 1
            steps["last"] = str(exc)
        log.info("AI ad check, recording %s: skipped %s: %s", rec_id, what, exc)

    # Build Pass 1 sheet jobs first, keeping ffmpeg reads sequential and bounded.
    sheet_jobs: list[tuple[float, float, bytes, str]] = []
    t0 = win_start
    while t0 < win_end - 1.0:
        t1 = min(win_end, t0 + sheet_dur)
        if t0 > win_start and t1 - t0 < step_s:
            # A tail shorter than one sample holds no frame to read, and
            # ffmpeg fails on it (recording 11, 2026-12-16: a 4 s tail).
            break
        steps["total"] += 1
        try:
            src = _resolve_current_src(rec, src)
            frames = _extract_frames(rec_id, src, t0, t1 - t0, step_s, nokey=True)
        except (RuntimeError, OSError) as exc:
            _step_failed(f"{_fmt_stamp(t0)}-{_fmt_stamp(t1)}", exc)
            t0 = t1
            continue
        if not frames:
            if not sheet_jobs:
                _step_failed(f"{_fmt_stamp(t0)}-{_fmt_stamp(t1)}",
                             RuntimeError(f"ffmpeg returned no frames for recording {rec_id}"))
                t0 = t1
                continue
            steps["total"] -= 1
            break
        sheet_bytes = build_sheet(
            frames,
            start_s=t0,
            step_s=step_s,
            cols=PASS1_COLS,
            title=f"{title} ({_fmt_stamp(t0)} - {_fmt_stamp(t1)})",
        )
        hints = [
            (max(t0, s), min(t1, e))
            for s, e in comskip_breaks
            if e > t0 and s < t1
        ]
        prompt = _pass1_prompt(title, section, t0, t1, hints)
        sheet_jobs.append((t0, t1, sheet_bytes, prompt))
        t0 = t1

    if not sheet_jobs:
        raise RuntimeError(steps["last"] or f"ffmpeg returned no frames for recording {rec_id}")

    max_workers = 1 if provider_id in aiservices.CLI_PROVIDERS else HTTP_WORKERS

    def _run_pass1_job(job: tuple[float, float, bytes, str]):
        jt0, jt1, img, pr = job
        try:
            resp = aiservices.analyze_vision(
                provider_id, chosen_model, img, pr, PASS1_SCHEMA, role="fast",
            )
            return (jt0, jt1, _validate_pass1(resp))
        except (aiservices.BadReplyError, ValueError) as exc:
            # The standard detector's breaks still cover this piece.
            _step_failed(f"{_fmt_stamp(jt0)}-{_fmt_stamp(jt1)}", exc)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        pass1_results = [r for r in _map_ordered(pool, _run_pass1_job, sheet_jobs) if r is not None]

    def _check_steps() -> None:
        if steps["total"] and steps["failed"] / steps["total"] > MAX_FAILED_STEP_SHARE:
            raise RuntimeError(
                f"{steps['failed']} of {steps['total']} steps could not be checked; last: {steps['last']}"
            )

    _check_steps()
    coarse = _stitch_pass1(pass1_results, step_s)
    candidates = adskip.merge_breaks(coarse + comskip_breaks, min_gap_s=MERGE_GAP_S)
    if not candidates:
        return []

    recon_ad_hits: list[dict[str, Any]] = []
    if live_window is None and adrecon.enabled() and adrecon.has_signatures():
        try:
            cur_src = _resolve_current_src(rec, src)
            recon_hits = adrecon.match_recording(cur_src, rec_id=rec_id)
            recon_ad_hits = [h for h in recon_hits if h.get("kind") == "ad"]
        except Exception:  # noqa: BLE001
            log.debug("adrecon.match_recording failed for rec_id=%s", rec_id, exc_info=True)
            recon_ad_hits = []

    def _snap_pair(c_start: float, c_end: float) -> tuple[bool, float, float, bool, bool]:
        s_t0 = max(win_start, c_start - PASS2_WINDOW_S)
        s_t1 = min(win_end, c_start + PASS2_WINDOW_S)
        e_t0 = max(win_start, c_end - PASS2_WINDOW_S)
        e_t1 = min(win_end, c_end + PASS2_WINDOW_S)
        cur_src = _resolve_current_src(rec, src)
        s_frames = _extract_frames(rec_id, cur_src, s_t0, max(1.0, s_t1 - s_t0), PASS2_STEP_S, nokey=False)
        cur_src = _resolve_current_src(rec, cur_src)
        e_frames = _extract_frames(rec_id, cur_src, e_t0, max(1.0, e_t1 - e_t0), PASS2_STEP_S, nokey=False)
        img = build_pair_sheet(
            s_frames,
            s_t0,
            e_frames,
            e_t0,
            step_s=PASS2_STEP_S,
            cols=PASS2_COLS,
            title=f"{title} ({int(c_start)}..{int(c_end)}s)",
        )
        pr = _pass2_prompt(title, section, c_start, c_end)
        resp = aiservices.analyze_vision(
            provider_id, chosen_model, img, pr, PASS2_SCHEMA, role="fast",
        )
        return _validate_pass2(resp)

    def _expand_side(edge_s: float, side: str) -> float:
        cur = edge_s
        for _ in range(MAX_EXPAND_STEPS):
            if side == "LEFT":
                xt0 = max(win_start, cur - EXPAND_BACK_S)
                xt1 = min(win_end, cur + EXPAND_PAST_S)
            else:
                xt0 = max(win_start, cur - EXPAND_PAST_S)
                xt1 = min(win_end, cur + EXPAND_BACK_S)
            if xt1 <= xt0:
                break
            cur_src = _resolve_current_src(rec, src)
            frames = _extract_frames(rec_id, cur_src, xt0, xt1 - xt0, EXPAND_STEP_S, nokey=False)
            img = build_sheet(
                frames,
                start_s=xt0,
                step_s=EXPAND_STEP_S,
                cols=EXPAND_COLS,
                title=f"{title} EXPAND {side}",
            )
            resp = aiservices.analyze_vision(
                provider_id,
                chosen_model,
                img,
                _expand_prompt(title, side, xt0, xt1),
                EXPAND_SCHEMA,
                role="fast",
            )
            new_edge, still_in_ad = _validate_expand(resp, side)
            cur = max(xt0, min(xt1, new_edge))
            if not still_in_ad:
                break
            if side == "LEFT" and cur <= win_start:
                break
            if side == "RIGHT" and cur >= win_end:
                break
        return cur

    def _run_pass2_candidate(cand: tuple[float, float]) -> tuple[float, float] | None:
        try:
            return _pass2_one(cand)
        except aiservices.AIError as exc:
            if not isinstance(exc, aiservices.BadReplyError):
                raise
            err: Exception = exc
        except (RuntimeError, OSError, ValueError) as exc:
            err = exc
        _step_failed(f"edges of {_fmt_stamp(cand[0])}-{_fmt_stamp(cand[1])}", err)
        # Unchecked: keep it only where the standard detector found it too.
        if any(s < cand[1] and e > cand[0] for s, e in comskip_breaks):
            return (round(cand[0], 2), round(cand[1], 2))
        return None

    def _pass2_one(cand: tuple[float, float]) -> tuple[float, float] | None:
        c_start, c_end = cand
        matched = _match_recon_candidate(c_start, c_end, recon_ad_hits, win_start, win_end)
        if matched is not None:
            return matched
        is_ad, s, e, exp_l, exp_r = _snap_pair(c_start, c_end)
        if not is_ad:
            return None
        if exp_l or exp_r:
            if exp_l:
                s = _expand_side(s, "LEFT")
            if exp_r:
                e = _expand_side(e, "RIGHT")
            is_ad, s, e, _, _ = _snap_pair(s, e)
            if not is_ad:
                return None
        s = max(win_start, min(win_end, s))
        e = max(win_start, min(win_end, e))
        if e <= s:
            return None
        return (round(s, 2), round(e, 2))

    steps["total"] += len(candidates)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        verified_raw = _map_ordered(pool, _run_pass2_candidate, candidates)
    _check_steps()

    verified = [
        pair
        for pair in verified_raw
        if pair is not None and MIN_BREAK_S <= (pair[1] - pair[0]) <= MAX_BREAK_S
    ]
    merged = adskip.merge_breaks(verified, min_gap_s=MERGE_GAP_S)
    merged = [
        (s, e)
        for s, e in merged
        if MIN_BREAK_S <= (e - s) <= MAX_BREAK_S
    ]

    total_ad = sum(e - s for s, e in merged)
    # A whole show is never mostly ads, but a 6-minute live piece can be
    # (a news break of 4 minutes was refused this way, 2026-12-16).
    if live_window is None and win_dur > 0 and (total_ad / win_dur) > MAX_AD_RATIO:
        raise ValueError(
            f"AI commercial ratio {total_ad / win_dur:.0%} exceeds {int(MAX_AD_RATIO * 100)}% sanity limit"
        )
    return merged


def queue_recording(rec_id: int) -> bool:
    """Queue one recording for AI commercial detection."""
    rec = recorder.get(rec_id)
    if not rec or rec["kind"] != "recording":
        return False
    now = int(time.time())
    recorder._set(
        rec_id,
        ads_ai_state="queued",
        ads_ai_tried_at=None,
        ads_ai_error=None,
        updated_at=now,
    )
    return True


def queue_backfill(scope: str) -> int:
    """Queue 'existing' ('skipped') or 'failed' finished recordings for AI detection."""
    if scope == "existing":
        target = "skipped"
    elif scope == "failed":
        target = "failed"
    else:
        raise ValueError(f"Unknown backfill scope: {scope!r}")

    now = int(time.time())
    with db.tx() as c:
        cur = c.execute(
            "UPDATE recordings SET ads_ai_state = 'queued', ads_ai_tried_at = NULL, "
            "ads_ai_error = NULL, updated_at = ? "
            "WHERE kind = 'recording' AND state IN ('finished', 'moving', 'in_plex') "
            "AND ads_ai_state = ?",
            (now, target),
        )
        return int(cur.rowcount or 0)


def backfill_counts() -> dict[str, int]:
    """Return counts of skipped ('existing'), failed, and queued finished recordings."""
    rows = db.query(
        "SELECT ads_ai_state, COUNT(*) AS n FROM recordings "
        "WHERE kind = 'recording' AND state IN ('finished', 'moving', 'in_plex') "
        "AND ads_ai_state IN ('skipped', 'failed', 'queued') "
        "GROUP BY ads_ai_state"
    )
    counts = {"existing": 0, "failed": 0, "queued": 0}
    mapping = {"skipped": "existing", "failed": "failed", "queued": "queued"}
    for r in rows:
        key = mapping.get(r["ads_ai_state"])
        if key:
            counts[key] = int(r["n"] or 0)
    return counts


def _scrub_error(exc: Exception) -> str:
    if isinstance(exc, aiservices.AIError) and exc.kind == "limit":
        return "Daily token limit reached"
    return (aiservices._scrub_text(str(exc)) or type(exc).__name__)[:200]


def _next_finished_recording():
    rows = db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' "
        "AND state IN ('finished', 'moving', 'in_plex') "
        "AND (ads_ai_state IS NULL OR ads_ai_state = 'queued') "
        "ORDER BY (ads_ai_state = 'queued') DESC, "
        "COALESCE(ended_at, updated_at, created_at, 0) DESC, id DESC"
    )
    wait_comskip = adskip.available() and adskip.final_on()
    with _claim_lock:
        taken = set(_claimed)
    for rec in rows:
        if rec["id"] in adskip._scans or rec["id"] in taken:
            continue
        if (
            wait_comskip
            and rec["ads_ai_state"] is None
            and (rec["ads_final"] or 0) == 0
            and (rec["ads_fails"] or 0) < adskip.MAX_FAILS
        ):
            continue
        if not _source_path(rec):
            continue
        return rec
    return None


def _next_live_candidate() -> tuple[Any, float, float] | None:
    if db.get_setting("adskip_ai_live") != "1":
        return None
    prov, _ = _provider_for(is_live=True)
    if not prov or prov not in aiservices.PROVIDERS:
        return None
    if aiservices.is_paused(prov):
        return None
    try:
        aiservices.check_budget(prov)
    except aiservices.AIError:
        return None

    # Recordings in progress and live TV sessions alike. A second size of a
    # live channel follows its source's capture, so only the source is read.
    rows = db.query(
        "SELECT * FROM recordings WHERE kind IN ('recording', 'live') AND state = 'recording' "
        "AND live_source IS NULL ORDER BY started_at DESC, id DESC"
    )
    with _claim_lock:
        taken = set(_claimed)
    for rec in rows:
        if rec["id"] in taken:
            continue
        src = _source_path(rec)
        if not src:
            continue
        dur = recorder.view_info(rec["uid"]).get("seconds") or 0.0
        if not dur:
            with _reading_file(rec["id"]):
                dur = _probe_duration(src)
        settled_end = float(dur) - adskip.LIVE_SETTLE_SECONDS
        last_end = live_frontier(rec["id"])
        chunk = LIVE_SESSION_CHUNK_SECONDS if rec["kind"] == "live" else LIVE_CHUNK_SECONDS
        if _break_open(rec["id"]):
            chunk = FOLLOW_UP_S
        elif db.one(
            "SELECT 1 FROM ad_breaks WHERE recording_id = ? AND COALESCE(source, 'comskip') != 'ai' "
            "AND end_s > ? AND end_s <= ?", (rec["id"], last_end, settled_end - STD_END_WAIT_S),
        ):
            chunk = min(chunk, FOLLOW_UP_S)
        if settled_end - last_end >= chunk:
            return rec, last_end, settled_end
    return None


def _has_work() -> bool:
    rec_prov, _ = _provider_for(is_live=False)
    if rec_prov and rec_prov in aiservices.PROVIDERS and not aiservices.is_paused(rec_prov):
        try:
            aiservices.check_budget(rec_prov)
            if _next_finished_recording() is not None:
                return True
        except aiservices.AIError:
            pass
    return _next_live_candidate() is not None


# ---------- how the AI checks are doing ----------

def _std_breaks(rec_id: int) -> list[tuple[float, float]]:
    """The standard detector's breaks for a recording, to compare the AI with."""
    return [(float(r["start_s"]), float(r["end_s"])) for r in db.query(
        "SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? "
        "AND COALESCE(source, 'comskip') != 'ai' ORDER BY start_s", (rec_id,))]


def _compare(base, ai, tol: float = 20.0) -> dict[str, int]:
    """How the AI's breaks differ from the standard detector's: kept (both
    ends within tol), moved (overlap, an end differs), added, removed."""
    kept = moved = added = 0
    for s, e in ai:
        over = [(bs, be) for bs, be in base if bs < e and be > s]
        if not over:
            added += 1
        elif any(abs(bs - s) <= tol and abs(be - e) <= tol for bs, be in over):
            kept += 1
        else:
            moved += 1
    removed = sum(1 for bs, be in base if not any(s < be and e > bs for s, e in ai))
    return {"kept": kept, "moved": moved, "added": added, "removed": removed}


def _load_stats() -> list[dict[str, Any]]:
    try:
        data = json.loads(db.get_setting("adskip_ai_stats") or "[]")
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def _note_check(rec, kind: str, ok: bool, secs: float, base, ai, *,
                window: tuple[float, float] | None = None, error: str | None = None) -> None:
    """One line in the log per check, and a short history for the summary."""
    try:
        diff = _compare(base, ai) if ok else {"kept": 0, "moved": 0, "added": 0, "removed": 0}
        where = f" {window[0] / 60:.0f} to {window[1] / 60:.0f} min" if window else ""
        if ok:
            log.info("AI ad check, %s %s%s (%s): %d breaks; vs standard: %d same, %d moved, "
                     "%d added, %d removed; %.0f s",
                     kind, rec["id"], where, rec["title"], len(ai), diff["kept"], diff["moved"],
                     diff["added"], diff["removed"], secs)
        stats = _load_stats()
        stats.append({"at": int(time.time()), "ok": ok, "kind": kind, "secs": round(secs, 1),
                      "breaks": len(ai), **diff, "title": rec["title"] or "", "error": error or ""})
        db.set_setting("adskip_ai_stats", json.dumps(stats[-STATS_KEEP:]))
    except Exception:  # noqa: BLE001
        log.debug("could not note an AI check", exc_info=True)


def summary(now: int | None = None, hours: int = 24) -> dict[str, Any]:
    """The last `hours` of AI checks, and a verdict: ok, tune, failing or idle."""
    cur = int(time.time()) if now is None else int(now)
    recent = [c for c in _load_stats() if c.get("at", 0) >= cur - hours * 3600]
    done = [c for c in recent if c.get("ok")]
    failed = len(recent) - len(done)
    tot = {k: sum(int(c.get(k, 0)) for c in done) for k in ("breaks", "kept", "moved", "added", "removed")}
    changed = tot["moved"] + tot["added"] + tot["removed"]
    compared = changed + tot["kept"]
    avg = sum(float(c.get("secs", 0)) for c in done) / len(done) if done else 0.0
    if not recent:
        verdict = "idle"
    elif failed > len(done):
        verdict = "failing"
    elif len(done) >= 6 and compared and changed == 0:
        verdict = "tune"          # the AI agrees with everything: cost for nothing
    elif len(done) >= 6 and compared and tot["kept"] == 0 and tot["removed"] > tot["breaks"]:
        verdict = "tune"          # it throws away nearly everything: likely wrong
    else:
        verdict = "ok"
    last = recent[-1] if recent else None
    return {"verdict": verdict, "hours": hours, "checks": len(recent), "failed": failed,
            "avg_secs": round(avg), **tot, "last": last}


_VERDICT_WORDS = {
    "ok": "OK",
    "tune": "Check settings: the AI changes almost nothing, or almost everything",
    "failing": "Failing: most checks did not finish",
    "idle": "No checks yet",
}


def summary_line(now: int | None = None) -> str:
    s = summary(now)
    if s["verdict"] == "idle":
        return "AI ad detection: no checks in the last 24 hours."
    return (f"AI ad detection, last 24 hours: {_VERDICT_WORDS[s['verdict']]}. "
            f"{s['checks']} checks, {s['failed']} failed, {s['breaks']} breaks; "
            f"vs standard: {s['kept']} same, {s['moved']} moved, {s['added']} added, "
            f"{s['removed']} removed; about {s['avg_secs']} s a check.")


def _maybe_log_summary(cur: int) -> None:
    last = int(db.get_setting("adskip_ai_summary_at") or 0)
    if cur - last < SUMMARY_EVERY_S:
        return
    db.set_setting("adskip_ai_summary_at", str(cur))
    if last:                       # not on the very first tick after start
        log.info("%s", summary_line(cur))


def _retry_locked(write):
    """Run a database write, waiting out a busy database.

    A write that meets a busy database for 30 s fails with "database is
    locked", and that used to throw away a whole finished check (recording
    47, 2026-12-16). The write is in one transaction, so trying again is safe.
    """
    for attempt in range(DB_RETRY_TRIES):
        try:
            return write()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                raise
            if attempt + 1 >= DB_RETRY_TRIES or _stopping.is_set():
                raise
            log.info("Database busy, saving the AI ad check again (try %s)", attempt + 2)
            time.sleep(DB_RETRY_PAUSE_S * (attempt + 1))


def _process_finished(rec, now: int) -> None:
    rec_id = rec["id"]
    began = time.monotonic()
    base = _std_breaks(rec_id)
    try:
        breaks = scan_recording(rec)
        if _stopping.is_set():
            return
        def save():
            with db.tx() as c:
                c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
                c.executemany(
                    "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                    "VALUES (?, ?, ?, 1, 'ai')",
                    [(rec_id, s, e) for s, e in breaks],
                )
                c.execute(
                    "UPDATE recordings SET ads_ai_state = 'done', ads_ai_tried_at = ?, "
                    "ads_ai_error = NULL, ads_final = 1, updated_at = ? WHERE id = ?",
                    (now, now, rec_id),
                )

        _retry_locked(save)
        _set_progress(rec_id, None)
        _note_check(rec, "recording", True, time.monotonic() - began, base, breaks)
        if breaks and adrecon.enabled():
            try:
                adrecon.queue_learn(rec_id, source="ai", breaks=breaks)
            except Exception:  # noqa: BLE001
                log.debug("adrecon.queue_learn failed for rec_id=%s", rec_id, exc_info=True)
    except Exception as exc:  # noqa: BLE001
        if _stopping.is_set():
            log.info("AI ad detection interrupted during shutdown for recording %s", rec_id)
            return
        log.warning("AI ad detection failed for recording %s: %s", rec_id, exc)
        _note_check(rec, "recording", False, time.monotonic() - began, base, [], error=_scrub_error(exc))
        err_text = _scrub_error(exc)
        _retry_locked(lambda: recorder._set(
            rec_id,
            ads_ai_state="failed",
            ads_ai_tried_at=now,
            ads_ai_error=err_text,
            updated_at=now,
        ))
    try:
        health.refresh_ai_adskip(now)
    except Exception:  # noqa: BLE001
        log.exception("Failed to refresh AI health notices")


def _process_live(rec, win_start: float, win_end: float, now: int) -> None:
    rec_id = rec["id"]
    began = time.monotonic()
    base = [(s, e) for s, e in _std_breaks(rec_id) if e > win_start and s < win_end]
    try:
        new_breaks = scan_recording(rec, live_window=(win_start, win_end))
        if _stopping.is_set():
            return
        rows = db.query(
            "SELECT start_s, end_s, COALESCE(source, 'comskip') AS source "
            "FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
            (rec_id,),
        )
        # The AI's own breaks so far, plus this piece's. The standard
        # detector's breaks inside this piece are replaced by the AI's answer;
        # the ones outside it stay the standard detector's, never relabeled.
        covered = [(float(r["start_s"]), float(r["end_s"])) for r in rows if r["source"] == "ai"]
        future_comskip = [
            (float(r["start_s"]), float(r["end_s"]))
            for r in rows
            if r["source"] != "ai" and not (win_start <= float(r["start_s"]) < win_end)
        ]
        ai_merged = adskip.merge_breaks(covered + new_breaks, min_gap_s=MERGE_GAP_S)
        def save():
            with db.tx() as c:
                c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
                c.executemany(
                    "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                    "VALUES (?, ?, ?, 0, 'ai')",
                    [(rec_id, s, e) for s, e in ai_merged],
                )
                c.executemany(
                    "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                    "VALUES (?, ?, ?, 0, 'comskip')",
                    [(rec_id, s, e) for s, e in future_comskip],
                )

        _retry_locked(save)
        _set_progress(rec_id, win_end, (win_start, win_end), ok=True,
                      open_end=any(e >= win_end - 1.0 for _, e in new_breaks))
        _note_check(rec, rec["kind"], True, time.monotonic() - began, base, new_breaks,
                    window=(win_start, win_end))
    except Exception as exc:  # noqa: BLE001
        if _stopping.is_set():
            log.info("Live AI ad detection interrupted during shutdown for recording %s", rec_id)
            return
        log.warning("Live AI ad detection failed for recording %s: %s", rec_id, exc)
        _note_check(rec, rec["kind"], False, time.monotonic() - began, base, [],
                    window=(win_start, win_end), error=_scrub_error(exc))
        _set_progress(rec_id, win_end, (win_start, win_end), ok=False)
    try:
        health.refresh_ai_adskip(now)
    except Exception:  # noqa: BLE001
        log.exception("Failed to refresh AI health notices")


def recorded_lanes() -> int:
    try:
        n = int(db.get_setting("adskip_ai_recorded_lanes") or 1)
    except ValueError:
        n = 1
    return max(1, min(MAX_RECORDED_LANES, n))


@contextlib.contextmanager
def _claim(rec_id: int):
    """Mark a recording as being worked on, so no other lane takes it too."""
    with _claim_lock:
        _claimed.add(rec_id)
    try:
        yield
    finally:
        with _claim_lock:
            _claimed.discard(rec_id)


def _take_finished():
    """The next finished recording, claimed for the calling lane, or None."""
    rec_prov, _ = _provider_for(is_live=False)
    if not rec_prov or rec_prov not in aiservices.PROVIDERS or aiservices.is_paused(rec_prov):
        return None
    try:
        aiservices.check_budget(rec_prov)
    except aiservices.AIError:
        return None
    with _claim_lock:
        rec = _next_finished_recording()
        if rec is not None:
            _claimed.add(rec["id"])
    return rec


def _run_next(now: int | None = None, lane: str = "all") -> bool:
    """Process one pending item synchronously. lane: "live" (live TV and
    recordings in progress only), "recorded" (finished recordings only), or
    "all"."""
    cur = int(time.time()) if now is None else int(now)
    if db.get_setting("adskip_ai_enabled") != "1":
        return False

    if lane in ("all", "recorded"):
        rec = _take_finished()
        if rec is not None:
            try:
                _process_finished(rec, cur)
            finally:
                with _claim_lock:
                    _claimed.discard(rec["id"])
            return True
        if lane == "recorded":
            return False

    live_item = _next_live_candidate()
    if live_item is not None:
        rec, win_start, win_end = live_item
        with _claim(rec["id"]):
            _process_live(rec, win_start, win_end, cur)
        return True
    return False


def _worker_loop(stop_ev: threading.Event, lane: str = "recorded") -> None:
    try:
        while not stop_ev.is_set() and not _stopping.is_set():
            if not _run_next(lane=lane):
                break
    except Exception:  # noqa: BLE001
        log.exception("AI vision worker loop crashed (%s lane)", lane)


def _start_lane(lane: str) -> tuple[threading.Thread, threading.Event]:
    stop_ev = threading.Event()
    t = threading.Thread(target=_worker_loop, args=(stop_ev, lane), daemon=True,
                         name=f"ce-advision-{lane}")
    t.start()
    return t, stop_ev


def _start_live_worker() -> None:
    global _live_worker, _live_stop
    with _worker_lock:
        if _stopping.is_set() or (_live_worker is not None and _live_worker.is_alive()):
            return
        _live_worker, _live_stop = _start_lane("live")


def _start_extra_workers() -> None:
    """Recorded lanes 2 to 4, when the owner allows more than one."""
    with _worker_lock:
        if _stopping.is_set():
            return
        _extra_workers[:] = [(t, e) for t, e in _extra_workers if t.is_alive()]
        while len(_extra_workers) < recorded_lanes() - 1:
            _extra_workers.append(_start_lane("recorded"))


def _start_worker() -> None:
    global _worker, _worker_stop
    with _worker_lock:
        if _stopping.is_set():
            return
        if _worker is not None and _worker.is_alive():
            return
        stop_ev = threading.Event()
        _worker_stop = stop_ev
        _worker = threading.Thread(
            target=_worker_loop, args=(stop_ev, "recorded"), daemon=True, name="ce-advision",
        )
        _worker.start()


def _midnight_rollover(now: int) -> None:
    global _last_day
    cur_day = aiservices._server_day(now)
    if db.get_setting("adskip_ai_auto_backfill_failed") == "1":
        rec_prov, _ = _provider_for(is_live=False)
        budget_ok = True
        if rec_prov and rec_prov in aiservices.PROVIDERS:
            try:
                aiservices.check_budget(rec_prov)
            except aiservices.AIError:
                budget_ok = False
        if budget_ok:
            failed = db.query(
                "SELECT id, ads_ai_tried_at, ads_ai_error FROM recordings "
                "WHERE kind = 'recording' AND state IN ('finished', 'moving', 'in_plex') "
                "AND ads_ai_state = 'failed'"
            )
            to_queue = [
                r["id"]
                for r in failed
                if "limit" in (r["ads_ai_error"] or "").lower()
                and r["ads_ai_tried_at"] is not None
                and aiservices._server_day(r["ads_ai_tried_at"]) != cur_day
            ]
            if to_queue:
                marks = ",".join("?" * len(to_queue))
                with db.tx() as c:
                    c.execute(
                        f"UPDATE recordings SET ads_ai_state = 'queued', ads_ai_error = NULL, "
                        f"updated_at = ? WHERE id IN ({marks})",
                        (now, *to_queue),
                    )
                health.refresh_ai_adskip(now)

    if _last_day is not None and _last_day != cur_day:
        health.refresh_ai_adskip(now)
    _last_day = cur_day


def tick(now: int | None = None) -> None:
    """Periodic hook: auth check, midnight limit rollover, and background worker wake."""
    global _last_auth_check
    try:
        cur = int(time.time()) if now is None else int(now)
        if db.get_setting("adskip_ai_enabled") != "1":
            return

        if _last_auth_check == 0 or cur - _last_auth_check >= AUTH_CHECK_INTERVAL_S:
            _last_auth_check = cur
            for pid in sorted(health.assigned_ai_providers()):
                try:
                    aiservices.check_auth(pid)
                except Exception:  # noqa: BLE001
                    log.warning("Periodic AI auth check failed for %s", pid)
            try:
                health.refresh_ai_adskip(cur)
            except Exception:  # noqa: BLE001
                log.warning("Periodic AI health refresh failed")

        _midnight_rollover(cur)
        _maybe_log_summary(cur)

        with _worker_lock:
            worker_alive = _worker is not None and _worker.is_alive()
            live_alive = _live_worker is not None and _live_worker.is_alive()
        if not worker_alive and _has_work():
            _start_worker()
            if recorded_lanes() > 1:
                _start_extra_workers()
        # Live TV never waits behind recorded media: it has a lane of its own.
        if not live_alive and _next_live_candidate() is not None:
            _start_live_worker()
    except Exception:  # noqa: BLE001
        log.exception("advision tick failed")


def shutdown() -> None:
    """Stop any running AI vision worker and terminate active ffmpeg reads."""
    global _worker, _worker_stop, _live_worker, _live_stop, _last_auth_check, _last_day
    _stopping.set()
    with _worker_lock:
        w = _worker
        stop_ev = _worker_stop
        others = [(t, e) for t, e in _extra_workers]
        if _live_worker is not None and _live_stop is not None:
            others.append((_live_worker, _live_stop))
    if stop_ev is not None:
        stop_ev.set()
    for _, e in others:
        e.set()
    with _busy_lock:
        procs = list(_active_procs)
    for proc in procs:
        try:
            proc.kill()
        except OSError:
            pass
    if w is not None and w.is_alive() and w is not threading.current_thread():
        w.join(timeout=10.0)
    for t, _ in others:
        if t.is_alive() and t is not threading.current_thread():
            t.join(timeout=10.0)
    if w is not None and w.is_alive():
        return
    with _worker_lock:
        _worker = None
        _worker_stop = None
        _live_worker = None
        _live_stop = None
        _extra_workers.clear()
    with _claim_lock:
        _claimed.clear()
    _stopping.clear()
    with _live_lock:
        _live_progress.clear()
    _last_auth_check = 0
    _last_day = None
