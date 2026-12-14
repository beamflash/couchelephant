"""Is Plex doing its own job?

CouchElephant can only choose from the airings Plex offers it. When Plex stops
refreshing its guide, nothing here breaks and nothing here complains: passes
keep running, syncs keep succeeding, and the guide quietly gets shorter every
day until the game you wanted is past the end of it. That failure is silent,
and it stays silent right up to the evening the recording does not happen.

So these checks watch Plex rather than watching ourselves, and they ask Plex
what it is *supposed* to do rather than assuming. `/butler` gives the real
interval for the guide refresh and whether it is even switched on. Comparing
that against the DVR's own `refreshedAt` is a fact, not a heuristic.

A notice is raised by a check and cleared by the same check passing. There is
no dismiss. A health warning you can click away is one you will click away.
"""
import time

from . import aiservices, db

# One code per condition. They are stable strings because they are the primary
# key of the notices table: the same problem recurring must land on the same
# row and keep its `first_seen`.
EPG_REFRESH_OFF = "epg_refresh_off"
EPG_STALE = "epg_stale"
GUIDE_SHORT = "guide_short"
PLEX_UNREACHABLE = "plex_unreachable"
TEAM_PASS_UNMATCHED = "team_pass_unmatched"
BOOKING_DRIFT = "booking_drift"
BOOKING_REPAIR_FAILED = "booking_repair_failed"
EXPECTATION_MISSED = "expectation_missed"
FOLDER_BLOCKED = "folder_blocked"
RECORDING_ART = "recording_art"
PASS_NO_MATCH = "pass_no_match_after_source_change"
PLEX_DVR_RULES = "plex_dvr_rules"
# One per guide source that is running short, keyed by the source's id.
SOURCE_SHORT = "guide_source_short"
SOURCE_SHORT_PREFIX = SOURCE_SHORT + "_"
PLEXREC_PREFIX = "plexrec_"
PLEXREC_NO_FILE = "plexrec_no_file_"
PLEXREC_FOLDER = "plexrec_folder_"
PLEXREC_NO_ROOM = "plexrec_no_room_"
PLEXREC_SHORT = "plexrec_short_"
PLEXREC_NO_FINAL = "plexrec_no_final_"
PLEXREC_UNTRUSTED = "plexrec_untrusted_"
AI_ADSKIP_AUTH_EXPIRING = "ai_adskip_auth_expiring"
AI_ADSKIP_AUTH_EXPIRED = "ai_adskip_auth_expired"
AI_ADSKIP_UPDATE = "ai_adskip_update"
AI_ADSKIP_LIMIT = "ai_adskip_limit"
AI_ADSKIP_ERROR = "ai_adskip_error"
AI_ADSKIP_PREFIXES = (
    AI_ADSKIP_AUTH_EXPIRING + "_",
    AI_ADSKIP_AUTH_EXPIRED + "_",
    AI_ADSKIP_UPDATE + "_",
    AI_ADSKIP_LIMIT + "_",
    AI_ADSKIP_ERROR + "_",
)

# A suggestion rather than a fault: something optional that would work better
# if it were set up. The ONLY severity that may ever be dismissed.
TIP = "tip"
KEYS_AVAILABLE = "keys_available"

# What each sweep is responsible for. A sweep clears the conditions it checked
# and nothing else: `record` resolving everything it was not handed would mean
# the Plex checks silently closing a finding they never looked at, once per
# sync, resetting its age every time.
PLEX_CODES = frozenset((EPG_REFRESH_OFF, EPG_STALE, GUIDE_SHORT, PLEX_UNREACHABLE))
REACH_CODES = frozenset((PLEX_UNREACHABLE,))
TEAM_CODES = frozenset((TEAM_PASS_UNMATCHED,))
BOOKING_CODES = frozenset((BOOKING_DRIFT, BOOKING_REPAIR_FAILED))
EXPECT_CODES = frozenset((EXPECTATION_MISSED,))
FOLDER_CODES = frozenset((FOLDER_BLOCKED,))
RECORDING_ART_CODES = frozenset((RECORDING_ART,))
PASS_NO_MATCH_CODES = frozenset((PASS_NO_MATCH,))
PLEX_DVR_RULE_CODES = frozenset((PLEX_DVR_RULES,))
TIP_CODES = frozenset((KEYS_AVAILABLE,))
DISMISSIBLE_CODES = frozenset((TEAM_PASS_UNMATCHED,))

# Plex's guide refresh is a daily task. Complaining the first time it slips a
# day would cry wolf over one missed window, so a notice waits for twice the
# interval, and never less than two days.
STALE_GRACE = 2

# Below this the guide is running out, whatever Plex says about refreshing. It
# is the consequence rather than the cause, and it is the one that costs you a
# recording, so it is worth its own notice.
SHORT_GUIDE_DAYS = 3

# A source reaching less than this far ahead is about to leave the guide blank.
# Deliberately tighter than SHORT_GUIDE_DAYS: it is for sources that normally
# reach days ahead, so half a day is a refresh that has plainly stopped.
SOURCE_SHORT_HOURS = 12

DAY = 86400


def _days(seconds: float) -> str:
    """A duration a person can read, rounded the way they would say it."""
    d = seconds / DAY
    if d < 1:
        return f"{round(seconds / 3600)} hours"
    return "1 day" if round(d) == 1 else f"{round(d)} days"


def epg_task(tasks: list[dict]) -> dict | None:
    """Plex's own scheduled guide refresh, if it has one."""
    for t in tasks or []:
        if t.get("name") == "RefreshEpgGuides":
            return t
    return None


def check(*, tasks: list[dict], refreshed_at: int | None,
          guide_ends_at: int | None, now: int) -> list[dict]:
    """Every check, against one snapshot of Plex. Returns the notices raised.

    Taking the snapshot as arguments rather than a Plex client keeps this
    honest: the rules are testable without a server, and the only thing the
    caller has to get right is the reading.
    """
    out = []
    task = epg_task(tasks)

    if task is not None and not task.get("enabled"):
        out.append({
            "code": EPG_REFRESH_OFF,
            "severity": "bad",
            "title": "Plex is not refreshing its TV guide",
            "detail": "Plex's own 'Refresh EPG Guides' maintenance task is "
                      "switched off, so the guide will never grow past what it "
                      "already holds.",
            "hint": "Turn it back on in Plex under Settings, Scheduled Tasks.",
        })

    # An interval of 0 or a missing task means Plex did not say, so there is no
    # schedule to hold it to and no honest way to call it late.
    interval = int(task.get("interval") or 0) if task else 0
    if refreshed_at and interval > 0:
        age = now - refreshed_at
        allowed = max(interval * STALE_GRACE, 2) * DAY
        if age > allowed:
            out.append({
                "code": EPG_STALE,
                "severity": "bad",
                "title": "Plex's TV guide has not refreshed",
                "detail": f"Plex refreshes its guide every {_days(interval * DAY)}. "
                          f"It last refreshed {_days(age)} ago. Nothing new is "
                          f"reaching the guide, so it gets shorter every day.",
                "hint": "Refresh the guide from Plex, under Live TV & DVR. If it "
                        "goes stale again, the problem is Plex's scheduler "
                        "rather than the guide.",
            })

    if guide_ends_at:
        left = guide_ends_at - now
        if left < SHORT_GUIDE_DAYS * DAY:
            out.append({
                "code": GUIDE_SHORT,
                "severity": "bad" if left < DAY else "warn",
                "title": "The guide is running out",
                "detail": f"Plex's guide reaches only {_days(max(left, 0))} ahead. "
                          f"Anything further out cannot be found, so it cannot "
                          f"be recorded.",
                "hint": "A healthy guide reaches about two weeks. Refresh it in "
                        "Plex, under Live TV & DVR.",
            })
    return out


def _reach(seconds: int) -> str:
    h = seconds // 3600
    if seconds < 3600:
        return "less than an hour"
    return "1 hour" if h == 1 else f"{h} hours"


def source_short(name: str, source_id: int, ends_at: int | None,
                 now: int) -> dict | None:
    """The notice for one guide source whose listings end within 12 hours.

    `ends_at` is the latest end among the source's shown channels, or None when
    the source holds nothing at all for them. The caller decides which sources
    are in scope; this only judges the number.
    """
    left = (ends_at or 0) - now
    if left >= SOURCE_SHORT_HOURS * 3600:
        return None
    if left <= 0:
        detail = (f"The {name} guide has run out: it has nothing listed from "
                  f"now on, so the channels it covers show no schedule.")
    else:
        detail = (f"The {name} guide reaches only {_reach(left)} ahead. When it "
                  f"runs out, its channels show no schedule and nothing on "
                  f"them can be found or recorded.")
    return {
        "code": f"{SOURCE_SHORT_PREFIX}{source_id}",
        "severity": "bad" if left <= 0 else "warn",
        "title": f"The {name} guide is running out",
        "detail": detail,
        "hint": "The service behind it has probably stopped refreshing. Press "
                "Refresh now on this source in Settings, then Sources, and "
                "check its address or login if it fails.",
    }


def unreachable(detail: str) -> list[dict]:
    """The notice for a sync that could not talk to Plex at all.

    Its own entry point because there is no snapshot to check in that case:
    the failure to read *is* the finding.
    """
    return [{
        "code": PLEX_UNREACHABLE,
        "severity": "bad",
        "title": "Plex could not be reached",
        "detail": detail,
        "hint": "Check that Plex is running and that the address and token in "
                "Settings still work.",
    }]


_AI_ADSKIP_KINDS = {
    "auth_expiring": (
        AI_ADSKIP_AUTH_EXPIRING,
        "warn",
        "{label} login is expiring soon",
        "Your {label} login expires {when}. Standard comskip continues running in the meantime.",
        "Open Settings, then AI services, and sign in again before it expires.",
    ),
    "auth_expired": (
        AI_ADSKIP_AUTH_EXPIRED,
        "bad",
        "{label} sign-in expired",
        "{label} could not sign in, so AI commercial detection is paused for this service. Standard comskip continues running in the meantime.",
        "Open Settings, then AI services, and reconnect or sign in again.",
    ),
    "update": (
        AI_ADSKIP_UPDATE,
        "warn",
        "{label} needs an update",
        "{label} needs an update before AI commercial detection can use it again. Standard comskip continues running in the meantime.",
        "Open Settings, then AI services, open the terminal to update it, then press Test.",
    ),
    "limit": (
        AI_ADSKIP_LIMIT,
        "warn",
        "{label} reached its daily token limit",
        "{label} hit its daily token limit and paused until midnight. Standard comskip continues running in the meantime.",
        "It resets automatically at midnight, or you can raise or reset today's limit in Settings, then AI services.",
    ),
    "error": (
        AI_ADSKIP_ERROR,
        "warn",
        "{label} could not run AI commercial detection",
        "{label} ran into an error during AI commercial detection. Standard comskip continues running in the meantime.",
        "Open Settings, then AI services, and press Test or check your model choice.",
    ),
}


def ai_adskip_notice(
    kind: str,
    provider_id: str,
    detail: str = "",
    expires_at: int | None = None,
    now: int | None = None,
) -> dict:
    """Build a plain-worded health notice for one assigned AI service issue."""
    spec = _AI_ADSKIP_KINDS.get(kind)
    if not spec:
        raise ValueError(f"Unknown AI notice kind: {kind!r}")
    prefix, severity, title_tpl, detail_tpl, hint = spec
    label = aiservices.PROVIDER_LABELS.get(provider_id, provider_id)
    when = "soon"
    if expires_at is not None:
        cur = int(time.time()) if now is None else int(now)
        left = max(int(expires_at) - cur, 0)
        when = f"in {_days(left) if left >= DAY else _reach(left)}"
    base = detail_tpl.format(label=label, when=when)
    extra = (detail or "").strip()
    if extra and extra.lower() not in base.lower():
        end = "" if extra.endswith((".", "!", "?")) else "."
        full_detail = f"{extra}{end} {base}"
    else:
        full_detail = base
    return {
        "code": f"{prefix}_{provider_id}",
        "severity": severity,
        "title": title_tpl.format(label=label),
        "detail": full_detail,
        "hint": hint,
    }


def assigned_ai_providers() -> set[str]:
    """Return provider IDs actively assigned to AI commercial detection."""
    if db.get_setting("adskip_ai_enabled") != "1":
        return set()
    assigned: set[str] = set()
    rec = (db.get_setting("adskip_ai_recorded_provider") or "").strip()
    if rec in aiservices.PROVIDERS:
        assigned.add(rec)
    if db.get_setting("adskip_ai_live") == "1":
        live = (db.get_setting("adskip_ai_live_provider") or "").strip()
        if live and live != "same" and live in aiservices.PROVIDERS:
            assigned.add(live)
    return assigned


def check_ai_adskip(now: int | None = None) -> list[dict]:
    """Build active AI commercial-detection notices for assigned providers only."""
    cur = int(time.time()) if now is None else int(now)
    raised: list[dict] = []
    for pid in sorted(assigned_ai_providers()):
        row = db.one("SELECT * FROM ai_providers WHERE id = ?", (pid,))
        if not row:
            raised.append(ai_adskip_notice("error", pid, now=cur))
            continue
        auth_state = (row["auth_state"] or "").strip()
        paused_reason = (row["paused_reason"] or "").strip()
        expires_at = row["auth_expires_at"]
        fails = int(row["consecutive_fails"] or 0)

        if (
            auth_state == "expired"
            or paused_reason == "auth_expired"
            or (expires_at is not None and int(expires_at) <= cur)
        ):
            raised.append(ai_adskip_notice("auth_expired", pid, now=cur))
            continue
        if auth_state == "update_needed" or paused_reason == "update_needed":
            raised.append(ai_adskip_notice("update", pid, now=cur))
            continue

        if auth_state == "expiring" or (
            expires_at is not None
            and 0 < int(expires_at) - cur <= aiservices.EXPIRY_WARN_SECONDS
        ):
            raised.append(
                ai_adskip_notice("auth_expiring", pid, expires_at=expires_at, now=cur)
            )

        limit_err = None
        try:
            aiservices.check_budget(pid)
        except aiservices.AIError as exc:
            if exc.kind == "limit":
                limit_err = str(exc)

        if limit_err:
            raised.append(ai_adskip_notice("limit", pid, detail=limit_err, now=cur))
        elif paused_reason == "config" or auth_state in ("missing", "error") or fails >= 2:
            raised.append(ai_adskip_notice("error", pid, now=cur))
    return raised


def record_ai_adskip(raised: list[dict], now: int) -> None:
    """Persist AI commercial-detection notices without touching other sweeps."""
    valid = [
        n for n in (raised or [])
        if str(n.get("code", "")).startswith(AI_ADSKIP_PREFIXES)
    ]
    where = " OR ".join("code LIKE ? ESCAPE '\\'" for _ in AI_ADSKIP_PREFIXES)
    params = tuple(p.replace("_", "\\_") + "%" for p in AI_ADSKIP_PREFIXES)
    already_open = {
        r["code"]
        for r in db.query(
            f"SELECT code FROM notices WHERE resolved_at IS NULL AND ({where})",
            params,
        )
    }
    owns = already_open | {n["code"] for n in valid}
    if not owns:
        return
    record(valid, now, owns=owns)


def refresh_ai_adskip(now: int | None = None) -> list[dict]:
    """Recompute and persist AI commercial-detection notices from current settings."""
    cur = int(time.time()) if now is None else int(now)
    raised = check_ai_adskip(cur)
    record_ai_adskip(raised, cur)
    return raised


def record(raised: list[dict], now: int, owns=None) -> None:
    """Persist one sweep's findings: raise what is failing, clear what is not.

    `owns` names the conditions this sweep actually checked. Anything in it
    that was not raised is resolved; anything outside it is left alone. Without
    that, the Plex sweep would close the team-pass finding on every sync and
    the team sweep would reopen it, and the age of the problem would reset each
    hour. Passing None means this sweep speaks for every condition.

    A notice already open keeps its `first_seen`, so its age is the age of the
    problem rather than the age of the last sync.
    """
    codes = {n["code"] for n in raised}
    with db.tx() as c:
        for n in raised:
            c.execute(
                """INSERT INTO notices (code, severity, title, detail, hint,
                                        first_seen, last_seen, resolved_at)
                   VALUES (?,?,?,?,?,?,?,NULL)
                   ON CONFLICT(code) DO UPDATE SET
                     severity=excluded.severity, title=excluded.title,
                     detail=excluded.detail, hint=excluded.hint,
                     last_seen=excluded.last_seen,
                     -- A problem that comes back after being fixed is a new
                     -- problem, so its age starts again. One that never went
                     -- away keeps the date it started.
                     first_seen=CASE WHEN notices.resolved_at IS NULL
                                     THEN notices.first_seen
                                     ELSE excluded.first_seen END,
                     resolved_at=NULL""",
                (n["code"], n["severity"], n["title"], n["detail"], n.get("hint"),
                 now, now))
        stale = (set(owns) - codes) if owns is not None else None
        if stale is not None:
            if not stale:
                return
            marks = ",".join("?" * len(stale))
            c.execute(f"UPDATE notices SET resolved_at = ? WHERE resolved_at IS NULL "
                      f"AND code IN ({marks})", (now, *sorted(stale)))
        elif codes:
            marks = ",".join("?" * len(codes))
            c.execute(f"UPDATE notices SET resolved_at = ? WHERE resolved_at IS NULL "
                      f"AND code NOT IN ({marks})", (now, *codes))
        else:
            c.execute("UPDATE notices SET resolved_at = ? WHERE resolved_at IS NULL",
                      (now,))


def keys_tip(has_tmdb: bool, has_sportsdb: bool,
             film_passes: int, team_passes: int) -> list[dict]:
    """Offer a key only where one would actually add something.

    TVmaze needs no key at all, so following a series already works for
    everyone. This is about the two optional ones, and only for somebody
    already following the kind of thing they help with. Anybody else is never
    told they exist, because a suggestion you cannot use is just noise.
    """
    wants = []
    if team_passes and not has_sportsdb:
        wants.append("TheSportsDB, for a team's published season. This works "
                     "without a key; a subscriber key at thesportsdb.com "
                     "raises the rate limit and the depth of the answer")
    if film_passes and not has_tmdb:
        wants.append("TMDB, for movies and their release dates, free at "
                     "themoviedb.org/settings/api")
    if not wants:
        return []
    return [{
        "code": KEYS_AVAILABLE,
        "severity": TIP,
        "title": "Two optional keys would fill in more of what you follow",
        "detail": ("CouchElephant already looks past the end of the Plex guide "
                   "using TVmaze, which needs no key and is always on. Also "
                   "useful here: " + "; ".join(wants) + "."),
        "hint": "Settings, then Sources. Both are free, and neither is required.",
    }]


def dismiss(code: str) -> bool:
    """Wave off a suggestion or an out-of-season team pass notice.

    Other faults stay until the condition itself clears, and this guard is the
    reason tips, dismissible warnings, and real faults can live in one panel.
    """
    row = db.one("SELECT severity, detail FROM notices WHERE code = ?", (code,))
    if not row or (row["severity"] != TIP and code not in DISMISSIBLE_CODES):
        return False
    with db.tx() as c:
        if code == TEAM_PASS_UNMATCHED:
            open_ids = db.unjs(db.get_setting("team_pass_unmatched_open"), []) or []
            if not open_ids and row["detail"]:
                # Upgraded from an older release whose open notice predates
                # `team_pass_unmatched_open`: match enabled team passes named
                # in the notice so dismissing immediately persists across syncs.
                detail = row["detail"]
                open_ids = [
                    p["id"]
                    for p in c.execute(
                        "SELECT id, team_name FROM passes WHERE kind = 'team' AND enabled = 1"
                    ).fetchall()
                    if (p["team_name"] or f"pass {p['id']}") in detail
                ]
            existing = db.unjs(db.get_setting("dismissed_unmatched_teams"), []) or []
            merged = sorted({int(x) for x in existing} | {int(x) for x in open_ids})
            c.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("dismissed_unmatched_teams", db.js(merged)),
            )
        c.execute("UPDATE notices SET dismissed_at = ? WHERE code = ?",
                  (int(time.time()), code))
    return True


def open_notices() -> list[dict]:
    """What is wrong right now, worst first. A dismissed tip is not shown.

    The badge takes its color from the first row, so a suggestion must never
    sort above a fault and hide it.
    """
    rows = db.query(
        "SELECT * FROM notices WHERE resolved_at IS NULL AND dismissed_at IS NULL "
        "ORDER BY CASE severity WHEN 'bad' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, "
        "first_seen")
    return [dict(r) for r in rows]
