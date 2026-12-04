"""Find the .grab file Plex is currently recording into.

Plex's in-progress folder names are random, so discovery watches `.grab`
read-only for growing MPEG-TS files and matches each grab by `part_file`
first, then by start time, MPEG-TS service/provider name and byte rate.
"""
import json
import os
import stat
import subprocess

from .. import db, passes, recorder
from . import places

GROW_WINDOW = 60
CTIME_FULL = 120
CTIME_ZERO = 600
WIN_MARGIN = 0.25


class Growth:
    """Remembers each path's last seen size and when it last grew."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[int, float | None]] = {}

    def seen(self, path: str, size: int, now: float) -> bool:
        """True when `path` grew within the last 60 s."""
        prev = self._seen.get(path)
        if prev is None:
            self._seen[path] = (size, None)
            return False
        last_size, grew_at = prev
        if size > last_size:
            self._seen[path] = (size, now)
            return True
        if size < last_size:
            # Truncated or replaced: wait for growth from the new size.
            self._seen[path] = (size, None)
            return False
        return grew_at is not None and now - grew_at <= GROW_WINDOW


def _probe(path: str) -> dict:
    try:
        r = subprocess.run(
            [recorder.FFPROBE, "-v", "error", "-show_programs", "-show_format",
             "-show_streams", "-of", "json", path],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return {}
    if r.returncode != 0:
        return {}
    try:
        data = json.loads(r.stdout or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _is_mpegts(path: str) -> bool:
    fmt = (_probe(path).get("format") or {}).get("format_name") or ""
    return "mpegts" in [x.strip().lower() for x in str(fmt).split(",") if x.strip()]


def candidates(dirs: list[str], growth: Growth, now: float) -> list[str]:
    """Files under each `.grab` folder (any depth) that grew within 60 s and
    are `.ts` or probed as MPEG-TS."""
    out: list[str] = []
    seen_paths: set[str] = set()
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for base, _subs, files in os.walk(d):
            for name in sorted(files):
                path = os.path.join(base, name)
                norm = os.path.normpath(path)
                if norm in seen_paths:
                    continue
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if not growth.seen(path, st.st_size, now):
                    continue
                if name.lower().endswith(".ts") or _is_mpegts(path):
                    seen_paths.add(norm)
                    out.append(path)
    return out


def _field(obj, key: str, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    try:
        return obj[key]
    except (KeyError, IndexError):
        return default


def _expected_start(grab) -> float | None:
    starts_at = _field(grab, "starts_at")
    if starts_at is not None:
        return float(starts_at)
    begins_at = _field(grab, "begins_at")
    if begins_at is None:
        return None
    lead = 0
    sub_key = _field(grab, "subscription")
    if sub_key:
        sub = db.one("SELECT settings FROM plex_subscriptions WHERE key = ?", (sub_key,))
        if sub and sub["settings"]:
            lead = passes.padding(db.unjs(sub["settings"]) or {})[0] or 0
    return float(begins_at) - lead * 60.0


def _norm(text: str) -> str:
    return "".join(text.split()).lower()


def _service_matches(info: dict, callsign: str) -> bool:
    want = _norm(callsign or "")
    if not want:
        return False
    names: list[str] = []
    for prog in info.get("programs") or []:
        tags = prog.get("tags") or {}
        for key in ("service_name", "service_provider", "provider_name"):
            if tags.get(key):
                names.append(str(tags[key]))
        for key in ("service_name", "provider_name"):
            if prog.get(key):
                names.append(str(prog[key]))
    ftags = (info.get("format") or {}).get("tags") or {}
    for key in ("service_name", "service_provider", "provider_name"):
        if ftags.get(key):
            names.append(str(ftags[key]))
    return any(want in _norm(n) for n in names)


def _implied_length(info: dict, size: int) -> float | None:
    if size <= 0:
        return None
    fmt = info.get("format") or {}
    try:
        br = float(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        br = 0.0
    if br <= 0:
        total_br = 0.0
        for stream in info.get("streams") or []:
            try:
                total_br += max(0.0, float(stream.get("bit_rate") or 0))
            except (TypeError, ValueError):
                continue
        br = total_br
    if br > 0:
        return size * 8.0 / br
    try:
        dur = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    return dur if dur > 0 else None


def score(path: str, grab, callsign: str, now: float) -> float:
    """Score how well `path` matches `grab` on [0.0, 1.0]."""
    try:
        st = os.stat(path)
    except OSError:
        return 0.0
    total = 0.0
    start = _expected_start(grab)
    if start is not None:
        diff = abs(st.st_ctime - start)
        if diff <= CTIME_FULL:
            total += 0.5
        elif diff < CTIME_ZERO:
            total += 0.5 * (CTIME_ZERO - diff) / (CTIME_ZERO - CTIME_FULL)

    info = _probe(path)
    if _service_matches(info, callsign):
        total += 0.3

    if start is not None and now > start:
        elapsed = now - start
        implied = _implied_length(info, st.st_size)
        if implied is not None and implied > 0:
            closeness = max(0.0, 1.0 - abs(implied - elapsed) / max(elapsed, 0.001))
            total += 0.2 * closeness
    return total


def choose(grab, paths: list[str], callsign: str, now: float) -> str | None:
    """One candidate wins outright; several need a 0.25 lead over second."""
    if not paths:
        return None
    if len(paths) == 1:
        return paths[0]
    ranked = sorted(((score(p, grab, callsign, now), p) for p in paths),
                    key=lambda x: x[0], reverse=True)
    if ranked[0][0] - ranked[1][0] >= WIN_MARGIN - 1e-9:
        return ranked[0][1]
    return None


def locate(rec, growth: Growth, now: float) -> str | None:
    """Find and store `plex_src_path` for a looking row, never re-matching."""
    rec_id = _field(rec, "id")
    cur = (db.one("SELECT plex_src_path, plex_seen_at FROM recordings WHERE id = ?",
                  (rec_id,)) if rec_id is not None else None)
    existing = (cur["plex_src_path"] if cur else _field(rec, "plex_src_path")) or ""
    if existing:
        return existing
    seen_at = cur["plex_seen_at"] if cur else _field(rec, "plex_seen_at")

    held = {
        os.path.normpath(r["plex_src_path"])
        for r in db.query(
            "SELECT plex_src_path FROM recordings "
            "WHERE plex_src_path IS NOT NULL AND plex_src_path != '' AND id != ?",
            (rec_id if rec_id is not None else -1,))
    }

    gid = _field(rec, "plex_grab_id")
    grab = db.one("SELECT * FROM plex_grabs WHERE id = ?", (gid,)) if gid else None
    match = None
    if grab and grab["part_file"]:
        local = places.to_local(grab["part_file"])
        if local and os.path.isfile(local) and os.path.normpath(local) not in held:
            match = local

    if match is None:
        dirs = places.grab_dirs(_field(rec, "plex_section") or None)
        cands = [p for p in candidates(dirs, growth, now)
                 if os.path.normpath(p) not in held]
        vcn = _field(rec, "channel_vcn")
        ch = db.one("SELECT call_sign FROM channels WHERE vcn = ?", (vcn,)) if vcn else None
        callsign = (ch["call_sign"] or "") if ch else ""
        target = {
            "starts_at": _field(rec, "starts_at"),
            "begins_at": _field(rec, "begins_at"),
            "ends_at": _field(rec, "ends_at"),
            "subscription": grab["subscription"] if grab else None,
        }
        match = choose(target, cands, callsign, now)

    cols = {}
    if seen_at is None:
        cols["plex_seen_at"] = int(now)
    if match:
        cols["plex_src_path"] = match
    if cols and rec_id is not None:
        recorder._set(rec_id, **cols)
    return match
