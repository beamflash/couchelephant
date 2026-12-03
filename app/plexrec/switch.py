"""Settle a finished Plex recording onto Plex's final file or hold the copy.

Release 2 switches rows that had no copy or whose final file is byte-identical
(`same_bytes`), and holds rows whose final file differs (commercials cut or
re-encoded) until Release 3 builds an audio map.
"""
import json
import os
import subprocess
import uuid

from .. import ondemand, recorder
from ..plex import Plex
from . import audiomap, notices, number, rows

STABLE_SECONDS = 120
HOLD_RETRY_SECONDS = 3600
_NO_COPY = {"", "none", "off", "waiting", "looking", "no_room"}


def stable(rec, path: str, now: int) -> bool:
    """True once `path` has kept the same size and mtime for 120 s."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    prev = None
    if rec["plex_final_stat"]:
        try:
            prev = json.loads(rec["plex_final_stat"])
        except ValueError:
            prev = None
    if (isinstance(prev, dict) and prev.get("size") == st.st_size
            and prev.get("mtime") == st.st_mtime and prev.get("since") is not None):
        return now - int(prev["since"]) >= STABLE_SECONDS
    recorder._set(
        rec["id"],
        plex_final_stat=json.dumps({"size": st.st_size, "mtime": st.st_mtime, "since": now}),
    )
    return False


def _is_idle(rec, now: int) -> bool:
    """In Release 2, only switch when nobody watched within the idle window."""
    if ondemand.running(rec["uid"]):
        return False
    watched = rec["watched_at"]
    if watched is None:
        return True
    idle_s = max(0, number("plexrec_copy_idle_minutes")) * 60
    return now - int(watched) >= idle_s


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


def switch(rec, amap: audiomap.AudioMap, final_path: str, now: int) -> None:
    """Move `rec` to `in_plex` on `final_path` with mapped resume position."""
    if not _is_idle(rec, now):
        return
    with ondemand.lock(rec["uid"]):
        rec = recorder.get(rec["id"]) or rec
        if not _is_idle(rec, now):
            return
        mapped_pos = amap.forward(rec["position"] or 0)[0]
        recorder._set(
            rec["id"],
            state="in_plex",
            plex_path=final_path,
            plex_map=amap.to_json(),
            plex_switch_state="ready",
            plex_switched_at=now,
            source_epoch=(rec["source_epoch"] or 0) + 1,
            position=mapped_pos,
            ended_at=rec["ended_at"] or now,
            moved_at=rec["moved_at"] or now,
        )
        ondemand.forget(rec["uid"])
        notices.bump("maps_trusted" if amap.trusted else "maps_untrusted")


def hold(rec, reason: str, now: int) -> None:
    """Keep `rec` on the copy until Release 3 builds a sound map."""
    was_held = rec["plex_switch_state"] == "held"
    cut_uid = rec["plex_cut_uid"] or uuid.uuid4().hex
    recorder._set(
        rec["id"],
        plex_switch_state="held",
        plex_cut_uid=cut_uid,
        plex_map_next_at=now + HOLD_RETRY_SECONDS,
    )
    if not was_held:
        notices.bump("held")


def settle(rec, plex: Plex, now: int) -> None:
    """Advance one finished Plex row toward `in_plex` or `held`."""
    if rec["state"] != "finished" or rec["plex_gone"]:
        return
    if rec["plex_switch_state"] == "held" and (rec["plex_map_next_at"] or 0) > now:
        return
    final_path = rec["plex_final_path"]
    if not final_path or not os.path.isfile(final_path):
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
    copy_state = rec["plex_copy_state"] or "none"
    copy_path = recorder.broadcast_path(rec["uid"])
    if copy_state in _NO_COPY or not os.path.isfile(copy_path):
        amap = audiomap.identity(_file_duration(rec, final_path))
        switch(rec, amap, final_path, now)
        return
    if audiomap.same_bytes(copy_path, final_path):
        amap = audiomap.identity(_file_duration(rec, final_path))
        switch(rec, amap, final_path, now)
        return
    hold(rec, "no map yet", now)
