"""Will a recording be allowed into its Plex folder?

Plex makes a show's folder as its own user, often mode 755. CouchElephant runs
as somebody else, and over NFS root is squashed to somebody else too, so a
folder that looks fine can refuse the copy. The first anyone hears of it would
be a game that never reaches Plex. These checks say so days ahead.

Two kinds of check, on purpose:

* The scan of the whole library (setup, and once a day) only reads: owner,
  group and mode against who we are. Making a file in thousands of folders
  would change every folder's modified time, which makes Plex rescan, and
  would spin up every disk on an Unraid box.
* A real test, making a file and removing it, is for the folder one recording
  is going into: when it is booked and when it starts. That is the folder
  that matters, and one file in it is nothing.

All of it that touches the disk runs on worker threads, never on the recorder
loop or a request, because a network disk that hangs would hang them too. The
lock guards only the small state below and is never held across disk work.

Nothing here changes a permission. Only the folder's owner, or root on the
machine that holds the disk, can. We say which folder and what to run.
"""
import json
import logging
import ntpath
import os
import shlex
import stat
import threading
import time

from . import db, health

log = logging.getLogger("couchelephant.folders")

DAY = 86400
# How often the folders already known are looked at again.
RECHECK_SECONDS = 600
# The most one pass over the library may take. A big library on a slow disk
# stops here and is finished tomorrow rather than holding anything up.
SCAN_BUDGET_SECONDS = 300
# How long one folder's real write test may take before it is given up on.
CHECK_SECONDS = 10
# A request that wants the answer waits no longer than this.
REQUEST_WAIT_SECONDS = 3
# Folders that are a NAS's own, not somebody's show.
SKIP = frozenset({"@eaDir", ".snapshots", "#recycle", "@Recycle", "lost+found",
                  "$RECYCLE.BIN", "#snapshot"})
# The unraid host file. A container does not see it unless it is passed in, so
# a miss means "not known", and the text still names Unraid.
UNRAID_FILE = "/etc/unraid-version"
TEST_NAME = ".couchelephant-write-test"
NOBODY = 65534          # what a NAS squashes root to until a real file says otherwise

_lock = threading.Lock()
_booking: dict[int, tuple[str, str]] = {}   # recording id -> (blocked folder, title)
_running = False        # a library pass is going
_again = None           # another was asked for meanwhile: None, False or True (rescan)
_threads: list[threading.Thread] = []
_hung = 0               # real write tests that have not come back
_last_run = 0.0
_hold_until = 0.0       # do not start a pass before this: the library was not there
# What root is made into on this NFS mount, learned from a file we made:
# {"uid": n, "gid": n} when squashed, {"none": True} when root is root. Kept in
# the database, so a restart does not forget it and go back to guessing.
_squash: dict | None = None
_squash_loaded = False
_passed: dict[str, float] = {}      # folders that took a real write, and when
_pending: set[int] = set()          # recordings whose check got no thread: first next tick


class _Unknown(Exception):
    """The probe could not be run safely, so nothing is known."""


UNKNOWN = object()      # what _write_test answers when it must not touch what is there


# ---------- the checks ----------

def _write_test(path: str):
    """Make a file in the folder, look at who owns it, remove it. The file's
    stat when all of that worked, None when the folder refused, UNKNOWN when
    something not ours is at the probe's name.

    The file is made new (never truncated, never through a symlink): the
    folder is somebody else's, and a link planted at that name must not make
    us write into whatever it points at. A plain file left by an earlier test
    is ours to remove and replace; anything else is left alone."""
    if not os.path.isdir(path):
        return None
    name = os.path.join(path, TEST_NAME)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    for attempt in (1, 2):
        try:
            fd = os.open(name, flags, 0o644)
        except FileExistsError:
            try:
                left = os.lstat(name)
            except OSError:
                return None
            if not stat.S_ISREG(left.st_mode) or attempt == 2:
                return UNKNOWN
            try:
                os.remove(name)
            except OSError:
                return None
            continue
        except OSError:
            return None
        try:
            st = os.fstat(fd)
        finally:
            os.close(fd)
        break
    try:
        os.remove(name)
    except OSError:
        return None
    return st


def writable(path: str) -> bool:
    """The real test: can a file be made in the folder, and removed again.
    A folder that passes is remembered for the day, so the stat check cannot
    flag it again behind the real test's back."""
    if _write_test(path) in (None, UNKNOWN):
        _passed.pop(path, None)
        return False
    _passed[path] = time.time()
    return True


def _set_squash(value: dict | None) -> None:
    global _squash, _squash_loaded
    _squash, _squash_loaded = value, True
    db.set_setting("folders_squash", json.dumps(value) if value else "")


def _squash_state() -> dict | None:
    global _squash, _squash_loaded
    if not _squash_loaded:
        try:
            _squash = json.loads(db.get_setting("folders_squash") or "null")
        except ValueError:
            _squash = None
        _squash_loaded = True
    return _squash


def _learn_squash(root: str) -> None:
    """As root on NFS, who does the NAS make our files? One test file in the
    library folder says. Done even when that folder is open to everyone,
    because the answer is about who we are, not about that folder."""
    if not (hasattr(os, "geteuid") and os.geteuid() == 0 and _on_nfs(root)):
        return
    st = _write_test(root)
    if st is None or st is UNKNOWN:
        return          # could not make one: learn nothing, keep what is known
    if st.st_uid == 0:
        _set_squash({"none": True})
        return
    # A new file takes its folder's group on a setgid folder or BSD rules, so
    # that group says nothing about the squash. Only a different one does.
    try:
        folder_gid = os.stat(root).st_gid
    except OSError:
        folder_gid = None
    gid = st.st_gid if st.st_gid != folder_gid else NOBODY
    _set_squash({"uid": st.st_uid, "gid": gid})


def _nfs_mounts() -> list[str]:
    try:
        with open("/proc/mounts") as f:
            rows = [line.split() for line in f]
    except OSError:
        return []
    return [r[1].replace("\\040", " ") for r in rows
            if len(r) > 2 and r[2].startswith("nfs")]


def _on_nfs(path: str) -> bool:
    real = os.path.realpath(path)
    best = ""
    kinds = {}
    try:
        with open("/proc/mounts") as f:
            for line in f:
                r = line.split()
                if len(r) > 2:
                    kinds[r[1].replace("\\040", " ")] = r[2]
    except OSError:
        return False
    for m in kinds:
        if (real == m or real.startswith(m.rstrip("/") + "/")) and len(m) > len(best):
            best = m
    return bool(best) and kinds[best].startswith("nfs")


def _mode_allows(st, uid: int, gids) -> bool:
    """Can this user make and remove entries in a folder with this owner and
    mode: the write bit and the search bit, for the user, group or others."""
    if st.st_uid == uid:
        bits = (st.st_mode >> 6) & 7
    elif st.st_gid in gids:
        bits = (st.st_mode >> 3) & 7
    else:
        bits = st.st_mode & 7
    return bool(bits & 2) and bool(bits & 1)


def quick_writable(path: str) -> bool:
    """Whether a folder looks writable to us, from stat alone. Writes nothing.

    A user that is not root is asked of the system (os.access reads the
    owner, group and mode, and a network disk answers it itself). Root over
    NFS is read as the user the NAS squashes it to, which a real file taught
    us (nobody until then). A folder that took a real write today passes."""
    try:
        at = _passed.get(path)
        if at and time.time() - at < DAY:
            return True
        if not os.path.isdir(path):
            return False
        if hasattr(os, "geteuid") and os.geteuid() == 0 and _on_nfs(path):
            sq = _squash_state()
            if not (sq and sq.get("none")):
                uid = (sq or {}).get("uid", NOBODY)
                gid = (sq or {}).get("gid", NOBODY)
                return _mode_allows(os.stat(path), uid, {gid})
        return os.access(path, os.W_OK | os.X_OK)
    except OSError:
        return False


def nearest_existing(path: str) -> str | None:
    """The folder itself, or the closest parent that exists."""
    while path and not os.path.isdir(path):
        up = os.path.dirname(path)
        if up == path:
            return None
        path = up
    return path or None


# ---------- where things are ----------

def _root_settings() -> dict[str, str]:
    """The TV and movies roots as this computer sees them. No disk access."""
    from . import handover
    out = {}
    for k in ("shows", "movies"):
        folder = (db.get_setting(f"recorder_{k}_folder") or "").strip()
        if not folder:
            continue
        if handover.LIB_DIR:
            folder = os.path.join(handover.LIB_DIR, folder.strip("\\/"))
        elif not os.path.isabs(folder):
            continue
        out[k] = folder
    # Our own library, once it exists (made when the first recording is filed).
    from . import library
    mine = library.library_dir()
    if os.path.isdir(mine) and mine not in out.values():
        out["library"] = mine
    return out


def library_roots() -> list[str]:
    out = []
    for folder in _root_settings().values():
        if os.path.isdir(folder) and folder not in out:
            out.append(folder)
    return out


def _subdirs(path: str) -> list[str]:
    try:
        return [os.path.join(path, n) for n in sorted(os.listdir(path))
                if not n.startswith(".") and n not in SKIP
                and os.path.isdir(os.path.join(path, n))]
    except OSError:
        return []


def _plex_roots() -> dict:
    try:
        return json.loads(db.get_setting("folders_plex_roots") or "{}")
    except ValueError:
        return {}


def _learn_plex_roots() -> None:
    """Where Plex says each library folder is. That is the path to show for
    the fix: this container's /library does not exist on the NAS."""
    from .guides import plex_connected
    from .plex import Plex
    if not plex_connected():
        return
    found = {}
    try:
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sections = {str(d.get("key")): d for d in plex.library_sections()}
    except Exception as e:  # noqa: BLE001
        log.info("Plex's library folders not read: %s", e)
        return
    for k in ("shows", "movies"):
        d = sections.get((db.get_setting(f"recorder_{k}_section") or "").strip())
        places = (d or {}).get("Location") or []
        if len(places) == 1 and places[0].get("path"):
            found[k] = places[0]["path"].rstrip("\\/")
    db.set_setting("folders_plex_roots", json.dumps(found))


def _is_windows_path(path: str | None) -> bool:
    if not path:
        return False
    return (path.startswith("\\\\")
            or (len(path) >= 2 and path[0].isalpha() and path[1] == ":")
            or "\\" in path)


def _is_unc_path(path: str | None) -> bool:
    return bool(path and path.startswith("\\\\"))


def _under_root(folder: str, root: str) -> bool:
    if os.name == "nt" or _is_windows_path(folder) or _is_windows_path(root):
        fn = folder.rstrip("\\/").replace("/", "\\").lower()
        rn = root.rstrip("\\/").replace("/", "\\").lower()
        return fn == rn or fn.startswith(rn + "\\")
    return folder == root or folder.startswith(root.rstrip("/") + "/")


def _same_path(a: str, b: str, win: bool) -> bool:
    if win:
        return a.rstrip("\\/").replace("/", "\\").lower() == b.rstrip("\\/").replace("/", "\\").lower()
    return a.rstrip("/") == b.rstrip("/")


def _win_guidance(target: str | None, *, word: str | None = None,
                  unc: bool = False) -> str:
    if unc or _is_unc_path(target):
        if target:
            return (f"Check Windows Security and SMB share permissions on "
                    f"{target} (or the shared folder on the server).")
        return (f"Check Windows Security and SMB share permissions on your "
                f"{word} library folder.")
    if target:
        return (f"Check Security permissions on {target} in Windows File "
                f"Explorer (Properties, Security) so CouchElephant can write to it.")
    return (f"Check Security permissions on your {word} library folder in "
            f"Windows File Explorer (Properties, Security).")


def describe(folder: str) -> dict:
    """How to name a folder to a person, and the command that fixes it.

    The container's own path means nothing on the machine that holds the
    library, so the folder is named by its library and place in it, and the
    command uses Plex's own path for it when that is known."""
    from . import handover
    kind = root = None
    for k, r in _root_settings().items():
        if _under_root(folder, r):
            kind, root = k, r
            break
    if not kind:
        win = os.name == "nt" or _is_windows_path(folder)
        cmd = _win_guidance(folder) if win else f"chmod -R a+rwX {shlex.quote(folder)}"
        return {"label": f'the folder {folder}', "root": False, "cmd": cmd, "windows": win}
    if kind == "library":
        win = os.name == "nt" or _is_windows_path(folder) or _is_windows_path(root)
        if _same_path(folder, root, win):
            cmd = _win_guidance(root) if win else f"chmod a+rwx {shlex.quote(root)}"
            return {"label": "the CouchElephant library folder", "root": True,
                    "cmd": cmd, "windows": win}
        sub = (ntpath if win else os.path).relpath(folder, root)
        cmd = _win_guidance(folder) if win else f"chmod -R a+rwX {shlex.quote(folder)}"
        return {"label": f'the folder "{sub}" in the CouchElephant library',
                "root": False, "cmd": cmd, "windows": win}
    word = "TV" if kind == "shows" else "movies"
    plex = _plex_roots().get(kind)
    if not handover.LIB_DIR:
        plex = root                 # a native install sees the real path
    win = (os.name == "nt" or _is_windows_path(folder)
           or _is_windows_path(root) or _is_windows_path(plex))
    unc = _is_unc_path(folder) or _is_unc_path(plex)
    if _same_path(folder, root, win):
        if win:
            cmd = _win_guidance(plex, word=word, unc=unc)
        else:
            cmd = (f"chmod a+rwx {shlex.quote(plex)}" if plex else
                   f"chmod a+rwx on your {word} library folder itself, and only that folder")
        return {"label": f"the {word} library folder", "root": True,
                "cmd": cmd, "windows": win}
    sub = (ntpath if win else os.path).relpath(folder, root)
    if win:
        if plex and _is_windows_path(plex):
            target = ntpath.join(plex, sub.replace("/", "\\"))
        elif plex:
            target = plex.rstrip("/") + "/" + sub.replace("\\", "/")
        else:
            target = None
        cmd = _win_guidance(target, word=word, unc=unc)
    elif plex:
        cmd = f"chmod -R a+rwX {shlex.quote(plex + '/' + sub)}"
    else:
        cmd = (f"cd to your {word} library folder, then: "
               f"chmod -R a+rwX {shlex.quote(sub)}")
    return {"label": f'the folder "{sub}" in the {word} library', "root": False,
            "cmd": cmd, "windows": win}


def is_unraid() -> bool:
    return os.path.exists(UNRAID_FILE)


def unraid_note() -> str:
    if is_unraid():
        return ("This is Unraid: open Tools, New Permissions, pick the share "
                "and run it. That sets the folders right for every user.")
    return ("On Unraid, use Tools, New Permissions on the share instead. "
            "That sets the folders right for every user.")


def cannot_write(folder: str) -> str:
    return f"CouchElephant cannot write to {describe(folder)['label']}."


def fix_command(blocked: list[str]) -> str:
    """What to run, and where: on the machine that holds the library."""
    ds = [describe(f) for f in blocked]
    unix_ds = [d for d in ds if not d.get("windows")]
    win_ds = [d for d in ds if d.get("windows")]
    parts = []
    if unix_ds:
        text = ("On the machine that holds the library, run:\n"
                + " ; ".join(d["cmd"] for d in unix_ds))
        if any(d["root"] for d in unix_ds):
            text += ("\nThat is the library folder itself, so do not use -R on all of it. "
                     "Make the show's folder there yourself, or fix only that folder's own mode.")
        parts.append(text)
    if win_ds:
        text = "\n".join(d["cmd"] for d in win_ds)
        if any(d["root"] for d in win_ds):
            text += ("\nThat is the library folder itself. "
                     "Make the show's folder there yourself, or give write permission on that folder.")
        parts.append(text)
    return "\n".join(parts)


# ---------- which user ----------

def _owner(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_uid, st.st_gid


def _me() -> tuple[int, int]:
    if hasattr(os, "geteuid"):
        return os.geteuid(), os.getegid()
    return -1, -1


ADVICE_FOLDERS = 50         # folders looked at to see who made the library
ADVICE_ENTRIES = 300        # and the most entries read to find them


def _compute_advice() -> str | None:
    """Which user made the library's folders. A handful are enough: it is the
    same user for all of them, and the library may hold thousands."""
    seen: dict[tuple[int, int], int] = {}
    folders, entries = 0, 0
    for root in library_roots():
        try:
            with os.scandir(root) as it:
                for e in it:
                    if folders >= ADVICE_FOLDERS or entries >= ADVICE_ENTRIES:
                        break
                    entries += 1
                    if (e.name.startswith(".") or e.name in SKIP
                            or not e.is_dir(follow_symlinks=False)):
                        continue
                    o = _owner(e.path)
                    if o:
                        seen[o] = seen.get(o, 0) + 1
                    folders += 1
        except OSError:
            continue
    if not seen:
        return None
    (uid, gid), _ = max(seen.items(), key=lambda kv: kv[1])
    if (uid, gid) == _me() or uid == 0:
        return None
    return (f"Plex made its folders as user {uid}, group {gid}. Run CouchElephant "
            f"as the same user and it can write whatever Plex makes: set PUID={uid} "
            f"and PGID={gid} on the container, then recreate it.")


def _identity() -> list:
    """Who we are: user, group and the other groups. What the advice and the
    squash were worked out for."""
    uid, gid = _me()
    try:
        groups = sorted(os.getgroups())
    except (AttributeError, OSError):
        groups = []
    return [uid, gid, groups]


def _advice_cached():
    """(known, text). Read from the database, never from the library. Advice
    written for another user (the container was recreated with a new PUID) is
    not known: it is worked out again."""
    try:
        got = json.loads(db.get_setting("folders_advice") or "null")
    except ValueError:
        got = None
    if isinstance(got, dict) and got.get("me") == _identity():
        return True, got.get("text")
    return False, None


def _store_advice(text) -> None:
    db.set_setting("folders_advice", json.dumps({"text": text, "me": _identity()}))


def user_advice() -> str | None:
    """Which user made the library's folders, and to run as that user.

    From what the last pass remembered. Until there is one, a short, time-boxed
    look, so a request for the settings never waits on a slow disk."""
    known, text = _advice_cached()
    if known:
        return text
    got = _timed(lambda: (_compute_advice(),), REQUEST_WAIT_SECONDS)
    if got is None:
        return None
    _store_advice(got[0])
    return got[0]


# ---------- the scan: reads only ----------

def _scan(budget: float) -> tuple[list[str], bool]:
    """Every show, movie and season folder, one level under each root and the
    season level below a show, that we cannot write. Stat only. Stops at the
    budget and says it did not finish."""
    end = time.monotonic() + budget
    roots = _root_settings()
    blocked = []
    for kind, root in roots.items():
        if not os.path.isdir(root):
            continue
        for d in _subdirs(root):
            if time.monotonic() > end:
                return blocked, False
            if not quick_writable(d):
                blocked.append(d)
            if kind == "shows":
                for season in _subdirs(d):
                    if not quick_writable(season):
                        blocked.append(season)
    return blocked, True


def scan() -> list[str]:
    return _scan(SCAN_BUDGET_SECONDS)[0]


def _stored() -> dict:
    try:
        return json.loads(db.get_setting("folders_scan") or "{}")
    except ValueError:
        return {}


# ---------- one recording's folder: the real test ----------

def _active_recordings():
    return db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' "
        "AND recorded_by = 'couchelephant' "
        "AND state IN ('scheduled', 'recording', 'finished', 'moving')")


def _blocked_for(rec, real: bool, cache: dict | None = None) -> str | None:
    """The folder that stops this recording, or None."""
    from . import handover
    d = handover.target_dir(rec, cache)
    if not d:
        return None
    near = nearest_existing(d)
    if not near:
        return None
    if real:
        st = _write_test(near)
        if st is UNKNOWN:
            raise _Unknown(near)
        ok = st is not None
        if ok:
            _passed[near] = time.time()
        else:
            _passed.pop(near, None)
    else:
        ok = quick_writable(near)
    return None if ok else near


def _timed(fn, seconds: float):
    """fn() on its own thread, waited for at most `seconds`. None if it did
    not come back. A few that never do are all that are ever left waiting."""
    global _hung
    with _lock:
        if _hung >= 4:
            return None
        _hung += 1
    box = []
    done = threading.Event()

    def run():
        global _hung
        try:
            box.append(fn())
        except Exception as e:  # noqa: BLE001
            log.info("folder check failed: %s", e)
            box.append(None)
        finally:
            with _lock:
                _hung -= 1
            done.set()
    threading.Thread(target=run, daemon=True, name="ce-folder-test").start()
    return box[0] if done.wait(seconds) and box else None


def booking_warning(rec) -> str | None:
    """A sentence for a booking that goes into a folder we cannot write. Waits
    a few seconds at most, and says nothing if the disk does not answer."""
    got = _timed(lambda: (_blocked_for(rec, True),), REQUEST_WAIT_SECONDS)
    near = got[0] if got else None      # no answer is no warning, not a finding
    if not near:
        return None
    with _lock:
        _booking[rec["id"]] = (near, rec["title"] or "")
    return f"{cannot_write(near)} {fix_command([near])}"


def check_recording(rec_id: int) -> None:
    rec = db.one("SELECT * FROM recordings WHERE id = ?", (rec_id,))
    if not rec or rec["state"] not in ("scheduled", "recording", "finished", "moving"):
        with _lock:
            _booking.pop(rec_id, None)
        publish()
        return
    got = _timed(lambda: (_blocked_for(rec, True),), CHECK_SECONDS)
    if got is None:
        # The disk did not answer, or too many tests are stuck: unknown. What
        # was known stays, and the next pass looks again.
        publish()
        return
    near = got[0]
    with _lock:
        if near:
            _booking[rec_id] = (near, rec["title"] or rec["show_title"] or "")
        else:
            _booking.pop(rec_id, None)
    publish()


# ---------- the one notice ----------

def publish(now: int | None = None) -> None:
    """Raise or clear the notice from what is known. Database only: no disk."""
    now = now or int(time.time())
    states = {r["id"]: r["state"] for r in _active_recordings()}
    with _lock:
        for rid in [i for i in _booking if i not in states]:
            del _booking[rid]
        mine = dict(_booking)
    by_folder: dict[str, list[str]] = {}
    red = False
    for rid, (folder, title) in mine.items():
        by_folder.setdefault(folder, []).append(title or "A recording")
        if states.get(rid) != "scheduled":
            red = True
    known = [f for f in _stored().get("blocked", [])]
    blocked = sorted(set(known) | set(by_folder))
    if not blocked:
        health.record([], now, owns=health.FOLDER_CODES)
        return
    health.record([_notice(blocked, by_folder, red)], now, owns=health.FOLDER_CODES)


def _notice(blocked, by_folder, red) -> dict:
    lines = [cannot_write(blocked[0]) if len(blocked) == 1 else
             "CouchElephant cannot write to: " + "; ".join(
                 describe(f)["label"] for f in blocked) + "."]
    for folder, names in sorted(by_folder.items()):
        lines.append(f"{', '.join(sorted(set(names)))} goes into "
                     f"{describe(folder)['label']}.")
    lines.append(fix_command(blocked))
    hint = unraid_note() + " CouchElephant never changes permissions itself."
    advice = _advice_cached()[1]        # remembered: publishing never reads the disk
    if advice:
        hint += " " + advice
    return {
        "code": health.FOLDER_BLOCKED,
        "severity": "bad" if red else "warn",
        "title": ("A recording cannot be saved to Plex"
                  if red else "A Plex library folder will block a recording"),
        "detail": "\n".join(lines),
        "hint": hint,
    }


# ---------- a whole pass: setup, daily, and every few minutes ----------

def refresh(now: int | None = None, rescan: bool = False) -> None:
    """A full pass, on whatever thread calls it. Reads the library when
    `rescan`, looks again at what is known blocked, looks at every active
    recording, and publishes. Never called from the recorder loop or a
    request: use `rescan_soon` or `tick`."""
    global _last_run, _hold_until
    now = now or int(time.time())
    _last_run = time.time()
    if not _root_settings():
        # No library chosen: nothing to be blocked from. Clear what an old
        # one left open.
        db.set_setting("folders_identity", json.dumps(_identity()))
        db.set_setting("folders_scan", json.dumps({"at": now, "blocked": []}))
        with _lock:
            _booking.clear()
        publish(now)
        return
    if not library_roots():
        # Chosen, but not there just now: a mount that blinked. Keep the last
        # result, leave the daily rescan due, and look again in a minute.
        _hold_until = time.time() + 60
        return
    if rescan or _squash_state() is None:
        for r in library_roots():
            _learn_squash(r)
            break
    if rescan:
        _store_advice(_compute_advice())
        _learn_plex_roots()
        found, whole = _scan(SCAN_BUDGET_SECONDS)
        old = _stored().get("blocked", [])
        # An unfinished pass keeps what the last one found beyond its reach.
        if not whole:
            found = sorted(set(found) | set(old))
        at = now
        gone = [r for r in _root_settings().values() if not os.path.isdir(r)]
        if gone:
            # One library folder blinked out of sight: its last results stay,
            # and the pass is due again in a minute.
            found = sorted(set(found) | {
                f for f in old if any(_under_root(f, r) for r in gone)})
            at = _stored().get("at") or 0
            _hold_until = time.time() + 60
        else:
            db.set_setting("folders_identity", json.dumps(_identity()))
        db.set_setting("folders_scan", json.dumps({"at": at, "blocked": found}))
    else:
        still = [f for f in _stored().get("blocked", []) if not quick_writable(f)]
        db.set_setting("folders_scan", json.dumps(
            {"at": _stored().get("at") or now, "blocked": still}))
    cache: dict = {}        # the library is listed once, not per recording
    for rec in _active_recordings():
        with _lock:
            known = rec["id"] in _booking
        try:
            near = _blocked_for(rec, real=known, cache=cache)
        except _Unknown:
            continue            # not ours to touch: what was known stays
        with _lock:
            if near:
                _booking[rec["id"]] = (near, rec["title"] or rec["show_title"] or "")
            else:
                _booking.pop(rec["id"], None)
    publish(now)


def _spawn(fn, *args) -> bool:
    """Run fn on a worker thread. False when there are too many already: a
    disk that hangs must not pile up threads."""
    with _lock:
        _threads[:] = [t for t in _threads if t.is_alive()]
        if len(_threads) >= 8:
            return False
        t = threading.Thread(target=fn, args=args, daemon=True, name="ce-folders")
        _threads.append(t)
    t.start()
    return True


def _pass(rescan: bool) -> None:
    global _running, _again
    while True:
        try:
            refresh(rescan=rescan)
        except Exception as e:  # noqa: BLE001
            log.warning("folder check failed: %s", e)
        with _lock:
            if _again is None:
                _running = False
                return
            rescan, _again = _again, None


def rescan_soon(rescan: bool = True) -> None:
    """Ask for a library pass on its own thread. One at a time: a second
    request while one is going is run once more after it, not alongside."""
    global _running, _again
    with _lock:
        if _running:
            _again = bool(rescan or _again)
            return
        _running = True
    if not _spawn(_pass, rescan):
        with _lock:
            _running = False        # not started, so not running: ask again next time


def tick(now: int | None = None) -> None:
    """From the recorder's loop, so it only decides and starts a thread: the
    daily scan, and a recheck every few minutes so a fixed folder clears."""
    now = now or int(time.time())
    with _lock:
        waiting = sorted(_pending)
        _pending.clear()
    for rec_id in waiting:
        on_booked(rec_id)
    if time.time() < _hold_until:
        return
    try:
        mine = json.loads(db.get_setting("folders_identity") or "null")
    except ValueError:
        mine = None
    if mine != _identity() or now - int(_stored().get("at") or 0) >= DAY:
        # A different user than the last pass (a new PUID) or a day gone by.
        rescan_soon(True)
    elif time.time() - _last_run >= RECHECK_SECONDS:
        rescan_soon(False)


def settle(seconds: float = 20) -> None:
    """Wait for the worker threads. For tests."""
    end = time.time() + seconds
    while time.time() < end:
        with _lock:
            alive = [t for t in _threads if t.is_alive()]
            idle = not _running
        if not alive and idle:
            return
        time.sleep(0.02)


def on_booked(rec_id: int) -> None:
    """A recording was booked. Its own folder is checked on a worker thread,
    so booking never waits on the disk."""
    if not _spawn(check_recording, rec_id):
        with _lock:
            _pending.add(rec_id)        # no thread free: the next tick does it first


def on_start(rec) -> None:
    """The recording has started: this is no longer a risk, it is a problem.
    Called on a thread of its own."""
    try:
        check_recording(rec["id"])
    except Exception as e:  # noqa: BLE001
        log.warning("folder check at the start failed: %s", e)
