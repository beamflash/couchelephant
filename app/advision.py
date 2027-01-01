"""Two-pass AI vision commercial detection, backfill queue, and handover coordination."""

from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import logging
import math
import os
import re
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


MAX_BREAK_S = 660.0
MAX_AD_RATIO = 0.55
MERGE_GAP_S = 15.0

LIVE_CHUNK_SECONDS = 12 * 60
# Someone is watching (live TV, or a recording in progress a player is on),
# so it is checked in shorter pieces: Skip ad comes within minutes of a
# break's end, not up to a quarter hour later (2026-12-17 tests: 3 to 10
# minutes late with 6 and 12 minute pieces).
LIVE_SESSION_CHUNK_SECONDS = 4 * 60
WATCHED_WITHIN_S = 600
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
# A read gets this much more time for each second of video it covers: a busy
# disk (four recordings and the standard detector at once) took a 16-minute
# piece past 120 s on an 8.7-hour test (2026-12-17).
FFMPEG_TIMEOUT_PER_S = 0.2
# A long recording makes many steps, and one bad step (a damaged spot, a reply
# in prose) used to throw the whole check away. Now it is skipped, and the
# check fails only when more than this share of its steps fail.
MAX_FAILED_STEP_SHARE = 0.5
DB_RETRY_TRIES = 5
DB_RETRY_PAUSE_S = 2.0
FFPROBE_TIMEOUT_S = 30.0
HTTP_WORKERS = 3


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
        # round=up: a tile shows the last picture at or before its time. The
        # default takes the one half a step later, so a 15 s tile showed what
        # came 7 s after the time printed on it, and breaks started early.
        "-vf", f"fps=fps=1/{float(step_s):g}:round=up:start_time=0,scale={TILE_W}:{TILE_H}",
        "-frames:v", str(max(1, math.ceil(float(dur) / float(step_s) - 0.01))),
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
            out, err = proc.communicate(timeout=FFMPEG_TIMEOUT_S + FFMPEG_TIMEOUT_PER_S * float(dur))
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


_BLACK = re.compile(r"black_start:([\d.]+) black_end:([\d.]+)")
_SILENCE = re.compile(r"silence_start: (-?[\d.]+)|silence_end: ([\d.]+)")


def _cuts(rec_id: int, src: str, t0: float, t1: float) -> list[tuple[float, float]]:
    """Every cut between two programs or ads in this stretch: where the picture
    is black and the sound is silent together. Read from the file, no AI.

    On a football game every break edge had one (2026-12-31), and a dark scene
    or a pause in the talk alone is neither. An empty list when there is none,
    or when the stretch cannot be read: the caller keeps what it had."""
    t0 = max(0.0, float(t0))
    prefix, extra = _low_priority()
    cmd = [*prefix, recorder.FFMPEG, "-hide_banner", "-nostats", "-ss", f"{t0:.3f}",
           "-t", f"{max(0.1, float(t1) - t0):.3f}", "-i", src,
           "-map", "0:v:0", "-map", "0:a:0", "-sn", "-dn",
           "-vf", "scale=320:180,blackdetect=d=0.03:pix_th=0.12:pic_th=0.95",
           "-af", "silencedetect=n=-50dB:d=0.08", "-f", "null", "-"]
    with _reading_file(rec_id):
        try:
            res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 errors="replace", timeout=FFMPEG_TIMEOUT_S, **extra)
        except (OSError, subprocess.SubprocessError):
            return []
    black = [(float(a), float(b)) for a, b in _BLACK.findall(res.stderr)]
    quiet: list[tuple[float, float]] = []
    since = None
    for a, b in _SILENCE.findall(res.stderr):
        if a:
            since = float(a)
        elif since is not None:
            quiet.append((since, float(b)))
            since = None
    if since is not None:
        quiet.append((since, float(t1) - t0))
    found: list[tuple[float, float]] = []
    for a, b in black:
        if not any(qa < b and qb > a for qa, qb in quiet):
            continue
        if found and t0 + a - found[-1][1] < 1.0:     # one cut that flickered
            found[-1] = (found[-1][0], round(t0 + b, 2))
        else:
            found.append((round(t0 + a, 2), round(t0 + b, 2)))
    return found


def _cut_near(rec_id: int, src: str, t: float, reach: float | None = None) -> tuple[float, float] | None:
    """The cut closest to `t`, or None when there is none within reach."""
    reach = CUT_REACH_S if reach is None else reach
    found = [(a, b) for a, b in _cuts(rec_id, src, t - reach - 1.0, t + reach + 1.0)
             if a - reach <= t <= b + reach]
    return min(found, key=lambda c: abs((c[0] + c[1]) / 2 - t), default=None)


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


# ---------- the AI says which frames are ads; the code finds the edges ----------
#
# Asking the model for start and end times read off a sheet went wrong at the
# edges of a show (2026-12-16 tests: Haiku missed 69 s and 140 s of ads on one
# Judge Judy and cut many football breaks short). Here the model only says
# which tiles show an ad. Pass 1 at 15 or 20 s a tile finds the breaks, then
# one call per break looks at its two edges at 2 s a tile.
EDGE_MARGIN_S = 4.0
# An edge the AI read off 2 s tiles moves to the exact cut when one is this near.
CUT_REACH_S = 4.0
# How close the standard detector's edge must be to a cut to count as the same.
STD_CUT_S = 3.0
# An AI edge with no cut moves to the standard detector's edge when that one
# has a cut and is this near. Further off, the two saw different things.
SETTLE_S = 45.0
# The same for an end that is too late, which would skip the program itself, on
# a channel that always cuts (CUTS_SHARE).
SETTLE_LATE_END_S = 90.0
# A piece between two cuts just before a break, this short, is a promo. Made of
# scenes from a show, it looks like the program. Program pieces are longer.
PROMO_S = (4.0, 16.0)
# A hole in a break shorter than this is ads the AI missed, not the program.
HOLE_S = 60.0
# When this share of the break edges has a cut, the channel always cuts so. Then
# a short hit with no cut at either end is not a break, and a start with none is
# inside a promo that began at the cut before it.
CUTS_SHARE = 0.7
CUTS_MIN_EDGES = 6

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


def _agreed_edges(rec_id: int, src: str, cand: tuple[float, float], step_s: float,
                  std: list[tuple[float, float]], win_start: float,
                  win_end: float) -> tuple[float, float] | None:
    """The exact edges of a break the AI and the standard detector both found,
    or None when they must be looked at. Pass 1 puts an edge within one tile.
    It is certain when that stretch holds one cut and the standard detector
    chose it too. Two cuts (a short ad first) leave a doubt, so the AI looks."""
    def edge(c: float, side: int) -> tuple[float, float] | None:
        lo, hi = c - step_s - STD_CUT_S, c + STD_CUT_S
        picks = [b[side] for b in std if lo <= b[side] <= hi]
        if len(picks) != 1:
            return None
        found = _cuts(rec_id, src, lo, hi)
        if len(found) != 1 or not found[0][0] - STD_CUT_S <= picks[0] <= found[0][1] + STD_CUT_S:
            return None
        return found[0]

    c0, c1 = cand
    if c0 <= win_start:
        start = c0
    elif (cut := edge(c0, 0)) is not None:
        start = cut[0]
    else:
        return None
    if c1 >= win_end:
        end = c1
    elif (cut := edge(c1, 1)) is not None:
        end = cut[1]
    else:
        return None
    return (start, end) if end > start else None


def _settle(rec_id: int, src: str, breaks: list[tuple[float, float]],
            std: list[tuple[float, float]], win_start: float,
            win_end: float) -> list[tuple[float, float]]:
    """Put right what the AI gets wrong now and then, from the cuts in the file
    and the standard detector's breaks. Measured on hand-checked recordings
    (scripts/ai_eval.py, 2026-12-31)."""
    def cut_at(t: float) -> tuple[float, float] | None:
        return _cut_near(rec_id, src, t, reach=STD_CUT_S)

    # Ads the AI missed inside a break the standard detector saw whole.
    joined: list[tuple[float, float]] = []
    for s, e in sorted(breaks):
        if joined and s - joined[-1][1] < HOLE_S and any(
                abs(a - joined[-1][0]) <= SETTLE_S and abs(b - e) <= SETTLE_S for a, b in std):
            joined[-1] = (joined[-1][0], max(joined[-1][1], e))
        else:
            joined.append((s, e))

    def share_ok(rows) -> bool:
        edges = 2 * len(rows)
        return edges >= CUTS_MIN_EDGES and sum(a + b for *_, a, b in rows) >= CUTS_SHARE * edges

    seen = [(s, e, s <= win_start or cut_at(s) is not None,
             e >= win_end or cut_at(e) is not None) for s, e in joined]
    late = SETTLE_LATE_END_S if share_ok(seen) else SETTLE_S
    out: list[tuple[float, float, bool, bool]] = []
    for s, e, s_cut, e_cut in seen:
        over = [(a, b) for a, b in std if a < e and b > s]
        if not s_cut and over:
            a = min((a for a, _ in over), key=lambda t: abs(t - s))
            if abs(a - s) <= SETTLE_S and (cut := cut_at(a)):
                s, s_cut = cut[0], True
        if not e_cut and over:
            b = min((b for _, b in over), key=lambda t: abs(t - e))
            if b - e <= SETTLE_S and e - b <= late and (cut := cut_at(b)):
                e, e_cut = cut[1], True
        if e > s:
            out.append((s, e, s_cut, e_cut))

    always_cuts = share_ok(out)
    kept = []
    for s, e, s_cut, e_cut in out:
        if always_cuts and not (s_cut or e_cut) and e - s < HOLE_S and not any(
                a < e and b > s for a, b in std):
            continue
        if s > win_start and (s_cut or always_cuts):
            before = [c for c in _cuts(rec_id, src, s - PROMO_S[1] - 1.0, s - 1.0)
                      if PROMO_S[0] <= s - c[1] <= PROMO_S[1]]
            if before:
                s = max(win_start, before[0][0])
        kept.append((s, e))
    return adskip.merge_breaks(kept, min_gap_s=MERGE_GAP_S)


def _scan_tiles(rec, provider_id: str, chosen_model: str, src: str, win_start: float,
                win_end: float, comskip_breaks: list[tuple[float, float]], title: str,
                section: str) -> list[tuple[float, float]]:
    rec_id = rec["id"]
    win_dur = win_end - win_start
    step_s = PASS1_STEP_LONG if win_dur > LONG_RECORDING_S else PASS1_STEP_SHORT
    sheet_dur = PASS1_TILES * step_s
    steps: dict[str, Any] = {"total": 0, "failed": 0, "last": "", "exc": None}
    steps_lock = threading.Lock()

    def _step_failed(what: str, exc: Exception) -> None:
        with steps_lock:
            steps["failed"] += 1
            steps["last"] = str(exc)
            steps["exc"] = exc
        log.info("AI ad check, recording %s: skipped %s: %s", rec_id, what, exc)

    def _check_steps() -> None:
        if steps["total"] and steps["failed"] / steps["total"] > MAX_FAILED_STEP_SHARE:
            # Chained to the last step's own error, so the reason a person
            # reads is that one (a sign-in, the video) and not "steps".
            raise RuntimeError(
                f"{steps['failed']} of {steps['total']} steps could not be checked; last: {steps['last']}"
            ) from steps["exc"]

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
            try:
                frames = _extract_frames(rec_id, src, t0, t1 - t0, step_s, nokey=True)
            except RuntimeError as exc:
                if "timed out" not in str(exc) or _stopping.is_set():
                    raise
                # A busy disk passes; try the piece once more before skipping it.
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
        raise RuntimeError(steps["last"] or f"ffmpeg returned no frames for recording {rec_id}") from steps["exc"]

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
    # unless it is at the window's edge, where a break may go on, or the
    # standard detector saw ads there too.
    coarse = [(a, b) for a, b in coarse
              if b - a > step_s or a <= win_start + step_s or b >= win_end
              or any(x < b and y > a for x, y in comskip_breaks)]

    # Pass 2: each break's two edges at 2 s a tile, in one call.
    def _edges(cand: tuple[float, float]) -> tuple[float, float] | None:
        c0, c1 = cand
        try:
            known = _agreed_edges(rec_id, _resolve_current_src(rec, src), cand, step_s,
                                  comskip_breaks, win_start, win_end)
        except OSError:
            known = None            # moved a moment ago; the check below says so
        if known is not None:
            return known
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
        # Only an edge that was seen moves; the recording's own ends stay.
        if new_s is not None and c0 > win_start and (cut := _cut_near(rec_id, cur, s)):
            s = cut[0]
        if new_e is not None and c1 < win_end and (cut := _cut_near(rec_id, cur, e)):
            e = cut[1]
        return (round(s, 2), round(e, 2)) if e > s else None

    steps["total"] += len(coarse)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        refined = [r for r in _map_ordered(pool, _edges, coarse) if r is not None]
    _check_steps()

    merged = adskip.merge_breaks(refined + kept, min_gap_s=MERGE_GAP_S)
    try:
        merged = _settle(rec_id, _resolve_current_src(rec, src), merged, comskip_breaks,
                         win_start, win_end)
    except OSError:
        log.info("AI ad check, recording %s: edges not settled, the file moved", rec_id)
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


def scan_recording(
    rec,
    *,
    live_window: tuple[float, float] | None = None,
) -> list[tuple[float, float]]:
    """Find a recording's breaks (or a live window's) with the AI: Pass 1 says
    which frames are ads, Pass 2 looks at each break's edges at 2 s a frame."""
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

    merged = _scan_tiles(rec, provider_id, chosen_model, src, win_start, win_end,
                         comskip_breaks, title, section)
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


# What a person reads on the recording after "AI check failed: ". Short and
# plain: no error text, no addresses, no keys.
_REASON_BY_KIND = {
    "limit": "the daily token limit was reached",
    "config": "the AI service is not set up",
    "auth_expired": "the AI service sign-in expired",
    "quota": "the AI service was busy or out of quota",
    "network": "the AI service could not be reached",
    "update_needed": "the AI service needs an update",
}


def plain_reason(exc: BaseException) -> str:
    """Why an AI check failed, in words for the recording's details."""
    seen = 0
    while exc is not None and seen < 5:
        seen += 1
        text = str(exc).lower()
        if isinstance(exc, aiservices.BadReplyError):
            return "the AI service gave an answer that could not be read"
        if isinstance(exc, aiservices.AIError):
            return _REASON_BY_KIND.get(exc.kind, "the AI service returned an error")
        if isinstance(exc, FileNotFoundError):
            return "the recording's file was not found"
        if isinstance(exc, sqlite3.OperationalError):
            return "the database was busy"
        if isinstance(exc, ValueError) and "sanity limit" in text:
            return "the AI marked too much of it as ads"
        # A step's error comes first when there is one (see _check_steps).
        if exc.__cause__ is not None and not isinstance(exc.__cause__, subprocess.TimeoutExpired):
            exc = exc.__cause__
            continue
        if "ffmpeg" in text or "duration" in text:
            return "the video could not be read"
        if "steps could not be checked" in text:
            return "too many parts could not be checked"
        break
    return "something went wrong"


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
        watched = rec["kind"] == "live" or recorder.watched_recently(rec, WATCHED_WITHIN_S)
        chunk = LIVE_SESSION_CHUNK_SECONDS if watched else LIVE_CHUNK_SECONDS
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
                    "ads_ai_error = NULL, ads_ai_reason = NULL, ads_final = 1, updated_at = ? "
                    "WHERE id = ?",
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
        reason = plain_reason(exc)
        _retry_locked(lambda: recorder._set(
            rec_id,
            ads_ai_state="failed",
            ads_ai_tried_at=now,
            ads_ai_error=err_text,
            ads_ai_reason=reason,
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
        # The standard detector's breaks stand in that piece; the recording
        # says why. A later piece that works does not clear it.
        reason = plain_reason(exc)
        try:
            _retry_locked(lambda: recorder._set(rec_id, ads_ai_reason=reason))
        except Exception:  # noqa: BLE001
            log.debug("could not save why a live AI check failed", exc_info=True)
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
