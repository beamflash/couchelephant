"""Health notices for Plex recording problems, and quiet issue-report counts."""
import json
import os
import subprocess
import threading

from .. import db, folders, health, recorder
from . import places

NO_FILE_SECONDS = 120
NO_FINAL_SECONDS = 7200
COUNT_KEYS = ("followed", "copies", "maps_trusted", "maps_untrusted", "held", "notices")

_counts_lock = threading.Lock()


def _read_counts() -> dict[str, int]:
    raw = db.get_setting("plexrec_counts") or "{}"
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = {}
    for k in COUNT_KEYS:
        try:
            out[k] = max(0, int(data.get(k) or 0))
        except (TypeError, ValueError):
            out[k] = 0
    return out


def counts() -> dict[str, int]:
    """Lifetime Plex recording counts for problem reports (no titles or paths)."""
    with _counts_lock:
        return _read_counts()


def bump(name: str, by: int = 1) -> None:
    """Increment one Plex recording counter in `plexrec_counts`."""
    if name not in COUNT_KEYS:
        raise ValueError(f"unknown plexrec count: {name!r}")
    with _counts_lock:
        cur = _read_counts()
        cur[name] += int(by)
        db.set_setting("plexrec_counts", json.dumps(cur))


def _clock(seconds: float) -> str:
    h, rest = divmod(max(0, int(seconds)), 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}"


def _short_seconds(rec) -> float:
    secs = recorder.view_info(rec["uid"])["seconds"]
    if secs > 0:
        return float(secs)
    bpath = recorder.broadcast_path(rec["uid"])
    if os.path.isfile(bpath):
        try:
            r = subprocess.run(
                [recorder.FFPROBE, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", bpath],
                capture_output=True, text=True, timeout=15,
            )
            d = float(r.stdout.strip().splitlines()[0])
            if d > 0:
                return d
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            pass
    return 0.0


def _folder_hints() -> dict[str, tuple[str, list[str]]]:
    """Map section key -> (section title, list of hint strings) for unreadable locations."""
    local_by_plex: dict[tuple[str, str], str | None] = {}
    for s in places.sections():
        skey = str(s.get("key") or "")
        for loc in s.get("locations") or []:
            local_by_plex[(skey, loc.get("plex") or "")] = loc.get("local")

    grouped: dict[str, tuple[str, list[str]]] = {}
    for item in places.unreadable():
        key = str(item["key"])
        name = item.get("title") or key
        plex_path = item.get("plex") or ""
        local = local_by_plex.get((key, plex_path))
        desc = folders.describe(local or plex_path)
        if local:
            hint = f"Check {desc['label']} is readable: {desc['cmd']}"
        else:
            hint = (f"Mount {desc['label']} where CouchElephant can read it, "
                    f"or check permissions: {desc['cmd']}")
        entry = grouped.setdefault(key, (name, []))
        if hint not in entry[1]:
            entry[1].append(hint)
    return grouped


def sweep(now: int) -> None:
    """Raise notices for active Plex recording problems and clear resolved ones."""
    from . import PLEX, on

    already_open = {
        r["code"]
        for r in db.query(
            "SELECT code FROM notices WHERE resolved_at IS NULL AND code LIKE ?",
            (f"{health.PLEXREC_PREFIX}%",),
        )
    }

    raised: list[dict] = []
    if on():
        for key, (name, hints) in _folder_hints().items():
            raised.append({
                "code": f"{health.PLEXREC_FOLDER}{key}",
                "severity": "warn",
                "title": "Can't read a Plex folder",
                "detail": (f"CouchElephant can't read Plex's folder {name}. "
                           f"Plex recordings won't play here until it can."),
                "hint": "\n".join(hints),
            })

        for r in db.query(
                "SELECT * FROM recordings WHERE recorded_by = ? ORDER BY id", (PLEX,)):
            if r["plex_gone"]:
                continue
            title = r["title"] or r["show_title"] or "Recording"
            state = r["state"]
            copy_state = r["plex_copy_state"]
            rid = r["id"]

            if (state == "recording" and copy_state == "looking"
                    and r["plex_seen_at"] is not None
                    and now - int(r["plex_seen_at"]) >= NO_FILE_SECONDS):
                raised.append({
                    "code": f"{health.PLEXREC_NO_FILE}{rid}",
                    "severity": "warn",
                    "title": "Can't see a Plex recording file yet",
                    "detail": (f"Plex is recording {title} but CouchElephant can't see "
                               f"the file yet. It will keep looking."),
                    "hint": None,
                })

            if state == "recording" and copy_state == "no_room":
                raised.append({
                    "code": f"{health.PLEXREC_NO_ROOM}{rid}",
                    "severity": "warn",
                    "title": "Not enough room to copy a Plex recording",
                    "detail": (f"Not enough room to copy {title} so it can play while "
                               f"recording. Plex's own recording is not affected."),
                    "hint": None,
                })

            if copy_state == "incomplete" and state != "in_plex":
                clock = _clock(_short_seconds(r))
                raised.append({
                    "code": f"{health.PLEXREC_SHORT}{rid}",
                    "severity": "warn",
                    "title": "Part of a Plex recording could not be copied",
                    "detail": f"Part of {title} could not be copied. It plays up to {clock}.",
                    "hint": None,
                })

            if (state == "finished" and not r["plex_final_path"]
                    and r["ended_at"] is not None
                    and now - int(r["ended_at"]) >= NO_FINAL_SECONDS):
                raised.append({
                    "code": f"{health.PLEXREC_NO_FINAL}{rid}",
                    "severity": "warn",
                    "title": "Can't find Plex's final recording file",
                    "detail": (f"Plex finished {title} but CouchElephant can't find the "
                               f"final file. The copy is still here."),
                    "hint": None,
                })

            if state == "finished" and (
                    r["plex_switch_state"] == "held"
                    or (r["plex_switch_state"] == "mapping" and r["plex_cut_uid"])):
                raised.append({
                    "code": f"{health.PLEXREC_UNTRUSTED}{rid}",
                    "severity": "warn",
                    "title": "Playing a Plex recording from its copy",
                    "detail": (f"Plex changed {title} after recording and CouchElephant "
                               f"could not line the two up. It plays from its own copy."),
                    "hint": None,
                })

    owns = already_open | {n["code"] for n in raised}
    health.record(raised, now, owns=owns)
    opened = sum(1 for n in raised if n["code"] not in already_open)
    if opened:
        bump("notices", opened)
