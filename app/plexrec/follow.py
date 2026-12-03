"""Read-only follower for an in-progress Plex .grab file.

Copies bytes from Plex's growing `.grab` file into CouchElephant's own
`broadcast.ts` without ever writing or locking inside a Plex folder, so
`recorder.Converter`, `ondemand` and `adskip` work identically on Plex rows.
"""
import ctypes
import logging
import os
import threading
import time

from .. import db, recorder

log = logging.getLogger(__name__)

POLL_SECONDS = 5.0
CHUNK_SIZE = 1024 * 1024
STALE_AFTER_END = 90

_MOUNTS_FILE = "/proc/mounts"
_NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "fuse.sshfs"}
_growth_seen: dict[tuple[int, str], tuple[int, float]] = {}


def open_readonly(path: str) -> int:
    """Open `path` read-only with no lock. On Windows, allow delete/rename
    while open so Plex can still move the file at the end."""
    if os.name == "nt":
        import msvcrt
        generic_read = 0x80000000
        share_all = 0x00000001 | 0x00000002 | 0x00000004
        open_existing = 3
        attr_normal = 0x00000080
        invalid = ctypes.c_void_p(-1).value
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        handle = k32.CreateFileW(
            path, generic_read, share_all, None, open_existing, attr_normal, None)
        if handle is None or handle == invalid:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return msvcrt.open_osfhandle(handle, os.O_RDONLY)
        except Exception:
            k32.CloseHandle(handle)
            raise
    return os.open(path, os.O_RDONLY)


def _unescape_mount(raw: str) -> str:
    return (raw.replace("\\040", " ")
               .replace("\\011", "\t")
               .replace("\\012", "\n")
               .replace("\\134", "\\"))


def needs_reopen(path: str) -> bool:
    """True when holding an open descriptor across ticks can block moves or
    miss updates: network mounts (NFS/SMB/SSHFS) and Windows UNC paths."""
    if path.startswith("\\\\") or (os.name == "nt" and path.startswith("//")):
        return True
    try:
        with open(_MOUNTS_FILE, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return False
    real = os.path.realpath(path)
    best_len = -1
    best_fs = ""
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mp = _unescape_mount(parts[1])
        fstype = parts[2]
        if mp == "/" or real == mp or real.startswith(mp.rstrip("/") + "/"):
            if len(mp) > best_len:
                best_len = len(mp)
                best_fs = fstype
    return best_fs in _NETWORK_FS


class Follower(threading.Thread):
    """Tails `src` read-only every 5 s in 1 MiB chunks into `dest`."""

    def __init__(self, rec_id: int, src: str, dest: str, reopen: bool = False):
        super().__init__(daemon=True, name=f"plexrec-follow-{rec_id}")
        self.rec_id = rec_id
        self.src = src
        self.dest = dest
        self.reopen = reopen
        self._offset = os.path.getsize(dest) if os.path.exists(dest) else 0
        self.bytes: int = self._offset
        self.error: str | None = None
        self.gaps: list[dict] = []
        self.box_id: int | None = None
        self.connected_at: int | None = int(time.time()) if self._offset > 0 else None
        self.state: str = "copying"
        self._halt = threading.Event()
        self._drain = True

    def _step(self, fd: int | None, draining: bool = False) -> bool:
        close_after = False
        if self.reopen:
            try:
                fd = open_readonly(self.src)
                close_after = True
            except FileNotFoundError:
                return not draining
            except OSError as e:
                self.error = str(e)
                self.state = "incomplete"
                self._halt.set()
                return False
        assert fd is not None
        try:
            src_size = os.fstat(fd).st_size
            if src_size < self._offset:
                self.state = "incomplete"
                self._halt.set()
                return False
            if src_size > self._offset:
                os.lseek(fd, self._offset, os.SEEK_SET)
                os.makedirs(os.path.dirname(self.dest), exist_ok=True)
                with open(self.dest, "ab") as out:
                    while not (self._halt.is_set() and not self._drain):
                        chunk = os.read(fd, CHUNK_SIZE)
                        if not chunk:
                            break
                        out.write(chunk)
                        out.flush()
                        self._offset += len(chunk)
                        self.bytes = self._offset
                        if not self.connected_at:
                            self.connected_at = int(time.time())
                        self.error = None
        except OSError as e:
            self.error = str(e)
            self.state = "incomplete"
            self._halt.set()
            return False
        finally:
            if close_after:
                try:
                    os.close(fd)
                except OSError:
                    pass
        return True

    def run(self) -> None:
        os.makedirs(os.path.dirname(self.dest), exist_ok=True)
        fd: int | None = None
        try:
            if not self.reopen:
                try:
                    fd = open_readonly(self.src)
                except OSError as e:
                    self.error = str(e)
                    self.state = "incomplete"
                    return
            while not self._halt.is_set():
                if not self._step(fd):
                    break
                self._halt.wait(POLL_SECONDS)
            if self._drain and self.state != "incomplete":
                self._step(fd, draining=True)
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if self.state == "copying":
                self.state = "complete"

    def stop(self, drain: bool = True) -> None:
        self._drain = drain
        self._halt.set()


def should_end(rec, now: int) -> bool:
    """True when Plex finished or stopped writing this recording."""
    gid = rec["plex_grab_id"]
    if gid:
        g = db.one("SELECT status FROM plex_grabs WHERE id = ?", (gid,))
        if g is None or g["status"] != "inprogress":
            return True
    src = rec["plex_src_path"] or ""
    if src and not os.path.exists(src):
        return True
    end_at = rec["stops_at"] if rec["stops_at"] is not None else rec["ends_at"]
    if src and end_at is not None:
        try:
            st = os.stat(src)
        except OSError:
            return True
        key = (rec["id"], src)
        prev = _growth_seen.get(key)
        if prev is None:
            grew_at = (st.st_mtime
                       if st.st_mtime <= now and now - st.st_mtime < 86400
                       else float(now))
            _growth_seen[key] = (st.st_size, grew_at)
        else:
            last_size, grew_at = prev
            if st.st_size > last_size:
                grew_at = float(now)
                _growth_seen[key] = (st.st_size, grew_at)
        if now >= end_at + STALE_AFTER_END and now - grew_at >= STALE_AFTER_END:
            return True
    return False


def forget(rec_id: int) -> None:
    """Drop cached growth tracking once a recording's follower ends."""
    for key in [k for k in _growth_seen if k[0] == rec_id]:
        _growth_seen.pop(key, None)


def start(rec, src: str) -> None:
    """Start following `src` for `rec` if not already running."""
    if recorder.busy(rec["id"]):
        return
    dest = recorder.broadcast_path(rec["uid"])
    follower = Follower(rec["id"], src, dest, needs_reopen(src))
    cols = {"plex_copy_state": "copying"}
    if not rec["plex_src_path"]:
        cols["plex_src_path"] = src
    recorder._set(rec["id"], **cols)
    recorder.start_follow(rec, follower)
