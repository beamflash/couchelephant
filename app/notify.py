"""Telling somebody, outside this app, that something happened.

CouchElephant already detects the failure that matters. On 2026-08-30 it opened
an `epg_stale` notice, correctly, and nobody saw it for four days, because a
notice only exists on a page nobody had open. Detection without delivery is not
monitoring.

So this sends. Outbound only, and deliberately so: a self-hosted install sits
behind a router with no public address, so nothing here may ever need a port
forwarded or a socket held open.

  - **Discord needs no bot.** A webhook URL is the entire integration.
  - **A Discord bot**, if you already run one, posts under its own name instead
    of a webhook identity, and carries an icon. It needs the bot token and a
    channel id, and the bot must be in that channel.
  - **Telegram needs a token but no running bot.** One HTTPS POST. "Bot" is
    only what Telegram calls the token.
  - **Notifiarr** is a relay somebody may already run. It costs one more hop,
    and it buys one bot in one channel instead of a webhook per application.
    Whoever already routes Radarr, Sonarr and Plex through it wants this here
    too, rather than a fifteenth integration to set up and remember.
  - **A generic JSON webhook**, for your own script, relay, Home Assistant or
    n8n. One POST of `{"source", "severity", "title", "body", "event",
    "sent_at"}` to any http or https URL, with an optional bearer token. It
    names no channel: the receiver is handed the severity and decides for
    itself, so what you have to act on and what you can read later can land in
    two different places without this end knowing either exists.

Two kinds of thing are worth sending, and they behave differently.

A **fault** has a life. It opens, it stays open, it clears. Saying it once and
never again means a problem that started while you were away is a problem you
never hear about; saying it every sync means an hourly duplicate and a muted
channel. So: once when it opens, a reminder on a schedule while it stays open,
once when it clears.

An **activity** event is a moment. A booking was made, a recording started. It
is said exactly once, ever.

`notify_state` carries both, on one rule: **a row exists means this destination
has heard about this thing.** `last_sent_at IS NULL` is the interesting case: it
means the row was seeded when the destination was created, so the destination
knows about the thing but was never told. That is what stops a channel added
today being handed a backlog of everything already open, and it is also why such
a fault sends no recovery message either. You cannot be told a problem ended if
you were never told it started.
"""
import time
import uuid
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from . import db, expectations, health

TIMEOUT = 10.0

# Telegram has no user-supplied host: the URL is built from this and the token,
# so there is no server-side request forgery surface on that side at all.
TELEGRAM_BASE = "https://api.telegram.org"

# Notifiarr's passthrough. Also no user-supplied host: the key goes in the path
# and the Discord channel goes in the body, so there is no forgery surface here
# either.
NOTIFIARR_BASE = "https://notifiarr.com"

# Discord's own API, for the bot route. No user-supplied host here either: the
# channel id goes in the path and is checked to be digits before it is used.
DISCORD_API_BASE = "https://discord.com/api/v10"

# The card carries a logo so a shared channel is readable at a glance. Plex,
# because that is the system this app reports on.
BOT_ICON_URL = "https://cdn.jsdelivr.net/gh/selfhst/icons/png/plex.png"

# Discord's webhook URL *is* user-supplied, and the server will POST to it. Left
# unchecked that is an SSRF hole pointed at the LAN this container sits on. The
# host is pinned. `DISCORD_HOSTS` is the one the app uses and is relaxed by the
# suite to reach its local fake; `REAL_DISCORD_HOSTS` is what production means
# and is what the validation test asserts against.
REAL_DISCORD_HOSTS = frozenset({
    "discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com",
})
DISCORD_HOSTS = REAL_DISCORD_HOSTS
# The scheme is the other half of the same policy. Plain http would send the
# webhook URL, which is a bearer credential, over the wire in clear.
REAL_DISCORD_SCHEMES = frozenset({"https"})
DISCORD_SCHEMES = REAL_DISCORD_SCHEMES

# ---------- the catalog ----------

# Faults come from health.py, which already carries severity, title, detail and
# the dates. Nothing new is needed to produce them.
FAULTS = [
    (health.EPG_REFRESH_OFF, "Plex's guide refresh is switched off"),
    (health.EPG_STALE, "Plex has not refreshed its guide"),
    (health.GUIDE_SHORT, "The guide is running out"),
    (health.PLEX_UNREACHABLE, "Plex did not answer"),
    (health.TEAM_PASS_UNMATCHED, "A team you follow has no games in the guide"),
    (health.BOOKING_DRIFT, "A booking no longer matches its pass"),
    (health.BOOKING_REPAIR_FAILED, "A booking could not be repaired"),
    (health.EXPECTATION_MISSED, "The guide passed a date without the series"),
    (health.FOLDER_BLOCKED, "A Plex library folder blocks a recording"),
    (health.RECORDING_ART, "A recording could not be given its details"),
    # One catalog entry for every source: the notice code carries the source id.
    (health.SOURCE_SHORT, "A guide source is about to run out"),
    # One catalog entry per kind of AI commercial detection fault; notice codes
    # carry the AI service id.
    (health.AI_ADSKIP_AUTH_EXPIRING, "An AI service login is expiring soon"),
    (health.AI_ADSKIP_AUTH_EXPIRED, "An AI service sign-in expired"),
    (health.AI_ADSKIP_UPDATE, "An AI service needs an update"),
    (health.AI_ADSKIP_LIMIT, "An AI service reached its daily token limit"),
    (health.AI_ADSKIP_ERROR, "An AI service could not run commercial detection"),
]

# Prefix-keyed faults map one catalog entry to per-item notice codes.
PREFIX_FAULTS = (
    (health.SOURCE_SHORT, health.SOURCE_SHORT_PREFIX),
    (health.AI_ADSKIP_AUTH_EXPIRING, health.AI_ADSKIP_AUTH_EXPIRING + "_"),
    (health.AI_ADSKIP_AUTH_EXPIRED, health.AI_ADSKIP_AUTH_EXPIRED + "_"),
    (health.AI_ADSKIP_UPDATE, health.AI_ADSKIP_UPDATE + "_"),
    (health.AI_ADSKIP_LIMIT, health.AI_ADSKIP_LIMIT + "_"),
    (health.AI_ADSKIP_ERROR, health.AI_ADSKIP_ERROR + "_"),
)

# Once-only AI notices: send at most one alert when opened, never send repeat
# reminders, and clear silently without sending a second "Cleared" message.
ONCE_ONLY_FAULT_PREFIXES = health.AI_ADSKIP_PREFIXES

_AI_ADSKIP_CATALOG = (
    health.AI_ADSKIP_AUTH_EXPIRING,
    health.AI_ADSKIP_AUTH_EXPIRED,
    health.AI_ADSKIP_UPDATE,
    health.AI_ADSKIP_LIMIT,
    health.AI_ADSKIP_ERROR,
)
_AI_ADSKIP_CATALOG_SET = frozenset(_AI_ADSKIP_CATALOG)

# Faults that only a Plex house can have, so a house with no Plex is not offered them.
PLEX_FAULTS = frozenset({health.EPG_REFRESH_OFF, health.EPG_STALE,
                         health.PLEX_UNREACHABLE, health.FOLDER_BLOCKED})
# The ones a house that only sends recordings to Plex can have too.
HANDOVER_FAULTS = frozenset({health.FOLDER_BLOCKED})


def faults_for(plex: bool, connected: bool = False) -> list:
    """`plex` is a Plex house; `connected` is any Plex that takes recordings."""
    return [f for f in FAULTS if plex or f[0] not in PLEX_FAULTS
            or (connected and f[0] in HANDOVER_FAULTS)]


PASS_BOOKED = "pass_booked"
RECORDING_STARTED = "recording_started"
RECORDING_FINISHED = "recording_finished"
SYNC_FAILED = "sync_failed"

ACTIVITY = [
    (PASS_BOOKED, "A pass booked a recording"),
    (RECORDING_STARTED, "A recording started"),
    (RECORDING_FINISHED, "A recording finished"),
    (SYNC_FAILED, "A sync failed"),
]

FAULT_CODES = frozenset(c for c, _ in FAULTS)
ACTIVITY_CODES = frozenset(c for c, _ in ACTIVITY)
CATALOG = FAULTS + ACTIVITY
CATALOG_CODES = FAULT_CODES | ACTIVITY_CODES

# `keys_available` is deliberately absent. It is a `tip`, the only dismissible
# severity, and a suggestion is never worth interrupting somebody for. Asking
# for it by name does not get it: the severity is checked again at send time.

# Only `complete` was ever observed on a live server, so nothing may depend on
# knowing Plex's other status words. Anything outside this set is read as still
# going, which costs a late message at worst and never a missed one.
TERMINAL = frozenset({"complete", "completed", "error", "failed",
                      "cancelled", "canceled", "aborted"})

# A moment older than this is not news. Without it, pruning a state row would
# let its event be announced all over again, which is a loop rather than a bug
# you notice once.
ACTIVITY_WINDOW = 7 * 86400
# And state for a moment is kept four times longer than the window that could
# re-announce it, so the two can never meet.
STATE_TTL = 30 * 86400

KINDS = ("discord", "discord_bot", "telegram", "notifiarr", "webhook")

# The kinds whose `webhook` column holds a credential rather than an address.
# A Discord webhook URL is the whole authorization to post, so it is masked
# like a password. A webhook's address is a machine on your own network and
# masking it only hides where a destination points.
SECRET_WEBHOOK_KINDS = frozenset({"discord"})

SEVERITY_COLOUR = {"bad": 0xD1453B, "warn": 0xD9822B, "ok": 0x3BA55D}


def _now() -> int:
    return int(time.time())


# ---------- destinations ----------

def valid_webhook(url: str, hosts=None, schemes=None) -> bool:
    """Is this a Discord webhook, and only that?

    Refuses anything that is not https, and anything whose host is not Discord's.
    `discord.com.evil.example.com` fails because the host is compared whole and
    never with `endswith`, which is the mistake this check exists to avoid.

    Both halves are parameters so the suite can point at a local fake without
    the app carrying a branch for it. Production passes neither.
    """
    try:
        u = urlparse((url or "").strip())
    except ValueError:
        return False
    if not u.hostname:
        return False
    if u.scheme not in (schemes if schemes is not None else DISCORD_SCHEMES):
        return False
    return u.hostname.lower() in (hosts if hosts is not None else DISCORD_HOSTS)


def _mask(v) -> str:
    return "*" * 12 if v else ""


def valid_url(url: str) -> bool:
    """Is this an address this app could post to?

    Deliberately not a host allowlist. Discord and Telegram are one known
    service each, so their hosts are pinned. A webhook is a service YOU run, at
    an address only you know, usually on the same network as this container, so
    there is nothing to pin it to. What is checked is that it is an ordinary
    http or https address with a host and no credentials smuggled into it.

    Plain http is allowed on purpose. A receiver on a home network commonly has no
    certificate, and refusing http would push people to put the token in a
    query string somewhere worse.
    """
    try:
        u = urlparse((url or "").strip())
    except ValueError:
        return False
    if u.scheme not in ("http", "https"):
        return False
    if not u.hostname:
        return False
    return not (u.username or u.password)


def destinations() -> list[dict]:
    """Every destination, safe to render. Secrets are masked here rather than in
    the template, so a new template cannot leak one by forgetting to."""
    out = []
    for r in db.query("SELECT * FROM destinations ORDER BY id"):
        d = dict(r)
        if d.get("kind") in SECRET_WEBHOOK_KINDS:
            d["webhook"] = _mask(d.get("webhook"))
        d["token"] = _mask(d.get("token"))
        d["event_list"] = split_events(d.get("events"))
        d["event_count"] = len(d["event_list"])
        out.append(d)
    return out


def get_destination(dest_id: int) -> dict | None:
    """One destination, secrets included. Internal use only: this must never be
    handed to a template. `destinations()` is the one that is safe to render."""
    r = db.one("SELECT * FROM destinations WHERE id = ?", (dest_id,))
    return dict(r) if r else None


def split_events(events) -> list[str]:
    """The stored comma-separated codes, as a list. Public because the settings
    route needs it to round-trip a destination it is only half-editing."""
    return [e for e in (events or "").split(",") if e]


def _hears_every_other_fault(have: set, code: str, newer: set) -> bool:
    """Whether a destination heard every fault it was offered, apart from
    `code` and faults newer than it. A house with no Plex is never offered the
    Plex faults, so a list with none of them still counts as every fault; one
    with some but not all of them chose a narrower list."""
    if not ({c for c, _ in FAULTS} - {code} - newer - PLEX_FAULTS) <= have:
        return False
    plex = PLEX_FAULTS - {code}
    if plex <= have:
        return True
    return not (have & PLEX_FAULTS) and code not in PLEX_FAULTS


def _add_event_once(flag: str, code: str, newer: set) -> None:
    if db.get_setting(flag):
        return
    for d in db.query("SELECT id, events FROM destinations"):
        have = set(split_events(d["events"]))
        if code not in have and _hears_every_other_fault(have, code, newer):
            with db.tx() as c:
                c.execute("UPDATE destinations SET events = ? WHERE id = ?",
                          (",".join(split_events(d["events"]) + [code]), d["id"]))
    db.set_setting(flag, "1")


def add_art_event() -> None:
    """Once, the same way for the recording-details fault: a destination that
    heard every other fault hears this one too."""
    _add_event_once("mig_art_event", health.RECORDING_ART,
                    {health.SOURCE_SHORT, *_AI_ADSKIP_CATALOG_SET})


def add_source_short_event() -> None:
    """Once: a destination set to hear every other fault also hears a guide
    source running out. One that left a fault unticked chose a narrower list."""
    _add_event_once("mig_source_short_event", health.SOURCE_SHORT,
                    set(_AI_ADSKIP_CATALOG_SET))


def add_folder_event() -> None:
    """Once: a destination that was set to hear every fault is set to hear the
    folder one too. Destinations store their events as a list, so a fault
    added later reaches none of them on its own. One that left any fault
    unticked chose a narrower list and is left as it is."""
    _add_event_once("mig_folder_event", health.FOLDER_BLOCKED,
                    {health.RECORDING_ART, health.SOURCE_SHORT, *_AI_ADSKIP_CATALOG_SET})


def add_ai_adskip_events() -> None:
    """Once: destinations hearing every other fault also hear AI commercial-detection faults."""
    if db.get_setting("mig_ai_adskip_events"):
        return
    for d in db.query("SELECT id, events FROM destinations"):
        current = split_events(d["events"])
        have = set(current)
        missing = [c for c in _AI_ADSKIP_CATALOG if c not in have]
        if not missing:
            continue
        if not (have & _AI_ADSKIP_CATALOG_SET):
            qualifies = _hears_every_other_fault(have, "", _AI_ADSKIP_CATALOG_SET)
        elif _AI_ADSKIP_CATALOG_SET - {health.AI_ADSKIP_UPDATE} <= have:
            qualifies = _hears_every_other_fault(have, health.AI_ADSKIP_UPDATE, set())
        else:
            qualifies = False
        if qualifies:
            with db.tx() as c:
                c.execute(
                    "UPDATE destinations SET events = ? WHERE id = ?",
                    (",".join(current + missing), d["id"]),
                )
    db.set_setting("mig_ai_adskip_events", "1")


def save_destination(*, name, kind, events, remind_hours=24, webhook=None,
                     token=None, chat_id=None, dest_id=None, hosts=None,
                     schemes=None) -> int:
    """Create or update one destination. Returns its id.

    A brand new destination is seeded with everything that is already true, so
    it starts from now rather than being handed a backlog. See `_seed`.
    """
    kind = (kind or "").strip().lower()
    if kind not in KINDS:
        raise ValueError(f"unknown destination kind: {kind!r}")
    name = (name or "").strip() or kind.title()
    codes = [e for e in events if e in CATALOG_CODES]
    if kind == "discord":
        if webhook and not valid_webhook(webhook, hosts=hosts, schemes=schemes):
            raise ValueError("That is not a Discord webhook URL.")
    if kind == "webhook":
        if not valid_url(webhook):
            raise ValueError("That is not a web address. It should look like "
                             "http://192.168.1.10:8791/notify.")
    now = _now()
    with db.tx() as c:
        if dest_id:
            # An empty secret means "leave the one you have". The UI sends dots
            # rather than the real value, and a save must not wipe it.
            sets, params = ["name=?", "kind=?", "events=?", "remind_hours=?",
                            "updated_at=?"], [name, kind, ",".join(codes),
                                              int(remind_hours or 0), now]
            for col, val in (("webhook", webhook), ("token", token),
                             ("chat_id", chat_id)):
                if val:
                    sets.append(f"{col}=?")
                    params.append(val)
            c.execute(f"UPDATE destinations SET {','.join(sets)} WHERE id = ?",
                      (*params, dest_id))
            return dest_id
        cur = c.execute(
            "INSERT INTO destinations (uid, name, kind, webhook, token, chat_id, "
            "events, remind_hours, enabled, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,1,?,?)",
            (uuid.uuid4().hex, name, kind, webhook, token, chat_id,
             ",".join(codes), int(remind_hours or 0), now, now))
        dest_id = cur.lastrowid
    _seed(dest_id, now)
    return dest_id


def delete_destination(dest_id: int) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM notify_state WHERE destination_id = ?", (dest_id,))
        c.execute("DELETE FROM destinations WHERE id = ?", (dest_id,))


def set_enabled(dest_id: int, on: bool) -> None:
    with db.tx() as c:
        c.execute("UPDATE destinations SET enabled = ?, updated_at = ? WHERE id = ?",
                  (1 if on else 0, _now(), dest_id))


def _seed(dest_id: int, now: int) -> None:
    """Record everything already true, without announcing any of it.

    `last_sent_at` stays NULL, which is what marks these as known-but-untold. A
    fault seeded this way sends no recovery either, because a channel cannot be
    told a problem ended when it was never told the problem started.
    """
    # A folder risk that has not turned red is not yet something to have told,
    # so it is not recorded as known: the day it turns red, a new channel
    # hears it.
    rows = [(r["code"], r["code"]) for r in
            db.query("SELECT code FROM notices WHERE resolved_at IS NULL "
                     "AND NOT (code = ? AND severity = 'warn')",
                     (health.FOLDER_BLOCKED,))]
    rows += [(PASS_BOOKED, r["airing_id"]) for r in
             db.query("SELECT airing_id FROM our_grabs")]
    rows += [(RECORDING_STARTED, r["id"]) for r in
             db.query("SELECT id FROM plex_grabs WHERE begins_at <= ?", (now,))]
    rows += [(SYNC_FAILED, str(r["id"])) for r in
             db.query("SELECT id FROM sync_log WHERE ok = 0")]
    if not rows:
        return
    with db.tx() as c:
        c.executemany(
            "INSERT OR IGNORE INTO notify_state (destination_id, event, key, "
            "opened_at, last_sent_at) VALUES (?,?,?,?,NULL)",
            [(dest_id, ev, key, now) for ev, key in rows])


# ---------- transports ----------

class SendError(RuntimeError):
    pass


def _send_discord(dest, title, detail, severity) -> None:
    """An embed, colored by severity. Discord answers 204 with no body."""
    payload = {"embeds": [{
        "title": title[:256],
        "description": (detail or "")[:4000],
        "color": SEVERITY_COLOUR.get(severity, SEVERITY_COLOUR["warn"]),
    }]}
    with httpx.Client(timeout=TIMEOUT) as http:
        r = http.post(dest["webhook"], json=payload)
    if r.status_code >= 400:
        raise SendError(f"Discord answered {r.status_code}")


def _send_discord_bot(dest, title, detail, severity) -> None:
    """Post into a channel as a bot, rather than as a webhook identity.

    The one real difference from the webhook route: Discord answers a message
    create with 200 and a JSON body, not 204 and nothing. Both are success, so
    neither status may be treated as the only one that counts.
    """
    payload = {"embeds": [{
        "title": title[:256],
        "description": (detail or "")[:4000],
        "color": SEVERITY_COLOUR.get(severity, SEVERITY_COLOUR["warn"]),
        "author": {"name": "CouchElephant", "icon_url": BOT_ICON_URL},
    }]}
    url = f"{DISCORD_API_BASE.rstrip('/')}/channels/{dest['chat_id']}/messages"
    with httpx.Client(timeout=TIMEOUT) as http:
        r = http.post(url, json=payload,
                      headers={"Authorization": f"Bot {dest['token']}"})
    if r.status_code >= 400:
        # The reason is in the body. Discord's status line says "Forbidden" for
        # a bot that is simply not in the channel, which sends you looking at
        # the token instead of the invite.
        reason = ""
        try:
            reason = (r.json() or {}).get("message") or ""
        except Exception:
            reason = (r.text or "")[:120]
        raise SendError(f"Discord answered {r.status_code}"
                        + (f": {reason}" if reason else ""))


def _send_telegram(dest, title, detail, severity) -> None:
    """Plain text. Telegram answers 200 with `ok: false` for a refusal, so the
    status code alone never proves a message was delivered."""
    mark = {"bad": "[BAD]", "warn": "[WARN]"}.get(severity, "[OK]")
    text = f"{mark} {title}"
    if detail:
        text += f"\n{detail}"
    url = f"{TELEGRAM_BASE.rstrip('/')}/bot{dest['token']}/sendMessage"
    with httpx.Client(timeout=TIMEOUT) as http:
        r = http.post(url, json={"chat_id": dest.get("chat_id"),
                                 "text": text[:4000],
                                 "disable_web_page_preview": True})
    if r.status_code >= 400:
        raise SendError(f"Telegram answered {r.status_code}")
    body = r.json() if r.content else {}
    if not body.get("ok"):
        raise SendError(f"Telegram refused it: {body.get('description') or 'no reason given'}")


def _send_notifiarr(dest, title, detail, severity) -> None:
    """Passthrough to notifiarr.com, which posts it into the Discord channel.

    The reply is text rather than JSON on some paths, so success is judged on
    the status code and on the body not announcing an error, rather than on a
    field that is not always there.
    """
    payload = {
        "notification": {"update": False, "name": "CouchElephant"},
        "discord": {
            "ids": {"channel": int(dest["chat_id"])},
            "color": f"{SEVERITY_COLOUR.get(severity, SEVERITY_COLOUR['warn']):06X}",
            "text": {"title": title[:256], "description": (detail or "")[:4000]},
        },
    }
    url = f"{NOTIFIARR_BASE.rstrip('/')}/api/v1/notification/passthrough/{dest['token']}"
    with httpx.Client(timeout=TIMEOUT) as http:
        r = http.post(url, json=payload,
                      headers={"Content-Type": "application/json",
                               "Accept": "text/plain"})
    if r.status_code >= 400:
        raise SendError(f"Notifiarr answered {r.status_code}")
    body = (r.text or "").strip()
    if body.lower().startswith("error") or '"result":"error"' in body.replace(" ", ""):
        raise SendError(f"Notifiarr refused it: {body[:200]}")


def _send_webhook(dest, title, detail, severity) -> None:
    """POST one JSON message to a URL somebody chose.

    The severity goes out unchanged ("ok", "warn" or "bad") and nothing names a
    channel, so the receiver decides where it lands. The token, when there is
    one, goes in a bearer header and nowhere else.

    A 2xx is success unless the body is JSON with `ok: false`. Queued is not
    delivered, but a receiver that says no in the body is believed over its
    status line, because recording a non-delivery as sent loses the alert.
    """
    payload = {
        "source": "couchelephant",
        "severity": severity or "ok",
        "title": title[:256],
        "body": (detail or "")[:4000],
        "event": dest.get("event"),
        "sent_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    headers = {}
    if dest.get("token"):
        headers["Authorization"] = f"Bearer {dest['token']}"
    with httpx.Client(timeout=TIMEOUT) as http:
        r = http.post(dest["webhook"].strip(), json=payload, headers=headers)
    if r.status_code >= 400:
        raise SendError(f"The webhook answered HTTP {r.status_code}")
    try:
        body = r.json() if r.content else {}
    except ValueError:
        body = {}
    if isinstance(body, dict) and body.get("ok") is False:
        raise SendError("The webhook refused it: "
                        f"{body.get('error') or 'no reason given'}")


SENDERS = {
    "discord": lambda *a: _send_discord(*a),
    "discord_bot": lambda *a: _send_discord_bot(*a),
    "telegram": lambda *a: _send_telegram(*a),
    "notifiarr": lambda *a: _send_notifiarr(*a),
    "webhook": lambda *a: _send_webhook(*a),
}


# What each kind needs before it can send anything, and the sentence to say
# when it does not have it.
#
# ONE LIST, because there were two. `_deliver` and `test` each carried their
# own chain of preconditions, worded differently, and the useful sentence was
# on the wrong one: `test` told you to turn on Developer Mode and copy the
# channel id, while `_deliver` said "the bot token or the channel is missing".
# `_deliver` is the path that runs hourly, and its message is what lands in
# `last_error` and is rendered on the settings page, so the sentence a person
# reads when something is actually broken was the worse of the two.
#
# The chains had also drifted apart: `test` reached Telegram through a bare
# `else`, so an unknown kind was sent to Telegram there and refused here.
def _numeric_channel(dest):
    return str(dest.get("chat_id") or "").strip().isdigit()


_CHANNEL_HELP = ("No Discord channel id is set. Turn on Developer Mode in "
                 "Discord, right-click the channel, Copy Channel ID.")

NEEDS = {
    "discord": [(lambda d: d.get("webhook"), "No webhook URL is set.")],
    "discord_bot": [
        (lambda d: d.get("token"), "No Discord bot token is set."),
        (_numeric_channel, _CHANNEL_HELP),
    ],
    "telegram": [
        (lambda d: d.get("token"), "No Telegram bot token is set."),
        (lambda d: d.get("chat_id"),
         "No chat is set. Message the bot, then press Find chat."),
    ],
    "notifiarr": [
        (lambda d: d.get("token"), "No Notifiarr API key is set."),
        (_numeric_channel, _CHANNEL_HELP),
    ],
    "webhook": [(lambda d: d.get("webhook"), "No webhook URL is set.")],
}


def not_ready(dest) -> str | None:
    """Why this destination cannot send, or None when it can."""
    if dest["kind"] not in SENDERS:
        return f"Unknown kind {dest['kind']!r}"
    for ok, why in NEEDS[dest["kind"]]:
        if not ok(dest):
            return why
    return None


def _deliver(dest, title, detail, severity, event=None) -> bool:
    """One message, one destination. Never raises.

    A notification that cannot be delivered must not break a sync, and it must
    not be recorded as delivered either: a failure returns False, no state row
    is written, and the next sync tries again. One blip must not lose the alert.
    """
    try:
        missing = not_ready(dest)
        if missing:
            raise SendError(missing)
        # The event rides on the dest, so no sender's signature changes.
        SENDERS[dest["kind"]]({**dest, "event": event}, title, detail, severity)
    except Exception as e:
        _mark(dest["id"], ok=False, error=f"{type(e).__name__}: {e}"
              if not isinstance(e, SendError) else str(e))
        return False
    _mark(dest["id"], ok=True, error=None)
    return True


def _mark(dest_id, *, ok, error) -> None:
    with db.tx() as c:
        if ok:
            c.execute("UPDATE destinations SET last_ok_at = ?, last_error = NULL "
                      "WHERE id = ?", (_now(), dest_id))
        else:
            c.execute("UPDATE destinations SET last_error = ? WHERE id = ?",
                      (error, dest_id))


def test(dest_id: int) -> str:
    """The Send a test message button. Returns a verdict the UI shows as-is."""
    dest = get_destination(dest_id)
    if not dest:
        return "That destination no longer exists."
    missing = not_ready(dest)
    if missing:
        return missing
    try:
        # Sent at `ok`. A receiver may route on severity, and testing a
        # destination is not an emergency.
        SENDERS[dest["kind"]]({**dest, "event": "test"}, "CouchElephant test",
                              "If you can read this, alerts will reach here.", "ok")
    except Exception as e:
        _mark(dest_id, ok=False, error=str(e))
        return f"Failed: {e}"
    _mark(dest_id, ok=True, error=None)
    return f"OK, sent to {dest['name']}."


def find_chat_id(token: str) -> str | None:
    """Read the chat id off the first update, so nobody hunts for a number.

    Returns None when the bot has never been messaged, which is the normal
    first answer and not an error.
    """
    url = f"{TELEGRAM_BASE.rstrip('/')}/bot{token}/getUpdates"
    try:
        with httpx.Client(timeout=TIMEOUT) as http:
            r = http.post(url, json={"limit": 10})
        body = r.json() if r.content else {}
    except Exception:
        return None
    if not body.get("ok"):
        return None
    for u in body.get("result") or []:
        msg = u.get("message") or u.get("channel_post") or {}
        cid = (msg.get("chat") or {}).get("id")
        if cid is not None:
            return str(cid)
    return None


# ---------- state ----------

def _state(dest_id, event, key):
    return db.one("SELECT * FROM notify_state WHERE destination_id = ? AND "
                  "event = ? AND key = ?", (dest_id, event, key))


def _record(dest_id, event, key, now, opened_at=None) -> None:
    with db.tx() as c:
        c.execute(
            "INSERT INTO notify_state (destination_id, event, key, opened_at, "
            "last_sent_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(destination_id, event, key) DO UPDATE SET "
            "last_sent_at = excluded.last_sent_at",
            (dest_id, event, key, opened_at or now, now))


def _forget(dest_id, event, key) -> None:
    with db.tx() as c:
        c.execute("DELETE FROM notify_state WHERE destination_id = ? AND "
                  "event = ? AND key = ?", (dest_id, event, key))


def _prune(now: int) -> None:
    """Drop state for moments long past. Faults keep theirs for as long as they
    are open, however long that is."""
    marks = ",".join("?" * len(ACTIVITY_CODES))
    with db.tx() as c:
        c.execute(
            f"DELETE FROM notify_state WHERE event IN ({marks}) AND "
            f"COALESCE(last_sent_at, opened_at) < ?",
            (*sorted(ACTIVITY_CODES), now - STATE_TTL))


# ---------- dispatch ----------

def dispatch(now: int | None = None) -> int:
    """Send whatever each destination has not been told. Returns messages sent.

    Called at the end of `full_sync`, after the sync_log row is written, so a
    failed sync can see its own row.
    """
    now = now or _now()
    sent = 0
    rows = db.query("SELECT * FROM destinations WHERE enabled = 1")
    if rows:
        for r in rows:
            dest = dict(r)
            wanted = set(split_events(dest.get("events"))) & CATALOG_CODES
            if not wanted:
                continue
            sent += _faults(dest, wanted, now)
            sent += _activity(dest, wanted, now)
    _prune(now)
    return sent


def _like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _faults(dest, wanted, now) -> int:
    sent = 0
    codes = wanted & FAULT_CODES
    if not codes:
        return 0
    marks = ",".join("?" * len(codes))
    # Prefix-keyed notices carry an item id (source or AI service) after their
    # prefix, so one catalog entry matches every item under that prefix.
    clauses = [f"code IN ({marks})"]
    params: list = [*sorted(codes)]
    for catalog_code, prefix in PREFIX_FAULTS:
        if catalog_code in codes:
            clauses.append("code LIKE ? ESCAPE '\\'")
            params.append(_like_prefix(prefix))
    where = " OR ".join(clauses)
    for n in db.query(f"SELECT * FROM notices WHERE {where}", tuple(params)):
        # Checked again here and not only at the catalog: a severity can change
        # under a code, and a tip must never send whatever it is asked.
        if n["severity"] == health.TIP:
            continue
        once_only = n["code"].startswith(ONCE_ONLY_FAULT_PREFIXES)
        st = _state(dest["id"], n["code"], n["code"])
        if n["code"] == health.FOLDER_BLOCKED and n["resolved_at"] is None:
            # A folder that is only a risk, days ahead, stays in the notices.
            # The push waits until a recording is stuck behind it. Dropping
            # back to a risk forgets what was sent, so the next time it turns
            # red it is news again; so does one that was fixed and broke anew.
            if n["severity"] == "warn" or (
                    st is not None and (st["opened_at"] or 0) < n["first_seen"]):
                if st is not None:
                    _forget(dest["id"], n["code"], n["code"])
                    st = None
                if n["severity"] == "warn":
                    continue
        if n["resolved_at"] is None:
            if st is None:
                if _deliver(dest, n["title"], n["detail"], n["severity"],
                            n["code"]):
                    _record(dest["id"], n["code"], n["code"], now,
                            opened_at=n["first_seen"])
                    sent += 1
            elif st["last_sent_at"] is not None and not once_only:
                every = int(dest.get("remind_hours") or 0) * 3600
                if every and now - st["last_sent_at"] >= every:
                    age = health._days(now - (st["opened_at"] or now))
                    if _deliver(dest, f"Still open: {n['title']}",
                                f"Open for {age}.\n{n['detail'] or ''}".strip(),
                                n["severity"], n["code"]):
                        _record(dest["id"], n["code"], n["code"], now,
                                opened_at=st["opened_at"])
                        sent += 1
        elif st is not None:
            if st["last_sent_at"] is not None and not once_only:
                age = health._days((n["resolved_at"] or now) - (st["opened_at"] or now))
                if not _deliver(dest, f"Cleared: {n['title']}",
                                f"Was open for {age}.", "ok", n["code"]):
                    continue
                sent += 1
            _forget(dest["id"], n["code"], n["code"])
    return sent


def _activity(dest, wanted, now) -> int:
    sent = 0
    fresh = now - ACTIVITY_WINDOW

    if PASS_BOOKED in wanted:
        for g in db.query("SELECT * FROM our_grabs WHERE created_at >= ?", (fresh,)):
            if _state(dest["id"], PASS_BOOKED, g["airing_id"]):
                continue
            when = _clock(g["begins_at"])
            if _deliver(dest, "A pass booked a recording",
                        f"{g['title']} on {g['channel_vcn']}{when}", "ok",
                        PASS_BOOKED):
                _record(dest["id"], PASS_BOOKED, g["airing_id"], now)
                sent += 1

    if RECORDING_STARTED in wanted:
        for g in db.query("SELECT * FROM plex_grabs WHERE begins_at <= ? AND "
                          "begins_at >= ?", (now, fresh)):
            if _state(dest["id"], RECORDING_STARTED, g["id"]):
                continue
            if _deliver(dest, "Recording started",
                        f"{g['title']} on {g['channel_vcn']}", "ok",
                        RECORDING_STARTED):
                _record(dest["id"], RECORDING_STARTED, g["id"], now)
                sent += 1

    if RECORDING_FINISHED in wanted:
        # Only something we said had started can finish. The started row stays
        # after this fires, so the same grab is not announced as starting all
        # over again; a separate finished row is what stops a second finish.
        for st in db.query("SELECT * FROM notify_state WHERE destination_id = ? "
                           "AND event = ? AND last_sent_at IS NOT NULL",
                           (dest["id"], RECORDING_STARTED)):
            key = st["key"]
            if _state(dest["id"], RECORDING_FINISHED, key):
                continue
            g = db.one("SELECT * FROM plex_grabs WHERE id = ?", (key,))
            # Gone from Plex's schedule, or reached a status that means done.
            done = g is None or (g["status"] or "").lower() in TERMINAL
            if not done:
                continue
            title = g["title"] if g else key
            if _deliver(dest, "Recording finished", str(title), "ok", RECORDING_FINISHED):
                _record(dest["id"], RECORDING_FINISHED, key, now)
                sent += 1

    if SYNC_FAILED in wanted:
        for s in db.query("SELECT * FROM sync_log WHERE ok = 0 AND ended_at >= ?",
                          (fresh,)):
            key = str(s["id"])
            if _state(dest["id"], SYNC_FAILED, key):
                continue
            if _deliver(dest, "A sync failed", s["detail"] or "No detail.", "bad",
                        SYNC_FAILED):
                _record(dest["id"], SYNC_FAILED, key, now)
                sent += 1

    return sent


def _clock(ts) -> str:
    """A broadcast time, in the zone the app is set to.

    Not the container's clock. This is the one time the product quotes outside
    its own pages, and it was the one time that ignored the setting, so a
    server whose container runs in UTC announced every booking an hour or six
    away from what the schedule showed.
    """
    if not ts:
        return ""
    return " at " + expectations.render_when(int(ts), "time",
                                             db.get_setting("timezone"))
