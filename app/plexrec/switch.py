"""Settle a finished Plex recording onto Plex's final file or hold the copy.

When the final file matches the copy byte-for-byte (or there is no copy),
`settle` switches straight away. Otherwise it queues the pair on `Mapper`,
which builds a sound map one recording at a time: trusted maps switch and shift
ad breaks; untrusted maps hold the copy and retry at 1 hour, 24 hours, then stop.
"""
import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import uuid

from .. import db, ondemand, recorder
from ..plex import Plex
from . import audiomap, notices, rows

log = logging.getLogger(__name__)

STABLE_SECONDS = 120
HOLD_RETRY_SECONDS = 3600
RECHECK_SECONDS = 86400
_RETRY_DELAYS = (3600, 86400)
_NO_COPY = {"", "none", "off", "waiting", "looking", "no_room"}
_UNSET = object()
_BANNER_SWITCHED = "Plex finished recording. You are now watching Plex's saved copy."
_BANNER_REMOVED = " Plex removed the ad break you were in."


def _parse_stat(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else None
    except ValueError:
        return None


def _parse_map(raw: str | None) -> audiomap.AudioMap | None:
    if not raw:
        return None
    try:
        return audiomap.from_json(raw)
    except (ValueError, TypeError, KeyError):
        return None


def _file_stat_json(path: str, since: int, prev: dict | None = None) -> str | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    if (isinstance(prev, dict) and prev.get("size") == st.st_size
            and prev.get("mtime") == st.st_mtime and prev.get("since") is not None):
        since_val = int(prev["since"])
    else:
        since_val = since
    return json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": since_val})


def stable(rec, path: str, now: int) -> bool:
    """True once `path` has kept the same size and mtime for 120 s."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    prev = _parse_stat(rec["plex_final_stat"])
    if (isinstance(prev, dict) and prev.get("size") == st.st_size
            and prev.get("mtime") == st.st_mtime and prev.get("since") is not None):
        return now - int(prev["since"]) >= STABLE_SECONDS
    cols: dict = {
        "plex_final_stat": json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": now}),
    }
    if rec["state"] == "finished" and rec["plex_switch_state"] == "ready":
        cols["plex_map"] = None
        cols["plex_switch_state"] = ""
    recorder._set(rec["id"], **cols)
    return False


def _map_from_epoch(rec, seconds: float, client_epoch: int) -> tuple[float, bool] | None:
    """Map `seconds` from `client_epoch` into the row's current epoch, or None if current."""
    if client_epoch < 0 or (rec["recorded_by"] or "couchelephant") != "plex":
        return None
    current_epoch = int(rec["source_epoch"] or 0)
    if client_epoch >= current_epoch:
        return None
    if rec["state"] != "in_plex" or rec["plex_gone"]:
        return None
    pos = max(0.0, float(seconds))
    amap = _parse_map(rec["plex_map"])
    if amap is not None and amap.segments:
        return amap.forward(pos)
    return pos, False


def position_in(rec, seconds: float, client_epoch: int) -> float:
    """Map `seconds` from `client_epoch` into `rec`'s current timeline."""
    mapped = _map_from_epoch(rec, seconds, client_epoch)
    if mapped is None:
        return max(0.0, float(seconds))
    return mapped[0]


def pending_for(rec, client_epoch: int, seconds: float) -> dict | None:
    """Return the live-switch reply payload when `client_epoch` is behind `rec`'s epoch."""
    mapped = _map_from_epoch(rec, seconds, client_epoch)
    if mapped is None:
        return None
    pos, removed = mapped
    banner = _BANNER_SWITCHED + (_BANNER_REMOVED if removed else "")
    return {
        "epoch": int(rec["source_epoch"] or 0),
        "position": pos,
        "removed_break": bool(removed),
        "banner": banner,
    }


def _file_duration(rec, path: str) -> float:
    try:
        r = subprocess.run(
            [recorder.FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, timeout=30,
        )
        d = float(r.stdout.strip().splitlines()[0])
        if d > 0:
            return d
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    view_s = recorder.view_info(rec["uid"])["seconds"]
    if view_s > 0:
        return float(view_s)
    for a, b in ((rec["begins_at"], rec["ends_at"]), (rec["started_at"], rec["ended_at"])):
        if a is not None and b is not None and b > a:
            return float(b - a)
    return max(float(rec["position"] or 0), 1.0)


def _is_identity_map(amap: audiomap.AudioMap) -> bool:
    return (
        len(amap.segments) == 1
        and amap.segments[0][0] < 0.01
        and abs(amap.segments[0][2] - amap.segments[0][0]) < 0.01
    )


def _clip_break_to_segments(
    start_s: float, end_s: float, segments: list[audiomap.Segment],
) -> list[tuple[float, float]]:
    pieces: list[tuple[float, float]] = []
    for fs, fe, cs in segments:
        ce = cs + (fe - fs)
        lo = max(start_s, cs)
        hi = min(end_s, ce)
        if hi <= lo:
            continue
        ms = fs + (lo - cs)
        me = fs + (hi - cs)
        if pieces and ms <= pieces[-1][1] + 0.01:
            pieces[-1] = (pieces[-1][0], max(pieces[-1][1], me))
        else:
            pieces.append((ms, me))
    out: list[tuple[float, float]] = []
    for ms, me in pieces:
        rs, re_ = round(ms, 2), round(me, 2)
        if re_ > rs:
            out.append((rs, re_))
    return out


def map_breaks(rec_id: int, amap: audiomap.AudioMap) -> int:
    """Shift existing copy ad breaks into the final file's timeline and queue a final scan."""
    existing = db.query(
        "SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rec_id,),
    )
    if _is_identity_map(amap):
        fs0, fe0, cs0 = amap.segments[0]
        ce0 = cs0 + (fe0 - fs0)
        if not any(r["end_s"] > ce0 + 0.01 for r in existing):
            return len(existing)

    mapped: list[tuple[float, float]] = []
    for r in existing:
        mapped.extend(_clip_break_to_segments(r["start_s"], r["end_s"], amap.segments))

    with db.tx() as c:
        c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, ?, ?, 0)",
            [(rec_id, s, e) for s, e in mapped],
        )
    recorder._set(rec_id, ads_final=0, ads_fails=0, ads_tried_at=0, ads_ai_state=None,
                  ads_ai_reason=None)
    return len(mapped)


def _unmap_breaks(rec_id: int, amap: audiomap.AudioMap) -> None:
    if _is_identity_map(amap):
        return
    existing = db.query(
        "SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
        (rec_id,),
    )
    if not existing:
        return
    restored: list[tuple[float, float]] = []
    for r in existing:
        s = round(amap.back(r["start_s"]), 2)
        e = round(amap.back(r["end_s"]), 2)
        if e > s:
            restored.append((s, e))
    with db.tx() as c:
        c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec_id,))
        c.executemany(
            "INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, ?, ?, 0)",
            [(rec_id, s, e) for s, e in restored],
        )


def _forget_cut(cut_uid: str | None) -> None:
    if not cut_uid:
        return
    ondemand.forget(cut_uid)
    shutil.rmtree(recorder.rec_dir(cut_uid), ignore_errors=True)


def switch(rec, amap: audiomap.AudioMap, final_path: str, now: int) -> None:
    """Move `rec` to `in_plex` on `final_path` with mapped resume position."""
    with ondemand.lock(rec["uid"]):
        rec = recorder.get(rec["id"]) or rec
        cut_uid = rec["plex_cut_uid"]
        mapped_pos = amap.forward(rec["position"] or 0)[0]
        stat_json = _file_stat_json(final_path, now, _parse_stat(rec["plex_final_stat"]))
        cols: dict = {
            "state": "in_plex",
            "plex_path": final_path,
            "plex_final_path": final_path,
            "plex_map": amap.to_json(),
            "plex_switch_state": "ready",
            "plex_switched_at": now,
            "plex_cut_uid": None,
            "plex_map_next_at": None,
            "source_epoch": (rec["source_epoch"] or 0) + 1,
            "position": mapped_pos,
            "ended_at": rec["ended_at"] or now,
            "moved_at": rec["moved_at"] or now,
        }
        if stat_json is not None:
            cols["plex_final_stat"] = stat_json
        recorder._set(rec["id"], **cols)
        map_breaks(rec["id"], amap)
        ondemand.forget(rec["uid"])
        _forget_cut(cut_uid)
        notices.bump("maps_trusted" if amap.trusted else "maps_untrusted")


def hold(
    rec, reason: str, now: int,
    *, tries: int | None = None, next_at: int | None | object = _UNSET,
) -> None:
    """Keep `rec` on the copy and schedule the next map retry."""
    was_held = rec["plex_switch_state"] == "held" or bool(rec["plex_cut_uid"])
    cut_uid = rec["plex_cut_uid"] or uuid.uuid4().hex
    next_val = now + HOLD_RETRY_SECONDS if next_at is _UNSET else next_at
    cols: dict = {
        "plex_switch_state": "held",
        "plex_cut_uid": cut_uid,
        "plex_map_next_at": next_val,
    }
    if tries is not None:
        cols["plex_map_tries"] = tries
    recorder._set(rec["id"], **cols)
    if not was_held:
        notices.bump("held")


class Mapper:
    """Single-worker queue that builds audio maps one recording at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[tuple[int, str, str, int] | None] = queue.Queue()
        self._queued: set[int] = set()
        self._running: int | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._idle_ev = threading.Event()
        self._idle_ev.set()

    def queued(self, rec_id: int) -> bool:
        with self._lock:
            return rec_id in self._queued or rec_id == self._running

    def enqueue(self, rec_id: int, copy_path: str, final_path: str, now: int) -> bool:
        with self._lock:
            if self._stopping or rec_id in self._queued or rec_id == self._running:
                return False
            self._queued.add(rec_id)
            self._idle_ev.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, daemon=True, name="ce-plexrec-map",
                )
                self._thread.start()
            self._queue.put((rec_id, copy_path, final_path, now))
            return True

    def drain(self, timeout: float = 30.0) -> bool:
        return self._idle_ev.wait(timeout)

    def stop(self, timeout: float = 10.0) -> None:
        with self._lock:
            thread = self._thread
            if thread is None and not self._queued and self._running is None:
                return
            self._stopping = True
            while not self._queue.empty():
                try:
                    item = self._queue.get_nowait()
                    self._queue.task_done()
                    if item is not None:
                        self._queued.discard(item[0])
                except queue.Empty:
                    break
            if thread is not None and thread.is_alive():
                self._queue.put(None)
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        with self._lock:
            self._thread = None
            self._stopping = False
            self._queued.clear()
            self._running = None
            self._idle_ev.set()

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break
            rec_id, copy_path, final_path, now = item
            with self._lock:
                self._queued.discard(rec_id)
                if self._stopping:
                    self._queue.task_done()
                    continue
                self._running = rec_id
            try:
                self._process(rec_id, copy_path, final_path, now)
            except Exception:  # noqa: BLE001
                log.exception("Plex audio map failed for recording %s", rec_id)
            finally:
                with self._lock:
                    self._running = None
                    if not self._queued and self._queue.empty():
                        self._idle_ev.set()
                self._queue.task_done()

    def _process(self, rec_id: int, copy_path: str, final_path: str, now: int) -> None:
        rec = recorder.get(rec_id)
        if (not rec or rec["plex_gone"] or rec["state"] != "finished"
                or rec["plex_switch_state"] != "mapping"):
            return
        if not os.path.isfile(final_path):
            return
        if not os.path.isfile(copy_path):
            amap = audiomap.identity(_file_duration(rec, final_path))
            switch(rec, amap, final_path, now)
            return

        try:
            amap = audiomap.build(copy_path, final_path)
        except (OSError, RuntimeError, ValueError) as e:
            amap = audiomap.AudioMap([], False, str(e) or "map failed")

        if self._stopping:
            return
        rec = recorder.get(rec_id)
        if (not rec or rec["plex_gone"] or rec["state"] != "finished"
                or rec["plex_switch_state"] != "mapping"):
            return

        if amap.trusted:
            switch(rec, amap, final_path, now)
            return

        tries = int(rec["plex_map_tries"] or 0) + 1
        delay = _RETRY_DELAYS[tries - 1] if tries <= len(_RETRY_DELAYS) else None
        next_at = (now + delay) if delay is not None else None
        notices.bump("maps_untrusted")
        hold(rec, amap.reason, now, tries=tries, next_at=next_at)


mapper = Mapper()


def settle(rec, plex: Plex | None, now: int) -> None:
    """Advance one finished Plex row toward `in_plex` or `held`."""
    if rec["state"] != "finished" or rec["plex_gone"]:
        return
    if mapper.queued(rec["id"]):
        return
    if rec["plex_switch_state"] == "held":
        next_at = rec["plex_map_next_at"]
        if next_at is None or int(next_at) > now:
            return

    final_path = rec["plex_final_path"]
    if not final_path or not os.path.isfile(final_path):
        if plex is None:
            return
        item = rows.find_final(plex, rec, now)
        if not item:
            return
        rec = recorder.get(rec["id"]) or rec
        final_path = rec["plex_final_path"]
        if not final_path or not os.path.isfile(final_path):
            return
    if not stable(rec, final_path, now):
        return
    rec = recorder.get(rec["id"]) or rec
    if rec["plex_switch_state"] == "ready" and rec["plex_map"]:
        amap = _parse_map(rec["plex_map"])
        if amap and amap.trusted:
            switch(rec, amap, final_path, now)
            return

    copy_state = rec["plex_copy_state"] or "none"
    copy_path = recorder.broadcast_path(rec["uid"])
    if copy_state in _NO_COPY or not os.path.isfile(copy_path):
        amap = audiomap.identity(_file_duration(rec, final_path))
        switch(rec, amap, final_path, now)
        return
    if audiomap.same_bytes(copy_path, final_path) or audiomap.same_prefix(copy_path, final_path):
        amap = audiomap.identity(_file_duration(rec, final_path))
        switch(rec, amap, final_path, now)
        return

    recorder._set(rec["id"], plex_switch_state="mapping")
    mapper.enqueue(rec["id"], copy_path, final_path, now)


def recheck(rec, now: int) -> None:
    """Inside 24 hours of switching, remap or rescan if Plex changed the final file."""
    if rec["state"] != "in_plex" or rec["plex_gone"]:
        return
    switched_at = rec["plex_switched_at"]
    if switched_at is None or now - int(switched_at) >= RECHECK_SECONDS:
        return
    path = rec["plex_path"] or rec["plex_final_path"]
    if not path:
        return
    try:
        st = os.stat(path)
    except OSError:
        return
    prev = _parse_stat(rec["plex_final_stat"])
    if prev is None:
        recorder._set(
            rec["id"],
            plex_final_stat=json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": now}),
        )
        return
    if prev.get("size") == st.st_size and prev.get("mtime") == st.st_mtime:
        return

    new_stat = json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": now})
    copy_path = recorder.broadcast_path(rec["uid"])
    if os.path.isfile(copy_path):
        old_map = _parse_map(rec["plex_map"])
        pos = float(rec["position"] or 0.0)
        if old_map is not None:
            pos = old_map.back(pos)
            _unmap_breaks(rec["id"], old_map)
        with ondemand.lock(rec["uid"]):
            ondemand.forget(rec["uid"])
            recorder._set(
                rec["id"],
                state="finished",
                plex_path=None,
                plex_final_path=path,
                plex_final_stat=new_stat,
                plex_map=None,
                plex_switch_state="mapping",
                plex_map_tries=0,
                plex_map_next_at=None,
                position=pos,
            )
        mapper.enqueue(rec["id"], copy_path, path, now)
        return

    with ondemand.lock(rec["uid"]):
        ondemand.forget(rec["uid"])
        with db.tx() as c:
            c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec["id"],))
        recorder._set(
            rec["id"],
            plex_final_stat=new_stat,
            ads_final=0,
            ads_fails=0,
            ads_tried_at=0,
            ads_ai_state=None,
            ads_ai_reason=None,
        )
