"""Segments made when a player asks for them.

A recording that is in Plex has its viewing copy tidied away after a while. A
game of four hours cannot be converted whole before it can be watched, and a
player cannot seek to a place the copy does not have yet. So for such a
recording the server lists EVERY segment for the whole duration in one VOD
playlist, and makes a segment only when it is asked for, the way Plex and
Jellyfin do.

Each ffmpeg ("run") starts at the asked-for segment and goes on ahead of the
player. Several people can watch one recording at different places, so a
recording may have a few runs (MAX_RUNS), each covering the place its viewer
is at. A request is served by the run that covers it, or starts a new one; the
least recently asked run is stopped when there are too many. A run that gets
far ahead of its viewer is paused (SIGSTOP), not killed, and goes on when the
viewer catches up, so the only places two runs meet are seeks. It is stopped
when nobody has asked for a while.

Every run puts segment N at the same time stamps (-ss with
-output_ts_offset), so segments made by different runs join without a jump.
The segments are kept in rec_dir/od, apart from the viewing copy.
"""
import ctypes
import itertools
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time

from . import db, recorder

log = logging.getLogger("couchelephant.ondemand")

SEG = recorder.SEGMENT_SECONDS
# How long a request waits for its segment.
WAIT_SECONDS = 20
# A running ffmpeg covers a request this many segments ahead of what it has
# made; further than that a new one is started at the request.
AHEAD = 8
# Several viewers of one recording, each with an ffmpeg.
MAX_RUNS = 3
# A run is paused this far (in segments) ahead of its viewer, and goes on when
# the viewer is this close (a player buffers about a minute).
PAUSE_AT = 15
RESUME_AT = 8
# Stopped when nobody asked for this long.
IDLE_SECONDS = 60
# A source that cannot be made into segments is not tried again for this long.
FAIL_SECONDS = 30
# A request whose run was stopped under it starts again this many times.
RESTARTS = 2
LOG_CAP = 200_000

_SEGMENT = re.compile(r"seg[0-9]{5}\.ts")
_CHIP = re.compile(r"vaapi|/dev/dri|hwupload|libva|device creation", re.I)
# What is written in od/encoder with the encoder's name. Raised when the way
# segments are made changes, so folders made the old way are cleared.
ENC_VERSION = 3
# A source whose first picture starts this long after the file does.
TS_ROOM = recorder.TS_ROOM


def od_dir(uid: str) -> str:
    return os.path.join(recorder.rec_dir(uid), "od")


def _write(uid: str, name: str, text: str):
    """A small answer cached in od/, whole or not at all: another request
    reading it at the wrong moment must never find it empty."""
    os.makedirs(od_dir(uid), exist_ok=True)
    path = os.path.join(od_dir(uid), name)
    part = f"{path}.{os.getpid()}.{threading.get_ident()}.part"
    with open(part, "w") as f:
        f.write(text)
    os.replace(part, path)


def _source(rec) -> str | None:
    if isinstance(rec, dict) and rec.get("_cut"):
        p = rec.get("plex_final_path")
        return p if p and os.path.exists(p) else None
    if rec["recorded_by"] == "plex" and rec["state"] == "in_plex":
        p = rec["plex_path"]
        return p if p and os.path.exists(p) else None
    for p in (rec["plex_path"], rec["library_path"]):
        if p and os.path.exists(p):
            return p
    # Only worked out when needed: a list asks this for thousands of rows.
    p = recorder.broadcast_path(rec["uid"])
    return p if os.path.exists(p) else None


# Where the next check_sources slice starts. Moved under its lock: the tidy
# thread moves it, and a test or a second pass may run beside it.
_checked_after = 0
_checked_lock = threading.Lock()
SOURCE_BATCH = 250


def _in_plex_after(after: int, batch: int) -> list:
    return db.query("SELECT * FROM recordings WHERE state = 'in_plex' AND id > ? "
                    "ORDER BY id LIMIT ?", (after, batch))


def _keep_found(rows) -> None:
    changed = []
    for r in rows:
        found = 1 if _source(r) else 0
        if r["source_found"] != found:
            changed.append((found, r["id"], r["plex_path"], r["library_path"]))
    if changed:
        # Only where the paths are still the ones looked at: a row whose path
        # changed meanwhile was set back to NULL (db trigger) and waits its turn.
        with db.tx() as c:
            c.executemany("UPDATE recordings SET source_found = ? WHERE id = ? "
                          "AND plex_path IS ? AND library_path IS ?", changed)


def check_sources(batch: int = SOURCE_BATCH) -> int:
    """Keep on each recording in Plex whether its file is there to play from
    (source_found), so a list of thousands asks no disk. A slice of rows per
    call, round and round, from the tidy thread. Returns rows looked at."""
    global _checked_after
    with _checked_lock:
        rows = _in_plex_after(_checked_after, batch)
        _checked_after = rows[-1]["id"] if len(rows) == batch else 0
    _keep_found(rows)
    return len(rows)


def check_all_sources() -> None:
    """Every recording in Plex once, for startup. Its own place in the list,
    so the tidy thread's is left alone."""
    after = 0
    while True:
        rows = _in_plex_after(after, SOURCE_BATCH)
        _keep_found(rows)
        if len(rows) < SOURCE_BATCH:
            return
        after = rows[-1]["id"]


def source_found(rec) -> bool:
    """_source, from the row when the loop has looked."""
    try:
        kept = rec["source_found"]
    except (IndexError, KeyError):
        kept = None
    return bool(_source(rec)) if kept is None else bool(kept)


def use(uid: str):
    """The recording row when its stream is made on demand: in Plex, nothing of
    ours converting it, no whole viewing copy, and a file to read from.
    Also serves a switched Plex row even while the copy's playlist remains,
    and a held row's `plex_cut_uid` from `plex_final_path`."""
    rec = db.one("SELECT * FROM recordings WHERE uid = ? OR plex_cut_uid = ?", (uid, uid))
    if not rec:
        return None
    if rec["plex_cut_uid"] == uid:
        if rec["recorded_by"] != "plex" or rec["plex_switch_state"] != "held":
            return None
        cut = dict(rec)
        cut["uid"] = uid
        cut["_cut"] = True
        return cut if _source(cut) else None
    if rec["recorded_by"] == "plex" and rec["state"] == "in_plex":
        if recorder.busy(rec["id"]) or not _source(rec):
            return None
        return rec
    if (not (rec["state"] == "in_plex"
             or (rec["state"] == "finished" and rec["library_path"]))
            or recorder.busy(rec["id"])
            or recorder.view_info(uid)["complete"] or not _source(rec)):
        return None
    return rec


def cached_duration(uid: str) -> float | None:
    return recorder.od_seconds(uid)


def duration(rec) -> float | None:
    d = cached_duration(rec["uid"])
    if d:
        return d
    src = _source(rec)
    if not src:
        return None
    try:
        r = subprocess.run([recorder.FFPROBE, "-v", "error", "-show_entries",
                            "format=duration", "-of", "default=nw=1:nk=1", src],
                           capture_output=True, text=True, timeout=60)
        d = float(r.stdout.strip().splitlines()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    _write(rec["uid"], "duration", str(d))
    # Kept on the row too, so a list never opens this file.
    recorder.od_seconds_changed(rec["uid"], float(str(d)))
    return d


def start_offset(rec, src: str) -> float:
    """How long after the start of the file its first PICTURE comes (sound
    that leads the picture makes this more than 0). A run from the start counts
    time from the picture and a run after a seek from the seek point, so this
    is what makes them cut at the same pictures. Cached beside the duration."""
    mark = os.path.join(od_dir(rec["uid"]), "v0")
    try:
        with open(mark) as f:
            return float(f.read())
    except (OSError, ValueError):
        pass
    v0 = 0.0
    try:
        def get(*a):
            r = subprocess.run([recorder.FFPROBE, "-v", "error", *a, src],
                               capture_output=True, text=True, timeout=60)
            return float(r.stdout.split()[0])
        v0 = max(0.0, get("-select_streams", "v:0", "-show_entries", "stream=start_time",
                          "-of", "default=nw=1:nk=1")
                 - get("-show_entries", "format=start_time", "-of", "default=nw=1:nk=1"))
    except (ValueError, IndexError):
        # "N/A": the file does not say. Settled as 0, and not asked again.
        v0 = 0.0
    except (OSError, subprocess.SubprocessError):
        return 0.0
    _write(rec["uid"], "v0", f"{v0:.6f}")
    return v0


def surround(rec, src: str) -> bool:
    """Whether segments carry the broadcast's own sound beside the stereo
    (recorder.SURROUND). Asked once and cached beside v0, so every run of one
    recording makes the same tracks."""
    mark = os.path.join(od_dir(rec["uid"]), "audio")
    try:
        with open(mark) as f:
            return f.read().strip() in recorder.SURROUND
    except OSError:
        pass
    # Cached whatever it says, "none" included: a later, different answer
    # would make segments with other tracks beside the ones already made.
    codec = recorder.audio_codec(src) or "none"
    _write(rec["uid"], "audio", codec)
    return codec in recorder.SURROUND


def playlist(rec, start0: bool = False, at: float | None = None,
             epoch: int | None = None) -> str | None:
    """A VOD playlist of every segment, so a player can go anywhere at once."""
    d = duration(rec)
    if not d:
        return None
    if epoch is None:
        raw_epoch = rec["source_epoch"] if "source_epoch" in rec.keys() else 0
        epoch = int(raw_epoch or 0)
    count = int(-(-d // SEG))
    out = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{SEG + 1}",
           "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD",
           "#EXT-X-INDEPENDENT-SEGMENTS"]
    if start0:
        out.append("#EXT-X-START:TIME-OFFSET=0,PRECISE=YES")
    elif at is not None and 0 < at < d:
        out.append(f"#EXT-X-START:TIME-OFFSET={at:.3f},PRECISE=YES")
    for i in range(count):
        length = min(SEG, d - i * SEG)
        # The version and epoch on the address: a player keeps a segment for a day,
        # and one made the old way or from an old source must not join new ones.
        out += [f"#EXTINF:{length:.6f},", f"seg{i:05d}.ts?v={ENC_VERSION}&e={epoch}"]
    out.append("#EXT-X-ENDLIST")
    return "\n".join(out) + "\n"


# ---------- runs ----------

class _Run:
    def __init__(self, uid, proc, start, enc, slot, log_path, log_from, seq=0, src=""):
        self.uid, self.proc, self.start, self.enc = uid, proc, start, enc
        self.slot, self.log_path, self.log_from = slot, log_path, log_from
        self.src = src
        # Its own playlist, named for this run alone: a stopped run's slot is
        # reused at once, and two ffmpegs must never write one file.
        self.playlist = f"ff-{seq}.m3u8"
        self.spawned = time.time()
        self.last_ask = self.spawned
        self.asks: list[tuple[float, int]] = []
        self.done = start - 1          # the highest segment this run has made
        self.paused = False
        self.dead = False              # stopped by us
        self.handled = False           # its exit has been dealt with
        self.outcome = ""

    def segment_path(self, n: int) -> str:
        return os.path.join(od_dir(self.uid), f"seg{n:05d}.ts")

    def ask(self, n: int):
        now = time.time()
        self.last_ask = now
        self.asks = [(t, k) for t, k in self.asks if now - t < 30] + [(now, n)]

    @property
    def want(self) -> int:
        """How far on its viewers are: the furthest of the recent asks."""
        now = time.time()
        recent = [k for t, k in self.asks if now - t < 30]
        return max(recent) if recent else self.start

    def progress(self) -> int:
        """The highest segment this run made, from its own playlist: files
        another run made are not its progress."""
        try:
            with open(os.path.join(od_dir(self.uid), self.playlist)) as f:
                lines = f.read().split()
        except OSError:
            return self.done
        for line in lines:
            if _SEGMENT.fullmatch(line):
                self.done = max(self.done, int(line[3:8]))
        return self.done

    def covers(self, n: int) -> bool:
        return (not self.dead and self.proc.poll() is None
                and os.path.isdir(od_dir(self.uid))
                and self.start <= n <= self.progress() + AHEAD)

    def words(self) -> str:
        """What this run's ffmpeg said, last three lines."""
        try:
            with open(self.log_path, "rb") as f:
                f.seek(self.log_from)
                text = f.read().decode("utf-8", "replace")
        except OSError:
            return "no log"
        return " | ".join(text.strip().splitlines()[-3:])


_runs: dict[str, list[_Run]] = {}
_locks: dict[str, threading.RLock] = {}
_guard = threading.Lock()
_failed: dict[str, tuple[float, str]] = {}
_laced: dict[str, bool] = {}
_down = False
_seq = itertools.count(1)
# Sources the graphics chip failed on: they are made in software from then on.
_chip_bad: set[str] = set()
_watcher: threading.Thread | None = None


def _lock(uid: str) -> threading.RLock:
    with _guard:
        return _locks.setdefault(uid, threading.RLock())


def lock(uid: str) -> threading.RLock:
    """The recording's lock, for whoever must not race a viewer starting."""
    return _lock(uid)


def running(uid: str) -> bool:
    return any(r.proc.poll() is None for r in _runs.get(uid, []))


def allow():
    """For tests: spawning is allowed again after shutdown."""
    global _down
    _down = False
    _failed.clear()
    _chip_bad.clear()


try:
    # Looked up here, in the parent: nothing is loaded in the child.
    _PRCTL = ctypes.CDLL("libc.so.6", use_errno=True).prctl
except (OSError, AttributeError):
    _PRCTL = None


def _pdeath():
    # Dies with the process that started it, so a crash leaves no ffmpeg.
    if _PRCTL:
        _PRCTL(1, signal.SIGKILL)


# The parent-death signal fires when the THREAD that started the child ends,
# and request threads come and go, so every ffmpeg is started from one thread
# that stays.
_jobs: queue.Queue = queue.Queue()
_starter: threading.Thread | None = None


def _start_loop():
    while True:
        args, kwargs, box, done = _jobs.get()
        try:
            box.append(subprocess.Popen(args, **kwargs))
        except OSError as e:
            box.append(e)
        done.set()


def _popen(args, **kwargs) -> subprocess.Popen:
    global _starter
    with _guard:
        if _starter is None or not _starter.is_alive():
            _starter = threading.Thread(target=_start_loop, daemon=True)
            _starter.start()
    if sys.platform.startswith("linux") and _PRCTL:
        kwargs["preexec_fn"] = _pdeath
    box: list = []
    done = threading.Event()
    _jobs.put((args, kwargs, box, done))
    done.wait()
    if isinstance(box[0], Exception):
        raise box[0]
    return box[0]


def _kill(run: _Run):
    """Stops one run. Never called with a recording's lock held."""
    run.dead = True
    if run.proc.poll() is None:
        run.proc.kill()
        try:
            run.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    _forget_playlist(run)


def _forget_playlist(run: _Run):
    try:
        os.remove(os.path.join(od_dir(run.uid), run.playlist))
    except OSError:
        pass


def _laced_of(src: str) -> bool:
    if src not in _laced:
        _laced[src] = recorder.interlaced(src)
    return _laced[src]


def _open_log(uid: str, slot: int):
    path = os.path.join(od_dir(uid), f"ffmpeg-{slot}.log")
    try:
        if os.path.getsize(path) > LOG_CAP:
            os.replace(path, path + ".1")
    except OSError:
        pass
    return path


def _spawn(rec, n: int, enc: str, laced: bool, src: str, v0: float,
           surround: bool = False) -> _Run:
    """Called with the recording's lock held. A new ffmpeg at segment n."""
    uid = rec["uid"]
    os.makedirs(od_dir(uid), exist_ok=True)
    used = {r.slot for r in _runs.get(uid, []) if not r.dead}
    slot = next(i for i in range(MAX_RUNS + 2) if i not in used)
    path = _open_log(uid, slot)
    seq = next(_seq)
    with open(path, "ab") as logf:
        logf.write(f"--- start at segment {n} ---\n".encode())
        logf.flush()
        log_from = logf.tell()
        proc = _popen(recorder.convert_args(enc, od_dir(uid), laced, src=src, start_seg=n, v0=v0,
                                            playlist=f"ff-{seq}.m3u8", surround=surround),
                      stdin=subprocess.DEVNULL, stdout=logf, stderr=logf)
    run = _Run(uid, proc, n, enc, slot, path, log_from, seq, src)
    _runs.setdefault(uid, []).append(run)
    _start_watcher()
    return run


def _marker(uid: str) -> str:
    try:
        with open(os.path.join(od_dir(uid), "encoder")) as f:
            return f.read().strip()
    except OSError:
        return ""


def _current(uid: str) -> bool:
    """Segments in od/ were made the way this version makes them. Older ones
    are never served: they are cleared when the first new one is made, and
    one stream must not mix the two."""
    return _marker(uid).partition("/")[2] == str(ENC_VERSION)


def _has_segments(uid: str) -> bool:
    try:
        return any(_SEGMENT.fullmatch(n) for n in os.listdir(od_dir(uid)))
    except OSError:
        return False


def _choose_encoder(uid: str, src: str) -> str:
    """The encoder for this recording. It is one per recording: once its od/
    has segments made by one, that one is kept (mixing two in one stream shows
    as a jump at every join). A folder with no segments, or made the old way,
    takes what the machine would use now. Only a chip failure on this very
    source changes a recording that has segments."""
    want = "software" if src in _chip_bad else recorder.encoder()
    name, _, ver = _marker(uid).partition("/")
    if name in ("vaapi", "software") and ver == str(ENC_VERSION) and _has_segments(uid):
        if name == "vaapi" and src in _chip_bad:
            _switch_encoder(uid, f"vaapi/{ENC_VERSION}", "software")
            return "software"
        return name
    if _marker(uid) != f"{want}/{ENC_VERSION}":
        _switch_encoder(uid, _marker(uid), want)
    return want


def _switch_encoder(uid: str, old: str, new: str):
    """Stops the recording's runs, clears what they made and names the new
    encoder, all under the recording's lock and only when the marker still says
    `old` (a second request that read the same marker finds it changed and does
    nothing)."""
    with _lock(uid):
        if _marker(uid) != old:
            return
        for r in _runs.pop(uid, []):
            r.dead = True
            _kill(r)
        try:
            for name in os.listdir(od_dir(uid)):
                if _SEGMENT.fullmatch(name) or name.startswith("ff-"):
                    os.remove(os.path.join(od_dir(uid), name))
        except OSError:
            pass
        os.makedirs(od_dir(uid), exist_ok=True)
        with open(os.path.join(od_dir(uid), "encoder"), "w") as f:
            f.write(f"{new}/{ENC_VERSION}")


def _cover(uid: str, n: int) -> _Run | None:
    """The run that is closest behind n and will reach it."""
    best = None
    for r in _runs.get(uid, []):
        if r.covers(n) and (best is None or r.start > best.start):
            best = r
    return best


def _resume(run: _Run):
    if run.paused and run.proc.poll() is None:
        try:
            os.kill(run.proc.pid, signal.SIGCONT)
        except OSError:
            pass
    run.paused = False


def _touch(run: _Run, n: int):
    """A viewer asked for n. Called with the recording's lock held."""
    run.ask(n)
    if run.paused and run.progress() - n <= RESUME_AT:
        _resume(run)


class Ticket:
    """One request for one segment."""

    def __init__(self, rec, name: str, wait: float | None):
        self.rec, self.name = rec, name
        self.uid = rec["uid"]
        self.n = int(name[3:8])
        self.path = os.path.join(od_dir(self.uid), name)
        self.deadline = time.time() + (WAIT_SECONDS if wait is None else wait)
        self.run: _Run | None = None
        self.restarts = 0
        self.src = ""
        self.enc = ""
        self.laced = False
        self.v0 = 0.0
        self.surround = False


def _fail(uid: str, why: str):
    log.warning("no segments for %s: %s", uid, why)
    _failed[uid] = (time.time() + FAIL_SECONDS, why)


def _assign(t: Ticket) -> bool:
    """Gives the ticket the run that covers it, starting one if there is none.
    False when nothing can be started. A run that has to go for the new one
    is stopped before it starts."""
    t.run = None
    for _ in range(MAX_RUNS + 2):
        victims: list[_Run] = []
        with _lock(t.uid):
            run = _cover(t.uid, t.n)
            if run is None:
                if _down:
                    return False
                live = [r for r in _runs.get(t.uid, []) if not r.dead]
                while len(live) >= MAX_RUNS:
                    old = min(live, key=lambda r: r.last_ask)
                    live.remove(old)
                    old.dead = True
                    _runs[t.uid].remove(old)
                    victims.append(old)
                if not victims:
                    try:
                        run = _spawn(t.rec, t.n, t.enc, t.laced, t.src, t.v0,
                                     t.surround)
                    except OSError as e:
                        _fail(t.uid, f"ffmpeg did not start: {e}")
                        return False
            if run is not None:
                _touch(run, t.n)
                t.run = run
                return True
        for v in victims:
            _kill(v)
    return False


def begin(rec, name: str, wait: float | None = None) -> Ticket | None:
    """Starts getting a segment. May run probes, so not on the event loop."""
    t = Ticket(rec, name, wait)
    if os.path.exists(t.path) and _current(t.uid):
        with _lock(t.uid):
            run = _cover(t.uid, t.n)
            if run:
                _touch(run, t.n)
        return t
    if _down:
        return None
    gone = _failed.get(t.uid)
    if gone and time.time() < gone[0]:
        return None
    d = duration(rec)
    if not d or t.n >= int(-(-d // SEG)):
        return None
    src = _source(rec)
    if not src:
        _fail(t.uid, "the recording's file is not there")
        return None
    t.src = src
    t.v0 = start_offset(rec, src)
    t.surround = surround(rec, src)
    _prepare(t)
    return t if _assign(t) else None


def _prepare(t: Ticket):
    """The encoder for this ticket, and what must be known to use it."""
    t.enc = _choose_encoder(t.uid, t.src)
    t.laced = _laced_of(t.src) if t.enc == "vaapi" else False


READY, WAIT, FAIL, RESTART = "ready", "wait", "fail", "restart"


def _handle_exit(run: _Run) -> str:
    """A run's ffmpeg ended on its own. Deals with it once and says how:
    "ok" (reached the end), "chip" (the graphics chip failed), "killed" (by a
    signal, someone else's doing) or "failed"."""
    if run.handled:
        return run.outcome
    run.handled = True
    rc = run.proc.returncode
    if rc == 0:
        run.outcome = "ok"
    elif rc < 0:
        run.outcome = "killed"
        log.warning("ffmpeg for %s was stopped by signal %d", run.uid, -rc)
    else:
        said = run.words()
        if run.enc == "vaapi" and _CHIP.search(said):
            # The graphics chip failed on a real file: software from now on,
            # as the whole-copy path does.
            log.warning("hardware encoding failed for %s, using software for it: %s",
                        run.uid, said)
            _chip_bad.add(run.src)
            run.outcome = "chip"
        else:
            log.warning("ffmpeg failed for %s at segment %d: %s", run.uid, run.start, said)
            _fail(run.uid, said)
            run.outcome = "failed"
    return run.outcome


def poll(t: Ticket) -> str:
    """Where a request stands. Never blocks, and never does the slow part:
    RESTART says restart(t) is to be called, off the event loop."""
    if os.path.exists(t.path):
        return READY
    if time.time() >= t.deadline:
        return FAIL
    run = t.run
    if run is None:
        return FAIL
    if run.dead or run.proc.poll() is not None:
        if not run.dead and _handle_exit(run) in ("ok", "failed"):
            return FAIL
        if t.restarts >= RESTARTS or _down:
            return FAIL
        return RESTART
    lock = _lock(t.uid)
    if lock.acquire(blocking=False):
        try:
            _touch(run, t.n)
        finally:
            lock.release()
    return WAIT


def restart(t: Ticket) -> bool:
    """Starts again, here, after the run was stopped under the request
    (another viewer's seek, a chip failure). May be slow: off the event loop."""
    t.restarts += 1
    _prepare(t)
    return _assign(t)


def segment(rec, name: str, wait: float | None = None) -> str | None:
    """The path of a segment, made now if it is not there (blocking form)."""
    t = begin(rec, name, wait)
    if t is None:
        return None
    while True:
        how = poll(t)
        if how == READY:
            return t.path
        if how == FAIL:
            return t.path if os.path.exists(t.path) else None
        if how == RESTART and not restart(t):
            return None
        time.sleep(0.05)


def begin_request(uid: str, name: str) -> Ticket | None:
    """For a request: the recording row and the first step in one go."""
    rec = use(uid)
    return begin(rec, name) if rec else None


# ---------- the watcher ----------

def _met(r: _Run, runs: list[_Run]) -> bool:
    """Its next segment is already there, made by a newer run: they met, and
    this one has nothing left to do."""
    nxt = r.progress() + 1
    if not os.path.exists(r.segment_path(nxt)):
        return False
    return any(o is not r and not o.dead and o.start > r.start
               and o.start <= nxt <= o.progress() for o in runs)


def _watch():
    while True:
        time.sleep(0.5)
        now = time.time()
        victims: list[_Run] = []
        for uid in list(_runs):
            with _lock(uid):
                keep = []
                for r in _runs.get(uid, []):
                    if r.dead:
                        continue
                    if r.proc.poll() is not None:
                        _handle_exit(r)
                        _forget_playlist(r)
                        continue
                    if now - r.last_ask > IDLE_SECONDS or _met(r, _runs.get(uid, [])):
                        r.dead = True
                        victims.append(r)
                        continue
                    if not r.paused and r.progress() - r.want > PAUSE_AT:
                        try:
                            os.kill(r.proc.pid, signal.SIGSTOP)
                            r.paused = True
                        except OSError:
                            pass
                    keep.append(r)
                if keep:
                    _runs[uid] = keep
                else:
                    _runs.pop(uid, None)
        for v in victims:
            _kill(v)


def _start_watcher():
    global _watcher
    with _guard:
        if _watcher is None or not _watcher.is_alive():
            _watcher = threading.Thread(target=_watch, daemon=True)
            _watcher.start()


def forget(uid: str):
    """The recording is gone or made over: stop what runs for it."""
    with _lock(uid):
        victims = _runs.pop(uid, [])
        for r in victims:
            r.dead = True
    for v in victims:
        _kill(v)
    _failed.pop(uid, None)


def shutdown():
    global _down
    _down = True
    victims = []
    for uid in list(_runs):
        with _lock(uid):
            victims += _runs.pop(uid, [])
    for v in victims:
        v.dead = True
        _kill(v)
