"""Schedules Direct, the guide source: its constants, the off switch, and the
source that reads a lineup into guide channels, programs, airings and pictures.

The login (username and SHA1) is a secret. Neither it nor a station or program
id ever goes in a log line, a reply or a notice: logs carry counts only."""
import json
import logging
import os
import random
import re
import tempfile
import time
from datetime import UTC, datetime, timedelta

from .. import db, health, teamcat
from . import Source, keys, linking, register
from . import index as guide_index
from .xmltv import _HTTP_LOGGERS, _linked, _QuietHere, _stamp, _write

log = logging.getLogger("couchelephant.guides.sd")

# Schedules Direct approved CouchElephant on 2026-12-06. Kept as a kill switch:
# when False, no kind, no setup choice, and the API says no.
SD_ENABLED = True

SD_BASE = "https://json.schedulesdirect.org/20141201"
# Never pull more than once an hour.
SD_HOURLY_FLOOR = 3600

NOT_AVAILABLE = "Schedules Direct is not available in this version. Use XMLTV."


def available() -> bool:
    """SD is on in code and this is not the public demo."""
    from .. import demo
    return SD_ENABLED and not demo.enabled()


def register_if_enabled(cls) -> None:
    """Register the SD kind, unless the switch is off."""
    if SD_ENABLED:
        register("sd", cls)


MAX_LINEUPS = 4
MAX_ADDS = 6
DAYS = 14
# Pictures fetched in one run; the rest come on the next one.
IMAGE_RUN_MAX = 1500
REFUSED = "Schedules Direct was read less than an hour ago."
_ID = re.compile(r"^[A-Za-z0-9]{1,32}$")


def _iso(text):
    try:
        return int(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
                   .replace(tzinfo=UTC).timestamp())
    except (TypeError, ValueError):
        return None


def _settings(row) -> dict:
    try:
        got = json.loads(row["settings"] or "{}")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _save(source_id, **changes) -> dict:
    """Merge into the row's settings, keeping every other key."""
    with db.tx() as c:
        r = c.execute("SELECT settings FROM guide_sources WHERE id = ?",
                      (source_id,)).fetchone()
        s = _settings(r) if r else {}
        s.update(changes)
        c.execute("UPDATE guide_sources SET settings = ? WHERE id = ?",
                  (json.dumps(s), source_id))
    return s


def _last_attempt() -> float:
    try:
        return float(db.get_setting("sd_last_attempt", "0") or 0)
    except ValueError:
        return 0.0


def _client(s):
    from .sd_client import SdClient
    # SD_BASE is read here, not at import, so a test can point it elsewhere.
    return SdClient(s.get("username") or "", s.get("sha1") or "", SD_BASE)


# ----- lineups

def _recent_adds(s, now=None) -> list:
    now = time.time() if now is None else now
    return [t for t in (s.get("adds") or []) if isinstance(t, (int, float)) and now - t < 86400]


def lineup_slots(row) -> dict:
    """How many of the account's 4 lineups are used and how many adds are left."""
    s = _settings(row)
    return {"used": len(s.get("lineups") or []), "max": MAX_LINEUPS,
            "adds_left_today": max(0, MAX_ADDS - len(_recent_adds(s)))}


def lineup_names(row) -> list[dict]:
    """The lineups on the source, each with the name Schedules Direct gives
    it. One whose name is not known yet shows its ID until the next read."""
    s = _settings(row)
    names = s.get("lineup_names") or {}
    return [{"id": x, "name": str(names.get(x) or x)} for x in (s.get("lineups") or [])]


def add_lineup(source_id, lineup_id, name: str = "") -> dict:
    """Add a lineup to the account. The limits are checked here first, so a
    refused add costs no request (and no strike against the account)."""
    from .sd_client import SdError
    row = db.one("SELECT * FROM guide_sources WHERE id = ?", (source_id,))
    s = _settings(row)
    have = list(s.get("lineups") or [])
    if lineup_id in have:
        return lineup_slots(row)
    if len(have) >= MAX_LINEUPS:
        raise SdError(4101, "A Schedules Direct account holds 4 lineups. Remove one first.",
                      "show")
    adds = _recent_adds(s)
    if len(adds) >= MAX_ADDS:
        raise SdError(4100, "Schedules Direct allows 6 lineup adds a day. Try again tomorrow.",
                      "show")
    _client(s).add_lineup(lineup_id)
    names = dict(s.get("lineup_names") or {})
    if name:
        names[lineup_id] = name
    s = _save(source_id, lineups=have + [lineup_id], adds=adds + [time.time()],
              lineup_names=names)
    return lineup_slots({"settings": json.dumps(s)})


def remove_lineup(source_id, lineup_id) -> dict:
    row = db.one("SELECT * FROM guide_sources WHERE id = ?", (source_id,))
    s = _settings(row)
    _client(s).remove_lineup(lineup_id)
    names = {k: v for k, v in (s.get("lineup_names") or {}).items() if k != lineup_id}
    s = _save(source_id, lineups=[x for x in (s.get("lineups") or []) if x != lineup_id],
              adds=_recent_adds(s), lineup_names=names)
    return lineup_slots({"settings": json.dumps(s)})


# ----- reading one program

def _section(p) -> str:
    low = " ".join([p.get("showType") or "", p.get("entityType") or "",
                    " ".join(p.get("genres") or [])]).lower()
    if "sport" in low:
        return "sports"
    if (p.get("programID") or "").startswith("MV") or "movie" in low:
        return "movies"
    return "shows"


def _gracenote(p):
    for m in p.get("metadata") or []:
        g = m.get("Gracenote") if isinstance(m, dict) else None
        if g:
            return g.get("season"), g.get("episode")
    return None, None


def _teams(p) -> list:
    """The teams of a sports event, put onto the catalog's spelling."""
    out = []
    for t in ((p.get("eventDetails") or {}).get("teams") or []):
        name = (t.get("name") or "").strip() if isinstance(t, dict) else ""
        if not name:
            continue
        hit = teamcat.find(name)
        out.append({"id": None, "name": hit["name"] if hit else name})
    return out


def _program(p, stamp, source_id, minutes, pics=()):
    pid = p["programID"]
    title = ((p.get("titles") or [{}])[0].get("title120") or "").strip()
    if not title:
        return None
    ep = (p.get("episodeTitle150") or "").strip()
    desc = p.get("descriptions") or {}
    text = ""
    for k in ("description1000", "description100"):
        if desc.get(k):
            text = desc[k][0].get("description") or ""
            break
    section = _section(p)
    genres = p.get("genres") or []
    ptype = "movie" if pid.startswith("MV") else "episode"
    mask = guide_index.normalize_genre_mask(genres, section, ptype)
    season, episode = _gracenote(p)
    year = (p.get("movie") or {}).get("year")
    air = p.get("originalAirDate")
    return (keys.make_sd(pid), pid[:10] if pid[:2] in ("EP", "SH") else title,
            ep or title, title if ep else None, text or None,
            ptype, section,
            db.js(genres), route_for(pid) if pid in pics else None, air,
            int(year) if str(year or "").isdigit() else (int(air[:4]) if air else None),
            None, minutes * 60000, season, episode, mask, stamp, source_id)


# ----- pictures

def _pick(data):
    """The best poster in a program's artwork list."""
    good = [d for d in data if isinstance(d, dict) and d.get("uri") and not d.get("code")]
    good.sort(key=lambda d: (d.get("ratio") != "2x3",
                             d.get("category") not in ("Poster Art", "Box Art")))
    return good[0]["uri"] if good else None


def _image_dir(source_id):
    from .. import purge
    d = purge.pictures_dir(source_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def route_for(program_id) -> str:
    """The address of a kept picture on this server. Never an SD link."""
    return f"/api/tv/art/sd/{program_id}"


def _keep_image(source_id, program_id, blob) -> str | None:
    if not (blob[:3] == b"\xff\xd8\xff" or blob[:8] == b"\x89PNG\r\n\x1a\n"):
        return None
    d = _image_dir(source_id)
    fd, tmp = tempfile.mkstemp(dir=str(d), suffix=".part")
    with os.fdopen(fd, "wb") as f:
        f.write(blob)
    path = str(d / f"{program_id}.img")
    os.replace(tmp, path)
    return path


def _settle(ids) -> None:
    """These programs have no picture to wait for."""
    if ids:
        with db.tx() as c:
            c.executemany("UPDATE sd_programs SET picture_due = 0 WHERE program_id = ?",
                          [(i,) for i in ids])


def _pictures(client, source_id, now) -> int:
    """Download the pictures programs are waiting for, right away (SD's link
    lives two minutes) and keep the file. The ones the cap or the day's limit
    cut off stay due for the next run."""
    from .sd_client import IMAGE_LIMITS, SdError, SdNetworkError
    due = [r[0] for r in db.query(
        "SELECT program_id FROM sd_programs WHERE picture_due = 1 AND "
        "'sd:' || program_id IN (SELECT guid FROM programs) ORDER BY rowid LIMIT ?",
        (IMAGE_RUN_MAX,)) if _ID.match(r[0])]
    if not due:
        return 0
    got, listed, done, cut = 0, set(), [], False
    for item in client.program_images(due) or []:
        pid = item.get("programID") if isinstance(item, dict) else None
        if pid not in due:
            continue
        listed.add(pid)
        data = item.get("data")
        code = item.get("code")
        if not code and isinstance(data, dict):
            code = data.get("code")
        elif not code and isinstance(data, list) and any(
                isinstance(d, dict) and d.get("code") == 6001 for d in data):
            code = 6001
        if code == 6001:
            continue            # SD is still making it: due again next run
        uri = None if code else _pick(data if isinstance(data, list) else [])
        if not uri:
            done.append(pid)
            continue
        try:
            blob = client.image(uri)
        except SdError as e:
            if e.action == "stop":
                raise
            if e.code in IMAGE_LIMITS or e.action != "show" or isinstance(e, SdNetworkError):
                # The day's allowance, or any wait or network trouble: stop
                # here and leave the rest due for the next run.
                cut = True
                break
            done.append(pid)
            continue
        path = _keep_image(source_id, pid, blob) if isinstance(blob, bytes) else None
        if path:
            with db.tx() as c:
                c.execute("INSERT OR REPLACE INTO sd_images (program_key, path, fetched_at) "
                          "VALUES (?, ?, ?)", (pid, path, now))
                c.execute("UPDATE programs SET thumb = ? WHERE guid = ?",
                          (route_for(pid), keys.make_sd(pid)))
            got += 1
        done.append(pid)
    # A program SD never listed has no art to wait for.
    if not cut:
        done += [p for p in due if p not in listed]
    _settle(done)
    return got


# ----- the source

class SdSource(Source):
    kind = "sd"
    # Settings: username, sha1 (both secret), lineups [id], adds [timestamps],
    # minute (the minute of the hour it refreshes, set once at random).

    def __init__(self):
        self._refused = False

    def _minute(self, row) -> int:
        s = _settings(row)
        m = s.get("minute")
        if isinstance(m, int) and 0 <= m < 60:
            return m
        m = random.randrange(60)
        _save(row["id"], minute=m)
        return m

    def interval_seconds(self, row) -> int:
        now = time.time()
        t = now + 86400
        t = t - (t % 3600) + self._minute(row) * 60
        return int(t - now)

    def after_run(self, row, ok, detail, wait) -> int:
        now = time.time()
        if self._refused:
            # Nothing was read: try again when the hour is up, or at the time
            # the schedule already had if that is later.
            at = max(row["next_run_at"] or 0, _last_attempt() + SD_HOURLY_FLOOR)
            return max(60, int(at - now))
        if ok:
            return wait
        try:
            until = float(db.get_setting("sd_backoff_until", "0") or 0)
        except ValueError:
            until = 0.0
        return max(60, int(until - now)) if until > now else wait

    def run(self, row):
        from .sd_client import SdError
        self._refused = False
        s = _settings(row)
        if not (s.get("username") and s.get("sha1")):
            return False, "no Schedules Direct login set"
        # The floor counts every attempt, a failed one and a manual one too.
        if time.time() - _last_attempt() < SD_HOURLY_FLOOR:
            self._refused = True
            return False, REFUSED
        db.set_setting("sd_last_attempt", time.time())
        self._minute(row)
        # httpx logs every request address at INFO and a picture address holds
        # a program id: this thread's lines from it are dropped for the run.
        quiet = _QuietHere()
        for n in _HTTP_LOGGERS:
            logging.getLogger(n).addFilter(quiet)
        try:
            out = self._run(row, s)
        except SdError as e:
            return self._failed(row, e)
        except Exception as e:
            # The type only: a message could carry an id or the login.
            log.warning("sd source %s failed (%s)", row["name"], type(e).__name__)
            return False, f"failed ({type(e).__name__})"
        finally:
            for n in _HTTP_LOGGERS:
                logging.getLogger(n).removeFilter(quiet)
        with db.tx() as c:
            c.execute("UPDATE notices SET resolved_at = ? WHERE resolved_at IS NULL "
                      "AND code LIKE 'sd_stopped_%'", (int(time.time()),))
        return True, out

    def _failed(self, row, e):
        detail = e.message or f"Schedules Direct error {e.code}"
        log.warning("sd source %s: SD answered code %s (%s)", row["name"], e.code, e.action)
        if e.action == "stop":
            now = int(time.time())
            with db.tx() as c:
                c.execute("UPDATE guide_sources SET enabled = 0 WHERE id = ?", (row["id"],))
            health.record([{
                "code": f"sd_stopped_{e.code}", "severity": "bad",
                "title": "Schedules Direct stopped",
                "detail": detail,
                "hint": "Check your Schedules Direct account, then use Sign in "
                        "again on its row in Settings."}], now, owns=set())
        return False, detail

    def _run(self, row, s) -> str:
        sid = row["id"]
        client = _client(s)
        now = int(time.time())
        mine = client.lineups()
        on_account = [x.get("lineup") for x in (mine.get("lineups") or [])
                      if isinstance(x, dict) and x.get("lineup")]
        # The names come with every read, so a lineup added before names were
        # kept gets its name here.
        names = {x["lineup"]: str(x["name"]) for x in (mine.get("lineups") or [])
                 if isinstance(x, dict) and x.get("lineup") and x.get("name")}
        if names and names != {k: v for k, v in (s.get("lineup_names") or {}).items()
                               if k in names}:
            _save(sid, lineup_names={**(s.get("lineup_names") or {}), **names})
        wanted = s.get("lineups") or []
        use = [x for x in on_account if not wanted or x in wanted]
        seen = self._channels(client, sid, use)
        linking.link_all(sid)
        written = self._airings(client, sid, now, rebuild_index=False)
        pics = _pictures(client, sid, now)
        self._tidy(sid, now)
        linking.link_all(sid)
        log.info("sd source %s: %d lineups, %d channels, %d programs read, %d pictures",
                 row["name"], len(use), seen, len(written), pics)
        return f"{seen} channels, {len(written)} programs, {pics} pictures"

    def _channels(self, client, sid, lineups) -> int:
        from .sd_client import SdError
        rows, ids, skipped = [], set(), set()
        for lid in lineups:
            try:
                m = client.lineup_map(lid)
            except SdError as e:
                if e.action != "show":
                    raise
                # SD refuses this one lineup: leave it, read the others.
                log.warning("sd source: a lineup could not be read (code %s)", e.code)
                skipped.add(lid)
                continue
            nums = {}
            for e in m.get("map") or []:
                num = e.get("channel") or ""
                if not num and e.get("atscMajor") is not None:
                    num = f"{e['atscMajor']}.{e.get('atscMinor', 0)}"
                nums.setdefault(str(e.get("stationID")), num)
            for st in m.get("stations") or []:
                ext = str(st.get("stationID") or "")
                if not ext or ext in ids:
                    continue
                ids.add(ext)
                logo = (st.get("logo") or {}).get("URL")
                rows.append((sid, ext, st.get("name"), st.get("callsign"),
                             nums.get(ext) or None, logo, lid))
        with db.tx() as c:
            c.executemany(
                "INSERT INTO guide_channels (source_id, ext_id, name, callsign, number_hint, "
                "logo_url, lineup_id) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(source_id, ext_id) DO UPDATE SET name=excluded.name, "
                "callsign=excluded.callsign, number_hint=excluded.number_hint, "
                "logo_url=excluded.logo_url, lineup_id=excluded.lineup_id", rows)
            # A lineup that was removed takes its stations, and every link to
            # them, a user's too, with it. The channel then shows no guide.
            for g in c.execute("SELECT id, ext_id, lineup_id FROM guide_channels "
                               "WHERE source_id = ?", (sid,)).fetchall():
                if g["ext_id"] not in ids and g["lineup_id"] not in skipped:
                    c.execute("UPDATE channels SET guide_channel_id = NULL, "
                              "guide_link_by = NULL WHERE guide_channel_id = ?", (g["id"],))
                    c.execute("DELETE FROM guide_channels WHERE id = ?", (g["id"],))
        return len(ids)

    def _airings(self, client, sid, now, rebuild_index: bool = True) -> list:
        """Fetch the changed station-days and write them. Returns the program
        ids of the airings written."""
        with db.tx() as c:
            links = _linked(c, sid)
            stamp = _stamp(c, sid, now)
        if not links:
            return []
        today = datetime.now(UTC).date()
        days = [(today + timedelta(days=i)).isoformat() for i in range(DAYS)]
        got = client.schedule_md5(sorted(links), days) or {}
        held = {(r["station_id"], r["day"]): (r["md5"], r["vcns"]) for r in db.query(
            "SELECT * FROM sd_days WHERE source_id = ?", (sid,))}
        vcns = {st: "|".join(sorted(t[0] for t in ts)) for st, ts in links.items()}
        newmd5, want = {}, {}
        for st, per in got.items():
            if st not in links or not isinstance(per, dict):
                continue
            for day, info in per.items():
                if not isinstance(info, dict) or info.get("code") or not info.get("md5"):
                    continue    # a day SD cannot give: skipped, not retried here
                newmd5[(st, day)] = info["md5"]
                if held.get((st, day)) != (info["md5"], vcns[st]):
                    want.setdefault(st, []).append(day)
        if not want:
            return []
        sched = client.schedules(sorted(want), dates=want) or []
        entries = []                        # (station, day, [program entries])
        for item in sched:
            if not isinstance(item, dict) or item.get("code") or "programs" not in item:
                continue
            st = str(item.get("stationID"))
            day = (item.get("metadata") or {}).get("startDate")
            if st in want and day in want[st]:
                entries.append((st, day, item["programs"]))
        known = {r[0]: r[1] for r in db.query("SELECT program_id, md5 FROM sd_programs")}
        have_masks = {
            r[0]: r[1]
            for r in db.query("SELECT guid, genre_mask FROM programs WHERE guid LIKE 'sd:%'")
        }
        need = sorted({e["programID"] for _, _, ps in entries for e in ps
                       if isinstance(e, dict) and e.get("programID")
                       and (keys.make_sd(e["programID"]) not in have_masks
                            or known.get(e["programID"]) != e.get("md5"))})
        pics = {r[0] for r in db.query("SELECT program_key FROM sd_images")}
        progs, md5s, ok_ids = [], {}, set()
        sched_md5 = {e["programID"]: e.get("md5") for _, _, ps in entries for e in ps
                     if isinstance(e, dict) and e.get("programID")}
        mins = {e["programID"]: int((e.get("duration") or 0) // 60)
                for _, _, ps in entries for e in ps if isinstance(e, dict) and e.get("programID")}
        teams = {}
        for p in client.programs(need) or []:
            if not isinstance(p, dict) or p.get("code") or not p.get("programID"):
                continue    # SD said no to this one: skip it, never ask again in a loop
            row = _program(p, stamp, sid, mins.get(p["programID"], 0), pics)
            if row:
                progs.append(row)
                have_masks[row[0]] = row[15]
                md5s[p["programID"]] = sched_md5.get(p["programID"])
                ok_ids.add(p["programID"])
                if _section(p) == "sports":
                    t = _teams(p)
                    if t:
                        teams[row[0]] = t
        airs = []
        for st, _day, ps in entries:
            for e in ps:
                pid = e.get("programID") if isinstance(e, dict) else None
                start = _iso(e.get("airDateTime")) if pid else None
                if not start or not (pid in ok_ids or keys.make_sd(pid) in have_masks):
                    continue
                g = keys.make_sd(pid)
                mask = have_masks.get(g, 0)
                end = start + int(e.get("duration") or 0)
                for vcn, cs, ident, title in links[st]:
                    airs.append((f"{g}#{vcn}@{start}", g, vcn, cs, ident, title, start, end,
                                 1 if e.get("new") else 0, mask, stamp))
        with db.tx() as c:
            _write(c, sid, progs, airs, stamp)
            for guid, t in teams.items():
                c.execute("UPDATE programs SET teams = ? WHERE guid = ?", (db.js(t), guid))
            # A program that already has its picture is not waiting for one.
            c.executemany(
                "INSERT INTO sd_programs (program_id, md5, picture_due) VALUES (?, ?, "
                "NOT EXISTS (SELECT 1 FROM sd_images WHERE program_key = ?)) "
                "ON CONFLICT(program_id) DO UPDATE SET md5 = excluded.md5",
                [(i, m, i) for i, m in md5s.items()])
            # A refetched day lists what is there now: older rows of it are gone.
            for st, day, _ in entries:
                d0 = int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp())
                for vcn in [t[0] for t in links[st]]:
                    c.execute("DELETE FROM airings WHERE channel_vcn = ? AND begins_at >= ? "
                              "AND begins_at < ? AND program_guid LIKE 'sd:%' "
                              "AND updated_at < ?", (vcn, d0, d0 + 86400, stamp))
                c.execute("INSERT OR REPLACE INTO sd_days (source_id, station_id, day, md5, "
                          "vcns) VALUES (?,?,?,?,?)",
                          (sid, st, day, newmd5[(st, day)], vcns[st]))
            if rebuild_index:
                guide_index.rebuild_channel_genres(c, now=now)
        if rebuild_index:
            with db.tx() as c:
                guide_index.rebuild_programs_fts(c)
            if len(progs) > 500 or len(airs) > 500:
                with db.tx() as c:
                    c.execute("ANALYZE")
            guide_index.bump_meta_version()
        return sorted({a[1][3:] for a in airs})

    def _tidy(self, sid, now) -> None:
        """Drop what already aired, what no linked channel shows, and the
        programs and pictures nothing airs any more."""
        with db.tx() as c:
            c.execute(
                "DELETE FROM airings WHERE program_guid IN (SELECT guid FROM programs "
                "WHERE source_id = ?) AND (ends_at < ? OR channel_vcn NOT IN (SELECT "
                "ch.vcn FROM channels ch JOIN guide_channels g ON g.id = ch.guide_channel_id "
                "WHERE g.source_id = ?))", (sid, now, sid))
            c.execute("DELETE FROM programs WHERE source_id = ? AND guid LIKE 'sd:%' "
                      "AND guid NOT IN (SELECT program_guid FROM airings)", (sid,))
            c.execute("DELETE FROM sd_days WHERE source_id = ? AND day < ?",
                      (sid, datetime.now(UTC).date().isoformat()))
            gone = c.execute(
                "SELECT program_key, path FROM sd_images WHERE 'sd:' || program_key NOT IN "
                "(SELECT guid FROM programs)").fetchall()
            for g in gone:
                c.execute("DELETE FROM sd_images WHERE program_key = ?", (g["program_key"],))
            c.execute("DELETE FROM sd_programs WHERE 'sd:' || program_id NOT IN "
                      "(SELECT guid FROM programs)")
            guide_index.rebuild_channel_genres(c, now=now)
            need_analyze = (
                c.execute("SELECT COUNT(*) FROM programs WHERE source_id = ?", (sid,)).fetchone()[0]
                > 500
            )
        with db.tx() as c:
            guide_index.rebuild_programs_fts(c)
        if need_analyze:
            with db.tx() as c:
                c.execute("ANALYZE")
        guide_index.bump_meta_version()
        for g in gone:
            try:
                os.remove(g["path"])
            except OSError:
                pass

    def purge_counts(self, row) -> dict:
        from .. import purge
        return {
            "lineups": len(_settings(row).get("lineups") or []),
            "pictures": len(purge._cached_files(row["id"])),
        }

    def purge(self, row, c=None) -> dict:
        """Everything of ours in the one transaction: bookkeeping rows and the sd_
        settings (stops, waits), except the two limit counters. The picture files go with the
        source's folder after the commit."""
        n = self.purge_counts(row)

        def go(c):
            c.execute("DELETE FROM sd_days WHERE source_id = ?", (row["id"],))
            c.execute("DELETE FROM sd_programs")
            c.execute("DELETE FROM sd_images")
            # The two limit counters stay, and so does a wait that is still
            # running: a remove and a new sign-in must not skip SD's limits.
            keep = ["sd_token_requests_day", "sd_last_attempt"]
            try:
                waiting = float(db.get_setting("sd_backoff_until", "0") or 0) > time.time()
            except ValueError:
                waiting = False
            if waiting:
                keep += [r[0] for r in c.execute(
                    "SELECT key FROM settings WHERE key LIKE 'sd\\_backoff\\_%' ESCAPE '\\'")]
            c.execute("DELETE FROM settings WHERE key LIKE 'sd\\_%' ESCAPE '\\' AND key NOT IN ("
                      + ",".join("?" * len(keep)) + ")", keep)

        if c is not None:
            go(c)
        else:
            with db.tx() as c2:
                go(c2)
        from .sd_client import reset
        reset()
        return n


register_if_enabled(SdSource)
