"""Giving a finished recording to Plex.

The broadcast file is copied into the Plex library under the name Plex would
have given it, Plex is asked to scan, and only when Plex lists the file is the
held copy removed. Nothing is deleted on a promise.

The viewing copy is never touched here, so a recording stays playable in
CouchElephant before, during and after the move.
"""
import datetime
import errno
import logging
import os
import re
import shutil
import stat
import threading
import time
import zoneinfo

import httpx

from . import db, folders, ondemand, paths, recorder
from .guides import plex_connected
from .plex import Plex, PlexError, delete_error_message

log = logging.getLogger("couchelephant.handover")

# None on a native install: the configured folders are absolute paths.
_lib = paths.library_dir()
LIB_DIR = str(_lib) if _lib else None
# A handover that failed is tried again after this long.
RETRY_SECONDS = 600
# How long one attempt waits for Plex to list the file it was asked to scan.
SCAN_WAIT_SECONDS = 180
SCAN_POLL_SECONDS = 5

_worker: threading.Thread | None = None
_lock = threading.Lock()


class HandoverError(RuntimeError):
    """A sentence a person can read."""


# ---------- is it set up ----------

def _kind(rec) -> str:
    return "movies" if rec["ptype"] == "movie" else "shows"


def why_unavailable(rec=None) -> str | None:
    """None when a recording can be handed over, or what is missing."""
    if LIB_DIR and not os.path.isdir(LIB_DIR):
        return (f"There is no {LIB_DIR} folder. Mount the Plex library there to "
                "have recordings moved into Plex.")
    kinds = [_kind(rec)] if rec is not None else ["shows"]
    for k in kinds:
        word = "movies" if k == "movies" else "TV"
        folder = (db.get_setting(f"recorder_{k}_folder") or "").strip()
        if not LIB_DIR and folder and not os.path.isabs(folder):
            return (f"The {word} library folder needs its full path, such as "
                    "/home/you/Movies. Choose it in Settings, Recording, Who records.")
        if not (db.get_setting(f"recorder_{k}_folder") or "").strip():
            return f"No library folder is chosen for {word}. Choose one in Settings, Recording, Who records."
        if not (db.get_setting(f"recorder_{k}_section") or "").strip():
            return f"No Plex library is chosen for {word}. Choose one in Settings, Recording, Who records."
    return None


# ---------- the name Plex is given ----------

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


def clean(name: str) -> str:
    """A name every filesystem accepts. Never empty."""
    out = _BAD.sub(" ", name or "")
    out = re.sub(r"\s+", " ", out).strip().rstrip(" .")
    if not out:
        return "Untitled"
    head, dot, tail = out.partition(".")
    stem = head.rstrip(" .")
    if stem.upper() in _WIN_RESERVED:
        out = f"{stem}_{dot}{tail}"
    return out


def _zone():
    try:
        return zoneinfo.ZoneInfo(db.get_setting("timezone") or "UTC")
    except Exception:
        return zoneinfo.ZoneInfo("UTC")


def _listdir(path: str, cache: dict | None) -> list[str]:
    """os.listdir, remembered in `cache` when one is given. A library of
    thousands of folders is listed once per check, not once per recording."""
    if cache is None:
        return os.listdir(path)
    if path not in cache:
        cache[path] = os.listdir(path)
    return cache[path]


def _existing(root: str, show: str, cache: dict | None = None) -> str:
    """The folder this show already has in the library, or the plain name.

    Plex names a show folder `Show (Year)`, and the guide does not say the
    show's year. Using the folder that is already there puts the recording
    next to the others instead of starting a second show.
    """
    want = show.lower()
    try:
        names = _listdir(root, cache)
    except OSError:
        return show
    for n in sorted(names):
        low = n.lower()
        if low == want or re.fullmatch(re.escape(want) + r" \(\d{4}\)", low):
            if os.path.isdir(os.path.join(root, n)):
                return n
    return show


def _season_folder(root: str, show_folder: str, n: int, cache: dict | None = None) -> str:
    """The season folder the show already has on disk ("Season 1" as well as
    "Season 01"), or the plain two digit name. With both, the one with more in
    it, which is the one Plex is reading."""
    best, size = None, -1
    try:
        for name in sorted(_listdir(os.path.join(root, show_folder), cache), reverse=True):
            path = os.path.join(root, show_folder, name)
            if re.fullmatch(rf"season 0*{n}", name.lower()) and os.path.isdir(path):
                count = len(_listdir(path, cache))
                if count > size:   # a tie goes to "Season 1" over "Season 01"
                    best, size = name, count
    except OSError:
        pass
    return best or f"Season {n:02d}"


def relative_path(rec, root: str | None = None, number=None, cache=None) -> str:
    """Where the file goes, under the TV or movies folder.

    `number` is (season, episode) as Plex numbers it, when that is known and
    differs from the guide's."""
    title = clean(rec["title"])
    if rec["ptype"] == "movie":
        name = f"{title} ({rec['year']})" if rec["year"] else title
        return os.path.join(name, name + ".ts")
    show = clean(rec["show_title"] or rec["title"])
    folder = _existing(root, show, cache) if root else show
    if rec["season"] is not None and rec["episode"] is not None:
        sn, ep = number or (int(rec["season"]), int(rec["episode"]))
        season = _season_folder(root, folder, sn, cache) if root else f"Season {sn:02d}"
        name = f"{folder} - S{sn:02d}E{ep:02d}"
    else:
        # Sport, news, anything the guide gives no number: by the day it aired.
        day = datetime.datetime.fromtimestamp(rec["begins_at"], _zone())
        season = f"Season {day.year}"
        name = f"{folder} - {day:%Y-%m-%d}"
    if title and title.lower() != show.lower():
        name += f" - {title}"
    return os.path.join(folder, season, name + ".ts")


# ---------- the move ----------

def _plex_folder(plex: Plex, section: str, rel_dir: str) -> str | None:
    """The folder as Plex sees it, so the scan can be for it alone.

    Only when the library reads one folder. With several there is no telling
    which one the mount is, and the whole library is scanned instead.
    """
    for d in plex.library_sections():
        if str(d.get("key")) == str(section):
            places = d.get("Location") or []
            if len(places) == 1 and places[0].get("path"):
                base = places[0]["path"]
                if "\\" in base:
                    rel = rel_dir.replace("/", "\\").strip("\\/")
                    base = base.rstrip("\\/")
                    return f"{base}\\{rel}" if rel and rel != "." else base
                rel = rel_dir.replace("\\", "/").strip("/")
                base = base.rstrip("/")
                return f"{base}/{rel}" if rel and rel != "." else base
    return None


_REPLACE_DELAYS = (0.2, 0.4, 0.8, 1.0)


def _share_modes(parent: str | None) -> tuple[int, int]:
    """Return (dir_mode, file_mode), inheriting group and other write bits."""
    write_bits = 0
    if parent:
        try:
            write_bits = stat.S_IMODE(os.stat(parent).st_mode) & (stat.S_IWGRP | stat.S_IWOTH)
        except OSError:
            pass
    return 0o775 | write_bits, 0o664 | write_bits


def _safe_chmod(path: str, mode: int) -> None:
    """Apply `mode`, ignoring filesystems (SMB, SSHFS, NTFS/exFAT) that refuse chmod."""
    try:
        os.chmod(path, mode)
    except OSError as e:
        log.debug("chmod %o on %s skipped: %s", mode, path, e)


def _make_folders(path: str) -> None:
    """Make the missing folders open to Plex. The Linux service's umask
    keeps our own data private, and would hide these from Plex too."""
    missing = []
    while path and not os.path.isdir(path):
        missing.append(path)
        up = os.path.dirname(path)
        if up == path:
            break
        path = up
    if not missing:
        return
    dir_mode, _ = _share_modes(path or ".")
    for d in reversed(missing):
        os.makedirs(d, exist_ok=True)
        _safe_chmod(d, dir_mode)


def _is_sharing_error(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if getattr(exc, "winerror", None) in (5, 32):
        return True
    return exc.errno in (errno.EACCES, errno.EBUSY)


def _replace_with_retry(src: str, dest: str, *, cleanup: str | None = None,
                        sleep=time.sleep, fn=None) -> None:
    """Move `src` to `dest`, retrying briefly on Windows/SMB sharing locks."""
    if fn is None:
        fn = os.replace
    for idx in range(len(_REPLACE_DELAYS) + 1):
        try:
            fn(src, dest)
            return
        except OSError as e:
            if not _is_sharing_error(e):
                raise
            if idx < len(_REPLACE_DELAYS):
                sleep(_REPLACE_DELAYS[idx])
                continue
            if cleanup:
                try:
                    os.remove(cleanup)
                except OSError:
                    pass
            raise HandoverError(
                "Could not move the file into place because another program "
                "(such as antivirus software or Plex) had it open."
            ) from e


def _copy(src: str, dest: str, *, sleep=time.sleep) -> None:
    size = os.path.getsize(src)
    if os.path.exists(dest) and os.path.getsize(dest) == size:
        return                      # an earlier attempt got this far
    parent = os.path.dirname(dest)
    _make_folders(parent)
    _, file_mode = _share_modes(parent or ".")
    part = dest + ".part"           # an ending Plex does not read
    shutil.copyfile(src, part)
    _safe_chmod(part, file_mode)    # Plex runs as its own user
    if os.path.getsize(part) != size:
        try:
            os.remove(part)
        except OSError:
            pass
        raise HandoverError("The copy into the Plex library came out the wrong size.")
    _replace_with_retry(part, dest, cleanup=part, sleep=sleep)


def target_dir(rec, cache: dict | None = None) -> str | None:
    """The folder this recording goes into, or None when no handover is set up.

    It may not exist yet. The path is worked out the way the copy works it out."""
    if why_unavailable(rec):
        return None
    k = _kind(rec)
    folder = db.get_setting(f"recorder_{k}_folder").strip()
    if LIB_DIR:
        folder = folder.strip("/")
    root = os.path.join(LIB_DIR or "", folder)
    old = rec["plex_path"]
    if old and not os.path.relpath(old, root).startswith(".."):
        return os.path.dirname(old)
    return os.path.dirname(os.path.join(root, relative_path(rec, root, cache=cache)))


def hand_over(rec) -> None:
    """Copy, scan, wait, carry the position, then let go of our copy.

    Raises HandoverError with the reason. On any failure the held broadcast
    file is still here.
    """
    why = why_unavailable(rec)
    if why:
        raise HandoverError(why)
    k = _kind(rec)
    folder = db.get_setting(f"recorder_{k}_folder").strip()
    if LIB_DIR:
        folder = folder.strip("/")      # a name inside the mount, not a path
    section = db.get_setting(f"recorder_{k}_section").strip()
    root = os.path.join(LIB_DIR or "", folder)
    src = recorder.broadcast_path(rec["uid"])
    if not os.path.exists(src) and rec["library_path"] and os.path.exists(rec["library_path"]):
        src = rec["library_path"]       # it was filed in our own library first
    if not os.path.exists(src):
        raise HandoverError("The recorded file is missing.")
    # Ask Plex how it numbers this episode: the guide is sometimes one off.
    number = None
    if (plex_connected() and k == "shows" and rec["season"] is not None
            and rec["episode"] is not None):
        try:
            with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
                number = plex.episode_numbering(section, rec["show_title"] or rec["title"],
                                                rec["title"])
        except Exception:  # noqa: BLE001
            number = None           # Plex not answering is not a reason to stop
    old = rec["plex_path"]
    old_rel = old and os.path.relpath(old, root)
    if old_rel and old_rel.startswith(".."):
        old_rel = None
    if old_rel and number is None:
        rel = old_rel               # the same place as the last attempt
    else:
        rel = relative_path(rec, root, number)
    dest = os.path.join(root, rel)
    moved_from = None
    if old_rel and os.path.join(root, old_rel) != dest:
        # Put under the wrong number before. Move our own file, no other.
        prev = os.path.join(root, old_rel)
        if prev.endswith(".ts") and os.path.isfile(prev) and not os.path.exists(dest):
            _make_folders(os.path.dirname(dest))
            _replace_with_retry(prev, dest)
            moved_from = os.path.dirname(old_rel)
            try:
                os.rmdir(os.path.dirname(prev))
            except OSError:
                pass
    recorder._set(rec["id"], state="moving", plex_path=dest, error=None)
    try:
        _copy(src, dest)
    except OSError as e:
        near = folders.nearest_existing(os.path.dirname(dest))
        if near and not folders.writable(near):
            # In words, not the errno: the folder is what the person can fix.
            raise HandoverError(
                f"{folders.cannot_write(near)} {folders.fix_command([near])}") from e
        raise HandoverError(f"Could not copy into the Plex library: {e}") from e

    try:
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            plex.scan(section, _plex_folder(plex, section, os.path.dirname(rel)))
            if moved_from:
                plex.scan(section, _plex_folder(plex, section, moved_from))
            item = None
            deadline = time.time() + SCAN_WAIT_SECONDS
            while item is None:
                item = plex.find_file(section, 1 if k == "movies" else 4,
                                      os.path.basename(dest),
                                      title=(rec["show_title"] or rec["title"])
                                      if k == "shows" else rec["title"])
                if item is None:
                    if time.time() >= deadline:
                        raise HandoverError(
                            "The file is in the library folder, and Plex has not "
                            "listed it yet. CouchElephant keeps its copy and asks again.")
                    time.sleep(SCAN_POLL_SECONDS)
            key = str(item.get("ratingKey") or "")
            note = None
            sent = None
            now = recorder.get(rec["id"])
            at = (now["position"] if now else 0) or 0
            # A few seconds in is not a place anybody stopped watching.
            if key and at > 60:
                try:
                    plex.set_position(key, at)
                    sent = at
                except Exception as e:
                    # The recording is safe in Plex. Only the bookmark is lost,
                    # and the row says so.
                    note = f"Plex has the recording, but did not take the resume position: {e}"
    except PlexError as e:
        raise HandoverError(f"Plex did not answer the handover: {e}") from e

    recorder._set(rec["id"], state="in_plex", plex_rating_key=key,
                  moved_at=int(time.time()), error=note,
                  # Not given when Plex refused it, so it is sent again later.
                  plex_position=sent if sent is not None else (None if note else at))
    # Only now. Plex lists the file, so ours is the spare.
    try:
        os.remove(src)
    except OSError:
        pass
    if rec["library_path"]:
        recorder._set(rec["id"], library_path=None, filed_at=None)
        from . import library
        library.prune(os.path.dirname(rec["library_path"]))


def _run(rec):
    try:
        _attempt(rec)
    finally:
        # A failure for this folder turns the notice red, and a copy that
        # went through clears it.
        try:
            folders.check_recording(rec["id"])
        except Exception as e:  # noqa: BLE001
            log.warning("folder check after the handover failed: %s", e)


def _attempt(rec):
    try:
        hand_over(rec)
    except HandoverError as e:
        recorder._set(rec["id"], state="finished", error=str(e),
                      tried_at=int(time.time()))
    except Exception as e:
        recorder._set(rec["id"], state="finished",
                      error=f"The handover to Plex failed: {type(e).__name__}: {e}",
                      tried_at=int(time.time()))


def due(now: int) -> list:
    """Finished recordings nobody is watching, oldest first.

    'moving' is in the list for a restart: a move this process is not running
    was cut off, and starts again from the copy check.
    """
    if not plex_connected():
        return []           # no Plex, so the recording stays in our library
    from . import adrecon, advision
    rows = db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' "
        "AND recorded_by = 'couchelephant' "
        "AND state IN ('finished', 'moving') ORDER BY ended_at")
    return [r for r in rows
            if not recorder.watched_recently(r)
            # The viewing copy is still being made from the file we would move.
            and not recorder.busy(r["id"])
            and not advision.busy(r["id"])
            and not adrecon.busy(r["id"])
            and (r["tried_at"] or 0) <= now - RETRY_SECONDS]


def tick(now: int | None = None, wait: bool = False) -> int | None:
    """Start the next handover, if one is due and none is running.

    One at a time, in its own thread: a copy to a network disk takes minutes,
    and the recorder loop must keep starting recordings meanwhile.
    """
    global _worker
    now = now or int(time.time())
    with _lock:
        if _worker and _worker.is_alive():
            return
        from . import library
        if not plex_connected():
            # Plex was removed or turned off mid-move. No worker is running, so
            # the copy is done with: it is ours again, for our own library.
            with db.tx() as c:
                c.execute("UPDATE recordings SET state = 'finished' WHERE state = 'moving' "
                          "AND kind = 'recording' AND recorded_by = 'couchelephant'")
        # Nothing set up to hand a recording to Plex means it is filed in our
        # own library. A handover that is set up and failing stays here and
        # retries: it is never moved there instead.
        waiting = due(now)
        for r in waiting:
            # Nothing is set up and there is no file for our library to take
            # either: say what is missing, as the handover always has.
            if (library.off_by_config(r) and plex_connected()
                    and not os.path.exists(recorder.broadcast_path(r["uid"]))):
                why = why_unavailable(r)
                if why and r["error"] != why:
                    recorder._set(r["id"], error=why, tried_at=now)
        rows = [r for r in waiting if not library.off_by_config(r)]
        rec = target = None
        if rows:
            rec = rows[0]
            why = why_unavailable(rec)
            if why:
                # Not set up is not a failure to retry every ten minutes and not
                # an error to show on every recording. It is held, and says why.
                if rec["error"] != why:
                    recorder._set(rec["id"], error=why, tried_at=now)
                rec = None          # held; filing for other kinds goes on
            else:
                target = _run
        if rec is None:
            filing = library.due(now)
            if not filing:
                return
            rec = filing[0]
            target = library.run
        _worker = threading.Thread(target=target, args=(rec,), daemon=True,
                                   name="ce-handover")
        _worker.start()
        w = _worker
    if wait:
        w.join()
    return rec["id"]


# Plex hears a new position once the player has been quiet this long, not
# every few seconds while it plays.
RESUME_QUIET_SECONDS = 60


def send_positions(now: int | None = None) -> None:
    """Tell Plex where a recording was left, when it was watched in
    CouchElephant after the handover. Without this Plex kept the position
    from the day of the move."""
    now = now or int(time.time())
    rows = [r for r in db.query(
        "SELECT * FROM recordings WHERE state = 'in_plex' "
        "AND recorded_by IN ('couchelephant', 'plex') "
        "AND plex_rating_key IS NOT NULL AND plex_rating_key != '' "
        "AND position > 60 AND watched_at IS NOT NULL AND watched_at <= ?",
        (now - RESUME_QUIET_SECONDS,))
        if abs((r["position"] or 0) - (r["plex_position"] or 0)) >= 5]
    if not rows or not plex_connected():
        return
    try:
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            for r in rows:
                plex.set_position(r["plex_rating_key"], r["position"])
                recorder._set(r["id"], plex_position=r["position"])
    except (PlexError, httpx.HTTPError) as e:
        # Tried again on the next pass. Plex being away for a while is not
        # worth more than a log line.
        log.info("resume position not sent to Plex yet: %s", e)


# Where tidy's next slice of each list starts, and how many rows a pass
# looks at: each is a stat of a file on Plex's disk, often a network one.
TIDY_BATCH = 250
_tidy_after = {"in_plex": 0, "library": 0}
_tidy_lock = threading.Lock()


def _tidy_slice(which: str, sql: str, params: tuple) -> list:
    with _tidy_lock:
        rows = db.query(sql + " AND id > ? ORDER BY id LIMIT ?",
                        (*params, _tidy_after[which], TIDY_BATCH))
        _tidy_after[which] = rows[-1]["id"] if len(rows) == TIDY_BATCH else 0
    return rows


def tidy(now: int | None = None) -> None:
    """Remove viewing copies Plex has had long enough, and rows for
    recordings that are gone from Plex too. A slice of each list per pass
    (TIDY_BATCH), round and round, so a pass costs a bounded number of looks
    at Plex's disk however many recordings there are."""
    now = now or int(time.time())
    try:
        keep = max(0, int(db.get_setting("recorder_keep_days") or 2)) * 86400
    except ValueError:
        keep = 2 * 86400
    for rec in _tidy_slice("in_plex", "SELECT * FROM recordings WHERE state = 'in_plex' "
                           "AND recorded_by = 'couchelephant' AND moved_at <= ?",
                           (now - keep,)):
        # Not while someone is watching it on demand: its segments are in use.
        # The check and the removal are one step under the recording's lock,
        # so a viewer cannot start in between.
        # A hung share can still hold this stat, and with it on-demand play of
        # this one recording (its lock) and the source check after it, but no
        # longer the recorder's loop (tidy_in_background).
        with ondemand.lock(rec["uid"]):
            if (recorder.watched_recently(rec) or recorder.busy(rec["id"])
                    or ondemand.running(rec["uid"])):
                continue
            if rec["plex_path"] and os.path.exists(rec["plex_path"]):
                _remove_copy(rec["uid"])
            elif _library_present(rec):
                # Deleted in Plex. The library is there and the file is not in
                # it, so there is nothing left to list or to play.
                shutil.rmtree(recorder.rec_dir(rec["uid"]), ignore_errors=True)
                with db.tx() as c:
                    c.execute("DELETE FROM recordings WHERE id = ?", (rec["id"],))
    # Recordings in our own library: the viewing copy goes the same way, and
    # playback is then made on demand from the library file.
    for rec in _tidy_slice("library", "SELECT * FROM recordings WHERE state = 'finished' "
                           "AND recorded_by = 'couchelephant' "
                           "AND COALESCE(library_path, '') != '' AND filed_at <= ?",
                           (now - keep,)):
        with ondemand.lock(rec["uid"]):
            if (recorder.watched_recently(rec) or recorder.busy(rec["id"])
                    or ondemand.running(rec["uid"])
                    or not os.path.exists(rec["library_path"])):
                continue
            _remove_copy(rec["uid"])


_tidier: threading.Thread | None = None


def tidy_in_background(recorder_on: bool) -> None:
    """One pass of tidy and of ondemand.check_sources in their own thread, so
    the recorder's loop never waits on Plex's disk (a stuck network share
    would hold up every recording start). A pass still running is left to
    finish. The source check runs even with the recorder off: it only looks
    at Plex's files, and the list's answer must not freeze."""
    global _tidier
    if _tidier and _tidier.is_alive():
        return

    def run():
        try:
            if recorder_on:
                tidy()
            ondemand.check_sources()
        except Exception:  # noqa: BLE001
            log.exception("tidy pass failed")

    _tidier = threading.Thread(target=run, daemon=True, name="ce-tidy")
    _tidier.start()


def shutdown(wait: float = 5.0) -> None:
    """Let a running tidy pass finish, briefly. For tests, and a clean exit."""
    t = _tidier
    if t and t.is_alive():
        t.join(wait)


def _remove_copy(uid: str) -> None:
    """The viewing copy and on-demand segments go. This runs every pass for
    every recording past its keep, so only a real removal is told."""
    dirs = (recorder.view_dir(uid), ondemand.od_dir(uid))
    if not any(os.path.isdir(d) for d in dirs):
        return
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)
    recorder.view_changed(uid)


def _library_present(rec) -> bool:
    """Whether the folder the file would be in is there to be believed."""
    if LIB_DIR:
        return os.path.isdir(LIB_DIR)
    folder = (db.get_setting(f"recorder_{_kind(rec)}_folder") or "").strip()
    return os.path.isabs(folder) and os.path.isdir(folder)


def delete(rec) -> None:
    """Remove a recording for good: here, and from Plex if Plex has it.

    Asked for by a person, from a client allowed to. Plex is asked to delete
    its own item first, which also removes the file where Plex is set to allow
    that. The file is ours, we put it there, so if it is still on disk after
    Plex has answered it is removed here and Plex is told to look again.
    Raises HandoverError with the reason when Plex cannot be reached, and
    nothing is removed in that case.
    """
    # The file in a Plex folder is Plex's. Deleting a Plex recording is its own
    # path (it goes through Plex only); this one never reaches os.remove for it.
    if rec["recorded_by"] != "couchelephant":
        raise HandoverError("This recording is Plex's, not CouchElephant's to remove here.")
    if rec["state"] == "moving":
        raise HandoverError("This recording is being moved to Plex. Try again in a minute.")
    if rec["state"] == "in_plex" and plex_connected():
        k = _kind(rec)
        section = (db.get_setting(f"recorder_{k}_section") or "").strip()
        try:
            with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
                if rec["plex_rating_key"]:
                    plex.delete_item(rec["plex_rating_key"])
                path = rec["plex_path"]
                if path and os.path.exists(path):
                    os.remove(path)
                    if section:
                        plex.scan(section)
        except (PlexError, httpx.HTTPError) as e:
            raise HandoverError(delete_error_message(e)) from e
        except OSError as e:
            raise HandoverError(f"Could not remove the file from the Plex library: {e}") from e
    recorder.cancel(rec["id"])
