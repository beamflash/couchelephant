"""Where the guide comes from. Each source is a row in guide_sources with a
kind (plex, and later others); a kind is a class that knows how to run it."""
import logging
import threading
import time

from .. import db

log = logging.getLogger("couchelephant.guides")

KINDS: dict[str, type] = {}

# The loop sleeps a whole interval after a sync that started a moment before
# next_run_at was set, so it wakes a hair early. Due means due within this.
SLACK = 60


# One source runs at a time. The sync loop and "Refresh now" both take it:
# an xmltv download sweeps the whole temp folder, so two at once would delete
# each other's file.
RUN_LOCK = threading.Lock()

# A source that is turned off keeps its airings but they are not shown or
# booked. Add to a query that joins programs as p.
HIDDEN_OFF = ("(p.source_id IS NULL OR p.source_id NOT IN "
              "(SELECT id FROM guide_sources WHERE enabled = 0 OR ce_kind_off(kind)))")
def dead_ch(alias: str = "") -> str:
    """A playlist channel whose playlist or entry is off. It is left out of
    listings by this test, never by changing the row: `hidden` is only ever the
    person's own choice. `alias` is the channels table's name, with a dot."""
    return (f"(COALESCE({alias}made_by, '') = 'm3u' AND NOT EXISTS (SELECT 1 FROM "
            f"playlist_channels pc JOIN playlists pl ON pl.id = pc.playlist_id "
            f"WHERE pc.vcn = {alias}vcn AND pc.enabled = 1 AND pl.enabled = 1))")


def shown_ch(alias: str = "") -> str:
    """Hidden by the person, or off with its playlist, tested on a channels row."""
    return f"COALESCE({alias}hidden, 0) = 0 AND NOT {dead_ch(alias)}"


def shown_ch_indexed(alias: str = "") -> str:
    """Indexed materialized check equivalent to shown_ch() for hot browse queries."""
    return f"{alias}shown = 1"


# A hidden channel is left out of every listing and new booking. Passes that
# already exist keep recording on it, so the pass queries use HIDDEN_OFF only.
HIDDEN_CH = ("(a.channel_vcn IS NULL OR a.channel_vcn NOT IN "
             "(SELECT channels.vcn FROM channels WHERE COALESCE(channels.hidden, 0) = 1 OR "
             + dead_ch("channels.") + "))")
# A channel the person linked to another guide is no longer Plex's: Plex's own
# listings of it stay in the table (Plex's sync owns them) but are not shown or
# booked. Add to a query that joins airings as a.
MOVED_PLEX = ("NOT (a.program_guid LIKE 'plex://%' AND a.channel_vcn IN (SELECT vcn "
              "FROM channels WHERE guide_link_by = 'user' AND guide_channel_id IS NOT NULL))")
SHOWN = HIDDEN_OFF + " AND " + HIDDEN_CH + " AND " + MOVED_PLEX


def plex_guided(ch) -> bool:
    """A channel Plex guides: a Plex house, not a playlist's row, and not one
    the person linked to another guide. No Plex key is needed: a row Plex
    maps without one is still Plex's. Everything else is CouchElephant's."""
    if not plex_set_up() or ch["made_by"] == "m3u":
        return False
    return not (ch["guide_link_by"] == "user" and ch["guide_channel_id"])


def no_guide(ch) -> bool:
    """A channel with no guide to show: not linked to one, and not one Plex
    guides. Such a row can still be watched and recorded by time."""
    return not ch["guide_channel_id"] and not plex_guided(ch)


class Busy(Exception):
    """A guide run is already going."""


# What Plex is to this install. "full" is a Plex house: Plex is a guide, a
# recorder and the library. "library" only takes finished recordings, in a
# house CouchElephant otherwise runs alone.
PLEX_ROLES = ("full", "library")


def plex_role() -> str:
    """'full', 'library', or '' with no Plex. A server saved before the role
    existed (an old database, an old export) is a Plex house."""
    if not (db.get_setting("plex_url") and db.get_setting("plex_token")):
        return ""
    role = db.get_setting("plex_role") or ""
    return role if role in PLEX_ROLES else "full"


def plex_set_up() -> bool:
    """A Plex house. Everything that makes Plex a guide, a recorder or the
    owner of passes asks this, so the library role never turns any of it on."""
    return plex_role() == "full"


def plex_connected() -> bool:
    """A Plex server takes finished recordings: a Plex house, or a house that
    only sends it recordings. The handover and its folders ask this."""
    return plex_role() != ""


def save_plex(url: str, token: str, role: str) -> None:
    """Every save of a Plex server goes through here. The role is written
    first: a loop that sees the address and token before the role would take a
    library-only server for a Plex house and add it as a guide source."""
    assert role in PLEX_ROLES, role
    db.set_setting("plex_role", role)
    db.set_setting("plex_url", url)
    db.set_setting("plex_token", token)


def forget_plex() -> None:
    """Drop the server. The token goes first, so nothing in between reads a
    half-removed Plex as a house."""
    db.set_setting("plex_token", "")
    db.set_setting("plex_url", "")
    db.set_setting("plex_role", "")


class Source:
    """One kind of guide source. The row carries the settings."""
    kind = ""

    def active(self, row) -> bool:
        return True

    def run(self, row) -> tuple[bool, str]:
        raise NotImplementedError

    def purge_counts(self, row) -> dict:
        return {}

    def purge(self, row, c=None) -> dict:
        """Kind-specific extras, on the connection `c` of the purge's one
        transaction. Rows every source has are removed by app/purge.py."""
        return {}

    def interval_seconds(self, row) -> int:
        return 3600

    def rested(self, row) -> bool:
        """False when its maker asked for more time between two downloads, so
        "refresh everything" and a restart leave it out."""
        return True

    def after_run(self, row, ok: bool, detail: str, wait: int) -> int:
        """Seconds until the next run, once this one is done."""
        return wait


def register(kind: str, cls) -> None:
    KINDS[kind] = cls


def sources(enabled_only: bool = False) -> list:
    sql = "SELECT * FROM guide_sources"
    if enabled_only:
        sql += " WHERE enabled = 1"
    return db.query(sql + " ORDER BY id")


def ensure_plex_source() -> None:
    """A house with Plex has exactly one plex row; a house without has none.
    Setup can add Plex after start-up, so run_due asks again each time."""
    if not plex_set_up():
        return
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO guide_sources (kind, name, settings, added_at) "
                  "VALUES ('plex', 'Plex', '{}', ?)", (int(time.time()),))


def _run_row(row, now: int, wait: int):
    """Run one source and record the result. Nothing here raises."""
    cls = KINDS[row["kind"]]
    src = None
    try:
        src = cls()
        ok, detail = src.run(row)
    except Exception as e:
        log.exception("guide source %s failed", row["name"])
        ok, detail = False, f"failed ({type(e).__name__})"
    try:
        wait = src.after_run(row, ok, detail, wait) if src else wait
    except Exception:
        log.exception("could not time the next run of guide source %s", row["name"])
    try:
        with db.tx() as c:
            c.execute("UPDATE guide_sources SET last_ok_at = ?, last_error = ?, "
                      "next_run_at = ? WHERE id = ?",
                      (now if ok else row["last_ok_at"], None if ok else detail,
                       now + wait, row["id"]))
    except Exception:
        log.exception("could not record the run of guide source %s", row["name"])
    try:
        from . import linking
        linking.retry_moves()
    except Exception:
        log.exception("could not settle the channels moved off Plex")
    return bool(ok), detail


def check_coverage(now: int | None = None) -> int:
    """Raise or clear the "guide is running out" notice of each enabled source.

    Plex is left to its own, wider check in health.check. A source counts only
    once it has refreshed successfully (a new one is still loading), and only
    through the channels that are shown and linked to it: a hidden or off
    channel, or one set to No guide, is not a reason to warn. Never raises.
    """
    from .. import health
    now = int(time.time()) if now is None else now
    try:
        raised = []
        for row in sources(enabled_only=True):
            if row["kind"] == "plex" or not row["last_ok_at"]:
                continue
            link = ("FROM channels c JOIN guide_channels g ON g.id = c.guide_channel_id "
                    "WHERE g.source_id = ? AND c.shown = 1")
            if not db.one("SELECT 1 " + link, (row["id"],)):
                continue
            # Each channel's last airing of this source, read backward off the
            # (channel, begins_at) index, so the check never walks every airing.
            end = db.one(
                "SELECT MAX((SELECT a.ends_at FROM airings a JOIN programs p "
                "ON p.guid = a.program_guid WHERE a.channel_vcn = c.vcn AND "
                "p.source_id = ? ORDER BY a.begins_at DESC LIMIT 1)) m " + link,
                (row["id"], row["id"]))["m"]
            n = health.source_short(row["name"], row["id"], end, now)
            if n:
                raised.append(n)
        # Also owns the code of any source since removed or turned off, so its
        # notice does not outlive it.
        owns = {n["code"] for n in raised} | {
            r["code"] for r in db.query(
                "SELECT code FROM notices WHERE resolved_at IS NULL "
                "AND code LIKE ? ESCAPE '\\'",
                (health.SOURCE_SHORT_PREFIX.replace("_", "\\_") + "%",))}
        health.record(raised, now, owns=owns)
        return len(raised)
    except Exception:
        log.exception("could not check how far the guide sources reach")
        return 0


def refresh(source_id: int) -> tuple[bool, str]:
    """Run one source now, due or not. Raises Busy when another run is going."""
    if not RUN_LOCK.acquire(blocking=False):
        raise Busy("A guide refresh is already running")
    try:
        row = db.one("SELECT * FROM guide_sources WHERE id = ?", (source_id,))
        cls = KINDS.get(row["kind"]) if row else None
        if cls is None:
            return False, "no such guide source"
        out = _run_row(row, int(time.time()), cls().interval_seconds(row))
        check_coverage()
        return out
    finally:
        RUN_LOCK.release()


def refresh_all() -> list[tuple[int, bool, str]]:
    """Run every enabled, active source now, due or not, under the one lock.
    Raises Busy when another run is going."""
    if not RUN_LOCK.acquire(blocking=False):
        raise Busy("A guide refresh is already running")
    try:
        out = []
        for row in sources(enabled_only=True):
            cls = KINDS.get(row["kind"])
            if cls is None or not cls().active(row) or not cls().rested(row):
                continue
            ok, detail = _run_row(row, int(time.time()), cls().interval_seconds(row))
            out.append((row["id"], ok, detail))
        check_coverage()
        return out
    finally:
        RUN_LOCK.release()


def run_due(now: int | None = None) -> list[tuple[int, bool, str]]:
    """Run every enabled source that is due. One failing never stops the
    next, and nothing here raises."""
    with RUN_LOCK:
        done = _run_due(now)
        try:
            from .. import playlist
            done = done + playlist.run_due(now)
        except Exception:
            log.exception("the playlist refresh pass failed")
        # Every tick, not only after a run: a source that keeps failing still
        # has to be judged by the clock.
        check_coverage(now)
        return done


def _run_due(now):
    now = int(time.time()) if now is None else now
    out = []
    try:
        ensure_plex_source()
        rows = sources(enabled_only=True)
    except Exception:
        log.exception("could not list the guide sources")
        return out
    for row in rows:
        cls = KINDS.get(row["kind"])
        if cls is None:
            continue
        try:
            src = cls()
            if not src.active(row):
                continue
            wait = src.interval_seconds(row)
            # Past one interval ahead means the clock went back: due.
            if (row["next_run_at"] or 0) <= now + wait + SLACK and \
                    (row["next_run_at"] or 0) > now + SLACK:
                continue
        except Exception:
            log.exception("guide source %s failed", row["name"])
            continue
        ok, detail = _run_row(row, now, wait)
        out.append((row["id"], ok, detail))
    return out


from . import hdhr, index, plex, sd, xmltv  # noqa: E402,F401  (registers the kinds)
