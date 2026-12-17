"""Tidy copies, canceled grabs, held rows, orphan folders, and leaving Mode 1."""
import os
import re
import shutil

from .. import db, library, ondemand, recorder
from . import PLEX, flag, follow, mode, number, switch

RECHECK_SECONDS = 86400
HELD_KEEP_SECONDS = 14 * 86400
ORPHANS_EVERY = 86400
WATCHED_WITHIN = 180

_UID = re.compile(r"^[0-9a-f]{32}$")
_COPY_MARKERS = ("broadcast.ts", "view", "ads", "od", "cut_played")
_cut_played: set[str] = set()


def mark_cut_played(cut_uid: str | None) -> None:
    """Remember that a held row's cut version was played so tidy can end the hold."""
    if not cut_uid:
        return
    _cut_played.add(cut_uid)
    try:
        os.makedirs(ondemand.od_dir(cut_uid), exist_ok=True)
        with open(os.path.join(ondemand.od_dir(cut_uid), "cut_played"), "w") as f:
            f.write("1")
    except OSError:
        pass


def _was_cut_played(rec) -> bool:
    cut_uid = rec["plex_cut_uid"]
    if not cut_uid:
        return False
    return (cut_uid in _cut_played
            or os.path.exists(os.path.join(ondemand.od_dir(cut_uid), "cut_played")))


def _idle(rec, now: int) -> bool:
    watched = rec["watched_at"]
    if watched is None:
        return True
    idle_s = max(0, number("plexrec_copy_idle_minutes")) * 60
    return now - int(watched) >= idle_s


def _watched_recently(rec, now: int, within: int = WATCHED_WITHIN) -> bool:
    watched = rec["watched_at"]
    return bool(watched) and int(watched) > now - within


def _remove_copy_files(uid: str) -> None:
    """Remove copy files under `uid` without removing `rec_dir(uid)` itself,
    so a final ad scan can still run inside `rec_dir(uid)`."""
    try:
        os.remove(recorder.broadcast_path(uid))
    except OSError:
        pass
    had = any(os.path.isdir(p) for p in (recorder.view_dir(uid), ondemand.od_dir(uid)))
    for path in (
        recorder.view_dir(uid),
        os.path.join(recorder.rec_dir(uid), "ads"),
        ondemand.od_dir(uid),
    ):
        shutil.rmtree(path, ignore_errors=True)
    if had:
        recorder.view_changed(uid)


def _forget_cut(cut_uid: str | None) -> None:
    if not cut_uid:
        return
    ondemand.forget(cut_uid)
    shutil.rmtree(recorder.rec_dir(cut_uid), ignore_errors=True)
    _cut_played.discard(cut_uid)


def _end_hold(rec, now: int) -> None:
    rec = recorder.get(rec["id"])
    if not rec or rec["plex_switch_state"] != "held" or rec["plex_gone"]:
        return
    final_path = rec["plex_final_path"]
    if not final_path or not os.path.isfile(final_path):
        return
    cut_uid = rec["plex_cut_uid"]
    with db.tx() as c:
        c.execute("DELETE FROM ad_breaks WHERE recording_id = ?", (rec["id"],))
    recorder._set(
        rec["id"],
        state="in_plex",
        plex_path=final_path,
        plex_switch_state="ready",
        plex_switched_at=now,
        source_epoch=(rec["source_epoch"] or 0) + 1,
        position=0.0,
        ads_final=0,
        ads_fails=0,
        ads_tried_at=0,
        plex_cut_uid=None,
        ended_at=rec["ended_at"] or now,
        moved_at=rec["moved_at"] or now,
    )
    ondemand.forget(rec["uid"])
    _remove_copy_files(rec["uid"])
    _forget_cut(cut_uid)


def on_cancel(rec, now: int) -> None:
    """Handle a Plex-canceled grab: drain and stop follower, keep row for now."""
    job = recorder._jobs.get(rec["id"])
    if job:
        cap = job.capture
        state = getattr(cap, "state", "complete") if cap else "complete"
        recorder.follow_done(rec["id"], state)
    follow.forget(rec["id"])
    cur = recorder.get(rec["id"]) or rec
    recorder._set(
        rec["id"],
        state="finished",
        plex_gone="canceled",
        plex_gone_at=now,
        ended_at=cur["ended_at"] or now,
    )


def tidy(now: int) -> None:
    """Clean up canceled rows past keep, expired/played holds, and idle copies."""
    keep_s = max(0, number("plexrec_cancel_keep_hours")) * 3600
    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = ? AND plex_gone = 'canceled' "
            "ORDER BY id", (PLEX,)):
        with ondemand.lock(r["uid"]):
            rec = recorder.get(r["id"])
            if not rec or rec["plex_gone"] != "canceled":
                continue
            gone_at = rec["plex_gone_at"] or rec["ended_at"] or rec["updated_at"] or 0
            if now - int(gone_at) < keep_s:
                continue
            cut_uid = rec["plex_cut_uid"]
            if (recorder.busy(rec["id"]) or _watched_recently(rec, now)
                    or ondemand.running(rec["uid"])
                    or (cut_uid and ondemand.running(cut_uid))):
                continue
            follow.forget(rec["id"])
            recorder.cancel(rec["id"])
            _forget_cut(cut_uid)

    if mode() != 1:
        for r in db.query(
                "SELECT * FROM recordings WHERE recorded_by = ? "
                "AND COALESCE(plex_gone, '') != 'canceled' ORDER BY id", (PLEX,)):
            with ondemand.lock(r["uid"]):
                rec = recorder.get(r["id"])
                if not rec:
                    continue
                cut_uid = rec["plex_cut_uid"]
                if (recorder.busy(rec["id"]) or ondemand.running(rec["uid"])
                        or (cut_uid and ondemand.running(cut_uid))
                        or not _idle(rec, now)):
                    continue
                ondemand.forget(rec["uid"])
                _remove_copy_files(rec["uid"])
                _forget_cut(cut_uid)
        return

    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = ? AND state = 'finished' "
            "AND plex_switch_state = 'held' AND COALESCE(plex_gone, '') = '' "
            "ORDER BY id", (PLEX,)):
        with ondemand.lock(r["uid"]):
            rec = recorder.get(r["id"])
            if not rec or rec["plex_switch_state"] != "held" or rec["plex_gone"]:
                continue
            cut_uid = rec["plex_cut_uid"]
            played_cut = _was_cut_played(rec)
            anchor = rec["ended_at"] or rec["updated_at"] or rec["created_at"] or 0
            aged_out = (now - int(anchor)) >= HELD_KEEP_SECONDS and _idle(rec, now)
            if not (played_cut or aged_out):
                continue
            if (recorder.busy(rec["id"]) or ondemand.running(rec["uid"])
                    or (cut_uid and ondemand.running(cut_uid))):
                continue
            if cut_uid:
                with ondemand.lock(cut_uid):
                    _end_hold(rec, now)
            else:
                _end_hold(rec, now)

    removal = flag("plexrec_removal_on")
    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = ? AND state = 'in_plex' "
            "AND plex_switch_state = 'ready' AND COALESCE(plex_gone, '') = '' "
            "ORDER BY id", (PLEX,)):
        with ondemand.lock(r["uid"]):
            rec = recorder.get(r["id"])
            if (not rec or rec["state"] != "in_plex"
                    or rec["plex_switch_state"] != "ready" or rec["plex_gone"]):
                continue
            if (recorder.busy(rec["id"]) or ondemand.running(rec["uid"])
                    or not _idle(rec, now)):
                continue
            if removal:
                switched_at = rec["plex_switched_at"]
                if switched_at is None or now - int(switched_at) < RECHECK_SECONDS:
                    continue
            final_path = rec["plex_path"] or rec["plex_final_path"]
            if not final_path or not switch.stable(rec, final_path, now):
                continue
            ondemand.forget(rec["uid"])
            _remove_copy_files(rec["uid"])


def orphans(now: int) -> int:
    """Remove folders of deleted Plex rows and rows Plex deleted. Never touches
    CouchElephant rows or unrelated folders."""
    removed = 0
    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = ? AND plex_gone = 'deleted' "
            "ORDER BY id", (PLEX,)):
        with ondemand.lock(r["uid"]):
            rec = recorder.get(r["id"])
            if not rec or rec["plex_gone"] != "deleted":
                continue
            cut_uid = rec["plex_cut_uid"]
            if (recorder.busy(rec["id"]) or _watched_recently(rec, now)
                    or ondemand.running(rec["uid"])
                    or (cut_uid and ondemand.running(cut_uid))):
                continue
            follow.forget(rec["id"])
            recorder.cancel(rec["id"])
            _forget_cut(cut_uid)
            removed += 1

    roots = [r for r in recorder.rec_roots() if os.path.isdir(r)]
    if not roots:
        return removed
    keep_uids: set[str] = set()
    for r in db.query("SELECT uid, plex_cut_uid FROM recordings"):
        if r["uid"]:
            keep_uids.add(r["uid"])
        if r["plex_cut_uid"]:
            keep_uids.add(r["plex_cut_uid"])
    lib_real = os.path.realpath(library.library_dir())
    # Every folder recordings have lived in, so a leftover is found after a
    # change of folder too.
    for root in roots:
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if not os.path.isdir(path) or os.path.realpath(path) == lib_real:
                continue
            if name in keep_uids or ondemand.running(name):
                continue
            is_uid = bool(_UID.fullmatch(name))
            has_marker = any(os.path.exists(os.path.join(path, m)) for m in _COPY_MARKERS)
            if not (is_uid or has_marker):
                continue
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed


def leave_mode_1(now: int) -> None:
    """Stop every running Plex follower when Mode 1 is left. Rows stay (hidden
    by `shown`) and nothing is deleted in Plex."""
    if mode() == 1:
        return
    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = ? ORDER BY id", (PLEX,)):
        if recorder.busy(r["id"]):
            recorder.stop_follow(r["id"], "off")
            follow.forget(r["id"])
        elif r["state"] == "recording" and r["plex_copy_state"] in (
                "looking", "waiting", "copying"):
            recorder._set(r["id"], plex_copy_state="off")
            follow.forget(r["id"])
