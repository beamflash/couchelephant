"""Settings: the Plex connection, accounts, channel artwork, sync."""
import asyncio
import concurrent.futures as cf
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import (
    acme_tls,
    announce,
    auth,
    cf_access,
    db,
    demo,
    exposure,
    folders,
    guides,
    handover,
    health,
    language,
    library,
    notify,
    passes,
    paths,
    playlist,
    plexrec,
    plextv,
    purge,
    recorder,
    sync,
    tuner,
    tunerbox,
)
from ..guides import hdhr, linking, plex_set_up, sd, sd_client, xmltv
from ..guides import index as guide_index
from ..plex import Plex, PlexError
from ._shared import ZONES, current_user, page
from .tv import _delete_words, _names, app_address, device_for

router = APIRouter()
log = logging.getLogger("couchelephant.settings")

# ---------- settings ----------

# A playlist channel counts only while its playlist and the entry are on.
_LIVE = "NOT " + guides.dead_ch("c.")


def _channel_rows():
    """Every channel, and where its logo comes from."""
    out = []
    for c in db.query("SELECT c.* FROM channels c WHERE " + _LIVE
                      + " ORDER BY CAST(c.vcn AS REAL), c.vcn"):
        custom = bool(c["custom_logo"] and os.path.exists(c["custom_logo"]))
        theirs = bool(c["logo_path"] and os.path.exists(c["logo_path"]))
        out.append({
            "vcn": c["vcn"], "call_sign": c["call_sign"] or "",
            "network": c["network"] or "",
            "language": language.effective(c["language_override"], c["language"],
                                           passes.preferred_language()),
            "language_detected": c["language"] or "",
            "language_override": c["language_override"] or "",
            "custom": custom, "has_logo": custom or theirs,
            "source": "yours" if custom else ("guide" if theirs else "none"),
            "v": c["custom_logo_at"] or c["logo_fetched_at"] or 0,
        })
    return out


def _settings_ctx(tested: str, autherror: str, notified: str) -> dict:
    return dict(
        zones=ZONES, languages=language.LANGUAGES,
        tested=tested, autherror=autherror, notified=notified,
        logos=sync.logo_coverage(), channels=_channel_rows(),
        users=auth.list_users(), dests=notify.destinations(),
        catalog=notify.CATALOG,
        faults=notify.faults_for(plex_set_up(), guides.plex_connected()),
        activity=notify.ACTIVITY, cf_ready=cf_access.available(),
        plexrec_mode=plexrec.mode(), plexrec_why_off=recorder.why_unavailable(),
        data_dir=str(paths.data_dir()), rec_root=recorder.rec_root(), port=paths.port(),
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, tested: str = "", autherror: str = "",
                  notified: str = ""):
    return page(request, "settings.html", app_address=app_address(request),
                **_settings_ctx(tested, autherror, notified))


@router.get("/partial/settings", response_class=HTMLResponse)
def settings_partial(request: Request, tested: str = "", autherror: str = "",
                     notified: str = ""):
    """The settings window on its own, for the overlay the gear opens."""
    return page(request, "_settings.html", app_address=app_address(request),
                **_settings_ctx(tested, autherror, notified))


# What each setting may hold. The web forms and the television apps both save
# through `apply`, so neither can store a value the other would refuse.
CHOICES = {
    "recorder_default": ("couchelephant", "plex"),
    "recorder_encoder": ("auto", "software", "vaapi"),
    "oneoff_keep": ("all", "days_after_watched"),
    "prefer_kind": ("", "hdhr", "iptv"),
}
# Whole minutes or days: (lowest, highest).
NUMBERS = {
    "sync_minutes": (5, 1440),
    "recorder_lead_minutes": (0, 240),
    "recorder_trail_minutes": (0, 240),
    "recorder_keep_days": (0, 240),
    "live_pause_minutes": (5, 240),
    "live_start_max_wait": (1, 120),
    "live_copies_max": (0, 9),
    "overtime_cap_minutes": (0, 360),
    "oneoff_keep_days": (1, 365),
    "plexrec_copies_max": (1, 8),
    "plexrec_copy_idle_minutes": (0, 1440),
    "plexrec_cancel_keep_hours": (0, 720),
}
# What `apply` takes. Sign-in, accounts and secrets are not here on purpose,
# except the Plex token, which only the web form sends.
KEYS = ("plex_url", "plex_token", "timezone", "preferred_language", "dry_run",
        "recorder_shows_folder", "recorder_movies_folder",
        "recorder_shows_section", "recorder_movies_section",
        "sportsdb_key", "live_start_early", "adskip_live", "adskip_final", "adskip_auto", "sports_overtime", "recorder_paused", "announce", "storage_bar",
        "plexrec_list", "plexrec_copy", "plexrec_delete_in_plex", "plexrec_scan_finished",
        *CHOICES, *NUMBERS)


def apply(values: dict) -> list[str]:
    """Save the settings given, and only those. Returns what was refused."""
    refused = []
    for key, value in values.items():
        if key not in KEYS or value is None:
            continue
        value = str(value).strip()
        if key in NUMBERS:
            low, high = NUMBERS[key]
            try:
                value = str(max(low, min(high, int(value))))
            except ValueError:
                refused.append(key)
                continue
        elif key in CHOICES:
            if key == "recorder_default":
                value = value.lower()
                if value in ("auto", ""):
                    value = "couchelephant"
            if value not in CHOICES[key]:
                refused.append(key)
                continue
        elif key == "timezone":
            if value not in ZONES:
                refused.append(key)
                continue
        elif key == "preferred_language":
            if value not in language.LANGUAGES:
                refused.append(key)
                continue
        elif key in ("dry_run", "adskip_live", "adskip_final", "adskip_auto", "sports_overtime",
                     "recorder_paused", "announce", "live_start_early", "storage_bar",
                     "plexrec_list", "plexrec_copy", "plexrec_delete_in_plex",
                     "plexrec_scan_finished"):
            value = "1" if value in ("1", "true", "on") else "0"
        elif key == "plex_url":
            value = value.rstrip("/")
        elif key == "plex_token":
            # A masked token is a form echoing back what it was shown.
            if not value or value.startswith("*"):
                continue
        elif key in ("recorder_shows_folder", "recorder_movies_folder"):
            # A folder inside the library mount, and nothing that climbs out of it.
            # Without a mount the folder is a full path, so it keeps its start.
            whole = value.startswith("/") and not handover.LIB_DIR
            value = "/".join(p for p in value.strip("/").split("/")
                             if p and p not in (".", ".."))
            if whole:
                if not value:
                    refused.append(key)     # "/" alone is the whole disk
                    continue
                value = "/" + value
        before = db.get_setting(key)
        db.set_setting(key, value)
        if key == "announce" and before != value:
            announce.refresh(retry=True)
    return refused


@router.post("/settings")
def settings_save(plex_url: str = Form(""), plex_token: str = Form(""),
                  timezone: str = Form("UTC"), sync_minutes: str = Form("60"),
                  dry_run: str | None = Form(None), preferred_language: str = Form("")):
    # An empty language is "not sent": the Plex tab's form does not carry it.
    # An unticked box sends nothing, so with Plex that means off. With no Plex
    # the form has no such box, and the saved choice stays.
    if dry_run is None and (plex_set_up() or plex_url):
        dry_run = "0"
    # A first server saved here is a Plex house: the library-only role has its
    # own route.
    if not guides.plex_connected() and plex_url.strip() and plex_token.strip():
        db.set_setting("plex_role", "full")
    apply({"plex_url": plex_url, "plex_token": plex_token, "timezone": timezone,
           "sync_minutes": sync_minutes, "dry_run": dry_run,
           "preferred_language": preferred_language or None})
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/announce")
def settings_announce(announce_on: str = Form("0")):
    apply({"announce": announce_on})
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/plex-recordings")
def settings_plex_recordings(
    plexrec_list: str = Form("0"),
    plexrec_copy: str = Form("0"),
    plexrec_copies_max: str | None = Form(None),
    plexrec_delete_in_plex: str = Form("0"),
    plexrec_copy_idle_minutes: str | None = Form(None),
    plexrec_cancel_keep_hours: str | None = Form(None),
    plexrec_scan_finished: str = Form("0"),
):
    """Settings for Plex recordings when Plex makes the recordings."""
    apply({
        "plexrec_list": plexrec_list,
        "plexrec_copy": plexrec_copy,
        "plexrec_copies_max": plexrec_copies_max,
        "plexrec_delete_in_plex": plexrec_delete_in_plex,
        "plexrec_copy_idle_minutes": plexrec_copy_idle_minutes,
        "plexrec_cancel_keep_hours": plexrec_cancel_keep_hours,
        "plexrec_scan_finished": plexrec_scan_finished,
    })
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/recorder")
def settings_recorder(tuner_url: str = Form(""), recorder_default: str | None = Form(None),
                      recorder_encoder: str | None = Form(None),
                      recorder_lead_minutes: str | None = Form(None),
                      recorder_trail_minutes: str | None = Form(None),
                      recorder_shows_folder: str | None = Form(None),
                      recorder_shows_section: str | None = Form(None),
                      recorder_movies_folder: str | None = Form(None),
                      recorder_movies_section: str | None = Form(None),
                      recorder_keep_days: str | None = Form(None),
                      live_pause_minutes: str | None = Form(None),
                      live_start_early: str | None = Form(None),
                      live_start_max_wait: str | None = Form(None),
                      live_copies_max: str | None = Form(None),
                      adskip_live: str | None = Form(None), adskip_final: str | None = Form(None),
                      adskip_auto: str | None = Form(None),
                      sports_overtime: str | None = Form(None),
                      storage_bar: str | None = Form(None),
                      overtime_cap_minutes: str | None = Form(None),
                      oneoff_keep: str = Form(""), oneoff_keep_days: str = Form("")):
    """CouchElephant's own recorder: the tuner, the default, the handover.

    A field not sent is left as it is, so each Settings tab can save only its
    own fields through this one route. A checkbox sends a hidden 0 first."""
    # An old app may still send the single address: it becomes a typed box.
    if tuner_url.strip():
        try:
            tunerbox.add_typed(tuner_url)
        except ValueError:
            pass
    apply(dict(recorder_default=recorder_default,
               recorder_encoder=recorder_encoder,
               recorder_lead_minutes=recorder_lead_minutes,
               recorder_trail_minutes=recorder_trail_minutes,
               recorder_shows_folder=recorder_shows_folder,
               recorder_shows_section=recorder_shows_section,
               recorder_movies_folder=recorder_movies_folder,
               recorder_movies_section=recorder_movies_section,
               recorder_keep_days=recorder_keep_days,
               live_pause_minutes=live_pause_minutes,
               live_start_early=live_start_early,
               live_start_max_wait=live_start_max_wait,
               live_copies_max=live_copies_max,
               adskip_live=adskip_live, adskip_final=adskip_final, adskip_auto=adskip_auto,
               sports_overtime=sports_overtime,
               storage_bar=storage_bar,
               overtime_cap_minutes=overtime_cap_minutes,
               # Not sent means unchanged: an older client, or a house with no
               # Plex (no handover fields on the page), must not reset them.
               oneoff_keep=oneoff_keep or None,
               oneoff_keep_days=oneoff_keep_days or None))
    # Setup: look at the chosen library's folders now, on a thread of its own.
    folders.rescan_soon(True)
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/recorder/pause")
def settings_recorder_pause(on: str = Form("1")):
    """Stop our own recorder starting anything new (the tray's switch). A
    recording already running finishes, and Plex is not touched."""
    apply({"recorder_paused": on})
    return {"ok": True, "paused": db.get_setting("recorder_paused") == "1"}


def _one_box(b) -> dict:
    """A box as the apps and the page read it."""
    on = bool(b["enabled"])
    tuners, stale = [], False
    if on:
        try:
            tuners = tuner.box_tuners(b)
            stale = tunerbox.lineup(b)[1]
        except Exception:
            pass
    m3u = tunerbox.is_m3u(b)
    addr = "" if demo.enabled() or m3u else b["address"]
    return {"id": b["id"], "name": b["name"] or ("Playlist" if m3u else "HDHomeRun"),
            "model": b["model"] or "", "kind": "m3u" if m3u else "hdhr",
            "address": addr, "found_by": b["found_by"], "enabled": on,
            "error": b["error"] or "", "stale": stale, "tuners": tuners,
            "live_buffer_seconds": (10 if b["live_buffer_seconds"] is None and m3u
                                    else int(b["live_buffer_seconds"] or 0))}


def _box_list() -> list[dict]:
    boxes = tunerbox.rows()
    if not boxes:
        return []
    with cf.ThreadPoolExecutor(max_workers=len(boxes)) as pool:
        return list(pool.map(_one_box, boxes))


def _tuners_out(**extra) -> dict:
    try:
        free = tuner.free()
    except tuner.TunerError:
        free = 0
    return {"ok": True, "boxes": _box_list(), "free": free, "total": tuner.total(),
            "can_find_on_network": db.get_setting("tuner_broadcast_ok") != "0",
            # How many live channels the server can make at once, when it is
            # set lower than a full multiview.
            "feeds": recorder.live_feeds(), **extra}


def _may_change(request: Request) -> bool:
    """Sign-in off, anyone; a paired television with the administrator's OK;
    otherwise an administrator."""
    if auth.mode() == "none":
        return True
    dev = device_for(request)
    if dev:
        return bool(dev["allow_settings"])
    user = current_user(request)
    return bool(user and user.get("role") == "admin")


def _no(error: str, code: int = 400):
    return JSONResponse({"ok": False, "error": error}, status_code=code)


_PLAYLIST_ROW = "Change playlists in Settings, Channel sources, IPTV playlists."


@router.get("/api/tv/tuners")
def tuners_list(channels: str = ""):
    """Every HDHomeRun box and what each tuner is doing. `channels=1` adds
    the free count per channel, from one status read of every box."""
    extra = {}
    if channels == "1":
        try:
            extra["free_by_channel"] = tuner.free_by_channel()
        except tuner.TunerError:
            extra["free_by_channel"] = {}
    return JSONResponse(_tuners_out(**extra))


@router.post("/api/tv/tuners")
def tuners_add(request: Request, address: str = Form(""),
               live_buffer_seconds: str = Form("0")):
    if not _may_change(request):
        return _no("Only an administrator may change the tuners.", 403)
    try:
        buf = _int_in(live_buffer_seconds, 0, 30, "Live buffer", 0)
        box_id = tunerbox.add_typed(address, live_buffer_seconds=buf)
    except ValueError as e:
        return _no(str(e))
    box = next((b for b in _box_list() if b["id"] == box_id), None)
    return JSONResponse({"ok": True, "box": box})


@router.post("/api/tv/tuners/{box_id}")
def tuners_enable(request: Request, box_id: int, enabled: str | None = Form(None),
                  live_buffer_seconds: str | None = Form(None)):
    if not _may_change(request):
        return _no("Only an administrator may change the tuners.", 403)
    box = tunerbox.get(box_id)
    if not box:
        return _no("No such tuner.", 404)
    if tunerbox.is_m3u(box):
        return _no(_PLAYLIST_ROW)
    if live_buffer_seconds is not None:
        try:
            buf = _int_in(live_buffer_seconds, 0, 30, "Live buffer")
        except ValueError as e:
            return _no(str(e))
        tunerbox.set_live_buffer(box_id, buf)
    if enabled is not None:
        tunerbox.set_enabled(box_id, enabled in ("1", "true", "on"))
    return JSONResponse({"ok": True})


@router.delete("/api/tv/tuners/{box_id}")
def tuners_remove(request: Request, box_id: int):
    if not _may_change(request):
        return _no("Only an administrator may change the tuners.", 403)
    box = tunerbox.get(box_id)
    if box and tunerbox.is_m3u(box):
        return _no(_PLAYLIST_ROW)
    if not tunerbox.remove(box_id):
        return _no("Only a box you added by address can be removed. "
                   "Turn the others off instead.")
    return JSONResponse({"ok": True})


# ---------- guide sources ----------

def _source_row(source_id: int):
    return db.one("SELECT * FROM guide_sources WHERE id = ?", (source_id,))


def _hours(row) -> float:
    cls = guides.KINDS.get(row["kind"])
    try:
        h = cls().interval_seconds(row) / 3600 if cls else 12
    except Exception:
        h = 12
    return int(h) if h == int(h) else round(h, 2)


def _settings_of(row) -> dict:
    try:
        return json.loads(row["settings"] or "{}")
    except ValueError:
        return {}


def _source_out(r) -> dict:
    """Never the settings: the location of a guide can carry a password."""
    s = _settings_of(r) if r["kind"] == "xmltv" else {}
    return {"id": r["id"], "kind": r["kind"], "name": r["name"],
            "enabled": bool(r["enabled"]), "removable": r["kind"] != "plex",
            "last_ok_at": r["last_ok_at"], "last_error": r["last_error"],
            "interval_hours": _hours(r), "next_run_at": r["next_run_at"],
            "offset_hours": s.get("offset_hours") or 0,
            **({"lineups": sd.lineup_slots(r)} if r["kind"] == "sd" else {})}


def _admin_only(request: Request):
    if not _may_change(request):
        return _no("Only an administrator may change the guide sources.", 403)
    return None


def _int_in(text: str, lo: int, hi: int, what: str, default: int | None = None):
    text = (text or "").strip()
    if not text:
        if default is None:
            raise ValueError(f"{what} is needed.")
        return default
    try:
        n = int(text)
    except ValueError:
        raise ValueError(f"{what} must be a whole number.") from None
    if not lo <= n <= hi:
        raise ValueError(f"{what} must be from {lo} to {hi}.")
    return n


@router.get("/api/guide-sources")
def guide_sources_list(request: Request):
    if (no := _admin_only(request)):
        return no
    return JSONResponse({"ok": True, "sources": [
        _source_out(r) for r in db.query("SELECT * FROM guide_sources ORDER BY id")]})


# Admin only. Like the background fetch it follows redirects and does not block
# private addresses: that is by design for a setting only an admin can change.
@router.post("/api/guide-sources")
def guide_source_add(request: Request, kind: str = Form("xmltv"), name: str = Form(""),
                     location: str = Form(""), hours: str = Form(""),
                     offset_hours: str = Form(""), username: str = Form(""),
                     password: str = Form("")):
    if (no := _admin_only(request)):
        return no
    if kind == "sd":
        # The plain password is hashed and dropped before anything else runs.
        sha1 = sd_client.sha1_of(password) if password else ""
        password = ""
        return _sd_add(username.strip(), sha1)
    if kind == "hdhomerun":
        try:
            sid = hdhr.add()
        except ValueError as e:
            return _no(str(e))
        return JSONResponse({"ok": True, "source": _source_out(_source_row(sid))})
    if kind != "xmltv":
        return _no("Only XMLTV guides can be added here.")
    try:
        hrs = _int_in(hours, 1, 168, "Refresh hours", 12)
        off = _int_in(offset_hours, -24, 24, "The time fix", 0)
    except ValueError as e:
        return _no(str(e))
    name = name.strip()[:80] or "XMLTV guide"
    try:
        xmltv.check(location)
    except xmltv.Failed as e:
        return _no(f"That guide could not be read: {e}.")
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, settings, added_at) VALUES "
            "('xmltv', ?, ?, ?)",
            (name, db.js({"location": location.strip(), "hours": hrs,
                          "offset_hours": off}), int(time.time()))).lastrowid
    return JSONResponse({"ok": True, "source": _source_out(_source_row(sid))})


def _sd_add(username: str, sha1: str):
    if not sd.available():
        return _no(sd.NOT_AVAILABLE)
    if db.one("SELECT 1 FROM guide_sources WHERE kind = 'sd'"):
        return _no("Schedules Direct is already set up. Change its lineups instead.")
    if not username or not sha1 or len(username) > 64:
        return _no("Enter your Schedules Direct username and password.")
    client = sd_client.SdClient(username, sha1, sd.SD_BASE)
    try:
        client.token()
        try:
            mine = client.lineups()
        except sd_client.SdError as e:
            if e.code != 4102:      # a new account has no lineups yet
                raise
            mine = {}
    except sd_client.SdError as e:
        return _no(e.message or "Schedules Direct did not accept that login.")
    if not isinstance(mine, dict):
        return _no("Schedules Direct sent an answer CouchElephant could not read.", 502)
    have = [x.get("lineup") for x in (mine.get("lineups") or [])
            if isinstance(x, dict) and x.get("lineup")]
    with db.tx() as c:
        if c.execute("SELECT 1 FROM guide_sources WHERE kind = 'sd'").fetchone():
            return _no("Schedules Direct is already set up. Change its lineups instead.")
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, settings, added_at) VALUES "
            "('sd', 'Schedules Direct', ?, ?)",
            (db.js({"username": username, "sha1": sha1, "lineups": have, "adds": []}),
             int(time.time()))).lastrowid
    return JSONResponse({"ok": True, "source": _source_out(_source_row(sid))})


# ---------- Schedules Direct lineups ----------

_SD_COUNTRY = re.compile(r"^[A-Za-z]{3}$")
_SD_POSTAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 -]{1,11}$")
_SD_LINEUP = re.compile(r"^[A-Za-z0-9-]{1,40}$")


def _sd_row(request: Request):
    """(row, None) for an administrator with SD set up, else (None, reply)."""
    if (no := _admin_only(request)):
        return None, no
    if not sd.available():
        return None, _no(sd.NOT_AVAILABLE)
    row = db.one("SELECT * FROM guide_sources WHERE kind = 'sd'")
    if not row:
        return None, _no("Set up Schedules Direct first.")
    return row, None


def _sd_error(e) -> JSONResponse:
    return _no(e.message or "Schedules Direct did not answer.")


@router.post("/api/sd/signin")
def sd_sign_in_again(request: Request, username: str = Form(""), password: str = Form("")):
    """A stopped source comes back with a fresh login: the stored login is
    replaced, the stop for the old one is cleared and the source turns on."""
    row, no = _sd_row(request)
    if no:
        return no
    # The plain password is hashed and dropped before anything else runs.
    sha1 = sd_client.sha1_of(password) if password else ""
    password = ""
    username = username.strip()
    if not username or not sha1 or len(username) > 64:
        return _no("Enter your Schedules Direct username and password.")
    old = sd._client(sd._settings(row))
    new = sd_client.SdClient(username, sha1, sd.SD_BASE)
    # The new login is tried first; the old stop lifts only once it works.
    if db.get_setting("sd_stop_for", "") == new._fingerprint():
        db.set_setting("sd_stop_for", "")
    try:
        new.token()
    except sd_client.SdError as e:
        return _no(e.message or "Schedules Direct did not accept that login.")
    for k in ("sd_stop_for", "sd_backoff_for"):
        if db.get_setting(k, "") == old._fingerprint():
            db.set_setting(k, "")
    sd._save(row["id"], username=username, sha1=sha1)
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET enabled = 1, next_run_at = 0, last_error = NULL "
                  "WHERE id = ?", (row["id"],))
        c.execute("UPDATE notices SET resolved_at = ? WHERE resolved_at IS NULL "
                  "AND code LIKE 'sd_stopped_%'", (int(time.time()),))
    return JSONResponse({"ok": True, "source": _source_out(_source_row(row["id"]))})


@router.get("/api/sd/lineups")
def sd_lineups(request: Request):
    row, no = _sd_row(request)
    if no:
        return no
    return JSONResponse({"ok": True, "ids": list(sd._settings(row).get("lineups") or []),
                         "named": sd.lineup_names(row), "lineups": sd.lineup_slots(row)})


_HEADENDS = {}
_HEADENDS_KEEP = 600


@router.post("/api/sd/headends")
def sd_headends(request: Request, country: str = Form(""), postal: str = Form("")):
    row, no = _sd_row(request)
    if no:
        return no
    country, postal = country.strip().upper(), postal.strip()
    if not _SD_COUNTRY.match(country):
        return _no("Enter a three letter country code, like USA.")
    if not _SD_POSTAL.match(postal):
        return _no("Enter a postal code.")
    # Asked once per place for ten minutes: a page cannot make SD calls at will.
    now = time.time()
    hit = _HEADENDS.get((country, postal))
    if hit and now - hit[0] < _HEADENDS_KEEP:
        return JSONResponse({"ok": True, "lineups": hit[1]})
    try:
        got = sd._client(sd._settings(row)).headends(country, postal)
    except sd_client.SdError as e:
        return _sd_error(e)
    out = []
    for h in got if isinstance(got, list) else []:
        for ln in (h.get("lineups") or []) if isinstance(h, dict) else []:
            if isinstance(ln, dict) and _SD_LINEUP.match(str(ln.get("lineup") or "")):
                out.append({"id": ln["lineup"], "name": str(ln.get("name") or ln["lineup"]),
                            "location": str(h.get("location") or ""),
                            "transport": str(h.get("transport") or "")})
    for k in [k for k, v in _HEADENDS.items() if now - v[0] >= _HEADENDS_KEEP]:
        del _HEADENDS[k]
    if len(_HEADENDS) >= 50:
        _HEADENDS.pop(next(iter(_HEADENDS)))
    _HEADENDS[(country, postal)] = (now, out)
    return JSONResponse({"ok": True, "lineups": out})


def _sd_changed(source_id: int) -> JSONResponse:
    """Read the guide again soon; the hourly floor still holds."""
    with db.tx() as c:
        c.execute("UPDATE guide_sources SET next_run_at = 0 WHERE id = ?", (source_id,))
    return JSONResponse({"ok": True, "lineups": sd.lineup_slots(_source_row(source_id)),
                         "source": _source_out(_source_row(source_id))})


@router.put("/api/sd/lineups/{lineup_id}")
def sd_lineup_add(request: Request, lineup_id: str):
    row, no = _sd_row(request)
    if no:
        return no
    if not _SD_LINEUP.match(lineup_id):
        return _no("That is not a lineup.")
    # The name from the search that offered it, as Schedules Direct gave it.
    name = next((ln["name"] for _at, found in _HEADENDS.values() for ln in found
                 if ln["id"] == lineup_id), "")
    try:
        sd.add_lineup(row["id"], lineup_id, name)
    except sd_client.SdError as e:
        return _sd_error(e)
    return _sd_changed(row["id"])


@router.delete("/api/sd/lineups/{lineup_id}")
def sd_lineup_remove(request: Request, lineup_id: str):
    row, no = _sd_row(request)
    if no:
        return no
    if not _SD_LINEUP.match(lineup_id):
        return _no("That is not a lineup.")
    try:
        sd.remove_lineup(row["id"], lineup_id)
    except sd_client.SdError as e:
        return _sd_error(e)
    return _sd_changed(row["id"])


@router.post("/api/guide-sources/{source_id}")
def guide_source_edit(request: Request, source_id: int, name: str | None = Form(None),
                      enabled: str | None = Form(None), hours: str | None = Form(None),
                      offset_hours: str | None = Form(None),
                      location: str | None = Form(None)):
    if (no := _admin_only(request)):
        return no
    row = _source_row(source_id)
    if not row:
        return _no("No such guide source.", 404)
    sets = {}
    if name is not None:
        if not name.strip():
            return _no("A guide source needs a name.")
        sets["name"] = name.strip()[:80]
    if enabled is not None:
        if row["kind"] == "plex":
            return _no("Plex stays on. Turn it off in Settings, Channel sources, Plex server.")
        sets["enabled"] = 1 if enabled in ("1", "true", "on") else 0
    if row["kind"] == "xmltv":
        st = _settings_of(row)
        changed = False
        try:
            if hours is not None:
                st["hours"] = _int_in(hours, 1, 168, "Refresh hours")
            if offset_hours is not None:
                new = _int_in(offset_hours, -24, 24, "The time fix", 0)
                changed |= new != (st.get("offset_hours") or 0)
                st["offset_hours"] = new
        except ValueError as e:
            return _no(str(e))
        # Blank means keep the one we have.
        if location is not None and location.strip():
            try:
                xmltv.check(location)
            except xmltv.Failed as e:
                return _no(f"That guide could not be read: {e}.")
            st["location"] = location.strip()
            changed = True
        sets["settings"] = db.js(st)
        if changed or sets.get("enabled") == 1:
            sets["next_run_at"] = 0
    elif hours is not None or offset_hours is not None or location is not None:
        what = {"sd": "Schedules Direct", "hdhomerun": "The HDHomeRun guide"}.get(row["kind"], "Plex")
        return _no(f"{what} has no settings here.")
    if sets:
        with db.tx() as c:
            c.execute("UPDATE guide_sources SET " + ", ".join(f"{k} = ?" for k in sets)
                      + " WHERE id = ?", (*sets.values(), source_id))
            if "enabled" in sets:
                guide_index.rebuild_channel_genres(c)
        if "enabled" in sets:
            guide_index.bump_meta_version()
    return JSONResponse({"ok": True, "source": _source_out(_source_row(source_id))})


@router.post("/api/guide-sources/{source_id}/refresh")
def guide_source_refresh(request: Request, source_id: int):
    if (no := _admin_only(request)):
        return no
    row = _source_row(source_id)
    if not row:
        return _no("No such guide source.", 404)
    if not row["enabled"]:
        return _no("Turn this guide source on first.")
    cls = guides.KINDS.get(row["kind"])
    if cls is None or not cls().active(row):
        return _no("This guide is not active.")
    try:
        ok, detail = guides.refresh(source_id)
    except guides.Busy as e:
        return _no(str(e), 409)
    out = {"ok": ok, "detail": detail, "source": _source_out(_source_row(source_id))}
    if not ok:
        out["error"] = detail
    return JSONResponse(out)


# ---------- playlists ----------

_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,40}$")


def _playlist_row(pid: int):
    return db.one("SELECT * FROM playlists WHERE id = ?", (pid,))


def _header_names(row) -> list[str]:
    try:
        got = json.loads(row["headers"] or "{}")
    except ValueError:
        return []
    return sorted(got) if isinstance(got, dict) else []


def _playlist_out(r) -> dict:
    """Never the location, a header value or a stream link."""
    n = db.one("SELECT COUNT(*) AS total, COALESCE(SUM(enabled), 0) AS on_ FROM "
               "playlist_channels WHERE playlist_id = ?", (r["id"],))
    return {"id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]),
            "hours": r["hours"] or 24, "max_streams": r["max_streams"] or 1,
            "user_agent": r["user_agent"] or "", "header_names": _header_names(r),
            "number_start": r["number_start"], "number_from_name": bool(r["number_from_name"]),
            "ignore_tvg_chno": bool(r["ignore_tvg_chno"]),
            "last_ok_at": r["last_ok_at"], "last_error": r["last_error"],
            "channels": n["on_"], "total": n["total"],
            "live_buffer_seconds": (10 if r["live_buffer_seconds"] is None
                                    else int(r["live_buffer_seconds"]))}


def _headers_json(text: str) -> str:
    """'Name: value' lines as the JSON we keep. Raises ValueError."""
    got = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        if not sep or not _HEADER_NAME.match(name.strip()) or not value.strip():
            raise ValueError("A header looks like Name: value, one per line.")
        got[name.strip()] = value.strip()
    if len(got) > 20:
        raise ValueError("That is too many headers.")
    return json.dumps(got)


def _needs_positions(pid: int) -> bool:
    return bool(db.one("SELECT 1 FROM playlist_channels WHERE playlist_id = ? AND "
                       "enabled = 1 AND position IS NULL LIMIT 1", (pid,)))


# Playlists whose file order is waiting on a refresh that holds the run lock.
_fill_waiting: set[int] = set()
_fill_waiting_lock = threading.Lock()


def _fill_when_free(pid: int) -> None:
    """Waits for the run going now, then reads the playlist once, which puts
    its numbers in file order. A read the running refresh already made is
    not made again."""
    try:
        with guides.RUN_LOCK:
            with _fill_waiting_lock:
                _fill_waiting.discard(pid)
            if _playlist_row(pid) and _needs_positions(pid):
                playlist.refresh(pid)
    except Exception:
        log.exception("playlist %s: could not read its file order", pid)
    finally:
        with _fill_waiting_lock:
            _fill_waiting.discard(pid)


def _fill_positions(pid: int) -> None:
    """Counting from N goes in file order, which a playlist that was never
    read since this was added does not know yet: read it once first. When a
    refresh holds the lock, the read waits for it in the background and the
    order it was first read in stands until then. If it cannot be read, that
    order stays."""
    if not _needs_positions(pid):
        return
    if not guides.RUN_LOCK.acquire(blocking=False):
        with _fill_waiting_lock:
            if pid in _fill_waiting:
                return
            _fill_waiting.add(pid)
        log.info("playlist %s: a refresh is running, its file order is read after it", pid)
        threading.Thread(target=_fill_when_free, args=(pid,), daemon=True,
                         name=f"playlist-fill-{pid}").start()
        return
    try:
        playlist.refresh(pid)
    finally:
        guides.RUN_LOCK.release()


def _after_numbers(pid: int) -> None:
    """Numbers and the channel rows follow what is switched on."""
    playlist.assign_numbers(pid)
    playlist._write_channels(pid)
    try:
        linking.link_all()
    except Exception:
        log.exception("could not link channels")


def _bool(v: str) -> bool:
    return v in ("1", "true", "on")


@router.get("/api/playlists")
def playlists_list(request: Request):
    if (no := _admin_only(request)):
        return no
    return JSONResponse({"ok": True, "playlists": [
        _playlist_out(r) for r in db.query("SELECT * FROM playlists ORDER BY id")]})


@router.post("/api/playlists")
def playlist_add(request: Request, name: str = Form(""), location: str = Form(""),
                 hours: str = Form(""), max_streams: str = Form(""),
                 user_agent: str = Form(""), headers: str = Form(""),
                 number_start: str = Form(""), number_from_name: str = Form("0"),
                 ignore_tvg_chno: str = Form("0"),
                 live_buffer_seconds: str = Form("10")):
    if (no := _admin_only(request)):
        return no
    if not location.strip():
        return _no("A playlist needs a web address or a file path.")
    try:
        hrs = _int_in(hours, 1, 168, "Refresh hours", 24)
        streams = _int_in(max_streams, 1, 16, "Streams at once", 1)
        start = _int_in(number_start, 1, 99999, "The first number") if number_start.strip() else None
        hdrs = _headers_json(headers)
        buf = _int_in(live_buffer_seconds, 0, 30, "Live buffer", 10)
    except ValueError as e:
        return _no(str(e))
    if _bool(ignore_tvg_chno) and start is None:
        return _no("Say which number to start at.")
    name = name.strip()[:80] or "Playlist"
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO playlists (name, location, hours, max_streams, user_agent, headers, "
            "number_start, number_from_name, ignore_tvg_chno, live_buffer_seconds, "
            "added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, location.strip(), hrs, streams, user_agent.strip()[:200] or None, hdrs,
             start, 1 if _bool(number_from_name) else 0,
             1 if _bool(ignore_tvg_chno) else 0, buf, int(time.time()))).lastrowid
    if not guides.RUN_LOCK.acquire(blocking=False):
        _drop_playlist(pid)
        return _no("A guide refresh is already running", 409)
    try:
        got = playlist.refresh(pid)
    finally:
        guides.RUN_LOCK.release()
    if not got["ok"]:
        _drop_playlist(pid)
        return _no(f"That playlist could not be read: {got['error']}.")
    return JSONResponse({"ok": True, "entries": got["entries"], "big": got["big"],
                         "playlist": _playlist_out(_playlist_row(pid))})


def _drop_playlist(pid: int) -> None:
    """A playlist that never read: nothing of it stays."""
    with db.tx() as c:
        c.execute("DELETE FROM playlist_channels WHERE playlist_id = ?", (pid,))
        c.execute("DELETE FROM playlists WHERE id = ?", (pid,))
    playlist._sync_box(pid)
    playlist._write_channels(pid)


@router.post("/api/playlists/{pid}")
def playlist_edit(request: Request, pid: int, name: str | None = Form(None),
                  enabled: str | None = Form(None), hours: str | None = Form(None),
                  max_streams: str | None = Form(None), user_agent: str | None = Form(None),
                  headers: str | None = Form(None), clear_headers: str | None = Form(None),
                  number_start: str | None = Form(None),
                  number_from_name: str | None = Form(None),
                  ignore_tvg_chno: str | None = Form(None),
                  location: str | None = Form(None),
                  live_buffer_seconds: str | None = Form(None)):
    if (no := _admin_only(request)):
        return no
    row = _playlist_row(pid)
    if not row:
        return _no("No such playlist.", 404)
    sets = {}
    try:
        if name is not None:
            if not name.strip():
                return _no("A playlist needs a name.")
            sets["name"] = name.strip()[:80]
        if enabled is not None:
            sets["enabled"] = 1 if _bool(enabled) else 0
        if hours is not None:
            sets["hours"] = _int_in(hours, 1, 168, "Refresh hours")
        if max_streams is not None:
            sets["max_streams"] = _int_in(max_streams, 1, 16, "Streams at once")
        if user_agent is not None:
            sets["user_agent"] = user_agent.strip()[:200] or None
        # Blank keeps the headers we have; clear_headers drops them.
        if headers is not None and headers.strip():
            sets["headers"] = _headers_json(headers)
        elif clear_headers is not None and _bool(clear_headers):
            sets["headers"] = "{}"
        if number_start is not None:
            sets["number_start"] = (_int_in(number_start, 1, 99999, "The first number")
                                    if number_start.strip() else None)
        if number_from_name is not None:
            sets["number_from_name"] = 1 if _bool(number_from_name) else 0
        if ignore_tvg_chno is not None:
            sets["ignore_tvg_chno"] = 1 if _bool(ignore_tvg_chno) else 0
        if live_buffer_seconds is not None:
            sets["live_buffer_seconds"] = _int_in(live_buffer_seconds, 0, 30, "Live buffer")
    except ValueError as e:
        return _no(str(e))
    if sets.get("ignore_tvg_chno", row["ignore_tvg_chno"]) \
            and not sets.get("number_start", row["number_start"]):
        return _no("Say which number to start at.")
    new_loc = location.strip() if location is not None else ""
    if not (sets or new_loc):
        return JSONResponse({"ok": True, "playlist": _playlist_out(row)})
    if new_loc:
        # The new address is tried first. If it cannot be read, nothing at all
        # is saved: not the address, not the other fields.
        if not guides.RUN_LOCK.acquire(blocking=False):
            return _no("A guide refresh is already running", 409)
        try:
            with db.tx() as c:
                c.execute("UPDATE playlists SET location = ? WHERE id = ?", (new_loc, pid))
            got = playlist.refresh(pid)
            if not got["ok"]:
                with db.tx() as c:
                    c.execute("UPDATE playlists SET location = ?, last_error = ?, "
                              "last_ok_at = ? WHERE id = ?",
                              (row["location"], row["last_error"], row["last_ok_at"], pid))
                playlist._sync_box(pid)
                return _no(f"That playlist could not be read: {got['error']}.")
        finally:
            guides.RUN_LOCK.release()
    if sets:
        with db.tx() as c:
            c.execute("UPDATE playlists SET " + ", ".join(f"{k} = ?" for k in sets)
                      + " WHERE id = ?", (*sets.values(), pid))
    playlist._sync_box(pid)
    if sets.get("ignore_tvg_chno") or ("number_start" in sets and row["ignore_tvg_chno"]):
        _fill_positions(pid)
    if {"enabled", "number_start", "number_from_name", "ignore_tvg_chno"} & set(sets) or new_loc:
        _after_numbers(pid)
    elif "name" in sets:
        guide_index.bump_meta_version()
    return JSONResponse({"ok": True, "playlist": _playlist_out(_playlist_row(pid))})


@router.post("/api/playlists/{pid}/refresh")
def playlist_refresh(request: Request, pid: int):
    if (no := _admin_only(request)):
        return no
    row = _playlist_row(pid)
    if not row:
        return _no("No such playlist.", 404)
    if not row["enabled"]:
        return _no("Turn this playlist on first.")
    if not guides.RUN_LOCK.acquire(blocking=False):
        return _no("A guide refresh is already running", 409)
    try:
        got = playlist.refresh(pid)
    finally:
        guides.RUN_LOCK.release()
    out = {"ok": got["ok"], "playlist": _playlist_out(_playlist_row(pid))}
    if not got["ok"]:
        out["error"] = got["error"]
    return JSONResponse(out)


@router.get("/api/playlists/{pid}/groups")
def playlist_groups(request: Request, pid: int, group: str | None = None, q: str = ""):
    """The groups, and with ?group= the channels in one (a blank group is the
    channels with none). Never a stream link."""
    if (no := _admin_only(request)):
        return no
    if not _playlist_row(pid):
        return _no("No such playlist.", 404)
    if group is None:
        rows = db.query(
            "SELECT COALESCE(group_title, '') AS g, COUNT(*) AS total, "
            "COALESCE(SUM(enabled), 0) AS on_ FROM playlist_channels WHERE playlist_id = ? "
            "GROUP BY g ORDER BY ulower(g)", (pid,))
        return JSONResponse({"ok": True, "groups": [
            {"group": r["g"], "total": r["total"], "on": r["on_"]} for r in rows]})
    like = f"%{q.strip().lower()}%"
    rows = db.query(
        "SELECT id, name, vcn, user_number, number_clash, enabled FROM playlist_channels "
        "WHERE playlist_id = ? AND COALESCE(group_title, '') = ? AND ulower(COALESCE(name, '')) "
        "LIKE ? ORDER BY id LIMIT 201", (pid, group, like))
    return JSONResponse({"ok": True, "more": len(rows) > 200, "channels": [
        {"id": r["id"], "name": r["name"] or "", "number": r["vcn"] or "",
         "user_number": r["user_number"] or "", "clash": bool(r["number_clash"]),
         "enabled": bool(r["enabled"])} for r in rows[:200]]})


@router.post("/api/playlists/{pid}/groups")
def playlist_groups_set(request: Request, pid: int, group: str | None = Form(None),
                        entry: str | None = Form(None), enabled: str = Form("1")):
    """Turn a whole group, or one channel, on or off."""
    if (no := _admin_only(request)):
        return no
    if not _playlist_row(pid):
        return _no("No such playlist.", 404)
    on = 1 if _bool(enabled) else 0
    with db.tx() as c:
        if entry is not None:
            if not (entry.isascii() and entry.isdigit()):
                return _no("No such channel.", 404)
            cur = c.execute("UPDATE playlist_channels SET enabled = ? WHERE id = ? "
                            "AND playlist_id = ?", (on, int(entry), pid))
        elif group is not None:
            cur = c.execute("UPDATE playlist_channels SET enabled = ? WHERE playlist_id = ? "
                            "AND COALESCE(group_title, '') = ?", (on, pid, group))
        else:
            return _no("Say which group or channel.")
        if not cur.rowcount:
            return _no("No such channel.", 404)
    # Numbers are given again: a channel that comes back keeps its own when it
    # is still free, and one that goes frees its number.
    _after_numbers(pid)
    return JSONResponse({"ok": True, "playlist": _playlist_out(_playlist_row(pid))})


@router.get("/api/playlists/{pid}/remove-preview")
def playlist_preview(request: Request, pid: int):
    if (no := _admin_only(request)):
        return no
    row = _playlist_row(pid)
    if not row:
        return _no("No such playlist.", 404)
    return JSONResponse({"ok": True, **purge.playlist_preview(row)})


@router.delete("/api/playlists/{pid}")
def playlist_remove(request: Request, pid: int, confirm: str = Form("")):
    if (no := _admin_only(request)):
        return no
    row = _playlist_row(pid)
    if not row:
        return _no("No such playlist.", 404)
    if confirm != "1":
        return _no("Removing a playlist needs confirm=1.")
    if not guides.RUN_LOCK.acquire(blocking=False):
        return _no("A guide refresh is already running", 409)
    try:
        done = purge.purge_playlist(row)
    finally:
        guides.RUN_LOCK.release()
    return JSONResponse({"ok": True, **done})


@router.post("/api/prefer-kind")
def prefer_kind(request: Request, kind: str = Form("")):
    """Which tuner kind goes first when two carry a channel."""
    if (no := _admin_only(request)):
        return no
    if apply({"prefer_kind": kind}):
        return _no("Prefer hdhr, iptv or nothing.")
    return JSONResponse({"ok": True, "prefer_kind": db.get_setting("prefer_kind") or ""})


# ---------- channels ----------

_PREFER = ("", "hdhr", "iptv")
_NUMBER = re.compile(r"^[0-9]{1,5}(\.[0-9]{1,3})?$")


def _channel_out(r) -> dict:
    return {"vcn": r["vcn"], "title": r["title"] or "", "call_sign": r["call_sign"] or "",
            "user_number": r["user_number"] or r["entry_number"] or "",
            "hidden": bool(r["hidden"]),
            "iptv": r["made_by"] == "m3u", "clash": bool(r["clash"]),
            "favorite": bool(r["fav"]), "prefer": r["prefer"] or "",
            "guide_channel_id": r["guide_channel_id"], "guide_link_by": r["guide_link_by"],
            "guide_name": r["gname"], "guide_source": r["sname"],
            # A hand-set link to a row the feed dropped: still the link, but
            # the picker does not list that row, so it says so.
            "guide_stale": bool(r["gstale"]),
            # The Channels table shows each channel's logo and language too.
            "network": r["network"] or "",
            "language_detected": r["language"] or "",
            "language_override": r["language_override"] or "",
            "custom_logo": bool(r["custom_logo"] and os.path.exists(r["custom_logo"])),
            "has_logo": bool((r["custom_logo"] and os.path.exists(r["custom_logo"]))
                             or (r["logo_path"] and os.path.exists(r["logo_path"]))),
            "logo_v": r["custom_logo_at"] or r["logo_fetched_at"] or 0}


_CHANNEL_SQL = """SELECT c.*, g.name AS gname, g.stale AS gstale, s.name AS sname,
       EXISTS (SELECT 1 FROM favorite_channels f WHERE f.vcn = c.vcn) AS fav,
       (SELECT p.user_number FROM playlist_channels p WHERE p.vcn = c.vcn AND p.enabled = 1
        AND c.made_by = 'm3u' LIMIT 1) AS entry_number,
       EXISTS (SELECT 1 FROM playlist_channels p WHERE p.vcn = c.vcn AND p.enabled = 1
        AND p.number_clash = 1 AND c.made_by = 'm3u') AS clash
       FROM channels c LEFT JOIN guide_channels g ON g.id = c.guide_channel_id
       LEFT JOIN guide_sources s ON s.id = g.source_id"""


@router.get("/api/channels")
def channels_list(request: Request, q: str = "", limit: int = 200, offset: int = 0):
    if (no := _admin_only(request)):
        return no
    limit = max(1, min(limit, 500))
    where, args = " WHERE " + _LIVE, []
    if q.strip():
        like = f"%{q.strip().lower()}%"
        where += (" AND (ulower(c.title) LIKE ? OR ulower(c.call_sign) LIKE ? "
                  "OR c.vcn = ? OR c.user_number = ?)")
        args = [like, like, q.strip(), q.strip()]
    rows = db.query(_CHANNEL_SQL + where + " ORDER BY CAST(c.vcn AS REAL), c.vcn "
                    "LIMIT ? OFFSET ?", (*args, limit + 1, max(0, offset)))
    return JSONResponse({"ok": True, "more": len(rows) > limit,
                         "channels": [_channel_out(r) for r in rows[:limit]]})


def _playlist_number(vcn: str, number: str):
    """A playlist channel's own number lives on its entry. One an antenna
    channel holds is refused: that number cannot move."""
    if number:
        want = playlist._norm(number)
        for r in db.query("SELECT vcn, user_number FROM channels WHERE made_by IS NOT 'm3u'"):
            if want in (playlist._norm(r["vcn"]), playlist._norm(r["user_number"] or "")):
                return vcn, _no(f"Channel {want} is your antenna's.")
    entry = db.one("SELECT id, playlist_id FROM playlist_channels WHERE vcn = ? AND enabled = 1",
                   (vcn,))
    if not entry:
        return vcn, _no("No such channel.", 404)
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET user_number = ? WHERE id = ?",
                  (number or None, entry["id"]))
    _after_numbers(entry["playlist_id"])
    # The number may have moved the channel: answer for where it is now.
    return db.one("SELECT vcn FROM playlist_channels WHERE id = ?", (entry["id"],))["vcn"], None


@router.post("/api/channels/{vcn}")
def channel_edit(request: Request, vcn: str, number: str | None = Form(None),
                 hidden: str | None = Form(None), favorite: str | None = Form(None),
                 guide_channel_id: str | None = Form(None), prefer: str | None = Form(None)):
    if (no := _admin_only(request)):
        return no
    row = db.one("SELECT made_by FROM channels WHERE vcn = ?", (vcn,))
    if not row:
        return _no("No such channel.", 404)
    if row["made_by"] == "m3u" and db.one(
            "SELECT 1 FROM playlist_channels e JOIN playlists l ON l.id = e.playlist_id "
            "WHERE e.vcn = ? AND l.enabled = 0 AND NOT EXISTS (SELECT 1 FROM "
            "playlist_channels e2 JOIN playlists l2 ON l2.id = e2.playlist_id "
            "WHERE e2.vcn = e.vcn AND e2.enabled = 1 AND l2.enabled = 1)", (vcn,)):
        return _no("Turn on its playlist first.")
    sets = {}
    if number is not None:
        number = number.strip()
        if number and not _NUMBER.match(number):
            return _no("A channel number is digits, like 7 or 7.1.")
        if row["made_by"] == "m3u":
            vcn, no = _playlist_number(vcn, number)
            if no:
                return no
        else:
            sets["user_number"] = number or None
    if hidden is not None:
        sets["hidden"] = 1 if hidden in ("1", "true", "on") else 0
    if prefer is not None:
        if prefer not in _PREFER:
            return _no("Prefer hdhr, iptv or nothing.")
        sets["prefer"] = prefer or None
    link = None
    if guide_channel_id is not None:
        gid = guide_channel_id.strip()
        # "none" is the person's choice of no guide; blank goes back to automatic.
        if gid not in ("", "none"):
            if not (gid.isascii() and gid.isdigit()) or not db.one(
                    "SELECT 1 FROM guide_channels WHERE id = ?", (int(gid),)):
                return _no("No such guide channel.")
        link = gid
    changed_meta = bool(sets or favorite is not None)
    with db.tx() as c:
        if sets:
            c.execute("UPDATE channels SET " + ", ".join(f"{k} = ?" for k in sets)
                      + " WHERE vcn = ?", (*sets.values(), vcn))
        if favorite is not None:
            if favorite in ("1", "true", "on"):
                c.execute("INSERT OR IGNORE INTO favorite_channels (vcn, added_at) "
                          "VALUES (?, ?)", (vcn, int(time.time())))
            else:
                c.execute("DELETE FROM favorite_channels WHERE vcn = ?", (vcn,))
        if "hidden" in sets or favorite is not None or "user_number" in sets:
            guide_index.sync_channel_metadata(c, [vcn])
        if sets.get("hidden") == 1:
            c.execute("DELETE FROM channel_genres WHERE channel_vcn = ?", (vcn,))
        elif sets.get("hidden") == 0:
            guide_index.rebuild_channel_genres_for(c, [vcn])
    if changed_meta:
        guide_index.bump_meta_version()
    if link is not None:
        if link == "":
            with db.tx() as c:
                c.execute("UPDATE channels SET guide_channel_id = NULL, "
                          "guide_link_by = NULL WHERE vcn = ?", (vcn,))
            linking.link_all()
        else:
            linking.set_link(vcn, None if link == "none" else int(link))
        with db.tx() as c:
            guide_index.rebuild_channel_genres_for(c, [vcn])
        guide_index.bump_meta_version()
    row = db.one(_CHANNEL_SQL + " WHERE c.vcn = ?", (vcn,))
    return JSONResponse({"ok": True, "channel": _channel_out(row) if row else None})


@router.get("/api/guide-channels")
def guide_channels_list(request: Request, q: str = "", limit: int = 50):
    """What a channel can be linked to: the live guide channels of the sources
    that are on. A row the feed dropped (kept only for a hand-set link) or a row
    of a source that is off is the same set the link pass skips, so it is not
    offered here either."""
    if (no := _admin_only(request)):
        return no
    like = f"%{q.strip().lower()}%"
    rows = db.query(
        "SELECT g.id, g.name, g.callsign, g.ext_id, s.name AS sname FROM guide_channels g "
        "JOIN guide_sources s ON s.id = g.source_id WHERE s.kind != 'plex' AND "
        "s.enabled = 1 AND NOT ce_kind_off(s.kind) AND g.stale = 0 AND "
        "(ulower(g.name) LIKE ? OR ulower(g.callsign) LIKE ? OR ulower(g.ext_id) LIKE ?) "
        "ORDER BY g.name LIMIT ?", (like, like, like, max(1, min(limit, 200))))
    return JSONResponse({"ok": True, "channels": [
        {"id": r["id"], "name": r["name"] or r["ext_id"], "callsign": r["callsign"] or "",
         "source": r["sname"]} for r in rows]})


@router.get("/api/guide-sources/{source_id}/remove-preview")
def guide_source_preview(request: Request, source_id: int):
    if not _may_change(request):
        return _no("Only an administrator may change the guide sources.", 403)
    row = _source_row(source_id)
    if not row:
        return _no("No such guide source.", 404)
    if row["kind"] == "plex":
        return _no("Plex is removed in Settings, Channel sources, Plex server")
    return JSONResponse({"ok": True, **purge.preview(row)})


@router.delete("/api/guide-sources/{source_id}")
def guide_source_remove(request: Request, source_id: int, confirm: str = Form("")):
    if not _may_change(request):
        return _no("Only an administrator may change the guide sources.", 403)
    row = _source_row(source_id)
    if not row:
        return _no("No such guide source.", 404)
    if row["kind"] == "plex":
        return _no("Plex is removed in Settings, Channel sources, Plex server")
    if confirm != "1":
        return _no("Removing a guide source needs confirm=1.")
    try:
        done = purge.purge(row)
    except purge.Refused as e:
        return _no(str(e))
    return JSONResponse({"ok": True, **done})


@router.get("/api/recorder/status")
def recorder_status():
    """Everything the Recorder settings show: whether it can run and why not,
    what the tuner says, and the choices for the handover."""
    every = tuner.allowed_boxes()
    boxes = [b for b in every if not tunerbox.is_m3u(b)]
    listed = _box_list()
    out = {"ok": True, "plex": plex_set_up(), "plex_library": guides.plex_role() == "library",
           "available": recorder.available(),
           "why": recorder.why_unavailable(),
           "paused": db.get_setting("recorder_paused") == "1",
           "tuner": {"url": (boxes[0]["address"] if boxes else ""),
                     "typed": any(b["found_by"] == "typed" for b in boxes),
                     "boxes": listed},
           "library": {"mounted": bool(handover.LIB_DIR) and os.path.isdir(handover.LIB_DIR),
                       "path": handover.LIB_DIR, "folders": [], "sections": []},
           "handover_why": handover.why_unavailable() if recorder.available() else None}
    if every:
        try:
            out["tuner"]["total"] = tuner.total()
            out["tuner"]["free"] = tuner.free()
        except tuner.TunerError as e:
            out["tuner"]["error"] = str(e)
    if out["available"]:
        out["encoder"] = recorder.encoder()
    if out["library"]["mounted"]:
        try:
            out["library"]["folders"] = sorted(
                n for n in os.listdir(handover.LIB_DIR)
                if os.path.isdir(os.path.join(handover.LIB_DIR, n))
                and not n.startswith("."))
        except OSError as e:
            out["library"]["error"] = f"Cannot read {handover.LIB_DIR}: {e}"
    try:
        if guides.plex_connected():
            with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
                out["library"]["sections"] = [
                    {"key": str(d.get("key")), "title": d.get("title") or "",
                     "type": d.get("type") or "",
                     "paths": [p.get("path") for p in d.get("Location") or []]}
                    for d in plex.library_sections() if d.get("type") in ("show", "movie")]
    except Exception as e:
        out["library"]["plex_error"] = f"Could not ask Plex for its libraries: {e}"
    return JSONResponse(out)


def _writable(path: str) -> str:
    """Empty when a file can be made in the folder, else the reason it cannot."""
    if not os.path.isdir(path):
        return "That folder does not exist on this computer."
    try:
        fd, name = tempfile.mkstemp(dir=path, prefix=".couchelephant-check-")
    except OSError:
        return "CouchElephant cannot write to that folder."
    os.close(fd)
    try:
        os.remove(name)
    except OSError:
        return "CouchElephant can write there but cannot remove its test file."
    return ""


def _inside_mount(plex_path: str) -> str | None:
    """Where Plex's folder is under the library mount, as a name inside it.

    Plex and this container may see the disk at different places. Try the
    path's tail under the mount: /data/media/TV becomes TV, then media/TV,
    and the first one that is a folder wins.
    """
    parts = [p for p in plex_path.replace("\\", "/").split("/") if p]
    for i in range(len(parts) - 1, -1, -1):
        rel = "/".join(parts[i:])
        if os.path.isdir(os.path.join(handover.LIB_DIR, rel)):
            return rel
    return None


@router.get("/api/recorder/library-suggest")
def recorder_library_suggest():
    """The library folders Plex reports, and whether each can be written here."""
    if not guides.plex_connected():
        return JSONResponse({"ok": False, "error": "Plex is not set up."})
    try:
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sections = plex.library_sections()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"Could not ask Plex for its libraries: {e}"})
    out = []
    for d in sections:
        kind = {"show": "shows", "movie": "movies"}.get(d.get("type"))
        places = [p.get("path") for p in d.get("Location") or [] if p.get("path")]
        if not kind or not places:
            continue
        path, why = places[0], ""
        if handover.LIB_DIR:
            # The first place that maps into the mount, else the first one Plex lists.
            for p in places:
                rel = _inside_mount(p)
                if rel is not None:
                    path = rel
                    break
            else:
                why = "That folder does not exist on this computer."
            if not why:
                why = _writable(os.path.join(handover.LIB_DIR, path))
        else:
            for p in places:
                if os.path.isdir(p):
                    path = p
                    break
            why = _writable(path)
        out.append({"kind": kind, "section_id": str(d.get("key")),
                    "section": d.get("title") or "", "path": path,
                    "writable": not why, "why": why})
    return JSONResponse({"ok": True, "suggestions": out,
                         "user_advice": folders.user_advice()})


@router.post("/settings/sources")
def settings_sources(sportsdb_key: str = Form(""), tmdb_key: str = Form("")):
    """The two optional keys, on a route of their own.

    Not fields on `settings_save`: that one writes every Plex setting it is
    handed, so a form posting to it without carrying the server URL, the
    timezone and the rest as hidden fields would blank them.
    """
    apply({"sportsdb_key": sportsdb_key})
    # Masked on the way out, so a form echoing asterisks back must not be saved
    # over the real key. Same rule as `plex_token`.
    if tmdb_key.strip() and not tmdb_key.startswith("*"):
        db.set_setting("tmdb_key", tmdb_key.strip())
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/auth")
def settings_auth(request: Request, auth_mode: str = Form("none"),
                  cf_team_domain: str = Form(""), cf_aud: str = Form("")):
    """Change how, or whether, people sign in.

    Turning sign-in on with no accounts sends the next visitor to create one.
    Turning it off is deliberately allowed from inside: someone locked out of
    Cloudflare Access can still reach the box on the LAN and switch back.
    """
    mode = auth_mode if auth_mode in auth.MODES else "none"
    # While the way in is open, sign-in cannot be weakened under it.
    if exposure.away_on() and (mode == "none" or (
            mode == "local" and _away_blocker("local"))):
        return RedirectResponse(
            "/settings?autherror=" + urllib.parse.quote(
                "Turn off Allow access from outside your home network first."), status_code=303)
    if mode == "cloudflare":
        ok, detail = cf_access.check(cf_team_domain.strip(), cf_aud.strip())
        if not ok:
            return RedirectResponse(
                "/settings?autherror=" + urllib.parse.quote(detail), status_code=303)
    db.set_setting("cf_team_domain", cf_team_domain.strip())
    db.set_setting("cf_aud", cf_aud.strip())
    db.set_setting("auth_mode", mode)
    return RedirectResponse("/settings", status_code=303)


def _away_blocker(mode=None):
    """Why the switch may not turn on yet, or None. `mode` is the sign-in
    mode to judge, the current one by default."""
    mode = mode or auth.mode()
    if mode == "cloudflare":
        return None
    if mode == "none" or auth.user_count() == 0:
        return {"ok": False, "fix": "make_account",
                "error": "Create an account first. Access from outside your home needs a sign-in."}
    bare = [{"id": u["id"], "username": u["username"]}
            for u in auth.list_users() if not u["has_password"]]
    if bare:
        names = ", ".join(u["username"] for u in bare)
        return {"ok": False, "fix": "set_passwords", "users": bare,
                "error": f"Give a password to {names} first."}
    return None


@router.post("/settings/away")
def settings_away(on: str = Form("0")):
    """The Use away from home switch. It will not turn on while a way in
    from outside has no password."""
    if on != "1":
        db.set_setting("away_mode", "0")
        announce.refresh(retry=True)
        return {"ok": True}
    blocked = _away_blocker()
    if blocked:
        return blocked
    db.set_setting("away_mode", "1")
    announce.refresh(retry=True)
    return {"ok": True}


@router.post("/settings/away/domain")
def settings_away_domain(domain: str = Form("")):
    """The name to get a real certificate for. Saving starts the order in the
    background; the page asks /api/away/domain how it is going. Empty drops
    back to the own certificate. The retry button posts the same name."""
    if not domain.strip():
        db.set_setting("away_domain", "")
        acme_tls.drop_error()
        return {"ok": True}
    try:
        name = acme_tls.clean_domain(domain)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)})
    if not exposure.away_on():
        return JSONResponse({"ok": False,
                             "error": "Turn on Allow access from outside your home network first."})
    wait = acme_tls.too_soon(name)
    if wait:
        return JSONResponse({"ok": False, "error":
                             f"Let's Encrypt was asked a little while ago. Try again in "
                             f"{max(1, wait // 60)} minutes."})
    db.set_setting("away_domain", name)
    acme_tls.drop_error()
    acme_tls.start_in_background(name)
    return {"ok": True, "domain": name}


@router.post("/settings/away/proxies")
def settings_away_proxies(proxies: str = Form("")):
    """Trusted proxies: the addresses of a reverse proxy or tunnel that sits in
    front of this server. Only these may say who the real visitor is."""
    nets, error = exposure.parse_trusted(proxies)
    if error:
        return JSONResponse({"ok": False, "error": error})
    db.set_setting("trusted_proxies", ", ".join(p.strip() for p in proxies.split(",")
                                                if p.strip()))
    exposure.clear_forward()
    return {"ok": True, "count": len(nets)}


@router.get("/api/away/domain")
def away_domain_state():
    return acme_tls.status()


@router.post("/settings/away/account")
def settings_away_account(request: Request, username: str = Form(""), password: str = Form("")):
    """The fix for a switch with no sign-in: Local accounts on, and the first
    account made, with this browser signed in to it."""
    if auth.mode() == "cloudflare" or (auth.mode() == "local" and auth.user_count()):
        return JSONResponse({"ok": False, "error": "There is already a way to sign in."})
    try:
        uid = auth.create_user(username, password, role="admin")
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)})
    db.set_setting("auth_mode", "local")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(auth.SESSION_COOKIE, auth.create_session(uid), httponly=True,
                    samesite="lax", max_age=auth.SESSION_TTL, path="/",
                    secure=exposure.request_is_https(request))
    return resp


@router.post("/settings/away/password")
def settings_away_password(uid: int = Form(...), password: str = Form("")):
    """The fix for an account with no password. Only such an account: a
    password that exists is changed by its owner, not from here."""
    row = next((u for u in auth.list_users() if u["id"] == uid), None)
    if not row or row["has_password"]:
        return JSONResponse({"ok": False, "error": "That account is not waiting for a password."})
    try:
        auth.set_password(uid, password)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)})
    return {"ok": True}


def _encryption_item(request):
    st = acme_tls.status()
    https = request.url.scheme == "https"
    if st["state"] == "ok":
        return {"name": "Encryption", "ok": True,
                "say": f"The real certificate for {st['domain']} is valid until "
                       f"{st['until']}. It renews itself."}
    if st["state"] == "error":
        return {"name": "Encryption", "ok": False,
                "say": f"The certificate for {st['domain']} is not ready: "
                       f"{st['say']} Until then browsers will warn; the apps "
                       "still check this server's own certificate."}
    if https:
        return {"name": "Encryption", "ok": True,
                "say": "This connection is encrypted with this server's own "
                       "certificate. The apps check it, but browsers will warn. "
                       "Add a domain for a real one."}
    return {"name": "Encryption", "ok": False,
            "say": "This connection is not encrypted. Passwords cross the "
                   "internet in the clear until HTTPS is on."}


def _proxy_items():
    """A proxy nobody listed: its visitors are treated as outside."""
    peer = exposure.untrusted_forward()
    if not peer:
        return []
    return [{"name": "Proxy", "ok": False,
             "say": f"A request came through a proxy at {peer} that is not listed. "
                    "It was treated as coming from outside. If you trust that proxy, "
                    "add its address under Trusted proxies, just above."}]


@router.get("/api/away/check")
def away_check(request: Request):
    """What is safe and what is not, in plain words, for the self-check."""
    users = auth.list_users()
    mode = auth.mode()
    signin = mode == "cloudflare" or (mode == "local" and users
                                     and all(u["has_password"] for u in users))
    if mode == "cloudflare" and not (db.get_setting("trusted_proxies") or "").strip():
        settings_item = {"name": "Settings", "ok": False,
                         "say": "A Cloudflare tunnel on this network makes every visitor "
                                "look home. Add the tunnel's address under Trusted "
                                "proxies, just above."}
    else:
        settings_item = {"name": "Settings", "ok": True,
                         "say": "Settings and setup only open from your home network. "
                                "A paired TV can still change its own settings."}
    items = [
        {"name": "Sign-in", "ok": bool(signin),
         "say": "Everyone who comes from outside must sign in." if signin
         else "Someone from outside could get in without a password."},
        {"name": "Guessing", "ok": True,
         "say": "Five wrong passwords in ten minutes lock sign-in for a minute, "
                "then longer each time."},
        settings_item,
        {"name": "Paired devices", "ok": True,
         "say": "Paired TVs and phones keep working with their own keys."},
        _encryption_item(request),
        *_proxy_items(),
        {"name": "Router", "ok": False,
         "say": "Your router may send home devices through the internet address; "
                "they will be asked to sign in."},
    ]
    return {"items": items}


@router.post("/settings/users")
def settings_user_add(username: str = Form(""), password: str = Form(""),
                      role: str = Form("user")):
    """An administrator adds a person from the People tab."""
    if role not in ("admin", "user"):
        role = "user"
    try:
        uid = auth.create_user(username, password, role)
    except ValueError as e:
        msg = str(e)
        return JSONResponse({"ok": False, "error": msg[:1].upper() + msg[1:] + "."})
    return JSONResponse({"ok": True, "id": uid, "username": username.strip(), "role": role})


@router.post("/settings/users/{uid}")
def settings_user_edit(request: Request, uid: int, password: str = Form(""),
                       role: str = Form("")):
    """An administrator changes a user's password or access."""
    row = next((u for u in auth.list_users() if u["id"] == uid), None)
    if not row:
        return JSONResponse({"ok": False, "error": "That user no longer exists."})
    try:
        if role and role != row["role"]:
            auth.set_role(uid, role)
        if password:
            auth.set_password(uid, password)
            me = current_user(request)
            keep = request.cookies.get(auth.SESSION_COOKIE) if me and me["id"] == uid else None
            auth.drop_sessions(uid, keep)
    except ValueError as e:
        msg = str(e)
        return JSONResponse({"ok": False, "error": msg[:1].upper() + msg[1:] + "."})
    return JSONResponse({"ok": True, "role": role or row["role"]})


@router.post("/settings/users/{uid}/delete")
def settings_user_delete(request: Request, uid: int):
    me = current_user(request)
    if me and me["id"] == uid:
        return RedirectResponse(
            "/settings?autherror=" + urllib.parse.quote("you cannot delete your own account"),
            status_code=303)
    if exposure.away_on() and auth.mode() == "local" and auth.user_count() <= 1:
        return RedirectResponse(
            "/settings?autherror=" + urllib.parse.quote(
                "Turn off Allow access from outside your home network first."), status_code=303)
    auth.delete_user(uid)
    return RedirectResponse("/settings", status_code=303)


def _test_plex(url=None, token=None, timeout=None, role=None):
    """Check a server, and say something useful when it does not answer.

    Each step is separate so the reason names the step that failed. A single
    try around the lot can only ever report the last exception, which is how a
    bad token comes to read as "server unreachable".

    Candidate values can be passed in. First run does that rather than saving
    them, testing, and reverting, which left a window for the sync loop to run
    against half-entered credentials.
    """
    url = url if url is not None else db.get_setting("plex_url")
    token = token if token is not None else db.get_setting("plex_token")
    role = role or guides.plex_role() or "full"
    if not url:
        return False, "No server address set. Fill in the address above and save."
    if not token:
        return False, "No token set. Paste the token above and save."

    with Plex(url, token, timeout=timeout) as plex:
        return _probe(plex, url, need_dvr=role == "full")


def _probe(plex, url, need_dvr=True):
    try:
        info = plex.server_info()
    except PlexError as e:
        if getattr(e, "status", None) in (401, 403):
            return False, ("The server answered but rejected the token. Check the "
                           "PlexOnlineToken in Preferences.xml on the server.")
        return False, f"Could not reach {url}. {e}"
    except Exception as e:
        # Almost always a wrong host, a wrong port, or nothing listening.
        return False, (f"Could not reach {url}. {type(e).__name__}: {e}. "
                       "The address has to work from inside this container, so "
                       "127.0.0.1 only works if Plex runs in it too.")

    name = info.get("friendlyName") or "the server"
    version = info.get("version") or "unknown version"
    if not need_dvr:
        # Only recordings go to it, so its libraries are what matter, not a DVR.
        try:
            libs = [d for d in plex.library_sections() if d.get("type") in ("show", "movie")]
        except Exception as e:
            return False, (f"Reached {name} (Plex {version}), but could not read its "
                           f"libraries: {type(e).__name__}: {e}")
        if not libs:
            return False, (f"Reached {name} (Plex {version}), but it has no TV or movie "
                           "library. Add one in Plex first.")
        return True, (f"{name}, Plex {version}. "
                      f"{len(libs)} {'library' if len(libs) == 1 else 'libraries'}.")
    try:
        dvrs = plex.dvrs()
    except Exception as e:
        return False, (f"Reached {name} (Plex {version}), but could not read its "
                       f"DVRs: {type(e).__name__}: {e}")
    if not dvrs:
        return False, (f"Reached {name} (Plex {version}), but it has no DVR. "
                       "Add a tuner to Plex before CouchElephant can record.")

    lineup = dvrs[0].get("lineupTitle") or "a lineup"
    return True, (f"{name}, Plex {version}. "
                  f"{len(dvrs)} DVR{'' if len(dvrs) == 1 else 's'}, {lineup}.")


# ---------- sign in with Plex ----------

HELD_SECONDS = 20 * 60
_held = {}                      # pin id -> {"at", "expires", "token"}
_held_lock = threading.Lock()


def _prune(now):
    for k in [k for k, v in _held.items() if now - v["at"] > HELD_SECONDS]:
        del _held[k]


def _drop(pin):
    with _held_lock:
        _held.pop(pin, None)


def _mark_used(pin):
    """Keep the pin on record, without its token, so a late poll cannot
    take the token again."""
    with _held_lock:
        _held[pin] = {"at": time.time(), "expires": 0, "token": None, "used": True}


def _held_token(pin):
    with _held_lock:
        _prune(time.time())
        e = _held.get(pin)
        return e["token"] if e else None


async def _save_and_sync(url, token, timezone=None, preferred_language=None):
    """Save a tested server and start the first guide pull. First run and
    Sign in with Plex both end here."""
    first_run = not db.get_setting("plex_url")
    guides.save_plex(url, token, "full")
    if timezone is not None:
        db.set_setting("timezone", timezone)
    if preferred_language in language.LANGUAGES:
        db.set_setting("preferred_language", preferred_language)
    # Preview mode starts on for a new install. A configured one keeps its choice.
    if first_run:
        db.set_setting("dry_run", "1")
    # Plex is set in one step: that is the house set up.
    db.set_setting("setup_done", "1")
    # Pull the guide now rather than waiting for the loop's next turn. Without
    # this a new install lands on an empty grid and has no idea whether it is
    # broken or just early.
    asyncio.create_task(asyncio.to_thread(sync.full_sync))


@router.post("/settings/plex/signin")
def plex_signin_start():
    try:
        pin = plextv.create_pin()
    except plextv.PlexTvError as e:
        return JSONResponse({"ok": False, "detail": str(e)})
    now = time.time()
    with _held_lock:
        _prune(now)
        _held[pin.id] = {"at": now, "expires": pin.expires_at, "token": None}
    return {"ok": True, "pin": pin.id, "code": pin.code, "link": "https://plex.tv/link"}


@router.get("/settings/plex/signin/{pin}")
def plex_signin_poll(pin: int):
    now = time.time()
    token = _held_token(pin)
    if token is None:
        with _held_lock:
            e = _held.get(pin)
            if e is None:
                # Not a pin this install started. Never ask plex.tv about it.
                return {"ok": False, "state": "expired"}
            if e.get("used"):
                return {"ok": False, "state": "expired"}
            if e["expires"] <= now:
                del _held[pin]
                return {"ok": False, "state": "expired"}
        try:
            token = plextv.check_pin(pin)
        except plextv.PlexTvError as e:
            if e.status == 404:
                _drop(pin)
                return {"ok": False, "state": "expired"}
            return {"ok": False, "state": "error", "detail": str(e)}
        if token is None:
            return {"ok": True, "state": "waiting"}
        with _held_lock:
            _held[pin] = {"at": now, "expires": 0, "token": token}
    try:
        found = plextv.servers(token)
    except plextv.PlexTvError as e:
        return {"ok": False, "state": "error", "detail": str(e)}
    mine = [s for s in found if s.owned]
    out = {"ok": True, "state": "servers",
           "servers": [{"name": s.name, "id": s.client_id} for s in mine]}
    if not mine:
        out["detail"] = NOT_OWNED
    return out


NOT_OWNED = ("This Plex account does not own a server. Sign in with the account "
             "that runs your Plex server.")
RELAY_ONLY = ("Only Plex's relay answered. CouchElephant needs a direct address. "
              "Check that this computer can reach the Plex server, or enter it "
              "yourself.")

ADDRESS_TIMEOUT = 4.0       # per request to one address
USE_CAP = 10.0              # all addresses together


def _safe_test(url, token, role="full"):
    try:
        return _test_plex(url, token, ADDRESS_TIMEOUT, role)
    except Exception as e:
        return False, f"Could not reach {url}. {type(e).__name__}"


def _try_all(urls, token, role="full"):
    """Test every address at once and answer in the order given. The first
    that passes in that order wins, not the fastest, so a local address still
    beats a relay. One that has not answered by the cap counts as failed."""
    miss = "Could not reach {}. It did not answer in time."
    pool = cf.ThreadPoolExecutor(max_workers=max(1, len(urls)))
    futs = [pool.submit(_safe_test, u, token, role) for u in urls]
    deadline = time.monotonic() + USE_CAP

    def settled():
        # Every address before the first pass has answered, or all have.
        for f in futs:
            if not f.done():
                return False
            if f.result()[0]:
                return True
        return True

    try:
        while not settled() and time.monotonic() < deadline:
            cf.wait([f for f in futs if not f.done()],
                    timeout=max(0.0, deadline - time.monotonic()),
                    return_when=cf.FIRST_COMPLETED)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return [f.result() if f.done() else (False, miss.format(u))
            for u, f in zip(urls, futs)]


@router.post("/settings/plex/signin/{pin}/use")
async def plex_signin_use(pin: int, server: str = Form(""), timezone: str = Form(""),
                          preferred_language: str = Form(""), role: str = Form("")):
    library_only = role == "library"
    if library_only and (no := _library_refused()):
        return no
    token = _held_token(pin)
    if token is None:
        return JSONResponse({"ok": False, "tried": [],
                             "detail": "That sign-in has run out. Sign in again."})
    try:
        found = await asyncio.to_thread(plextv.servers, token)
    except plextv.PlexTvError as e:
        return JSONResponse({"ok": False, "tried": [], "detail": str(e)})
    chosen = next((s for s in found if s.owned and s.client_id == server), None)
    if chosen is None:
        return JSONResponse({"ok": False, "tried": [],
                             "detail": "Plex no longer lists that server."})
    urls, relay = _addresses(chosen.connections)
    results = await asyncio.to_thread(_try_all, urls, chosen.access_token,
                                      "library" if library_only else "full")
    answered_relay = False
    for url, (ok, detail) in zip(urls, results):
        if ok and url in relay:
            answered_relay = True      # reachable, but never saved
        elif ok and library_only:
            _save_library(url, chosen.access_token)
            _mark_used(pin)
            return JSONResponse({"ok": True, "detail": detail, "address": url})
        elif ok:
            await _save_and_sync(url, chosen.access_token,
                                 timezone if timezone in ZONES else None,
                                 preferred_language)
            _mark_used(pin)
            return JSONResponse({"ok": True, "detail": detail, "address": url})
    if answered_relay:
        return JSONResponse({"ok": False, "detail": RELAY_ONLY, "tried": urls})
    failures = [d for _, d in results]
    # Prefer a reason from a server that answered over "could not reach".
    why = next((d for d in failures if not d.startswith("Could not reach")),
               failures[0] if failures else "Plex lists no address for this server.")
    return JSONResponse({"ok": False, "detail": why, "tried": urls})


def _addresses(conns):
    """Every address to try, best first, and the set that are relays. A local
    plex.direct name is followed by the plain http address, because many home
    routers will not resolve plex.direct (DNS rebinding protection)."""
    urls, relay = [], set()
    for c in conns:
        u = c.uri.rstrip("/")
        if u and u not in urls:
            urls.append(u)
            if c.relay:
                relay.add(u)
        if c.local and not c.relay and c.address and c.port:
            host = f"[{c.address}]" if ":" in c.address else c.address
            plain = f"http://{host}:{c.port}"
            if plain not in urls:
                urls.append(plain)
    return urls, relay


# ---------- also send recordings to Plex (the library role) ----------

def _library_refused():
    """A Plex house already sends its recordings to Plex."""
    if plex_set_up():
        return JSONResponse({"ok": False, "detail": "This install already uses Plex "
                             "for its guide and recordings."}, status_code=409)
    return None


def _save_library(url, token):
    """Plex takes finished recordings and nothing else. No guide pull, no
    preview mode: neither means anything for this role."""
    guides.save_plex(url, token, "library")
    # Where Plex keeps each library, for the folder fix commands.
    folders.rescan_soon(rescan=False)


@router.post("/settings/plex-library")
async def settings_plex_library(on: str = Form("1"), plex_url: str = Form(""),
                                plex_token: str = Form("")):
    """Turn "Also send recordings to Plex" on with a server, or off. Off drops
    the server; recordings already in Plex stay there and new ones are filed
    in CouchElephant's own library again."""
    if (no := _library_refused()):
        return no
    if on not in ("1", "true", "on"):
        guides.forget_plex()
        return JSONResponse({"ok": True, "detail": "Recordings stay in CouchElephant now."})
    url = plex_url.strip().rstrip("/")
    token = plex_token.strip()
    if token.startswith("*"):
        token = db.get_setting("plex_token") or ""     # the dots: keep the saved one
    if not url or not token:
        return JSONResponse({"ok": False, "detail": "Both the address and the token are needed."})
    ok, detail = await asyncio.to_thread(_test_plex, url, token, None, "library")
    if not ok:
        return JSONResponse({"ok": False, "detail": detail})
    _save_library(url, token)
    return JSONResponse({"ok": True, "detail": detail})


@router.post("/settings/test")
def settings_test(request: Request):
    ok, detail = _test_plex()
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": ok, "detail": detail})
    prefix = "OK: " if ok else "FAILED: "
    return RedirectResponse("/settings?tested=" + urllib.parse.quote(prefix + detail),
                            status_code=303)


# What a browser will actually render, by the file's own first bytes rather
# than by the name it arrived under.
_IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)
_MAX_LOGO = 2 * 1024 * 1024


def _sniff_image(blob):
    for magic, kind in _IMAGE_MAGIC:
        if blob.startswith(magic):
            return kind
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "webp"
    return None


def _is_svg(blob):
    """SVG is refused, not accepted and then broken.

    It cannot be served as image/png, and serving an uploaded document as
    image/svg+xml runs any script inside it on this origin.
    """
    head = blob.lstrip()[:200].lower()
    return head.startswith(b"<?xml") or head.startswith(b"<svg") or b"<svg" in head


@router.post("/settings/channels/{vcn}/logo")
async def channel_logo_upload(vcn: str, logo: UploadFile = File(...)):
    """Use a logo of your own for this channel."""
    row = db.one("SELECT vcn, custom_logo FROM channels WHERE vcn = ?", (vcn,))
    if not row:
        return JSONResponse({"ok": False, "error": "unknown channel"}, status_code=404)
    blob = await logo.read()
    if not blob:
        return JSONResponse({"ok": False, "error": "that file is empty"}, status_code=400)
    if len(blob) > _MAX_LOGO:
        return JSONResponse({"ok": False, "error":
                             f"that file is {len(blob)//1024} KB. The limit is "
                             f"{_MAX_LOGO//1024} KB."}, status_code=400)
    # Trust the bytes, not the extension. A file named .png that is not one
    # would render as a broken image on every page that shows the channel.
    kind = _sniff_image(blob)
    if not kind:
        if _is_svg(blob):
            return JSONResponse({"ok": False, "error":
                                 "SVG cannot be used here. Save it as a PNG and "
                                 "upload that."}, status_code=400)
        return JSONResponse({"ok": False, "error":
                             "that is not an image file (PNG, JPEG, GIF or WebP)."},
                            status_code=400)

    os.makedirs(sync.LOGO_DIR, exist_ok=True)
    safe = "".join(c if (c.isalnum() and c.isascii()) or c in "._-" else "_" for c in vcn)
    path = os.path.join(sync.LOGO_DIR, f"custom-{safe}.{kind}")
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(blob)
    os.replace(tmp, path)
    # A different extension than last time leaves the old file behind.
    old = row["custom_logo"]
    if old and old != path and os.path.exists(old):
        try:
            os.remove(old)
        except OSError:
            pass
    with db.tx() as c:
        c.execute("UPDATE channels SET custom_logo = ?, custom_logo_at = ? WHERE vcn = ?",
                  (path, int(time.time()), vcn))
    return JSONResponse({"ok": True, "message": f"Logo set for {vcn}.",
                         "v": int(time.time())})


@router.post("/settings/channels/{vcn}/logo/reset")
def channel_logo_reset(vcn: str):
    """Go back to whatever the guide provides for this channel."""
    row = db.one("SELECT custom_logo FROM channels WHERE vcn = ?", (vcn,))
    if not row:
        return JSONResponse({"ok": False, "error": "unknown channel"}, status_code=404)
    if row["custom_logo"] and os.path.exists(row["custom_logo"]):
        try:
            os.remove(row["custom_logo"])
        except OSError:
            pass
    with db.tx() as c:
        c.execute("UPDATE channels SET custom_logo = NULL, custom_logo_at = NULL "
                  "WHERE vcn = ?", (vcn,))
    has = db.one("SELECT logo_path FROM channels WHERE vcn = ?", (vcn,))
    back = bool(has and has["logo_path"] and os.path.exists(has["logo_path"]))
    return JSONResponse({"ok": True, "v": int(time.time()),
                         "message": (f"{vcn} is back to the guide's logo." if back
                                     else f"{vcn} has no logo again. The guide offers none.")})


def set_channel_language(vcn: str, code: str) -> tuple[bool, str]:
    """Save a channel's language by hand. An empty code goes back to what was
    detected. Returns (ok, error)."""
    code = (code or "").strip().lower()
    if code and code not in language.LANGUAGES:
        return False, "That language is not on the list."
    if not db.one("SELECT 1 FROM channels WHERE vcn = ?", (vcn,)):
        return False, "No such channel."
    with db.tx() as c:
        c.execute("UPDATE channels SET language_override = ? WHERE vcn = ?",
                  (code or None, vcn))
    return True, ""


def channel_languages() -> list[dict]:
    """Every channel with the language it counts as, what was detected, and
    the person's own choice (empty when there is none)."""
    return [{"vcn": c["vcn"], "call_sign": c["call_sign"], "network": c["network"],
             "language": c["language"], "language_detected": c["language_detected"],
             "language_override": c["language_override"]} for c in _channel_rows()]


@router.get("/api/channels/languages")
def api_channel_languages():
    return {"ok": True, "preferred_language": passes.preferred_language(),
            "languages": [{"code": k, "name": v[0], "english": v[1]}
                          for k, v in language.LANGUAGES.items()],
            "channels": channel_languages()}


@router.post("/settings/channels/{vcn}/language")
def channel_language_set(vcn: str, language_override: str = Form("")):
    ok, why = set_channel_language(vcn, language_override)
    if not ok:
        return JSONResponse({"ok": False, "error": why}, status_code=400)
    row = next(c for c in _channel_rows() if c["vcn"] == vcn)
    return {"ok": True, "language": row["language"],
            "language_detected": row["language_detected"],
            "language_override": row["language_override"]}


@router.post("/settings/logos")
async def refetch_logos():
    """Force every channel logo to be downloaded again."""
    await asyncio.to_thread(sync.cache_logos, True)
    return RedirectResponse("/settings", status_code=303)


@router.get("/api/notices")
def api_notices():
    """What is wrong with Plex right now, and how long it has been wrong.

    Read by the badge on the sync button. A notice lives until the check that
    raised it passes again, so this list is the current truth rather than a
    log of things that once happened.
    """
    now = int(time.time())
    out = []
    for n in health.open_notices():
        out.append({
            "code": n["code"],
            "severity": n["severity"],
            "title": n["title"],
            "detail": n["detail"],
            "hint": n["hint"],
            "since": n["first_seen"],
            "age_seconds": max(0, now - (n["first_seen"] or now)),
        })
    return JSONResponse({"notices": out,
                         "bad": sum(1 for n in out if n["severity"] == "bad")})


@router.post("/sync")
async def sync_now():
    if guides.plex_set_up():
        await asyncio.to_thread(sync.full_sync)
    else:
        try:
            await asyncio.to_thread(guides.refresh_all)
        except guides.Busy as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=409)
    await asyncio.to_thread(passes.run_passes)
    return RedirectResponse("/", status_code=303)




# ---------- notifications ----------

@router.post("/settings/notify/save")
def notify_save(dest_id: str = Form(""), name: str = Form(""),
                kind: str = Form("discord"), webhook: str = Form(""),
                token: str = Form(""), chat_id: str = Form(""),
                remind_hours: str = Form("24"),
                events: list[str] = Form([])):
    """Create or update one destination.

    A masked secret is a form echoing back what it was shown, not a new value,
    so it is dropped rather than saved. Same rule as `plex_token`.
    """
    def real(v):
        v = (v or "").strip()
        return "" if v.startswith("*") else v
    try:
        notify.save_destination(
            dest_id=int(dest_id) if dest_id.strip() else None,
            name=name, kind=kind, events=events,
            remind_hours=int(remind_hours or 0),
            webhook=real(webhook), token=real(token),
            chat_id=(chat_id or "").strip())
    except ValueError as e:
        return RedirectResponse(
            "/settings?notified=" + urllib.parse.quote(str(e)), status_code=303)
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/notify/{dest_id}/delete")
def notify_delete(dest_id: int):
    notify.delete_destination(dest_id)
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/notify/{dest_id}/enabled")
def notify_enabled(dest_id: int, on: str = Form("1")):
    notify.set_enabled(dest_id, on == "1")
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/notify/{dest_id}/test")
def notify_test(dest_id: int):
    """Send a real message. Every integration like this needs one, and nobody
    trusts it without."""
    return RedirectResponse(
        "/settings?notified=" + urllib.parse.quote(notify.test(dest_id)),
        status_code=303)


@router.post("/settings/notify/chatid")
def notify_chatid(dest_id: str = Form(""), token: str = Form("")):
    """Find the Telegram chat id, so nobody hunts for a numeric one by hand.

    The token on the form may be masked, in which case the stored one is used.
    """
    tok = (token or "").strip()
    dest = notify.get_destination(int(dest_id)) if dest_id.strip() else None
    if not tok or tok.startswith("*"):
        tok = (dest or {}).get("token") or ""
    if not tok:
        return RedirectResponse(
            "/settings?notified=" + urllib.parse.quote(
                "Save the bot token first, then press this."), status_code=303)
    found = notify.find_chat_id(tok)
    if not found:
        return RedirectResponse(
            "/settings?notified=" + urllib.parse.quote(
                "Nothing yet. Send the bot a message, then press this again."),
            status_code=303)
    if dest:
        notify.save_destination(
            dest_id=dest["id"], name=dest["name"], kind=dest["kind"],
            events=notify.split_events(dest["events"]),
            remind_hours=dest["remind_hours"], chat_id=found)
    return RedirectResponse(
        "/settings?notified=" + urllib.parse.quote(f"Found chat {found}."),
        status_code=303)


# ---------- storage: where recordings go ----------

LOW_SPACE_BYTES = 50 * 1024 ** 3      # about two long games in HD


def _space(path: str) -> dict:
    try:
        u = shutil.disk_usage(path)
    except OSError:
        return {"free": None, "total": None, "low": False}
    return {"free": u.free, "total": u.total, "low": u.free < LOW_SPACE_BYTES}


def _on_a_mount(path: str) -> bool:
    """In Docker: True when the folder is on a disk the container was given,
    so what is written there outlives an update. Outside Docker, always True."""
    if not paths._in_container():
        return True
    p = os.path.realpath(path)
    while not os.path.exists(p):
        p = os.path.dirname(p)
    try:
        return os.stat(p).st_dev != os.stat("/").st_dev
    except OSError:
        return False


@router.get("/api/storage")
def storage_info():
    root = recorder.rec_root()
    lib = library.library_dir()
    return JSONResponse({
        "ok": True, "docker": paths._in_container(),
        "folder": root, "default": recorder.REC_DIR,
        "is_default": root == recorder.REC_DIR,
        "older": recorder.rec_roots()[1:],
        "writable": not _writable(root) if os.path.isdir(root) else False,
        "problem": recorder.why_unavailable(),
        "library": lib, "library_setting": db.get_setting("library_folder") or "",
        **_space(root)})


@router.get("/api/tv/storage")
def tv_storage():
    """How full the recordings disk is, for the bar the apps can show. Open to
    anyone signed in, so it names no folder."""
    off = {"show": False, "used_percent": 0, "free": 0, "total": 0, "low": False}
    root = recorder.rec_root()
    if db.get_setting("storage_bar") != "1" or not os.path.isdir(root):
        return off
    sp = _space(root)
    if not sp["total"]:
        return off
    used = round((sp["total"] - sp["free"]) * 100 / sp["total"])
    return {"show": True, "used_percent": used, "free": sp["free"],
            "total": sp["total"], "low": sp["low"]}


@router.get("/api/storage/biggest")
def storage_biggest():
    """The 20 largest recordings whose files are on CouchElephant's own
    recordings disk, biggest first: deleting one frees room on the disk the
    bar measures. One handed to Plex (its file is in Plex's library) or
    recorded by Plex is not here."""
    rows = db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' "
        "AND recorded_by = 'couchelephant' AND state IN ('finished', 'moving') "
        "AND COALESCE(bytes, 0) > 0 ORDER BY bytes DESC, id LIMIT 20")
    items = []
    for r in rows:
        if not plexrec.shown(r):
            continue
        big, small = _names(r["show_title"], r["title"], r["section"] == "sports")
        items.append({"id": r["id"], "title": big or "Recording", "subtitle": small,
                      "bytes": int(r["bytes"]), "begins_at": r["begins_at"],
                      # The very words the Recordings tab's delete says.
                      "delete_confirm": _delete_words(r, "couchelephant")["delete_confirm"]})
    return {"items": items}


@router.post("/api/storage/recordings")
def storage_set(folder: str = Form("")):
    """Pick where new recordings go. Blank puts them back in the install's own
    folder. What was recorded before stays where it is and still plays."""
    folder = folder.strip()
    old = recorder.rec_root()
    if not folder:
        folder = recorder.REC_DIR
    if not os.path.isabs(folder):
        return JSONResponse({"ok": False, "error": "Give the whole path, such as "
                             + ("D:\\Recordings." if os.name == "nt" else "/mnt/tv/recordings.")})
    folder = os.path.normpath(folder)
    if os.path.dirname(folder) == folder:
        return JSONResponse({"ok": False, "error": "Pick a folder, not the whole disk."})
    if not _on_a_mount(folder):
        return JSONResponse({"ok": False, "error":
                             "That folder is inside the container, so recordings there are lost "
                             "when it is updated. Pick a folder under one you mounted, such as "
                             + recorder.REC_DIR + "."})
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        return JSONResponse({"ok": False, "error": "CouchElephant cannot make that folder."})
    why = _writable(folder)
    if why:
        return JSONResponse({"ok": False, "error": why})
    if os.path.normpath(old) != folder:
        try:
            older = json.loads(db.get_setting("recordings_old_folders") or "[]")
        except ValueError:
            older = []
        older = [o for o in older if isinstance(o, str) and os.path.normpath(o) != folder]
        if os.path.normpath(old) != os.path.normpath(recorder.REC_DIR) and old not in older:
            older.insert(0, old)
        db.set_setting("recordings_old_folders", json.dumps(older))
    db.set_setting("recordings_folder", "" if folder == os.path.normpath(recorder.REC_DIR) else folder)
    return storage_info()


@router.get("/api/storage/browse")
def storage_browse(path: str = ""):
    """The folders inside one folder, for the picker. No path: where to start."""
    if not path:
        if os.name == "nt":
            import string
            drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.isdir(f"{d}:\\")]
            return JSONResponse({"ok": True, "path": "", "up": None, "folders": drives})
        path = recorder.rec_root() if os.path.isdir(recorder.rec_root()) else "/"
    path = os.path.normpath(path)
    try:
        names = sorted((n for n in os.listdir(path)
                        if not n.startswith(".") and os.path.isdir(os.path.join(path, n))),
                       key=str.lower)
    except OSError:
        return JSONResponse({"ok": False, "error": "CouchElephant cannot open that folder."})
    up = os.path.dirname(path)
    return JSONResponse({"ok": True, "path": path,
                         "up": None if up == path else up,
                         "folders": [os.path.join(path, n) for n in names[:500]],
                         **_space(path)})


@router.post("/settings/app-address")
def settings_app_address(address: str = Form("")):
    """The address the apps and the QR code use, when the one found is wrong."""
    address = address.strip()
    if address and (" " in address or len(address) > 200):
        return JSONResponse({"ok": False, "error": "Type an address such as 192.168.1.20 "
                             "or 192.168.1.20:8710."})
    db.set_setting("app_address", address)
    return JSONResponse({"ok": True})


@router.get("/api/server-log")
def server_log(lines: int = 300, download: int = 0):
    """The server's recent log, newest last, for Help and about."""
    from fastapi.responses import PlainTextResponse

    from .. import logring
    text = "\n".join(logring.recent(max_lines=max(10, min(lines, 5000)), max_age=7 * 86400))
    if download:
        return PlainTextResponse(text + "\n", headers={
            "Content-Disposition": 'attachment; filename="couchelephant-log.txt"'})
    return JSONResponse({"ok": True, "text": text})
