"""Where Plex's library folders are on this machine.

Plex gives its own paths (`/media/video/tv`). Here the same folders are mounted
somewhere else, or are the very same path on a native install. This learns the
map and only ever reads folders: `os.listdir`, `os.stat`, `os.access`.
"""
import json
import logging
import os

from .. import db, paths

log = logging.getLogger(__name__)

_DEPTH = 3              # how far under the library mount a tail may sit
_MAX_LISTED = 4000      # folders looked at in one search


def _handover_local(section_key: str) -> str | None:
    """The handover folder setting of this section, as a folder here."""
    for k in ("shows", "movies"):
        if (db.get_setting(f"recorder_{k}_section") or "").strip() != section_key:
            continue
        folder = (db.get_setting(f"recorder_{k}_folder") or "").strip()
        if not folder:
            return None
        lib = paths.library_dir()
        path = os.path.join(str(lib), folder) if lib and not os.path.isabs(folder) else folder
        return path if os.path.isdir(path) else None
    return None


_AMBIGUOUS = object()


def _under_library(plex_location: str):
    """The longest tail of the Plex path that is a folder under the library
    mount: its path, None when there is none, or _AMBIGUOUS when two different
    folders match at that length (never a guess)."""
    lib = paths.library_dir()
    if not lib or not os.path.isdir(lib):
        return None
    parts = [p for p in plex_location.replace("\\", "/").split("/") if p]
    if not parts:
        return None
    lib = str(lib)
    # Every folder within reach, as a path of names under the mount.
    found: list[tuple[str, ...]] = []
    queue = [()]
    listed = 0
    while queue and listed < _MAX_LISTED:
        rel = queue.pop(0)
        try:
            names = sorted(os.listdir(os.path.join(lib, *rel)))
        except OSError:
            continue
        listed += 1
        for n in names:
            if n.startswith("."):
                continue                    # .grab and friends are not libraries
            sub = rel + (n,)
            if os.path.isdir(os.path.join(lib, *sub)):
                found.append(sub)
                if len(sub) < _DEPTH:
                    queue.append(sub)
    for k in range(len(parts), 0, -1):
        tail = tuple(parts[-k:])
        hits = {rel for rel in found if len(rel) >= k and rel[-k:] == tail}
        if len(hits) == 1:
            return os.path.join(lib, *hits.pop())
        if hits:
            return _AMBIGUOUS
    return None


def local_root(plex_location: str, section_key: str | None = None) -> str | None:
    """The folder here that is this Plex location, or None."""
    lib = paths.library_dir()
    if (not lib or plex_location.startswith(str(lib).rstrip("/") + "/")) \
            and os.path.isdir(plex_location):
        return plex_location
    got = _under_library(plex_location)
    if got is _AMBIGUOUS:
        return None
    if got:
        return got
    if section_key is not None:
        return _handover_local(section_key)
    return None


def _readable(folder: str | None) -> bool:
    if not folder:
        return False
    try:
        os.listdir(folder)
        return True
    except OSError:
        return False


def learn(plex) -> list[dict]:
    """The DVR's sections with their folders here, stored as `plexrec_sections`."""
    wanted = {str(r["target_section"]) for r in db.query(
        "SELECT DISTINCT target_section FROM plex_subscriptions "
        "WHERE target_section IS NOT NULL AND target_section != ''")}
    for k in ("shows", "movies"):
        v = (db.get_setting(f"recorder_{k}_section") or "").strip()
        if v:
            wanted.add(v)
    out = []
    for d in plex.library_sections():
        key = str(d.get("key"))
        locs = []
        for loc in d.get("Location") or []:
            pp = (loc.get("path") or "").rstrip("/")
            if pp:
                locs.append({"plex": pp, "local": local_root(pp, key)})
        holds_grab = any(x["local"] and os.path.isdir(os.path.join(x["local"], ".grab"))
                         for x in locs)
        if key in wanted or holds_grab:
            out.append({"key": key, "title": d.get("title") or "",
                        "type": d.get("type") or "", "locations": locs})
    db.set_setting("plexrec_sections", json.dumps(out))
    return out


def sections() -> list[dict]:
    try:
        got = json.loads(db.get_setting("plexrec_sections") or "[]")
    except ValueError:
        return []
    return got if isinstance(got, list) else []


def to_local(plex_path: str) -> str | None:
    """A file's path as Plex says it, as a path here. None when its folder
    has no sure place here."""
    best = None
    for s in sections():
        for loc in s.get("locations") or []:
            root = loc.get("plex") or ""
            if plex_path == root or plex_path.startswith(root + "/"):
                if loc.get("local") and (best is None or len(root) > len(best[0])):
                    best = (root, loc["local"])
    if not best:
        return None
    return os.path.join(best[1], plex_path[len(best[0]):].lstrip("/"))


def grab_dirs(section_key: str | None = None) -> list[str]:
    """The `.grab` folders that exist here, for one section or all."""
    out = []
    for s in sections():
        if section_key is not None and s.get("key") != str(section_key):
            continue
        for loc in s.get("locations") or []:
            g = os.path.join(loc["local"], ".grab") if loc.get("local") else None
            if g and os.path.isdir(g) and g not in out:
                out.append(g)
    return out


def unreadable() -> list[dict]:
    """Locations with no folder here, or one that cannot be read."""
    out = []
    for s in sections():
        for loc in s.get("locations") or []:
            if not _readable(loc.get("local")):
                out.append({"key": s["key"], "title": s.get("title") or "",
                            "plex": loc["plex"]})
    return out
