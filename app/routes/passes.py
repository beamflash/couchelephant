"""The recordings page: the schedule, passes, rules, smart filters."""
import asyncio
import time

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import (
    auth,
    db,
    demo,
    expectations,
    exposure,
    passes,
    recorder,
    smartfilter,
    sync,
    teamcat,
    tuner,
)
from ..guides import SHOWN, plex_set_up, shown_ch
from ..plex import PlexError
from ..sources import tmdb, tvmaze
from ._shared import _int, _logo_map, _plex, current_user, page, plex_session
from .guide import _PASS_ICON, _why_for  # noqa: F401
from .record import (
    _PASS_HIDDEN,
    SPORTS_PADDING,
    _make_pass,
    _pass_prefs,
    _template_payload,
    _who_records,
    recorder_off,
)

router = APIRouter()

# ---------- recordings ----------

def _can_redetect_ads(request: Request) -> bool:
    if db.get_setting("adskip_ai_enabled") != "1":
        return False
    if demo.enabled():
        return False
    if exposure.away_on() and not exposure.is_home(request):
        return False
    if auth.mode() != "none":
        user = current_user(request)
        if not user or user.get("role") != "admin":
            return False
    return True


@router.get("/recordings", response_class=HTMLResponse)
def recordings(request: Request, sub: str = ""):
    """What is already recorded. The set-to-record lists moved to /schedules.

    The shell. Everything on it is fetched from /api/schedule and /api/rules.

    This route used to build the rules, the grabs, the upcoming picks, the
    teams and the decision log on every page load, for a template that stopped
    reading any of them. The upcoming picks alone ran a full pass evaluation
    and threw it away.
    """
    if sub in ("schedule", "sports", "season"):
        return RedirectResponse("/schedules?sub=" + sub, status_code=301)
    return page(request, "recordings.html", can_redetect_ads=_can_redetect_ads(request))


@router.get("/schedules", response_class=HTMLResponse)
def schedules(request: Request):
    """What is set to record: Scheduled, Sports pass and Season pass."""
    return page(request, "schedules.html", can_redetect_ads=_can_redetect_ads(request))


# ---------- passes ----------

@router.get("/passes")
def passes_redirect():
    """Sports passes are no longer a page of their own."""
    return RedirectResponse("/schedules", status_code=301)


def _live_airing_id(stored, vcn, begins_at):
    """The id the guide holds for this broadcast now.

    A stored id is a handle into the guide as it was, never a name for a
    broadcast: a refresh renumbers airings without moving them, and one game
    here collected nine ids over three weeks. A row carrying a retired id opens
    a panel saying the program does not exist, which is how a recording that
    is perfectly fine comes to look broken.
    """
    if stored and db.one("SELECT 1 FROM airings WHERE id = ?", (stored,)):
        return stored
    a = db.one("SELECT id FROM airings WHERE channel_vcn = ? AND begins_at = ? LIMIT 1",
               (vcn, begins_at))
    return a["id"] if a else stored


def _why_map():
    """For each broadcast we booked, what booked it.

    Keyed by (channel, start), because that pair names one broadcast and is the
    only thing Plex's own grab list and our record of it share.
    """
    out = {}
    for r in db.query(
            """SELECT o.channel_vcn, o.begins_at, o.source, o.airing_id, o.pass_id,
                      p.kind, p.team_name, p.series_title, p.label, p.filter,
                      e.subtitle AS stand_in, e.title AS stand_in_team
               FROM our_grabs o LEFT JOIN passes p ON p.id = o.pass_id
               LEFT JOIN expectations e ON e.id = o.expectation_id"""):
        name = passes.rule_label(r)
        if r["pass_id"] and name:
            out[(r["channel_vcn"], r["begins_at"])] = {
                "who": "ce",
                "kind": _PASS_ICON.get(r["kind"], "series"),
                "reason": f"the {name} pass",
                "pass_id": r["pass_id"],
                "airing_id": r["airing_id"],
                # The matchup the league's schedule gave, for a slot the guide
                # still lists under a generic name. See `_stand_in_note`.
                "stand_in": r["stand_in"] or r["stand_in_team"],
            }
        else:
            out[(r["channel_vcn"], r["begins_at"])] = {
                "who": "ce", "kind": "one",
                "reason": "recorded once, by hand",
                "pass_id": None, "airing_id": r["airing_id"],
            }
    return out


# A booking a pass tried to make and could not.
#
# Until 2026-09-10 a failure was invisible. The program dropped off "Waiting
# for the Plex guide data" the moment the guide carried it, and then nothing
# took its place: no row in the agenda, no block in the calendar, and no way to
# tell "nothing was on" from "we tried 364 times and Plex said no". A silent
# failure on a DVR is worse than a loud one, because you find out when you sit
# down to watch.
#
# So a failure is a row in the same schedule feed as a real booking. Both views
# read that feed, so neither can forget to show it.
#
# `last` is the newest action for the broadcast and it has to be the failure, or
# a booking that succeeded on the retry would keep showing as broken. `fails`
# counts every attempt, which is what says whether this is a blip or a wall.
# A row is dropped once the GAME is being recorded, whoever booked it, and
# once the broadcast is in the past: neither is something the user can still
# act on. Three ways it can be recorded, because a channel and a start time
# are not a durable name for a broadcast. A guide refresh moved one NFL game
# fifteen minutes on 2026-09-13 and the red row went on saying NOT RECORDING
# directly above the booking that was recording it, until kickoff.
#
# GROUPED BY CHANNEL AND START, NOT BY AIRING. An airing id is not stable: a
# guide refresh mints new ones, so one broadcast that failed for three weeks had
# NINE airing ids and would have drawn nine identical red rows for the same
# game. Channel plus start time names one broadcast for as long as it is on.
#
# `fail_airing_id` is resolved against the guide as it stands now rather than
# taken from the log, because the id in the oldest failure usually no longer
# exists and the Try again button needs one that does.
#
# Both grouped subqueries carry the same future cutoff as the outer WHERE, and
# that is exact rather than an approximation: `begins_at` is a GROUP BY column,
# so filtering on it drops whole groups and cannot change `MAX(id)` inside a
# group that survives. Without it, a sixty-day audit trail is sorted in full to
# answer a question about what has not aired yet, and about four fifths of the
# rows are discarded one join later.
_FAILED_SQL = """
  SELECT NULL AS id, pa.program_title AS title,
         COALESCE(pa.parent_title, p.grandparent_title, '') AS parent_title,
         pa.channel_vcn AS channel_vcn, pa.begins_at AS begins_at,
         COALESCE(a.ends_at, live.ends_at) AS ends_at,
         'failed' AS status, NULL AS subscription,
         COALESCE(live.id, pa.airing_id) AS fail_airing_id, pa.reason AS error,
         pa.pass_id AS fail_pass_id, f.n AS attempts,
         f.first_at AS first_at, pa.created_at AS last_at,
         NULL AS stand_in
  FROM pass_actions pa
  JOIN (SELECT channel_vcn, begins_at, MAX(id) AS mx FROM pass_actions
        WHERE airing_id IS NOT NULL AND dry_run = 0
          AND COALESCE(begins_at, 0) > ?
        GROUP BY channel_vcn, begins_at) last ON last.mx = pa.id
  JOIN (SELECT channel_vcn, begins_at, COUNT(*) AS n, MIN(created_at) AS first_at
        FROM pass_actions WHERE action = 'failed' AND dry_run = 0
          AND airing_id IS NOT NULL AND COALESCE(begins_at, 0) > ?
        GROUP BY channel_vcn, begins_at) f
    ON f.channel_vcn = pa.channel_vcn AND f.begins_at = pa.begins_at
  LEFT JOIN airings a ON a.id = pa.airing_id
  LEFT JOIN airings live ON live.channel_vcn = pa.channel_vcn
                        AND live.begins_at = pa.begins_at
  LEFT JOIN programs p ON p.guid = pa.program_guid
  WHERE pa.action = 'failed' AND COALESCE(pa.begins_at, 0) > ?
    AND NOT EXISTS (SELECT 1 FROM plex_grabs g
                    WHERE g.channel_vcn = pa.channel_vcn
                      AND g.begins_at = pa.begins_at)
    AND NOT EXISTS (SELECT 1 FROM plex_grabs g
                      JOIN airings ga ON ga.channel_vcn = g.channel_vcn
                                     AND ga.begins_at = g.begins_at
                     WHERE ga.program_guid = pa.program_guid)
    AND NOT EXISTS (SELECT 1 FROM our_grabs o
                      JOIN plex_grabs g ON g.subscription = o.subscription
                     WHERE o.program_guid = pa.program_guid)
"""

_GRABS_SQL = """
  SELECT g.id AS id, g.title AS title, g.parent_title AS parent_title,
         g.channel_vcn AS channel_vcn, g.begins_at AS begins_at,
         g.ends_at AS ends_at, g.status AS status, g.subscription AS subscription,
         NULL AS fail_airing_id, NULL AS error, NULL AS fail_pass_id,
         0 AS attempts, NULL AS first_at, NULL AS last_at,
         NULL AS stand_in
  FROM plex_grabs g
"""


# What our own recorder holds. Plex has no grab for these, so without this
# branch a broadcast CouchElephant records itself would be missing from the one
# list that says what will record. `fail_airing_id` and `fail_pass_id` carry
# the airing and the pass, as they do for a failed booking.
_OURS_SQL = """
  SELECT 'ce:' || r.id AS id, r.title AS title,
         COALESCE(r.show_title, '') AS parent_title,
         r.channel_vcn AS channel_vcn, r.begins_at AS begins_at,
         r.ends_at AS ends_at,
         CASE r.state WHEN 'scheduled' THEN 'scheduled'
                      WHEN 'recording' THEN 'inprogress'
                      WHEN 'failed' THEN 'missed'
                      WHEN 'moving' THEN 'moving to Plex'
                      WHEN 'in_plex' THEN 'in Plex'
                      ELSE 'complete' END AS status,
         NULL AS subscription, r.airing_id AS fail_airing_id, r.error AS error,
         r.pass_id AS fail_pass_id, 0 AS attempts, NULL AS first_at, NULL AS last_at,
         COALESCE(e.subtitle, e.title) AS stand_in
  FROM recordings r
  LEFT JOIN expectations e ON e.id = r.expectation_id
  WHERE r.kind = 'recording'
"""


def _schedule_source(now):
    """Real bookings and failed ones, in one set, so paging cannot split them.

    A UNION rather than two queries merged afterwards. Merged afterwards, a
    failure that sorts past the end of the first page lands on no page at all,
    which is the same disappearing act this was written to stop.
    """
    return f"({_GRABS_SQL} UNION ALL {_FAILED_SQL} UNION ALL {_OURS_SQL})", [now, now, now]


def failed_booking(airing_id):
    """One failed booking, for the panel that offers to try it again."""
    rows = db.query(f"SELECT * FROM ({_FAILED_SQL}) WHERE fail_airing_id = ?",
                    (0, 0, 0, airing_id))
    return rows[0] if rows else None


def _schedule_rows(limit=None, offset=0, start=None, end=None):
    """The schedule actually in place on the Plex server, and what failed.

    Read from Plex's own grab list, not from our intentions, because that is
    what will really record. How each one got there is added afterwards.
    """
    now = int(time.time())
    src, args = _schedule_source(now)
    where = []
    if start is not None:
        where.append("COALESCE(g.begins_at, 0) >= ?")
        args.append(start)
    if end is not None:
        where.append("COALESCE(g.begins_at, 0) < ?")
        args.append(end)
    sql = f"SELECT g.* FROM {src} g"
    if where:
        sql += " WHERE " + " AND ".join(where)
    # NEAREST TO NOW, OUTWARD. Plain ascending put August at the top of a page
    # whose newest entry was the thing you actually wanted to see, and you had
    # to scroll past a month of finished recordings to reach it.
    #
    # Not plain descending either: that reads correctly only while everything
    # is in the past. The moment a season is booked it would lead with next
    # January and bury tonight's game at the bottom.
    #
    # So the two halves are ordered separately. What is still to come comes
    # first, soonest at the top, because that is what a schedule is for. What
    # already aired follows, most recent first, because that is what history is
    # for.
    # Positional, like the WHERE clause above. SQLite refuses a statement that
    # mixes named and numbered parameters, so `now` is appended twice rather
    # than bound by name.
    sql += (" ORDER BY (COALESCE(g.begins_at, 0) < ?) ASC,"
            " CASE WHEN COALESCE(g.begins_at, 0) >= ?"
            "      THEN COALESCE(g.begins_at, 0)"
            "      ELSE -COALESCE(g.begins_at, 0) END ASC,"
            " (g.status = 'failed') DESC, g.id")
    args += [now, now]
    if limit is not None:
        sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"

    why = _why_map()
    subs = {s["key"]: s["title"] for s in db.query("SELECT key, title FROM plex_subscriptions")}
    sports_titles = {r["title"] for r in db.query(
        "SELECT DISTINCT title FROM programs WHERE teams IS NOT NULL AND teams != '[]'")}
    logos = _logo_map()

    # One query, and `rule_label` rather than the three-way `or` written out.
    # A smart pass has none of those three, so the inline version read as blank
    # here while the rules list showed the filter `rule_label` describes.
    pass_names, pass_kinds = {}, {}
    for r in db.query("SELECT id, kind, team_name, series_title, label, filter "
                      "FROM passes"):
        pass_names[r["id"]] = passes.rule_label(r)
        pass_kinds[r["id"]] = r["kind"]

    out = []
    for g in db.query(sql, tuple(args)):
        g = dict(g)
        if g["status"] == "failed":
            name = pass_names.get(g["fail_pass_id"])
            out.append({
                "id": f"fail:{g['fail_airing_id']}",
                "title": g["title"] or "", "parent": g["parent_title"] or "",
                "vcn": g["channel_vcn"] or "",
                "logo": bool(logos.get(g["channel_vcn"])),
                "b": g["begins_at"], "e": g["ends_at"], "status": "failed",
                "who": "ce",
                "kind": _PASS_ICON.get(pass_kinds.get(g["fail_pass_id"]), "series"),
                "reason": f"the {name} pass" if name else "a pass",
                "pass_id": g["fail_pass_id"], "airing_id": g["fail_airing_id"],
                "error": g["error"] or "", "attempts": g["attempts"] or 1,
                "first_at": g["first_at"], "last_at": g["last_at"],
            })
            continue
        if str(g["id"]).startswith("ce:"):
            name = pass_names.get(g["fail_pass_id"])
            airing_id = (_live_airing_id(g["fail_airing_id"], g["channel_vcn"],
                                         g["begins_at"]) if g["begins_at"] else None)
            title = g["title"] or ""
            parent = g["parent_title"] if g["parent_title"] != title else ""
            stand_in = g.get("stand_in")
            if airing_id:
                live = db.one("""SELECT p.title, p.grandparent_title, p.teams
                                   FROM airings a JOIN programs p ON p.guid = a.program_guid
                                  WHERE a.id = ?""", (airing_id,))
                if live and live["teams"] and live["teams"] != "[]":
                    title = live["title"]
                    parent = live["grandparent_title"] or parent
                    stand_in = None
            row = {
                "id": g["id"], "title": title,
                "parent": parent,
                "vcn": g["channel_vcn"] or "",
                "logo": bool(logos.get(g["channel_vcn"])),
                "b": g["begins_at"], "e": g["ends_at"], "status": g["status"],
                "who": "ce", "recorder": "couchelephant",
                "kind": _PASS_ICON.get(pass_kinds.get(g["fail_pass_id"]), "one"),
                "reason": (f"recorded by CouchElephant, for the {name} pass" if name
                           else "recorded by CouchElephant"),
                "pass_id": g["fail_pass_id"],
                "airing_id": airing_id,
                "error": g["error"] or "",
            }
            if stand_in:
                row.update(_stand_in_note(stand_in, title, ours=True))
            out.append(row)
            continue
        w = why.get((g["channel_vcn"], g["begins_at"]))
        stand_in = None
        if w:
            who, kind, reason = w["who"], w["kind"], w["reason"]
            pass_id, airing_id = w["pass_id"], w["airing_id"]
            stand_in = w.get("stand_in")
        else:
            who, pass_id, airing_id = "plex", None, None
            title = subs.get(g["subscription"] or "")
            kind = "sports" if g["title"] in sports_titles else "series"
            reason = f"a Plex rule, {title}" if title and not title.startswith("This ") \
                else "scheduled in Plex"
        # Match the grab back to a broadcast in the guide, so clicking it opens
        # the same panel the guide opens.
        if g["begins_at"]:
            airing_id = _live_airing_id(airing_id, g["channel_vcn"], g["begins_at"])
        title, parent = g["title"], g["parent_title"] or ""
        if who == "ce" and airing_id:
            # THE GUIDE AS IT STANDS, not the title Plex froze into the grab.
            # A booking made against a generic "NFL Football" slot keeps that
            # name in Plex until it is booked again, and one too close to
            # kickoff to book again keeps it for good. The guide may have
            # named the game since, and the guide's name is the true one.
            live = db.one("""SELECT p.title, p.grandparent_title, p.teams
                               FROM airings a JOIN programs p ON p.guid = a.program_guid
                              WHERE a.id = ?""", (airing_id,))
            if live and live["teams"] and live["teams"] != "[]":
                title, parent = live["title"], live["grandparent_title"] or parent
                stand_in = None
        row = {
            "id": g["id"], "title": title, "parent": parent,
            "vcn": g["channel_vcn"] or "", "logo": bool(logos.get(g["channel_vcn"])),
            "b": g["begins_at"], "e": g["ends_at"], "status": g["status"],
            "who": who, "kind": kind, "reason": reason,
            "pass_id": pass_id, "airing_id": airing_id,
        }
        if stand_in:
            row.update(_stand_in_note(stand_in, title))
        out.append(row)
    return out


def _stand_in_note(matchup: str, listed_as: str, ours: bool = False) -> dict:
    """What a stand-in row says, and the note behind its info icon.

    The matchup is the title, because that is the game being recorded. The
    guide's generic name stays on the row, because it is what Plex shows in
    its own recordings list, and a person who finds "NFL Football" there
    should be able to tell it is this game.
    """
    if ours:
        note = (
            f"The guide lists this slot as \"{listed_as}\" because the "
            f"broadcaster has not named the teams yet. The league's schedule "
            f"puts {matchup} here, so CouchElephant booked the slot. When the "
            f"guide names the game, CouchElephant moves the recording onto it.")
    else:
        note = (
            f"The guide lists this slot as \"{listed_as}\" because the "
            f"broadcaster has not named the teams yet. The league's schedule "
            f"puts {matchup} here, so CouchElephant booked the slot. Plex shows "
            f"the generic name until its guide catches up. When the guide names "
            f"the game, CouchElephant moves the recording onto it, and Plex "
            f"shows the real title.")
    return {
        "title": matchup,
        "listed_as": listed_as or "",
        "stand_in_note": note,
    }


@router.get("/api/schedule")
def api_schedule(offset: int = 0, limit: int = 40, start: int = 0, end: int = 0):
    # ONE ROW MORE THAN ASKED FOR, and its presence is the whole answer to
    # "is there another page". This used to run the entire union a second time
    # as a COUNT, which is the most expensive query in the app run twice for a
    # number nothing renders.
    #
    # The rule the count was protecting still holds and is why the extra row
    # comes from the same query rather than from a cheaper one: `more` has to
    # be decided over the same set the rows come from, failures included and
    # windowed the same way. Decided over `plex_grabs` alone it would read
    # false while failures were still unread, and the agenda would stop
    # scrolling one page short of them.
    rows = _schedule_rows(limit=limit + 1, offset=offset,
                          start=start or None, end=end or None)
    more = len(rows) > limit
    rows = rows[:limit]
    return JSONResponse({"ok": True, "rows": rows,
                         "total": offset + len(rows), "more": more})


@router.get("/api/schedule/failure")
def api_schedule_failure(airing_id: str = ""):
    """Everything known about a booking that would not go through.

    The error verbatim. Plex's own message is often the only thing that says
    what to change, and paraphrasing it here would lose the part that matters.
    """
    f = failed_booking(airing_id)
    if not f:
        return JSONResponse({"ok": False, "error": "no failure recorded for that airing"},
                            status_code=404)
    p = db.one("SELECT * FROM passes WHERE id = ?", (f["fail_pass_id"],)) \
        if f["fail_pass_id"] else None
    a = db.one("SELECT * FROM airings WHERE id = ?", (airing_id,))
    return JSONResponse({"ok": True, "failure": {
        "airing_id": airing_id,
        "title": f["title"] or "",
        "parent": f["parent_title"] or "",
        "vcn": f["channel_vcn"] or "",
        "b": f["begins_at"], "e": f["ends_at"],
        "error": f["error"] or "",
        "attempts": f["attempts"] or 1,
        "first_at": f["first_at"], "last_at": f["last_at"],
        "pass_name": passes.rule_label(p) if p else None,
        "pass_id": f["fail_pass_id"],
        # Whether a retry can even be attempted. Saying so before the button is
        # pressed beats a button that always fails the same way.
        "in_guide": bool(a),
    }})


@router.post("/api/schedule/retry")
async def api_schedule_retry(airing_id: str = Form(...)):
    """Try the booking again, now, with whatever the pass says today.

    The same path a sync would take, so a retry that works proves the sync will
    work too. A retry that fails writes another `failed` action, which keeps the
    count on the row honest rather than resetting it.
    """
    if passes.dry_run_on():
        return JSONResponse({"ok": False, "error":
                             "Preview mode is on. Turn it off in Settings to record."},
                            status_code=400)
    f = failed_booking(airing_id)
    if not f:
        return JSONResponse({"ok": False, "error": "no failure recorded for that airing"},
                            status_code=404)
    row = sync._airing_for_schedule(airing_id)
    if not row:
        return JSONResponse({"ok": False, "error":
                             "That broadcast is no longer in the guide."},
                            status_code=409)
    p = db.one("SELECT * FROM passes WHERE id = ?", (f["fail_pass_id"],)) \
        if f["fail_pass_id"] else None
    prefs = dict(db.unjs(p["prefs"], {}) or {}) if p else {}
    try:
        with plex_session(row) as plex:
            if p is not None:
                # The pass's own recorder decides, and Plex only where it can.
                await asyncio.to_thread(passes._book, plex, p, row)
            elif plex is not None:
                await asyncio.to_thread(passes._schedule, plex, row, None, "pass",
                                        None, prefs, f["fail_pass_id"])
            else:
                await asyncio.to_thread(recorder.book, row, "manual")
            if plex is not None:
                await asyncio.to_thread(sync.sync_recordings, plex)
    except Exception as e:
        # Written down, like an automatic attempt. A retry that vanished from
        # the log would make the attempt count on the row a lie, and the count
        # is what tells a blip from a wall.
        msg = f"{type(e).__name__}: {e}"
        await asyncio.to_thread(passes._log, f["fail_pass_id"], row, "failed",
                                msg, False)
        return JSONResponse({"ok": False, "error": msg}, status_code=500)
    await asyncio.to_thread(passes._log, f["fail_pass_id"], row, "scheduled",
                            "retried by hand", False)
    return JSONResponse({"ok": True, "message": "Recording scheduled."})


@router.get("/api/series")
def api_series(q: str = ""):
    """Programs in the guide that a rule could follow.

    Grouped by the show rather than the episode, because a rule follows the
    series. Only what is actually coming up, so the list cannot offer something
    the guide can no longer record.
    """
    q = (q or "").strip()
    like = f"%{smartfilter.like(q).lower()}%"
    rows = db.query(
        """SELECT COALESCE(NULLIF(p.grandparent_title,''), p.title) AS name,
                  COUNT(DISTINCT a.id) AS airings,
                  MIN(a.begins_at) AS next_at
           FROM airings a JOIN programs p ON p.guid = a.program_guid
           WHERE a.begins_at > ? AND (? = '' OR ulower(name) LIKE ? ESCAPE '\\')
             AND """ + SHOWN + """
           GROUP BY name ORDER BY airings DESC, name LIMIT 40""",
        (int(time.time()), q, like))
    return JSONResponse({"ok": True, "series": [dict(r) for r in rows]})


@router.get("/api/expectations")
def api_expectations():
    """What every pass is still waiting for, with the dates already rendered.

    Rendered on this side rather than in the browser because `precision`
    decides the format, and a client left to guess would put a time on the
    screen that nobody published.
    """
    tz = db.get_setting("timezone") or "UTC"
    # A game a stand-in booking already holds is not waiting. It is booked,
    # and the schedule shows it; listing it here too would draw it twice.
    held = {r["expectation_id"] for r in db.query(
        "SELECT expectation_id FROM our_grabs WHERE expectation_id IS NOT NULL")}
    held |= {r["expectation_id"] for r in db.query(
        "SELECT expectation_id FROM recordings "
        "WHERE kind = 'recording' AND recorded_by = 'couchelephant' "
        "AND state IN ('scheduled', 'recording') AND expectation_id IS NOT NULL")}
    return JSONResponse({"ok": True, "rows": [
        dict(e, when=expectations.render_when(e["expected_at"], e["precision"], tz))
        for e in expectations.waiting() if e["id"] not in held]})


@router.get("/api/announced")
def api_announced(q: str = ""):
    """Things outside the Plex guide that match what was typed.

    A separate request from `/api/series` on purpose. The guide search has to
    answer as fast as it does today, and a third party being slow or down must
    never make it slow or break it. The page asks for guide results first and
    for these behind them.

    Each source is tried on its own. One that fails is skipped rather than
    failing the lot: a provider being unreachable is not something the user can
    act on, and the others may still hold the answer.
    """
    q = (q or "").strip()
    if not q:
        return JSONResponse({"ok": True, "announced": []})
    tz = db.get_setting("timezone") or "UTC"
    found = []
    for call in (lambda: tvmaze.search(q),
                 lambda: tmdb.search(q, key=db.get_setting("tmdb_key") or "")):
        try:
            found.extend(call())
        except Exception:
            continue
    return JSONResponse({"ok": True, "announced": [{
        "source": a.source,
        "source_id": a.source_id,
        "title": a.title,
        "subtitle": a.subtitle,
        "network": a.network,
        "precision": a.precision,
        # Rendered here rather than in the browser, because `precision` decides
        # the format and a client that guessed would invent a time.
        "when": expectations.render_when(a.expected_at, a.precision, tz),
    } for a in found]})


@router.post("/api/announced/follow")
def api_announced_follow(source: str = Form(...), source_id: str = Form(...),
                         title: str = Form(...)):
    """Follow something the guide has not heard of yet.

    This makes an ordinary pass. It is the same object the rest of the app
    already understands, so when the guide finally carries the show nothing
    special has to happen for it to record.

    Nothing is booked here. An expectation is an intention, and only a guide
    airing carries a channel.
    """
    title = (title or "").strip()
    if not title:
        return JSONResponse({"ok": False, "error": "A title is required."},
                            status_code=400)
    # Through `_make_pass`, which its own docstring calls the only place a pass
    # is written, after three writers had already drifted apart. This was the
    # fourth: it checked for a duplicate its own way, and skipped the prefs and
    # source normalizing every other pass gets.
    pass_id, _label, _created = _make_pass("series", None, title, [], [], {}, False)
    # Series and films only. A team is never followed through here: the team
    # picker makes that pass, and `expectations.fill_team_passes` gives it its
    # games on the next sync. A branch for teams here was unreachable.
    items = [a for a in tvmaze.search(title) if a.source_id == source_id]
    if not items:
        items = [a for a in tmdb.search(
            title, key=db.get_setting("tmdb_key") or "")
            if a.source_id == source_id]
    expectations.store(pass_id, items)
    return JSONResponse({"ok": True, "pass_id": pass_id,
                         "waiting": len(expectations.waiting(pass_id))})


TEAM_PAGE = 300


@router.get("/api/teams")
def api_teams(q: str = "", league: str = "", playing: int = 0):
    """Every team you could follow: the shipped catalog and Plex's own list.

    Plex knows only the teams playing inside its guide window, about eleven
    days. That was 76 teams on a real server, so "follow the Chiefs" in June
    found nothing. The catalog in app/data/teams.json carries the rest, and
    the two are merged here.

    A team Plex has seen has an id and works at once. One that is only in the
    catalog has no id yet; following it is allowed, and the pass waits for
    the team to appear rather than pretending to run.
    """
    q = (q or "").strip()
    nq = teamcat.norm(q)

    followed_ids, followed_names = set(), set()
    for r in db.query("SELECT team_id, team_name FROM passes WHERE kind = 'team'"):
        if r["team_id"]:
            followed_ids.add(r["team_id"])
        if r["team_name"]:
            followed_names.add(teamcat.norm(r["team_name"]))

    out, seen = [], set()
    # Plex's own first: these have ids, so they can be followed today.
    for r in db.query("SELECT id, name, league, in_guide FROM teams ORDER BY name"):
        entry = teamcat.find(r["name"])
        key = teamcat.norm(r["name"])
        seen.add(key)
        out.append({
            "id": r["id"], "name": r["name"],
            "league": r["league"] or (entry["league"] if entry else ""),
            "sports": entry["sports"] if entry else [],
            "playing": bool(r["in_guide"]),
            "followed": r["id"] in followed_ids or key in followed_names,
        })
    for t in teamcat.all_teams():
        key = teamcat.norm(t["name"])
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "id": None, "name": t["name"], "league": t["league"],
            "sports": t.get("sports") or [], "playing": False,
            "followed": key in followed_names,
        })

    total = len(out)
    if league:
        out = [t for t in out if t["league"] == league]
    if playing:
        out = [t for t in out if t["playing"]]
    if q:
        # Matched on the normalized name as well as the raw one, so "st louis"
        # finds "St. Louis" and "bayern munchen" finds "Bayern Munich".
        low = q.lower()
        out = [t for t in out
               if low in t["name"].lower() or (nq and nq in teamcat.norm(t["name"]))]

    # In the guide first: those play this week, and are usually what is meant.
    out.sort(key=lambda t: (not t["playing"], t["name"]))
    return JSONResponse({
        "ok": True, "total": total, "matched": len(out),
        "leagues": teamcat.leagues(),
        "playing_now": sum(1 for t in out if t["playing"]),
        "more": max(0, len(out) - TEAM_PAGE),
        "teams": out[:TEAM_PAGE],
    })


@router.get("/api/sources")
def api_sources():
    """Networks and channels a rule can be limited to."""
    nets = {}
    chans = []
    for c in db.query("SELECT vcn, call_sign, network FROM channels WHERE "
                      + shown_ch("channels.") + " ORDER BY CAST(vcn AS REAL), vcn"):
        if c["network"]:
            nets.setdefault(c["network"], []).append(c["vcn"])
        chans.append({"vcn": c["vcn"], "call_sign": c["call_sign"] or "",
                      "network": c["network"] or ""})
    return JSONResponse({
        "ok": True,
        "networks": [{"name": n, "channels": v} for n, v in
                     sorted(nets.items(), key=lambda kv: kv[0].lower())],
        "channels": chans,
    })


@router.get("/api/rules/options")
def api_rule_options(kind: str = "team", team_id: str = "", series: str = "",
                     filter: str = "", ce_pass: int = 0, sporty: int = 0):
    """Plex's own options for a rule that follows this team, program or filter.

    A template belongs to a program, so one upcoming broadcast stands in for
    the rest.

    `ce_pass` asks for the settings a CouchElephant pass will actually use,
    which are the one-shot template's, because that is what it books for each
    airing. Without it the recurring choices are offered, which is right when
    the rule is about to become Plex's own.
    """
    if kind == "any":
        # No target yet: a filter with nothing in it, or a team that has not
        # played. Plex offers the same settings whatever the program, so
        # there is no reason to make somebody choose before they can see them.
        rows = passes.any_airing()
    elif kind == "smart":
        tree = db.unjs(filter, None)
        rows = []
        if tree:
            try:
                rows = passes.smart_airings(tree)
            except smartfilter.FilterError:
                rows = []
        # A filter matching nothing still gets the settings. They belong to
        # Plex, not to the filter.
        rows = rows or passes.any_airing()
    elif kind == "team":
        # The name goes with the id, because Plex renumbers its team ids and a
        # stale id on its own finds nothing.
        _t = db.one("SELECT name FROM teams WHERE id = ?", (_int(team_id),))
        rows = passes.candidate_airings(_int(team_id),
                                        team_name=_t["name"] if _t else None) or passes.any_airing()
    else:
        rows = passes.series_airings((series or "").strip()) or passes.any_airing()
    if not rows:
        # An empty guide. A pass can still be added and picks games up when
        # they show; there are just no Plex options to show yet.
        return JSONResponse({
            "ok": True, "templates": [], "sample": "",
            "sporty": bool(kind == "team" or sporty),
            "sports_padding": SPORTS_PADDING})
    row = rows[0]
    try:
        with plex_session(row) as plex:
            options = passes.templates(plex, row)
    except Exception as e:
        # 502, like every other route that could not reach Plex. Answering a
        # failure with 200 makes the client decide from the body alone, and it
        # is the only one here that did.
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"},
                            status_code=502)

    every = _template_payload(options, row, pin=False)
    if ce_pass:
        # The one-shot, minus what only a recurring rule can honor.
        payload = [dict(t, settings=[s2 for s2 in t["settings"]
                                     if s2["id"] not in _PASS_HIDDEN])
                   for t in every if t["one_shot"]]
        for t in payload:
            t["title"] = "Every airing this pass books"
    else:
        payload = [t for t in every if not t["one_shot"]]
    # Put the one that names what you chose first, since that is the rule the
    # user means; Plex lists them in its own order.
    if kind == "team":
        t = db.one("SELECT name FROM teams WHERE id = ?", (team_id or 0,))
        want = t["name"] if t else ""
    else:
        want = (series or "").strip()
    if want and not ce_pass:
        payload.sort(key=lambda t: 0 if want.lower() in (t["title"] or "").lower() else 1)
    # A pass that follows a team follows sport, and sport runs over.
    #
    # `sporty` is also accepted from the caller, because the panel knows it is
    # on the sports-team route before a team has been chosen. Without that the
    # answer depended on whatever airing happened to stand in, so the padding
    # was filled in on one server and not on another.
    is_sport = (kind == "team" or sporty
                or (row["section"] if "section" in row.keys() else "") == "sports")
    return JSONResponse({"ok": True, "templates": payload, "sample": row["title"],
                         "sporty": bool(is_sport),
                         "sports_padding": SPORTS_PADDING})


@router.get("/api/rules")
def api_rules():
    """Every pass, with what it follows and where it may record from."""
    out = []
    for p in db.query("SELECT * FROM passes "
                      "ORDER BY COALESCE(team_name, series_title, label)"):
        nets = db.unjs(p["networks"]) or []
        chans = db.unjs(p["channels"]) or []
        booked = db.one("SELECT COUNT(*) c FROM our_grabs WHERE pass_id = ?", (p["id"],))["c"]
        tree = db.unjs(p["filter"], None) if p["kind"] == "smart" else None
        out.append({
            "id": p["id"], "who": "ce", "kind": p["kind"],
            "icon": {"team": "sports", "smart": "smart"}.get(p["kind"], "series"),
            "title": passes.rule_label(p),
            "team_id": p["team_id"], "series": p["series_title"],
            "filter": tree,
            "networks": nets, "channels": chans,
            "prefs": db.unjs(p["prefs"], {}) or {},
            "recorder": passes.pass_recorder(p),
            "channels_per_game": passes.pass_mode(p),
            "enabled": bool(p["enabled"]),
            "booked": booked + db.one(
                "SELECT COUNT(*) c FROM recordings WHERE pass_id = ? "
                "AND kind = 'recording'", (p["id"],))["c"],
            "upcoming": passes.count_upcoming(p["id"]),
            "keep": p["keep"], "keep_n": p["keep_n"],
            "keep_next": passes.keep_next_delete(p),
            "keep_all": passes.keep_all(p),
            "waiting": p["kind"] == "team" and not p["team_id"],
            "detail": {
                "team": (("Every game, from the live broadcast"
                          + {"preferred": ", on every channel in your language",
                             "any": ", on every channel carrying it"
                             }.get(passes.pass_mode(p), ""))
                         if p["team_id"] else
                         "Waiting for this team to appear in the guide"),
                "series": "Every episode the guide carries",
                "smart": ("Anything matching " + smartfilter.describe(tree or {})),
            }.get(p["kind"], ""),
        })

    # Bookings of a pass that was deleted, one row per lost pass.
    for o in passes.orphans():
        out.append({
            "id": f"lost:{o['lost_id']}", "who": "orphan", "kind": "orphan",
            "icon": "sports" if o["sports"] else "series",
            "lost_id": o["lost_id"], "title": o["title"] + " (pass deleted)",
            "show": o["title"], "team_id": None, "series": None, "filter": None,
            "networks": [], "channels": [], "prefs": {},
            "recorder": o["recorder"], "enabled": True,
            "booked": o["upcoming"], "upcoming": o["upcoming"],
            "can_follow": o["can_follow"],
            "detail": "The pass was deleted, the recordings are still set",
        })

    # Plex's own recurring rules belong here too. A rule you just made would
    # otherwise be invisible until Plex got round to scheduling something.
    sports_titles = {r["title"] for r in db.query(
        "SELECT DISTINCT title FROM programs WHERE teams IS NOT NULL AND teams != '[]'")}
    # And by what the rule follows. A Plex team rule is titled "All Kansas City
    # Chiefs Events" and follows "NFL Football": neither is a game's title, so
    # the check above called it a series and it was listed with the programs.
    sports_shows = {r["grandparent_title"] for r in db.query(
        "SELECT DISTINCT grandparent_title FROM programs WHERE section = 'sports' "
        "AND grandparent_title IS NOT NULL")}
    for s_ in db.query("SELECT * FROM plex_subscriptions ORDER BY title"):
        cfg = db.unjs(s_["settings"], {}) or {}
        if str(cfg.get("oneShot", "")).lower() in ("1", "true", "yes"):
            continue
        booked = db.one("SELECT COUNT(*) c FROM plex_grabs WHERE subscription = ?",
                        (s_["key"],))["c"]
        bits = [s_["title"]] if s_["target"] else []
        bits.append("New only" if cfg.get("onlyNewAirings") == "1" else "New and repeats")
        if cfg.get("lineupChannel"):
            bits.append("one channel")
        out.append({
            "id": s_["key"], "who": "plex",
            "kind": "team" if str(s_["type"]) == "15" else "series",
            "icon": "sports" if (str(s_["type"]) == "15"
                                 or s_["title"] in sports_titles
                                 or s_["target"] in sports_shows
                                 or s_["title"] in sports_shows) else "series",
            "title": s_["target"] or s_["title"],
            "team_id": None, "series": None,
            "networks": [], "channels": [], "enabled": True, "booked": booked,
            "detail": ", ".join(bits),
        })
    return JSONResponse({"ok": True, "rules": out})


@router.get("/api/rules/{rule_id}/upcoming")
def api_rule_upcoming(rule_id: int):
    """What this pass will record next, and why it picked each one.

    The same reasoning the pass itself uses, run live rather than remembered,
    so the answer matches what would happen if it ran right now.
    """
    r = db.one("SELECT * FROM passes WHERE id = ?", (rule_id,))
    if not r:
        return JSONResponse({"ok": False, "error": "no such pass"}, status_code=404)
    nets, chans = passes.allowed_sources(r)
    logos = _logo_map()
    out = []
    # The very choosing the run does (`passes.game_picks`), including a game
    # already under way and what is recording of it.
    for airings, allowed, picks, per_channel in passes.game_picks(
            r, passes.preferred_language()):
        if not allowed:
            out.append({
                "title": airings[0]["title"],
                "parent": airings[0]["grandparent_title"] or "",
                "b": airings[0]["begins_at"], "vcn": "", "call_sign": "",
                "logo": False, "airing_id": None,
                "reason": "no airing is on " + " or ".join(nets + chans),
                "rejected": len(airings), "status": "skipped",
            })
            continue
        for pick, reason in picks:
            if not pick:
                continue
            if nets or chans:
                reason += ", limited to " + " or ".join(nets + chans)
            out.append({
                "title": pick["title"], "parent": pick["grandparent_title"] or "",
                "b": pick["begins_at"], "vcn": pick["channel_vcn"],
                "call_sign": pick["channel_call_sign"] or "",
                "logo": bool(logos.get(pick["channel_vcn"])),
                "airing_id": pick["id"], "reason": reason,
                "rejected": len(airings) - len(picks),
                "status": passes.already_handled(
                    passes.game_guids(airings),
                    channel=pick["channel_vcn"] if per_channel else None) or "will schedule",
            })
    out.sort(key=lambda x: x["b"] or 0)
    return JSONResponse({"ok": True, "title": passes.rule_label(r), "upcoming": out})


def _per_game(value: str, kind: str) -> tuple[str | None, str]:
    """The channels-per-game choice sent with a pass: (mode, error). Empty is
    "not sent". Only team and smart passes book games, so only they take more
    than one airing."""
    value = (value or "").strip()
    if not value:
        return None, ""
    if value not in passes.MODES:
        return None, "channels_per_game must be one, preferred or any"
    if value != "one" and kind not in ("team", "smart"):
        return None, "only a team pass or a smart pass can book more than one channel"
    return value, ""


def _tuner_total() -> int | None:
    """How many tuners the boxes have between them, or None when none is set."""
    try:
        return tuner.total() or None
    except Exception:  # noqa: BLE001
        return None


@router.post("/api/channels-preview")
async def api_channels_preview(kind: str = Form("team"), team_id: str = Form(""),
                               team: str = Form(""), filter: str = Form(""),
                               networks: str = Form(""), channels: str = Form(""),
                               channels_per_game: str = Form("preferred"),
                               rule_id: str = Form("")):
    """What a channels-per-game choice would cost in recordings and tuners,
    over the guide horizon, before it is saved.

    The same choosing the pass makes, run on the guide as it is now. Give
    `rule_id` for a pass that exists, or `kind` with `team_id`/`team` or
    `filter` for one being made.
    """
    mode, bad = _per_game(channels_per_game, kind)
    if bad or not mode:
        return JSONResponse({"ok": False, "error": bad or "pick a channels_per_game"},
                            status_code=400)
    nets = db.unjs(networks, []) or []
    chans = db.unjs(channels, []) or []
    try:
        if rule_id:
            r = db.one("SELECT * FROM passes WHERE id = ?", (rule_id,))
            if not r:
                return JSONResponse({"ok": False, "error": "no such pass"}, status_code=404)
            if not (networks or channels):
                nets, chans = passes.allowed_sources(r)
            rows = await asyncio.to_thread(passes.rule_airings, r)
        elif kind == "smart":
            tree = db.unjs(filter, None)
            if not tree:
                return JSONResponse({"ok": False, "error": "add a condition first"},
                                    status_code=400)
            rows = await asyncio.to_thread(passes.smart_airings, tree)
        else:
            t = db.one("SELECT * FROM teams WHERE id = ?", (team_id or 0,))
            name = t["name"] if t else (team or "").strip()
            rows = await asyncio.to_thread(
                passes.candidate_airings, t["id"] if t else None, team_name=name or None)
    except smartfilter.FilterError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    preferred = passes.preferred_language()
    base = passes.plan(rows, nets, chans, "one", preferred)
    more = passes.plan(rows, nets, chans, mode, preferred)
    peak = passes.peak_overlap(more)
    tuners = await asyncio.to_thread(_tuner_total)
    over = bool(tuners and peak > tuners)
    msg = ""
    if len(more) == len(base):
        msg = (f"Over the next 30 days this books {len(more)} recording"
               f"{'' if len(more) == 1 else 's'}, the same as one airing per game.")
    else:
        msg = (f"Over the next 30 days this books {len(more)} recordings instead of "
               f"{len(base)}. Up to {peak} at the same time.")
    if over:
        msg += (f" You have {tuners} tuner{'' if tuners == 1 else 's'}, so some of "
                "them will not all record at once.")
    return JSONResponse({"ok": True, "mode": mode, "days": 30,
                         "recordings": len(more), "recordings_one": len(base),
                         "peak": peak, "peak_one": passes.peak_overlap(base),
                         "tuners": tuners, "over_tuners": over, "message": msg})


@router.post("/api/rules/{rule_id}")
async def api_rule_edit(rule_id: int, networks: str = Form(""),
                        channels: str = Form(""), enabled: str = Form(""),
                        settings: str = Form(""), filter: str = Form(""),
                        name: str = Form(""), recorder: str = Form(""),
                        channels_per_game: str = Form(""),
                        keep: str = Form(""), keep_n: str = Form("")):
    """Change a pass: where it may record from, its Plex settings, who records
    it, how many channels of a game it books, or pause it. Changing the recorder moves what the pass has already
    booked too, except a recording that has started."""
    r = db.one("SELECT * FROM passes WHERE id = ?", (rule_id,))
    if not r:
        return JSONResponse({"ok": False, "error": "no such pass"}, status_code=404)
    nets = db.unjs(networks, []) or []
    chans = db.unjs(channels, []) or []
    per_game, bad = _per_game(channels_per_game, r["kind"])
    if bad:
        return JSONResponse({"ok": False, "error": bad}, status_code=400)
    # Not sent means unchanged. Deleting is for good, so a bad rule is refused.
    new_keep, new_keep_n = r["keep"], r["keep_n"]
    if keep:
        if keep not in passes.KEEP_RULES:
            return JSONResponse({"ok": False, "error": "Pick keep all, the last N, "
                                 "or delete N days after watched."}, status_code=400)
        new_keep = keep
        try:
            new_keep_n = max(1, min(3650, int(keep_n))) if keep_n else new_keep_n
        except ValueError:
            return JSONResponse({"ok": False, "error": "N must be a number."},
                                status_code=400)
        if keep != "all" and not new_keep_n:
            return JSONResponse({"ok": False, "error": "Say how many (or how many days)."},
                                status_code=400)
    # An empty settings field means "not sent", not "clear them".
    prefs = db.unjs(settings, None) if settings else None
    keep_prefs = db.js(_pass_prefs(prefs)) if prefs is not None else r["prefs"]

    tree = db.unjs(filter, None) if filter else None
    if tree is not None:
        if r["kind"] != "smart":
            return JSONResponse({"ok": False, "error":
                                 "only a smart pass has conditions"}, status_code=400)
        try:
            smartfilter.build(tree)          # refuse to store what cannot run
        except smartfilter.FilterError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    filt = db.js(tree) if tree is not None else r["filter"]
    label = (name or "").strip() or (r["label"] if "label" in r.keys() else None)
    if tree is not None and not (name or "").strip():
        label = smartfilter.describe(tree)

    # Not sent means unchanged. A settings save must not quietly resume a
    # paused pass.
    on = r["enabled"] if enabled == "" else (0 if enabled in ("0", "false") else 1)
    with db.tx() as c:
        # Not sent means unchanged, like everything else here.
        who = recorder if recorder in ("plex", "couchelephant") else r["recorder"]
        c.execute("UPDATE passes SET networks=?, channels=?, prefs=?, filter=?, "
                  "label=?, enabled=?, recorder=?, channels_per_game=?, keep=?, keep_n=? "
                  "WHERE id=?",
                  (db.js(nets), db.js(chans), keep_prefs, filt, label, on, who,
                   per_game or passes.pass_mode(r), new_keep, new_keep_n, rule_id))
    moved = 0
    if passes.pass_recorder(r) != ("couchelephant" if who == "couchelephant" else "plex"):
        # Who records changed, so what the pass already booked goes with it.
        try:
            moved, done = await asyncio.to_thread(passes.change_recorder, rule_id)
        except Exception as e:
            return JSONResponse({"ok": False, "error":
                                 "The pass is saved, and its booked recordings could not "
                                 f"be moved: {type(e).__name__}: {e}"}, status_code=502)
    else:
        done = await asyncio.to_thread(passes.run_passes)
    made = len([d for d in done if d["action"] == "scheduled"])

    # AND THE RECORDINGS ALREADY BOOKED. `run_passes` only books games nobody
    # has, which is the half a pass edit does not need: the game is booked, and
    # what changed is how. Left to the next sync, a padding change made an hour
    # before kickoff reaches Plex after the game has started, or never, because
    # by then it is too close to re-book safely. That is the exact failure
    # `app/verify.py` exists for, and the moment somebody changes a pass is the
    # moment it has to run.
    fixed = adrift = 0
    try:
        rec_out = await asyncio.to_thread(sync.check_recorder_bookings)
        fixed += rec_out["repaired"]
        if plex_set_up():
            with _plex() as plex:
                # Our copy of Plex's schedule is as old as the last sync. Refresh
                # it first, or a recording booked minutes ago reads as one Plex has
                # scheduled nothing for, and gets canceled and made again.
                await asyncio.to_thread(sync.sync_recordings, plex)
                out = await asyncio.to_thread(sync.check_bookings, plex)
            fixed += out["repaired"]
            adrift = out["drifted"]
    except Exception:
        # The settings belong to the pass and are already saved. Plex being
        # unreachable for a moment must not fail the save, and the next sync
        # carries the change to the DVR.
        pass

    where = " or ".join(nets + chans)
    return JSONResponse({"ok": True, "message":
                         (f"Saved. Only from {where}. " if where else "Saved. ")
                         + (f"{moved} booked recording(s) moved to "
                            f"{'CouchElephant' if who == 'couchelephant' else 'Plex'}. "
                            if moved else f"{made} new airing(s) scheduled.")
                         + (f" {fixed} existing recording(s) updated." if fixed else "")
                         + (f" {adrift} too close to the broadcast to change"
                            " safely, so they were left alone." if adrift else "")})


SMART_LIMIT = 40          # airings a smart filter may book without being told twice


@router.get("/api/filter/fields")
def api_filter_fields():
    """What a smart filter can ask about, and the answers worth offering.

    The panel is built from this rather than from a copy of it, so a field
    added here appears in the UI without anyone editing two places.
    """
    def distinct(sql):
        return [r[0] for r in db.query(sql) if r[0]]

    # Asked of the database rather than by parsing every program's JSON in
    # Python. `json_valid` is not decoration: `json_each` raises on a malformed
    # blob and would take the whole panel down, where `db.unjs` swallowed the
    # bad row and carried on. Skipping it keeps that behavior and costs
    # nothing measurable.
    genres = [r[0] for r in db.query(
        "SELECT DISTINCT j.value FROM programs p, json_each(p.genres) j "
        "WHERE json_valid(p.genres) AND j.value IS NOT NULL AND j.value != '' "
        "ORDER BY 1")]

    values = {
        "genres": genres,
        "ratings": distinct("SELECT DISTINCT content_rating FROM programs "
                            "WHERE content_rating IS NOT NULL AND content_rating != '' "
                            "ORDER BY content_rating"),
        "kinds": [{"value": v, "label": label} for v, label in smartfilter.KINDS],
        "weekdays": [{"value": v, "label": label} for v, label in smartfilter.WEEKDAYS],
        "channels": distinct("SELECT DISTINCT vcn FROM channels WHERE " + shown_ch("channels.")
                             + " ORDER BY CAST(vcn AS REAL)"),
        "networks": distinct("SELECT DISTINCT network FROM channels "
                             "WHERE network IS NOT NULL AND " + shown_ch("channels.")
                             + " ORDER BY network"),
    }
    fields = [{"id": fid, "label": f["label"], "kind": f["kind"],
               "values": f.get("values")}
              for fid, f in smartfilter.FIELDS.items()]
    # How much of the guide can answer this field at all. A filter on content
    # rating behaves very differently when a third of the guide has none.
    total = db.one("SELECT COUNT(*) c FROM programs")["c"] or 0
    have = db.one("SELECT COUNT(*) c FROM programs WHERE content_rating IS NOT NULL "
                  "AND content_rating != ''")["c"] or 0
    return JSONResponse({
        "ok": True, "fields": fields,
        "comparisons": {k: [{"value": c, "label": label} for c, label in v]
                        for k, v in smartfilter.COMPARISONS.items()},
        "values": values,
        "coverage": {"programs": total, "rated": have},
        "limit": SMART_LIMIT,
    })


@router.post("/api/filter/preview")
async def api_filter_preview(filter: str = Form(...), networks: str = Form(""),
                             channels: str = Form("")):
    """What this filter would record, before anybody commits to it.

    A filter is not obviously loose when you write it. "Genre is Comedy" reads
    like one thing and books hundreds, against a real DVR, on a real disk. So
    the count comes back before the Create button will do anything.
    """
    tree = db.unjs(filter, None)
    if not tree:
        return JSONResponse({"ok": False, "error": "add a condition first"},
                            status_code=400)
    nets = db.unjs(networks, []) or []
    chans = db.unjs(channels, []) or []
    try:
        rows = await asyncio.to_thread(passes.smart_airings, tree)
    except smartfilter.FilterError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    allowed = [r for r in rows if passes.in_sources(r, nets, chans)]
    games = passes.group_by_game(allowed)
    logos = _logo_map()
    sample = []
    for airings in games.values():
        pick, reason = passes.choose_airing(airings)
        if not pick:
            continue
        sample.append({
            "title": pick["title"], "parent": pick["grandparent_title"] or "",
            "b": pick["begins_at"], "vcn": pick["channel_vcn"],
            "call_sign": pick["channel_call_sign"] or "",
            "logo": bool(logos.get(pick["channel_vcn"])), "reason": reason,
        })
    sample.sort(key=lambda x: x["b"] or 0)
    count = len(sample)

    warn = ""
    if count > SMART_LIMIT:
        warn = (f"This would schedule {count} recordings in the next 30 days. "
                "That is a lot of disk and a lot of guide. Narrow it, or say "
                "you meant it.")
    elif smartfilter.is_loose(tree):
        warn = ("Nothing here narrows by what the program is, only by where "
                "or when it airs, so this will match most of the guide as it "
                "fills up.")
    elif count == 0:
        warn = "Nothing in the guide matches this yet."

    return JSONResponse({
        "ok": True, "count": count, "airings": len(allowed),
        "over": count > SMART_LIMIT, "loose": smartfilter.is_loose(tree),
        "limit": SMART_LIMIT, "warning": warn,
        "describes": smartfilter.describe(tree),
        "sample": sample[:25],
    })


def added_message(kind: str, label: str) -> str:
    """What every client says after a pass is saved and nothing is in the guide
    yet. Never names Plex: the guide may come from anywhere."""
    what = "game" if kind == "team" else "episode"
    return (f"Added. CouchElephant will record every {label} {what} as soon as "
            "it shows up in the guide.")


@router.post("/api/rules")
async def api_rule_create(kind: str = Form("team"), team_id: str = Form(""),
                          series: str = Form(""), networks: str = Form(""),
                          channels: str = Form(""), template: int = Form(0),
                          settings: str = Form(""), filter: str = Form(""),
                          name: str = Form(""), confirm: str = Form(""),
                          team: str = Form(""), recorder: str = Form(""),
                          channels_per_game: str = Form("")):
    """Create a schedule that keeps matching new airings.

    With no source limit this is something Plex can express on its own, so it
    becomes a plain Plex rule and Plex takes it from there. Name more than one
    network or channel and Plex cannot say it, so CouchElephant keeps the rule
    and books each airing itself. Choosing more than one channel per game is the
    same: Plex cannot say it, so the rule is ours.
    """
    nets = db.unjs(networks, []) or []
    chans = db.unjs(channels, []) or []
    prefs = dict(db.unjs(settings, {}) or {})
    per_game, bad = _per_game(channels_per_game, kind)
    if bad:
        return JSONResponse({"ok": False, "error": bad}, status_code=400)
    who = _who_records(recorder)
    ours = who == "couchelephant"
    if ours and recorder_off():
        return recorder_off()

    if kind == "smart":
        return await _make_smart_rule(filter, name, nets, chans, prefs, confirm, who,
                                      per_game)

    if kind == "team":
        t = db.one("SELECT * FROM teams WHERE id = ?", (team_id or 0,))
        if t:
            label, rows = t["name"], passes.candidate_airings(t["id"],
                                                              team_name=t["name"])
        else:
            # Picked from the catalog, and not yet in the guide. Plex has no
            # id for it and no rule it could hold, so CouchElephant keeps this
            # one and starts the moment the team turns up.
            wanted = (team or "").strip()
            if not wanted or not teamcat.find(wanted):
                return JSONResponse({"ok": False, "error": "pick a team"},
                                    status_code=400)
            _, label, created = await asyncio.to_thread(
                _make_pass, "team", {"id": None, "name": wanted}, None,
                nets, chans, prefs, False, None, "", who, per_game)
            if not created:
                return JSONResponse({"ok": False,
                                     "error": f"You already follow {label}."},
                                    status_code=409)
            return JSONResponse({"ok": True, "ce_rule": True, "waiting": True,
                                 "message": added_message("team", label)})
    else:
        label = (series or "").strip()
        if not label:
            return JSONResponse({"ok": False, "error": "pick a program"}, status_code=400)
        rows = passes.series_airings(label)

    # A program Plex does not guide cannot be a Plex rule.
    plex_rule = bool(rows) and passes.plex_can_record(rows[0])
    # Nothing in the guide is no reason to refuse: a pass of ours waits for it.
    if plex_rule and not (nets or chans or ours or per_game not in (None, "one")):
        return await asyncio.to_thread(_make_plex_rule, label, rows, template, prefs)

    _, label, created = await asyncio.to_thread(
        _make_pass, kind,
        dict(t) if kind == "team" else None,
        None if kind == "team" else label,
        nets, chans, prefs, False, None, "", who, per_game)
    if not created:
        return JSONResponse({"ok": False, "error": f"You already follow {label}."},
                            status_code=409)

    done = await asyncio.to_thread(passes.run_passes)
    made = len([d for d in done if d["action"] == "scheduled"])
    where = " or ".join(nets + chans)
    if not rows and not made:
        return JSONResponse({"ok": True, "ce_rule": True, "waiting": True,
                             "message": added_message(kind, label)})
    return JSONResponse({"ok": True, "ce_rule": True, "message":
                         f"CouchElephant is following {label}"
                         + (f", only from {where}" if where else "")
                         + (" and records it itself" if ours else "")
                         + f". {made} upcoming airing(s) scheduled."})


async def _make_smart_rule(filter_json, name, nets, chans, prefs, confirm, who=None,
                           per_game=None):
    """A smart filter is always CouchElephant's to run.

    Plex rules follow one program or one team. A condition tree is not
    something they can be told, so there is no Plex equivalent to hand this to
    and no decision to make about who owns it.
    """
    tree = db.unjs(filter_json, None)
    if not tree:
        return JSONResponse({"ok": False, "error": "add a condition first"},
                            status_code=400)
    try:
        rows = await asyncio.to_thread(passes.smart_airings, tree)
    except smartfilter.FilterError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    allowed = [r for r in rows if passes.in_sources(r, nets, chans)]
    count = len(passes.group_by_game(allowed))
    said_yes = str(confirm).lower() in ("1", "true", "yes")
    # A big filter is not refused, it is questioned. The user gets the number
    # and says it again, which is the difference between a guard and a wall.
    if (count > SMART_LIMIT or smartfilter.is_loose(tree)) and not said_yes:
        return JSONResponse({
            "ok": False, "needs_confirm": True, "count": count,
            "limit": SMART_LIMIT, "loose": smartfilter.is_loose(tree),
            "error": (f"This filter matches {count} programs in the next 30 days "
                      "and would book every one of them. Press Create again to "
                      "confirm that is what you want."),
        }, status_code=409)

    pass_id, label, created = await asyncio.to_thread(
        _make_pass, "smart", None, None, nets, chans, prefs, False, tree, name, who,
        per_game)
    if not created:
        return JSONResponse({"ok": False, "error":
                             f"You already have a smart pass for {label}."},
                            status_code=409)

    done = await asyncio.to_thread(passes.run_passes)
    made = len([d for d in done if d["action"] == "scheduled"])
    where = " or ".join(nets + chans)
    return JSONResponse({"ok": True, "ce_rule": True, "id": pass_id, "message":
                         f"Smart pass \u201c{label}\u201d created"
                         + (f", only from {where}" if where else "")
                         + f". {made} upcoming airing(s) scheduled."})


def _make_plex_rule(label, rows, template, prefs):
    """Hand the rule to Plex, which is all it needs when nothing narrows it.

    `template` is Plex's own index into the full template list, the `index`
    each payload entry carries. It is NOT a position in the list the panel
    showed, which is sorted to put the named team first. Indexing the sorted
    list by position once turned "follow the Chiefs" into a rule for every
    NFL game, because Plex lists the league before the team.
    """
    if not rows:
        return JSONResponse({"ok": False, "error":
                             f"Nothing from {label} is in the guide yet, so there is "
                             "nothing for Plex to make a rule from."}, status_code=400)
    row = rows[0]
    try:
        with plex_session(row) as plex:
            every = passes.templates(plex, row)
            recurring = [t for t in every if not passes.is_one_shot(t)]
            if not recurring:
                raise PlexError("Plex offered no recurring rule for this")
            chosen = every[template] if 0 <= template < len(every) else None
            if chosen is None or chosen not in recurring:
                chosen = recurring[0]
            prefs = dict(prefs)
            prefs["oneShot"] = "0"
            key = plex.create_recording(
                chosen["parameters"],
                chosen.get("targetLibrarySectionID") or 2,
                int(chosen.get("type") or 2), prefs)
            # `is False` on purpose: None means the check failed, not that the
            # rule is gone.
            if key and plex.subscription_exists(key) is False:
                raise PlexError("Plex accepted the rule and then discarded it. It "
                                "may already have one for this.")
            sync.sync_recordings(plex)
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)
    return JSONResponse({"ok": True, "ce_rule": False, "message":
                         f"Plex is now recording {chosen.get('title') or label}. "
                         "It appears in the schedule as Plex's own rule."})


@router.post("/api/plexrule/{key}/delete")
def api_plexrule_delete(key: str):
    """Remove one of Plex's own recurring rules."""
    if not plex_set_up():
        # Plex is gone, so its rule is too. Drop our copy of it.
        with db.tx() as c:
            c.execute("DELETE FROM plex_subscriptions WHERE key = ?", (key,))
        return JSONResponse({"ok": True, "message": "Removed."})
    try:
        with _plex() as plex:
            plex.delete_subscription(key)
            sync.sync_recordings(plex)
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)
    return JSONResponse({"ok": True, "message": "Removed from Plex."})


def delete_pass(pass_id: int, cancel_upcoming: bool = False):
    """Stop following. With `cancel_upcoming` the bookings it made that have
    not started go too. Without, they stay booked, as they always did.

    Answers (body, status). Plex not answering leaves the pass in place.
    """
    canceled = 0
    if cancel_upcoming:
        # Paused first, so the sync cannot book the same games again while
        # they are being canceled.
        with passes.PASS_LOCK:
            with db.tx() as c:
                was = c.execute("SELECT enabled FROM passes WHERE id = ?",
                                (pass_id,)).fetchone()
                c.execute("UPDATE passes SET enabled = 0 WHERE id = ?", (pass_id,))
        try:
            canceled = passes.cancel_upcoming(pass_id)
        except Exception as e:
            done = getattr(e, "done", 0)
            what = ("A recording could not be canceled" if getattr(e, "where", "") == "recorder"
                    else "Plex could not cancel the recordings")
            if done:
                # What went is not booked again by a pass that is still on.
                note = (f" {done} were already canceled. The pass is paused so "
                        "they are not booked again.")
            else:
                note = " The pass was kept."
                if was and was["enabled"]:
                    with db.tx() as c:
                        c.execute("UPDATE passes SET enabled = 1 WHERE id = ?", (pass_id,))
            return {"ok": False, "cancelled": done, "error": f"{what}.{note} ({e})"}, 502
    with passes.PASS_LOCK:
        with db.tx() as c:
            c.execute("DELETE FROM passes WHERE id = ?", (pass_id,))
    if cancel_upcoming:
        msg = (f"Removed. {canceled} upcoming recording(s) canceled." if canceled
               else "Removed.")
        left = passes.keyless(pass_id)
        if left:
            msg += (f" {left} booking(s) in Plex have to be removed in Plex itself; "
                    "they stay under the lost pass.")
    else:
        msg = ("No longer following. What is already set to record stays, and can "
               "be managed under its lost pass.")
    return {"ok": True, "cancelled": canceled, "message": msg}, 200


@router.post("/passes/{pass_id}/delete")
def pass_delete(pass_id: int, cancel_upcoming: str = Form("0")):
    body, code = delete_pass(pass_id, cancel_upcoming in ("1", "true", "yes"))
    return JSONResponse(body, status_code=code)


@router.post("/passes/{pass_id}/toggle")
def pass_toggle(pass_id: int):
    with db.tx() as c:
        c.execute("UPDATE passes SET enabled = 1 - enabled WHERE id = ?", (pass_id,))
    return RedirectResponse("/schedules", status_code=303)


