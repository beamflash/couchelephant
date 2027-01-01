"""The part of a restore that comes from the database copy in an archive.

An export carries decisions, each named the same way on any machine. Tuners,
playlists, guide sources and the guide links of channels are tied together by
row numbers, so they are not in it. A scheduled backup also holds the database
file, and this reads them back out of that copy.

Rows are matched by name, never by number, and nothing here is removed: a
playlist added since the backup stays. The file itself is never put in place of
the running one, because it would also bring back an old list of recordings and
lose the ones made since.
"""
import contextlib
import io
import json
import os
import sqlite3
import tempfile
import zipfile

from . import db, playlist, portable, tunerbox
from .guides import RUN_LOCK
from .guides import index as guide_index

ENTRY = "sqlite/couchelephant.db"
LOCK_WAIT = 60

# What belongs to the machine that wrote it, not to the setup.
_LOCAL = frozenset(("id", "last_ok_at", "last_error", "next_run_at", "last_seen", "error",
                    "cli_path", "cli_version", "auth_state", "auth_checked_at",
                    "auth_expires_at", "paused_reason", "paused_until",
                    "consecutive_fails"))
# What a person chose on a channel, besides its guide link.
_CHOICES = ("hidden", "prefer", "user_number")


@contextlib.contextmanager
def opened(blob: bytes):
    """The database copy inside an archive, read only, or None when it has
    none. A damaged one is refused, before anything is changed."""
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            raw = z.read(ENTRY) if ENTRY in z.namelist() else None
    except zipfile.BadZipFile:
        raw = None                  # the import says so in its own words
    if raw is None:
        yield None
        return
    fd, path = tempfile.mkstemp(suffix=".db")
    con = None
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
            con.row_factory = sqlite3.Row
            con.execute("SELECT 1 FROM settings LIMIT 1").fetchone()
            sound = con.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        except sqlite3.Error:
            sound = False
        if not sound:
            raise portable.ImportError_("the database copy inside that archive is damaged. "
                                        "Nothing was changed.")
        yield con
    finally:
        if con is not None:
            con.close()
        os.unlink(path)


def _rows(copy, table):
    """Every row of a table, as dicts. An older copy may not have the table."""
    try:
        return [dict(r) for r in copy.execute(f"SELECT * FROM {table}")]
    except sqlite3.OperationalError:
        return []


def _put(c, table, row, here) -> int:
    """Write one row over `here`, or as a new one. Answers its id here."""
    have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
    row = {k: v for k, v in row.items() if k in have and k not in _LOCAL}
    if here:
        c.execute(f"UPDATE {table} SET " + ", ".join(f"{k} = ?" for k in row)
                  + " WHERE id = ?", [*row.values(), here["id"]])
        return here["id"]
    return c.execute(f"INSERT INTO {table} ({', '.join(row)}) "
                     f"VALUES ({', '.join('?' * len(row))})", list(row.values())).lastrowid


def _twin(c, table, name, taken, kind=None):
    """The row here with this name that no other row of the copy has claimed."""
    sql, args = f"SELECT * FROM {table} WHERE name = ?", [name]
    if kind is not None:
        sql, args = sql + " AND kind = ?", [name, kind]
    return next((r for r in c.execute(sql + " ORDER BY id", args).fetchall()
                 if r["id"] not in taken), None)


def _keep_secrets(row, here, cols):
    """A backup made without secrets has them blank. Keep the ones held here."""
    for col in cols:
        if here and row.get(col) in (None, "", "{}"):
            row[col] = here[col]


def _tuners(c, copy):
    for row in _rows(copy, "tuner_boxes"):
        if row.get("kind") == "m3u":
            continue                # a playlist makes its own
        here = c.execute("SELECT * FROM tuner_boxes WHERE address = ? "
                         "OR (device_id = ? AND COALESCE(device_id, '') != '') LIMIT 1",
                         (row["address"], row["device_id"])).fetchone()
        if here:
            row["address"] = here["address"]    # the box may have moved since
        _put(c, "tuner_boxes", row, here)


def _playlists(c, copy, missing):
    ids = {}
    for row in _rows(copy, "playlists"):
        here = _twin(c, "playlists", row["name"], ids.values())
        _keep_secrets(row, here, ("location", "headers"))
        if not row["location"]:
            missing.append(row["name"])
        ids[row["id"]] = _put(c, "playlists", row, here)
    for row in _rows(copy, "playlist_channels"):
        if row["playlist_id"] not in ids:
            continue
        row["playlist_id"] = ids[row["playlist_id"]]
        here = c.execute("SELECT * FROM playlist_channels WHERE playlist_id = ? "
                         "AND ext_key = ?", (row["playlist_id"], row["ext_key"])).fetchone()
        _keep_secrets(row, here, ("url",))
        _put(c, "playlist_channels", row, here)
    return list(ids.values())


def _guides(c, copy, missing):
    ids = {}
    for row in _rows(copy, "guide_sources"):
        if row["kind"] == "plex":
            here = c.execute("SELECT * FROM guide_sources WHERE kind = 'plex'").fetchone()
        else:
            here = _twin(c, "guide_sources", row["name"], ids.values(), row["kind"])
        theirs = db.unjs(row["settings"], {})
        ours = db.unjs(here["settings"], {}) if here else {}
        for k, v in theirs.items():
            if v == "" and ours.get(k):
                theirs[k] = ours[k]
        row["settings"] = json.dumps(theirs)
        need = {"xmltv": "location", "sd": "username"}.get(row["kind"])
        if need and not theirs.get(need):
            missing.append(row["name"])
        ids[row["id"]] = _put(c, "guide_sources", row, here)
    c.execute("UPDATE guide_sources SET next_run_at = 0 "
              "WHERE kind != 'hdhomerun' OR last_ok_at IS NULL")
    return ids


def _channels(c, copy, sources):
    """The choices made on channels: the guide link, hidden, number, tuner kind."""
    guide = {r["id"]: r for r in _rows(copy, "guide_channels")}
    for row in _rows(copy, "channels"):
        by_hand = row.get("guide_link_by") == "user"
        chosen = {k: row[k] for k in _CHOICES if k in row}
        here = c.execute("SELECT * FROM channels WHERE vcn = ?", (row["vcn"],)).fetchone()
        if not here:
            if not by_hand and not any(chosen.values()):
                continue            # the next sync makes it
            c.execute("INSERT INTO channels (vcn, call_sign, title, identifier, tvg_id, "
                      "made_by) VALUES (?, ?, ?, ?, ?, ?)",
                      tuple(row.get(k) for k in ("vcn", "call_sign", "title", "identifier",
                                                 "tvg_id", "made_by")))
        if by_hand:
            target = guide.get(row["guide_channel_id"])
            if target is None:
                chosen.update(guide_channel_id=None, guide_link_by="user")      # No guide
            elif target["source_id"] in sources:
                target = {**target, "source_id": sources[target["source_id"]]}
                held = c.execute("SELECT * FROM guide_channels WHERE source_id = ? "
                                 "AND ext_id = ?",
                                 (target["source_id"], target["ext_id"])).fetchone()
                chosen.update(guide_link_by="user", guide_channel_id=(
                    held["id"] if held else _put(c, "guide_channels", target, None)))
        elif here and here["guide_link_by"] == "user":
            chosen.update(guide_channel_id=None, guide_link_by=None)    # automatic again
        if chosen:
            c.execute("UPDATE channels SET " + ", ".join(f"{k} = ?" for k in chosen)
                      + " WHERE vcn = ?", [*chosen.values(), row["vcn"]])


def _ai(c, copy):
    have = {r[1] for r in c.execute("PRAGMA table_info(ai_providers)")}
    for row in _rows(copy, "ai_providers"):
        here = c.execute("SELECT * FROM ai_providers WHERE id = ?", (row["id"],)).fetchone()
        _keep_secrets(row, here, ("api_key",))
        row = {k: v for k, v in row.items() if k in have and (k == "id" or k not in _LOCAL)}
        sets = ", ".join(f"{k} = excluded.{k}" for k in row if k != "id")
        c.execute(f"INSERT INTO ai_providers ({', '.join(row)}) "
                  f"VALUES ({', '.join('?' * len(row))}) ON CONFLICT(id) DO UPDATE SET {sets}",
                  list(row.values()))


@contextlib.contextmanager
def no_refresh():
    """Hold off the guide and playlist runs while a restore writes."""
    if not RUN_LOCK.acquire(timeout=LOCK_WAIT):
        raise portable.ImportError_("a guide refresh is running. Nothing was changed. "
                                    "Wait for it to end and restore again.")
    try:
        yield
    finally:
        RUN_LOCK.release()


def bring_back(copy) -> list[str]:
    """Put the setup in an archive's database copy back. Answers the names of
    the playlists and guides whose link or sign-in has to be typed again. Call it
    inside `no_refresh`."""
    missing: list[str] = []
    with db.tx() as c:
        _tuners(c, copy)
        lists = _playlists(c, copy, missing)
        _channels(c, copy, _guides(c, copy, missing))
        _ai(c, copy)
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channels_fts(c)
    for playlist_id in lists:
        playlist._sync_box(playlist_id)
    guide_index.bump_meta_version()
    tunerbox.reset_cache()
    db.init()                       # a house with its sources back is set up
    return sorted(missing)
