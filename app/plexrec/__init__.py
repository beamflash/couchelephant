"""Plex recordings: following what Plex records, so it can be played here.

This is Mode 1, the house where Plex makes the recordings. A row made for a
Plex recording has `recorded_by = 'plex'`; every row CouchElephant's own
recorder makes keeps the default, 'couchelephant'. The two never mix: the
recorder, the handover, the library filing, the keep rules and live TV all
filter on `recorded_by = 'couchelephant'` in their queries.
"""
import logging
import os
import time

from .. import db, health, recorder
from . import find, follow

log = logging.getLogger(__name__)

CE = "couchelephant"
PLEX = "plex"
_growth = find.Growth()


def mode() -> int:
    """1 when Plex records, 2 when CouchElephant records, 3 with no Plex."""
    if not recorder.plex_set_up():
        return 3
    return 1 if recorder.default_choice() == "plex" else 2


def flag(key: str) -> bool:
    return (db.get_setting(key) or "0").strip() not in ("", "0")


def number(key: str) -> int:
    try:
        return int(db.get_setting(key) or 0)
    except ValueError:
        return int(db.DEFAULTS.get(key) or 0)


def on() -> bool:
    """Plex recordings are followed: Mode 1, a recordings folder, list on."""
    return mode() == 1 and recorder.available() and flag("plexrec_list")


def copying() -> bool:
    return on() and flag("plexrec_copy")


def shown(rec) -> bool:
    """Whether a row belongs in the lists. Ours always; Plex's only while on
    and not gone past its keep (later tasks set plex_gone)."""
    if (rec["recorded_by"] or CE) != PLEX:
        return True
    return on()


def tick(now: int | None = None) -> None:
    """Every 5 seconds from the recorder loop. Later tasks add their steps,
    each in its own try."""
    if not on():
        return
    now = int(time.time()) if now is None else now
    try:
        from . import rows
        rows.from_grabs(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex grabs not followed")
    if copying():
        try:
            for r in db.query(
                    "SELECT * FROM recordings WHERE recorded_by = ? "
                    "AND state = 'recording' AND plex_copy_state = 'looking' "
                    "ORDER BY id", (PLEX,)):
                find.locate(r, _growth, now)
        except Exception:  # noqa: BLE001
            log.exception("Plex grab files not looked for")
        try:
            for r in db.query(
                    "SELECT * FROM recordings WHERE recorded_by = ? "
                    "AND state = 'recording' AND plex_copy_state IN ('looking', 'copying') "
                    "AND COALESCE(plex_src_path, '') != '' ORDER BY id", (PLEX,)):
                if recorder.busy(r["id"]):
                    continue
                if os.path.exists(r["plex_src_path"]):
                    follow.start(r, r["plex_src_path"])
                elif r["plex_copy_state"] == "copying":
                    recorder.follow_done(r["id"], "complete")
                    follow.forget(r["id"])
        except Exception:  # noqa: BLE001
            log.exception("Plex followers not started")
    try:
        for r in db.query(
                "SELECT * FROM recordings WHERE recorded_by = ? "
                "AND state = 'recording' AND plex_copy_state = 'copying' "
                "ORDER BY id", (PLEX,)):
            job = recorder._jobs.get(r["id"])
            if not job or not job.capture or not job.capturing:
                continue
            cap = job.capture
            if not cap.is_alive() or follow.should_end(r, now):
                recorder.follow_done(r["id"], getattr(cap, "state", "complete"))
                follow.forget(r["id"])
    except Exception:  # noqa: BLE001
        log.exception("Plex followers not finished")


def slow_tick(now: int | None = None) -> None:
    """Every minute from the outside loop."""
    if not on():
        return
    now = int(time.time()) if now is None else now
    try:
        _refresh_grabs(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex schedule not refreshed")
    try:
        from . import rows
        rows.from_grabs(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex grabs not followed")
    if copying():
        try:
            for r in db.query(
                    "SELECT * FROM recordings WHERE recorded_by = ? "
                    "AND state = 'recording' AND plex_copy_state = 'looking' "
                    "ORDER BY id", (PLEX,)):
                find.locate(r, _growth, now)
        except Exception:  # noqa: BLE001
            log.exception("Plex grab files not looked for")
        try:
            for r in db.query(
                    "SELECT * FROM recordings WHERE recorded_by = ? "
                    "AND state = 'recording' AND plex_copy_state IN ('looking', 'copying') "
                    "AND COALESCE(plex_src_path, '') != '' ORDER BY id", (PLEX,)):
                if recorder.busy(r["id"]):
                    continue
                if os.path.exists(r["plex_src_path"]):
                    follow.start(r, r["plex_src_path"])
                elif r["plex_copy_state"] == "copying":
                    recorder.follow_done(r["id"], "complete")
                    follow.forget(r["id"])
        except Exception:  # noqa: BLE001
            log.exception("Plex followers not started")
    try:
        for r in db.query(
                "SELECT * FROM recordings WHERE recorded_by = ? "
                "AND state = 'recording' AND plex_copy_state = 'copying' "
                "ORDER BY id", (PLEX,)):
            job = recorder._jobs.get(r["id"])
            if not job or not job.capture or not job.capturing:
                continue
            cap = job.capture
            if not cap.is_alive() or follow.should_end(r, now):
                recorder.follow_done(r["id"], getattr(cap, "state", "complete"))
                follow.forget(r["id"])
    except Exception:  # noqa: BLE001
        log.exception("Plex followers not finished")
    try:
        _learn_places(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex folders not learned")
    try:
        _scan_finished(now)
    except Exception:  # noqa: BLE001
        log.exception("finished Plex recordings not looked for")
    try:
        _read_positions(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex positions not read")
    try:
        _check_gone(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex deletes not looked for")


def _refresh_grabs(now: int) -> None:
    from .. import sync
    from ..plex import Plex
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        sync.refresh_grabs(plex)


def _read_positions(now: int) -> None:
    from ..plex import Plex
    from . import rows
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        rows.read_positions(plex, now)


def _check_gone(now: int) -> None:
    from ..plex import Plex
    from . import rows
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        rows.check_gone(plex, now)


def _learn_places(now: int) -> None:
    """Plex's folders on this machine, at start and once an hour."""
    if now - number("plexrec_places_at") < 3600:
        return
    from ..plex import Plex
    from . import places
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)
    db.set_setting("plexrec_places_at", str(now))


def _scan_finished(now: int) -> None:
    """The finished Plex recordings, at start and once an hour."""
    if not flag("plexrec_scan_finished") or now - number("plexrec_scan_at") < 3600:
        return
    from ..plex import Plex
    from . import rows
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        rows.scan_finished(plex, now)
    db.set_setting("plexrec_scan_at", str(now))


def rules_notice(now: int) -> None:
    """Mode 2: Plex's own recording rules are still there. CouchElephant
    records, so they are leftovers worth removing. Clears with none left, and
    in every other mode."""
    raised = []
    if mode() == 2 and db.one(
            "SELECT 1 FROM plex_subscriptions WHERE COALESCE(owned_by_us, 0) = 0"):
        raised.append({
            "code": health.PLEX_DVR_RULES, "severity": "warn",
            "title": "Plex DVR still has recording rules. CouchElephant records "
                     "for you, so you can remove them in Plex.",
            "detail": "Rules in Plex's own DVR can record the same games a "
                      "second time.",
            "hint": "Open Plex, then Live TV and DVR, then Manage Recordings, "
                    "and remove the rules CouchElephant did not make.",
        })
    health.record(raised, now, owns=health.PLEX_DVR_RULE_CODES)
