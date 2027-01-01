"""Removing a guide source: what goes, what it would cost, and the doing of it.

The counts the dialog shows and the purge itself read the same rows, so the
sentence cannot promise what the purge does not do. A recording, its title,
its episode text and its library file are never touched here, and neither is a
pass. A recording that is on right now is never stopped.
"""
import logging
import os
import shutil
import time

from . import db, paths, recorder
from .guides import KINDS

log = logging.getLogger("couchelephant.purge")


class Refused(Exception):
    """This source cannot be removed this way. The text is safe to show."""


def _kind(row):
    cls = KINDS.get(row["kind"])
    if cls is None and row["kind"] == "sd":
        # Switched off in code, the rows can still be removed.
        from .guides.sd import SdSource as cls
    return cls() if cls else None


def pictures_dir(source_id):
    """Where a source keeps pictures it downloaded, if it keeps any."""
    return paths.data_dir() / "pictures" / str(source_id)


def _cached_files(source_id) -> list:
    root = pictures_dir(source_id)
    out = []
    if root.is_dir():
        for base, _dirs, names in os.walk(root):
            out += [os.path.join(base, n) for n in names]
    return out


def _mine(sid):
    """Programs and airings this source supplies, as SQL."""
    return f"(SELECT guid FROM programs WHERE source_id = {int(sid)})"


def _upcoming(sid, now):
    """Our bookings that have not started and come from this source."""
    return db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' AND state = 'scheduled' "
        "AND starts_at > ? AND (program_guid IN " + _mine(sid) + " OR airing_id IN "
        "(SELECT a.id FROM airings a WHERE a.program_guid IN " + _mine(sid) + "))",
        (now,))


def _elsewhere(rec, sid):
    """Another enabled source's airing of the same show at the same time (same
    channel, start and end, and the title or series name agrees), or None. A
    different show that starts at the same minute is not the same booking."""
    names = {(n or "").strip().lower() for n in (rec["title"], rec["show_title"])} - {""}
    for o in db.query(
            "SELECT a.id, a.program_guid, p.title, p.grandparent_title FROM airings a "
            "JOIN programs p ON p.guid = a.program_guid "
            "LEFT JOIN guide_sources s ON s.id = p.source_id "
            "WHERE a.channel_vcn = ? AND a.begins_at = ? AND a.ends_at = ? "
            "AND COALESCE(p.source_id, -1) != ? AND COALESCE(s.enabled, 1) = 1",
            (rec["channel_vcn"], rec["begins_at"], rec["ends_at"], sid)):
        theirs = {(n or "").strip().lower() for n in (o["title"], o["grandparent_title"])}
        if names & theirs:
            return o
    return None


def _split(sid, now):
    """(bookings found only through this source, bookings another source
    also carries as (recording, that airing))."""
    cancel, keep = [], []
    for rec in _upcoming(sid, now):
        other = _elsewhere(rec, sid)
        if other:
            keep.append((rec, other))
        else:
            cancel.append(rec)
    return cancel, keep


def _n(sql, params=()):
    return db.one(sql, params)[0]


def counts(row, now: int | None = None) -> dict:
    now = int(time.time()) if now is None else now
    sid = row["id"]
    src = _kind(row)
    extra = src.purge_counts(row) if src else {}
    cancel, _ = _split(sid, now)
    urls = db.one(
        "SELECT COUNT(*) FROM (SELECT thumb AS u FROM programs WHERE source_id = ? "
        "UNION SELECT art FROM programs WHERE source_id = ? "
        "UNION SELECT logo_url FROM guide_channels WHERE source_id = ?) "
        "WHERE u IS NOT NULL AND u != ''", (sid, sid, sid))[0]
    going = {r["id"] for r in cancel}
    stay = len([r for r in db.query(
        "SELECT id FROM recordings WHERE kind = 'recording' AND program_guid IN "
        + _mine(sid)) if r["id"] not in going])
    return {
        "lineups": int(extra.get("lineups") or 0),
        "days_of_guide": _n(
            "SELECT COUNT(DISTINCT begins_at / 86400) FROM airings "
            "WHERE program_guid IN " + _mine(sid)),
        "pictures": (extra["pictures"] if "pictures" in extra
                     else urls + len(_cached_files(sid))),
        "cancels": len(cancel),
        "recordings_stay": stay,
    }


def _plural(n, one, many=None):
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def text(c: dict) -> str:
    """The dialog sentence. A part that is zero is left out."""
    parts = []
    if c["lineups"]:
        parts.append(_plural(c["lineups"], "lineup"))
    if c["days_of_guide"]:
        parts.append(_plural(c["days_of_guide"], "day of guide", "days of guide"))
    if c["pictures"]:
        parts.append(_plural(c["pictures"], "picture"))
    cancels = (_plural(c["cancels"], "upcoming recording")) if c["cancels"] else ""
    if parts and cancels:
        s = "Removes " + ", ".join(parts) + ", and cancels " + cancels + "."
    elif parts:
        s = "Removes " + ", ".join(parts[:-1]) + (", and " if len(parts) > 2 else
                                                  " and " if len(parts) == 2 else "") \
            + parts[-1] + "."
    elif cancels:
        s = "Cancels " + cancels + "."
    else:
        s = "Removes this guide source."
    if c["recordings_stay"]:
        n = c["recordings_stay"]
        s += (f" Your {n:,} recordings stay." if n != 1 else " Your 1 recording stays.")
    return s


def preview(row) -> dict:
    c = counts(row)
    return {**c, "text": text(c)}


def purge(row) -> dict:
    """Remove the source. Answers what was removed. Bookings come off first,
    then every row goes in one transaction, then files, which can fail
    without undoing anything."""
    if row["kind"] == "plex":
        raise Refused("Plex is removed in Settings, Channel sources, Plex server")
    sid = row["id"]
    now = int(time.time())
    before = counts(row, now)
    cancel, keep = _split(sid, now)
    for rec in cancel:
        # Checked again under the recorder's lock: one that just started stays.
        recorder.cancel_if_waiting(rec["id"])
    src = _kind(row)
    with db.tx() as c:
        for rec, other in keep:
            c.execute("UPDATE recordings SET airing_id = ?, program_guid = ? WHERE id = ?",
                      (other["id"], other["program_guid"], rec["id"]))
        mine = _mine(sid)
        urls = [r[0] for r in c.execute(
            "SELECT thumb FROM programs WHERE source_id = ? AND thumb != '' "
            "UNION SELECT art FROM programs WHERE source_id = ? AND art != '' "
            "UNION SELECT logo_url FROM guide_channels WHERE source_id = ? "
            "AND logo_url != ''", (sid, sid, sid))]
        # Library pictures kept for this source's recordings (lib: keys).
        keys_ = [r[0] for r in c.execute(
            "SELECT plex_rating_key FROM recordings WHERE plex_rating_key IS NOT NULL "
            "AND program_guid IN " + mine)]
        # The picture paths copied at booking go; the card is drawn instead.
        c.execute("UPDATE recordings SET art = NULL, thumb = NULL "
                  "WHERE program_guid IN " + mine)
        # A link into a channel that is going, a user's too, is gone with it.
        c.execute("UPDATE channels SET guide_channel_id = NULL, guide_link_by = NULL "
                  "WHERE guide_channel_id IN "
                  "(SELECT id FROM guide_channels WHERE source_id = ?)", (sid,))
        c.execute("UPDATE channels SET guide_source_id = NULL WHERE guide_source_id = ?",
                  (sid,))
        c.execute("DELETE FROM airings WHERE program_guid IN " + mine)
        c.execute("DELETE FROM programs WHERE source_id = ?", (sid,))
        c.execute("DELETE FROM guide_channels WHERE source_id = ?", (sid,))
        if src:
            src.purge(row, c)
        # The settings and the login live on this row.
        c.execute("DELETE FROM guide_sources WHERE id = ?", (sid,))
        from .guides import index as guide_index
        guide_index.rebuild_channel_genres(c, now=now)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()
    _files(sid, urls, keys_)
    try:
        from .guides import linking
        linking.link_all()
    except Exception:
        log.exception("could not re-link channels after a source was removed")
    log.info("guide source removed: %d bookings canceled", len(cancel))
    return before


def _files(sid, urls, lib_keys=()) -> None:
    failed = 0
    try:
        from .routes import art
        art.forget(urls, lib_keys)
    except Exception:
        log.exception("could not clear the picture cache")
    root = pictures_dir(sid)
    if root.is_dir():
        shutil.rmtree(root, onerror=lambda *_a: None)
        if root.exists():
            failed += 1
    # A download left behind by a run, when no other file source needs the folder.
    if not db.one("SELECT 1 FROM guide_sources WHERE kind IN ('xmltv', 'hdhomerun')"):
        tmp = paths.data_dir() / "xmltv-tmp"
        if tmp.is_dir():
            for old in tmp.iterdir():
                try:
                    os.remove(old)
                except OSError:
                    failed += 1
    if failed:
        log.warning("%d leftover files of a removed source could not be deleted", failed)


# ---------- playlists ----------

def _playlist_vcns(pid) -> list:
    return [r["vcn"] for r in db.query(
        "SELECT vcn FROM playlist_channels WHERE playlist_id = ? AND vcn IS NOT NULL", (pid,))]


def _waiting_on(vcns, now):
    """Bookings that have not started on one of these numbers. Nothing else
    carries a playlist's number, so none of them can still be recorded."""
    out = []
    for i in range(0, len(vcns), 500):
        part = vcns[i:i + 500]
        out += db.query(
            "SELECT id FROM recordings WHERE kind = 'recording' AND state = 'scheduled' "
            "AND starts_at > ? AND channel_vcn IN (" + ",".join("?" * len(part)) + ")",
            (now, *part))
    return out


def playlist_counts(pl, now: int | None = None) -> dict:
    now = int(time.time()) if now is None else now
    vcns = _playlist_vcns(pl["id"])
    cancels = len(_waiting_on(vcns, now))
    # Every entry goes, switched on or not.
    on = db.one("SELECT COUNT(*) FROM playlist_channels WHERE playlist_id = ?", (pl["id"],))[0]
    kept = 0
    for i in range(0, len(vcns), 500):
        part = vcns[i:i + 500]
        kept += db.one("SELECT COUNT(*) FROM recordings WHERE kind = 'recording' AND "
                       "state IN ('finished', 'moving', 'in_plex') AND channel_vcn IN ("
                       + ",".join("?" * len(part)) + ")", part)[0]
    return {"channels": on, "cancels": cancels, "recordings_stay": kept}


def playlist_text(c: dict) -> str:
    s = "Removes " + (_plural(c["channels"], "channel") if c["channels"] else "this playlist")
    if c["cancels"]:
        s += ", and cancels " + _plural(c["cancels"], "upcoming recording")
    s += "."
    if c["recordings_stay"]:
        n = c["recordings_stay"]
        s += f" Your {n:,} recordings stay." if n != 1 else " Your 1 recording stays."
    return s


def playlist_preview(pl) -> dict:
    c = playlist_counts(pl)
    return {**c, "text": playlist_text(c)}


def purge_playlist(pl) -> dict:
    """Remove a playlist: its upcoming bookings, its channels, its tuner row.
    A recording on air is not stopped, and finished ones stay."""
    from . import playlist as plmod
    from .guides import index as guide_index
    pid = pl["id"]
    now = int(time.time())
    before = playlist_counts(pl, now)
    vcns = _playlist_vcns(pid)
    for rec in _waiting_on(vcns, now):
        recorder.cancel_if_waiting(rec["id"])
    with db.tx() as c:
        c.execute("DELETE FROM playlist_channels WHERE playlist_id = ?", (pid,))
        c.execute("DELETE FROM playlists WHERE id = ?", (pid,))
        # Its channel rows go, so a later playlist landing on the same number
        # starts clean. One a recording, pass or booking leans on stays, still
        # marked as a playlist's: no entry holds it, so listings leave it out,
        # and its number stays taken.
        still_in_pl = {
            r[0]
            for r in c.execute(
                "SELECT DISTINCT vcn FROM playlist_channels WHERE vcn IS NOT NULL"
            )
        }
        candidates = [v for v in dict.fromkeys(vcns) if v not in still_in_pl]
        if candidates:
            used = (
                plmod._in_use_vcns(c, candidates)
                if len(candidates) > 50
                else {v for v in candidates if plmod._in_use(c, v)}
            )
            to_delete = [(v,) for v in candidates if v not in used]
            if to_delete:
                c.executemany(
                    "DELETE FROM channels WHERE vcn = ? AND made_by = 'm3u'",
                    to_delete,
                )
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channels_fts(c)
        c.execute(
            "DELETE FROM channel_genres WHERE NOT EXISTS ("
            "SELECT 1 FROM channels ch WHERE ch.vcn = channel_genres.channel_vcn AND ch.shown = 1)"
        )
    plmod._sync_box(pid)
    guide_index.bump_meta_version()
    log.info("playlist removed: %d bookings canceled", before["cancels"])
    return before
