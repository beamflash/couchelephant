"""An XMLTV file as a guide source. The file can be hundreds of MB and is not
trusted, so it is streamed, parsed by defusedxml, and written in batches.

The location (a URL or a path) is a secret: it can carry a password. It never
goes in a log line, an error message or a reply."""
import gzip
import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
import zlib
from datetime import UTC, datetime

import httpx
from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, iterparse

from .. import db, paths
from . import Source, keys, linking, register
from . import index as guide_index

log = logging.getLogger("couchelephant.guides.xmltv")

# httpx logs every request URL at INFO, and the URL is the secret. Its loggers
# are shared with the Plex path, so only THIS thread's records are dropped, and
# only while our download runs.
_HTTP_LOGGERS = ("httpx", "httpcore", "httpcore.connection", "httpcore.http11",
                 "httpcore.http2", "httpcore.proxy")


class _QuietHere(logging.Filter):
    def __init__(self):
        super().__init__()
        self.thread = threading.get_ident()

    def filter(self, record):
        return record.thread != self.thread

BATCH = 1000
MAX_DOWNLOAD_SECONDS = 1800
MAX_DOWNLOAD_BYTES = 2 * 1024 ** 3


class Failed(Exception):
    """A failure whose text is safe to show: it never holds the location."""


# Times look like 20261130180000 +0100. No zone means UTC.
_TIME = re.compile(r"^\s*(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?(\d{2})?\s*([+-]\d{4})?")


def _time(text, offset_hours=0):
    m = _TIME.match(text or "")
    if not m:
        return None
    y, mo, d, h, mi, s, zone = m.groups()
    try:
        # datetime refuses hour 99 and Feb 31 instead of rolling them over.
        t = int(datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0),
                         int(s or 0), tzinfo=UTC).timestamp())
        if zone:
            sign = -1 if zone[0] == "-" else 1
            t -= sign * (int(zone[1:3]) * 3600 + int(zone[3:5]) * 60)
        return t + int(offset_hours) * 3600
    except (ValueError, OverflowError):
        return None


def _text(el, tag):
    c = el.find(tag)
    return (c.text or "").strip() if c is not None and c.text else ""


def _ns(text):
    """xmltv_ns is 'season.episode.part', each counted from zero."""
    bits = (text or "").split(".")

    def one(i):
        try:
            return int(bits[i].split("/")[0].strip()) + 1
        except (IndexError, ValueError):
            return None
    return one(0), one(1)


def _section(cats):
    low = " ".join(cats).lower()
    if "sport" in low:
        return "sports"
    if "movie" in low or "film" in low:
        return "movies"
    return "shows"


def _first_showing(el) -> int:
    """1 for the airing to record: live, new or a premiere. A file that says
    nothing of the kind gives 0 for all, and the earliest one wins."""
    if el.find("live") is not None or el.find("premiere") is not None:
        return 1
    return 1 if el.find("new") is not None and el.find("previously-shown") is None else 0


def _programme(el, offset_hours):
    """One <programme> as a dict, or None when it cannot be used."""
    start = _time(el.get("start"), offset_hours)
    stop = _time(el.get("stop"), offset_hours)
    title = _text(el, "title")
    if start is None or stop is None or stop <= start or not title:
        return None
    sub = _text(el, "sub-title")
    nums = {}
    for e in el.findall("episode-num"):
        nums.setdefault(e.get("system") or "", (e.text or "").strip())
    dd = nums.get("dd_progid", "")
    if dd:
        key = dd
    else:
        raw = "|".join([title, sub, "|".join(f"{k}={v}" for k, v in sorted(nums.items())),
                        str(start)])
        key = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:20]
    cats = [(c.text or "").strip() for c in el.findall("category") if c.text]
    season, episode = _ns(nums.get("xmltv_ns", ""))
    date = _text(el, "date")
    icon = el.find("icon")
    return {
        "channel": el.get("channel") or "", "start": start, "stop": stop,
        "key": key, "series": dd[:10] if dd else title,
        "title": sub or title, "show": title if sub else None,
        "summary": _text(el, "desc") or None, "cats": cats,
        "section": _section(cats),
        "type": "movie" if _section(cats) == "movies" and not sub else "episode",
        "season": season, "episode": episode,
        "thumb": icon.get("src") if icon is not None else None,
        "rating": _text(el.find("rating"), "value") if el.find("rating") is not None else None,
        "date": f"{date[:4]}-{date[4:6]}-{date[6:8]}" if re.fullmatch(r"\d{8}.*", date) else None,
        "year": int(date[:4]) if re.match(r"\d{4}", date) else None,
        "premiere": _first_showing(el),
    }


def _linked(c, source_id, live_only=False):
    """ext_id of this source's channels -> the tuner channels linked to them.
    live_only leaves out rows the source dropped (kept only for a hand-set
    link): Schedules Direct has no schedule to give for them."""
    out = {}
    for r in c.execute(
            "SELECT g.ext_id, ch.vcn, ch.call_sign, ch.identifier, ch.title FROM channels ch "
            "JOIN guide_channels g ON g.id = ch.guide_channel_id "
            "WHERE g.source_id = ?" + (" AND COALESCE(g.stale, 0) = 0" if live_only else ""),
            (source_id,)):
        out.setdefault(r["ext_id"], []).append(
            (r["vcn"], r["call_sign"], r["identifier"], r["title"]))
    return out


def _pairs(links):
    return {(e, t[0]) for e, ts in links.items() for t in ts}


def _stamp(c, source_id, now):
    """A number above every stamp this source wrote, so two runs inside one
    second still tell old rows from new."""
    last = c.execute("SELECT MAX(updated_at) FROM programs WHERE source_id = ?",
                     (source_id,)).fetchone()[0] or 0
    return max(now, last + 1)


def _write(c, source_id, progs, airs, stamp):
    c.executemany(
        """INSERT INTO programs (guid, rating_key, title, grandparent_title, summary, type,
                                 section, genres, thumb, originally_available, year,
                                 content_rating, duration, season, episode, genre_mask,
                                 updated_at, source_id)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(guid) DO UPDATE SET
             rating_key=excluded.rating_key, title=excluded.title,
             grandparent_title=excluded.grandparent_title, summary=excluded.summary,
             type=excluded.type, section=excluded.section, genres=excluded.genres,
             thumb=excluded.thumb, originally_available=excluded.originally_available,
             year=excluded.year, content_rating=excluded.content_rating,
             duration=excluded.duration, season=excluded.season, episode=excluded.episode,
             genre_mask=excluded.genre_mask, updated_at=excluded.updated_at,
             source_id=excluded.source_id""",
        progs)
    c.executemany(
        """INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign,
                                channel_identifier, channel_title, begins_at, ends_at,
                                premiere, drm, genre_mask, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,0,?,?)
           ON CONFLICT(id) DO UPDATE SET
             channel_call_sign=excluded.channel_call_sign,
             channel_identifier=excluded.channel_identifier,
             channel_title=excluded.channel_title, begins_at=excluded.begins_at,
             ends_at=excluded.ends_at, premiere=excluded.premiere,
             genre_mask=excluded.genre_mask, updated_at=excluded.updated_at""",
        airs)


def _open(stream):
    """The stream, un-gzipped when its first bytes say so. The name is never
    consulted: a download has none worth trusting."""
    head = stream.read(2)
    stream.seek(0)
    return gzip.GzipFile(fileobj=stream) if head == b"\x1f\x8b" else stream


def parse(stream, source_id: int, offset_hours: int = 0, now: int | None = None) -> dict:
    """Stream one XMLTV file into guide_channels, programs and airings.
    Raises on a file that is not usable; the old guide stays then."""
    return _parse(stream, source_id, offset_hours, now)[0]


def _parse(stream, source_id, offset_hours, now, rebuild_index: bool = True):
    now = int(time.time()) if now is None else now
    counts = {"channels": 0, "programs": 0, "airings": 0, "skipped": 0}
    src = _open(stream)
    with db.tx() as c:
        stamp = _stamp(c, source_id, now)
        links = _linked(c, source_id)
    progs, airs, chans = [], [], []
    linked_once = False
    root = None
    ids = set()

    def flush_channels():
        if not chans:
            return
        with db.tx() as c:
            c.executemany(
                "INSERT INTO guide_channels (source_id, ext_id, name, callsign, "
                "number_hint, logo_url) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(source_id, ext_id) DO UPDATE SET name=excluded.name, "
                "callsign=excluded.callsign, number_hint=excluded.number_hint, "
                "logo_url=excluded.logo_url, stale=0", chans)
        chans.clear()

    def flush():
        if progs or airs:
            with db.tx() as c:
                _write(c, source_id, progs, airs, stamp)
            progs.clear()
            airs.clear()

    for event, el in iterparse(src, events=("start", "end")):
        if event == "start":
            if root is None:
                root = el
            continue
        if el.tag == "channel":
            ext = (el.get("id") or "").strip()
            if not ext:
                counts["skipped"] += 1
            else:
                names = [(n.text or "").strip() for n in el.findall("display-name")
                         if n.text and n.text.strip()]
                icon = el.find("icon")
                words = [n for n in names[1:] if not n.replace(".", "").isdigit()]
                nums = [n for n in names[1:] if n.replace(".", "").isdigit()]
                if ext not in ids:
                    ids.add(ext)
                    counts["channels"] += 1
                chans.append((source_id, ext, names[0] if names else None,
                              words[0] if words else None, nums[0] if nums else None,
                              icon.get("src") if icon is not None else None))
                if len(chans) >= BATCH:
                    flush_channels()
            el.clear()
            root.clear()
        elif el.tag == "programme":
            if not linked_once:
                # Channels come first in a real file: write them and link now,
                # so this one pass can write the airings too.
                linked_once = True
                flush_channels()
                linking.link_all(source_id)
                with db.tx() as c:
                    links = _linked(c, source_id)
            p = _programme(el, offset_hours)
            el.clear()
            root.clear()
            if p is None:
                counts["skipped"] += 1
                continue
            # No tuner channel links here: nothing could show or record it.
            if p["stop"] < now or not links.get(p["channel"]):
                continue
            guid = keys.make_xmltv(source_id, p["key"])
            mask = guide_index.normalize_genre_mask(
                p["cats"], p["section"] or "", p["type"] or ""
            )
            progs.append((guid, p["series"], p["title"], p["show"], p["summary"],
                          p["type"], p["section"], db.js(p["cats"]), p["thumb"],
                          p["date"], p["year"], p["rating"],
                          (p["stop"] - p["start"]) * 1000, p["season"], p["episode"],
                          mask, stamp, source_id))
            for vcn, cs, ident, title in links[p["channel"]]:
                airs.append((f"{guid}#{vcn}@{p['start']}", guid, vcn, cs, ident, title,
                             p["start"], p["stop"], p["premiere"], mask, stamp))
            if len(progs) >= BATCH:
                counts["airings"] += len(airs)
                flush()
    flush_channels()
    counts["airings"] += len(airs)
    flush()
    _prune_channels(source_id, ids)
    with db.tx() as c:
        counts["programs"] = c.execute(
            "SELECT COUNT(*) FROM programs WHERE source_id = ? AND updated_at = ?",
            (source_id, stamp)).fetchone()[0]
        if rebuild_index:
            guide_index.rebuild_channel_genres(c, now=now)
    if rebuild_index:
        with db.tx() as c:
            guide_index.rebuild_programs_fts(c)
        if counts["programs"] > 500 or counts["airings"] > 500:
            with db.tx() as c:
                c.execute("ANALYZE")
        guide_index.bump_meta_version()
    return counts, stamp


def _prune_channels(source_id: int, ids: set) -> None:
    """A channel the new file no longer lists is gone upstream (hidden or
    removed). Its automatic links are cleared so the next link pass can find a
    live match by id or name, or leave the channel on No guide. A link the
    person set stays, and so does the row it points at. An empty file prunes
    nothing: that is a bad feed, not a lineup with no channels."""
    if not ids:
        return
    with db.tx() as c:
        dead = [r["id"] for r in c.execute(
            "SELECT id, ext_id FROM guide_channels WHERE source_id = ?",
            (source_id,)).fetchall() if r["ext_id"] not in ids]
        for gid in dead:
            linking.drop_guide_row(c, gid)


def tidy(source_id: int, stamp: int | None = None, now: int | None = None) -> dict:
    """Drop this source's airings that already ended, that the latest file no
    longer lists (older than stamp) or whose channel is no longer linked, then
    the programs left with no airing."""
    now = int(time.time()) if now is None else now
    like = keys.make_xmltv(source_id, "") + "%"
    with db.tx() as c:
        a = c.execute(
            "DELETE FROM airings WHERE program_guid LIKE ? AND (ends_at < ? "
            "OR (? IS NOT NULL AND updated_at < ?) OR channel_vcn NOT IN "
            "(SELECT ch.vcn FROM channels ch JOIN guide_channels g ON "
            "g.id = ch.guide_channel_id WHERE g.source_id = ?))",
            (like, now, stamp, stamp, source_id)).rowcount
        p = c.execute(
            "DELETE FROM programs WHERE source_id = ? AND guid NOT IN "
            "(SELECT program_guid FROM airings)", (source_id,)).rowcount
        guide_index.rebuild_channel_genres(c, now=now)
        need_analyze = (
            a > 500
            or p > 500
            or c.execute(
                "SELECT COUNT(*) FROM programs WHERE source_id = ?", (source_id,)
            ).fetchone()[0]
            > 500
        )
    with db.tx() as c:
        guide_index.rebuild_programs_fts(c)
    if need_analyze:
        with db.tx() as c:
            c.execute("ANALYZE")
    guide_index.bump_meta_version()
    return {"airings": a, "programs": p}


def _cleanup(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _fetch(location: str):
    """The file to parse, and whether it is ours to delete afterwards. A
    failure says what went wrong and never where."""
    if not re.match(r"^https?://", location, re.I):
        if not os.path.isfile(location):
            raise Failed("file not found")
        return location, False
    tmpdir = paths.data_dir() / "xmltv-tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    # A crash or kill leaves its download behind; nothing here is ever kept.
    for old in tmpdir.iterdir():
        _cleanup(old)
    fd, tmp = tempfile.mkstemp(dir=str(tmpdir), suffix=".xml")
    quiet = _QuietHere()
    for n in _HTTP_LOGGERS:
        logging.getLogger(n).addFilter(quiet)
    try:
        started = time.time()
        with os.fdopen(fd, "wb") as out, httpx.stream(
                "GET", location, follow_redirects=True,
                timeout=httpx.Timeout(30.0, read=60.0)) as r:
            if r.status_code != 200:
                raise Failed(f"download failed (HTTP {r.status_code})")
            size = 0
            for chunk in r.iter_raw(1 << 20):
                size += len(chunk)
                if size > MAX_DOWNLOAD_BYTES:
                    raise Failed("the guide file is larger than 2 GB")
                out.write(chunk)
                if time.time() - started > MAX_DOWNLOAD_SECONDS:
                    raise Failed("download failed (too slow)")
    except Failed:
        _cleanup(tmp)
        raise
    except httpx.TimeoutException:
        _cleanup(tmp)
        raise Failed("download failed (timed out)") from None
    except Exception:
        _cleanup(tmp)
        raise Failed("download failed (could not connect)") from None
    finally:
        for n in _HTTP_LOGGERS:
            logging.getLogger(n).removeFilter(quiet)
    return tmp, True


def check(location: str) -> None:
    """Can this location be read at all? Looks at the first bytes only. Raises
    Failed with a sentence that never holds the location."""
    location = (location or "").strip()
    if not location:
        raise Failed("no location given")
    if not re.match(r"^https?://", location, re.I):
        try:
            # A pipe or device would block a worker on open.
            if not stat.S_ISREG(os.stat(location).st_mode):
                raise Failed("not a file")
            with open(location, "rb") as f:
                if not f.read(1):
                    raise Failed("the file is empty")
        except OSError:
            raise Failed("file not found") from None
        return
    quiet = _QuietHere()
    for n in _HTTP_LOGGERS:
        logging.getLogger(n).addFilter(quiet)
    try:
        with httpx.stream("GET", location, follow_redirects=True,
                          timeout=httpx.Timeout(15.0, read=30.0)) as r:
            if r.status_code != 200:
                raise Failed(f"download failed (HTTP {r.status_code})")
            for _ in r.iter_raw(1024):
                return
            raise Failed("the file is empty")
    except Failed:
        raise
    except httpx.TimeoutException:
        raise Failed("download failed (timed out)") from None
    except Exception:
        raise Failed("download failed (could not connect)") from None
    finally:
        for n in _HTTP_LOGGERS:
            logging.getLogger(n).removeFilter(quiet)


def _parse_file(path, source_id, offset, now, rebuild_index: bool = True):
    try:
        with open(path, "rb") as f:
            return _parse(f, source_id, offset, now, rebuild_index=rebuild_index)
    except DefusedXmlException:
        raise Failed("the file is not safe to read (it declares entities)") from None
    except ParseError:
        raise Failed("the file is not valid XML") from None
    except (gzip.BadGzipFile, zlib.error, EOFError):
        raise Failed("file is not valid gzip") from None
    except OSError:
        raise Failed("the file could not be read") from None


class XmltvSource(Source):
    kind = "xmltv"
    # Settings: location (URL or path, a secret), hours (refresh interval,
    # default 12), offset_hours (added to every time in the file: a positive
    # number moves times later).

    def _settings(self, row) -> dict:
        try:
            return json.loads(row["settings"] or "{}")
        except ValueError:
            return {}

    def interval_seconds(self, row) -> int:
        try:
            return max(1, int(self._settings(row).get("hours") or 12)) * 3600
        except (TypeError, ValueError):
            return 12 * 3600

    def run(self, row):
        s = self._settings(row)
        location = (s.get("location") or "").strip()
        if not location:
            return False, "no location set"
        try:
            offset = int(s.get("offset_hours") or 0)
        except (TypeError, ValueError):
            offset = 0
        try:
            return self._run(row["id"], location, offset)
        except Failed as e:
            return False, str(e)
        except Exception as e:
            # The type only: an exception's text can hold the location.
            log.warning("xmltv source %s failed (%s)", row["name"], type(e).__name__)
            return False, f"failed ({type(e).__name__})"

    def _run(self, source_id, location, offset):
        now = int(time.time())
        path, ours = _fetch(location)
        try:
            counts, stamp = _parse_file(path, source_id, offset, now, rebuild_index=False)
            with db.tx() as c:
                before = _pairs(_linked(c, source_id))
            linking.link_all(source_id)
            with db.tx() as c:
                after = _pairs(_linked(c, source_id))
            # Links that appeared only now (a file with its channels last):
            # one more pass writes their airings.
            if not after <= before:
                counts, stamp = _parse_file(path, source_id, offset, now, rebuild_index=False)
        finally:
            if ours:
                _cleanup(path)
        tidy(source_id, stamp, now)
        log.info("xmltv source %s: %d channels, %d programs, %d airings, %d skipped",
                 row_name(source_id), counts["channels"], counts["programs"],
                 counts["airings"], counts["skipped"])
        return True, (f"{counts['channels']} channels, {counts['programs']} programs, "
                      f"{counts['airings']} airings")

    def purge_counts(self, row) -> dict:
        like = keys.make_xmltv(row["id"], "") + "%"
        return {
            "programs": db.one("SELECT COUNT(*) AS n FROM programs WHERE source_id = ?",
                               (row["id"],))["n"],
            "airings": db.one("SELECT COUNT(*) AS n FROM airings WHERE program_guid LIKE ?",
                              (like,))["n"],
            "channels": db.one("SELECT COUNT(*) AS n FROM guide_channels WHERE source_id = ?",
                               (row["id"],))["n"],
        }

    def purge(self, row, c=None) -> dict:
        n = self.purge_counts(row)
        like = keys.make_xmltv(row["id"], "") + "%"

        def go(c):
            c.execute("DELETE FROM airings WHERE program_guid LIKE ?", (like,))
            c.execute("DELETE FROM programs WHERE source_id = ?", (row["id"],))
            c.execute("DELETE FROM guide_channels WHERE source_id = ?", (row["id"],))
        if c is not None:
            go(c)
        else:
            with db.tx() as c2:
                go(c2)
        return n


def row_name(source_id) -> str:
    r = db.one("SELECT name FROM guide_sources WHERE id = ?", (source_id,))
    return r["name"] if r else str(source_id)


register("xmltv", XmltvSource)
