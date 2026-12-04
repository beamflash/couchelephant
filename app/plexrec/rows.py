"""A row for every finished Plex DVR recording, so it is listed and plays.

Plex's recordings are library items. CouchElephant lists them next to its own
and plays them from Plex's file on this machine, never by asking Plex to
stream. A Plex row has `recorded_by = 'plex'`, state `in_plex`.
"""
import json
import logging
import os
import shutil
import time
import uuid
import zoneinfo
from datetime import UTC, datetime

import httpx

from .. import db, ondemand, passes, recart, recorder, sync
from ..plex import Plex, PlexError, norm_title
from ..plex import library_key as _library_key
from . import PLEX, copying, flag, notices, on, places

log = logging.getLogger(__name__)

PAGE = 100


def is_dvr_item(item: dict) -> bool:
    """A recording Plex made, not something added to the library by hand."""
    return any(
        m.get("origin") == "dvr"
        and any(str(p.get("file") or "").strip() for p in (m.get("Part") or ()))
        for m in (item.get("Media") or ())
    )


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
        "plex_rating_key": _library_key(item.get("ratingKey")), "plex_section": str(section_key),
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


def _in_grab_dir(plex_path: str) -> bool:
    return "/.grab/" in plex_path.replace("\\", "/")


def _note_inprogress_item(item: dict, rk: str) -> bool:
    """Attach rk to an active recording row (or hide it when its grab is hidden).
    Returns True if this item belongs to an in-progress grab and must not get a
    separate finished row yet."""
    guid = item.get("guid")
    in_grab = _in_grab_dir(_item_path(item))
    if guid:
        for r in db.query(
                "SELECT id, plex_rating_key FROM recordings "
                "WHERE recorded_by = 'plex' AND state = 'recording' AND program_guid = ?",
                (guid,)):
            if not _library_key(r["plex_rating_key"]):
                recorder._set(r["id"], plex_rating_key=rk)
            if in_grab:
                return True
        for g in db.query(
                "SELECT id FROM plex_grabs WHERE guid = ?",
                (guid,)):
            if db.one("SELECT 1 FROM plex_hidden WHERE key = ?", (f"grab:{g['id']}",)):
                _hide(_hidden_key(rk))
                return True
    return in_grab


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
                rk = _library_key(item.get("ratingKey"))
                if not rk or not is_dvr_item(item):
                    continue
                if _note_inprogress_item(item, rk):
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
        rk = _library_key(r["plex_rating_key"])
        if not rk or recorder.watched_recently(r):
            continue
        try:
            item = plex.library_item(rk)
        except (PlexError, httpx.HTTPError) as e:
            log.info("position of %s not read yet: %s", rk, e)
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


def _has_ce_row(vcn: str | None, begins_at: int | None) -> bool:
    """A CouchElephant recording already covers this channel and start time."""
    if not vcn or begins_at is None:
        return False
    return bool(db.one(
        "SELECT 1 FROM recordings WHERE kind = 'recording' "
        "AND recorded_by = 'couchelephant' AND channel_vcn = ? AND begins_at = ?",
        (vcn, begins_at)))


def from_grabs(now: int) -> list[int]:
    """Make one row per in-progress Plex grab not already followed or hidden.
    Returns the new row ids."""
    if not on():
        return []
    made: list[int] = []
    copy_state = "looking" if copying() else "off"
    for g in db.query("SELECT * FROM plex_grabs WHERE status = 'inprogress' ORDER BY begins_at, id"):
        gid = g["id"]
        if (db.one("SELECT 1 FROM plex_hidden WHERE key = ?", (f"grab:{gid}",))
                or db.one("SELECT 1 FROM recordings WHERE plex_grab_id = ?", (gid,))
                or _has_ce_row(g["channel_vcn"], g["begins_at"])):
            continue
        sub = (db.one("SELECT target_section, settings FROM plex_subscriptions WHERE key = ?",
                      (g["subscription"],)) if g["subscription"] else None)
        prefs = db.unjs(sub["settings"]) if sub and sub["settings"] else {}
        lead, trail = passes.padding(prefs or {})
        guid = g["guid"]
        prog = (db.one(
            "SELECT title, grandparent_title, type, season, episode, year, section, "
            "summary, art, thumb, content_rating, teams, genres "
            "FROM programs WHERE guid = ?", (guid,)) if guid else None)
        ch = (db.one("SELECT title FROM channels WHERE vcn = ?", (g["channel_vcn"],))
              if g["channel_vcn"] else None)
        title = g["title"] or (prog["title"] if prog else None) or ""
        show = (g["parent_title"] or (prog["grandparent_title"] if prog else None)
                or title)
        begins = g["begins_at"]
        ends = g["ends_at"]
        cols = {
            "uid": uuid.uuid4().hex, "kind": "recording", "state": "recording",
            "recorded_by": PLEX, "source": "plex",
            "plex_grab_id": gid,
            "plex_section": (sub["target_section"] or None) if sub else None,
            "plex_copy_state": copy_state,
            "plex_rating_key": _library_key(sync._grab_rating_keys.get(gid)),
            "program_guid": guid, "title": title, "show_title": show,
            "ptype": prog["type"] if prog else None,
            "season": prog["season"] if prog else None,
            "episode": prog["episode"] if prog else None,
            "year": prog["year"] if prog else None,
            "section": prog["section"] if prog else None,
            "summary": prog["summary"] if prog else None,
            "art": (recart._public(prog["art"]) or None) if prog else None,
            "thumb": (recart._public(prog["thumb"]) or None) if prog else None,
            "content_rating": (prog["content_rating"] or None) if prog else None,
            "teams": (prog["teams"] if prog and prog["teams"] not in (None, "", "[]") else None),
            "genres": (prog["genres"] if prog and prog["genres"] not in (None, "", "[]") else None),
            "channel_vcn": g["channel_vcn"],
            "channel_title": ch["title"] if ch else None,
            "begins_at": begins, "ends_at": ends,
            "starts_at": (begins - (lead or 0) * 60) if begins is not None else None,
            "stops_at": (ends + (trail or 0) * 60) if ends is not None else None,
            "started_at": now, "created_at": now, "updated_at": now,
        }
        names = ", ".join(cols)
        with db.tx() as c:
            cur = c.execute(f"INSERT INTO recordings ({names}) VALUES "
                            f"({', '.join('?' * len(cols))})", list(cols.values()))
        notices.bump("followed")
        made.append(cur.lastrowid)
    return made


def grab_end(rec, now: int) -> str | None:
    """How an in-progress Plex grab ended: 'complete', 'canceled', or None."""
    gid = rec["plex_grab_id"]
    g = db.one("SELECT status FROM plex_grabs WHERE id = ?", (gid,)) if gid else None
    if (g and g["status"] == "complete") or rec["plex_final_path"]:
        return "complete"
    before_end = rec["ends_at"] is not None and now < rec["ends_at"]
    if before_end and (g is None or g["status"] == "error"):
        return "canceled"
    if g is None and _library_key(rec["plex_rating_key"]):
        return "complete"
    return None


def in_progress(rec) -> bool:
    """Plex is still recording it."""
    return rec["state"] == "recording"


def _plex_params():
    return db.get_setting("plex_url"), db.get_setting("plex_token")


def removal_on(plex: Plex) -> bool:
    """Whether Plex DVR commercial removal is enabled."""
    val = str(plex.dvr_settings().get("comskipEnabled") or "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _hide(*keys: str) -> None:
    now = int(time.time())
    with db.tx() as c:
        for k in keys:
            c.execute("INSERT OR IGNORE INTO plex_hidden (key, hidden_at) VALUES (?, ?)",
                      (k, now))


def delete(rec, also_in_plex: bool | None = None) -> None:
    """Delete a Plex row for good. In Plex too (the setting, unless told):
    Plex deletes its own item first, and when it cannot be reached nothing
    changes. Otherwise the row is hidden so the next scan does not make it
    again. Our own folder goes with the row; a Plex folder is never touched."""
    from ..handover import HandoverError
    if also_in_plex is None:
        also_in_plex = flag("plexrec_delete_in_plex")
    rk = _library_key(rec["plex_rating_key"])
    if also_in_plex:
        if not rk:
            # Plex has not made the item yet, so there is nothing to stop.
            raise HandoverError("Plex has not started this recording's file yet. "
                                "Try again in a minute.")
        try:
            with Plex(*_plex_params()) as plex:
                plex.delete_item(rk)
        except (PlexError, httpx.HTTPError) as e:
            # Not answering at all is an httpx error and never a PlexError.
            raise HandoverError(f"Plex did not answer, so nothing was deleted: {e}") from e
    else:
        keys = [_hidden_key(rk)] if rk else []
        if in_progress(rec) and rec["plex_grab_id"]:
            keys.append(f"grab:{rec['plex_grab_id']}")
        _hide(*keys)
    from . import follow
    follow.forget(rec["id"])
    cut_uid = rec["plex_cut_uid"]
    if recorder.busy(rec["id"]):
        recorder.stop_follow(rec["id"], rec["plex_copy_state"] or "off")
    recorder.cancel(rec["id"])
    if cut_uid:
        ondemand.forget(cut_uid)
        shutil.rmtree(recorder.rec_dir(cut_uid), ignore_errors=True)


_checked: dict[str, int] = {}
CHECK_EVERY = 3600


def _root_present(rec) -> bool:
    """Every folder of the row's section is here, so a missing item is believed."""
    for s in places.sections():
        if str(s.get("key")) == str(rec["plex_section"]):
            return _section_ready(s) and all(
                os.path.isdir(x["local"]) for x in s["locations"])
    return False


def check_gone(plex, now: int) -> int:
    """Rows whose item Plex no longer has. Gone from Plex with its folder
    here: the row goes, unless someone is watching it, when it is marked and
    goes after they stop. Each item is asked about once an hour. Returns how
    many rows were removed."""
    removed = 0
    for r in db.query(
            "SELECT * FROM recordings WHERE recorded_by = 'plex' AND state = 'in_plex' "
            "AND plex_rating_key IS NOT NULL AND plex_rating_key != ''"):
        rk = _library_key(r["plex_rating_key"])
        if not rk:
            continue
        marked = r["plex_gone"] == "deleted"
        if not marked:
            if now - _checked.get(r["uid"], -CHECK_EVERY) < CHECK_EVERY:
                continue
            _checked[r["uid"]] = now
            try:
                if plex.library_item(rk) is not None:
                    continue
            except (PlexError, httpx.HTTPError) as e:
                log.info("item %s not checked yet: %s", rk, e)
                continue
        if not _root_present(r):
            continue
        with ondemand.lock(r["uid"]):
            if recorder.watched_recently(r) or ondemand.running(r["uid"]):
                if not marked:
                    recorder._set(r["id"], plex_gone="deleted", plex_gone_at=now)
                continue
            recorder.cancel(r["id"])
        _checked.pop(r["uid"], None)
        removed += 1
    return removed


def _honor_hidden_grab(rec, rk: str) -> None:
    gid = rec["plex_grab_id"]
    if gid and db.one("SELECT 1 FROM plex_hidden WHERE key = ?", (f"grab:{gid}",)):
        _hide(_hidden_key(rk))


def _expected_dates(rec) -> set[str]:
    dates: set[str] = set()
    guid = rec["program_guid"]
    if guid:
        prog = db.one("SELECT originally_available FROM programs WHERE guid = ?", (guid,))
        if prog and prog["originally_available"]:
            dates.add(prog["originally_available"])
    if rec["begins_at"] is not None:
        b = int(rec["begins_at"])
        dates.add(time.strftime("%Y-%m-%d", time.localtime(b)))
        dates.add(datetime.fromtimestamp(b, tz=UTC).strftime("%Y-%m-%d"))
        tz_name = db.get_setting("timezone")
        if tz_name:
            try:
                dates.add(datetime.fromtimestamp(b, tz=zoneinfo.ZoneInfo(tz_name)).strftime("%Y-%m-%d"))
            except Exception:
                pass
    return dates


def _matches_row(item: dict, rec, expected_dates: set[str]) -> bool:
    is_movie = (rec["ptype"] == "movie") or (item.get("type") == "movie")
    if is_movie:
        if norm_title(item.get("title")) != norm_title(rec["title"] or rec["show_title"]):
            return False
        oaa = item.get("originallyAvailableAt")
        if oaa and expected_dates and oaa in expected_dates:
            return True
        if rec["year"] is not None and item.get("year") == rec["year"]:
            return True
        return not oaa and rec["year"] is None
    if norm_title(item.get("title")) != norm_title(rec["title"]):
        return False
    if norm_title(item.get("grandparentTitle")) != norm_title(rec["show_title"]):
        return False
    se_match = (
        rec["season"] is not None and rec["episode"] is not None
        and item.get("parentIndex") is not None and item.get("index") is not None
        and int(item["parentIndex"]) == int(rec["season"])
        and int(item["index"]) == int(rec["episode"])
    )
    oaa = item.get("originallyAvailableAt")
    oaa_match = bool(oaa and expected_dates and oaa in expected_dates)
    return oaa_match or se_match


def _claim_final(plex: Plex, rec, rk: str) -> dict | None:
    rk = _library_key(rk) or ""
    if not rk:
        return None
    if db.one("SELECT 1 FROM recordings WHERE id != ? AND plex_rating_key = ?", (rec["id"], rk)):
        return None
    full = plex.library_item(rk)
    if not full:
        return None
    plex_file = _item_path(full)
    if not plex_file or _in_grab_dir(plex_file):
        return None
    local = places.to_local(plex_file)
    if not local or not os.path.isfile(local):
        return None
    if db.one("SELECT 1 FROM recordings WHERE id != ? AND (plex_path = ? OR plex_final_path = ?)",
              (rec["id"], local, local)):
        return None
    _honor_hidden_grab(rec, rk)
    recorder._set(rec["id"], plex_rating_key=rk, plex_final_path=local)
    return full


def find_final(plex: Plex, rec, now: int) -> dict | None:
    """Find Plex's final library item for `rec`, set `plex_rating_key` and
    `plex_final_path` (local), and return the item dict or None."""
    existing_rk = _library_key(rec["plex_rating_key"])
    if existing_rk:
        got = _claim_final(plex, rec, existing_rk)
        if got:
            return got
    sec_by_key = {str(s.get("key")): s for s in places.sections()}
    if rec["plex_section"]:
        sec_keys = [str(rec["plex_section"])]
    else:
        want = "movie" if rec["ptype"] == "movie" else "show"
        sec_keys = [str(s["key"]) for s in places.sections()
                    if s.get("type") == want or not rec["ptype"]]
    pad = max(0, int(rec["begins_at"]) - int(rec["starts_at"])) \
        if rec["begins_at"] is not None and rec["starts_at"] is not None else 0
    anchor = (rec["started_at"] if rec["started_at"] is not None
              else (rec["starts_at"] or rec["begins_at"] or 0))
    cutoff = int(anchor) - pad
    expected_dates = _expected_dates(rec)
    for sec_key in sec_keys:
        sec_info = sec_by_key.get(sec_key)
        if sec_info and sec_info.get("type") in ("movie", "show"):
            type_ = 1 if sec_info["type"] == "movie" else 4
        else:
            type_ = 1 if rec["ptype"] == "movie" else 4
        start, done = 0, False
        while not done:
            page = plex.recently_added(sec_key, type_, start, PAGE)
            if not page:
                break
            for item in page:
                added = int(item.get("addedAt") or 0)
                if not added:
                    continue
                if added < cutoff:
                    done = True
                    break
                if not _matches_row(item, rec, expected_dates):
                    continue
                rk = _library_key(item.get("ratingKey"))
                if not rk:
                    continue
                full = _claim_final(plex, rec, rk)
                if full:
                    return full
            start += len(page)
            if len(page) < PAGE:
                break
    return None
