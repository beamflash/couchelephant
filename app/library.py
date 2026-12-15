"""CouchElephant's own library folder.

A finished recording that Plex is not going to take (no Plex, or no Plex
folder chosen for it) moves out of its working folder into this one, laid out
the way Plex lays out a library. It stays state `finished`; `library_path`
says where the file is.
"""
import errno
import logging
import os
import time

from . import db, handover, ondemand, recorder

log = logging.getLogger("couchelephant.library")


def library_dir() -> str:
    """The setting, else `library/` inside the recordings folder. Not made here."""
    chosen = (db.get_setting("library_folder") or "").strip()
    return os.path.join(recorder.rec_root(), chosen) if chosen else os.path.join(
        recorder.rec_root(), "library")


def off_by_config(rec) -> bool:
    """True when nothing is set up to hand this recording to Plex: no Plex, or
    no Plex folder or section chosen for its kind. A handover that is set up
    and failing is not this: that one keeps retrying and never moves here."""
    if not handover.plex_connected():
        return True
    k = handover._kind(rec)
    return not ((db.get_setting(f"recorder_{k}_folder") or "").strip()
                and (db.get_setting(f"recorder_{k}_section") or "").strip())


def _inside(path: str, root: str) -> bool:
    path, root = os.path.abspath(path), os.path.abspath(root)
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def _free(dest: str) -> str:
    """A name nobody has: a second recording with the same name gets (2)."""
    base, ext = os.path.splitext(dest)
    n, path = 1, dest
    while os.path.exists(path):
        n += 1
        path = f"{base} ({n}){ext}"
    return path


def _filed(rec) -> bool:
    return bool(rec["library_path"]) and os.path.isfile(rec["library_path"])


def ready(rec, now: int) -> bool:
    """Is it time to move this one? Same guards the Plex handover uses, and
    the ad map is done first because it reads the file where it lies."""
    from . import adrecon, adskip, advision
    if rec["state"] != "finished" or rec["kind"] != "recording" or _filed(rec):
        return False
    if not off_by_config(rec):
        return False
    if (rec["tried_at"] or 0) > now - handover.RETRY_SECONDS:
        return False
    if recorder.watched_recently(rec) or recorder.busy(rec["id"]):
        return False
    if advision.busy(rec["id"]) or adrecon.busy(rec["id"]):
        return False
    if ondemand.running(rec["uid"]):
        return False
    if not os.path.exists(recorder.broadcast_path(rec["uid"])):
        return False
    if (adskip.available() and adskip.final_on() and not rec["ads_final"]
            and (rec["ads_fails"] or 0) < adskip.MAX_FAILS):
        return False
    return rec["id"] not in adskip._scans


def due(now: int) -> list:
    rows = db.query("SELECT * FROM recordings WHERE kind = 'recording' "
                    "AND state = 'finished' AND recorded_by = 'couchelephant' ORDER BY ended_at")
    return [r for r in rows if ready(r, now)]


def file_into_library(rec) -> str | None:
    """Move {uid}/broadcast.ts to its place in the library. Idempotent.
    Returns the new path, or None for a recording that is not ours to move.

    The name is written down first and the file moved after, so a crash in
    between leaves a name that the next try finishes, never a file with no name."""
    if rec["state"] in ("in_plex", "moving"):
        return None
    src = recorder.broadcast_path(rec["uid"])
    dest = rec["library_path"]
    root = library_dir()
    if dest and os.path.isfile(dest):
        # A copy that got as far as the new file but not the removal of ours.
        if os.path.exists(src) and os.path.getsize(src) == os.path.getsize(dest):
            os.remove(src)
        return dest
    if not os.path.exists(src):
        raise handover.HandoverError("The recorded file is missing.")
    handover._make_folders(root)
    if not dest or not _inside(dest, root):
        dest = os.path.join(root, handover.relative_path(rec, root))
        if not _inside(dest, root):
            raise handover.HandoverError("That name would land outside the library folder.")
        dest = _free(dest)
        recorder._set(rec["id"], library_path=dest, filed_at=int(time.time()))
    handover._make_folders(os.path.dirname(dest))
    try:
        handover._replace_with_retry(src, dest, fn=lambda a, b: os.rename(a, b))
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        handover._copy(src, dest)
        os.remove(src)
    recorder._set(rec["id"], error=None)
    return dest


def run(rec) -> None:
    try:
        file_into_library(rec)
    except Exception as e:  # noqa: BLE001
        log.warning("could not file recording %s into the library: %s", rec["id"], e)
        recorder._set(rec["id"], tried_at=int(time.time()),
                      error=f"Could not move the recording into the library folder: {e}")


def remove_file(rec) -> None:
    """Remove a library file we put there, and the folders it leaves empty."""
    path = rec["library_path"]
    root = library_dir()
    if not path or not _inside(path, root) or os.path.abspath(path) == os.path.abspath(root):
        return
    try:
        os.remove(path)
    except OSError:
        return
    prune(os.path.dirname(path))


def prune(d: str) -> None:
    """Remove empty folders up to, not including, the library folder."""
    root = library_dir()
    while _inside(d, root) and os.path.abspath(d) != os.path.abspath(root):
        try:
            os.rmdir(d)
        except OSError:
            break
        d = os.path.dirname(d)
