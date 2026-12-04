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


def _follow_step(now: int) -> None:
    """Create rows for new grabs, assign copy slots, start and finish followers."""
    try:
        from . import rows
        rows.from_grabs(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex grabs not followed")
    if copying():
        try:
            picked = set(follow.pick_to_copy(now))
            for r in db.query(
                    "SELECT id, plex_copy_state FROM recordings WHERE recorded_by = ? "
                    "AND state = 'recording' AND plex_copy_state IN ('looking', 'waiting', 'copying') "
                    "ORDER BY id", (PLEX,)):
                cs = r["plex_copy_state"]
                if r["id"] not in picked:
                    if cs == "looking" or (cs == "copying" and not recorder.busy(r["id"])):
                        recorder._set(r["id"], plex_copy_state="waiting")
                elif cs == "waiting":
                    recorder._set(r["id"], plex_copy_state="looking")
            for r in db.query(
                    "SELECT * FROM recordings WHERE recorded_by = ? "
                    "AND state = 'recording' AND plex_copy_state = 'looking' "
                    "ORDER BY id", (PLEX,)):
                if r["id"] in picked:
                    find.locate(r, _growth, now)
        except Exception:  # noqa: BLE001
            log.exception("Plex grab files not looked for")
        try:
            picked = set(follow.pick_to_copy(now))
            for r in db.query(
                    "SELECT * FROM recordings WHERE recorded_by = ? "
                    "AND state = 'recording' AND plex_copy_state IN ('looking', 'copying') "
                    "AND COALESCE(plex_src_path, '') != '' ORDER BY id", (PLEX,)):
                if r["id"] not in picked or recorder.busy(r["id"]):
                    continue
                if os.path.exists(r["plex_src_path"]):
                    follow.start(r, r["plex_src_path"], now)
                elif r["plex_copy_state"] == "copying":
                    recorder.follow_done(r["id"], "complete")
                    follow.forget(r["id"])
        except Exception:  # noqa: BLE001
            log.exception("Plex followers not started")
    try:
        from . import rows, tidy
        for r in db.query(
                "SELECT * FROM recordings WHERE recorded_by = ? "
                "AND state = 'recording' AND plex_copy_state = 'copying' "
                "ORDER BY id", (PLEX,)):
            job = recorder._jobs.get(r["id"])
            if not job or not job.capture or not job.capturing:
                continue
            cap = job.capture
            if not cap.is_alive() or follow.should_end(r, now):
                if rows.grab_end(r, now) == "canceled":
                    tidy.on_cancel(r, now)
                else:
                    recorder.follow_done(r["id"], getattr(cap, "state", "complete"))
                    follow.forget(r["id"])
            elif not follow.room_ok(r, now):
                recorder.stop_follow(r["id"], "no_room")
                follow.forget(r["id"])
    except Exception:  # noqa: BLE001
        log.exception("Plex followers not finished")
    try:
        from . import rows, tidy
        for r in db.query(
                "SELECT * FROM recordings WHERE recorded_by = ? "
                "AND state = 'recording' ORDER BY id", (PLEX,)):
            if recorder.busy(r["id"]):
                continue
            end_how = rows.grab_end(r, now)
            if end_how == "canceled":
                tidy.on_cancel(r, now)
            elif end_how == "complete":
                recorder._set(r["id"], state="finished", ended_at=now, error=None)
    except Exception:  # noqa: BLE001
        log.exception("Plex non-copy recordings not finished")


def _recheck_step(now: int) -> None:
    """Re-check switched Plex rows inside 24 hours of switching for late changes."""
    from . import switch, tidy
    cutoff = now - tidy.RECHECK_SECONDS
    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = ? AND state = 'in_plex' "
            "AND COALESCE(plex_gone, '') = '' "
            "AND plex_switched_at IS NOT NULL AND plex_switched_at > ? "
            "ORDER BY id", (PLEX, cutoff)):
        try:
            switch.recheck(r, now)
        except Exception:  # noqa: BLE001
            log.exception("Plex recording %s not rechecked", r["id"])


def _settle_step(now: int) -> None:
    """Find Plex's final file and move finished Plex rows onto it or hold them."""
    from . import switch
    rows_to_settle = [
        r for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = ? AND state = 'finished' "
            "AND COALESCE(plex_gone, '') = '' "
            "AND (COALESCE(plex_switch_state, '') != 'held' "
            "     OR (plex_map_next_at IS NOT NULL AND plex_map_next_at <= ?)) "
            "ORDER BY id", (PLEX, now))
        if not switch.mapper.queued(r["id"])
    ]
    if not rows_to_settle:
        return
    needs_plex = any(
        not (r["plex_final_path"] and os.path.isfile(r["plex_final_path"]))
        for r in rows_to_settle
    )
    if needs_plex:
        from ..plex import Plex
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            for r in rows_to_settle:
                try:
                    switch.settle(r, plex, now)
                except Exception:  # noqa: BLE001
                    log.exception("Plex recording %s not settled", r["id"])
    else:
        for r in rows_to_settle:
            try:
                switch.settle(r, None, now)
            except Exception:  # noqa: BLE001
                log.exception("Plex recording %s not settled", r["id"])


def tick(now: int | None = None) -> None:
    """Every 5 seconds from the recorder loop."""
    now = int(time.time()) if now is None else now
    if mode() != 1:
        from . import tidy
        tidy.leave_mode_1(now)
        return
    if not on():
        return
    _follow_step(now)
    try:
        _settle_step(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex recordings not settled")


def _sweep_notices(now: int) -> None:
    try:
        from . import notices
        notices.sweep(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex recording notices not swept")


def slow_tick(now: int | None = None) -> None:
    """Every minute from the outside loop."""
    now = int(time.time()) if now is None else now
    if mode() != 1:
        from . import tidy
        tidy.leave_mode_1(now)
        try:
            tidy.tidy(now)
        except Exception:  # noqa: BLE001
            log.exception("Plex copies not tidied")
        _sweep_notices(now)
        return
    if not on():
        try:
            from . import tidy
            tidy.tidy(now)
        except Exception:  # noqa: BLE001
            log.exception("Plex copies not tidied")
        _sweep_notices(now)
        return
    try:
        _refresh_grabs(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex schedule not refreshed")
    _follow_step(now)
    try:
        _recheck_step(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex final files not rechecked")
    try:
        _settle_step(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex recordings not settled")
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
    try:
        _refresh_removal_on(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex commercial removal setting not read")
    try:
        from . import tidy
        tidy.tidy(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex copies not tidied")
    try:
        _tidy_orphans(now)
    except Exception:  # noqa: BLE001
        log.exception("Plex orphan folders not tidied")
    _sweep_notices(now)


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


def _refresh_removal_on(now: int) -> None:
    """Cache Plex's DVR commercial removal setting in `plexrec_removal_on`."""
    from ..plex import Plex
    from . import rows
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        db.set_setting("plexrec_removal_on", "1" if rows.removal_on(plex) else "0")


def _tidy_orphans(now: int) -> None:
    """Remove orphan Plex folders at start and once a day."""
    from . import tidy
    if now - number("plexrec_orphans_at") < tidy.ORPHANS_EVERY:
        return
    tidy.orphans(now)
    db.set_setting("plexrec_orphans_at", str(now))


def shutdown() -> None:
    """Stop background Plex-recording workers."""
    from . import switch
    switch.mapper.stop()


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
