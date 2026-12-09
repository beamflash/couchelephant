"""M3U playlists as tuners: read the list, number the channels, keep them.

The location and every stream link are secrets (they often hold a login), so
nothing here puts one in a log line, an error or a reply. A playlist is named
by its name."""
import hashlib
import json
import logging
import os
import re
import stat
import time
from urllib.parse import urljoin, urlsplit

import httpx

from . import db
from .guides.xmltv import _HTTP_LOGGERS, Failed, _QuietHere

log = logging.getLogger("couchelephant.playlist")

# Over this many entries a new playlist starts with every channel off.
BIG_PLAYLIST = 500
MAX_BYTES = 200 * 1024 ** 2
MAX_SECONDS = 300

_ATTR = re.compile(r'''([A-Za-z0-9_-]+)=(?:"([^"]*)"|'([^']*)'|([^\s,"']+))''')
_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
_NAME_NUMBER = re.compile(r"^\s*(\d+(?:\.\d+)?)\b")


def _split(line):
    """The attributes and the display name of one #EXTINF line."""
    body = line.split(":", 1)[1] if ":" in line else ""
    attrs, pos = {}, 0
    # Skip the duration, then read key=value pairs until the first bare comma.
    m = re.match(r"\s*-?[\d.]+", body)
    pos = m.end() if m else 0
    while pos < len(body):
        while pos < len(body) and body[pos] == " ":
            pos += 1
        if pos >= len(body) or body[pos] == ",":
            break
        a = _ATTR.match(body, pos)
        if not a:
            break
        attrs[a.group(1).lower()] = next(g for g in a.groups()[1:] if g is not None)
        pos = a.end()
    comma = body.find(",", pos)
    return attrs, (body[comma + 1:].strip() if comma >= 0 else "")


# What ffmpeg may be told to open for a playlist entry.
STREAM_SCHEMES = ("http", "https", "rtmp", "rtmps", "rtsp", "udp", "rtp")
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")


def is_web(location) -> bool:
    return bool(re.match(r"^https?://", (location or "").strip(), re.I))


def safe_stream(url, web) -> bool:
    """A web playlist may only name network streams. A file on disk may name
    a plain path as well. file:, concat:, subfile: and the like never."""
    m = _SCHEME.match((url or "").strip())
    if m:
        return m.group(1).lower() in STREAM_SCHEMES
    return not web


def parse(source, stats=None, web=None):
    """Yield one dict per usable entry from an open file or any iterable of
    lines. An entry with no stream line, or a stream link ffmpeg should not
    open (when web is given), is skipped and counted in stats['skipped']."""
    stats = stats if stats is not None else {}
    stats.setdefault("skipped", 0)
    seen: dict[str, int] = {}
    pending = None
    group = None
    for raw in source:
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("#EXTINF"):
            if pending is not None:
                stats["skipped"] += 1
            attrs, name = _split(line)
            pending = {"attrs": attrs, "name": name}
            group = None
        elif line.upper().startswith("#EXTGRP:"):
            group = line.split(":", 1)[1].strip() or None
        elif line.startswith("#"):
            continue
        elif pending is not None and web is not None and not safe_stream(line, web):
            stats["skipped"] += 1
            pending = None
        elif pending is not None:
            a = pending["attrs"]
            name = pending["name"] or a.get("tvg-name") or ""
            grp = a.get("group-title") or group
            base = hashlib.sha1("|".join(
                [a.get("tvg-id", ""), name, grp or ""]).encode("utf-8", "replace")).hexdigest()[:20]
            n = seen[base] = seen.get(base, 0) + 1
            yield {
                "ext_key": base if n == 1 else f"{base}-{n}",
                "name": name or None, "tvg_id": a.get("tvg-id") or None,
                "tvg_name": a.get("tvg-name") or None,
                "chno": a.get("tvg-chno") or None,
                "channel_number": a.get("channel-number") or None,
                "logo_url": a.get("tvg-logo") or None,
                "group_title": grp, "url": line,
            }
            pending = None
    if pending is not None:
        stats["skipped"] += 1


def _norm(text):
    """One spelling per number: 04 and 4.0 are 4; 4.1 stays 4.1."""
    t = str(text or "").strip()
    if not _NUMBER.match(t):
        return t
    whole, _, frac = t.partition(".")
    whole = whole.lstrip("0") or "0"
    return f"{whole}.{frac}" if frac.strip("0") else whole


def _num(text):
    t = (text or "").strip()
    return _norm(t) if _NUMBER.match(t) and float(t) > 0 else None


def _wanted(entry, from_name, ignore=False):
    """(rule rank, number) the entry asks for, or None. Rank 1 is the user's
    own number, 3 the playlist's: tvg-chno, channel-number, a number in the
    name. With the playlist's numbers ignored only the user's own is left."""
    if _num(entry["user_number"]):
        return 1, _num(entry["user_number"])
    if ignore:
        return None
    if _num(entry["number"]):
        return 3, _num(entry["number"])
    if from_name:
        m = _NAME_NUMBER.match(entry["tvg_name"] or "")
        if m and _num(m.group(1)):
            return 4, _num(m.group(1))
    return None


def _range_start(pl):
    if pl["number_start"]:
        return int(pl["number_start"])
    before = db.one("SELECT count(*) AS n FROM playlists WHERE id < ?", (pl["id"],))["n"]
    return 1000 * (before + 1)


def _adopt_user_numbers(playlist_id):
    """The user's number belongs to the entry. One typed on a channel row of
    ours moves onto the entry that holds (or held) that number, and leaves the
    row, so a moved or hidden row never keeps it."""
    with db.tx() as c:
        for r in c.execute("SELECT vcn, user_number FROM channels WHERE made_by = 'm3u' "
                           "AND user_number IS NOT NULL AND user_number != ''").fetchall():
            e = c.execute("SELECT id, user_number FROM playlist_channels "
                          "WHERE playlist_id = ? AND vcn = ?", (playlist_id, r["vcn"])).fetchone()
            if e is None:
                continue
            if not e["user_number"]:
                c.execute("UPDATE playlist_channels SET user_number = ? WHERE id = ?",
                          (r["user_number"], e["id"]))
            c.execute("UPDATE channels SET user_number = NULL WHERE vcn = ?", (r["vcn"],))


def _customised(r) -> bool:
    """The person set this channel up: hidden, their own guide link, a logo, a
    language or a preferred tuner. An automatic guide link is not theirs."""
    return bool(r["hidden"] or r["guide_link_by"] == "user" or r["custom_logo"]
                or r["language_override"] or r["prefer"])


def _swap_in_list(c, table, col, old, new):
    """Rewrite a JSON list of channel numbers in place."""
    for r in c.execute(f"SELECT id, {col} FROM {table} WHERE {col} IS NOT NULL "
                       f"AND instr({col}, ?) > 0", (old,)).fetchall():
        listed = db.unjs(r[col], None)
        if isinstance(listed, list) and any(str(v) == old for v in listed):
            c.execute(f"UPDATE {table} SET {col} = ? WHERE id = ?",
                      (db.js([new if str(v) == old else v for v in listed]), r["id"]))


def rekey(c, old, new, entry_id=None, clash=None, plex_grabs=True) -> None:
    """Move one playlist channel from number `old` to `new`, with everything
    that leans on it, inside the caller's transaction: the channel row (and so
    its hidden flag, guide link, logo, language and preferred tuner), guide
    rows, recordings, bookings, stars, passes and multiview layouts. One
    entry only when `entry_id` is given, else every entry on `old`."""
    from .guides import index as guide_index
    major, minor = guide_index.parse_vcn(new)
    c.execute("UPDATE channels SET vcn = ? WHERE vcn = ?", (new, old))
    c.execute("UPDATE airings SET channel_vcn = ? WHERE channel_vcn = ? "
              "AND program_guid NOT LIKE 'plex://%'", (new, old))
    c.execute("UPDATE OR REPLACE channel_genres SET channel_vcn = ?, "
              "vcn_major = ?, vcn_minor = ? WHERE channel_vcn = ?", (new, major, minor, old))
    # Plex's own grabs belong to Plex's lineup, like its airings: when Plex
    # takes the number, they stay where they are.
    for t in ("recordings", "our_grabs", "pass_actions") + (("plex_grabs",) if plex_grabs else ()):
        c.execute(f"UPDATE {t} SET channel_vcn = ? WHERE channel_vcn = ?", (new, old))
    c.execute("UPDATE OR REPLACE favorite_channels SET vcn = ? WHERE vcn = ?", (new, old))
    sets, args = "vcn = ?", [new]
    if clash is not None:
        sets += ", number_clash = ?"
        args.append(clash)
    if entry_id is None:
        c.execute(f"UPDATE playlist_channels SET {sets} WHERE vcn = ?", (*args, old))
    else:
        c.execute(f"UPDATE playlist_channels SET {sets} WHERE id = ?", (*args, entry_id))
    _swap_in_list(c, "passes", "channels", old, new)
    _swap_in_list(c, "multiview_layouts", "channels", old, new)


def rekey_many(c, moves) -> None:
    """Several moves at once, [(entry_id, old, new)]. Two steps through a
    holding name, so numbers that swap or shift by one do not collide."""
    moves = [m for m in moves if m[1] != m[2]]
    for eid, old, _new in moves:
        rekey(c, old, f"__mv__{old}", entry_id=eid)
    sources = {m[1] for m in moves}
    for eid, old, new in moves:
        if new not in sources:
            # A leftover row nobody leans on may sit on the number.
            c.execute("DELETE FROM channels WHERE vcn = ? AND made_by = 'm3u' "
                      "AND vcn NOT IN (SELECT vcn FROM favorite_channels)", (new,))
        rekey(c, f"__mv__{old}", new, entry_id=eid)


def assign_numbers(playlist_id: int) -> dict:
    """Give every entry its channel number, by the rules in order. HDHomeRun
    numbers (and any other channel not from a playlist) are taken before the
    playlist asks; a clash keeps the first by rule, the other moves to the next
    free number in the range and is marked."""
    pl = db.one("SELECT * FROM playlists WHERE id = ?", (playlist_id,))
    if pl is None:
        return {"clashes": 0, "assigned": 0}
    _adopt_user_numbers(playlist_id)
    # An HDHomeRun number cannot move (vcn is the channels key), so a playlist
    # number that equals one, a user number included, always yields: the
    # playlist channel moves and is marked. Task 17 refuses such a number in
    # the UI.
    taken = {_norm(r["vcn"]) for r in db.query(
        "SELECT vcn FROM channels WHERE made_by IS NOT 'm3u'")}
    # A kept channel no entry holds (its playlist was removed) is not handed on.
    taken |= {_norm(r["vcn"]) for r in db.query(
        "SELECT c.vcn FROM channels c WHERE c.made_by = 'm3u' AND NOT EXISTS "
        "(SELECT 1 FROM playlist_channels e WHERE e.vcn = c.vcn)")}
    # Only enabled entries hold numbers; a switched-off one gives its up.
    taken |= {_norm(r["vcn"]) for r in db.query(
        "SELECT vcn FROM playlist_channels WHERE playlist_id != ? AND enabled = 1 "
        "AND vcn IS NOT NULL", (playlist_id,))}
    # A switched-off entry whose channel the person set up keeps its number
    # for itself: no other entry is handed that channel and its settings.
    # A number someone leaned on (a star, a booking, a pass) is held the same
    # way, so a removed channel's history never lands on a different channel.
    held = {}
    # 1.5.61 handed a number on without taking it off the switched-off entry,
    # so two entries can share it. The live one keeps it.
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET vcn = NULL WHERE enabled = 0 AND vcn IN "
                  "(SELECT vcn FROM playlist_channels WHERE enabled = 1 AND vcn IS NOT NULL)")
    off = db.query("SELECT e.id, e.vcn, c.* FROM playlist_channels e JOIN channels c "
                   "ON c.vcn = e.vcn WHERE e.enabled = 0 AND c.made_by = 'm3u'")
    with db.tx() as c:
        leaned = _in_use_vcns(c, [r["vcn"] for r in off])
    for r in off:
        if _customised(r) or r["vcn"] in leaned:
            held[_norm(r["vcn"])] = r["id"]
    ignore = bool(pl["ignore_tvg_chno"])
    # Playlist order when numbering from N; the number each channel already has
    # is kept on later runs, so only a change of mode (or of N) renumbers.
    entries = db.query(
        "SELECT * FROM playlist_channels WHERE playlist_id = ? AND enabled = 1 "
        + ("ORDER BY position IS NULL, position, id" if ignore else "ORDER BY id"),
        (playlist_id,))
    sig = f"1:{pl['number_start'] or ''}" if ignore else "0"
    reset = (pl["numbers_applied"] or "0") != sig
    wants = {e["id"]: _wanted(e, pl["number_from_name"], ignore) for e in entries}
    result: dict[int, tuple[str, int]] = {}
    asked = sorted((e for e in entries if wants[e["id"]]),
                   key=lambda e: (wants[e["id"]][0], e["id"]))
    for e in asked:
        n = wants[e["id"]][1]
        if n not in taken and held.get(n, e["id"]) == e["id"]:
            taken.add(n)
            result[e["id"]] = (n, 0)
    # Everyone left keeps the number they had when it is still free, so
    # nothing drifts from one run to the next; only then do new ones take
    # the next free number in the range.
    for e in entries:
        old = _norm(e["vcn"]) if e["vcn"] and not reset else None
        if e["id"] not in result and old and old not in taken \
                and held.get(old, e["id"]) == e["id"]:
            taken.add(old)
            result[e["id"]] = (old, 1 if wants[e["id"]] else 0)
    nxt = _range_start(pl)
    if ignore and not reset:
        # No gap refill: new channels go after the highest number this
        # playlist holds, so a removed channel's number is never handed on.
        # Only this mode's own run counts: not a manual number, not a switched-off
        # entry's number from before.
        top = max([int(v) for eid, (v, _c) in result.items()
                   if wants[eid] is None and v.isdigit() and int(v) >= nxt] + [nxt - 1])
        nxt = top + 1
    for e in entries:
        if e["id"] in result:
            continue
        while str(nxt) in taken or str(nxt) in held:
            nxt += 1
        taken.add(str(nxt))
        result[e["id"]] = (str(nxt), 1 if wants[e["id"]] else 0)
    clashes = sum(1 for _, c in result.values() if c)
    with db.tx() as c:
        # The channel moves with its number, so a change of mode keeps the
        # person's settings on it. Fresh entries have nothing to move.
        rekey_many(c, [(e["id"], e["vcn"], result[e["id"]][0])
                       for e in entries if e["vcn"] and e["id"] in result
                       and e["vcn"] != result[e["id"]][0] and _was_channel(c, e["vcn"])])
        # A number handed to another entry is no longer a switched-off entry's.
        for eid, (n, _c) in result.items():
            c.execute("UPDATE playlist_channels SET vcn = NULL WHERE enabled = 0 "
                      "AND vcn = ? AND id != ?", (n, eid))
        for eid, (n, clash) in result.items():
            c.execute("UPDATE playlist_channels SET vcn = ?, number_clash = ? WHERE id = ?",
                      (n, clash, eid))
        c.execute("UPDATE playlist_channels SET number_clash = 0 "
                  "WHERE playlist_id = ? AND enabled = 0", (playlist_id,))
        # Counting from N without the file order (the read before it was
        # skipped) is not final: the next read with the order renumbers once.
        if not (ignore and any(e["position"] is None for e in entries)):
            c.execute("UPDATE playlists SET numbers_applied = ? WHERE id = ?",
                      (sig, playlist_id))
    return {"clashes": clashes, "assigned": len(result)}


def _was_channel(c, vcn) -> bool:
    return c.execute("SELECT 1 FROM channels WHERE vcn = ? AND made_by = 'm3u'",
                     (vcn,)).fetchone() is not None


_MAX_REDIRECTS = 5
# Tests swap in a mock transport.
_transport = None


def _same_host(a, b):
    """Same hostname and port, or the same hostname moving from http to https
    on the default ports. https to http is never the same host."""
    pa, pb = urlsplit(a), urlsplit(b)
    if pa.hostname != pb.hostname:
        return False
    if (pa.scheme, pa.port) == (pb.scheme, pb.port):
        return True
    return (pa.scheme, pb.scheme) == ("http", "https") \
        and pa.port in (None, 80) and pb.port in (None, 443)


def _lines(pl):
    """Every line of the playlist, or Failed with words that never hold the
    location."""
    loc = (pl["location"] or "").strip()
    if not re.match(r"^https?://", loc, re.I):
        try:
            if not stat.S_ISREG(os.stat(loc).st_mode):
                raise Failed("not a file")
            if os.path.getsize(loc) > MAX_BYTES:
                raise Failed("the playlist is too large")
            with open(loc, encoding="utf-8", errors="replace") as f:
                return f.read().splitlines()
        except OSError:
            raise Failed("file not found") from None
    try:
        extra = json.loads(pl["headers"] or "{}")
    except ValueError:
        extra = {}
    headers = {str(k): str(v) for k, v in (extra if isinstance(extra, dict) else {}).items()}
    headers["User-Agent"] = pl["user_agent"] or "CouchElephant"
    quiet = _QuietHere()
    for n in _HTTP_LOGGERS:
        logging.getLogger(n).addFilter(quiet)
    out, size, started = [], 0, time.time()
    try:
        with httpx.Client(transport=_transport, timeout=httpx.Timeout(30.0, read=60.0)) as cl:
            url = loc
            for _hop in range(_MAX_REDIRECTS + 1):
                # The login headers go only to the host the user typed.
                h = headers if _same_host(loc, url) else {"User-Agent": headers["User-Agent"]}
                with cl.stream("GET", url, headers=h, follow_redirects=False) as r:
                    if r.is_redirect and r.headers.get("location"):
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code != 200:
                        raise Failed(f"download failed (HTTP {r.status_code})")
                    for line in r.iter_lines():
                        size += len(line) + 1
                        if size > MAX_BYTES:
                            raise Failed("the playlist is too large")
                        if time.time() - started > MAX_SECONDS:
                            raise Failed("download failed (too slow)")
                        out.append(line)
                    break
            else:
                raise Failed("download failed (too many redirects)")
    except Failed:
        raise
    except httpx.TimeoutException:
        raise Failed("download failed (timed out)") from None
    except Exception:
        raise Failed("download failed (could not connect)") from None
    finally:
        for n in _HTTP_LOGGERS:
            logging.getLogger(n).removeFilter(quiet)
    return out


def _fail(playlist_id, name, text):
    log.warning("playlist %s: %s", name, text)
    with db.tx() as c:
        c.execute("UPDATE playlists SET last_error = ? WHERE id = ?", (text, playlist_id))
    return {"ok": False, "error": text}


def _sync_box(playlist_id: int) -> None:
    """Keep the playlist's row in the tuner table in step: one stream per
    max_streams, off when the playlist is off, gone when it is gone."""
    addr = f"playlist:{playlist_id}"
    pl = db.one("SELECT * FROM playlists WHERE id = ?", (playlist_id,))
    with db.tx() as c:
        if pl is None:
            c.execute("DELETE FROM tuner_boxes WHERE address = ? AND kind = 'm3u'", (addr,))
            return
        n = max(1, int(pl["max_streams"] or 1))
        on = 1 if pl["enabled"] else 0
        buf = (10 if pl["live_buffer_seconds"] is None
               else max(0, min(30, int(pl["live_buffer_seconds"]))))
        cur = c.execute("UPDATE tuner_boxes SET name = ?, tuner_count = ?, enabled = ?, "
                        "live_buffer_seconds = ? WHERE address = ? AND kind = 'm3u'",
                        (pl["name"], n, on, buf, addr))
        if not cur.rowcount:
            c.execute("INSERT INTO tuner_boxes (address, name, tuner_count, found_by, kind, "
                      "enabled, live_buffer_seconds, added_at) "
                      "VALUES (?, ?, ?, 'playlist', 'm3u', ?, ?, ?)",
                      (addr, pl["name"], n, on, buf, int(time.time())))


def refresh(playlist_id: int) -> dict:
    """Fetch, parse, upsert, number. A bad download changes nothing but the
    playlist's error text."""
    _sync_box(playlist_id)
    pl = db.one("SELECT * FROM playlists WHERE id = ?", (playlist_id,))
    if pl is None:
        return {"ok": False, "error": "no such playlist"}
    try:
        lines = _lines(pl)
        if not any(ln.strip().upper().startswith("#EXTM3U") for ln in lines[:5]):
            raise Failed("that is not an M3U playlist")
        stats: dict = {}
        entries = list(parse(lines, stats, web=is_web(pl["location"])))
        if not entries and db.one("SELECT 1 FROM playlist_channels WHERE playlist_id = ?",
                                  (playlist_id,)):
            raise Failed("The playlist came back empty")
    except Failed as e:
        return _fail(playlist_id, pl["name"], str(e))
    except Exception:
        return _fail(playlist_id, pl["name"], "could not read the playlist")
    big = len(entries) > BIG_PLAYLIST
    with db.tx() as c:
        existing = c.execute(
            "SELECT id, ext_key, url, name, group_title, enabled "
            "FROM playlist_channels WHERE playlist_id = ?",
            (playlist_id,),
        ).fetchall()
        is_new_playlist = len(existing) == 0

        # Groups already turned on (>=50% enabled) keep new channels enabled even
        # on a big playlist; a brand-new big playlist still starts all off.
        grp_tot: dict[str, int] = {}
        grp_on: dict[str, int] = {}
        for r in existing:
            g = r["group_title"] or ""
            grp_tot[g] = grp_tot.get(g, 0) + 1
            if r["enabled"]:
                grp_on[g] = grp_on.get(g, 0) + 1
        enabled_groups = {
            g for g, tot in grp_tot.items()
            if tot > 0 and grp_on.get(g, 0) * 2 >= tot
        }

        by_key = {r["ext_key"]: r for r in existing}
        enabled_urls = {r["url"] for r in existing if r["enabled"] and r["url"]}
        matched_ids: set[int] = set()
        updates = []
        unmatched_entries = []
        for e in entries:
            number = _num(e["chno"]) or _num(e["channel_number"])
            row = by_key.get(e["ext_key"])
            # If an ext_key hit is an old disabled row while an enabled row
            # carries the same stream URL, defer to URL adoption so the active
            # channel keeps its enabled state and number.
            if (row is not None and row["id"] not in matched_ids
                    and (row["enabled"] or (e["url"] or "") not in enabled_urls)):
                matched_ids.add(row["id"])
                updates.append(
                    (e["name"], e["tvg_id"], e["tvg_name"], e["group_title"],
                     e["logo_url"], e["url"], number, row["id"]))
            else:
                unmatched_entries.append((e, number))

        gone_rows = [r for r in existing if r["id"] not in matched_ids]
        gone_by_url: dict[str, list] = {}
        gone_by_ng: dict[tuple[str, str], list] = {}
        for r in sorted(gone_rows, key=lambda x: (0 if x["enabled"] else 1, x["id"])):
            if r["url"]:
                gone_by_url.setdefault(r["url"], []).append(r)
            ng = (r["name"] or "", r["group_title"] or "")
            if ng[0]:
                gone_by_ng.setdefault(ng, []).append(r)

        adopted: list[tuple] = []
        still_unmatched = []
        # Pass A: adopt gone rows by exact stream URL (survives tvg-id / name /
        # group shifts from Dispatcharr or upstream providers without losing state).
        for e, number in unmatched_entries:
            cands = gone_by_url.get(e["url"] or "", [])
            hit = next((r for r in cands if r["id"] not in matched_ids), None)
            if hit is not None:
                matched_ids.add(hit["id"])
                adopted.append(
                    (hit["id"], e["ext_key"], e["name"], e["tvg_id"], e["tvg_name"],
                     e["group_title"], e["logo_url"], e["url"], number))
            else:
                still_unmatched.append((e, number))

        # Pass B: adopt gone rows by unique (name, group_title) when both URL and
        # tvg-id rotated together; truly new rows inherit enabled_groups.
        inserts = []
        for e, number in still_unmatched:
            ng = (e["name"] or "", e["group_title"] or "")
            cands = [r for r in gone_by_ng.get(ng, []) if r["id"] not in matched_ids]
            if len(cands) == 1:
                hit = cands[0]
                matched_ids.add(hit["id"])
                adopted.append(
                    (hit["id"], e["ext_key"], e["name"], e["tvg_id"], e["tvg_name"],
                     e["group_title"], e["logo_url"], e["url"], number))
            else:
                g = e["group_title"] or ""
                if is_new_playlist:
                    on = 0 if big else 1
                elif not big:
                    on = 1
                else:
                    on = 1 if g in enabled_groups else 0
                inserts.append(
                    (playlist_id, e["ext_key"], e["name"], e["tvg_id"], e["tvg_name"],
                     e["group_title"], e["logo_url"], e["url"], number, on))

        # If a stale unmatched row still holds an ext_key an adopted/inserted
        # row now owns, vacate its ext_key before writing the new keys.
        wanted_keys = {r[1] for r in adopted} | {r[1] for r in inserts}
        colliding_gone = [
            (f"__gone__:{r['id']}", r["id"])
            for r in existing
            if r["id"] not in matched_ids and r["ext_key"] in wanted_keys
        ]
        if colliding_gone:
            c.executemany(
                "UPDATE playlist_channels SET ext_key = ?, enabled = 0 WHERE id = ?",
                colliding_gone)
        if updates:
            c.executemany(
                "UPDATE playlist_channels SET name = ?, tvg_id = ?, tvg_name = ?, "
                "group_title = ?, logo_url = ?, url = ?, number = ? WHERE id = ?",
                updates)
        if adopted:
            # Two-phase ext_key update avoids UNIQUE(playlist_id, ext_key) clashes
            # when rows swap keys in the same refresh.
            c.executemany(
                "UPDATE playlist_channels SET ext_key = ? WHERE id = ?",
                [(f"__adopt__:{r[0]}", r[0]) for r in adopted])
            c.executemany(
                "UPDATE playlist_channels SET ext_key = ?, name = ?, tvg_id = ?, "
                "tvg_name = ?, group_title = ?, logo_url = ?, url = ?, number = ? "
                "WHERE id = ?",
                [(r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[0]) for r in adopted])
        if inserts:
            c.executemany(
                "INSERT INTO playlist_channels (playlist_id, ext_key, name, tvg_id, "
                "tvg_name, group_title, logo_url, url, number, enabled) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", inserts)
        c.executemany(
            "UPDATE playlist_channels SET position = ? WHERE playlist_id = ? AND ext_key = ?",
            [(i, playlist_id, e["ext_key"]) for i, e in enumerate(entries)])
        # Gone from the list: turned off, not forgotten, so a recording that
        # points at the number still finds its channel.
        gone = [(r["id"],) for r in existing if r["id"] not in matched_ids]
        if gone:
            c.executemany("UPDATE playlist_channels SET enabled = 0 WHERE id = ?", gone)
    nums = assign_numbers(playlist_id)
    _write_channels(playlist_id)
    try:
        from .guides import index as guide_index
        from .guides import linking
        linking.link_all()
        guide_index.bump_meta_version()
    except Exception:
        log.exception("could not link channels after playlist %s", pl["name"])
    with db.tx() as c:
        c.execute("UPDATE playlists SET last_ok_at = ?, last_error = NULL WHERE id = ?",
                  (int(time.time()), playlist_id))
    return {"ok": True, "entries": len(entries), "skipped": stats.get("skipped", 0),
            "clashes": nums["clashes"], "big": big}


def _in_use(c, vcn):
    """True when a recording, booking, favorite or pass leans on this number."""
    for t in ("airings", "plex_grabs", "pass_actions", "our_grabs", "recordings"):
        if c.execute(f"SELECT 1 FROM {t} WHERE channel_vcn = ? LIMIT 1", (vcn,)).fetchone():
            return True
    if c.execute("SELECT 1 FROM favorite_channels WHERE vcn = ?", (vcn,)).fetchone():
        return True
    if c.execute("SELECT 1 FROM passes WHERE channels IS NOT NULL AND instr(channels, ?) > 0 "
                 "LIMIT 1", (vcn,)).fetchone():
        return True
    return False


def _in_use_vcns(c, vcns) -> set[str]:
    """Set-based equivalent of _in_use(c, vcn) for bulk cleanup."""
    check_list = list(dict.fromkeys(str(v) for v in vcns if v is not None))
    if not check_list:
        return set()
    c.execute("CREATE TEMP TABLE IF NOT EXISTS _chk_vcns (vcn TEXT PRIMARY KEY)")
    c.execute("DELETE FROM _chk_vcns")
    c.executemany("INSERT OR IGNORE INTO _chk_vcns (vcn) VALUES (?)",
                  [(v,) for v in check_list])
    used = {
        r[0]
        for r in c.execute(
            "SELECT t.vcn FROM _chk_vcns t WHERE EXISTS "
            "(SELECT 1 FROM airings a WHERE a.channel_vcn = t.vcn) "
            "UNION "
            "SELECT t.vcn FROM _chk_vcns t WHERE EXISTS "
            "(SELECT 1 FROM plex_grabs g WHERE g.channel_vcn = t.vcn) "
            "UNION "
            "SELECT DISTINCT channel_vcn FROM pass_actions "
            "WHERE channel_vcn IN (SELECT vcn FROM _chk_vcns) "
            "UNION "
            "SELECT DISTINCT channel_vcn FROM our_grabs "
            "WHERE channel_vcn IN (SELECT vcn FROM _chk_vcns) "
            "UNION "
            "SELECT DISTINCT channel_vcn FROM recordings "
            "WHERE channel_vcn IN (SELECT vcn FROM _chk_vcns) "
            "UNION "
            "SELECT t.vcn FROM _chk_vcns t WHERE EXISTS "
            "(SELECT 1 FROM favorite_channels f WHERE f.vcn = t.vcn)"
        )
    }
    check_set = set(check_list)
    for (ch_json,) in c.execute("SELECT channels FROM passes WHERE channels IS NOT NULL"):
        parsed = db.unjs(ch_json, None)
        if isinstance(parsed, list):
            for item in parsed:
                sv = str(item)
                if sv in check_set:
                    used.add(sv)
        elif ch_json:
            for v in check_set:
                if v in ch_json:
                    used.add(v)
    c.execute("DELETE FROM _chk_vcns")
    return used


def _write_channels(playlist_id):
    """Channel rows for the enabled entries, in a Plex house too: Plex's own
    rows are never touched (the upsert only changes a row it made).
    `hidden` is the person's choice: it is never written here. A playlist that is off is hidden by the
    listings' own test, so nothing is rewritten when it goes off or comes back."""
    from .guides import index as guide_index

    now = int(time.time())
    with db.tx() as c:
        was_shown = {
            r[0] for r in c.execute("SELECT vcn FROM channels WHERE shown = 1")
        }
        rows = c.execute("SELECT * FROM playlist_channels WHERE playlist_id = ? "
                         "AND enabled = 1", (playlist_id,)).fetchall()
        upsert_rows = [
            (r["vcn"], r["name"], r["name"], r["logo_url"], r["tvg_id"], now)
            for r in rows
            if r["vcn"]
        ]
        if upsert_rows:
            c.executemany(
                "INSERT INTO channels (vcn, call_sign, title, thumb_url, tvg_id, "
                "made_by, hidden, updated_at) VALUES (?, ?, ?, ?, ?, 'm3u', 0, ?) "
                "ON CONFLICT(vcn) DO UPDATE SET call_sign = excluded.call_sign, "
                "title = excluded.title, thumb_url = excluded.thumb_url, "
                "tvg_id = excluded.tvg_id, updated_at = excluded.updated_at "
                "WHERE channels.made_by = 'm3u'",
                upsert_rows)
        # A number nobody holds any more (moved, switched off, gone): the row
        # goes when nothing leans on it. One the person set up, or that a
        # booking uses, stays and is left out of listings by the same test.
        live = {r["vcn"] for r in c.execute(
            "SELECT vcn FROM playlist_channels WHERE enabled = 1 AND vcn IS NOT NULL")}
        stale = [
            r for r in c.execute("SELECT * FROM channels WHERE made_by = 'm3u'").fetchall()
            if r["vcn"] not in live
        ]
        if stale:
            clear_num = [(r["vcn"],) for r in stale if r["user_number"] is not None]
            if clear_num:
                c.executemany("UPDATE channels SET user_number = NULL WHERE vcn = ?", clear_num)
            candidates = [r["vcn"] for r in stale if not _customised(r)]
            if candidates:
                used = (
                    _in_use_vcns(c, candidates)
                    if len(candidates) > 50
                    else {v for v in candidates if _in_use(c, v)}
                )
                to_delete = [(v,) for v in candidates if v not in used]
                if to_delete:
                    c.executemany("DELETE FROM channels WHERE vcn = ?", to_delete)
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channels_fts(c)
        c.execute(
            "DELETE FROM channel_genres WHERE NOT EXISTS ("
            "SELECT 1 FROM channels ch WHERE ch.vcn = channel_genres.channel_vcn AND ch.shown = 1)"
        )
        now_shown = {
            r[0] for r in c.execute("SELECT vcn FROM channels WHERE shown = 1")
        }
        enabled_vcns = [v for v in now_shown if v not in was_shown]
        if enabled_vcns:
            guide_index.rebuild_channel_genres_for(c, enabled_vcns)
        if len(upsert_rows) > 500 or len(stale) > 500:
            c.execute("ANALYZE")
    guide_index.bump_meta_version()


def run_due(now: int | None = None) -> list[tuple[int, bool, str]]:
    """Refresh every playlist whose hours are up, as (id, ok, detail) like a
    guide source's run. One failing never stops the next."""
    now = int(time.time()) if now is None else now
    out = []
    for pl in db.query("SELECT * FROM playlists WHERE enabled = 1 ORDER BY id"):
        last = pl["last_ok_at"] or 0
        if last and now - last < max(1, int(pl["hours"] or 24)) * 3600 and last <= now:
            continue
        try:
            got = refresh(pl["id"])
            out.append((pl["id"], bool(got["ok"]), got.get("error") or "ok"))
        except Exception:
            log.exception("playlist %s could not be refreshed", pl["name"])
            out.append((pl["id"], False, "failed"))
    return out
