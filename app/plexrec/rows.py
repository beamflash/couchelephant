"""A row for every finished Plex DVR recording, so it is listed and plays.

Plex's recordings are library items. CouchElephant lists them next to its own
and plays them from Plex's file on this machine, never by asking Plex to
stream. A Plex row has `recorded_by = 'plex'`, state `in_plex`.
"""
import json
import logging
import uuid

import httpx

from .. import db, recorder
from ..plex import PlexError
from . import PLEX, flag, places

log = logging.getLogger(__name__)

PAGE = 100


def is_dvr_item(item: dict) -> bool:
    """A recording Plex made, not something added to the library by hand.
    Until the probe on a real Plex says otherwise: an MPEG-TS file ending .ts."""
    media = (item.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    return (media.get("container") == "mpegts"
            and str(part.get("file") or "").lower().endswith(".ts"))


def _item_path(item: dict) -> str:
    media = (item.get("Media") or [{}])[0]
    return str((media.get("Part") or [{}])[0].get("file") or "")


def _hidden_key(rating_key: str) -> str:
    return f"item:{rating_key}"


def _known(rating_key: str, path: str | None) -> bool:
    """Already a row, ours or Plex's, by Plex's key or by the file."""
    if db.one("SELECT 1 FROM recordings WHERE plex_rating_key = ?", (rating_key,)):
        return True
    return bool(path and db.one("SELECT 1 FROM recordings WHERE plex_path = ?", (path,)))


def _marks() -> dict:
    try:
        got = json.loads(db.get_setting("plexrec_scan_mark") or "{}")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _is_sport(guid: str | None) -> bool:
    return bool(guid and db.one(
        "SELECT 1 FROM programs WHERE guid = ? AND section = 'sports'", (guid,)))


def _channel_of(guid: str | None):
    """The channel Plex's schedule knew this program on, when it still does."""
    if not guid:
        return None, None
    g = db.one("SELECT channel_vcn FROM plex_grabs WHERE guid = ? AND channel_vcn IS NOT NULL "
               "ORDER BY begins_at DESC LIMIT 1", (guid,))
    if not g:
        return None, None
    ch = db.one("SELECT title FROM channels WHERE vcn = ?", (g["channel_vcn"],))
    return g["channel_vcn"], (ch["title"] if ch else None)


def row_from_item(item: dict, section_key: str, now: int) -> int:
    """Make the row for one Plex DVR item. Returns its id."""
    movie = item.get("type") == "movie"
    title = item.get("title") or ""
    show = title if movie else (item.get("grandparentTitle") or title)
    added = int(item.get("addedAt") or now)
    dur = int((item.get("duration") or 0) / 1000)
    offset = (item.get("viewOffset") or 0) / 1000
    watched = int(item.get("lastViewedAt") or now) \
        if (item.get("viewCount") or 0) > 0 and not offset else None
    guid = item.get("guid")
    vcn, ch_title = _channel_of(guid)
    year = item.get("year")
    cols = {
        "uid": uuid.uuid4().hex, "kind": "recording", "state": "in_plex",
        "recorded_by": PLEX, "source": "plex", "plex_copy_state": "none",
        "plex_rating_key": str(item["ratingKey"]), "plex_section": str(section_key),
        "plex_path": places.to_local(_item_path(item)),
        "program_guid": guid, "title": title, "show_title": show,
        "ptype": "movie" if movie else "episode",
        "season": None if movie else item.get("parentIndex"),
        "episode": None if movie else item.get("index"),
        "year": year if isinstance(year, int) else None,
        "section": "sports" if _is_sport(guid) else None,
        "channel_vcn": vcn, "channel_title": ch_title,
        "begins_at": added - dur, "ends_at": added,
        "starts_at": added - dur, "stops_at": added,
        "started_at": added - dur, "ended_at": added, "moved_at": added,
        "position": offset, "watched_through_at": watched,
        "created_at": now, "updated_at": now,
    }
    names = ", ".join(cols)
    with db.tx() as c:
        cur = c.execute(f"INSERT INTO recordings ({names}) VALUES "
                        f"({', '.join('?' * len(cols))})", list(cols.values()))
    return cur.lastrowid


def _section_ready(section: dict) -> bool:
    """Every folder of the section has a sure place here."""
    locs = section.get("locations") or []
    return bool(locs) and all(x.get("local") for x in locs)


def scan_finished(plex, now: int) -> int:
    """Rows for the finished DVR recordings Plex has that are not rows yet.
    Newest first, a page at a time, stopping at what the last scan saw.
    Returns how many rows were made."""
    if not flag("plexrec_scan_finished"):
        return 0
    made = 0
    marks = _marks()
    for s in places.sections():
        if s.get("type") not in ("movie", "show") or not _section_ready(s):
            continue                        # no sure folder here: nothing listed
        key = s["key"]
        type_ = 1 if s["type"] == "movie" else 4
        mark = int(marks.get(key) or 0)
        newest, start, done = mark, 0, False
        while not done:
            page = plex.recently_added(key, type_, start, PAGE)
            if not page:
                break
            for item in page:
                added = int(item.get("addedAt") or 0)
                if not added:
                    continue
                if added < mark:
                    done = True
                    break
                newest = max(newest, added)
                rk = str(item.get("ratingKey") or "")
                if not rk or not is_dvr_item(item):
                    continue
                path = places.to_local(_item_path(item))
                if (db.one("SELECT 1 FROM plex_hidden WHERE key = ?", (_hidden_key(rk),))
                        or _known(rk, path)):
                    continue
                row_from_item(item, key, now)
                made += 1
            start += len(page)
            if len(page) < PAGE:
                break
        marks[key] = newest
    db.set_setting("plexrec_scan_mark", json.dumps(marks))
    return made


POSITION_EVERY = 3600
POSITION_MIN = 5


def read_positions(plex, now: int) -> int:
    """Take Plex's newer resume position for a finished Plex recording, at
    most once an hour per row and never while someone watches it here.
    Returns how many rows changed."""
    changed = 0
    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = 'plex' AND state = 'in_plex' "
            "AND plex_rating_key IS NOT NULL AND plex_rating_key != '' "
            "AND COALESCE(plex_pos_read_at, 0) <= ?", (now - POSITION_EVERY,)):
        if recorder.watched_recently(r):
            continue
        try:
            item = plex.library_item(r["plex_rating_key"])
        except (PlexError, httpx.HTTPError) as e:
            log.info("position of %s not read yet: %s", r["plex_rating_key"], e)
            continue
        cols = {"plex_pos_read_at": now}
        if item:                            # a missing item is check_gone's
            seen = int(item.get("lastViewedAt") or 0)
            offset = (item.get("viewOffset") or 0) / 1000
            if seen > (r["watched_at"] or 0):
                if offset and abs(offset - (r["position"] or 0)) >= POSITION_MIN:
                    cols.update(position=offset, plex_position=offset)
                elif (not offset and (item.get("viewCount") or 0) > 0
                        and seen > (r["watched_through_at"] or 0)):
                    cols.update(position=0, plex_position=0, watched_through_at=seen)
        recorder._set(r["id"], **cols)
        changed += len(cols) > 1
    return changed
