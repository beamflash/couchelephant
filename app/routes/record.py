"""Recording one broadcast, and the pieces a pass shares with it:
Plex's templates, their settings, and making a pass."""
import asyncio
import datetime
import time
import urllib.parse
import uuid

from fastapi import APIRouter, Form
from fastapi.responses import JSONResponse

from .. import db, folders, passes, recorder, smartfilter, sync, tuner
from ..guides import HIDDEN_OFF, SHOWN, plex_guided, plex_set_up, shown_ch
from ..plex import PlexError
from ._shared import plex_session, tz

router = APIRouter()


# Settings Plex exposes but does not label. It hides them in its own UI, and
# they are plumbing rather than choices: oneShot is what makes a recording a
# single event at all.
_HIDDEN_SETTINGS = {"oneShot", "remoteMedia", "comskipEnabled"}


def _enum(raw):
    """Plex packs a setting's choices as `value:Label|value:Label`.

    Labels are URL encoded inside that string, so `07%3A00 PM` has to be
    decoded or every time option reads as gibberish.
    """
    out = []
    for part in (raw or "").split("|"):
        if not part:
            continue
        value, _, label = part.partition(":")
        out.append({"value": value, "label": urllib.parse.unquote(label) or "Any"})
    return out


# The two padding fields go last, and in that order. Plex lists them in the
# middle, between "allow partial airings" and commercial detection, which
# splits the pair that people actually reach for. Everything else keeps Plex's
# own order.
_LAST_SETTINGS = ("startOffsetMinutes", "endOffsetMinutes")


def _ordered(settings):
    rest = [s for s in settings if s["id"] not in _LAST_SETTINGS]
    tail = [s for k in _LAST_SETTINGS for s in settings if s["id"] == k]
    return rest + tail


# A pass always pins each booking to the airing it chose, so these three are
# not its to carry. Storing them is noise at best, and a reader could believe
# a pass had been limited to one channel when it had not.
_PASS_PREF_BLOCKED = frozenset(("oneShot", "lineupChannel", "startTimeslot"))

# What a CouchElephant pass books, every time, is a pinned one-shot. So the
# settings it should be offered are the one-shot template's. The recurring
# template carries three more that mean nothing to a one-shot booking: whether
# to take repeats, and two policies about deleting episodes it has kept.
# One list, in db, because the same names decide what a pass may store, what
# the panel offers, and what an existing pass gets cleaned of on startup.
_RECURRING_ONLY = frozenset(db.RECURRING_ONLY_PREFS)

# CouchElephant sets these itself, per airing. Offering them on a pass would be
# a control that does nothing: `_pass_prefs` drops them on the way in, because
# the pin is the mechanism the whole app exists for.
_PASS_HIDDEN = _RECURRING_ONLY | _PASS_PREF_BLOCKED

# Sport overruns. It is the normal case, not the exception, and a pass with no
# padding clips the end of every game. Offered as a filled-in default on a new
# sports pass, on screen, before anything is created.
SPORTS_PADDING = {"startOffsetMinutes": "1", "endOffsetMinutes": "30"}

# Plex sends the padding fields as a plain integer with no list of allowed
# values, so any number works and there is no ceiling to respect. These are
# suggestions, not limits: the field still takes anything typed into it. A
# game running two hours long is why 120 is on the list.
_PRESETS = {
    "startOffsetMinutes": [0, 1, 2, 5, 10, 15, 30],
    "endOffsetMinutes": [0, 5, 15, 30, 45, 60, 90, 120, 180],
}


# What a setting means, in the words the panel shows. Plex sends ids and raw
# values; these turn them into a sentence a person can check against what they
# asked for.
#
# The three pinning settings are absent on purpose: the channel and the start
# time are already on screen, right above this, as the airing itself.
def _minutes(v, early_or_late):
    n = int(v)
    if n == 0:
        return "on time"
    return f"{n} minute{'' if n == 1 else 's'} {early_or_late}"


_QUALITY = {"0": "any", "100000": "8 Mbps", "20000": "2 Mbps", "10000": "1 Mbps",
            "4000": "720p", "2000": "480p"}


def _yes_no(yes, no):
    return lambda v: yes if str(v).lower() in ("1", "true", "yes", "on") else no


SETTING_WORDS = {
    "startOffsetMinutes": ("Starts", lambda v: _minutes(v, "early")),
    "endOffsetMinutes": ("Ends", lambda v: _minutes(v, "late")),
    "minVideoQuality": ("Quality", lambda v: _QUALITY.get(str(v), str(v))),
    "recordPartials": ("Partial airings", _yes_no("recorded", "skipped")),
    "replaceLowerQuality": ("Lower quality", _yes_no("replaced", "kept")),
    "comskipEnabled": ("Commercials", _yes_no("detected", "kept")),
    "remoteMedia": ("Remote media", _yes_no("allowed", "not allowed")),
    "onlyNewAirings": ("Repeats", _yes_no("skipped", "recorded")),
}


def describe_settings(settings: dict) -> list[dict]:
    """One line per setting, in plain words, for the program panel.

    Reads what Plex holds rather than what a pass asked for, because the point
    of showing it is to confirm the setting took effect.

    A setting this does not know is shown with its own id and raw value rather
    than dropped. A server offering something new should not be able to hide it
    from the one screen that exists to say what is in force.
    """
    out = []
    for key, value in (settings or {}).items():
        if key in _PASS_PREF_BLOCKED or key == "comskipMethod":
            continue
        label, say = SETTING_WORDS.get(key, (key, str))
        try:
            out.append({"label": label, "value": say(value)})
        except (TypeError, ValueError):
            out.append({"label": label, "value": str(value)})
    return out


def _template_payload(options, row=None, pin=True):
    """Plex's own recording choices, ready to render.

    Settings Plex leaves unlabelled are plumbing and stay hidden, the same as
    in its own dialog. For a single broadcast the channel and the airing time
    arrive already pinned, which is the whole point of this app.
    """
    out = []
    for i, s_ in enumerate(options):
        title = s_.get("title") or "Record"
        one_shot = passes.is_one_shot(s_)
        settings = []
        for st in (s_.get("Setting") or []):
            sid = st.get("id")
            if sid in _HIDDEN_SETTINGS or not (st.get("label") or "").strip():
                continue
            value = str(st.get("value"))
            if pin and one_shot and row is not None and sid == "lineupChannel":
                value = row["channel_identifier"] or value
            if pin and one_shot and row is not None and sid == "startTimeslot":
                value = str(row["begins_at"])
            settings.append({
                "id": sid, "label": st.get("label"), "type": st.get("type"),
                # Plex explains its own settings. Repeating those words here
                # would be a second copy to keep true.
                "hint": (st.get("summary") or "").strip(),
                "value": value, "options": _enum(st.get("enumValues")),
                "presets": _PRESETS.get(sid, []),
            })
        out.append({
            "index": i, "title": title, "type": s_.get("type"),
            "one_shot": one_shot, "settings": _ordered(settings),
        })
    return out


def _who_records(asked: str = "") -> str:
    """'plex' or 'couchelephant': what was asked for, else the default setting.

    Our recorder is only ever the answer on an install where it can run.
    """
    want = (asked or "").strip().lower()
    if not plex_set_up():
        return "couchelephant"
    if want in ("plex", "couchelephant"):
        return want
    return recorder.default_choice()


def recorder_off():
    """The reply to send when our recorder was asked for and cannot run."""
    why = recorder.why_unavailable()
    if why:
        return JSONResponse({"ok": False, "error": why}, status_code=400)
    return None


def _airing_row(airing_id, booked=False):
    """One broadcast. A booking that already exists (booked=True) is still
    found on a channel hidden since, like a pass is."""
    return db.one(
        """SELECT a.*, p.rating_key, p.title, p.grandparent_title, p.teams
           FROM airings a JOIN programs p ON p.guid = a.program_guid
           WHERE a.id = ? AND """ + (HIDDEN_OFF if booked else SHOWN), (airing_id,))


@router.get("/api/record/options")
async def api_record_options(airing_id: str):
    """What Plex offers for this program, read from Plex rather than guessed.

    Reading the template means any option Plex adds later appears here without
    a change, and the labels are its own.
    """
    row = _airing_row(airing_id)
    if not row:
        return JSONResponse({"error": "airing not found"}, status_code=404)
    if row["drm"]:
        return JSONResponse({"error": "This airing is DRM encrypted and cannot be recorded."},
                            status_code=400)
    try:
        with plex_session(row) as plex:
            options = await asyncio.to_thread(passes.templates, plex, row)
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=502)

    out = _template_payload(options, row)
    # Where a recording could come from. Networks first, because "only ABC,
    # CBS and FOX" is how people say it; channels are the finer grain.
    nets, chans = {}, []
    for c in db.query("SELECT vcn, call_sign, network FROM channels "
                      "WHERE " + shown_ch("channels.") + " "
                      "ORDER BY CAST(vcn AS REAL), vcn"):
        if c["network"]:
            nets.setdefault(c["network"], []).append(c["vcn"])
        chans.append({"vcn": c["vcn"], "call_sign": c["call_sign"] or "",
                      "network": c["network"] or ""})
    return JSONResponse({
        "ok": True, "title": row["title"], "templates": out,
        # The choice is only offered where our recorder can run.
        "recorder": {"available": recorder.available(),
                     "default": _who_records()},
        "dry_run": passes.dry_run_on(),
        "plex": passes.plex_can_record(row),
        "networks": [{"name": n, "channels": v} for n, v in
                     sorted(nets.items(), key=lambda kv: kv[0].lower())],
        "channels": chans,
    })




def _pass_prefs(prefs):
    """What a pass may store. Everything a one-shot booking cannot honor goes.

    `_PASS_HIDDEN`, not `_PASS_PREF_BLOCKED`. This dropped only the three
    pinning settings for a long time, while the comment above `_PASS_HIDDEN`
    already claimed it dropped the recurring-only ones too. So a pass could
    keep `onlyNewAirings`, the panel simply stopped showing it, and Plex then
    refused every booking that pass made. Storing a setting the booking can
    never send is how that becomes invisible.
    """
    return {k: v for k, v in (prefs or {}).items() if k not in _PASS_HIDDEN}


def _make_pass(kind, team=None, series=None, nets=None, chans=None, prefs=None,
               update=True, smart=None, name="", who=None, per_game=None):
    """Create or update one CouchElephant pass.

    The only place a pass is written. There were three, and they had already
    drifted: one checked for a duplicate, one checked the wrong column, one did
    not check at all.

    `who` is who records what the pass books. Not given means the default
    for a new pass, and no change for an existing one. `per_game` is the
    channels-per-game choice, handled the same way.

    Returns (pass_id, label, created).
    """
    nets, chans, prefs = nets or [], chans or [], _pass_prefs(prefs)
    if kind == "smart":
        # Two smart passes with the same conditions are the same pass. Compared
        # on the stored JSON, so a reordered tree counts as a different one,
        # which is the honest answer: it may well match different things.
        existing = db.one("SELECT id FROM passes WHERE kind='smart' AND filter = ?",
                          (db.js(smart),))
        label = (name or "").strip() or smartfilter.describe(smart)
    elif kind == "team":
        # A team picked from the catalog has no Plex id until it plays, so
        # the duplicate check falls back to the name. Otherwise every unplayed
        # team looks like the same pass, because they all have id NULL.
        if team.get("id"):
            existing = db.one("SELECT id FROM passes WHERE kind='team' AND team_id = ?",
                              (team["id"],))
        else:
            existing = db.one(
                "SELECT id FROM passes WHERE kind='team' AND team_id IS NULL "
                "AND team_name = ?", (team["name"],))
        label = team["name"]
    else:
        existing = db.one("SELECT id FROM passes WHERE kind='series' AND series_title = ?",
                          (series,))
        label = series

    if existing and not update:
        return existing["id"], label, False

    with db.tx() as c:
        if existing:
            c.execute("UPDATE passes SET networks=?, channels=?, prefs=?, enabled=1, "
                      "recorder=COALESCE(?, recorder), "
                      "channels_per_game=COALESCE(?, channels_per_game) WHERE id=?",
                      (db.js(nets), db.js(chans), db.js(prefs), who, per_game,
                       existing["id"]))
            return existing["id"], label, False
        uid = uuid.uuid4().hex
        who = who or _who_records()
        per_game = per_game if per_game in passes.MODES else "one"
        if kind == "smart":
            c.execute("INSERT INTO passes (kind, filter, label, networks, channels, "
                      "prefs, uid, recorder, channels_per_game, enabled, created_at) "
                      "VALUES ('smart',?,?,?,?,?,?,?,?,1,?)",
                      (db.js(smart), label, db.js(nets), db.js(chans),
                       db.js(prefs), uid, who, per_game, int(time.time())))
        elif kind == "team":
            c.execute("INSERT INTO passes (kind, team_id, team_name, networks, channels, "
                      "prefs, uid, recorder, channels_per_game, enabled, created_at) "
                      "VALUES ('team',?,?,?,?,?,?,?,?,1,?)",
                      (team.get("id"), team["name"], db.js(nets), db.js(chans),
                       db.js(prefs), uid, who, per_game, int(time.time())))
        else:
            c.execute("INSERT INTO passes (kind, series_title, series_guid, networks, "
                      "channels, prefs, uid, recorder, enabled, created_at) "
                      "VALUES ('series',?,?,?,?,?,?,?,1,?)",
                      (series, series, db.js(nets), db.js(chans), db.js(prefs),
                       uid, who, int(time.time())))
        new_id = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    return new_id, label, True


def _make_ce_rule(row, chosen, nets, chans, prefs=None, who=None):
    """Take over a recurring choice that Plex cannot express.

    Plex's team and series rules accept one channel. Several networks, or
    several channels, needs someone to watch the guide and pin each airing, so
    CouchElephant keeps the rule and does that itself. The same goes for a rule
    whose recordings CouchElephant makes: Plex cannot hold that either.
    """
    title = chosen.get("title") or ""
    # A team template names the team it follows: "All Kansas City Chiefs Events".
    team = None
    for t in db.unjs(row["teams"]) or []:
        if t.get("name") and t["name"] in title:
            team = t
            break
    if team:
        _, label, _ = _make_pass("team", team=team, nets=nets, chans=chans,
                                 prefs=prefs, who=who)
    else:
        series = row["grandparent_title"] or row["title"]
        _, label, _ = _make_pass("series", series=series, nets=nets, chans=chans,
                                 prefs=prefs, who=who)

    done = passes.run_passes()
    made = len([d for d in done if d["action"] == "scheduled"])
    where = " or ".join(nets + chans)
    return JSONResponse({
        "ok": True, "ce_rule": True,
        "message": (f"CouchElephant is following {label}"
                    + (f", only from {where}" if where else "")
                    + (" and records it itself" if who == "couchelephant" else "")
                    + f". {made} upcoming airing(s) scheduled."),
    })


def _record_ourselves(row, prefs):
    """One broadcast, recorded by CouchElephant. Answers the reply to send."""
    if recorder_off():
        return recorder_off()
    try:
        # Asked now, so an ATSC 3.0 or encrypted channel is refused at the
        # booking and not at kickoff.
        tuner.check(row["channel_vcn"], later=True)
    except tuner.TunerError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    held = passes.already_handled(row["program_guid"])
    if held and not recorder.booked(row):
        # Plex has it. Two recordings of one broadcast is two tuners for nothing.
        return JSONResponse({"ok": False, "error":
                             f"This is already set to record: {held}. Cancel that "
                             "first to record it with CouchElephant."}, status_code=409)
    lead, trail = passes.padding(prefs)
    rec_id = recorder.book(row, "manual", trail_minutes=trail, lead_minutes=lead)
    out = {"ok": True, "recorder": "couchelephant", "message":
           "CouchElephant will record this. You can watch it from "
           "the start while it records."}
    # A folder Plex made that we cannot write: say so now, not on the day.
    warning = folders.booking_warning(recorder.get(rec_id))
    if warning:
        out["warning"] = warning
    return JSONResponse(out)


@router.post("/api/record")
async def api_record(airing_id: str = Form(...), template: int = Form(0),
                     settings: str = Form(""), networks: str = Form(""),
                     channels: str = Form(""), recorder_choice: str = Form("",
                                                                           alias="recorder")):
    """Schedule this broadcast with the options the user chose.

    A source limit across several networks or channels is something Plex cannot
    express: its own rules take one channel or none. When one is set on a
    recurring choice, CouchElephant keeps the rule itself and pins each airing
    as it comes, rather than handing Plex a rule that would ignore the limit.
    """
    if passes.dry_run_on():
        return JSONResponse({"ok": False, "error":
                             "Preview mode is on. Turn it off in Settings to record."},
                            status_code=400)
    row = _airing_row(airing_id)
    if not row:
        return JSONResponse({"ok": False, "error": "airing not found"}, status_code=404)
    if row["drm"]:
        return JSONResponse({"ok": False, "error":
                             "This airing is DRM encrypted and cannot be recorded."},
                            status_code=400)
    nets = db.unjs(networks, []) or []
    chans = db.unjs(channels, []) or []
    asked = (recorder_choice or "").strip().lower()
    if asked == "plex" and plex_set_up() and not passes.plex_can_record(row):
        return JSONResponse({"ok": False, "error":
                             "Only CouchElephant can record this channel."},
                            status_code=400)
    try:
        with plex_session(row) as plex:
            options = await asyncio.to_thread(passes.templates, plex, row)
            if not options:
                raise PlexError("Plex offered no recording options")
            chosen = options[template] if 0 <= template < len(options) else options[0]
            one_shot = passes.is_one_shot(chosen)

            prefs = dict(db.unjs(settings, {}) or {})
            prefs = {k: v for k, v in prefs.items() if v is not None}

            who = _who_records(recorder_choice)
            if who == "plex" and plex is None:
                who = "couchelephant"
            if who == "couchelephant" and recorder_off():
                return recorder_off()
            if who == "couchelephant" and one_shot:
                return await asyncio.to_thread(_record_ourselves, row, prefs)
            if (nets or chans or who == "couchelephant") and not one_shot:
                # The settings the user just filled in belong to the pass too,
                # or padding and quality are silently lost by choosing a
                # source limit.
                return await asyncio.to_thread(
                    _make_ce_rule, row, chosen, nets, chans, prefs,
                    who if who == "couchelephant" else None)

            # oneShot is never shown, and it is what separates one game from
            # every future airing of the same program. It follows the template.
            prefs["oneShot"] = "1" if one_shot else "0"

            await asyncio.to_thread(passes._schedule, plex, row, None, "manual",
                                    chosen, prefs)
            await asyncio.to_thread(sync.sync_recordings, plex)
    except Exception as e:
        return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"}, status_code=500)
    return JSONResponse({"ok": True, "message": "Recording scheduled."})


# A stretch booked by hand is one sitting, not a season.
MANUAL_MAX_SECONDS = 12 * 3600
MANUAL_PAST_SLACK = 60


MANUAL_MAX_AHEAD = 30 * 86400
_EPOCH_CAP = 4102444800     # 2100: past it a number is a typo


def _when(text: str) -> int:
    """Epoch seconds, or a browser's date-and-time box ("2026-12-01T20:00") in
    the house's own zone. A time that names an offset (the browser's own) is
    taken as that moment. Raises ValueError with the words for the person."""
    text = (text or "").strip()
    if text.isascii() and text.isdigit():
        if len(text) > 11 or int(text) > _EPOCH_CAP:
            raise ValueError("That time is too far away.")
        return int(text)
    try:
        when = datetime.datetime.fromisoformat(text)
        if when.tzinfo is not None:
            return int(when.timestamp())
        return int(when.replace(tzinfo=tz()).timestamp())
    except (OverflowError, OSError):
        raise ValueError("That time is out of range.") from None
    except ValueError:
        raise ValueError("Give the start and the end as a date and time.") from None


def _bad(message: str):
    return JSONResponse({"ok": False, "error": message}, status_code=400)


@router.post("/api/record/manual")
async def api_record_manual(vcn: str = Form(...), starts_at: str = Form(...),
                            stops_at: str = Form(...), title: str = Form("")):
    """Record a channel from one time to another. For a channel with no guide,
    or any channel CouchElephant records. Plex's own channels are booked from
    the guide."""
    if passes.dry_run_on():
        return _bad("Preview mode is on. Turn it off in Settings to record.")
    try:
        start, stop = _when(starts_at), _when(stops_at)
    except ValueError as e:
        return _bad(str(e))
    now = int(time.time())
    if start > now + MANUAL_MAX_AHEAD:
        return _bad("That is more than 30 days ahead.")
    if stop <= start:
        return _bad("It has to end after it starts.")
    if stop - start > MANUAL_MAX_SECONDS:
        return _bad("One recording by time can run up to 12 hours.")
    if start < now - MANUAL_PAST_SLACK or stop <= now:
        return _bad("That time has already gone by.")
    ch = db.one("SELECT vcn, title, call_sign, made_by, guide_link_by, guide_channel_id FROM channels "
                "WHERE vcn = ? AND " + shown_ch("channels."), (vcn.strip(),))
    if not ch:
        return _bad("No such channel.")
    if not ch["guide_channel_id"] and plex_guided(ch):
        return _bad("Plex records this channel. Book it from the guide.")
    if recorder_off():
        return recorder_off()
    try:
        await asyncio.to_thread(tuner.check, ch["vcn"], True)
    except tuner.TunerError as e:
        return _bad(str(e))
    if db.one("SELECT 1 FROM recordings WHERE kind = 'recording' AND source = 'manual' "
              "AND recorded_by = 'couchelephant' AND channel_vcn = ? AND starts_at = ? AND stops_at = ? "
              "AND state IN ('scheduled', 'recording')", (str(ch["vcn"]), start, stop)):
        return JSONResponse({"ok": False, "error": "That is already booked."}, status_code=409)
    name = (title or "").strip()[:120] or f"Channel {ch['vcn']}"
    rec_id = await asyncio.to_thread(
        recorder.book_by_time, ch["vcn"], start, stop,
        name, ch["title"] or ch["call_sign"])
    out = {"ok": True, "id": rec_id, "message": "CouchElephant will record this."}
    warning = folders.booking_warning(recorder.get(rec_id))
    if warning:
        out["warning"] = warning
    return JSONResponse(out)


@router.post("/api/tv/record/manual")
async def api_tv_record_manual(vcn: str = Form(...), starts_at: str = Form(...),
                               stops_at: str = Form(...), title: str = Form("")):
    """The same booking for a paired television or phone: a device key only
    reaches /api/tv/, so the apps cannot use the Web's route."""
    return await api_record_manual(vcn, starts_at, stops_at, title)


@router.post("/api/record/cancel")
async def api_record_cancel(airing_id: str = Form(...)):
    """Undo a recording this app scheduled."""
    ours = db.one("SELECT * FROM recordings WHERE airing_id = ? AND kind = 'recording' "
                  "AND recorded_by = 'couchelephant' AND state IN ('scheduled', 'recording')", (airing_id,))
    if ours:
        running = ours["state"] == "recording"
        await asyncio.to_thread(recorder.cancel, ours["id"])
        return JSONResponse({"ok": True, "message":
                             "Stopped, and what was recorded so far is removed."
                             if running else "Recording canceled."})
    mine = db.one("SELECT * FROM our_grabs WHERE airing_id = ?", (airing_id,))
    if not mine:
        return JSONResponse({"ok": False, "error": "CouchElephant did not schedule this."},
                            status_code=404)
    if not plex_set_up():
        # Plex was removed after this was booked there. Nothing of ours is
        # left to stop, so drop our note of it.
        await asyncio.to_thread(passes.forget, airing_id)
        return JSONResponse({"ok": True, "message": "Recording canceled."})
    key = mine["subscription"]
    with plex_session() as plex:
        if not key:
            # Scheduled before the key was being stored, or Plex was slow to
            # list it. Look it up again rather than refusing to cancel.
            try:
                key = await asyncio.to_thread(plex.find_subscription,
                                              mine["program_guid"], mine["begins_at"])
            except Exception:
                key = None
        if not key:
            return JSONResponse({"ok": False, "error":
                                 "Cannot find this recording in Plex. It may already "
                                 "be gone."}, status_code=404)
        try:
            await asyncio.to_thread(plex.delete_subscription, key)
        except Exception as e:
            return JSONResponse({"ok": False, "error": f"{type(e).__name__}: {e}"},
                                status_code=500)
        await asyncio.to_thread(passes.forget, airing_id)
        await asyncio.to_thread(sync.sync_recordings, plex)
    # Deleting the subscription stops Plex recording, but a recording already
    # under way leaves the part it captured in the library. Say so rather than
    # letting the user find a stray file later.
    started = db.one(
        "SELECT status FROM plex_grabs WHERE channel_vcn = ? AND begins_at = ? "
        "AND status IN ('inprogress','complete') LIMIT 1",
        (mine["channel_vcn"], mine["begins_at"]))
    if started:
        return JSONResponse({"ok": True, "message":
                             "Canceled. It had already started, so what Plex "
                             "captured so far is still in your library."})
    return JSONResponse({"ok": True, "message": "Recording canceled."})


@router.post("/api/pass")
async def api_pass(team_id: int = Form(...)):
    """Follow a team from the program panel.

    It runs the passes straight away, like every other way of creating one.
    Without that the first game was not booked until the next sync, up to an
    hour later, and the panel said "Following" with nothing to show for it.
    """
    t = db.one("SELECT * FROM teams WHERE id = ?", (team_id,))
    if not t:
        return JSONResponse({"ok": False, "error": "unknown team"}, status_code=404)
    _, label, created = await asyncio.to_thread(
        _make_pass, "team", dict(t), None, [], [], {}, False)
    if not created:
        return JSONResponse({"ok": True, "message": f"Already following {label}."})
    done = await asyncio.to_thread(passes.run_passes)
    made = len([d for d in done if d["action"] == "scheduled"])
    return JSONResponse({"ok": True, "message":
                         f"Following {label}. {made} upcoming game(s) scheduled."})


