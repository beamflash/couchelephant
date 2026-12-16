"""Finding the ad breaks in a recording, so a player can offer to skip them.

comskip reads the broadcast file and writes where each break starts and ends.
Two settings, both on unless turned off:

- `adskip_live`: while a recording or a live channel is still being made,
  comskip follows the growing file. A break is shown only once it ended a
  minute or more behind the point comskip has reached, because comskip still
  moves a break near that point. Tested on a real episode: the live run first
  had a break as 14:46 to 16:01, and the finished run as 12:01 to 16:01. A
  break shown too short skips less, never part of the program.
- `adskip_final`: once a recording has ended, its breaks are worked out from
  the whole file. A live run that reaches the end of a recording writes the
  same answer, so then nothing is scanned twice.

Nothing ever skips on its own. A player shows a Skip button inside a break,
and a break found wrongly costs one press.

The times are seconds from the start of the broadcast file. The copy a player
watches is made from the same file from its first byte, so they match.
"""
import logging
import os
import re
import shutil
import subprocess
import threading
import time

from . import db, paths, recorder

log = logging.getLogger("couchelephant.adskip")

COMSKIP = paths.tool("comskip")
# A break must have ended this long before the point a live scan has reached
# before a player is shown it.
LIVE_SETTLE_SECONDS = 60
# A failed scan of a finished recording is tried again after this long, and
# not at all after this many failures.
RETRY_SECONDS = 3600
MAX_FAILS = 3
# A live scan that stops while its recording goes on (a tuner that dropped
# for longer than comskip waits) is started again, this many times.
LIVE_RESTARTS = 5
# Less than this and comskip has nothing to look at yet.
LIVE_START_BYTES = 2 * 1024 * 1024

# The detection settings that matched Plex's own ad markers to a tenth of a
# second on two recordings here (2026-11-17). detect_method 107 is the old 43
# plus fuzzy logic (+64): a syndicated show with 2-minute show segments lost
# two of five breaks without it (2026-12-07). Silence (+4) was tried and left
# out: it ended the first break ten seconds late, into the show. Scored
# against hand-checked breaks; tests/test_adskip.py pins the result.
DETECT_METHOD = 107
MIN_SHOW_SEGMENT_LENGTH = 250
_INI = f"""detect_method={DETECT_METHOD}
verbose=0
max_commercialbreak=600
min_commercialbreak=25
max_commercial_size=125
min_commercial_size=4
min_show_segment_length={MIN_SHOW_SEGMENT_LENGTH}
disable_heuristics=4
output_edl=1
output_default=0
output_txt=0
"""
# Live: keep reading the growing file. comskip waits four seconds for each
# retry at the end of the file, so 45 rides out three minutes of a tuner that
# dropped and came back; the recorder tries again every few seconds.
_LIVE_INI = _INI + """live_tv=1
live_tv_retries=45
"""

_PROGRESS = re.compile(r"(\d+):(\d\d):(\d\d) - \d+ frames")


def why_unavailable() -> str | None:
    if not shutil.which(COMSKIP):
        return "comskip is not installed in this container."
    return None


def available() -> bool:
    return why_unavailable() is None


def _on(key: str) -> bool:
    return (db.get_setting(key) or "1") == "1"


def live_on() -> bool:
    return _on("adskip_live")


def final_on() -> bool:
    return _on("adskip_final")


# ---------- one comskip run ----------

class Scan:
    def __init__(self, rec, src: str, live: bool):
        self.rec_id, self.live, self.src = rec["id"], live, src
        self.dir = os.path.join(recorder.rec_dir(rec["uid"]), "ads")
        # Only inside a folder that still exists: a live channel closed or a
        # recording deleted a moment ago must not have its folder made again.
        if not os.path.isdir(recorder.rec_dir(rec["uid"])):
            raise OSError(f"{recorder.rec_dir(rec['uid'])} is gone")
        os.makedirs(self.dir, exist_ok=True)
        stem = os.path.splitext(os.path.basename(src))[0]
        self.edl = os.path.join(self.dir, stem + ".edl")
        self.log_path = os.path.join(self.dir, "comskip.log")
        try:
            os.remove(self.edl)
        except OSError:
            pass
        ini = os.path.join(self.dir, "comskip.ini")
        with open(ini, "w") as f:
            f.write(_LIVE_INI if live else _INI)
        with open(self.log_path, "wb") as out:
            # Last in line for the processor: the recording and the copy
            # people watch come first.
            self.proc = subprocess.Popen(
                ["nice", "-n", "19", COMSKIP, f"--ini={ini}", f"--output={self.dir}", src],
                stdout=out, stderr=subprocess.STDOUT, cwd=self.dir)

    def running(self) -> bool:
        return self.proc.poll() is None

    def succeeded(self) -> bool:
        """comskip on Linux exits 0 when it found ads and 1 when it found
        none (`exit(!result)` in its source). Both are a finished scan; a
        program with no ads is an answer, not a failure."""
        code = self.proc.returncode
        if code == 0:
            return True
        if code == 1:
            try:
                with open(self.log_path, "rb") as f:
                    f.seek(max(0, os.path.getsize(self.log_path) - 4096))
                    return b"Commercials were not found" in f.read()
            except OSError:
                return False
        return False

    def breaks(self) -> list[tuple[float, float]]:
        return read_edl(self.edl)

    def reached(self) -> float:
        """How far into the file comskip has got, in seconds."""
        try:
            with open(self.log_path, "rb") as f:
                f.seek(max(0, os.path.getsize(self.log_path) - 4096))
                tail = f.read().decode("utf-8", "replace")
        except OSError:
            return 0.0
        found = _PROGRESS.findall(tail)
        if not found:
            return 0.0
        h, m, s = found[-1]
        return int(h) * 3600 + int(m) * 60 + int(s)

    def stop(self):
        if self.running():
            self.proc.kill()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass


def read_edl(path: str) -> list[tuple[float, float]]:
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    try:
                        start, end = float(parts[0]), float(parts[1])
                    except ValueError:
                        continue
                    if end > start:
                        out.append((round(start, 2), round(end, 2)))
    except OSError:
        pass
    return out


# ---------- the rows ----------

# Short breaks or brief program bumps inside a commercial block are merged
# when the gap between them is at most this many seconds.
MERGE_GAP_SECONDS: float = 15.0


def merge_breaks(
    breaks: list[tuple[float, float]],
    min_gap_s: float = MERGE_GAP_SECONDS,
) -> list[tuple[float, float]]:
    """Sort breaks, drop invalid ones, and merge overlapping or short-gap splits."""
    cleaned = sorted(
        pair for pair in ((round(float(s), 2), round(float(e), 2)) for s, e in breaks)
        if pair[1] > pair[0]
    )
    if not cleaned:
        return []
    merged = [cleaned[0]]
    for s, e in cleaned[1:]:
        cur_s, cur_e = merged[-1]
        if s <= cur_e + min_gap_s:
            merged[-1] = (cur_s, max(cur_e, e))
        else:
            merged.append((s, e))
    return merged


def _store_live(rec_id: int, breaks, edge: float) -> None:
    """Breaks from a scan still following the file. Rows this scan has not
    reached yet (starting past `edge`) are kept: a scan started again (after a
    tuner dropped, or a restart) reads from the beginning, and the breaks shown
    before must not vanish while it catches up."""
    from . import advision

    ai_edge = advision.live_frontier(rec_id)
    ai_rows = [
        (float(r["start_s"]), float(r["end_s"]))
        for r in db.query(
            "SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? "
            "AND source = 'ai' ORDER BY start_s",
            (rec_id,),
        )
    ]
    kept = [
        (float(r["start_s"]), float(r["end_s"]))
        for r in db.query(
            "SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? "
            "AND start_s > ? AND COALESCE(source, 'comskip') != 'ai'",
            (rec_id, edge),
        )
    ]
    comskip_breaks = merge_breaks(list(breaks) + kept)
    if ai_rows or ai_edge > 0:
        # The AI's answer replaces the standard detector's only where an AI
        # check finished. Where it failed, the standard breaks are kept (a
        # failed check once wiped them, and Skip ad vanished, 2026-12-16).
        done, failed = advision.checked_windows(rec_id)

        def inside(s, wins):
            return any(ws <= s < we for ws, we in wins)
        comskip_kept = [(s, e) for s, e in comskip_breaks
                        if not inside(s, done) and (inside(s, failed) or s >= ai_edge)]
        with db.tx() as c:
            c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
            c.executemany(
                "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                "VALUES (?, ?, ?, 0, 'ai')",
                [(rec_id, s, e) for s, e in ai_rows],
            )
            c.executemany(
                "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) "
                "VALUES (?, ?, ?, 0, 'comskip')",
                [(rec_id, s, e) for s, e in comskip_kept],
            )
        return
    _store(rec_id, comskip_breaks, final=False)


def _store_with_sources(
    rec_id: int, typed_breaks: list[tuple[float, float, str]], *, final: bool
) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final, source) VALUES (?, ?, ?, ?, ?)",
            [(rec_id, s, e, 1 if final else 0, src) for s, e, src in typed_breaks],
        )


def _store(rec_id: int, breaks, final: bool, source: str = "comskip") -> None:
    _store_with_sources(rec_id, [(s, e, source) for s, e in breaks], final=final)


def breaks_for(rec) -> dict:
    """What a player needs: the breaks to offer a Skip button in, and whether
    more may still come."""
    growing = rec["state"] in ("scheduled", "recording")
    shown = live_on() if growing else final_on()
    rows = db.query("SELECT start_s, end_s, final, COALESCE(source, 'comskip') AS source "
                    "FROM ad_breaks WHERE recording_id = ? "
                    "ORDER BY start_s", (rec["id"],)) if shown else []
    if growing:
        # A break is offered only whole: every ad in it found, the show back,
        # and its end known. With AI checks on, only the AI says so: the
        # standard detector often ends a break one ad early (3:57 against the
        # real 4:26, 2026-12-16), so its breaks show only where an AI check
        # failed. An AI break must end well before how far the AI has
        # checked, so the show is seen running after it.
        from . import advision
        edge = advision.live_frontier(rec["id"]) - advision.OPEN_EDGE_S
        if advision.live_checks_on():
            _, failed = advision.checked_windows(rec["id"])
            rows = [r for r in rows
                    if (r["source"] == "ai" and r["end_s"] <= edge)
                    or (r["source"] != "ai" and any(ws <= r["start_s"] < we for ws, we in failed))]
    # A sports broadcast opens on its team intro, which comskip reads as an
    # ad because it has no program before it (a 0 to 188 s "break" found on
    # a football game). A real break never starts on the first second of a
    # game, so one that does is not offered. Kept in the table, only unshown.
    if rec["section"] == "sports":
        rows = [r for r in rows if r["start_s"] >= 1]
    return {"ok": True,
            "breaks": [{"start": r["start_s"], "end": r["end_s"]} for r in rows],
            "final": rec["ads_final"] == 1,
            "growing": growing,
            # Skip every break with no button press (Settings, Commercials).
            "auto": db.get_setting("adskip_auto") == "1"}


# ---------- the loop ----------

_scans: dict[int, Scan] = {}
_restarts: dict[int, int] = {}
_lock = threading.RLock()


def tick(now: int | None = None) -> None:
    """Called with the recorder's loop, every few seconds."""
    now = now or int(time.time())
    if available():
        with _lock:
            _forget_gone()
            _follow_running(now)
            if live_on():
                _start_live()
            if final_on():
                _start_final(now)
    try:
        from . import advision
        advision.tick(now)
    except Exception:  # noqa: BLE001
        log.exception("advision tick failed")


def _forget_gone():
    """A live channel that closed, or a recording deleted: its scan and rows go."""
    with db.tx() as c:
        c.execute("DELETE FROM ad_breaks WHERE recording_id NOT IN (SELECT id FROM recordings)")
    for rec_id in list(_scans):
        if not recorder.get(rec_id):
            _scans.pop(rec_id).stop()
    for rec_id in list(_restarts):
        if not recorder.get(rec_id):
            _restarts.pop(rec_id, None)


def _follow_running(now):
    for rec_id, scan in list(_scans.items()):
        rec = recorder.get(rec_id)
        if not rec:
            _scans.pop(rec_id).stop()
            continue
        growing = rec["state"] in ("scheduled", "recording")
        if scan.live and not live_on() or not scan.live and not final_on():
            # Turned off: stop now, and keep what was found.
            scan.stop()
            _scans.pop(rec_id)
            continue
        if scan.running():
            if scan.live:
                edge = scan.reached() - LIVE_SETTLE_SECONDS
                _store_live(rec_id, [(s, e) for s, e in scan.breaks() if e <= edge], edge)
            continue
        _scans.pop(rec_id)
        ok = scan.succeeded()
        if scan.live and growing:
            # comskip took a pause in the stream for the end. Again from the
            # start, which takes it a minute or two to catch up.
            _restarts[rec_id] = _restarts.get(rec_id, 0) + 1
            continue
        if ok and rec["kind"] == "recording":
            ai_row = db.one("SELECT ads_ai_state FROM recordings WHERE id = ?", (rec_id,))
            if not ai_row or ai_row["ads_ai_state"] != "done":
                _store(rec_id, merge_breaks(scan.breaks()), final=True)
                from . import adrecon
                if adrecon.enabled() and adrecon.has_signatures():
                    adrecon.queue_refine(rec_id)
            recorder._set(rec_id, ads_final=1, ads_tried_at=now)
            _restarts.pop(rec_id, None)
        elif not ok and not scan.live:
            fails = (rec["ads_fails"] or 0) + 1
            log.warning("comskip failed on recording %s (%s of %s)", rec_id, fails, MAX_FAILS)
            recorder._set(rec_id, ads_fails=fails, ads_tried_at=now)


def _start_live():
    for rec in db.query("SELECT * FROM recordings WHERE state = 'recording' "
                        "AND (bytes IS NULL OR bytes >= ?)", (LIVE_START_BYTES,)):
        if rec["id"] in _scans or _restarts.get(rec["id"], 0) >= LIVE_RESTARTS:
            continue
        src = recorder.broadcast_path(rec["uid"])
        if not os.path.exists(src) or os.path.getsize(src) < LIVE_START_BYTES:
            continue
        try:
            _scans[rec["id"]] = Scan(rec, src, live=True)
        except OSError as e:
            log.warning("could not start comskip on recording %s: %s", rec["id"], e)
            _restarts[rec["id"]] = LIVE_RESTARTS


def _start_final(now):
    """One finished recording at a time: the processor has better things to do."""
    if any(not s.live for s in _scans.values()):
        return
    from . import advision
    for rec in db.query(
            "SELECT * FROM recordings WHERE kind = 'recording' "
            "AND state IN ('finished', 'moving', 'in_plex') "
            "AND COALESCE(ads_final, 0) = 0 AND COALESCE(ads_fails, 0) < ? "
            "AND COALESCE(ads_tried_at, 0) <= ? "
            "AND COALESCE(ads_ai_state, '') != 'done' "
            "ORDER BY ended_at",
            (MAX_FAILS, now - RETRY_SECONDS)):
        if rec["id"] in _scans or advision.busy(rec["id"]):
            continue
        src = (rec["plex_path"] or ""
               if rec["recorded_by"] == "plex" and rec["state"] == "in_plex"
               else recorder.broadcast_path(rec["uid"]))
        if not os.path.exists(src):
            src = rec["library_path"] or rec["plex_path"] or ""
        if not src or not os.path.exists(src):
            # Nothing left to read. Not a failure to try again.
            recorder._set(rec["id"], ads_final=-1)
            continue
        try:
            _scans[rec["id"]] = Scan(rec, src, live=False)
        except OSError as e:
            recorder._set(rec["id"], ads_fails=(rec["ads_fails"] or 0) + 1, ads_tried_at=now)
            log.warning("could not start comskip on recording %s: %s", rec["id"], e)
        return


def shutdown() -> None:
    with _lock:
        for scan in _scans.values():
            scan.stop()
        _scans.clear()
    from . import advision
    advision.shutdown()
