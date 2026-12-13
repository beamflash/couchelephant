"""Small pictures along a recording, for the preview over a player's scrub bar.

One JPEG every EVERY seconds of player time, WIDTH pixels wide, kept in
rec_dir/thumbs/ beside the recording's other files, so every path that
removes a recording removes its pictures too.

Made from the viewing copy, whose player time is the time a player seeks
in. Every segment of the copy starts on a keyframe, so a picture is that one
keyframe decoded alone (-skip_frame nokey): no decoding of the frames
between, which is what keeps this cheap. The segment whose start is nearest
the picture's time is used, so a picture is at most half a segment (2 s) off.
A recording whose copy was tidied away (it plays on demand from its file)
gets its missing pictures from the file instead, one input seek each.

It runs in one background thread at the lowest priority, one ffmpeg at a
time, a batch per recording per pass, recordings still coming in first. A
player only ever reads files that are there: nothing here is on the
request path.
"""
import json
import logging
import os
import shutil
import subprocess
import sys
import threading

from . import db, recorder

log = logging.getLogger("couchelephant.thumbs")

EVERY = 10
WIDTH = 320
# mjpeg quality, 2 (best) to 31: about 8 to 14 KB a picture at 320 wide.
QUALITY = 6
# Pictures one recording gets per pass, so one long backlog never starves
# a recording that is still coming in. A pass starts every few seconds.
BATCH = 24
# A picture that fails this many times is given up on.
TRIES = 2
DIR = "thumbs"
STATE = "state.json"
GRAB_TIMEOUT = 30


def thumbs_dir(uid: str) -> str:
    return os.path.join(recorder.rec_dir(uid), DIR)


def picture_path(uid: str, n: int) -> str:
    return os.path.join(thumbs_dir(uid), f"{n:05d}.jpg")


def _read_state(uid: str) -> dict:
    try:
        with open(os.path.join(thumbs_dir(uid), STATE), encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(uid: str, state: dict) -> None:
    path = os.path.join(thumbs_dir(uid), STATE)
    part = f"{path}.{os.getpid()}.part"
    try:
        with open(part, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(part, path)
    except OSError:
        pass        # the recording was removed under us


# ---------- what there is to read ----------

def _segments(uid: str) -> list[tuple[float, float, str]]:
    """The viewing copy's segments: (start, length, file), in player time."""
    try:
        with open(recorder.playlist_path(uid), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out, t, dur = [], 0.0, None
    for line in lines:
        if line.startswith("#EXTINF:"):
            try:
                dur = float(line[8:].split(",")[0])
            except ValueError:
                dur = None
        elif line and not line.startswith("#") and dur is not None:
            out.append((t, dur, os.path.join(recorder.view_dir(uid), line.split("?")[0])))
            t += dur
            dur = None
    return out


def _nearest(segs, at: float):
    """The segment whose start (a keyframe) is nearest `at`."""
    lo, hi = 0, len(segs) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if segs[mid][0] <= at:
            lo = mid
        else:
            hi = mid - 1
    best = segs[lo]
    if lo + 1 < len(segs) and segs[lo + 1][0] - at < at - best[0]:
        best = segs[lo + 1]
    return best


# ---------- one picture ----------

def _low_priority() -> tuple[list[str], dict]:
    """The command prefix and Popen arguments that put ffmpeg last in line."""
    if sys.platform == "win32":
        return [], {"creationflags": getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)}
    nice = shutil.which("nice")
    return ([nice, "-n", "19"] if nice else []), {}


def grab(src: str, out: str, seek: float | None = None) -> bool:
    """One picture from `src` into `out`: its first keyframe, or the
    keyframe at or before `seek` seconds. Written whole or not at all."""
    prefix, extra = _low_priority()
    part = out + ".part.jpg"
    args = [*prefix, recorder.FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-threads", "1", "-skip_frame", "nokey"]
    if seek is not None:
        args += ["-ss", f"{max(0.0, seek):.3f}", "-noaccurate_seek"]
    args += ["-i", src, "-map", "0:v:0", "-frames:v", "1",
             "-vf", f"yadif=deint=interlaced,scale={WIDTH}:-2",
             "-q:v", str(QUALITY), "-f", "image2", part]
    try:
        r = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=GRAB_TIMEOUT, **extra)
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("picture from %s failed: %s", src, e)
        _drop(part)
        return False
    if r.returncode != 0 or not os.path.isfile(part) or os.path.getsize(part) == 0:
        log.debug("picture from %s failed: %s", src, r.stderr[-300:])
        _drop(part)
        return False
    try:
        os.replace(part, out)
    except OSError:
        _drop(part)
        return False
    return True


def _drop(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# ---------- one recording ----------

def _start(rec, run: str, complete: bool) -> dict | None:
    """The folder and its state, made fresh when the copy started again
    (its times may have moved). Pictures of a finished recording are kept
    when its copy is only being made again; a copy that is growing again
    (a live channel taken up after it ended) starts them over. None when
    the recording's folder is gone: it is never made again for a recording
    removed a moment ago."""
    uid = rec["uid"]
    if not os.path.isdir(recorder.rec_dir(uid)):
        return None
    state = _read_state(uid)
    if state.get("run") != run and not (state.get("done") and complete):
        shutil.rmtree(thumbs_dir(uid), ignore_errors=True)
        state = {"run": run, "count": 0, "done": False, "failed": {}}
    try:
        os.makedirs(thumbs_dir(uid), exist_ok=True)
    except OSError:
        return None
    state.setdefault("failed", {})
    state.setdefault("count", 0)
    return state


def _growing(rec) -> bool:
    """Live TV, or a recording still being made: a copy that looks closed for
    a moment (the converter restarting) is not the end of it."""
    return rec["kind"] == "live" or rec["state"] in ("recording", "scheduled")


def make_some(rec, limit: int = BATCH, stop=lambda: False) -> int:
    """Makes up to `limit` missing pictures for one recording, until `stop`
    says so. Answers how many it made."""
    uid = rec["uid"]
    segs = _segments(uid)
    if segs:
        run = recorder.copy_token(uid) or "copy"
        complete = recorder.view_info(uid)["complete"] and not _growing(rec)
        end = segs[-1][0] + segs[-1][1]
        src = None
    else:
        # The file the recording plays from on demand.
        from . import ondemand
        src = ondemand._source(rec)
        if not src:
            return 0
        end = ondemand.duration(rec) or 0
        if end <= 0:
            return 0
        run = _read_state(uid).get("run") or "file"
        complete = True
        v0 = ondemand.start_offset(rec, src)
    state = _start(rec, run, complete)
    if state is None:
        return 0
    # A picture is made once its moment is in the copy.
    slots = int(end // EVERY) + 1 if end > 0 else 0
    if not complete:
        slots = int(max(0.0, end - 0.5) // EVERY) + 1 if end > 0.5 else 0
    made = 0
    failed = state["failed"]
    for n in range(slots):
        if made >= limit or stop():
            break
        out = picture_path(uid, n)
        if os.path.exists(out) or failed.get(str(n), 0) >= TRIES:
            continue
        if segs:
            seg = _nearest(segs, n * EVERY)
            ok = grab(seg[2], out)
        else:
            ok = grab(src, out, seek=n * EVERY + v0)
        if ok:
            made += 1
        else:
            failed[str(n)] = failed.get(str(n), 0) + 1
    have = [n for n in range(slots) if os.path.exists(picture_path(uid, n))]
    state["count"] = (have[-1] + 1) if have else 0
    state["done"] = bool(complete and all(
        os.path.exists(picture_path(uid, n)) or failed.get(str(n), 0) >= TRIES
        for n in range(slots)))
    if os.path.isdir(thumbs_dir(uid)):
        _write_state(uid, state)
    return made


def index(rec) -> dict:
    """What a player needs to show a picture for a time: picture n is at
    n * every seconds of player time, at `url` with {n} filled in. A picture
    that is not there yet answers 404, and the player shows the time alone."""
    state = _read_state(rec["uid"])
    run = state.get("run") or ""
    return {"ok": True, "every": EVERY, "width": WIDTH,
            "count": int(state.get("count") or 0),
            "done": bool(state.get("done")) and not _growing(rec),
            "run": run,
            "url": f"/api/tv/recordings/{rec['id']}/previews/{{n}}.jpg?r={run}"}


# ---------- the loop ----------

_worker: threading.Thread | None = None
_lock = threading.Lock()
_stopping = threading.Event()


def _rows():
    """Recordings a player can scrub, still coming in first. A live session
    of a smaller size (a Multiview tile) has no bar to scrub."""
    return db.query(
        "SELECT * FROM recordings WHERE "
        "((kind = 'live' AND live_height IS NULL AND state IN ('scheduled', 'recording')) "
        " OR (kind = 'recording' AND state IN ('recording', 'finished', 'moving', 'in_plex'))) "
        "ORDER BY state = 'recording' DESC, id DESC")


def _busy() -> bool:
    """The machine is working hard: the backlog of finished recordings waits."""
    try:
        return os.getloadavg()[0] > (os.cpu_count() or 1)
    except (OSError, AttributeError):
        return False


def _one_pass() -> None:
    try:
        rows = _rows()
        busy = _busy()
        for rec in rows:
            if _stopping.is_set():
                return
            growing = rec["state"] in ("scheduled", "recording")
            if not growing and (busy or _read_state(rec["uid"]).get("done")):
                continue
            make_some(rec, stop=_stopping.is_set)
    except Exception as e:      # one bad pass must not stop the next
        log.exception("thumbnail pass: %s", e)


def tick() -> None:
    """Called with the recorder's loop. Starts a pass unless one is running."""
    global _worker
    if not shutil.which(recorder.FFMPEG) and not os.path.isfile(recorder.FFMPEG):
        return
    with _lock:
        if _worker is not None and _worker.is_alive():
            return
        _stopping.clear()
        _worker = threading.Thread(target=_one_pass, daemon=True, name="thumbs")
        _worker.start()


def shutdown() -> None:
    """Stops the pass after the picture it is making."""
    _stopping.set()
    w = _worker
    if w is not None and w.is_alive() and w is not threading.current_thread():
        w.join(GRAB_TIMEOUT + 5)
