"""CouchElephant's own recorder: the tuner to disk, and a copy you can watch.

Two files for every recording, made by two separate workers on purpose.

The BROADCAST file is the stream exactly as the tuner sent it. Nothing decodes
it, so nothing can fall behind and nothing can corrupt it. This is the file
Plex is given.

The VIEWING copy is an HLS event playlist made from the broadcast file by
ffmpeg. An event playlist only grows and never drops a segment, which is what
lets a player start at the beginning of a recording that is still being made.
It is disposable: if ffmpeg dies, the broadcast file is whole and the copy is
made again from the first byte.
"""
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from urllib.parse import urlsplit

import httpx

from . import db, paths, recart, streamfeed, tsstart, tuner, tunerbox
from .guides import plex_set_up

log = logging.getLogger("couchelephant.recorder")

REC_DIR = str(paths.recordings_dir())
FFMPEG = paths.tool("ffmpeg")
# COUCHELEPHANT_CAPTURE_FFMPEG overrides the ffmpeg that reads a playlist's
# stream, for tests and packagers, like COUCHELEPHANT_FFMPEG does for FFMPEG.
VAAPI_DEVICE = "/dev/dri/renderD128"
SEGMENT_SECONDS = 4
# The shortest a live session nobody keeps alive is held, before its tuner is
# given back. The real hold is the pause limit, so a paused television whose
# app the system put to sleep comes back to its channel. A player that is
# closed says so and ends the session at once.
LIVE_IDLE_SECONDS = 60
# Safety net only: a session the player stops goes at once (stop_live, or a
# dropped start request). This catches a failed row nobody ever stops.
FAILED_LIVE_SECONDS = 12
# A live session whose capture has saved no media this long after the tune
# has failed to start. One that has media and is still filling a long buffer
# has not: it keeps its retries.
LIVE_START_FAIL_SECONDS = 60
# The longest a live session may hold a tuner without a recording behind it.
LIVE_MAX_SECONDS = 12 * 3600
# How many times the viewing copy is started again at once for one recording.
# While the recording is still being made, a copy that keeps failing is
# started again after that too, at most CONVERT_RETRY_MAX_SECONDS apart: the
# recording grows either way, and the copy is what people watch.
CONVERT_RETRIES = 3
CONVERT_RETRY_MAX_SECONDS = 60
# A copy that ran this long worked: a failure after it is new trouble (a
# source that came back changed), and gets the quick starts again.
CONVERT_GOOD_SECONDS = 120
# A copy that keeps stopping at the same place (no further than last time) is
# not helped by a fast retry: each start makes it again from the beginning.
# Its retries back off to this instead.
CONVERT_STUCK_MAX_SECONDS = 600

ACTIVE = ("scheduled", "recording")


# ---------- is the feature here at all ----------

def why_unavailable() -> str | None:
    """None when the recorder can run, or a sentence saying what is missing."""
    docker = paths._in_container()
    root = rec_root()
    if not os.path.isdir(root):
        if docker:
            return (f"There is no {root} folder. Mount one on the container to "
                    "let CouchElephant record.")
        return (f"There is no {root} folder. Create it, or restart "
                "CouchElephant so it can make it.")
    if not os.access(root, os.W_OK):
        if docker:
            return (f"CouchElephant cannot write to {root}. "
                    "Give the container write permission on that folder.")
        return (f"CouchElephant cannot write to {root}. "
                "Check permissions on that folder.")
    if not shutil.which(FFMPEG):
        return ("ffmpeg is not installed in this container. Update or rebuild the container." if docker
                else "ffmpeg was not found. Reinstall CouchElephant.")
    return None


def available() -> bool:
    return why_unavailable() is None


def default_choice() -> str:
    """Who makes a new recording when nobody says: 'plex' or 'couchelephant'.

    Our recorder is the default wherever it can run, unless the setting says
    Plex. It is never the answer on an install where it cannot run.
    """
    # With no Plex there is only us.
    if not plex_set_up():
        return "couchelephant"
    want = (db.get_setting("recorder_default") or "couchelephant").strip().lower()
    if want == "plex" or not available():
        return "plex"
    return "couchelephant"


# ---------- where things live ----------

def rec_root() -> str:
    """Where new recordings go: the folder chosen in Settings, else the
    install's own (REC_DIR: /recordings in Docker, a per-system folder native)."""
    return (db.get_setting("recordings_folder") or "").strip() or REC_DIR


def rec_roots() -> list[str]:
    """Every folder recordings may live in, the current one first. A folder
    used before a change stays here, so what was recorded there still plays."""
    out = [rec_root()]
    try:
        old = json.loads(db.get_setting("recordings_old_folders") or "[]")
    except ValueError:
        old = []
    for r in [*old, REC_DIR]:
        if isinstance(r, str) and r and r not in out:
            out.append(r)
    return out


def rec_dir(uid: str, roots: list[str] | None = None) -> str:
    """A recording's folder: where it already is, else under the current root.
    A list of thousands passes the roots it worked out once."""
    roots = roots or rec_roots()
    for r in roots:
        p = os.path.join(r, uid)
        if os.path.isdir(p):
            return p
    return os.path.join(roots[0], uid)


def broadcast_path(uid: str) -> str:
    return os.path.join(rec_dir(uid), "broadcast.ts")


def view_dir(uid: str) -> str:
    return os.path.join(rec_dir(uid), "view")


def playlist_path(uid: str) -> str:
    return os.path.join(view_dir(uid), "index.m3u8")


_view_cache: "OrderedDict[str, tuple[int, int, dict]]" = OrderedDict()
_VIEW_CACHE_MAX = 20000
_view_lock = threading.Lock()


def view_info(uid: str, roots: list[str] | None = None) -> dict:
    """What the viewing copy holds right now: seconds, and whether it is closed.

    A playlist is read line by line, which for thousands of recordings is the
    slow part of a list. It is remembered against the file's own size and
    modified time, so an unchanged one costs a single stat.
    """
    return read_view(uid, roots)[0]


def read_view(uid: str, roots: list[str] | None = None) -> tuple[dict, str]:
    """view_info, and the playlist's stamp (modified time and size, or ""
    when there is none) so a stored copy can be checked later."""
    # One stat per folder it may live in, the first that has the playlist.
    st = path = None
    for root in roots or rec_roots():
        path = os.path.join(root, uid, "view", "index.m3u8")
        try:
            st = os.stat(path)
            break
        except OSError:
            continue
    if st is None:
        return {"seconds": 0.0, "complete": False, "segments": 0}, ""
    stamp = (st.st_mtime_ns, st.st_size)
    mark = f"{stamp[0]}:{stamp[1]}"
    with _view_lock:
        hit = _view_cache.get(path)
        if hit and hit[:2] == stamp:
            _view_cache.move_to_end(path)
            return dict(hit[2]), mark
    seconds, complete, segments = 0.0, False, 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#EXTINF:"):
                    try:
                        seconds += float(line[8:].split(",")[0])
                        segments += 1
                    except ValueError:
                        pass
                elif line.startswith("#EXT-X-ENDLIST"):
                    complete = True
    except OSError:
        return {"seconds": 0.0, "complete": False, "segments": 0}, ""
    out = {"seconds": seconds, "complete": complete, "segments": segments}
    with _view_lock:
        _view_cache[path] = (*stamp, out)
        while len(_view_cache) > _VIEW_CACHE_MAX:
            _view_cache.popitem(last=False)
    return dict(out), mark


# ---------- the viewing copy's summary, kept on the row ----------
#
# A list of thousands must not open thousands of playlists. Once nothing of
# ours is writing a recording's viewing copy, it does not change, so what
# view_info says about it is kept on the row (view_seconds, view_complete,
# view_segments, and view_stamp to check it against the file later), with
# the on-demand length (od_seconds) a recording handed to Plex plays for.
#
# Whatever rebuilds or removes a viewing copy calls view_changed (or
# forget_view while a converter is writing it). A summary read before such a
# change is never written over it: each change bumps the recording's number
# in _view_gen, and a save checks the number it started with.

# States where nothing of ours writes the viewing copy (unless a job is busy).
SETTLED_STATES = ("finished", "moving", "in_plex")
_view_gen: dict[str, int] = {}
# Recordings whose kept summary could not be cleared (a locked database): it
# is not believed until a fresh one is saved, so the list reads the file.
_view_stale: set[str] = set()
# Its own lock, held only for a quick write: tick holds _lock through slow
# work (a capture's drain, a tuner's answer), and a list must not wait on it.
_summary_lock = threading.Lock()


def view_gen(uid: str) -> int:
    return _view_gen.get(uid, 0)


def od_seconds(uid: str, roots: list[str] | None = None) -> float | None:
    """The on-demand length ondemand.duration wrote, or None."""
    try:
        with open(os.path.join(rec_dir(uid, roots), "od", "duration")) as f:
            return float(f.read())
    except (OSError, ValueError):
        return None


def stored_view(rec) -> dict | None:
    """The kept summary of a settled recording's viewing copy, or None when
    it must be read from the file (none kept, still recording, or busy)."""
    try:
        segments = rec["view_segments"]
    except (IndexError, KeyError):      # a row read without the column
        return None
    if (segments is None or rec["state"] not in SETTLED_STATES or rec["id"] in _jobs
            or rec["uid"] in _view_stale):
        return None
    return {"seconds": float(rec["view_seconds"] or 0.0),
            "complete": bool(rec["view_complete"]), "segments": segments}


def forget_view(uid: str) -> None:
    """The viewing copy is about to change: drop its kept summary, and refuse
    any save of one read before now."""
    forget_wall_times(uid)
    with _summary_lock:
        _view_gen[uid] = _view_gen.get(uid, 0) + 1
        # Not believed until the clear is written: if it fails, it stays so.
        _view_stale.add(uid)
        with db.tx() as c:
            c.execute("UPDATE recordings SET view_seconds = NULL, view_complete = NULL, "
                      "view_segments = NULL, view_stamp = NULL, od_seconds = NULL "
                      "WHERE uid = ?", (uid,))
        _view_stale.discard(uid)


def od_seconds_changed(uid: str, seconds: float) -> None:
    """ondemand.duration just wrote the on-demand length: keep it too."""
    with _summary_lock:
        _view_gen[uid] = _view_gen.get(uid, 0) + 1
        with db.tx() as c:
            c.execute("UPDATE recordings SET od_seconds = ? WHERE uid = ?", (seconds, uid))


def read_summary(uid: str, roots: list[str] | None = None) -> tuple:
    """(gen, view_info, stamp, od_seconds), read now, for save_views."""
    gen = view_gen(uid)
    info, stamp = read_view(uid, roots)
    return gen, info, stamp, od_seconds(uid, roots)


def save_views(items) -> int:
    """Keep summaries read earlier. `items` is (rec_id, uid, gen, info, stamp,
    od_seconds) with gen from view_gen() taken before the read. One that
    changed since, or whose recording is busy or not settled, is skipped.
    Returns how many were kept."""
    kept = 0
    with _summary_lock:
        rows = []
        for rec_id, uid, gen, info, stamp, od in items:
            if _view_gen.get(uid, 0) != gen or rec_id in _jobs:
                continue
            rows.append((info["seconds"], 1 if info["complete"] else 0,
                         int(info["segments"]), stamp, od, rec_id, uid))
        if rows:
            with db.tx() as c:
                for *r, uid in rows:
                    n = c.execute(
                        "UPDATE recordings SET view_seconds = ?, view_complete = ?, "
                        "view_segments = ?, view_stamp = ?, od_seconds = ? WHERE id = ? "
                        "AND state IN ('finished', 'moving', 'in_plex')", r).rowcount
                    kept += n
                    if n:
                        _view_stale.discard(uid)   # a fresh one is on the row now
    return kept


def _quietly(write, uid: str) -> None:
    """A summary write from the recorder's own path (a converter starting, a
    job ending). It runs under _lock, so it waits on a busy database at most
    2 s, and a failure is logged, never raised: the list then reads the file,
    and a recording is never held up or failed for it."""
    conn = db.connect()
    try:
        conn.execute("PRAGMA busy_timeout = 2000")
        write(uid)
    except Exception:  # noqa: BLE001
        log.exception("could not keep the viewing copy summary of %s", uid)
    finally:
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
        except Exception:  # noqa: BLE001
            pass


def view_changed(uid: str) -> None:
    """A viewing copy was just rebuilt or removed: keep what it holds now."""
    forget_view(uid)
    row = db.one("SELECT id FROM recordings WHERE uid = ?", (uid,))
    if row:
        save_views([(row["id"], uid, *read_summary(uid))])


def fill_views(batch: int = 200, pause: float = 0.02) -> int:
    """Keep a summary for every settled recording that has none, and check
    the kept ones against their files (one stat each), so a copy changed by
    something that did not say so is put right. Runs once in the background
    at startup. Returns how many were (re)read."""
    roots = rec_roots()
    last_id, done = 0, 0
    while True:
        rows = db.query(
            "SELECT id, uid, view_segments, view_stamp FROM recordings "
            "WHERE kind = 'recording' AND state IN ('finished', 'moving', 'in_plex') "
            "AND id > ? ORDER BY id LIMIT ?", (last_id, batch))
        if not rows:
            break
        last_id = rows[-1]["id"]
        items = []
        for r in rows:
            if not r["uid"]:
                continue
            if r["view_segments"] is not None and r["view_stamp"] == _view_stamp(r["uid"], roots):
                continue
            items.append((r["id"], r["uid"], *read_summary(r["uid"], roots)))
        if items:
            done += save_views(items)
        if pause:
            time.sleep(pause)
    return done


def _view_stamp(uid: str, roots: list[str]) -> str:
    for root in roots:
        try:
            st = os.stat(os.path.join(root, uid, "view", "index.m3u8"))
        except OSError:
            continue
        return f"{st.st_mtime_ns}:{st.st_size}"
    return ""


_filler: threading.Thread | None = None


def start_view_fill() -> None:
    """fill_views in its own thread, so startup and requests never wait."""
    global _filler
    if _filler and _filler.is_alive():
        return

    def run():
        try:
            n = fill_views()
            if n:
                log.info("kept the viewing copy summary of %d recordings", n)
            from . import ondemand
            ondemand.check_all_sources()
        except Exception:
            log.exception("could not keep the viewing copy summaries")

    _filler = threading.Thread(target=run, daemon=True, name="ce-view-fill")
    _filler.start()


# A stall shorter than this between two segments is jitter, not a hole.
WALL_SLACK_SECONDS = 2.5


_wall_times: dict[str, tuple[str, dict[str, float]]] = {}
_wall_lock = threading.Lock()


def forget_wall_times(uid: str) -> None:
    """The copy was deleted or replaced: its segment times go, so a dead
    copy does not hold one of the 64 places."""
    with _wall_lock:
        _wall_times.pop(uid, None)


def copy_wall_map(uid: str) -> list[dict]:
    """Where the viewing copy's pictures were on the wall clock, from the
    copy itself: each segment's own write time. The copy can start from the
    broadcast's end after a restart, and ffmpeg closes a long hole in the
    input up, so neither the session's start time nor its noted gaps say
    where player time lies. Walking back from the newest segment keeps a
    catch-up burst (written fast, shot long ago) contiguous, and a real
    stall shows as a break. One entry per unbroken run, oldest first:
    {"player": [start, end], "wall": [start, end]}, seconds and epoch."""
    segs: list[tuple[str, float]] = []
    try:
        with open(playlist_path(uid), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        # No copy any more (some paths delete the folder without saying so).
        forget_wall_times(uid)
        return []
    dur = None
    for line in lines:
        if line.startswith("#EXTINF:"):
            try:
                dur = float(line[8:].split(",")[0])
            except ValueError:
                dur = None
        elif line and not line.startswith("#") and dur is not None:
            segs.append((line.split("?")[0], dur))
            dur = None
    if not segs:
        return []
    marks, t = [], 0.0
    for _name, d in segs:
        marks.append((t, t + d))
        t += d
    # A segment's write time never changes, so each is read once per start of
    # the copy (its "run" token changes when the converter wipes the folder).
    try:
        with open(os.path.join(view_dir(uid), "run"), encoding="utf-8") as f:
            token = f.read().strip()
    except OSError:
        token = ""
    with _wall_lock:
        known = _wall_times.get(uid)
        if known is None or known[0] != token:
            known = _wall_times[uid] = (token, {})
            while len(_wall_times) > 64:
                _wall_times.pop(next(iter(_wall_times)))
        times = known[1]
    ends: list[float | None] = []
    for name, _d in segs:
        base = os.path.basename(name)
        got = times.get(base)
        if got is None:
            try:
                got = times[base] = os.path.getmtime(os.path.join(view_dir(uid), base))
            except OSError:
                pass
        ends.append(got)
    # Wall span of each segment, newest first.
    spans: list[tuple[float, float]] = [(0.0, 0.0)] * len(segs)
    nxt = None
    for i in range(len(segs) - 1, -1, -1):
        d = segs[i][1]
        end = ends[i]
        if nxt is not None and (end is None or end > nxt):
            end = nxt
        if end is None:
            end = time.time()
        spans[i] = (end - d, end)
        nxt = end - d
    runs: list[dict] = []
    for i, (w0, w1) in enumerate(spans):
        p0, p1 = marks[i]
        if runs and w0 - runs[-1]["wall"][1] <= WALL_SLACK_SECONDS:
            # Contiguous: the run carries on in player time, and its wall
            # end follows the newest segment.
            runs[-1]["player"][1] = p1
            runs[-1]["wall"][1] = max(runs[-1]["wall"][1], w1)
        else:
            runs.append({"player": [p0, p1], "wall": [w0, w1]})
    return runs


def live_buffer_seconds(rec) -> int:
    """How many seconds of live buffer this session's source wants."""
    if not rec or rec["kind"] != "live":
        return 0
    keys = rec.keys()
    box_id = None
    job = _jobs.get(rec["id"])
    if job:
        cap = job.source.capture if job.source else job.capture
        if cap and cap.box_id is not None:
            box_id = cap.box_id
    if box_id is None and "tuner_box" in keys:
        tb = rec["tuner_box"]
        if tb is not None and str(tb).strip().isdigit():
            box_id = int(str(tb).strip())
    vcn = (rec["channel_vcn"] if "channel_vcn" in keys else "") or ""
    return tunerbox.live_buffer_for(box_id, str(vcn))


def live_start_wait() -> float | None:
    """Seconds after which live TV starts without a full buffer, or None when
    it waits for the buffer however long that takes (the early start is off)."""
    if db.get_setting("live_start_early") == "0":
        return None
    try:
        return float(max(1, min(120, int(db.get_setting("live_start_max_wait") or 10))))
    except ValueError:
        return 10.0


def live_ready(rec, view: dict, now: float | None = None) -> bool:
    """True when the viewing copy holds the whole live buffer, or, with the
    early start on, once the longest wait has passed. With it off there is no
    time limit; a capture that fails or ends is reported by the session's own
    state, and a closed copy is ready at once."""
    if view["segments"] <= 0:
        return False
    if view["complete"] or not rec or rec["kind"] != "live":
        return True
    buf = live_buffer_seconds(rec)
    if buf <= 0 or view["seconds"] >= buf:
        return True
    wait = live_start_wait()
    if wait is None:
        return False
    if now is None:
        now = time.time()
    keys = rec.keys()
    started = (rec["started_at"] if "started_at" in keys else None) or (
        rec["created_at"] if "created_at" in keys else None)
    if not started:
        return False
    return (now - float(started)) >= wait


# ---------- the encoder ----------

_vaapi = None

# What the hardware encoder is asked for. Constant quality, not a bitrate: the
# free Intel driver that Debian ships offers no other mode, and answers
# "Invalid argument" to a bitrate target. Found on a live install, where the
# probe below passed and every real conversion failed, because the probe did
# not ask for what the conversion asked for. Both now use these same lines.
VAAPI_FILTER = "format=nv12,hwupload,deinterlace_vaapi=rate=field:auto=1"
# A progressive channel (720p) skips the deinterlacer. At field rate it made
# two pictures from every progressive one too, despite auto=1: 720p60 came out
# at 120 a second, with every caption twice (found on a live 720p channel).
VAAPI_UPLOAD = "format=nv12,hwupload"
VAAPI_ENCODE = ["-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", "24"]
# Field rate makes two pictures from every interlaced one, and both carry that
# picture's captions, so every letter came out twice ("GOGOINING"). The second
# picture of each pair has its captions taken off. Only for an interlaced
# channel: a progressive one stays one picture each, and this would throw away
# half of its real captions.
VAAPI_CAPTIONS_ONCE = (
    "[0:v]" + VAAPI_FILTER + ",split[x][y];"
    "[x]select=not(mod(n\\,2))[first];"
    "[y]select=mod(n\\,2),sidedata=mode=delete:type=A53_CC[second];"
    "[first][second]interleave[v]")
FFPROBE = paths.tool("ffprobe")
# How much of the broadcast to have before asking whether it is interlaced.
PROBE_BYTES = 1024 * 1024
PROBE_WAIT_SECONDS = 5


def _vaapi_works() -> bool:
    """One second of test picture through the hardware encoder. Asked once."""
    global _vaapi
    if _vaapi is None:
        _vaapi = False
        if os.path.exists(VAAPI_DEVICE):
            try:
                r = subprocess.run(
                    [FFMPEG, "-hide_banner", "-loglevel", "error",
                     "-vaapi_device", VAAPI_DEVICE,
                     "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=1",
                     "-filter_complex", VAAPI_CAPTIONS_ONCE, "-map", "[v]",
                     *VAAPI_ENCODE, "-f", "null", "-"],
                    capture_output=True, timeout=30)
                _vaapi = r.returncode == 0
                if not _vaapi and hasattr(os, "geteuid") and os.geteuid() != 0:
                    log.warning(
                        "The GPU encoder did not start while running as user %s. "
                        "That user may not be allowed to use /dev/dri; recordings "
                        "are converted in software instead.", os.geteuid())
            except (OSError, subprocess.SubprocessError):
                _vaapi = False
    return _vaapi


def encoder() -> str:
    """'vaapi' or 'software', from the setting and what this machine can do."""
    want = (db.get_setting("recorder_encoder") or "auto").lower()
    if want == "software":
        return "software"
    return "vaapi" if _vaapi_works() else "software"


def _parse_fps(text: str) -> float:
    text = (text or "").strip(" ,")
    if not text:
        return 0.0
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            d = float(den)
            return float(num) / d if d > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def _parse_streams(said: str) -> tuple[dict, dict, bool]:
    """Parse ffprobe -of default output into (first_video, first_audio, has_interlaced_frame)."""
    interlaced_frame = False
    video: dict = {}
    audio: dict = {}
    if "[STREAM]" in said:
        cur: dict | None = None
        for raw in said.splitlines():
            line = raw.strip()
            if line == "[STREAM]":
                cur = {}
            elif line == "[/STREAM]":
                if cur is not None:
                    ct = cur.get("codec_type", "")
                    if ct == "video" and not video:
                        video = cur
                    elif ct == "audio" and not audio:
                        audio = cur
                    elif not ct and not video and ("height" in cur or "field_order" in cur):
                        video = cur
                cur = None
            elif "=" in line:
                k, _, v = line.partition("=")
                v = v.strip(" ,")
                if k == "interlaced_frame" and v == "1":
                    interlaced_frame = True
                elif cur is not None:
                    cur[k] = v
        return video, audio, interlaced_frame
    for token in said.split():
        if "=" not in token:
            continue
        k, _, v = token.partition("=")
        v = v.strip(" ,")
        if k == "interlaced_frame" and v == "1":
            interlaced_frame = True
        elif k not in video:
            video[k] = v
    return video, audio, interlaced_frame


def probe_stream(path: str) -> dict:
    """One ffprobe pass over the first frames for video and audio layout."""
    empty = {
        "interlaced": False,
        "interlaced_frame": False,
        "video_codec": "",
        "pix_fmt": "",
        "field_order": "",
        "height": 0,
        "r_frame_rate": "",
        "audio_codec": "",
        "audio_channels": 0,
    }
    try:
        r = subprocess.run(
            [FFPROBE, "-v", "error", "-read_intervals", "%+#180",
             "-show_entries",
             "stream=codec_type,codec_name,field_order,height,pix_fmt,r_frame_rate,channels:frame=interlaced_frame",
             "-of", "default", path],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return empty
    video, audio, has_laced_frame = _parse_streams(r.stdout)
    try:
        height = int(video.get("height") or 0)
    except ValueError:
        height = 0
    try:
        channels = int(audio.get("channels") or 0)
    except ValueError:
        channels = 0
    return {
        "interlaced": probe_says_interlaced(r.stdout),
        "interlaced_frame": has_laced_frame,
        "video_codec": video.get("codec_name", ""),
        "pix_fmt": video.get("pix_fmt", ""),
        "field_order": video.get("field_order", ""),
        "height": height,
        "r_frame_rate": video.get("r_frame_rate", ""),
        "audio_codec": audio.get("codec_name", ""),
        "audio_channels": channels,
    }


def interlaced(path: str) -> bool:
    """Is this broadcast interlaced, asked of its first megabyte."""
    return probe_stream(path)["interlaced"]


def probe_says_interlaced(said: str) -> bool:
    """ffprobe's lines: field_order=tt, height=1080, interlaced_frame=1 and so on."""
    video, _, has_laced_frame = _parse_streams(said)
    if has_laced_frame:
        return True
    fo = video.get("field_order", "")
    if fo and field_order_interlaced(fo):
        return True
    codec = video.get("codec_name", "")
    if codec and codec != "mpeg2video":
        if fo == "progressive":
            return False
        if _parse_fps(video.get("r_frame_rate", "")) >= 48.0:
            return False
    return video.get("height", "") in ("1080", "1088", "576", "480")


def field_order_interlaced(said: str) -> bool:
    """ffprobe's answer, which can repeat itself and carry stray commas."""
    first = next((w.strip(" ,") for w in said.splitlines() if w.strip(" ,")), "")
    return first in ("tt", "bb", "tb", "bt")


# The broadcast's own sound is kept, untouched, as the first track when it is
# one of these, with the stereo AAC every player can play as the second.
# Apple's player and Safari take the first (5.1 on a receiver); browsers that
# cannot play AC-3 (Chrome, Firefox) skip to the stereo one. Not E-AC-3: the
# web player's hls.js stops looking at the tracks when it meets one, and never
# finds the stereo track after it, so the picture plays with no sound.
SURROUND = ("ac3",)
# The first look at the sound: small, so a low-rate subchannel does not hold
# up a channel change. The list of tracks comes round at most every 0.4 s, so
# when that much is not enough it is asked again while the broadcast grows,
# for AUDIO_PROBE_SECONDS at most.
AUDIO_PROBE_BYTES = 64 * 1024
AUDIO_PROBE_SECONDS = 1.0


def audio_codec(path: str) -> str:
    """The codec of the first sound track, or "" when ffprobe cannot say."""
    try:
        r = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    words = r.stdout.split()
    return words[0].strip() if words else ""


def keeps_surround(path: str) -> bool:
    return audio_codec(path) in SURROUND


TS_ROOM = 1.0
# ffmpeg's words when its look at the stream ended before it knew a stream.
_SHORT_LOOK = re.compile(r"sample rate not set|incorrect codec parameters"
                         r"|Could not find codec parameters"
                         r"|unspecified (sample rate|pixel format|size)", re.I)
# A channel change: the first segments are this many, a second each.
QUICK_SEGMENTS = 4
# How much of a stream that starts on a sequence header ffmpeg reads to learn
# its shape: at most this long (microseconds), and at least this many bytes,
# more when the first sound frame is further in. ffmpeg stops as soon as it
# knows every stream, so these are limits, not waits. Shorter ones failed on
# real stations ("sample rate not set").
QUICK_ANALYZE_US = 1_000_000
QUICK_PROBE_BYTES = 1_000_000
# How long, and how far, the converter looks for the start of a sequence
# before it feeds the broadcast from its first byte, as it used to.
START_WAIT_SECONDS = 3
START_SCAN_BYTES = 8 * 1024 * 1024


def head_interlaced(head) -> bool | None:
    """Interlaced or not, from the sequence header (the rule interlaced()
    applies to ffprobe's answer), or None when it does not say."""
    if not head or head.video != "mpeg2" or not head.height:
        return None
    if head.height in (1080, 1088, 576, 480):
        return True
    if head.height == 720:
        return False
    if head.progressive is not None:
        return not head.progressive
    return None


def convert_args(enc: str, out_dir: str, interlaced: bool = False, *,
                 src: str | None = None, start_seg: int = 0, v0: float = 0.0,
                 playlist: str = "ff.m3u8", surround: bool = False,
                 quick_probe: int = 0, height: int | None = None,
                 remux: bool = False, audio_copy: bool = False) -> list[str]:
    """The ffmpeg command that turns a broadcast on stdin into the viewing copy.

    `height` scales a live copy down to that many lines (a small tile in a
    multiview); None is the broadcast's own size.

    A keyframe is forced every segment length, by time and not by frame count,
    so a 30 and a 60 frame channel both cut into segments of the same length.
    The broadcast's captions ride inside the video and come through the
    encoder, so a player can turn them on.
    """
    if remux and not src and not height:
        args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-fflags", "+genpts+discardcorrupt"]
        if quick_probe:
            args += ["-analyzeduration", str(QUICK_ANALYZE_US),
                     "-probesize", str(quick_probe)]
        args += ["-i", "pipe:0"]
        audio = ["-map", "0:a:0?"] * (2 if surround else 1)
        if surround:
            sound = ["-c:a:0", "copy", "-c:a:1", "aac", "-ac:a:1", "2", "-b:a:1", "160k"]
        elif audio_copy:
            sound = ["-c:a", "copy"]
        else:
            sound = ["-c:a", "aac", "-ac", "2", "-b:a", "160k"]
        args += ["-map", "0:v:0", *audio, "-c:v", "copy", *sound,
                 "-f", "hls", "-hls_time", str(SEGMENT_SECONDS),
                 "-hls_playlist_type", "event",
                 "-hls_flags", "independent_segments+program_date_time",
                 "-hls_segment_filename", os.path.join(out_dir, "seg%05d.ts"),
                 os.path.join(out_dir, "index.m3u8")]
        return args
    if src:
        keyframes = f"expr:gte(t,n_forced*{SEGMENT_SECONDS})"
    else:
        # Live and recording copies open with QUICK_SEGMENTS one-second
        # segments, so a player has a whole segment a second after the first
        # picture, then go on at SEGMENT_SECONDS. (On demand keeps its fixed
        # grid: its segment numbers are times.)
        keyframes = (f"expr:gte(t,if(lt(n_forced,{QUICK_SEGMENTS}),n_forced,"
                     f"(n_forced-{QUICK_SEGMENTS - 1})*{SEGMENT_SECONDS}))")
    args = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
    if enc == "vaapi":
        args += ["-vaapi_device", VAAPI_DEVICE]
    args += ["-fflags", "+genpts+discardcorrupt"]
    if src:
        # On demand (see ondemand.py): a file, from the start of one segment.
        if start_seg:
            # Counted from the first PICTURE (v0 after the start of the file,
            # which is where a run from the start counts from), so every run
            # cuts at the same pictures.
            args += ["-ss", f"{start_seg * SEGMENT_SECONDS + v0:.6f}"]
        args += ["-i", src]
    else:
        if quick_probe:
            # The stream starts on a sequence header with its table of
            # contents in front (tsstart), and quick_probe bytes reach past
            # the first sound frame, so every stream's shape is known in that
            # much. Left at its default ffmpeg can read five seconds of
            # broadcast before it encodes a picture.
            args += ["-analyzeduration", str(QUICK_ANALYZE_US),
                     "-probesize", str(quick_probe)]
        args += ["-i", "pipe:0"]
    # The broadcast's own timing, picture for picture, on every path. Left to
    # itself the HLS output runs at a constant rate: it filled a gap in the
    # broadcast with copies, each repeating its captions, and after the split
    # below it fell back to 25 a second and dropped pictures.
    timing = ["-fps_mode:v", "passthrough"]
    # Optional, because a data or slideshow subchannel can have no sound.
    # With surround the same track is taken twice: once copied, once made
    # into stereo (see SURROUND).
    audio = ["-map", "0:a:0?"] * (2 if surround else 1)
    if surround:
        sound = ["-c:a:0", "copy", "-c:a:1", "aac", "-ac:a:1", "2", "-b:a:1", "160k"]
        if src and start_seg:
            # A copy keeps the frames between the place ffmpeg seeked to and
            # the asked-for time, which repeat the end of the segment before
            # (made by another run): sound that goes back in time where the
            # two meet. Dropped, so the join is at most a frame of silence.
            sound += ["-copypriorss:a:0", "0"]
    else:
        sound = ["-c:a", "aac", "-ac", "2", "-b:a", "160k"]
    if enc == "vaapi" and interlaced:
        # Decoded on the CPU, which MPEG-2 barely notices, and encoded on the
        # GPU. Field rate, so 1080i sport keeps all 60 pictures a second.
        if height:
            # Scaled on the chip, after the fields are split.
            args += ["-filter_complex",
                     VAAPI_CAPTIONS_ONCE + f";[v]scale_vaapi=w=-2:h={height}[o]",
                     "-map", "[o]", *audio, *timing, *VAAPI_ENCODE]
        else:
            args += ["-filter_complex", VAAPI_CAPTIONS_ONCE,
                     "-map", "[v]", *audio, *timing, *VAAPI_ENCODE]
    elif enc == "vaapi":
        upload = VAAPI_UPLOAD + (f",scale_vaapi=w=-2:h={height}" if height else "")
        args += ["-map", "0:v:0", *audio, *timing, "-vf", upload, *VAAPI_ENCODE]
    else:
        args += ["-map", "0:v:0", *audio, *timing]
        # Frame rate, not field rate: 1080p60 in software is more than a small
        # machine can make as fast as it arrives. A smaller copy is never
        # scaled up.
        args += ["-vf", "bwdif=mode=send_frame:deint=interlaced"
                 + (f",scale=-2:'min(ih,{height})'" if height else ""),
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                 "-maxrate", "8M", "-bufsize", "16M", "-pix_fmt", "yuv420p"]
    if not src:
        # Only the forced keyframes (above) may start a segment: the encoders'
        # own (VAAPI every 120 pictures, x264 at every scene cut) would cut
        # the whole copy into short segments, since -hls_init_time never
        # gives way to -hls_time in an event playlist.
        args += ["-g", "999999"]
        if enc != "vaapi":
            args += ["-sc_threshold", "0"]
    if src:
        # Picture times at the same fine grid in every run: left alone the
        # encoder's clock is the frame rate's, and a 29.97 picture rounds
        # differently depending on where the run began.
        args += ["-enc_time_base:v", "1/90000"]
    args += ["-force_key_frames", keyframes, *sound]
    if src:
        # Segment numbers and timestamps line up with the playlist that lists
        # every segment. A segment shows up only once it is whole.
        # A second of room before the first picture: its encoder starts with
        # negative decode times, and a muxer that has to move them up moves
        # a run from the start (and only that one) by a few frames.
        # (v0 again: the same picture gets the same time in every run.)
        args += ["-output_ts_offset", f"{(start_seg * SEGMENT_SECONDS + v0 if start_seg else 0) + TS_ROOM:.6f}",
                 "-f", "hls", "-hls_time", str(SEGMENT_SECONDS),
                 "-hls_list_size", "3", "-start_number", str(start_seg),
                 "-hls_flags", "independent_segments+temp_file",
                 "-hls_segment_filename", os.path.join(out_dir, "seg%05d.ts"),
                 os.path.join(out_dir, playlist)]
        return args
    args += ["-f", "hls", "-hls_time", str(SEGMENT_SECONDS), "-hls_init_time", "1",
             "-hls_playlist_type", "event",
             "-hls_flags", "independent_segments+program_date_time",
             "-hls_segment_filename", os.path.join(out_dir, "seg%05d.ts"),
             os.path.join(out_dir, "index.m3u8")]
    return args


# ---------- the two workers ----------

# How long a stream may send nothing before the box is given up on, and the
# shortest hole in a recording that is worth writing down.
NO_DATA_SECONDS = 15
# A playlist goes through more hands (a provider, often a proxy like
# Dispatcharr that fills its own buffer first), so it gets longer: up to 45 s
# for the first data after a (re)connect, 25 s of quiet once it flows. Hanging
# up sooner only makes the proxy start over.
PLAYLIST_FIRST_DATA_SECONDS = 45
PLAYLIST_QUIET_SECONDS = 25
# A live start on a playlist gets two whole first-data waits, and the pause
# between them, before it is called failed. One minute ended a start whose
# proxy came back at about a minute, right after our hang-up made it start
# over. An antenna box keeps LIVE_START_FAIL_SECONDS.
LIVE_START_FAIL_PLAYLIST_SECONDS = 2 * PLAYLIST_FIRST_DATA_SECONDS + 30
# Quiet this long and the players say the source stopped sending.
SOURCE_WAIT_SECONDS = 6
GAP_MIN_SECONDS = 2


def _why(e: Exception) -> str:
    """What went wrong with a stream, without the address: an httpx error's
    own text carries the whole URL, and a playlist's URL is a secret."""
    if isinstance(e, httpx.HTTPStatusError):
        return f"the server answered {e.response.status_code}"
    if isinstance(e, httpx.TimeoutException):
        return "it timed out"
    if isinstance(e, httpx.TransportError):
        return "the connection failed"
    return type(e).__name__


def _capture_ffmpeg() -> str:
    """The ffmpeg that reads a playlist's stream (a test points it at another)."""
    return os.environ.get("COUCHELEPHANT_CAPTURE_FFMPEG") or FFMPEG


_SCHEME_LIKE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*:")


def _capture_argv(url: str, aac: bool) -> list[str]:
    """ffmpeg reading one stream into MPEG-TS on stdout. An http(s) stream is
    read by us and arrives on stdin, so no address or login is on the command
    line (others on the machine can read it). Anything else is opened by
    ffmpeg, and then the address holds no login (see _carries_login)."""
    # "info" because its "Input #0" line is how we know the stream opened; the
    # rest of what ffmpeg says is read and thrown away.
    args = [_capture_ffmpeg(), "-hide_banner", "-loglevel", "info", "-nostats", "-nostdin"]
    if _is_web(url):
        args += ["-protocol_whitelist", "pipe", "-i", "pipe:0"]
    else:
        # Only network protocols, and "file" for a plain path in a file on disk.
        allowed = "tcp,tls,crypto,rtmp,rtmps,rtsp,udp,rtp"
        if not _SCHEME_LIKE.match(url.strip()):
            allowed += ",file"
        args += ["-protocol_whitelist", allowed, "-i", url]
    args += ["-c:v", "copy", "-c:a", "aac"] if aac else ["-c", "copy"]
    return args + ["-f", "mpegts", "pipe:1"]


def _is_web(url: str) -> bool:
    return url.strip().lower().startswith(("http://", "https://"))


def _carries_login(url: str) -> bool:
    """A user:pass@ part or a query: either can hold a login, and ffmpeg
    would show it on its command line."""
    try:
        p = urlsplit(url.strip())
        return bool(p.username or p.password or p.query)
    except ValueError:
        return True


def _playlist_words(box) -> tuple[str, str, dict, str]:
    """(name, user agent, extra headers, location) of a playlist's box."""
    row = db.one("SELECT name, user_agent, headers, location FROM playlists WHERE id = ?",
                 (tunerbox._playlist_id(box),))
    if not row:
        return "playlist", "CouchElephant", {}, ""
    try:
        extra = json.loads(row["headers"] or "{}")
    except ValueError:
        extra = {}
    # A header value with a line break could smuggle in another header.
    clean = {re.sub(r"[\r\n]", "", str(k)): re.sub(r"[\r\n]", "", str(v))
             for k, v in (extra if isinstance(extra, dict) else {}).items()}
    return row["name"], row["user_agent"] or "CouchElephant", clean, row["location"] or ""


def _busy_words(vcn: str) -> str:
    """Why nothing is free: our own stream limit when only playlists carry it."""
    try:
        ids = tuner.carrying(vcn)
        boxes = [b for b in tunerbox.rows() if b["id"] in ids]
    except Exception:
        return "Every tuner is in use."
    if boxes and all(tunerbox.is_m3u(b) for b in boxes):
        return "Every stream of this playlist is in use."
    return "Every tuner is in use."


class _Proc:
    """An ffmpeg that can be closed from another thread, like a response."""

    def __init__(self, proc):
        self.proc = proc

    def close(self):
        try:
            self.proc.kill()
        except OSError:
            pass


class _MultiCloser:
    def __init__(self, *items):
        self._items = items

    def close(self):
        for item in self._items:
            if item is not None:
                try:
                    item.close()
                except Exception:
                    pass


class Capture(threading.Thread):
    """The tuner's stream, appended to a file, untouched.

    It is given a picker, not an address: the boxes that carry the channel,
    best first. When a box refuses, drops or goes quiet it moves to the next
    box and keeps appending to the same file.
    """

    def __init__(self, picker, path: str, job_id: int):
        super().__init__(daemon=True)
        self.picker, self.path, self.job_id = picker, path, job_id
        self.bytes = 0
        self.error: str | None = None
        self.connected_at: int | None = None
        self.box_id: int | None = None
        # Holes already written down, from before a restart of the app.
        rec = get(job_id)
        try:
            self.gaps: list[dict] = json.loads((rec["gaps"] if rec else None) or "[]")
        except ValueError:
            self.gaps = []
        self._first = None          # when the first byte came
        if rec and rec["started_at"]:
            # After a restart, new holes are still counted from the start.
            self._first = time.monotonic() - max(0, time.time() - rec["started_at"])
        self._last = None           # when the latest byte came
        try:
            if self._first is not None and os.path.getsize(path) > 0:
                # A restart: the file's last write is the last byte we got,
                # so the time since is a hole too.
                self._last = time.monotonic() - max(0, time.time() - os.path.getmtime(path))
        except OSError:
            pass
        self._fresh = False         # a new connection, no byte read from it yet
        self._kind: tuple[bool, ...] = ()   # (is a playlist,) once bytes flowed
        self._delay = 3             # seconds to wait after a failed playlist round
        self._slow = False          # the last failure was a playlist's
        self._aac: set[int] = set() # playlists whose stream needed its sound re-encoded
        self.on_playlist = False    # the box tried last is a playlist
        self._halt = threading.Event()
        self._resp = None
        self._write_lock = threading.Lock()
        self._out = None
        self._out_path: str | None = None
        self.hops: list[tuple[str, int]] = [(path, 0)]

    def _write_bytes(self, data: bytes) -> None:
        """Append bytes to the current broadcast path, reopening if handed off."""
        with self._write_lock:
            path = self.path
            if self._out is None or self._out_path != path:
                if self._out is not None:
                    self._out.close()
                os.makedirs(os.path.dirname(path), exist_ok=True)
                self._out = open(path, "ab", buffering=0)
                self._out_path = path
            self._out.write(data)

    def _close_out(self) -> None:
        with self._write_lock:
            if self._out is not None:
                try:
                    self._out.close()
                except OSError:
                    pass
                self._out = None
                self._out_path = None

    def handoff(self, new_job_id: int, new_path: str) -> None:
        """Move this running capture to another job and broadcast file."""
        with self._write_lock:
            old_job_id = self.job_id
            if self._out is not None:
                self._out.close()
                self._out = None
                self._out_path = None
            os.makedirs(os.path.dirname(new_path), exist_ok=True)
            offset = _size(new_path)
            with open(new_path, "ab"):
                pass
            self.job_id = new_job_id
            self.path = new_path
            self.bytes = 0
            self.gaps = []
            if self.connected_at:
                self._first = time.monotonic()
                self._last = None
            self.hops.append((new_path, offset))
            tuner.transfer(old_job_id, new_job_id)

    def run(self):
        failed: set[int] = set()    # boxes that failed in this round
        while not self._halt.is_set():
            try:
                self._round(failed)
            except Exception as e:  # noqa: BLE001
                # Nothing may end a capture but stop(): a slip here (the
                # database busy, a disk that went away) used to end the
                # thread, and the recording stopped growing with no word.
                if self._halt.is_set():
                    break
                said = f"The tuner stream stopped: {_why(e)}"
                if said != self.error:      # once, not every 3 s
                    # The kind of slip only: a playlist's words can carry its address.
                    log.warning("capture of recording %s slipped (%s), trying again",
                                self.job_id, _why(e))
                self.error = said
                failed.clear()
                self._halt.wait(3)

    def _round(self, failed: set[int]) -> None:
        """One try: the next box, read until it stops, or a pause when the
        whole list failed."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        try:
            options = [(b, u) for b, u in self.picker() if b["id"] not in failed]
            # A recording stays on one kind of tuner: HDHomeRun boxes fail
            # over to each other, playlists to each other, never across.
            if self._kind:
                options = [(b, u) for b, u in options if tunerbox.is_m3u(b) == self._kind[0]]
        except Exception as e:
            # A box turned off or removed leaves nothing to pick for a
            # moment; say so and ask again.
            options = []
            self.error = _busy_words(self._vcn()) if isinstance(
                e, tuner.NoTunerFree) else str(e)
        if options:
            box, url = options[0]
            self.on_playlist = tunerbox.is_m3u(box)
            if self.on_playlist:
                with self._write_lock:
                    jid = self.job_id
                    rec = get(jid)
                    reserved = tuner.reserve(
                        jid, box, rec["channel_vcn"] if rec else "")
                if not reserved:
                    failed.add(box["id"])       # another job took the last stream
                    self.error = "Every stream of this playlist is in use."
                    return
            if self._stream(box, url):
                if not self._kind:
                    self._kind = (tunerbox.is_m3u(box),)
                self._delay, self._slow = 3, False
                failed.clear()
            elif tunerbox.is_m3u(box):
                self._slow = True
            failed.add(box["id"])
            return
        # The whole list failed. A dropped stream is tried again for as
        # long as the recording is wanted: a gap in a game is better than
        # half a game.
        failed.clear()
        if self._slow:
            # A playlist provider bans a client that keeps knocking.
            self._halt.wait(self._delay)
            self._delay = min(self._delay * 2, 30)
        else:
            self._halt.wait(3)

    def _vcn(self) -> str:
        with self._write_lock:
            rec = get(self.job_id)
        return rec["channel_vcn"] if rec else ""

    def _stream_ffmpeg(self, box, url) -> bool:
        """Read a playlist's stream through ffmpeg until it stops. True if it
        sent anything. The stream goes back on any exit (see _stream)."""
        name, agent, headers, location = _playlist_words(box)
        from . import playlist
        if not playlist.safe_stream(url, playlist.is_web(location)):
            self.error = f"Could not read the playlist stream {name}."
            return False
        if not _is_web(url) and _SCHEME_LIKE.match(url.strip()) and _carries_login(url):
            self.error = ("This stream's link carries a login, which CouchElephant "
                          "only accepts over http or https.")
            return False
        try:
            # First a plain copy (or direct raw-TS pass-through for http(s)); a
            # stream that cannot be copied into MPEG-TS gets its sound
            # re-encoded, once. What worked is remembered.
            if (_is_web(url) and box["id"] not in self._aac
                    and not os.environ.get("COUCHELEPHANT_CAPTURE_FFMPEG")):
                got, opened = self._run_http_direct_or_ffmpeg(
                    box, url, name, agent, headers, location)
                if got:
                    return True
                if self._halt.is_set() or not opened:
                    return False
                tries = [True]
            else:
                tries = [True] if box["id"] in self._aac else [False, True]
            for aac in tries:
                if self._halt.is_set():
                    return False
                got, opened = self._run_ffmpeg(
                    box, _capture_argv(url, aac), name,
                    (url, agent, headers, location) if _is_web(url) else None)
                if got:
                    if aac:
                        self._aac.add(box["id"])
                    return True
                if self._halt.is_set() or not opened:
                    # Never opened (refused, unreachable): a second try would
                    # only be a second knock on the door.
                    break
        except Exception as e:
            if not self._halt.is_set():
                log.warning("playlist %s: ffmpeg did not start: %s", name, type(e).__name__)
        if not self._halt.is_set():
            self.error = f"Could not read the playlist stream {name}."
        return False

    def _run_http_direct_or_ffmpeg(self, box, url, name, agent, headers,
                                   location) -> tuple[bool, bool]:
        """Read an http(s) playlist stream directly if raw MPEG-TS, else spawn ffmpeg."""
        done = threading.Event()
        feeder = streamfeed.Feeder(url, agent, headers, location, stop=done,
                                   read_timeout=PLAYLIST_FIRST_DATA_SECONDS)
        self._resp = feeder
        buf = bytearray()
        mode = "detect"
        proc = None
        err = out_thread = None
        opened = [False]
        got = [False]
        last = [time.monotonic()]
        ts_magic_len = 3 * 188

        def start_ffmpeg(initial: bytes):
            nonlocal proc, err, out_thread
            proc = subprocess.Popen(_capture_argv(url, False),
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            self._resp = _MultiCloser(feeder, _Proc(proc))

            def read_stderr():
                for line in proc.stderr:
                    if line.startswith(b"Input #0"):
                        opened[0] = True

            def read_stdout():
                try:
                    while not self._halt.is_set():
                        chunk = proc.stdout.read1(64 * 1024)
                        if not chunk:
                            break
                        last[0] = time.monotonic()
                        if not got[0]:
                            self.box_id = box["id"]
                            self._fresh = True
                        self._write_bytes(chunk)
                        self._note(len(chunk))
                        got[0] = True
                except OSError:
                    pass
                finally:
                    self._close_out()

            err = threading.Thread(target=read_stderr, daemon=True, name="ce-capture-err")
            err.start()
            out_thread = threading.Thread(target=read_stdout, daemon=True, name="ce-capture-out")
            out_thread.start()
            if initial:
                proc.stdin.write(initial)
                proc.stdin.flush()

        def write_direct(data: bytes):
            last[0] = time.monotonic()
            if not got[0]:
                self.box_id = box["id"]
                self._fresh = True
            self._write_bytes(data)
            self._note(len(data))
            got[0] = True
            opened[0] = True

        def sink(chunk: bytes):
            nonlocal mode
            if self._halt.is_set():
                raise OSError("stopped")
            if mode == "detect":
                buf.extend(chunk)
                if len(buf) < ts_magic_len:
                    return
                initial = bytes(buf)
                buf.clear()
                if initial[0] == 0x47 and initial[188] == 0x47 and initial[376] == 0x47:
                    mode = "direct"
                    write_direct(initial)
                else:
                    mode = "ffmpeg"
                    start_ffmpeg(initial)
                return
            if mode == "direct":
                write_direct(chunk)
            else:
                proc.stdin.write(chunk)
                proc.stdin.flush()

        def watch():
            # One watch for both ways of reading: quiet too long and the
            # connection is cut, so run() ends and the next round tries again.
            while not done.wait(0.25):
                limit = PLAYLIST_QUIET_SECONDS if got[0] else PLAYLIST_FIRST_DATA_SECONDS
                if time.monotonic() - last[0] > limit:
                    if not self._halt.is_set():
                        log.warning("playlist %s: stream stopped: nothing for %d s", name, limit)
                    if proc is not None:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    feeder.close()
                    return

        threading.Thread(target=watch, daemon=True, name="ce-capture-watch").start()
        try:
            with streamfeed.quiet_http():
                feeder.run(sink)
            if mode == "detect" and buf and not self._halt.is_set():
                initial = bytes(buf)
                buf.clear()
                mode = "ffmpeg"
                start_ffmpeg(initial)
        except Exception as e:
            if not (done.is_set() or self._halt.is_set() or isinstance(e, OSError)):
                log.warning("playlist %s: stream stopped: %s", name, _why(e))
        finally:
            done.set()
            feeder.close()
            self._close_out()
            if proc is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
                if out_thread is not None:
                    out_thread.join(timeout=5)
                if proc.poll() is None:
                    proc.kill()
                rc = proc.wait()
                if out_thread is not None:
                    out_thread.join(timeout=2)
                if err is not None:
                    err.join(timeout=2)
                proc.stdout.close()
                proc.stderr.close()
                if not got[0] and not self._halt.is_set():
                    log.warning("playlist %s: ffmpeg sent nothing (exit %s)", name, rc)
        return got[0], opened[0]

    def _run_ffmpeg(self, box, argv, name, feed=None) -> tuple[bool, bool]:
        """(sent anything, the input opened). feed is (url, agent, headers,
        location) of an http(s) stream we read and pipe into ffmpeg."""
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if feed else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._resp = _Proc(proc)
        last = [time.monotonic()]
        opened = [False]
        done = threading.Event()
        pump_thread = feeder = None
        if feed:
            feeder = streamfeed.Feeder(*feed, stop=done,
                                       read_timeout=PLAYLIST_FIRST_DATA_SECONDS)

            def pump():
                def sink(chunk):
                    proc.stdin.write(chunk)
                    proc.stdin.flush()
                try:
                    with streamfeed.quiet_http():
                        feeder.run(sink)
                except Exception as e:
                    # Never the address: _why names the kind of failure only.
                    if not (done.is_set() or self._halt.is_set() or isinstance(e, OSError)):
                        log.warning("playlist %s: stream stopped: %s", name, _why(e))
                finally:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
            pump_thread = threading.Thread(target=pump, daemon=True, name="ce-capture-feed")
            pump_thread.start()

        def read_stderr():
            # Only to learn the input opened. What it says can carry the
            # address, so none of it is kept or logged.
            for line in proc.stderr:
                if line.startswith(b"Input #0"):
                    opened[0] = True

        def watch():
            # A stream that connects and then says nothing is a dead one.
            while not done.wait(0.25):
                limit = PLAYLIST_QUIET_SECONDS if got else PLAYLIST_FIRST_DATA_SECONDS
                if time.monotonic() - last[0] > limit:
                    if not self._halt.is_set():
                        log.warning("playlist %s: stream stopped: nothing for %d s", name, limit)
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    return
        threading.Thread(target=watch, daemon=True, name="ce-capture-watch").start()
        err = threading.Thread(target=read_stderr, daemon=True, name="ce-capture-err")
        err.start()
        got = False
        try:
            while not self._halt.is_set():
                chunk = proc.stdout.read1(64 * 1024)
                if not chunk:
                    break
                last[0] = time.monotonic()
                if not got:
                    self.box_id = box["id"]
                    self._fresh = True
                self._write_bytes(chunk)
                self._note(len(chunk))
                got = True
        finally:
            done.set()
            self._close_out()
            if proc.poll() is None:
                proc.kill()
            rc = proc.wait()
            if feeder:
                # Its connection is gone before we return: a provider that
                # allows one must not see a second while the first lingers.
                feeder.close()
                pump_thread.join(timeout=5)
            err.join(timeout=2)
            proc.stdout.close()
            proc.stderr.close()
            if not got and not self._halt.is_set():
                log.warning("playlist %s: ffmpeg sent nothing (exit %s)", name, rc)
        return got, opened[0]

    def _stream(self, box, url) -> bool:
        """Read one box until it stops. True if it sent anything."""
        got = False
        # A playlist's stream was reserved at pick time; it goes back on any exit.
        held = tunerbox.is_m3u(box)
        if held:
            try:
                return self._stream_ffmpeg(box, url)
            finally:
                self._resp = None
                with self._write_lock:
                    tuner.release(self.job_id)
        # Held before the box is asked, not after it answers. In between, the
        # box already counts the stream as busy while we still counted it as
        # connecting: one stream counted twice, and a start in that moment was
        # refused a tuner that was free (seen under load, 2026-12-18 and -20).
        # A held stream is counted once whether the box shows it yet or not.
        with self._write_lock:
            jid = self.job_id
            rec = get(jid)
            tuner.hold(jid, box["id"], rec["channel_vcn"] if rec else "")
        held = True
        try:
            with httpx.stream("GET", url,
                              timeout=httpx.Timeout(10, read=NO_DATA_SECONDS)) as r:
                self._resp = r
                if r.status_code == 503:
                    self.error = "Every tuner is in use."
                    return False
                r.raise_for_status()
                self.box_id = box["id"]
                self._fresh = True
                held = True
                # Unbuffered, so the converter reading this file sees each
                # chunk as soon as it is written.
                for chunk in r.iter_bytes(64 * 1024):
                    if self._halt.is_set():
                        break
                    self._write_bytes(chunk)
                    self._note(len(chunk))
                    got = True
                if not got and not self._halt.is_set():
                    # A 200 that ends with nothing in it (Threadfin does this
                    # for a channel it cannot tune): same as a refusal.
                    with self._write_lock:
                        rec = get(self.job_id)
                    vcn = rec["channel_vcn"] if rec else ""
                    self.error = f"The tuner sent nothing for channel {vcn}."
        except Exception as e:
            if not self._halt.is_set():
                self.error = f"The tuner stream stopped: {_why(e)}"
        finally:
            self._close_out()
            self._resp = None
            if held:
                with self._write_lock:
                    tuner.release(self.job_id)
        return got

    def _note(self, n: int):
        now = time.monotonic()
        if self._last is None:
            if self._first is None:
                self._first = now
        elif self._fresh and now - self._last > GAP_MIN_SECONDS:
            self.gaps.append({"at": int(self._last - self._first),
                              "seconds": max(1, round(now - self._last))})
        self._fresh = False
        self._last = now
        self.bytes += n
        if not self.connected_at:
            self.connected_at = int(time.time())
        self.error = None

    def quiet_for(self) -> int:
        """Seconds since the source last sent anything; 0 before the first
        byte (that is a start, not a stall) and while it flows."""
        if self._last is None or self._halt.is_set():
            return 0
        return int(time.monotonic() - self._last)

    def stop(self):
        self._halt.set()
        r = self._resp
        if r is not None:
            try:
                r.close()
            except Exception:
                pass
        with self._write_lock:
            tuner.release(self.job_id)


def copy_token(uid: str) -> str:
    """The name of the viewing copy's current start, "" for an older copy."""
    try:
        with open(os.path.join(view_dir(uid), "run")) as f:
            return f.read().strip()
    except OSError:
        return ""


def _size(path: str) -> int:
    """0 for a file that is gone: a canceled recording removes it under us."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


class Converter:
    """ffmpeg, fed the broadcast file as it grows, writing the viewing copy."""

    def __init__(self, src: str, out_dir: str, growing, enc: str | None = None,
                 quick: bool = True, height: int | None = None, from_end: bool = False,
                 remux: bool = True, hops: list[tuple[str, int]] | None = None,
                 hop_lock=None):
        self.hops = hops
        self.hop_lock = hop_lock
        if hops is not None:
            if hop_lock is not None:
                with hop_lock:
                    self.hop_index = len(hops) - 1
                    src, hop_offset = hops[self.hop_index]
            else:
                self.hop_index = len(hops) - 1
                src, hop_offset = hops[self.hop_index]
        else:
            self.hop_index = 0
            hop_offset = 0
        self.src, self.out_dir, self.growing = src, out_dir, growing
        self.quick = quick          # may ffmpeg's look at the stream be short
        self.height = height        # lines to scale to, None for full size
        self.remux = remux
        self.used_remux = False
        # Start where the broadcast is now, not at its first byte: a second
        # size of a channel already on, so it is live at once.
        self.base = max(hop_offset, (_size(src) // 188) * 188) if from_end else hop_offset
        self.enc = enc or encoder()
        self.proc: subprocess.Popen | None = None
        self.returncode: int | None = None
        self._stop = False
        self.start_at, self.prefix = 0, b""
        self._thread = threading.Thread(target=self._feed, daemon=True)

    def _next_hop(self) -> tuple[str, int] | None:
        if self.hops is None:
            return None
        if self.hop_lock is not None:
            with self.hop_lock:
                if self.hop_index + 1 < len(self.hops):
                    return self.hops[self.hop_index + 1]
                return None
        if self.hop_index + 1 < len(self.hops):
            return self.hops[self.hop_index + 1]
        return None

    def _advance_hop(self) -> tuple[str, int] | None:
        nxt = self._next_hop()
        if nxt is None:
            return None
        self.hop_index += 1
        self.src, self.base = nxt
        return nxt

    def start(self):
        # Always from the first byte into an empty folder. A playlist that is
        # continued from where a dead ffmpeg left it has to be exactly right
        # or the player stalls, and starting over cannot be wrong.
        shutil.rmtree(self.out_dir, ignore_errors=True)
        os.makedirs(self.out_dir, exist_ok=True)
        # A name for this start, put on the segment addresses (copy_token):
        # the new segments have the old names, and a player keeps a segment
        # for a day.
        with open(os.path.join(self.out_dir, "run"), "w") as f:
            f.write(uuid.uuid4().hex[:12])
        self._thread.start()

    def _find_start(self):
        """The start of the first sequence in the broadcast (tsstart.Head),
        or None when there is none to find in time."""
        scan = tsstart.Scanner()
        read = 0
        until = time.time() + START_WAIT_SECONDS
        try:
            with open(self.src, "rb") as f:
                f.seek(self.base)
                while not self._stop and read < START_SCAN_BYTES:
                    chunk = f.read(64 * 1024)
                    if chunk:
                        read += len(chunk)
                        head = scan.feed(chunk)
                        if head:
                            return head
                        if scan.unreadable:
                            break       # a table this reader cannot read
                        continue
                    if not self.growing() or self._next_hop() is not None or time.time() >= until:
                        break
                    time.sleep(0.01)
        except OSError:
            pass
        # A start whose sound did not come in time: fed from there, but
        # ffmpeg is left to find the sound its own way (no quick_probe).
        return scan.found

    def _launch(self) -> bool:
        """Start ffmpeg once there is enough broadcast to know its shape."""
        head = self._find_start()
        while head is None and self._advance_hop() is not None:
            if os.path.exists(self.src):
                head = self._find_start()
        if head:
            self.start_at, self.prefix = self.base + head.offset, head.psi
        else:
            # A follower that found no start goes on from where the broadcast
            # is now, so it is still live; a first copy from the first byte.
            self.start_at = (_size(self.src) // 188) * 188 if self.base else 0
            self.prefix = b""
        if head is None and not self._stop:
            log.info("no sequence start found in %s, converting from its first byte",
                     self.src)
        laced = False
        info = None
        waited_probe = False
        want_remux = self.remux and self.height is None and not (head and head.video == "mpeg2")
        head_laced = head_interlaced(head) if self.enc == "vaapi" else False
        if (want_remux or head_laced is None) and not self._stop:
            until = time.time() + PROBE_WAIT_SECONDS
            while (_size(self.src) < PROBE_BYTES and self.growing()
                   and self._next_hop() is None
                   and time.time() < until and not self._stop):
                time.sleep(0.05)
            waited_probe = True
            info = probe_stream(self.src)
            laced = info["interlaced"] if head_laced is None else bool(head_laced)
        elif head_laced is not None:
            laced = bool(head_laced)
        use_remux = (
            want_remux
            and info is not None
            and info["video_codec"] == "h264"
            and info["pix_fmt"] == "yuv420p"
            and info["field_order"] == "progressive"
            and not info["interlaced_frame"]
            and not laced
        )
        self.used_remux = bool(use_remux)
        quick_probe = 0
        if (head and self.quick and not head.audio_unknown
                and (head.audio_at or not head.has_audio)):
            quick_probe = max(QUICK_PROBE_BYTES,
                              (head.audio_at or head.offset) - head.offset + len(head.psi)
                              + 64 * 1024)
        codec = (head.audio if head else "") or (info["audio_codec"] if info else "")
        if not codec and not self._stop:
            # The stream's table did not name the sound for certain: ask
            # ffprobe, and again while the broadcast grows (the table comes
            # round at most every 0.4 s).
            if not waited_probe:
                until = time.time() + PROBE_WAIT_SECONDS
                while (_size(self.src) < AUDIO_PROBE_BYTES and self.growing()
                       and self._next_hop() is None
                       and time.time() < until and not self._stop):
                    time.sleep(0.05)
            codec = audio_codec(self.src)
            until = time.time() + AUDIO_PROBE_SECONDS
            while (not codec and self.growing() and _size(self.src) < PROBE_BYTES
                   and self._next_hop() is None
                   and time.time() < until and not self._stop):
                time.sleep(0.1)
                codec = audio_codec(self.src)
        surround = codec in SURROUND
        audio_channels = info["audio_channels"] if info else 0
        audio_copy = (codec == "aac" and audio_channels in (1, 2))
        if self._stop:
            return False
        ff_log = open(os.path.join(self.out_dir, "ffmpeg.log"), "wb")
        self.proc = subprocess.Popen(convert_args(self.enc, self.out_dir, laced,
                                                  surround=surround, quick_probe=quick_probe,
                                                  height=self.height, remux=use_remux,
                                                  audio_copy=audio_copy),
                                     stdin=subprocess.PIPE, stdout=ff_log, stderr=ff_log)
        ff_log.close()
        return True

    def _feed(self):
        while not os.path.exists(self.src):
            if self._advance_hop() is not None:
                continue
            if self._stop or not self.growing():
                return
            time.sleep(0.02)
        try:
            launched = self._launch()
        except Exception as e:  # noqa: BLE001
            # Said here; the recorder's tick starts the copy again.
            log.warning("viewing copy of %s did not start: %s", self.src, type(e).__name__)
            return
        if not launched:
            return
        proc = self.proc
        try:
            f = open(self.src, "rb")
            try:
                # From the start of the first sequence, with the stream's
                # table of contents in front (tsstart).
                f.seek(self.start_at)
                if self.prefix:
                    proc.stdin.write(self.prefix)
                while not self._stop:
                    chunk = f.read(256 * 1024)
                    if chunk:
                        proc.stdin.write(chunk)
                    elif not self.growing():
                        # Asked before the last read could have missed a write,
                        # so read once more and then stop.
                        chunk = f.read()
                        if chunk:
                            proc.stdin.write(chunk)
                        break
                    else:
                        nxt = self._advance_hop()
                        if nxt is not None:
                            tail = f.read()
                            if tail:
                                proc.stdin.write(tail)
                            f.close()
                            while True:
                                next_path, offset = nxt
                                try:
                                    f = open(next_path, "rb")
                                    f.seek(offset)
                                    break
                                except OSError:
                                    # A canceled recording unlinks its file; skip forward
                                    # if the return-to-live hop is already in the list.
                                    later = self._advance_hop()
                                    if later is not None:
                                        nxt = later
                                        continue
                                    if self._stop or not self.growing():
                                        raise
                                    time.sleep(0.02)
                            continue
                        time.sleep(0.02)
            finally:
                f.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                self.returncode = proc.wait(timeout=120)
            except subprocess.TimeoutExpired:
                proc.kill()
                self.returncode = proc.wait()

    def alive(self) -> bool:
        return self._thread.is_alive()

    def failed(self) -> bool:
        return not self.alive() and self.returncode not in (0, None)

    def last_words(self) -> str:
        """The end of ffmpeg's log, for whoever has to work out why it died."""
        try:
            with open(os.path.join(self.out_dir, "ffmpeg.log"), encoding="utf-8",
                      errors="replace") as f:
                return " | ".join(f.read().strip().splitlines()[-3:])
        except OSError:
            return "no log"

    def stop(self):
        self._stop = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()


class Job:
    """One recording in flight: its capture and its converter.

    A job with a `source` is a second size of a live channel: it has no
    capture of its own and converts the source's broadcast file.
    """

    def __init__(self, rec, source: "Job | None" = None):
        self.id, self.uid = rec["id"], rec["uid"]
        self.source = source
        self.hops = source.hops if source else None
        self.hop_lock = source.hop_lock if source else None
        self.height = rec["live_height"] if "live_height" in rec.keys() else None
        self.capture: Capture | None = None
        self.converter: Converter | None = None
        self.convert_starts = 0
        self.convert_at = 0.0       # when the copy was last started (monotonic)
        # How far the copy got when it last stopped (segments), and which run
        # that was, so a run that stops at the same place again is not taken
        # for a copy that worked.
        self.copy_stopped_at: int | None = None
        self.copy_judged = -1.0
        self.copy_stuck = False
        self.copy_stopped_time = 0.0
        self.capturing = False
        self.software = False       # the chip failed on this recording
        self.quick = True           # a quick start has not failed on it
        self.remux = True
        self.started = time.monotonic()
        # When this capture began (not the row: after a restart the row is
        # old), and whether the session has ever had media, before this Job.
        self.started_at = time.time()
        self.had_media = bool(rec["bytes"]) or view_info(rec["uid"])["segments"] > 0

    def is_growing(self) -> bool:
        """True while this job or a recording that took over its capture is capturing."""
        return self.capturing or (self.source is not None and self.source.is_growing())

    def start_capture(self, picker):
        self.capture = Capture(picker, broadcast_path(self.uid), self.id)
        self.hops = self.capture.hops
        self.hop_lock = self.capture._write_lock
        self.capturing = True
        self.capture.start()

    def start_converter(self, src: str | None = None, from_end: bool = False):
        was = self.converter
        if was and was.failed():
            said = was.last_words()
            if was.used_remux:
                log.warning("remux failed for recording %s, transcoding instead: %s",
                            self.id, said)
                self.remux = False
            elif was.quick and _SHORT_LOOK.search(said):
                # ffmpeg's short look at the stream was not enough: once more
                # with its full look, on the same encoder.
                log.warning("conversion of recording %s failed after a quick start, "
                            "starting again with a full look: %s", self.id, said)
                self.quick = False
            elif was.enc == "vaapi":
                # The graphics chip failed on this broadcast, whatever the
                # reason (the chip, or a broadcast it cannot take: a restart
                # would meet it again at the same place). This recording goes
                # on in software; the next one tries the chip again. (It used
                # to switch every recording to software until a restart.)
                log.warning("hardware encoding failed for recording %s, using software "
                            "for it: %s", self.id, said)
                self.software = True
        self.convert_starts += 1
        self.convert_at = time.monotonic()
        if self.source:
            source = self.source
            self.converter = Converter(broadcast_path(source.uid), view_dir(self.uid),
                                       lambda: self.is_growing(),
                                       enc="software" if self.software else None,
                                       quick=self.quick, height=self.height, from_end=True,
                                       remux=self.remux, hops=self.hops, hop_lock=self.hop_lock)
        else:
            self.converter = Converter(src or broadcast_path(self.uid),
                                       view_dir(self.uid), lambda: self.is_growing(),
                                       enc="software" if self.software else None,
                                       quick=self.quick, height=self.height,
                                       from_end=from_end, remux=self.remux,
                                       hops=self.hops, hop_lock=self.hop_lock)
        self.converter.start()
        # The copy is being made over: its kept summary no longer holds.
        _quietly(forget_view, self.uid)

    def stop_capture(self, drain: bool = True):
        if self.capture:
            try:
                self.capture.stop(drain=drain)
            except TypeError:
                self.capture.stop()
            self.capture.join(timeout=20)
        # Only now may the converter treat end of file as the end.
        self.capturing = False

    def stop(self):
        self.stop_capture()
        if self.converter:
            self.converter.stop()


_jobs: dict[int, Job] = {}
_lock = threading.RLock()


def _describe_hold(job_id: int) -> str | None:
    """The words for one of our tuners in Settings."""
    rec = get(job_id)
    if not rec:
        return None
    if rec["kind"] == "live":
        return f"Live: {rec['channel_vcn']}"
    return f"Recording: {rec['title'] or rec['channel_vcn']}"


tuner.describe_hold = _describe_hold


def describe_session(job_id: int) -> dict | None:
    """Which session holds one of our tuners: its id, channel and kind, so an
    app can tell its own sessions from a recording's."""
    rec = get(job_id)
    if not rec:
        return None
    sid = rec["id"]
    if sid in _kept:
        # Its viewer left: the tuner is held for a follower, so it is that
        # viewer's session, not a stray one.
        follower = next(iter(_followers(sid)), None)
        if follower:
            sid = follower["id"]
    return {"session": str(sid), "vcn": str(rec["channel_vcn"]), "kind": rec["kind"]}


tuner.describe_session = describe_session


def _box_merged(old_id: int, new_id: int) -> None:
    """A box row was merged into another: recordings and running captures
    that named the old id name the new one."""
    with db.tx() as c:
        c.execute("UPDATE recordings SET tuner_box = ? WHERE tuner_box = ?",
                  (str(new_id), str(old_id)))
    for job in list(_jobs.values()):
        if job.capture and job.capture.box_id == old_id:
            job.capture.box_id = new_id


tuner.box_merged = _box_merged


# ---------- rows ----------

def get(rec_id: int):
    return db.one("SELECT * FROM recordings WHERE id = ?", (rec_id,))


def _set(rec_id: int, **cols):
    cols["updated_at"] = int(time.time())
    names = ", ".join(f"{k} = ?" for k in cols)
    with db.tx() as c:
        c.execute(f"UPDATE recordings SET {names} WHERE id = ?",
                  (*cols.values(), rec_id))


def pad_seconds(which: str) -> int:
    """Minutes of padding before ('lead') or after ('trail'), as seconds."""
    default = {"lead": "1", "trail": "3"}[which]
    try:
        return max(0, int(db.get_setting(f"recorder_{which}_minutes") or default)) * 60
    except ValueError:
        return int(default) * 60


def booked(airing=None, program_guid: str | None = None, channel: str | None = None):
    """The recording of ours that covers this broadcast, or None.

    Asked by slot (channel and start) for an airing, or by program. A failed
    row does not count: it covers nothing. `channel` narrows a program to one
    channel.
    """
    if airing is not None:
        return db.one(
            "SELECT * FROM recordings WHERE kind = 'recording' AND state != 'failed' "
            "AND recorded_by = 'couchelephant' "
            "AND (airing_id = ? OR (channel_vcn = ? AND begins_at = ?)) LIMIT 1",
            (airing["id"], airing["channel_vcn"], airing["begins_at"]))
    return db.one(
        "SELECT * FROM recordings WHERE kind = 'recording' AND state != 'failed' "
        "AND recorded_by = 'couchelephant' AND program_guid = ?"
        + (" AND channel_vcn = ?" if channel else "") + " LIMIT 1",
        (program_guid, channel) if channel else (program_guid,))


def book(airing, source: str = "manual", pass_id: int | None = None,
         pass_uid: str | None = None, trail_minutes: int | None = None,
         lead_minutes: int | None = None, expectation_id: int | None = None) -> int:
    """Schedule this broadcast with our own recorder. Answers the row id.

    `airing` is a row of `airings` joined to its program. Booking the same
    broadcast twice answers the row that already exists.
    """
    now = int(time.time())
    keys = airing.keys()
    show = airing["grandparent_title"] if "grandparent_title" in keys else None
    existing = booked(airing)
    if existing:
        # The same slot under a new name is the guide naming a game it listed
        # as a bare "NFL Football". Keep the one recording and take the name.
        clearing_stand_in = (existing["expectation_id"] is not None
                             and expectation_id is None)
        if (existing["airing_id"] != airing["id"] or clearing_stand_in) \
                and existing["state"] in ACTIVE:
            prog = db.one(
                "SELECT type, season, episode, year, section, summary, art, thumb, "
                "content_rating, teams, genres FROM programs WHERE guid = ?",
                (airing["program_guid"],))
            cols = {
                "airing_id": airing["id"],
                "program_guid": airing["program_guid"],
                "title": airing["title"],
                "show_title": show,
                "expectation_id": expectation_id,
            }
            if "ends_at" in keys and airing["ends_at"] is not None:
                cols["ends_at"] = airing["ends_at"]
                if (existing["state"] == "scheduled"
                        and airing["ends_at"] != existing["ends_at"]):
                    trail = ((existing["stops_at"] - existing["ends_at"])
                             if (existing["stops_at"] is not None
                                 and existing["ends_at"] is not None)
                             else pad_seconds("trail"))
                    cols["stops_at"] = airing["ends_at"] + trail
            if prog:
                cols.update({
                    "ptype": prog["type"],
                    "season": prog["season"],
                    "episode": prog["episode"],
                    "year": prog["year"],
                    "section": prog["section"],
                    "summary": prog["summary"],
                    "art": recart._public(prog["art"]) or None,
                    "thumb": recart._public(prog["thumb"]) or None,
                    "content_rating": prog["content_rating"] or None,
                    "teams": prog["teams"] if prog["teams"] != "[]" else None,
                    "genres": (prog["genres"]
                               if prog["genres"] not in ("[]", "") else None),
                })
            _set(existing["id"], **cols)
        return existing["id"]
    trail = pad_seconds("trail") if trail_minutes is None else trail_minutes * 60
    lead = pad_seconds("lead") if lead_minutes is None else lead_minutes * 60
    prog = db.one("SELECT type, season, episode, year, section, summary, art, thumb, "
                  "content_rating, teams, genres FROM programs "
                  "WHERE guid = ?", (airing["program_guid"],))
    with db.tx() as c:
        cur = c.execute(
            """INSERT INTO recordings
               (uid, kind, state, airing_id, program_guid, title, show_title,
                ptype, season, episode, year, section, summary,
                art, thumb, content_rating, teams, genres,
                channel_vcn, channel_title, begins_at, ends_at, starts_at,
                stops_at, source, pass_id, pass_uid, expectation_id,
                created_at, updated_at)
               VALUES (?, 'recording', 'scheduled', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uuid.uuid4().hex, airing["id"], airing["program_guid"],
             airing["title"], show,
             prog["type"] if prog else None, prog["season"] if prog else None,
             prog["episode"] if prog else None, prog["year"] if prog else None,
             prog["section"] if prog else None,
             prog["summary"] if prog else None,
             (recart._public(prog["art"]) or None) if prog else None,
             (recart._public(prog["thumb"]) or None) if prog else None,
             (prog["content_rating"] or None) if prog else None,
             (prog["teams"] if prog and prog["teams"] != "[]" else None),
             (prog["genres"] if prog and prog["genres"] not in ("[]", "") else None),
             airing["channel_vcn"],
             airing["channel_title"], airing["begins_at"], airing["ends_at"],
             airing["begins_at"] - lead,
             airing["ends_at"] + trail, source, pass_id, pass_uid, expectation_id,
             now, now))
        rec_id = cur.lastrowid
    if str(airing["program_guid"] or "").startswith("sd:"):
        try:                            # the guide's file goes once it has aired
            recart.keep_sd_pictures()
        except Exception:
            log.exception("could not keep the guide picture for a recording")
    # Days ahead: is the Plex folder it goes into one we can write?
    from . import folders
    folders.on_booked(rec_id)
    return rec_id


def book_by_time(vcn: str, starts_at: int, stops_at: int, title: str,
                 channel_title: str | None = None) -> int:
    """Schedule a channel for a stretch of time, with no guide behind it. The
    times are the person's own, so no padding is added. Answers the row id."""
    now = int(time.time())
    with db.tx() as c:
        cur = c.execute(
            """INSERT INTO recordings
               (uid, kind, state, title, channel_vcn, channel_title, begins_at,
                ends_at, starts_at, stops_at, source, created_at, updated_at)
               VALUES (?, 'recording', 'scheduled', ?, ?, ?, ?, ?, ?, ?, 'manual', ?, ?)""",
            (uuid.uuid4().hex, title, str(vcn), channel_title, starts_at, stops_at,
             starts_at, stops_at, now, now))
        rec_id = cur.lastrowid
    from . import folders
    folders.on_booked(rec_id)
    return rec_id


def cancel(rec_id: int) -> None:
    """Stop it if it is running, and remove the row and everything it wrote."""
    rec = get(rec_id)
    if not rec:
        return
    with _lock:
        with db.tx() as c:
            c.execute("DELETE FROM recordings WHERE id = ?", (rec_id,))
        job = _jobs.pop(rec_id, None)
        if job and rec["kind"] == "recording":
            live_job = _live_follower_for(job)
            if live_job is not None:
                _return_capture_to_live(job, live_job)
    if job:
        job.stop()
    from . import ondemand
    ondemand.forget(rec["uid"])
    from . import library
    library.remove_file(rec)        # a filed recording's file is not in rec_dir
    shutil.rmtree(rec_dir(rec["uid"]), ignore_errors=True)
    forget_wall_times(rec["uid"])


def cancel_if_waiting(rec_id: int) -> bool:
    """Cancel it only if it has not started, checked and done under the lock
    that starting takes. Answers whether it was canceled."""
    with _lock:
        rec = get(rec_id)
        if (not rec or rec["state"] != "scheduled" or rec_id in _jobs
                or (rec["starts_at"] or 0) <= int(time.time())):
            return False
        cancel(rec_id)
        return True


# ---------- live viewing ----------

def recording_on(vcn: str):
    """The recording being made on this channel right now, if there is one."""
    return db.one(
        "SELECT * FROM recordings WHERE channel_vcn = ? AND state = 'recording' "
        "AND recorded_by = 'couchelephant' "
        "ORDER BY kind = 'recording' DESC LIMIT 1", (str(vcn),))


# The sizes a live copy is made at, smallest first. Asked-for heights round up
# to one of these; above the last is the broadcast's own size.
LIVE_HEIGHTS = (360, 540, 720)


def live_height(asked: str) -> int | None:
    """The size a live session is made at, from what a player asked for.
    "" is full size. Raises ValueError outside 240 to 1080 or for a non-number."""
    asked = (asked or "").strip()
    if not asked:
        return None
    if not asked.isdigit():
        raise ValueError("height must be a whole number")
    n = int(asked)
    if not 240 <= n <= 1080:
        raise ValueError("height must be 240 to 1080")
    return next((h for h in LIVE_HEIGHTS if h >= n), None)


class LiveLimit(tuner.TunerError):
    """The server already makes as many live copies as it is set to."""


def live_copies_max() -> int:
    """The setting: the most live copies made at once, 0 for no limit."""
    try:
        return max(0, min(9, int(db.get_setting("live_copies_max") or 0)))
    except ValueError:
        return 0


def live_feeds() -> int | None:
    """The limit to tell people about: 1 to 8, else None (none, or a full 9)."""
    n = live_copies_max()
    return n if 1 <= n <= 8 else None


def _live_copies() -> int:
    """Live sessions making a copy of their own now (a kept holder makes none)."""
    rows = db.query("SELECT id FROM recordings WHERE kind = 'live' AND state != 'failed'")
    return sum(1 for r in rows if r["id"] not in _kept)


class NoTunerForLive(tuner.TunerError):
    """A new live session found no free tuner, and there was nothing to join."""


# Live rows _start_due could not give a tuner, so start_live can say so at once.
_refused_live: set[int] = set()
# A capture that has not connected yet holds no tuner the box can see. For
# this long after it starts it still counts as busy.
CONNECTING_SECONDS = 15


def _connecting_ids(boxes: set[int] | None = None) -> set[int]:
    """Our captures started in the last few seconds that have not connected
    and are not already counted in tuner._holds (reserved playlist streams)."""
    now = time.monotonic()
    out: set[int] = set()
    for jid, j in _jobs.items():
        if not (j.capture and j.capturing and j.capture.box_id is None
                and now - j.started < CONNECTING_SECONDS):
            continue
        if tuner.is_held(jid):
            continue
        if boxes is not None:
            jvcn = j.capture._vcn()
            if jvcn and not (tuner.carrying(jvcn) & boxes):
                continue
        out.add(jid)
    return out


def _connecting(vcn: str | None = None) -> int:
    """Count of still-connecting captures for `vcn` (or all channels)."""
    boxes = tuner.carrying(vcn) if vcn is not None else None
    return len(_connecting_ids(boxes))


def _no_room_for_live(vcn: str) -> bool:
    # Asked of the boxes now: a status a few seconds old misses the sessions
    # started since, and a full house would be offered a tuner it has not got.
    tunerbox.forget_statuses()
    return tuner.no_room_for(vcn, _connecting_ids)


def start_live(vcn: str, title: str | None = None, channel_title: str | None = None,
               height: int | None = None, made: list[int] | None = None,
               who: str | None = None) -> int:
    """Watch a channel now, at `height` lines (None: full size). Joins, in
    order: a recording of the channel (at its own size), a live session of it
    at this size, else a live session of it at another size by following its
    capture (no tuner). Raises NoTunerForLive at once when a new session can
    get no tuner. `who` is the device asking; it holds the live row it gets."""
    vcn = str(vcn)
    now = int(time.time())
    with _lock:
        rec = db.one("SELECT * FROM recordings WHERE channel_vcn = ? AND kind = 'recording' "
                     "AND state = 'recording' AND recorded_by = 'couchelephant' LIMIT 1", (vcn,))
        if not rec:
            rec = db.one("SELECT * FROM recordings WHERE channel_vcn = ? AND kind = 'live' "
                         "AND state IN ('scheduled', 'recording') AND live_height IS ? "
                         "ORDER BY id LIMIT 1", (vcn, height))
            if rec and rec["id"] in _kept:
                # A kept holder wanted at its own size again: its copy restarts.
                # Its viewer left, so this start owns it alone.
                _kept.discard(rec["id"])
                _joined.discard(rec["id"])
                _holders.pop(rec["id"], None)
                _claims.pop(rec["id"], None)
                job = _jobs.get(rec["id"])
                if job:
                    job.start_converter(from_end=True)
                if made is not None:
                    made.append(rec["id"])
            elif rec and rec["kind"] == "live":
                _joined.add(rec["id"])    # a canceled start never ends it now
        if rec:
            if rec["kind"] == "live" and who:
                _holders.setdefault(rec["id"], {})[who] = now
                _claim(rec["id"], who)
            _set(rec["id"], watched_at=now)
            return rec["id"]
        most = live_copies_max()
        if most and _live_copies() >= most:
            raise LiveLimit(f"This server is already making {most} live channels. "
                            "Remove a tile first.")
        holder = db.one("SELECT * FROM recordings WHERE channel_vcn = ? AND kind = 'live' "
                        "AND live_source IS NULL AND state IN ('scheduled', 'recording') "
                        "ORDER BY id LIMIT 1", (vcn,))
        with db.tx() as c:
            cur = c.execute(
                """INSERT INTO recordings
                   (uid, kind, state, title, channel_vcn, channel_title, begins_at,
                    ends_at, starts_at, stops_at, source, watched_at, created_at,
                    updated_at, live_height, live_source)
                   VALUES (?, 'live', 'scheduled', ?, ?, ?, ?, ?, ?, ?, 'live', ?, ?, ?, ?, ?)""",
                (uuid.uuid4().hex, title, vcn, channel_title, now,
                 now + LIVE_MAX_SECONDS, now, now + LIVE_MAX_SECONDS, now, now, now,
                 height, holder["id"] if holder else None))
            rec_id = cur.lastrowid
        if who:
            _holders[rec_id] = {who: now}
            _claims[rec_id] = {who: 1}
    if made is not None:
        made.append(rec_id)      # a session of its own, not a join
    tick()
    with _lock:
        if rec_id in _refused_live and rec_id not in _jobs:
            _refused_live.discard(rec_id)
            rec = get(rec_id)
            if rec:
                _end_live(rec)
            raise NoTunerForLive(f"No free tuner for {vcn}. {_busy_words(vcn)}")
    return rec_id


# Live sessions a player said were paused by the person watching. Only those
# are held for the pause limit. A player that stops reporting while it plays
# was closed or put away, and its tuner goes back after LIVE_IDLE_SECONDS.
# A player that never says (an older app) is held as if paused.
_live_paused: dict[int, bool] = {}
# Most recent in-memory keepalive per recording when a SQLite lock defers the write.
_live_seen: dict[int, int] = {}


def _last_watched(rec) -> int:
    return max(rec["watched_at"] or 0, _live_seen.get(rec["id"], 0))


def watching(rec_id: int, position: float | None = None,
             paused: bool | None = None, who: str | None = None) -> None:
    """A player says it is on this channel or recording, and where. `who`
    (live keepalives) is the device, which then holds the live row."""
    now = int(time.time())
    if paused is not None:
        _live_paused[rec_id] = paused
    if who:
        with _lock:
            _holders.setdefault(rec_id, {})[who] = now
    _live_seen[rec_id] = now
    cols = {"watched_at": now}
    if position is not None:
        cols["position"] = max(0.0, float(position))
        rec = get(rec_id)
        if rec and rec["kind"] == "recording" and not rec["watched_through_at"]:
            length = (rec["stops_at"] or 0) - (rec["starts_at"] or 0)
            # The last couple of minutes is credits; a player may stop before the end.
            if length > 0 and position >= max(length * 0.95, length - 120):
                cols["watched_through_at"] = now
    try:
        _set(rec_id, **cols)
    except sqlite3.OperationalError as e:
        msg = str(e).lower()
        if position is None and ("locked" in msg or "busy" in msg):
            log.warning("live %s keepalive deferred: %s", rec_id, e)
            return
        raise
    _live_seen.pop(rec_id, None)


def watched_recently(rec, within: int = 180) -> bool:
    last = _last_watched(rec)
    return bool(last) and last > int(time.time()) - within


# ---------- the loop ----------

TIDY_EVERY = 600
_tidied_at = 0
# A viewer who paused, or an app that stopped posting while paused, is still
# there. Nothing played within this long is deleted.
IN_USE_SECONDS = 6 * 3600


def tidy_keep(now: int | None = None) -> list[int]:
    """Delete finished recordings the keep rules say are due. Returns their ids.

    Deleting is for good, so this is careful: a recording handed to Plex
    follows Plex, and anything moving, recording, being played or still being
    converted is left for the next round.
    """
    from . import handover, library, ondemand, passes
    now = now or int(time.time())
    gone = []
    for rec in passes.keep_due(now):
        if rec["state"] != "finished" or busy(rec["id"]):
            continue
        # Still waiting to move into Plex: its handover is set up and it is not
        # filed in the library yet, so it is not ours to delete.
        if not library.off_by_config(rec) and not library._filed(rec):
            continue
        if _last_watched(rec) > now - IN_USE_SECONDS or ondemand.running(rec["uid"]):
            continue
        try:
            handover.delete(rec)
        except Exception as e:  # noqa: BLE001
            log.warning("keep rule could not delete recording %s (%s): %s",
                        rec["id"], rec["title"], e)
            continue
        log.info("keep rule deleted recording %s (%s)", rec["id"], rec["title"])
        gone.append(rec["id"])
    return gone


def tick(now: int | None = None) -> None:
    """One pass: start what is due, stop what is over, tidy what broke.

    Called every few seconds. It is safe to call at any time, from anywhere.
    """
    global _tidied_at
    if not available():
        return
    now = now or int(time.time())
    if now - _tidied_at >= TIDY_EVERY:
        _tidied_at = now
        try:
            tidy_keep(now)
        except Exception:  # noqa: BLE001
            log.exception("keep rules failed")
    with _lock:
        # Each step on its own: one that trips (a recording disk gone for a
        # moment) used to skip every step after it, so nothing new started
        # and no stopped copy was started again until it cleared.
        for step in (_follow_guide, _close_idle_live, _stop_due, _watch_running,
                     _fail_silent_live, _start_due, _give_up_on_missed):
            try:
                step(now)
            except Exception:  # noqa: BLE001
                log.exception("recorder %s failed", step.__name__.strip("_"))


def _follow_guide(now):
    """Move a recording that has not started when the guide moves its broadcast.

    An airing's id is made from the program, the channel and the start, so a
    re-timed broadcast is a new airing and the old id is gone. The padding the
    row was booked with is kept.
    """
    for rec in db.query(
            "SELECT r.* FROM recordings r LEFT JOIN airings a ON a.id = r.airing_id "
            "WHERE r.kind = 'recording' AND r.state = 'scheduled' "
            "AND r.recorded_by = 'couchelephant' AND r.expectation_id IS NULL "
            "AND r.airing_id IS NOT NULL AND a.id IS NULL AND r.starts_at > ?", (now,)):
        moved = db.one(
            "SELECT * FROM airings WHERE program_guid = ? AND channel_vcn = ? "
            "AND ends_at > ? ORDER BY ABS(begins_at - ?) LIMIT 1",
            (rec["program_guid"], rec["channel_vcn"], now, rec["begins_at"]))
        if not moved or abs(moved["begins_at"] - rec["begins_at"]) > 6 * 3600:
            continue
        lead = rec["begins_at"] - rec["starts_at"]
        trail = rec["stops_at"] - rec["ends_at"]
        _set(rec["id"], airing_id=moved["id"], begins_at=moved["begins_at"],
             ends_at=moved["ends_at"], starts_at=moved["begins_at"] - lead,
             stops_at=moved["ends_at"] + trail)


def _live_holder_job(vcn: str) -> Job | None:
    """An active live-session job that holds a capture on `vcn`, if any."""
    vcn = str(vcn)
    for job_id, job in _jobs.items():
        if not (job.capture and job.capturing):
            continue
        row = get(job_id)
        if row and row["kind"] == "live" and str(row["channel_vcn"]) == vcn:
            return job
    return None


def _live_follower_for(job: Job) -> Job | None:
    """An active live-session job still reading from this recording's capture."""
    for jid, j in _jobs.items():
        if j.source is not job:
            continue
        row = get(jid)
        if row and row["kind"] == "live" and row["state"] in ACTIVE:
            return j
    return None


def _take_over_live_capture(rec, holder_job: Job) -> None:
    """Move a live session's running capture to a due recording on the same channel."""
    cap = holder_job.capture
    job = Job(rec)
    job.capture = cap
    job.capturing = True
    job.started = holder_job.started
    cap.handoff(rec["id"], broadcast_path(rec["uid"]))
    holder_job.capture = None
    holder_job.capturing = False
    holder_job.source = job
    _jobs[rec["id"]] = job
    if cap.connected_at:
        cols = {"state": "recording", "started_at": int(time.time())}
        if cap.box_id is not None:
            cols["tuner_box"] = str(cap.box_id)
        _set(rec["id"], **cols)
    job.start_converter()
    from . import folders
    threading.Thread(target=folders.on_start, args=(rec,), daemon=True,
                     name="ce-folder-check").start()


def _return_capture_to_live(rec_job: Job, live_job: Job) -> None:
    """Return a shared capture from a finishing or canceled recording to its live holder."""
    cap = rec_job.capture
    if not cap:
        return
    cap.handoff(live_job.id, broadcast_path(live_job.uid))
    live_job.capture = cap
    live_job.capturing = True
    live_job.source = None
    rec_job.capture = None
    rec_job.capturing = False


def _start_due(now):
    paused = db.get_setting("recorder_paused") == "1"
    rows = db.query(
        "SELECT * FROM recordings WHERE state IN ('scheduled', 'recording') "
        "AND recorded_by = 'couchelephant' "
        "AND starts_at <= ? AND stops_at > ? "
        # Recordings before live sessions, so a recording gets the tuner.
        "ORDER BY kind = 'recording' DESC, live_source IS NOT NULL, starts_at", (now, now))
    for rec in rows:
        if rec["id"] in _jobs:
            continue
        if rec["live_source"]:
            # A second size: no tuner, it follows its source's capture.
            source = _jobs.get(rec["live_source"])
            if source and source.is_growing():
                job = Job(rec, source)
                _jobs[rec["id"]] = job
                job.start_converter()
            continue
        if paused and rec["kind"] == "recording":
            continue                     # paused from the tray; a live view still starts
        if rec["kind"] == "recording":
            holder_job = _live_holder_job(rec["channel_vcn"])
            if holder_job is not None:
                _take_over_live_capture(rec, holder_job)
                continue
        try:
            # A new live session takes a tuner only when one is free now, so
            # its player hears at once instead of waiting on a busy box.
            if rec["kind"] == "live" and _no_room_for_live(rec["channel_vcn"]):
                raise tuner.NoTunerFree("Every tuner is in use.")
            # Asked once here for the refusal and its words; the capture asks
            # again each time it has to choose a box.
            try:
                tuner.pick(rec["channel_vcn"])
            except tuner.NoTunerFree:
                # A full playlist: a live session of ours may be on it.
                if rec["kind"] != "recording":
                    raise
                _make_room(now, rec["channel_vcn"], rec["title"])
                tuner.pick(rec["channel_vcn"])
            else:
                if rec["kind"] == "recording":
                    _make_room(now, rec["channel_vcn"], rec["title"])
        except tuner.TunerError as e:
            _set(rec["id"], error=_busy_words(rec["channel_vcn"])
                 if isinstance(e, tuner.NoTunerFree) else str(e))
            if rec["kind"] == "live" and isinstance(e, tuner.NoTunerFree):
                _refused_live.add(rec["id"])
            continue
        _refused_live.discard(rec["id"])
        job = Job(rec)
        _jobs[rec["id"]] = job
        job.start_capture(_picker_for(rec["id"], rec["channel_vcn"]))
        job.start_converter()
        if rec["kind"] == "recording":
            # On its own thread: a dead network disk must not hold the loop
            # that starts the next recording.
            from . import folders
            threading.Thread(target=folders.on_start, args=(rec,), daemon=True,
                             name="ce-folder-check").start()


def _picker_for(rec_id, first_vcn):
    """What a capture asks for its boxes, on every connect and reconnect. It
    reads the recording's channel each time, so a channel renumbered while it
    runs is followed, never the number it started on."""
    def pick():
        rec = get(rec_id)
        return tuner.pick((rec["channel_vcn"] if rec else None) or first_vcn)
    return pick


def _make_room(now, vcn, title: str | None = None):
    """A recording of this channel is due. If no tuner that carries it is free,
    close one of our own live sessions that sits on such a box. A tuner Plex
    holds is never taken, and a live session on a box that cannot carry the
    channel is left alone."""
    try:
        if tuner.free(vcn) > 0:
            return
        boxes = tuner.carrying(vcn)
    except tuner.TunerError:
        return
    for job_id, job in list(_jobs.items()):
        rec = get(job_id)
        if rec and rec["kind"] == "live" and job.capture and job.capture.box_id in boxes:
            _end_live(rec, _why_recording(title), force=True)
            return


def _watch_running(now):
    for rec_id, job in list(_jobs.items()):
        try:
            _watch_one(rec_id, job)
        except Exception:  # noqa: BLE001
            # One recording that trips must not stop the others being watched.
            log.exception("recorder: watching recording %s failed", rec_id)


def _watch_one(rec_id: int, job: Job) -> None:
    rec = get(rec_id)
    if not rec:
        job.stop()
        _jobs.pop(rec_id, None)
        return
    cap = job.capture
    if cap and job.capturing:
        # Never lower it: a restarted capture counts from zero, and a row
        # that had media must keep saying so until the new one has some.
        cols = {"bytes": max(cap.bytes, rec["bytes"] or 0), "error": cap.error,
                "gaps": json.dumps(cap.gaps)}
        if cap.box_id is not None:
            cols["tuner_box"] = str(cap.box_id)
        if cap.connected_at and rec["state"] == "scheduled":
            cols.update(state="recording", started_at=cap.connected_at)
        _set(rec_id, **cols)
    if job.source and rec["state"] == "scheduled" and job.source.capture \
            and job.source.capture.connected_at:
        _set(rec_id, state="recording", started_at=job.source.capture.connected_at)
    conv = job.converter
    if conv and _copy_again(job, conv):
        job.start_converter(from_end=bool(job.source))
        conv = job.converter
    if not job.is_growing() and conv and not conv.alive():
        # Capture ended earlier and the copy has now caught up and closed.
        _jobs.pop(rec_id, None)
        _quietly(view_changed, job.uid)


def _copy_again(job: Job, conv: Converter) -> bool:
    """Should this job's viewing copy be started again now?

    A finished recording's copy gets CONVERT_RETRIES more tries; a player
    asking later makes it again (ensure_view). While the recording is still
    being made, a copy that stopped is never left stopped: after the quick
    tries it is started again at most CONVERT_RETRY_MAX_SECONDS apart. That
    counts a copy that ended with no error too (a slip before ffmpeg ran),
    which used to sit dead for the rest of the recording."""
    if conv.alive() or conv._stop:
        return False
    if not job.is_growing():
        return conv.failed() and job.convert_starts <= CONVERT_RETRIES
    since = time.monotonic() - job.convert_at
    if job.copy_judged != job.convert_at:
        # Judged once per stop. It worked only if it ran a good while AND got
        # further than the last stop; one that dies at the same place again
        # (a spot ffmpeg cannot take) keeps its count and backs off.
        job.copy_judged = job.convert_at
        job.copy_stopped_time = time.monotonic()
        got = view_info(job.uid)["segments"]
        further = job.copy_stopped_at is None or got > job.copy_stopped_at
        if since >= CONVERT_GOOD_SECONDS and further:
            job.convert_starts = 0  # it worked a while: this is new trouble
        job.copy_stuck = not further and got > 0
        job.copy_stopped_at = got
    stuck = job.copy_stuck
    if job.convert_starts <= CONVERT_RETRIES:
        return True
    pause = min(CONVERT_STUCK_MAX_SECONDS if stuck else CONVERT_RETRY_MAX_SECONDS,
                5 * 2 ** (job.convert_starts - CONVERT_RETRIES - 1))
    # Counted from when it stopped, not when it started: a copy that ran ten
    # minutes was always "past" its pause and came back at once.
    if time.monotonic() - job.copy_stopped_time < pause:
        return False
    log.warning("viewing copy of recording %s stopped again (%s), starting it again",
                job.id, conv.last_words() if conv.failed() else "no error")
    return True


def _stop_due(now):
    for rec_id, job in list(_jobs.items()):
        rec = get(rec_id)
        if not rec or not job.capturing or rec["stops_at"] > now:
            continue
        # A job only ever exists for our own row, but a Plex row's copy is
        # never stopped or finished here.
        if rec["recorded_by"] != "couchelephant":
            continue
        got = job.capture.bytes if job.capture else 0
        cap_err = job.capture.error if job.capture else None
        live_job = _live_follower_for(job) if rec["kind"] == "recording" else None
        if live_job is not None:
            _return_capture_to_live(job, live_job)
        else:
            job.stop_capture()
        if rec["kind"] == "live":
            _end_live(rec, WHY_LONG, force=True)
        elif got or (rec["bytes"] or 0):
            _set(rec_id, state="finished", ended_at=now,
                 bytes=max(got, rec["bytes"] or 0), error=None)
        else:
            job.stop()
            _jobs.pop(rec_id, None)
            _set(rec_id, state="failed", ended_at=now,
                 error=(cap_err or "The tuner sent nothing for the whole broadcast."))


def _fail_silent_live(now):
    """A live session that saved no media in the first minute (two on a
    playlist) failed to start. It becomes 'failed' with the capture's own
    words, so every player ends its wait at once instead of spinning. The
    tuner goes back now. The row stays for the players to read; closing the
    player (or going idle) removes it."""
    for rec_id, job in list(_jobs.items()):
        rec = get(rec_id)
        if (not rec or rec["kind"] != "live" or rec["state"] == "failed"
                or job.source is not None or not job.capture):
            continue
        if job.capture.bytes or (rec["bytes"] or 0) or view_info(rec["uid"])["segments"]:
            job.had_media = True
        if job.had_media:
            continue                # media came, now or before a restart: slow, not failed
        limit = (LIVE_START_FAIL_PLAYLIST_SECONDS
                 if getattr(job.capture, "on_playlist", False) else LIVE_START_FAIL_SECONDS)
        if now - job.started_at < limit:
            continue
        why = job.capture.error or "The channel sent nothing. Try again in a moment."
        for row in [rec, *_followers(rec_id)]:
            _set(row["id"], state="failed", ended_at=now, error=why)
        job.stop()
        _jobs.pop(rec_id, None)
        shutil.rmtree(view_dir(rec["uid"]), ignore_errors=True)
        forget_view(rec["uid"])


def pause_limit() -> int:
    """How long live TV may stay paused, in seconds: the setting, 5 to 240 minutes."""
    try:
        minutes = int(db.get_setting("live_pause_minutes") or 30)
    except ValueError:
        minutes = 30
    return max(5, min(240, minutes)) * 60


def _close_idle_live(now):
    held = max(LIVE_IDLE_SECONDS, pause_limit())
    for rec in db.query("SELECT * FROM recordings WHERE kind = 'live'"):
        if rec["id"] in _kept:
            continue                # its followers keep it; it ends with them
        idle = held if _live_paused.get(rec["id"], True) else LIVE_IDLE_SECONDS
        last = _last_watched(rec)
        if rec["state"] == "failed":
            # Its player read the words and left; a late start that landed
            # after the player went has no one to close it.
            idle, last = FAILED_LIVE_SECONDS, max(rec["watched_at"] or 0, rec["ended_at"] or 0)
        if last < now - idle:
            _end_live(rec, WHY_IDLE)


RECLAIM_WAIT_SECONDS = 10
WHY_RECLAIMED = ("Ended: it was paused and its app had gone quiet, and another "
                 "channel needed the tuner.")


def reclaim_silent_hold(vcn: str) -> bool:
    """Ends the oldest live session that holds a tuner for `vcn` only because
    it was paused, and whose app has said nothing for LIVE_IDLE_SECONDS (closed,
    updated, or put away). True when one ended, so the start can try again.

    A paused session is held for the pause limit so a person can come back to
    it. Someone starting a channel that needs that tuner is here now."""
    try:
        boxes = {str(b["id"]) for b, _, _ in tuner._carry(tuner.allowed_boxes(), str(vcn))[0]}
    except tuner.TunerError:
        return False
    quiet = int(time.time()) - LIVE_IDLE_SECONDS
    with _lock:
        for rec in db.query("SELECT * FROM recordings WHERE kind = 'live' "
                            "AND live_source IS NULL AND state IN ('scheduled', 'recording') "
                            "AND COALESCE(watched_at, 0) < ? ORDER BY watched_at", (quiet,)):
            if rec["id"] in _kept or str(rec["tuner_box"] or "") not in boxes:
                continue
            if _live_seen.get(rec["id"], 0) >= quiet:
                continue
            log.info("live %s on %s: paused and quiet, its tuner goes to %s",
                     rec["id"], rec["channel_vcn"], vcn)
            _end_live(rec, WHY_RECLAIMED, force=True)
            break
        else:
            return False
    # The tuner says it is free a moment after its stream closes (a real box
    # and the test tuner both): the start waits for that, not a refusal.
    end = time.monotonic() + RECLAIM_WAIT_SECONDS
    while time.monotonic() < end:
        try:
            if not _no_room_for_live(str(vcn)):
                break
        except tuner.TunerError:
            pass
        time.sleep(0.25)
    return True


def _held_by_others(rec_id: int, who: str | None) -> bool:
    """Drop `who` from the row's holders. True while another device that
    joined the row still watches it: its keepalive is not stale by the same
    rule the idle check uses."""
    holders = _holders.get(rec_id)
    if not who or not holders:
        return False
    holders.pop(who, None)
    idle = (max(LIVE_IDLE_SECONDS, pause_limit())
            if _live_paused.get(rec_id, True) else LIVE_IDLE_SECONDS)
    fresh = int(time.time()) - idle
    for k in [k for k, at in holders.items() if at < fresh]:
        holders.pop(k, None)
    return bool(holders)


def stop_live(rec_id: int, who: str | None = None) -> None:
    """A player closed. The session ends now, and its tuner is free, unless
    another device joined it at the same size and still watches it. `who`
    is the device that closed (None: an old caller, which ends it)."""
    with _lock:
        rec = get(rec_id)
        if rec and rec["kind"] == "live":
            if who:
                _claims.get(rec_id, {}).pop(who, None)    # every tile of it closed
            if _held_by_others(rec_id, who):
                return
            _end_live(rec)


# A player names each live start with a token of its own, so it can take the
# start back when it leaves before the answer comes (POST /api/tv/live/cancel).
# Keyed by (device, token), so one device's cancel never reaches another's.
# key -> (row the start made, or None for a start that made none or failed,
# when); key -> when it was canceled first.
_start_rows: dict[tuple[str, str], tuple[int | None, float]] = {}
_start_canceled: dict[tuple[str, str], float] = {}
START_TOKEN_SECONDS = 120
START_TOKENS_MAX = 1000
# Live rows a second start joined: a cancel by the first never ends them.
_joined: set[int] = set()
# The devices watching each live row: row id -> {device key: last heard}.
# Two devices on one channel at one size share a row; one's stop leaves it
# to the other.
_holders: dict[int, dict[str, int]] = {}
# How many starts each device has on a live row (two tiles of one device can
# share it): a canceled one lets go only when it was the device's last.
_claims: dict[int, dict[str, int]] = {}


def _claim(rec_id: int, who: str | None) -> None:
    if who:
        c = _claims.setdefault(rec_id, {})
        c[who] = c.get(who, 0) + 1


def _let_go(rec_id: int, who: str | None) -> None:
    """A canceled start of `who` on a row another start joined. The device
    lets go after its last start there, and the row ends once nobody who
    holds it still watches; else it would sit with no owner until the pause
    limit (review of 1.5.99)."""
    rec = get(rec_id)
    if not rec or rec["kind"] != "live" or who is None:
        return
    c = _claims.get(rec_id, {})
    left = c.get(who, 1) - 1
    if left > 0:
        c[who] = left
        return
    c.pop(who, None)
    if not _held_by_others(rec_id, who):
        _end_live(rec)


def _prune_start_tokens() -> None:
    old = time.monotonic() - START_TOKEN_SECONDS
    for d in (_start_rows, _start_canceled):
        for k in [k for k, v in d.items() if (v[1] if isinstance(v, tuple) else v) < old]:
            d.pop(k, None)
        while len(d) > START_TOKENS_MAX:    # oldest first: dicts keep insert order
            d.pop(next(iter(d)))


def _end_own_start(rec_id: int, who: str | None = None) -> None:
    """End a row a canceled start made, unless another player joined it."""
    rec = get(rec_id)
    if not rec or rec["kind"] != "live":
        return
    if rec_id in _joined:
        _let_go(rec_id, who)
        return
    _end_live(rec)


def live_start_landed(token: str, made: list[int], who: str | None = None,
                      ok: bool = True, row: int | None = None) -> bool:
    """A start named `token` from device `who` has its answer. True when its
    player already canceled it: the row it made is gone (a joined one stays).
    A start that failed (`ok` False) settles its token too, so neither its
    cancel nor a later one is left waiting, and a row it made is ended."""
    key = (who or "", token)
    # The row this start ended on: one it made (the last, after a retry that
    # ended the first) or one it joined (`row`, with `made` empty).
    mine = made[-1] if made else None
    got = mine if mine is not None else (row if ok else None)
    with _lock:
        if _start_canceled.pop(key, None) is not None:
            if mine is not None:
                _end_own_start(mine, who)
            elif got is not None:
                _let_go(got, who)
            return True
        if mine is not None and not ok:
            _end_own_start(mine, who)
        _start_rows[key] = (got if ok else None, time.monotonic(), mine is None)
        _prune_start_tokens()
        return False


def cancel_live_start(token: str, who: str | None = None) -> None:
    """The player on device `who` left before its start named `token`
    played. A row that start made goes now; a start still under way is
    ended when it lands; a start that already failed needs nothing."""
    key = (who or "", token)
    with _lock:
        got = _start_rows.pop(key, None)
        if got:
            if got[0] is not None:
                if got[2]:
                    _let_go(got[0], who)    # a join: only this device lets go
                else:
                    _end_own_start(got[0], who)
        else:
            _start_canceled[key] = time.monotonic()
        _prune_start_tokens()


# Live sessions nobody watches whose capture is kept for their followers
# (second sizes of the channel). Each ends when its last follower does.
_kept: set[int] = set()


# Why the server ended a live session, kept a while so its player can say so:
# row id -> (the words, when).
_ended_why: dict[int, tuple[str, int]] = {}
ENDED_WHY_SECONDS = 600
WHY_IDLE = "Ended: nobody was watching it."
WHY_LONG = "Ended: live TV stops after 12 hours."


def _why_recording(title: str | None) -> str:
    return f"Ended: a recording of {title or 'another channel'} needed this tuner."


SOURCE_WAIT_NOTE = ("The channel stopped sending. CouchElephant keeps trying "
                    "and plays it again as soon as it comes back.")


def source_wait(rec_id: int) -> int:
    """How long this live session or recording's source has sent nothing,
    in seconds, once that passes SOURCE_WAIT_SECONDS; else 0. Players show
    SOURCE_WAIT_NOTE while it is not 0 and never give up on the stream."""
    job = _jobs.get(rec_id)
    while job is not None and job.capture is None and job.source is not None:
        job = job.source
    cap = job.capture if job is not None and job.capturing else None
    if not isinstance(cap, Capture):
        return 0                # none, or a Plex recording followed, not tuned
    quiet = cap.quiet_for()
    return quiet if quiet >= SOURCE_WAIT_SECONDS else 0


def ended_why(rec_id: int) -> str | None:
    """The words for a live session the server ended in the last ten minutes."""
    got = _ended_why.get(rec_id)
    if not got:
        return None
    if got[1] < int(time.time()) - ENDED_WHY_SECONDS:
        _ended_why.pop(rec_id, None)
        return None
    return got[0]


def _followers(rec_id: int) -> list:
    return db.query("SELECT * FROM recordings WHERE kind = 'live' AND live_source = ?",
                    (rec_id,))


_ending: set[int] = set()


def _end_live(rec, why: str | None = None, force: bool = False):
    """A live session leaves nothing behind: no row, no files. `why` is kept
    for its player when the server ended it.

    A session whose capture other sizes follow is kept instead (its own copy
    stops), unless `force`, which ends the followers with it."""
    now = int(time.time())
    for old in [k for k, (_, at) in _ended_why.items() if at < now - ENDED_WHY_SECONDS]:
        _ended_why.pop(old, None)
    followers = _followers(rec["id"])
    if followers and not force:
        job = _jobs.get(rec["id"])
        if job and job.converter:
            job.converter.stop()
            job.converter = None
        shutil.rmtree(view_dir(rec["uid"]), ignore_errors=True)
        forget_view(rec["uid"])
        _live_paused.pop(rec["id"], None)
        _live_seen.pop(rec["id"], None)
        _holders.pop(rec["id"], None)
        _claims.pop(rec["id"], None)
        _kept.add(rec["id"])
        if why:
            _ended_why[rec["id"]] = (why, now)
        return
    _ending.add(rec["id"])
    try:
        for f in followers:
            _end_live(f, why, force=True)
        with db.tx() as c:
            c.execute("DELETE FROM recordings WHERE id = ?", (rec["id"],))
    finally:
        _ending.discard(rec["id"])
    _kept.discard(rec["id"])
    _joined.discard(rec["id"])
    _holders.pop(rec["id"], None)
    _claims.pop(rec["id"], None)
    _live_paused.pop(rec["id"], None)
    _live_seen.pop(rec["id"], None)
    if why:
        _ended_why[rec["id"]] = (why, now)
    job = _jobs.pop(rec["id"], None)
    if job:
        job.stop()
    shutil.rmtree(rec_dir(rec["uid"]), ignore_errors=True)
    forget_wall_times(rec["uid"])
    source = rec["live_source"]
    if source in _kept and source not in _ending and not _followers(source):
        held = get(source)
        if held:
            _end_live(held, why, force=True)


def _give_up_on_missed(now):
    """Whatever is past its end without a job is over, one way or the other.

    This is also what settles a restart: a row left 'recording' by a process
    that died has its broadcast file on disk, and is finished, not failed.
    """
    rows = db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' "
        "AND recorded_by = 'couchelephant' "
        "AND state IN ('scheduled', 'recording') AND stops_at <= ?", (now,))
    for rec in rows:
        if rec["id"] in _jobs:
            continue
        try:
            size = os.path.getsize(broadcast_path(rec["uid"]))
        except OSError:
            size = 0
        if size:
            _set(rec["id"], state="finished", ended_at=rec["stops_at"], bytes=size)
        else:
            _set(rec["id"], state="failed", ended_at=now,
                 error=rec["error"] or "The recording never started.")


def ensure_view(rec, src: str | None = None) -> None:
    """Make sure a viewing copy exists or is being made for a recording that
    is no longer being captured: after a restart, or after its copy was tidied
    away. `src` is the file to read when the broadcast file has gone to Plex."""
    with _lock:
        if rec["id"] in _jobs:
            return
        # A recording in Plex is not converted whole: its segments are made
        # when a player asks for them (ondemand.py).
        if rec["state"] == "in_plex" or (
                rec["library_path"] and os.path.isfile(rec["library_path"])):
            return
        if view_info(rec["uid"])["complete"]:
            return
        src = src or broadcast_path(rec["uid"])
        if not os.path.exists(src):
            return
        job = Job(rec)
        _jobs[rec["id"]] = job
        job.start_converter(src)


def start_follow(rec, follower) -> None:
    """Start a Job whose capture is a Plex follower, plus its viewing converter."""
    with _lock:
        if rec["id"] in _jobs:
            return
        job = Job(rec)
        job.capture = follower
        job.capturing = True
        _jobs[rec["id"]] = job
        follower.start()
        job.start_converter()


def follow_done(rec_id: int, state: str) -> None:
    """Drain the follower, close the capture, and mark the copy finished."""
    with _lock:
        job = _jobs.get(rec_id)
        cap = job.capture if job else None
        if job and job.capturing:
            job.stop_capture()
        rec = get(rec_id)
        if not rec or rec["state"] != "recording":
            return
        got = cap.bytes if cap else 0
        copy_state = ("incomplete"
                      if state == "incomplete" or getattr(cap, "state", None) == "incomplete"
                      else "complete")
        _set(rec_id, state="finished", ended_at=int(time.time()),
             bytes=max(got, rec["bytes"] or 0), plex_copy_state=copy_state, error=None)


def stop_follow(rec_id: int, copy_state: str = "no_room") -> None:
    """Stop a running Plex follower without draining and keep the row recording."""
    with _lock:
        job = _jobs.pop(rec_id, None)
        cap = job.capture if job else None
        if job:
            job.stop_capture(drain=False)
            if job.converter:
                job.converter.stop()
        rec = get(rec_id)
        if not rec or rec["state"] != "recording":
            return
        got = cap.bytes if cap else 0
        _set(rec_id, bytes=max(got, rec["bytes"] or 0), plex_copy_state=copy_state)


def busy(rec_id: int) -> bool:
    """Is a worker of ours running for this recording right now?"""
    with _lock:
        return rec_id in _jobs


def shutdown() -> None:
    """Stop every worker. For tests, and for a clean exit."""
    from . import ondemand
    ondemand.shutdown()
    with _lock:
        for job in _jobs.values():
            job.stop()
        _jobs.clear()
        _kept.clear()
        _joined.clear()
        _holders.clear()
        _claims.clear()
        _live_paused.clear()
        _live_seen.clear()
        _ending.clear()
        _start_rows.clear()
        _start_canceled.clear()
        _refused_live.clear()
        _ended_why.clear()
