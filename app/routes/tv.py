"""What a television client reads: what is live, what was recorded, and the
video itself. The Apple TV app is the first reader, and the web page is the
second.

Everything here is JSON under /api/tv, and the viewing copies under /hls.
"""
import asyncio
import functools
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import time
import urllib.parse
import zoneinfo
from datetime import datetime

import anyio
import segno
from fastapi import APIRouter, Form, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)

from .. import (
    adrecon,
    adskip,
    announce,
    auth,
    db,
    demo,
    exposure,
    filters,
    handover,
    ondemand,
    passes,
    paths,
    plexrec,
    ratelimit,
    recart,
    recorder,
    sync,
    thumbs,
    tls,
    tuner,
)
from ..guides import HIDDEN_OFF, SHOWN, no_guide, plex_set_up, shown_ch
from ..guides import index as guide_index
from ..guides import query as guide_query
from ..guides import search as guide_search
from . import guide as guide_routes
from . import passes as pass_routes
from . import record
from ._shared import VERSION, _plex, current_user, page, plex_session

router = APIRouter()
log = logging.getLogger("couchelephant")

_SEGMENT = re.compile(r"seg[0-9]{5}\.ts")
_AT = re.compile(r"[0-9]{1,6}(\.[0-9]{1,3})?")
_EPOCH = re.compile(r"[0-9]{1,9}")
_UID = re.compile(r"^[0-9a-f]{32}$")
# A pairing code nobody approved is forgotten after this long.
PAIR_SECONDS = 600


# ---------- who is asking ----------

def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def device_for(request: Request):
    """The paired device this request carries a key for, or None."""
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        return None
    row = db.one("SELECT * FROM tv_devices WHERE key_hash = ? AND approved_at IS NOT NULL",
                 (_hash(header[7:].strip()),))
    if row and (row["last_seen"] or 0) < int(time.time()) - 300:
        try:
            with db.tx() as c:
                c.execute("UPDATE tv_devices SET last_seen = ? WHERE id = ?",
                          (int(time.time()), row["id"]))
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "locked" in msg or "busy" in msg:
                log.warning("device last_seen deferred: %s", e)
            else:
                raise
    return row


# ---------- a video address that carries its own pass ----------
#
# AirPlay video has the receiving TV fetch the stream itself, and it has no
# way to send the Authorization header the phone sends. So with sign-in on, a
# paired device that asks to play is given a playlist address with a pass in
# its path (/hlsk/<pass>/<uid>/master.m3u8). The segments are named relative
# to the playlist, so they carry the pass too.
#
# The pass is signed with a random secret that lives in its own file next to
# the database, never inside it, so a copy of the database or a backup cannot
# mint passes. The device's id and stored key hash are in the signed text. It
# stops working when the device is deleted, when the device gets a new key, or
# after 24 hours. Pairing again makes a NEW device and leaves the old one (and
# its passes) alone until an administrator deletes it.

STREAM_PASS_SECONDS = 24 * 3600
_secret_cache: dict = {}


class StreamSecretError(Exception):
    """The signing secret cannot be read or made."""


def _stream_secret() -> bytes:
    path = os.path.join(os.path.dirname(db.DB_PATH), "stream.secret")
    if _secret_cache.get("path") == path:
        return _secret_cache["key"]
    try:
        key = _read_secret(path)
        if len(key) < 32:
            # Made under a temporary name, then linked into place: the link
            # fails if another request got there first, and then everybody
            # reads that one file back and agrees on one key.
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f"{path}.{secrets.token_hex(6)}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(secrets.token_bytes(32))
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
            finally:
                os.unlink(tmp)
            key = _read_secret(path)
            if len(key) < 32:
                raise OSError("the secret file is too short")
    except OSError as e:
        log.error("The video pass secret %s cannot be read or made: %s. "
                  "AirPlay video is off until it can.", path, e)
        raise StreamSecretError(str(e)) from e
    _secret_cache.update(path=path, key=key)
    return key


def _read_secret(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return b""


def _stream_sig(dev_id: int, key_hash: str, uid: str, exp: int) -> str:
    text = f"{dev_id}.{key_hash}.{uid}.{exp}".encode()
    return hmac.new(_stream_secret(), text, "sha256").hexdigest()[:32]


def stream_pass(device, uid: str) -> str:
    exp = int(time.time()) + STREAM_PASS_SECONDS
    return f"{device['id']}.{exp}.{_stream_sig(device['id'], device['key_hash'], uid, exp)}"


def stream_pass_ok(token: str, uid: str) -> bool:
    try:
        dev_id, exp, sig = token.split(".")
        dev_id, exp = int(dev_id), int(exp)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    row = db.one("SELECT key_hash FROM tv_devices WHERE id = ? AND approved_at IS NOT NULL",
                 (dev_id,))
    if not (row and row["key_hash"]):
        return False
    try:
        return hmac.compare_digest(sig, _stream_sig(dev_id, row["key_hash"], uid, exp))
    except StreamSecretError:
        return False        # already logged; no pass can be checked, so none opens


_HLSK = re.compile(r"^/hlsk/([0-9]+\.[0-9]+\.[0-9a-f]{32})/([0-9a-f]{32})/[^/]+$")


def stream_path_ok(path: str) -> bool:
    """Is this /hlsk/ address one a good pass was made for."""
    m = _HLSK.match(path)
    return bool(m and stream_pass_ok(m.group(1), m.group(2)))


@router.get("/api/tv/hello")
def hello(request: Request):
    """The first thing a client asks. Open, so it can find out whether it has
    to pair before anything else will answer."""
    needs = auth.mode() != "none"
    dev = device_for(request)
    # `paired` is whether this television has a key, with sign-in on or off.
    # Every television gets one, because its own settings hang off it. With
    # sign-in off the key is handed over without anybody approving a code.
    out = {"ok": True, "name": "CouchElephant", "version": VERSION,
            "id": paths.install_id(),
            "pairing_required": needs,
            "paired": bool(dev),
            "can_delete": bool(dev and dev["allow_delete"]),
            "can_change_settings": bool(not needs or (dev and dev["allow_settings"])),
            "recorder": recorder.why_unavailable() is None,
            "plex": plex_set_up(),
            "recorder_note": recorder.why_unavailable()}
    if demo.enabled():
        # Only the public demo: the app shows an access code field instead of
        # the six letters to approve (app/demo.py, POST /api/tv/pair/code).
        out["code_signin"] = True
    return out


def _is_lan_host(host: str) -> bool:
    """A name or address a phone on the same network can reach."""
    host = (host or "").lower()
    if host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.version != 4 or ip.is_loopback:
        return False
    return ip.is_private or ip.is_link_local


def _machine_address():
    """This machine's best IPv4 for a phone: 192.168 first, then 10, then
    172.16/12, then anything else (a VPN address is the last resort)."""
    ips = [ipaddress.ip_address(socket.inet_ntoa(a)) for a in announce._addresses()]
    ips = [ip for ip in ips if not announce.is_bridge(str(ip))]

    def rank(ip):
        if ip in ipaddress.ip_network("192.168.0.0/16"):
            return 0
        if ip in ipaddress.ip_network("10.0.0.0/8"):
            return 1
        if ip in ipaddress.ip_network("172.16.0.0/12"):
            return 2
        return 3
    ips.sort(key=rank)             # stable: the list's own order breaks ties
    return str(ips[0]) if ips else None


def _split_address(text: str):
    """"192.168.1.20" or "192.168.1.20:8710" (a scheme or path is dropped)."""
    text = re.sub(r"^[a-z]+://", "", text.strip(), flags=re.I).split("/")[0]
    host, sep, port = text.rpartition(":")
    # A bare IPv6 address has colons of its own; only "[...]:port" has a port.
    if sep and port.isdigit() and host and (":" not in host or host.endswith("]")):
        return host, int(port)
    return text, None


def lan_url(request: Request):
    """Where a phone should reach this server, or None when there is no
    address it could use."""
    host = request.url.hostname or ""
    scheme = request.url.scheme
    if _is_lan_host(host) and not announce.is_bridge(host):
        # The port the browser used: the Host header's, else the scheme default.
        port = request.url.port
    else:
        # Reached by localhost or a public name: use this machine's own address
        # and the port this server is set to listen on.
        # COUCHELEPHANT_ADDRESS names it outright: the one way a container on
        # Docker's bridge can know the address the rest of the house uses.
        # Settings, Devices can name it too, and that wins.
        named = ((db.get_setting("app_address") or "").strip()
                 or os.environ.get("COUCHELEPHANT_ADDRESS", "").strip())
        host, port = _split_address(named) if named else (_machine_address(), None)
        if not host:
            return None
        port = port or paths.port()
        # The server's own port speaks both. Away on means the apps pin HTTPS.
        scheme = "https" if exposure.away_on() else "http"
    return f"{scheme}://{host}" + (f":{port}" if port else "")


def app_address(request: Request):
    """What a person types in the app: "192.168.1.20:8710", or the whole
    https:// address when away is on. None when there is no usable address."""
    url = lan_url(request)
    if url is None:
        return None
    return url[len("http://"):] if url.startswith("http://") else url


NO_ADDRESS = ("This server has no home network address the apps can use. "
              "Type its address in the app instead.")


QR_LOOK = {"dark": "#000", "light": "#fff"}


@router.get("/api/connect.svg")
def connect_svg(request: Request):
    """The QR code the apps scan to connect. Never carries a key or token."""
    url = lan_url(request)
    if url is None:
        return JSONResponse({"ok": False, "detail": NO_ADDRESS}, status_code=409)
    link = "couchelephant://connect?url=" + urllib.parse.quote(url, safe="")
    fp = tls.fingerprint_if_away()
    if fp:
        link += "&fp=" + fp
    svg = segno.make(link).svg_inline(**QR_LOOK)
    # A standalone SVG file needs its namespace; svg_inline leaves it out.
    svg = svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@router.post("/api/tv/pair")
def pair_start(request: Request, name: str = Form("Apple TV")):
    """A client asks to be let in. It shows the code; a person types the code
    into Settings. The key is handed over only to whoever holds the secret."""
    # From outside, every ask counts, so codes cannot be made by the thousand.
    if exposure.away_on() and not exposure.is_home(request):
        wait = ratelimit.reserve([ratelimit.addr_key(exposure.client_address(request))])
        if wait:
            return JSONResponse({"ok": False, "error": ratelimit.say(wait)},
                                status_code=429,
                                headers={"Retry-After": str(int(wait) + 1)})
    now = int(time.time())
    code = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(6))
    secret = secrets.token_urlsafe(24)
    with db.tx() as c:
        c.execute("DELETE FROM tv_devices WHERE approved_at IS NULL AND created_at < ?",
                  (now - PAIR_SECONDS,))
        # With sign-in off there is nobody to approve it and nothing to guard,
        # so it is let in as it asks.
        c.execute("INSERT INTO tv_devices (name, code, poll_hash, approved_at, created_at) "
                  "VALUES (?, ?, ?, ?, ?)",
                  (name[:60], code, _hash(secret),
                   now if auth.mode() == "none" and not demo.enabled() else None, now))
    return {"ok": True, "code": code, "secret": secret, "expires_in": PAIR_SECONDS}


@router.post("/api/tv/pair/poll")
def pair_poll(secret: str = Form(...)):
    """Has somebody approved the code yet. Answers the key exactly once."""
    row = db.one("SELECT * FROM tv_devices WHERE poll_hash = ?", (_hash(secret),))
    if not row:
        return JSONResponse({"ok": False, "error": "That code has expired. Start again."},
                            status_code=404)
    if not row["approved_at"]:
        return {"ok": True, "approved": False}
    key = secrets.token_urlsafe(32)
    with db.tx() as c:
        c.execute("UPDATE tv_devices SET key_hash = ?, poll_hash = NULL, code = NULL "
                  "WHERE id = ?", (_hash(key), row["id"]))
    return {"ok": True, "approved": True, "key": key}


# ---------- letting a device in, from Settings ----------

@router.get("/api/tv/devices")
def devices():
    now = int(time.time())
    rows = db.query(
        "SELECT id, name, code, approved_at, created_at, last_seen, allow_delete, "
        "allow_settings "
        "FROM tv_devices "
        "WHERE approved_at IS NOT NULL OR created_at > ? ORDER BY created_at DESC",
        (now - PAIR_SECONDS,))
    return {"ok": True, "devices": [dict(r) for r in rows]}


@router.post("/api/tv/devices/approve")
def device_approve(code: str = Form(...)):
    code = code.strip().upper()
    row = db.one("SELECT * FROM tv_devices WHERE code = ? AND approved_at IS NULL "
                 "AND created_at > ?", (code, int(time.time()) - PAIR_SECONDS))
    if not row:
        return JSONResponse({"ok": False, "error":
                             "No device is showing that code. Check it and try again."},
                            status_code=404)
    with db.tx() as c:
        c.execute("UPDATE tv_devices SET approved_at = ? WHERE id = ?",
                  (int(time.time()), row["id"]))
    return {"ok": True, "name": row["name"]}


@router.post("/api/tv/devices/{device_id}/settings")
def device_settings(device_id: int, allow_delete: str = Form(""),
                    allow_settings: str = Form("")):
    """What one television may do. Only what is sent is changed."""
    if not db.one("SELECT 1 FROM tv_devices WHERE id = ?", (device_id,)):
        return JSONResponse({"ok": False, "error": "That device is gone."},
                            status_code=404)
    with db.tx() as c:
        for col, sent in (("allow_delete", allow_delete), ("allow_settings", allow_settings)):
            if sent != "":
                c.execute(f"UPDATE tv_devices SET {col} = ? WHERE id = ?",
                          (1 if sent in ("1", "true", "on") else 0, device_id))
    return {"ok": True}


@router.post("/api/tv/devices/{device_id}/delete")
def device_delete(device_id: int):
    with db.tx() as c:
        c.execute("DELETE FROM tv_devices WHERE id = ?", (device_id,))
    return {"ok": True}


# ---------- shaping rows for a client ----------

def public_base_url(request: Request | None) -> str:
    """Base URL for client-facing links, honoring HTTPS reverse-proxy headers."""
    if request is None:
        return ""
    base = str(request.base_url).rstrip("/")
    if demo.enabled():
        return base
    if base.startswith("http://"):
        headers = request.headers
        xfp = (headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
        cfv = (headers.get("cf-visitor") or "").lower()
        fwd = (headers.get("forwarded") or "").lower()
        https_proxy = (
            xfp == "https"
            or '"https"' in cfv
            or "proto=https" in fwd
            or 'proto="https"' in fwd
        )
        if not https_proxy:
            netloc = (request.url.netloc or "").lower()
            if netloc:
                for hname in ("origin", "referer"):
                    val = (headers.get(hname) or "").strip()
                    if val.lower().startswith("https://"):
                        try:
                            if urllib.parse.urlsplit(val).netloc.lower() == netloc:
                                https_proxy = True
                                break
                        except ValueError:
                            pass
        if https_proxy:
            return "https://" + base[len("http://"):]
    return base


def _base(request: Request | None) -> str:
    # Worked out once per request: a list of thousands asks for it per row.
    state = getattr(request, "state", None)
    if state is None:
        return public_base_url(request)
    try:
        return state.ce_base
    except AttributeError:
        state.ce_base = public_base_url(request)
        return state.ce_base


def _art(program_guid, base=""):
    if not program_guid:
        return ""
    p = db.one("SELECT thumb, art FROM programs WHERE guid = ?", (program_guid,))
    return recart.shown(base, p["art"], p["thumb"]) if p else ""


def _art_of(request, rec):
    """The picture for a recording: always our own /api/tv/art/{uid} proxy when
    it has a uid, so CSP img-src 'self' never blocks external art URLs."""
    if rec["uid"]:
        return recart.art_url(_base(request), rec["uid"])
    return (_art(rec["program_guid"], _base(request))
            or (_art_on_now(rec["channel_vcn"], _base(request)) if rec["kind"] == "live" else ""))


def _art_on_now(vcn, base=""):
    """A live channel has no program of its own: the picture of what the
    guide says is on it now, so a card for it is not blank."""
    now = int(time.time())
    p = db.one("""SELECT p.art, p.thumb FROM airings a JOIN programs p ON p.guid = a.program_guid
                  WHERE a.channel_vcn = ? AND a.begins_at <= ? AND a.ends_at > ?
                  ORDER BY a.begins_at DESC LIMIT 1""", (vcn, now, now))
    return recart.shown(base, p["art"], p["thumb"]) if p else ""


def _channel_name(vcn):
    """A channel's name when the lineup no longer has it: what a recording
    kept, or at worst its number, never nothing."""
    ch = db.one("SELECT title FROM channels WHERE vcn = ?", (vcn,))
    if ch and ch["title"]:
        return ch["title"]
    r = db.one("SELECT channel_title FROM recordings WHERE channel_vcn = ? "
               "AND COALESCE(channel_title, '') != '' ORDER BY id DESC LIMIT 1", (vcn,))
    return r["channel_title"] if r else f"Channel {vcn}"


def _channel(request, vcn, title):
    # A list repeats the same few channels thousands of times: look each up once.
    seen = getattr(getattr(request, "state", None), "ce_channels", None)
    if seen is None:
        seen = {}
        if request is not None and hasattr(request, "state"):
            request.state.ce_channels = seen
    key = (vcn, title)
    if key not in seen:
        seen[key] = _channel_uncached(request, vcn, title)
    return dict(seen[key])


def _channel_uncached(request, vcn, title):
    has_logo = db.one("SELECT 1 FROM channels WHERE vcn = ? AND logo_path IS NOT NULL "
                      "AND logo_path != ''", (vcn,))
    return {"number": vcn, "name": title or _channel_name(vcn),
            "logo": f"{_base(request)}/logo/{vcn}" if has_logo else ""}


def _names(show, title, sport=False):
    """The big line and the small line.

    A series leads with its own name and puts the episode under it, because
    "Episode 4" says nothing in a grid. Sport is the other way round: the
    game is the name, and "NFL Football" is the small print.
    """
    if show and title and show != title:
        return (title, show) if sport else (show, title)
    return title or show or "", ""


def _sport_show(show) -> bool:
    """Is this a sports program, asked by its series name. For the rows that
    come from Plex's schedule, which do not carry the guide's section."""
    return bool(show and (db.one(
        "SELECT 1 FROM programs WHERE grandparent_title = ? AND section = 'sports' "
        "LIMIT 1", (show,)) or db.one(
        "SELECT 1 FROM recordings WHERE show_title = ? AND section = 'sports' "
        "LIMIT 1", (show,))))


def _plex_file_gone(rec, view) -> bool:
    """In Plex, no whole viewing copy of ours, and no file to make one from."""
    is_plex_in_plex = rec["recorded_by"] == "plex" and rec["state"] == "in_plex"
    return (rec["state"] == "in_plex"
            and (is_plex_in_plex or not view["complete"])
            and not ondemand.source_found(rec))


def _on_demand_seconds(rec, view, od) -> float | None:
    """How long a recording in Plex with no whole viewing copy plays for, when
    its stream is made on demand (ondemand.py): the length the stream lists
    when that is known, else the length it was recorded for. Nothing is probed
    here, a list of recordings must stay quick. `od` is the length the
    stream lists (recorder.od_seconds), or None."""
    is_plex_in_plex = rec["recorded_by"] == "plex" and rec["state"] == "in_plex"
    if rec["state"] != "in_plex" or (view["complete"] and not is_plex_in_plex):
        return None
    d = od
    if d is None and rec["plex_map"]:
        try:
            segs = json.loads(rec["plex_map"]).get("segments") or []
            if segs:
                d = float(segs[-1][1])
        except (ValueError, TypeError, IndexError):
            pass
    if d is None and rec["started_at"] and rec["ended_at"]:
        d = rec["ended_at"] - rec["started_at"]
    if d is None:
        d = (rec["ends_at"] or 0) - (rec["begins_at"] or 0)
    return float(d) if d and d > 0 else None


def _delete_words(rec, by: str) -> dict:
    """What the red question says, and the second button when there is one.
    A CouchElephant row keeps the words the pages build themselves."""
    if by != "plex":
        return {"delete_confirm": f"Deletes {rec['title'] or 'this recording'} for good.",
                "delete_in_plex_too": None}
    also = plexrec.flag("plexrec_delete_in_plex")
    if rec["state"] == "recording":
        return {"delete_confirm": "Stops and deletes it in Plex too." if also else
                "Removes it from CouchElephant. Plex is still recording it.",
                "delete_in_plex_too": None}
    if also:
        return {"delete_confirm": "Deletes it from CouchElephant and from Plex.",
                "delete_in_plex_too": None}
    return {"delete_confirm": "Removes it from CouchElephant. Plex still has it.",
            "delete_in_plex_too": "Delete in Plex too"}


def _epoch_str(rec) -> str | None:
    if not rec:
        return None
    epoch = int(rec["source_epoch"] or 0)
    if (rec["recorded_by"] or "couchelephant") == "plex" or epoch > 0:
        return str(epoch)
    return None


def _epoch_matches(row, e: str) -> bool:
    if e == "":
        return True
    if not _EPOCH.fullmatch(e) or not row:
        return False
    return int(e) == int(row["source_epoch"] or 0)


def recording_json(request: Request, rec) -> dict:
    # The folders are worked out once per request, not once per recording.
    roots = None
    req_state = getattr(request, "state", None)
    if req_state is not None:
        try:
            roots = req_state.ce_roots
        except AttributeError:
            roots = req_state.ce_roots = recorder.rec_roots()
    # A settled recording's copy does not change, and what it holds is kept
    # on the row. Only one still being made (or never summed up) is read.
    view = recorder.stored_view(rec)
    if view is not None:
        od = rec["od_seconds"]
    elif rec["state"] in recorder.SETTLED_STATES:
        gen, view, stamp, od = recorder.read_summary(rec["uid"], roots)
        unsaved = getattr(req_state, "ce_unsaved", None)
        if unsaved is not None:
            unsaved.append((rec["id"], rec["uid"], gen, view, stamp, od))
    else:
        # Still being made: only the playlist matters (no on-demand stream).
        view, od = recorder.view_info(rec["uid"], roots), None
    gone = _plex_file_gone(rec, view)
    on_demand = None if gone else _on_demand_seconds(rec, view, od)
    if on_demand:
        # Its stream lists every segment, so all of it can be reached at once.
        view = {**view, "seconds": on_demand, "complete": True}
    gaps = _gaps(rec)
    big, small = _names(rec["show_title"], rec["title"], rec["section"] == "sports")
    big = big or "Recording"
    state = rec["state"]
    by = rec["recorded_by"] or "couchelephant"
    # A Plex row whose file cannot be read here cannot play, and says why.
    cannot = by == "plex" and gone
    return {
        "id": rec["id"],
        "kind": rec["kind"],
        "state": state,
        # A live session's size: lines high, or None for the broadcast's own.
        "height": rec["live_height"],
        "recorded_by": by,
        "locked": cannot,
        **_delete_words(rec, by),
        "end_note": ("This recording was deleted in Plex."
                     if rec["plex_gone"] == "deleted" else
                     "Plex canceled this recording."
                     if rec["plex_gone"] == "canceled" else None),
        "title": big, "subtitle": small,
        "channel": (_channel(request, rec["channel_vcn"], rec["channel_title"])
                    if rec["channel_vcn"] or by != "plex"
                    else {"number": "", "name": rec["channel_title"] or "", "logo": ""}),
        "art": _art_of(request, rec),
        "begins_at": rec["begins_at"], "ends_at": rec["ends_at"],
        "started_at": rec["started_at"], "ended_at": rec["ended_at"],
        # How much there is to watch right now, which for a recording still
        # being made is less than how long it has been running.
        "seconds": round(view["seconds"], 1),
        "complete": view["complete"],
        "position": round(rec["position"] or 0, 1),
        # Watched through to the end, and how much disk it takes (not known
        # while it is still being made).
        "watched": bool(rec["watched_through_at"]),
        "bytes": None if state == "recording" else int(rec["bytes"] or 0),
        "playable": (recorder.live_ready(rec, view) or state in ("in_plex",)) and not gone,
        # The master playlist, which tells a player the captions are there.
        "playlist": (f"{_base(request)}/hls/{rec['uid']}/master.m3u8"
                     + (f"?e={epoch}" if (epoch := _epoch_str(rec)) else "")),
        "cut_playlist": (f"{_base(request)}/hls/{rec['plex_cut_uid']}/master.m3u8?start=0"
                         if rec["plex_switch_state"] == "held" and rec["plex_cut_uid"] else None),
        "epoch": rec["source_epoch"] or 0,
        "error": rec["error"] if state == "failed" else None,
        **(_source_wait(rec["id"]) if state == "recording" else
           {"source_wait": 0, "source_note": None}),
        # A finished recording that Plex has not been given yet, and why, and
        # how long until the automatic try. "Retry now" does not wait for it.
        "handover_error": rec["error"] if state == "finished" and rec["error"] else None,
        "retry_in": (max(0, (rec["tried_at"] or 0) + handover.RETRY_SECONDS - int(time.time()))
                     if state == "finished" and rec["error"] else None),
        # Sports overtime: how long a game ran past its padding, or why it
        # was not followed.
        "note": ("Can't play here: this recording's file is not in a folder "
                 "CouchElephant can read." if cannot else
                 "This recording's file is not in Plex's folder any more."
                 if gone else
                 "Plex canceled this"
                 if rec["plex_gone"] == "canceled" else
                 "Plex is recording. It plays here when Plex finishes."
                 if by == "plex" and state == "recording" and rec["plex_copy_state"] == "off" else
                 "Plex is recording, can't copy: disk full"
                 if by == "plex" and state == "recording" and rec["plex_copy_state"] == "no_room" else
                 "Plex is recording"
                 if by == "plex" and state == "recording" and rec["plex_copy_state"] == "waiting" else
                 rec["ot_note"] if rec["ot_state"] in ("in", "post") else None),
        # What a list of recordings sorts and filters by.
        "group": rec["show_title"] or rec["title"] or "",
        "category": _category(rec),
        # What the filter control reads: the Guide's genres, and the channel's
        # source, M3U group and star. "group" above is the show, so the
        # channel's group is "channel_group".
        "genres": _genres(rec),
        **_channel_facts(request, rec),
        "season": rec["season"], "episode": rec["episode"],
        "airing_id": rec["airing_id"],
        # The broadcast as the guide holds it now, or None once it has aged
        # out, so the apps offer Program details only when it would open.
        "guide_airing_id": _guide_airing(rec, request),
        # How long a player may stay paused on live TV before it carries on.
        "pause_limit": recorder.pause_limit() if rec["kind"] == "live" else None,
        # Holes in the recording from a tuner that stopped answering.
        "gaps": gaps,
        "gap_note": [f"{g['seconds']} seconds missing at {_clock(g['at'])}, "
                     "the tuner stopped answering" for g in gaps],
        # Which detector found its ad breaks ("ai", "standard", or None when
        # there are none), and why the last AI check failed, in plain words.
        "ads_found_by": _ads_found_by(rec["id"], request),
        "ads_ai_reason": _ads_ai_reason(rec),
    }


def _ads_ai_reason(rec):
    try:
        return rec["ads_ai_reason"] or None
    except (IndexError, KeyError):   # a row read without that column
        return None


def _ads_found_by(rec_id, request=None):
    # A list asks for all of its rows at once (_ads_found_by_all).
    known = getattr(getattr(request, "state", None), "ce_found_by", None)
    if known is not None:
        return known.get(rec_id)
    row = db.one("SELECT MAX(COALESCE(source, 'comskip') = 'ai') AS ai, COUNT(*) AS n "
                 "FROM ad_breaks WHERE recording_id = ?", (rec_id,))
    if not row or not row["n"]:
        return None
    return "ai" if row["ai"] else "standard"


def _ads_found_by_all(where: str) -> dict:
    """_ads_found_by for every recording `where` picks, in one question. A
    recording with some AI breaks says "ai"; where an AI piece failed, its
    standard breaks stay and the reason says so."""
    return {r["rid"]: ("ai" if r["ai"] else "standard") for r in db.query(
        "SELECT b.recording_id AS rid, MAX(COALESCE(b.source, 'comskip') = 'ai') AS ai "
        "FROM ad_breaks b WHERE b.recording_id IN (SELECT r.id FROM recordings r WHERE "
        + where + ") GROUP BY b.recording_id")}


def _guide_airing(rec, request=None):
    """The recording's broadcast in today's guide, if it is still there."""
    if not rec["channel_vcn"] or not rec["begins_at"]:
        return None
    # A list asked for all of its rows at once (_guide_airings).
    known = getattr(getattr(request, "state", None), "ce_guide", None)
    if known is not None and rec["id"] in known:
        return known[rec["id"]]
    # One question instead of three, because a list asks it once per row. It
    # is pass_routes._live_airing_id (the stored id if the guide still has it,
    # else the broadcast at that time on that channel) and then "is it shown".
    stored = rec["airing_id"]
    row = db.one(
        "SELECT a.id FROM airings a JOIN programs p ON p.guid = a.program_guid "
        "WHERE a.id = COALESCE("
        "(SELECT id FROM airings WHERE id = ?1), "
        "(SELECT id FROM airings WHERE channel_vcn = ?2 AND begins_at = ?3 LIMIT 1), ?1) "
        "AND " + SHOWN, (stored, rec["channel_vcn"], rec["begins_at"]))
    return row["id"] if row else None


def _guide_airings(where: str) -> dict:
    """_guide_airing for every recording `where` picks, in one question:
    {recording id: guide airing id or None}."""
    found = {r["rid"]: r["aid"] for r in db.query(
        "SELECT r.id AS rid, a.id AS aid FROM recordings r "
        "JOIN airings a ON a.id = COALESCE("
        "(SELECT id FROM airings WHERE id = r.airing_id), "
        "(SELECT id FROM airings WHERE channel_vcn = r.channel_vcn "
        "AND begins_at = r.begins_at LIMIT 1), r.airing_id) "
        "JOIN programs p ON p.guid = a.program_guid "
        "WHERE " + where + " AND " + SHOWN)}
    return {r["id"]: found.get(r["id"]) for r in db.query(
        "SELECT r.id FROM recordings r WHERE " + where)}


def _gaps(rec) -> list[dict]:
    if not rec["gaps"] or rec["gaps"] == "[]":
        return []
    try:
        return json.loads(rec["gaps"] or "[]")
    except ValueError:
        return []


def _clock(seconds: int) -> str:
    """h:mm:ss, the way a player shows a position."""
    h, rest = divmod(int(seconds), 3600)
    return f"{h}:{rest // 60:02d}:{rest % 60:02d}"


def _category(rec) -> str:
    """'movies', 'sports' or 'tv', which is all a filter needs to ask."""
    if rec["ptype"] == "movie":
        return "movies"
    return "sports" if rec["section"] == "sports" else "tv"


@functools.lru_cache(maxsize=4096)
def _raw_genre_mask(raw: str | None) -> int:
    return guide_index.normalize_genre_mask(raw)


def _genres(rec) -> list[str]:
    """The Guide's curated genres for a recording, in the Guide's order. A
    recording with no genre data still lands in Movies or Sports when it is
    one, so those two filters never miss it."""
    mask = _raw_genre_mask(rec["genres"])
    cat = _category(rec)
    if cat == "movies":
        mask |= 4
    elif cat == "sports":
        mask |= 1
    return guide_index.genre_names(mask)


def _channel_facts(request: Request, rec) -> dict:
    """Source, M3U group and star of the recording's channel. A list reads
    them for every row in one question; a single recording asks for itself."""
    vcn = rec["channel_vcn"]
    known = getattr(getattr(request, "state", None), "ce_chans", None)
    if known is not None:
        ch = known.get(vcn)
    else:
        ch = db.one("SELECT source_kind, playlist_id, group_title, is_favorite "
                    "FROM channels WHERE vcn = ?", (vcn,)) if vcn else None
    if not ch:
        return {"source": None, "channel_group": None, "favorite": False}
    m3u = ch["source_kind"] == "m3u"
    return {"source": (f"m3u:{ch['playlist_id']}" if m3u and ch["playlist_id"] is not None
                       else "antenna" if not m3u else None),
            "channel_group": (ch["group_title"] or None) if m3u else None,
            "favorite": bool(ch["is_favorite"])}


def _may_delete(request: Request) -> bool:
    """A television may delete only if its own setting says so. A person in
    the web app may if they could change that setting themselves."""
    dev = device_for(request)
    if dev:
        return bool(dev["allow_delete"])
    if auth.mode() == "none":
        return True
    user = current_user(request)
    return bool(user and user.get("role") == "admin")


def _may_change_delete(request: Request) -> bool:
    """Who may turn deleting on for a device. With no sign-in (the home
    default) any paired device may. With sign-in on, only an administrator
    who is signed in: a paired device's key alone is not enough, or any
    device could give itself the power."""
    if auth.mode() == "none":
        return True
    user = current_user(request)
    return bool(user and user.get("role") == "admin")


_DELETE_REFUSED = ("Sign-in is on for this server, so only a signed-in administrator "
                   "can allow deleting from a device. Ask an administrator to turn it "
                   "on, or sign in as one.")


@router.get("/api/tv/device/can-delete")
def device_can_delete(request: Request):
    """Whether this device may delete, and whether it may change that here."""
    dev = device_for(request)
    if not dev:
        return JSONResponse({"ok": False, "error": "This is not a paired device."},
                            status_code=401)
    return {"ok": True, "allowed": bool(dev["allow_delete"]),
            "can_change": _may_change_delete(request)}


@router.post("/api/tv/device/can-delete")
def device_set_can_delete(request: Request, allow: str = Form(...)):
    """A device sets its own delete permission, from its own Settings or from
    the Delete prompt. The check is here, not in the app."""
    dev = device_for(request)
    if not dev:
        return JSONResponse({"ok": False, "error": "This is not a paired device."},
                            status_code=401)
    if not _may_change_delete(request):
        return JSONResponse({"ok": False, "error": _DELETE_REFUSED}, status_code=403)
    on = 1 if allow.strip().lower() in ("1", "true", "on", "yes") else 0
    with db.tx() as c:
        c.execute("UPDATE tv_devices SET allow_delete = ? WHERE id = ?", (on, dev["id"]))
    return {"ok": True, "allowed": bool(on)}


def _plex_now(request, now):
    """What Plex is recording at this moment. Listed, never playable."""
    out = []
    for g in db.query(
            "SELECT * FROM plex_grabs WHERE begins_at <= ? AND ends_at > ? "
            "ORDER BY begins_at", (now, now)):
        if db.one("SELECT 1 FROM recordings WHERE plex_grab_id = ? AND recorded_by = 'plex'",
                  (g["id"],)):
            continue                    # it has a card of its own
        if db.one("SELECT 1 FROM plex_hidden WHERE key = ?", (f"grab:{g['id']}",)):
            continue
        ours = db.one("SELECT 1 FROM recordings WHERE channel_vcn = ? AND begins_at = ? "
                      "AND kind = 'recording' AND recorded_by = 'couchelephant'", (g["channel_vcn"], g["begins_at"]))
        if ours:
            continue
        ch = db.one("SELECT title FROM channels WHERE vcn = ?", (g["channel_vcn"],))
        big, small = _names(g["parent_title"], g["title"], _sport_show(g["parent_title"]))
        out.append({
            "id": f"plex:{g['id']}", "kind": "recording", "state": "recording",
            "recorded_by": "plex", "locked": True, "title": big, "subtitle": small,
            "channel": _channel(request, g["channel_vcn"], ch["title"] if ch else ""),
            "art": recart.art_url(_base(request), f"plex-{g['id']}"),
            "begins_at": g["begins_at"], "ends_at": g["ends_at"],
            "seconds": max(0, now - (g["begins_at"] or now)), "complete": False,
            "position": 0, "playable": False, "playlist": "",
            "note": "Cannot play while Plex is recording",
        })
    return out


_refused: dict = {"at": 0, "vcns": set()}


def _unwatchable() -> set:
    """Channels the tuner cannot give us, asked at most every ten minutes."""
    now = time.time()
    if now - _refused["at"] > 600:
        try:
            _refused["vcns"] = tuner.refused_channels()
        except tuner.TunerError:
            pass
        _refused["at"] = now
    return _refused["vcns"]


def _vcn_key(vcn):
    try:
        return float(vcn)
    except (TypeError, ValueError):
        return 1e9


def _on_now(request, now):
    skip = _unwatchable()
    rows = db.query(
        """SELECT a.channel_vcn, a.channel_title, a.begins_at, a.ends_at,
                  p.guid, p.title, p.grandparent_title, p.thumb, p.art, p.section
           FROM airings a JOIN programs p ON p.guid = a.program_guid
           WHERE a.begins_at <= ? AND a.ends_at > ? AND COALESCE(a.drm, 0) = 0
             AND """ + SHOWN,
        (now, now))
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: _vcn_key(r["channel_vcn"])):
        vcn = r["channel_vcn"]
        if vcn in seen or vcn in skip:
            continue
        seen.add(vcn)
        big, small = _names(r["grandparent_title"], r["title"], r["section"] == "sports")
        out.append({"channel": _channel(request, vcn, r["channel_title"]),
                    "title": big, "subtitle": small,
                    "art": recart.shown(_base(request), r["art"], r["thumb"]),
                    "begins_at": r["begins_at"], "ends_at": r["ends_at"]})
    return out


# ---------- the web page ----------

@router.get("/home", response_class=HTMLResponse)
def home_page(request: Request):
    """The first tab: the same three lists the television app opens on.

    It is what CouchElephant DVR has to show, so an install without it is sent
    to the guide, which is its first tab.
    """
    if not recorder.available():
        return RedirectResponse("/guide", status_code=303)
    return page(request, "home.html")


@router.get("/live")
def live_redirect():
    """This page was called Live TV, at this address, before it became Home."""
    return RedirectResponse("/home", status_code=301)


# ---------- the lists ----------

def _mine_unless_plex_shown() -> str:
    """A clause for a list: Plex's own rows only while they are followed."""
    return "" if plexrec.on() else "AND recorded_by = 'couchelephant' "


HOME_ROW = 10   # a home row shows this many, then a "See all" card


@router.get("/api/tv/home")
def home(request: Request):
    now = int(time.time())
    live = [recording_json(request, r) for r in db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' AND state = 'recording' "
        + _mine_unless_plex_shown() + "ORDER BY begins_at")
        if plexrec.shown(r)]
    # What "See all" opens lists no failed recording, so neither does this.
    recent = [recording_json(request, r) for r in db.query(
        "SELECT * FROM recordings WHERE kind = 'recording' "
        "AND state IN ('finished', 'moving', 'in_plex') "
        + _mine_unless_plex_shown() + "ORDER BY begins_at DESC LIMIT ?", (HOME_ROW + 1,))
        if plexrec.shown(r)]
    note = recorder.why_unavailable()
    on_now = _on_now(request, now) if note is None else []
    live_now = live + _plex_now(request, now)
    return {"ok": True, "now": now,
            "recorder": note is None, "recorder_note": note,
            "can_delete": _may_delete(request),
            # Ten a row; the extra one only tells us there is more to see.
            "live_now": live_now[:HOME_ROW], "live_now_more": len(live_now) > HOME_ROW,
            "recent": recent[:HOME_ROW], "recent_more": len(recent) > HOME_ROW,
            "on_now": on_now[:HOME_ROW], "on_now_more": len(on_now) > HOME_ROW}


@router.get("/api/tv/recordings/{rec_id}")
def recording(request: Request, rec_id: int):
    rec = recorder.get(rec_id)
    if not rec:
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    # A recording whose copy was tidied away gets a new one made on demand.
    if rec["state"] in ("finished", "moving", "in_plex"):
        recorder.ensure_view(rec, rec["plex_path"] if rec["state"] == "in_plex" else None)
    return {"ok": True, "recording": recording_json(request, rec)}


@router.get("/api/tv/recordings/{rec_id}/stream")
def recording_stream(request: Request, rec_id: int, cut: str = ""):
    """The playlist address to play this recording from, asked for when play
    starts. With sign-in on and a paired device it carries a pass (see above),
    so a TV that fetches the stream over AirPlay can open it."""
    rec = recorder.get(rec_id)
    if not rec:
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    want_cut = (cut in ("1", "true", "yes")
                and rec["plex_switch_state"] == "held" and rec["plex_cut_uid"])
    uid = rec["plex_cut_uid"] if want_cut else rec["uid"]
    ep = None if want_cut else _epoch_str(rec)
    suffix = "?start=0" if want_cut else (f"?e={ep}" if ep else "")
    url = f"{_base(request)}/hls/{uid}/master.m3u8{suffix}"
    if auth.mode() != "none":
        dev = device_for(request)
        if dev and dev["key_hash"]:
            try:
                url = f"{_base(request)}/hlsk/{stream_pass(dev, uid)}/{uid}/master.m3u8{suffix}"
            except StreamSecretError:
                return JSONResponse({"ok": False, "error":
                                     "AirPlay video is not available: the server cannot "
                                     "read its video pass secret. See the server log."},
                                    status_code=503)
    return {"ok": True, "playlist": url}


@router.get("/api/tv/recordings/{rec_id}/breaks")
def recording_breaks(rec_id: int):
    """Where the ads are, for a Skip button. A player asks again every half
    minute while `growing` is true, because breaks are added as they are found."""
    rec = recorder.get(rec_id)
    if not rec:
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    return adskip.breaks_for(rec)


_PICTURE = re.compile(r"^([0-9]{1,6})\.jpg$")


@router.get("/api/tv/recordings/{rec_id}/previews")
def recording_previews(rec_id: int):
    """The small pictures along a recording, for the preview over a scrub
    bar: how often there is one, how many there are so far, and where."""
    rec = recorder.get(rec_id)
    if not rec:
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    return thumbs.index(rec)


@router.get("/api/tv/recordings/{rec_id}/previews/{name}")
def recording_preview(rec_id: int, name: str):
    """One picture. Never made here: one that is not there yet is a 404."""
    m = _PICTURE.match(name)
    rec = recorder.get(rec_id) if m else None
    if not rec:
        return Response(status_code=404)
    path = thumbs.picture_path(rec["uid"], int(m.group(1)))
    if not os.path.isfile(path):
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    # A picture never changes; a new run of the copy gets new addresses (?r=).
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=86400"})


def _source_wait(rec_id: int) -> dict:
    """source_wait: seconds the channel's source has sent nothing (0 while
    it flows), and the words a player shows meanwhile. Players keep the
    stream open and pick it up again by themselves."""
    wait = recorder.source_wait(rec_id)
    return {"source_wait": wait, "source_note": recorder.SOURCE_WAIT_NOTE if wait else None}


@router.get("/api/tv/recordings/{rec_id}/now")
def recording_now(request: Request, rec_id: int, seconds: float = 0, live: int = 0):
    """What is on the screen at this point of a recording or a live channel:
    the guide's program on that channel at that moment. A live channel moves
    on to the next program while it plays, so the player asks each time."""
    rec = recorder.get(rec_id)
    if not rec:
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    own = rec
    start = rec["started_at"] or rec["starts_at"] or rec["begins_at"] or int(time.time())
    at_wall = start + max(0.0, seconds)
    at = int(at_wall)
    # Live TV, tuned by the viewer: the copy's own clock says what is on
    # screen. A recording of ours a live tune joined (live=1) counts too; a
    # Plex recording has no copy of ours to read.
    runs = None
    if rec["kind"] == "live" or (live and rec["kind"] == "recording"
                                 and rec["state"] == "recording"
                                 and (rec["recorded_by"] or "couchelephant") == "couchelephant"):
        runs = recorder.copy_wall_map(rec["uid"])
        if runs:
            at_wall = _wall_at(runs, max(0.0, seconds))
            at = int(at_wall)
    # A game in overtime is still the game, whatever the guide put next.
    game = db.one(
        "SELECT * FROM recordings WHERE kind = 'recording' AND channel_vcn = ? "
        "AND (ot_state = 'in' OR (ot_state = 'post' AND stops_at > ot_base)) "
        "AND ends_at <= ? AND stops_at > ? "
        "ORDER BY id = ? DESC LIMIT 1", (rec["channel_vcn"], at, at, rec["id"]))
    a = None if game else db.one(
        """SELECT a.begins_at, a.ends_at, a.program_guid, p.title, p.grandparent_title,
                  p.summary, p.section, p.season, p.episode, p.year, p.content_rating
           FROM airings a JOIN programs p ON p.guid = a.program_guid
           WHERE a.channel_vcn = ? AND a.begins_at <= ? AND a.ends_at > ?
             AND """ + HIDDEN_OFF + """
           ORDER BY a.begins_at DESC LIMIT 1""", (rec["channel_vcn"], at, at))
    # In the padding before or after a recording this finds the neighbor,
    # which is what is on screen then.
    if a:
        big, small = _names(a["grandparent_title"], a["title"], a["section"] == "sports")
        prog = {"title": big, "subtitle": small, "summary": a["summary"] or "",
                "begins_at": a["begins_at"], "ends_at": a["ends_at"],
                "season": a["season"], "episode": a["episode"], "year": a["year"],
                "rating": a["content_rating"] or ""}
    else:
        # The guide has forgotten it, which it does once a program has
        # aired, or the game ran past it. The recording kept its own name and
        # description.
        rec = game or rec
        big, small = _names(rec["show_title"], rec["title"], rec["section"] == "sports")
        p = db.one("SELECT summary, content_rating FROM programs WHERE guid = ?",
                   (rec["program_guid"],)) if rec["program_guid"] else None
        prog = {"title": big, "subtitle": small,
                "summary": rec["summary"] or (p["summary"] if p else "") or "",
                "begins_at": rec["begins_at"], "ends_at": rec["ends_at"],
                "season": rec["season"], "episode": rec["episode"], "year": rec["year"],
                "rating": rec["content_rating"] or (p["content_rating"] if p else "") or ""}
    prog["channel"] = _channel(request, rec["channel_vcn"], rec["channel_title"])
    out = {"ok": True, "program": prog, **_source_wait(rec_id)}
    if runs is not None:
        out["scrub"] = _live_scrub(runs, at_wall, prog["title"], a, game, own)
    return out


def _wall_at(runs: list[dict], seconds: float) -> float:
    """The wall clock at a player position, by the copy's own runs; a position
    in a hole or past the ends takes the nearest run's line."""
    best, dist = runs[-1], float("inf")
    for r in runs:
        lo, hi = r["player"]
        d = 0.0 if lo <= seconds <= hi else min(abs(seconds - lo), abs(seconds - hi))
        if d < dist:
            best, dist = r, d
    return best["wall"][0] + (seconds - best["player"][0])


def _recording_window(rec, runs: list[dict]):
    """A recording of ours is one piece with its padding: the bar spans from
    where the copy really began to the booked end, whatever the guide has on
    either side. None for a live tune, which follows the program."""
    if rec["kind"] != "recording":
        return None
    begins = int(rec["started_at"] or rec["starts_at"] or rec["begins_at"] or 0)
    ends = int(rec["stops_at"] or rec["ends_at"] or 0)
    if runs:
        ends = max(ends, int(runs[-1]["wall"][1] + 0.999))
    return (begins, ends) if begins and ends > begins else None


def _live_scrub(runs: list[dict], at: float, title: str, airing, game, own=None) -> dict:
    """The bottom bar of live TV: the program's own window, where the player
    is inside it, and which slices the live copy really holds. Every number
    but the epoch ones is seconds from the program's start. Player time maps
    to the program by `player_offset` (the newest unbroken run), or exactly by
    `player_captured`, which pairs with `captured` one to one."""
    window = _recording_window(own, runs) if own is not None else None
    if window:
        (begins, ends), fallback = window, False
        title = _names(own["show_title"], own["title"], own["section"] == "sports")[0] or title
    elif airing:
        begins, ends, fallback = int(airing["begins_at"]), int(airing["ends_at"]), False
    elif game:
        # A game running past the guide stays one program until it ends.
        begins, ends, fallback = int(game["begins_at"]), max(int(game["ends_at"]), int(runs[-1]["wall"][1] + 0.999) if runs else int(at)), False
    elif runs:
        # No guide data: the window is the time spent on the channel.
        begins, ends, fallback = int(runs[0]["wall"][0]), int(runs[-1]["wall"][1] + 0.999), True
    else:
        begins, ends, fallback = int(at), int(at) + 1, True
    length = ends - begins
    captured, player = [], []
    for r in runs:
        w0, w1 = r["wall"]
        p0 = r["player"][0]
        lo, hi = max(0.0, w0 - begins), min(float(length), w1 - begins)
        if hi - lo >= 0.05:
            captured.append([round(lo, 1), round(hi, 1)])
            player.append([round(p0 + (lo - (w0 - begins)), 1),
                           round(p0 + (hi - (w0 - begins)), 1)])
    zero = (runs[-1]["wall"][0] - runs[-1]["player"][0]) if runs else at
    return {
        "fallback": fallback,
        "title": title,
        "begins_at": begins, "ends_at": ends, "duration": length,
        "position": round(min(max(0.0, at - begins), float(length)), 1),
        "player_offset": round(zero - begins, 1),
        "started_at": int(zero),
        "captured": captured,
        "player_captured": player,
        "live_edge": round(min(max(0.0, (runs[-1]["wall"][1] if runs else at) - begins),
                               float(length)), 1),
    }


def _recon_client_key(request: Request) -> str:
    raw = (request.headers.get("x-device-key") or "").strip()
    if not raw:
        hdr = request.headers.get("authorization") or ""
        if hdr.lower().startswith("bearer "):
            raw = hdr[7:].strip()
    if raw:
        return "dev:" + _hash(raw)[:16]
    tok = request.cookies.get(auth.SESSION_COOKIE) or ""
    if tok:
        return "web:" + _hash(tok)[:16]
    return "web" if "mozilla" in (request.headers.get("user-agent") or "").lower() else "default"


@router.post("/api/tv/recordings/{rec_id}/position")
def position(rec_id: str, request: Request, seconds: float = Form(...), cut: str = Form(""),
             uid: str = Form(""), epoch: int = Form(-1), event: str = Form("")):
    """Where the player is. Also how the app knows somebody is watching, which
    is what holds a finished recording back from being moved to Plex.
    Cut-version playback stores no resume position."""
    if not rec_id.isdigit():
        if _UID.match(rec_id) and db.one(
                "SELECT 1 FROM recordings WHERE plex_cut_uid = ?", (rec_id,)):
            from ..plexrec import tidy
            tidy.mark_cut_played(rec_id)
            return {"ok": True}
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    rid = int(rec_id)
    rec = recorder.get(rid)
    if not rec:
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    if cut in ("1", "true", "yes") or (uid and uid == rec["plex_cut_uid"]):
        if rec["plex_cut_uid"]:
            from ..plexrec import tidy
            tidy.mark_cut_played(rec["plex_cut_uid"])
        return {"ok": True}
    ev = event.strip()
    ckey = _recon_client_key(request)
    if epoch >= 0:
        from ..plexrec import switch
        pending = switch.pending_for(rec, epoch, seconds)
        mapped = switch.position_in(rec, seconds, epoch)
        recorder.watching(rid, mapped)
        try:
            adrecon.observe_position(rid, mapped, event=ev, client_key=ckey)
        except Exception:
            pass
        if pending is not None:
            return {"ok": True, "switch": pending}
        return {"ok": True}
    recorder.watching(rid, seconds)
    try:
        adrecon.observe_position(rid, seconds, event=ev, client_key=ckey)
    except Exception:
        pass
    return {"ok": True}


# ---------- the guide, for a television ----------

GUIDE_HOURS = 24


def _booked_slots(now):
    """Every broadcast set to record or recording, by slot, and who has it."""
    out = {}
    for r in db.query("SELECT channel_vcn, begins_at FROM plex_grabs "
                      "WHERE status IN ('scheduled', 'inprogress') AND ends_at > ?", (now,)):
        out[(r["channel_vcn"], r["begins_at"])] = "plex"
    for r in db.query("SELECT channel_vcn, begins_at FROM recordings WHERE kind = 'recording' "
                      "AND recorded_by = 'couchelephant' AND state IN ('scheduled', 'recording')"):
        out[(r["channel_vcn"], r["begins_at"])] = "couchelephant"
    return out


_PAGED_GUIDE_PARAMS = (
    "paged",
    "limit",
    "cursor",
    "anchor",
    "vcns",
    "source",
    "category",
    "category_kind",
    "favorites",
)


@router.get("/api/tv/guide/meta")
def tv_guide_meta(source: str = "all"):
    """Available guide sources, curated genres, IPTV groups, and time bounds."""
    return guide_query.guide_meta(source=source)


@router.get("/api/tv/guide/groups")
def tv_guide_groups(source: str = "all", q: str = "", limit: int = 100):
    """Searchable IPTV group list for large playlists."""
    return guide_query.guide_groups(source=source, q=q, limit=limit)


@router.get("/api/tv/guide/facets")
def tv_guide_facets():
    """Secondary airing facets (Kind, Genres, Teams) for paired TV and mobile clients."""
    return filters.facets()


@router.get("/api/tv/guide/jump")
def tv_guide_jump(
    request: Request,
    vcn: str = "",
    position: str = "",
    fraction: float | None = None,
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: int = 0,
    start: int | None = None,
    hours: int = 6,
    limit: int = 60,
    f: str = "",
    x: str = "",
):
    """Resolve a channel number or relative position and return a guide window."""
    status, payload = guide_query.guide_jump(
        vcn,
        position=position,
        fraction=fraction,
        base_url=_base(request),
        source=source,
        category=category,
        category_kind=category_kind,
        favorites=favorites,
        start=start,
        hours=hours,
        limit=limit,
        f=f,
        x=x,
        unwatchable=_unwatchable(),
    )
    if status != 200:
        return JSONResponse(payload, status_code=status)
    return payload


@router.get("/api/tv/guide")
def tv_guide(
    request: Request,
    hours: int = GUIDE_HOURS,
    tab: str = "",
    paged: int = 0,
    limit: int = 60,
    cursor: str = "",
    direction: str = "after",
    anchor: str = "",
    vcns: str = "",
    start: int | None = None,
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: int = 0,
    f: str = "",
    x: str = "",
):
    """The grid: keyset-paginated when pagination/filter params are passed,
    else legacy unpaged window capped at 500 channels."""
    qp = request.query_params
    is_paged = paged == 1 or any(
        k in qp for k in _PAGED_GUIDE_PARAMS if k != "paged"
    )
    if is_paged:
        page_hours = int(qp["hours"]) if "hours" in qp else 6
        try:
            return guide_query.guide_page(
                base_url=_base(request),
                limit=limit,
                cursor=cursor,
                direction=direction,
                anchor=anchor,
                vcns=vcns,
                start=start,
                hours=page_hours,
                source=source,
                category=category,
                category_kind=category_kind,
                favorites=favorites,
                f=f,
                x=x,
                tab=tab,
                unwatchable=_unwatchable(),
            )
        except ValueError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    now = int(time.time())
    until = now + max(1, min(48, hours)) * 3600
    # A tab is a named filter: favorites, news or sports. Empty means all.
    tabfrags, tabargs = filters.build(filters.tab_tokens(tab), [])
    stars = guide_routes.favorite_vcns()
    skip = _unwatchable()
    booked = _booked_slots(now)
    tab_low = (tab or "").strip().lower()
    fav_clause = (
        "AND vcn IN (SELECT vcn FROM favorite_channels) "
        if tab_low == "favorites"
        else ""
    )
    chans = db.query(
        "SELECT vcn, call_sign, title, logo_path, custom_logo, guide_channel_id, "
        "guide_link_by, made_by, source_kind, is_favorite, vcn_major, vcn_minor "
        "FROM channels WHERE "
        + shown_ch("channels.")
        + " "
        + fav_clause
        + "ORDER BY is_favorite DESC, (source_kind = 'antenna') DESC, "
        "vcn_major, vcn_minor, vcn LIMIT 500"
    )
    by = {}
    if chans:
        chan_vcns = [c["vcn"] for c in chans]
        marks = ",".join("?" for _ in chan_vcns)
        rows = db.query(
            f"""SELECT a.id, a.channel_vcn, a.begins_at, a.ends_at, a.premiere,
                       COALESCE(a.drm, 0) AS drm, p.title, p.grandparent_title, p.section
                FROM airings a JOIN programs p ON p.guid = a.program_guid
                WHERE a.channel_vcn IN ({marks}) AND a.ends_at > ? AND a.begins_at < ?
                  AND {SHOWN} {' '.join(tabfrags)}
                ORDER BY a.begins_at""",
            (*chan_vcns, now, until, *tabargs),
        )
        for r in rows:
            by.setdefault(r["channel_vcn"], []).append(r)

    base = _base(request)
    out = []
    for c in chans:
        mine, last_end = [], 0
        for r in by.get(c["vcn"], []):
            if r["begins_at"] < last_end:
                continue        # the guide sometimes lists one slot twice
            last_end = r["ends_at"]
            big, small = _names(r["grandparent_title"], r["title"], r["section"] == "sports")
            mine.append({
                "id": r["id"], "title": big, "subtitle": small,
                "begins_at": r["begins_at"], "ends_at": r["ends_at"],
                "live": bool(r["premiere"]), "sport": r["section"] == "sports",
                "recording": booked.get((c["vcn"], r["begins_at"])),
                "recordable": not r["drm"] and c["vcn"] not in skip,
            })
        bare = no_guide(c)
        # A channel with no guide has no programs, but it still plays and
        # records by time, so it stays in the grid. A tab narrows by what is
        # on, which it has none of.
        if mine or (bare and not tabfrags):
            has_logo = bool((c["logo_path"] or "").strip() or (c["custom_logo"] or "").strip())
            out.append({
                "channel": {
                    "number": c["vcn"],
                    "name": c["title"] or c["call_sign"] or f"Channel {c['vcn']}",
                    "logo": f"{base}/logo/{c['vcn']}" if has_logo else "",
                },
                "watchable": c["vcn"] not in skip,
                "no_guide": bare,
                "favorite": c["vcn"] in stars,
                "programs": mine,
            })
    return {"ok": True, "now": now, "start": now, "end": until, "channels": out}


@router.get("/api/tv/guide/search")
def tv_guide_search(
    request: Request,
    q: str = "",
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: int = 0,
    scope: str = "filtered",
    ch_limit: int = 50,
    ch_offset: int = 0,
    prog_limit: int = 50,
    prog_offset: int = 0,
):
    """Split search across Channels and Programs with counts and default tab."""
    return guide_search.search_guide(
        request,
        q,
        source=source,
        category=category,
        category_kind=category_kind,
        favorites=favorites,
        scope=scope,
        ch_limit=ch_limit,
        ch_offset=ch_offset,
        prog_limit=prog_limit,
        prog_offset=prog_offset,
        unwatchable=_unwatchable(),
    )


@router.get("/api/tv/search")
def tv_search(request: Request, q: str = "", limit: int = 60, tab: str = ""):
    """Search the guide: what is on or coming up whose title, show, description
    or channel matches, then recordings whose title matches. The web page and
    the apps share the one query."""
    return guide_search.search_legacy(
        request,
        q,
        limit=limit,
        tab=tab,
        unwatchable=_unwatchable(),
    )


# ---------- favorite channels ----------
# One list for the whole household, so a star on the web shows on the TV.

def _favorites_json(request: Request) -> dict:
    out = []
    for r in db.query("""SELECT c.vcn, c.title, c.call_sign FROM favorite_channels f
                         JOIN channels c ON c.vcn = f.vcn"""):
        out.append(_channel(request, r["vcn"], r["title"] or r["call_sign"]))
    out.sort(key=lambda c: _vcn_key(c["number"]))
    return {"ok": True, "channels": out}


@router.get("/api/tv/favorites")
def favorites(request: Request):
    return _favorites_json(request)


@router.post("/api/tv/favorites/add")
def favorites_add(request: Request, vcn: str = Form(...)):
    if not db.one("SELECT 1 FROM channels WHERE vcn = ?", (vcn,)):
        return JSONResponse({"ok": False, "error": "That channel is not in the guide."},
                            status_code=404)
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO favorite_channels (vcn, added_at) VALUES (?, ?)",
                  (vcn, int(time.time())))
        guide_index.sync_channel_metadata(c, [vcn])
    guide_index.bump_meta_version()
    return _favorites_json(request)


@router.post("/api/tv/favorites/remove")
def favorites_remove(request: Request, vcn: str = Form(...)):
    with db.tx() as c:
        c.execute("DELETE FROM favorite_channels WHERE vcn = ?", (vcn,))
        guide_index.sync_channel_metadata(c, [vcn])
    guide_index.bump_meta_version()
    return _favorites_json(request)


# ---------- multiview layouts ----------
# Named multiview sessions shared across the household.

_MAX_LAYOUTS = 30
_MAX_LAYOUT_NAME = 40


def _layout_name(raw: str) -> tuple[str | None, JSONResponse | None]:
    name = (raw or "").strip()
    if not name:
        return None, JSONResponse(
            {"ok": False, "error": "Enter a name for this layout."},
            status_code=400,
        )
    if len(name) > _MAX_LAYOUT_NAME:
        return None, JSONResponse(
            {"ok": False, "error": f"Layout name must be {_MAX_LAYOUT_NAME} characters or less."},
            status_code=400,
        )
    return name, None


def _layout_channels(raw: str) -> tuple[list[str] | None, JSONResponse | None]:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None, JSONResponse(
            {"ok": False, "error": "A layout needs 2 to 9 channels."},
            status_code=400,
        )
    if not isinstance(parsed, list):
        return None, JSONResponse(
            {"ok": False, "error": "A layout needs 2 to 9 channels."},
            status_code=400,
        )
    vcns = [c.strip() for c in parsed if isinstance(c, str) and c.strip()]
    if len(vcns) != len(parsed) or not (2 <= len(vcns) <= 9):
        return None, JSONResponse(
            {"ok": False, "error": "A layout needs 2 to 9 channels."},
            status_code=400,
        )
    return vcns, None


def _layout_tile_index(
    raw: str, count: int, required: bool, what: str,
) -> tuple[int | None, JSONResponse | None]:
    text = (raw or "").strip()
    if not text or text.lower() in ("null", "none"):
        if required:
            return None, JSONResponse(
                {"ok": False, "error": f"Pick a valid {what} tile."},
                status_code=400,
            )
        return None, None
    try:
        idx = int(text)
    except ValueError:
        return None, JSONResponse(
            {"ok": False, "error": f"Pick a valid {what} tile."},
            status_code=400,
        )
    if not (0 <= idx < count):
        return None, JSONResponse(
            {"ok": False, "error": f"Pick a valid {what} tile."},
            status_code=400,
        )
    return idx, None


def _layout_lineup() -> dict[str, str]:
    return {
        c["vcn"]: c["title"] or c["call_sign"] or f"Channel {c['vcn']}"
        for c in db.query(
            "SELECT vcn, title, call_sign FROM channels WHERE "
            + shown_ch("channels.")
            + " AND active = 1"
        )
    }


def _layout_json(row, lineup: dict[str, str] | None = None) -> dict:
    if lineup is None:
        lineup = _layout_lineup()
    vcns = json.loads(row["channels"])
    channels = []
    for vcn in vcns:
        if vcn in lineup:
            channels.append({"number": vcn, "name": lineup[vcn]})
        else:
            channels.append({"number": vcn, "name": _channel_name(vcn), "missing": True})
    return {
        "id": row["id"],
        "name": row["name"],
        "channels": channels,
        "focus": row["focus"],
        "featured": row["featured"],
        "updated_at": row["updated_at"],
    }


@router.get("/api/tv/multiview/layouts")
def multiview_layouts():
    lineup = _layout_lineup()
    rows = db.query("SELECT * FROM multiview_layouts ORDER BY updated_at DESC, id DESC")
    return {"ok": True, "layouts": [_layout_json(r, lineup) for r in rows]}


@router.post("/api/tv/multiview/layouts")
def multiview_layouts_save(
    name: str = Form(""),
    channels: str = Form(""),
    focus: str = Form("0"),
    featured: str = Form(""),
    replace: str = Form(""),
):
    clean_name, err = _layout_name(name)
    if err:
        return err
    vcns, err = _layout_channels(channels)
    if err:
        return err
    focus_idx, err = _layout_tile_index(focus, len(vcns), True, "focused")
    if err:
        return err
    feat_idx, err = _layout_tile_index(featured, len(vcns), False, "featured")
    if err:
        return err

    overwrite = replace.strip().lower() in ("1", "true", "yes")
    now = int(time.time())
    encoded = json.dumps(vcns)
    with db.tx() as c:
        existing = c.execute(
            "SELECT id, created_at FROM multiview_layouts WHERE name = ?",
            (clean_name,),
        ).fetchone()
        if existing:
            if not overwrite:
                return JSONResponse(
                    {
                        "ok": False,
                        "exists": True,
                        "error": f'A layout named "{clean_name}" exists.',
                    },
                    status_code=409,
                )
            c.execute(
                "UPDATE multiview_layouts "
                "SET name = ?, channels = ?, focus = ?, featured = ?, updated_at = ? "
                "WHERE id = ?",
                (clean_name, encoded, focus_idx, feat_idx, now, existing["id"]),
            )
            row_id = existing["id"]
        else:
            count = c.execute("SELECT COUNT(*) FROM multiview_layouts").fetchone()[0]
            if count >= _MAX_LAYOUTS:
                return JSONResponse(
                    {"ok": False, "error": "Delete one first"},
                    status_code=400,
                )
            row_id = c.execute(
                "INSERT INTO multiview_layouts "
                "(name, channels, focus, featured, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (clean_name, encoded, focus_idx, feat_idx, now, now),
            ).lastrowid
        row = c.execute("SELECT * FROM multiview_layouts WHERE id = ?", (row_id,)).fetchone()
    return {"ok": True, "layout": _layout_json(row)}


@router.post("/api/tv/multiview/layouts/{layout_id}/rename")
def multiview_layouts_rename(layout_id: int, name: str = Form("")):
    clean_name, err = _layout_name(name)
    if err:
        return err
    now = int(time.time())
    with db.tx() as c:
        row = c.execute(
            "SELECT * FROM multiview_layouts WHERE id = ?", (layout_id,)
        ).fetchone()
        if not row:
            return JSONResponse(
                {"ok": False, "error": "That layout is gone."},
                status_code=404,
            )
        other = c.execute(
            "SELECT id FROM multiview_layouts WHERE name = ? AND id != ?",
            (clean_name, layout_id),
        ).fetchone()
        if other:
            return JSONResponse(
                {
                    "ok": False,
                    "exists": True,
                    "error": f'A layout named "{clean_name}" exists.',
                },
                status_code=409,
            )
        c.execute(
            "UPDATE multiview_layouts SET name = ?, updated_at = ? WHERE id = ?",
            (clean_name, now, layout_id),
        )
        updated = c.execute(
            "SELECT * FROM multiview_layouts WHERE id = ?", (layout_id,)
        ).fetchone()
    return {"ok": True, "layout": _layout_json(updated)}


@router.post("/api/tv/multiview/layouts/{layout_id}/delete")
def multiview_layouts_delete(layout_id: int):
    with db.tx() as c:
        cur = c.execute("DELETE FROM multiview_layouts WHERE id = ?", (layout_id,))
        if cur.rowcount == 0:
            return JSONResponse(
                {"ok": False, "error": "That layout is gone."},
                status_code=404,
            )
    return {"ok": True}


@router.get("/api/tv/program")
def tv_program(request: Request, airing_id: str):
    """One broadcast, for the panel a television opens on it."""
    a = db.one(
        """SELECT a.*, p.title, p.grandparent_title, p.summary, p.teams, p.thumb,
                  p.art, p.year, p.section, p.season, p.episode, p.content_rating
           FROM airings a JOIN programs p ON p.guid = a.program_guid
           WHERE a.id = ? AND """ + SHOWN, (airing_id,))
    if not a:
        return JSONResponse({"ok": False, "error":
                             "That broadcast is no longer in the guide."}, status_code=404)
    now = int(time.time())
    big, small = _names(a["grandparent_title"], a["title"], a["section"] == "sports")
    mine = recorder.booked(a)
    plex_has = db.one(
        "SELECT 1 FROM plex_grabs WHERE channel_vcn = ? AND begins_at = ? "
        "AND status IN ('scheduled', 'inprogress')", (a["channel_vcn"], a["begins_at"]))
    followed = {r["team_id"] for r in db.query(
        "SELECT team_id FROM passes WHERE kind = 'team' AND enabled = 1")}
    series = a["grandparent_title"] or ""
    return {"ok": True, "program": {
        "id": a["id"], "title": big, "subtitle": small,
        "summary": a["summary"] or "", "art": recart.shown(_base(request), a["art"], a["thumb"]),
        "channel": _channel(request, a["channel_vcn"], a["channel_title"]),
        "begins_at": a["begins_at"], "ends_at": a["ends_at"],
        "on_now": a["begins_at"] <= now < a["ends_at"],
        "season": a["season"], "episode": a["episode"], "year": a["year"],
        "rating": a["content_rating"] or "",
        "recording": "couchelephant" if mine else ("plex" if plex_has else None),
        "recording_id": mine["id"] if mine else None,
        "recordable": (not a["drm"] and a["channel_vcn"] not in _unwatchable()
                       and a["ends_at"] > now),
        # What "every one of these" can mean for this program. A game is
        # followed by its teams; anything else by its series.
        "teams": [{"id": t.get("id"), "name": t.get("name"),
                   "followed": t.get("id") in followed}
                  for t in (db.unjs(a["teams"]) or []) if t.get("id") and t.get("name")],
        "series": series if series and a["section"] != "sports" else "",
        "series_followed": bool(series and db.one(
            "SELECT 1 FROM passes WHERE kind = 'series' AND series_title = ? "
            "AND enabled = 1", (series,))),
    }}


@router.post("/api/tv/record")
def tv_record(airing_id: str = Form(...), scope: str = Form("one"),
              team_id: str = Form("")):
    """Record from a television. Always with CouchElephant's own recorder,
    because that is the only kind of recording a television here can play.

    `scope` is `one` for this broadcast, `series` for every episode, or `team`
    with a `team_id` for every game that team plays.
    """
    if passes.dry_run_on():
        return JSONResponse({"ok": False, "error":
                             "Preview mode is on. Turn it off in Settings to record."},
                            status_code=400)
    off = record.recorder_off()
    if off:
        return off
    row = record._airing_row(airing_id)
    if not row:
        return JSONResponse({"ok": False, "error":
                             "That broadcast is no longer in the guide."}, status_code=404)
    if scope == "one":
        if row["drm"]:
            return JSONResponse({"ok": False, "error":
                                 "This channel is encrypted and cannot be recorded."},
                                status_code=400)
        return record._record_ourselves(row, {})
    if scope == "team":
        t = db.one("SELECT * FROM teams WHERE id = ?", (team_id or 0,))
        if not t:
            return JSONResponse({"ok": False, "error": "That team is not in the guide."},
                                status_code=404)
        pass_id, label, made_it = record._make_pass(
            "team", team=dict(t), update=False, who="couchelephant")
    else:
        series = row["grandparent_title"] or row["title"]
        pass_id, label, made_it = record._make_pass(
            "series", series=series, update=False, who="couchelephant")
    if not made_it:
        # A pass that already exists keeps its source limits and its settings.
        # Only who records is changed, and it is switched back on.
        with db.tx() as c:
            c.execute("UPDATE passes SET recorder = 'couchelephant', enabled = 1 "
                      "WHERE id = ?", (pass_id,))
    done = passes.run_passes()
    made = len([d for d in done if d["action"] == "scheduled"])
    return {"ok": True, "message": f"Following {label}. {made} set to record so far."}


@router.get("/api/tv/record/options")
async def tv_record_options(airing_id: str, scope: str = "series", team_id: str = ""):
    """What "Record every episode" or "Record every <team> game" can be set
    to, before the pass is made: the web's options step, for an app.

    The same answer as the web's `/api/record/options`, so the choices are
    Plex's own and never a copy, with only the recurring choices left in,
    because the person has already said they want all of them. `pick` is the
    one they pressed: the team's own rule, or the series rule.
    """
    got = await record.api_record_options(airing_id)
    body = json.loads(got.body)
    if got.status_code != 200 or not body.get("ok", True) or "templates" not in body:
        body.setdefault("ok", False)
        return JSONResponse(body, status_code=got.status_code)
    recurring = [t for t in body["templates"] if not t["one_shot"]]
    if not recurring:
        return JSONResponse({"ok": False, "error":
                             "Plex offers no way to record every one of these."},
                            status_code=400)
    team = db.one("SELECT name FROM teams WHERE id = ?", (team_id or 0,)) \
        if scope == "team" else None
    teams = [t.get("name") for t in db.unjs(record._airing_row(airing_id)["teams"]) or []
             if t.get("name")]
    if team:
        named = [t for t in recurring if team["name"] in (t["title"] or "")]
    else:
        # The series rule is the recurring one that names no team. A game's
        # league rule names none either, and comes before the teams, so it
        # wins only where there is no series rule at all.
        named = [t for t in recurring if not any(n in (t["title"] or "") for n in teams)]
    body["templates"] = recurring
    body["pick"] = (named or recurring)[0]["index"]
    # A television plays what CouchElephant records while it records, so that
    # is the default here wherever it can run, as it always was for the apps.
    if body["recorder"]["available"]:
        body["recorder"]["default"] = "couchelephant"
    return body


@router.post("/api/tv/record/all")
async def tv_record_all(airing_id: str = Form(...), template: int = Form(...),
                        settings: str = Form("{}"), networks: str = Form("[]"),
                        channels: str = Form("[]"),
                        recorder_choice: str = Form("couchelephant", alias="recorder")):
    """Make the pass with the options chosen in the app, exactly as the web's
    Schedule button does: the same route, so the two cannot drift."""
    return await record.api_record(airing_id=airing_id, template=template,
                                   settings=settings, networks=networks,
                                   channels=channels, recorder_choice=recorder_choice)


@router.post("/api/tv/record/cancel")
async def tv_record_cancel(airing_id: str = Form(...)):
    """Cancel one booking, whichever recorder has it."""
    return await record.api_record_cancel(airing_id=airing_id)


# ---------- everything recorded, and everything set to record ----------

# What recording_json reads, and no more: the row has some 90 columns, and
# fetching them all for thousands of rows was a fifth of the list's time.
# A new field in recording_json that reads another column adds it here (the
# list's tests fail with "No item with that key" until it does).
LIST_COLUMNS = ", ".join("r." + c for c in (
    "id", "uid", "kind", "state", "recorded_by", "title", "show_title", "section", "ptype",
    "season", "episode", "program_guid", "airing_id", "channel_vcn", "channel_title",
    "begins_at", "ends_at", "started_at", "ended_at", "created_at", "position",
    "watched_through_at", "bytes", "error", "tried_at", "gaps", "live_height", "tuner_box",
    "source_epoch", "plex_gone", "plex_path", "plex_map", "plex_copy_state",
    "plex_switch_state", "plex_cut_uid", "library_path", "ot_state", "ot_note",
    "view_seconds", "view_complete", "view_segments", "od_seconds", "source_found",
    "genres", "ads_ai_reason"))


@router.get("/api/tv/recordings")
def tv_recordings(request: Request):
    """Two lists: what is set to record, and what has been recorded."""
    now = int(time.time())
    upcoming = []
    for r in pass_routes._schedule_rows(start=now - 6 * 3600):
        if r["status"] not in ("scheduled", "inprogress") or (r["e"] or 0) <= now:
            continue
        ours = r.get("recorder") == "couchelephant"
        if r.get("pass_id"):
            why = r["reason"].replace("recorded by CouchElephant, for ", "")
            why = why[4:] if why.startswith("the ") else why
            kind = "pass"
        elif r["who"] == "plex" and r["reason"].startswith("a Plex rule"):
            why, kind = r["reason"].replace("a Plex rule, ", "Plex rule: "), "rule"
        else:
            why, kind = "One recording", "one"
        ch = db.one("SELECT title FROM channels WHERE vcn = ?", (r["vcn"],))
        big, small = _names(r["parent"], r["title"], _sport_show(r["parent"]))
        upcoming.append({
            "id": str(r["id"]), "airing_id": r["airing_id"] or "",
            "title": big, "subtitle": small,
            "channel": _channel(request, r["vcn"], ch["title"] if ch else ""),
            "begins_at": r["b"], "ends_at": r["e"],
            "recording_now": r["status"] == "inprogress",
            "booked_by": why[:1].upper() + why[1:], "booked_kind": kind,
            "recorder": "couchelephant" if ours else "plex",
            "pass_id": str(r.get("pass_id") or ""),
            # One broadcast booked here can be handed to the other recorder.
            # One a pass booked follows its pass, and one Plex booked by its
            # own rule is Plex's. A recording already running stays put.
            "movable": (kind == "one" and r["who"] == "ce" and bool(r["airing_id"])
                        and r["status"] == "scheduled"),
        })
    upcoming.sort(key=lambda u: u["begins_at"] or 0)
    # A row read from its file has its summary kept for next time.
    request.state.ce_unsaved = []
    where = ("r.kind = 'recording' AND r.state IN ('recording', 'finished', 'moving', "
             "'in_plex') " + _mine_unless_plex_shown().replace("recorded_by", "r.recorded_by"))
    request.state.ce_guide = _guide_airings(where.rstrip())
    request.state.ce_found_by = _ads_found_by_all(where.rstrip())
    # Every listed recording's channel, in one question.
    request.state.ce_chans = {c["vcn"]: c for c in db.query(
        "SELECT vcn, source_kind, playlist_id, group_title, is_favorite FROM channels "
        "WHERE vcn IN (SELECT r.channel_vcn FROM recordings r WHERE " + where.rstrip() + ")")}
    with db.settings_snapshot():
        recorded = [recording_json(request, r) for r in db.query(
            "SELECT " + LIST_COLUMNS + " FROM recordings r WHERE " + where.rstrip())
            if plexrec.shown(r)]
    if request.state.ce_unsaved:
        recorder.save_views(request.state.ce_unsaved)
    recorded.sort(key=lambda r: (r["group"].lower(), r["begins_at"] or 0))
    # FastAPI's own encoder walks every field of every row, which with
    # thousands of recordings took most of the time. These rows are plain
    # numbers and text already, so they go straight to JSON.
    body = jsonable_encoder({"ok": True, "now": now, "can_delete": _may_delete(request),
            "upcoming": upcoming, "recorded": [],
            # The names of the sources a recording's "source" can be.
            "sources": [{"id": "antenna", "name": "Antenna"}] + [
                {"id": f"m3u:{p['id']}", "name": p["name"]} for p in db.query(
                    "SELECT id, name FROM playlists WHERE enabled = 1 ORDER BY id")],
            "passes": _passes(),
            "networks": [r["network"] for r in db.query(
                "SELECT DISTINCT network FROM channels WHERE network IS NOT NULL "
                "AND network != '' ORDER BY network COLLATE NOCASE")],
            "recorder_available": recorder.available(),
            "recorder_note": recorder.why_unavailable()})
    body["recorded"] = recorded
    return JSONResponse(body)


@router.get("/api/tv/schedule")
def tv_schedule(request: Request, offset: int = 0, limit: int = 40,
                start: int = 0, end: int = 0):
    """The whole schedule the web page's Agenda and Calendar draw: bookings
    and failed ones, in pages, nearest to now outward, or inside a window of
    time for a month. The same rows as /api/schedule, with the channel shaped
    the way the apps read it."""
    limit = max(1, min(limit, 1000))
    rows = pass_routes._schedule_rows(limit=limit + 1, offset=offset,
                                      start=start or None, end=end or None)
    more = len(rows) > limit
    rows = rows[:limit]
    titles = {c["vcn"]: c["title"] for c in db.query("SELECT vcn, title FROM channels")}
    out = []
    for r in rows:
        r = dict(r)
        r["channel"] = _channel(request, r["vcn"], titles.get(r["vcn"], ""))
        r["recording_id"] = _schedule_recording(r)
        out.append(r)
    return {"ok": True, "rows": out, "more": more}


def _schedule_recording(r) -> int | None:
    """The recording a schedule row stands for, so a row that has recorded
    (or is recording) opens that recording, not the guide, which forgets a
    broadcast soon after it airs."""
    rid = str(r.get("id") or "")
    if rid.startswith("ce:") and rid[3:].isdigit():
        return int(rid[3:])
    if r.get("status") == "failed" or not rid:
        return None
    row = db.one("SELECT id FROM recordings WHERE plex_grab_id = ? AND kind = 'recording' "
                 "LIMIT 1", (rid,))
    return row["id"] if row else None


@router.get("/api/tv/schedule/failure")
def tv_schedule_failure(airing_id: str = ""):
    """What the web's failure panel shows for a booking Plex refused."""
    return pass_routes.api_schedule_failure(airing_id=airing_id)


@router.post("/api/tv/schedule/retry")
async def tv_schedule_retry(airing_id: str = Form(...)):
    """Try that booking again, as the web's Try again button does."""
    return await pass_routes.api_schedule_retry(airing_id=airing_id)


@router.get("/api/tv/expectations")
def tv_expectations():
    """What every pass is still waiting for. The date text is made here,
    at the precision the guide gave, so a client never invents a day."""
    return pass_routes.api_expectations()


# Padding a television offers. The same steps as the web panel.
PAD_START = [0, 1, 2, 5, 10, 15, 30]
PAD_END = [0, 5, 15, 30, 45, 60, 90, 120, 180]


def _whole(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _passes() -> list[dict]:
    """Every pass and every Plex rule, shaped for a television.

    Built from the web app's own list, so the two cannot disagree about what
    exists. `tab` is which of the television's lists it belongs in: a team
    pass is a sports pass, and everything else that keeps recording is a
    season pass.
    """
    rules = json.loads(pass_routes.api_rules().body)["rules"]
    out = []
    for r in rules:
        ours = r["who"] == "ce"
        prefs = r.get("prefs") or {}
        out.append({
            "id": str(r["id"]), "who": r["who"], "kind": r["kind"],
            "tab": "sports" if r["kind"] == "team" or r.get("icon") == "sports" else "season",
            "title": r["title"] or "", "detail": r.get("detail") or "",
            "recorder": r.get("recorder") or "plex",
            "enabled": bool(r.get("enabled", True)),
            "networks": r.get("networks") or [], "channels": r.get("channels") or [],
            "channels_per_game": r.get("channels_per_game") or "one",
            "start_minutes": _whole(prefs.get("startOffsetMinutes")),
            "end_minutes": _whole(prefs.get("endOffsetMinutes")),
            "booked": r.get("booked") or 0,
            "upcoming": r.get("upcoming") or 0,
            "lost_id": r.get("lost_id"), "can_follow": bool(r.get("can_follow")),
            # A Plex rule is Plex's own. It can be removed here and nothing else.
            "editable": ours,
        })
    out.sort(key=lambda p: p["title"].lower())
    return out


@router.get("/api/tv/passes/find")
def tv_pass_find(q: str = "", tab: str = "season"):
    """What a new pass could follow. `tab` is "season" for series and movies,
    "sports" for teams. Shows in the guide come first, then what TVmaze or
    TMDB know that the guide has not reached yet."""
    q = (q or "").strip()
    out = []
    if tab == "sports":
        teams = json.loads(pass_routes.api_teams(q=q).body)["teams"]
        for t in teams[:60]:
            out.append({"kind": "team", "id": str(t["id"] or ""), "title": t["name"],
                        "detail": (t["league"] or "") + (" - plays this week" if t["playing"] else ""),
                        "followed": t["followed"]})
        return {"ok": True, "results": out}
    if not q:
        # The busiest titles in a guide are Paid Programming and Shopping.
        return {"ok": True, "results": []}
    followed = {r["series_title"] for r in db.query(
        "SELECT series_title FROM passes WHERE kind = 'series'")}
    tz = _zone()
    for r in json.loads(pass_routes.api_series(q=q).body)["series"]:
        when = datetime.fromtimestamp(r["next_at"] or 0, tz).strftime("%a %b %-d")
        out.append({"kind": "series", "id": "", "title": r["name"],
                    "detail": f"{r['airings']} in the guide, next {when}",
                    "followed": r["name"] in followed})
    seen = {o["title"].lower() for o in out}
    for a in json.loads(pass_routes.api_announced(q=q).body)["announced"]:
        if a["title"].lower() in seen:
            continue
        bits = [b for b in (a.get("subtitle"), a.get("network"), a.get("when")) if b]
        out.append({"kind": "announced", "id": f"{a['source']}:{a['source_id']}",
                    "title": a["title"], "detail": ", ".join(bits) or "Not in the guide yet",
                    "followed": a["title"] in followed})
    return {"ok": True, "results": out}


def _zone():
    try:
        return zoneinfo.ZoneInfo(db.get_setting("timezone") or "UTC")
    except Exception:
        return zoneinfo.ZoneInfo("UTC")


@router.post("/api/tv/passes/new")
def tv_pass_new(kind: str = Form(...), title: str = Form(""), id: str = Form("")):
    """Start a pass from the app's + button. Recorded by CouchElephant where
    it can run, because that is what a television can play."""
    who = "couchelephant" if recorder.available() else None
    title = (title or "").strip()
    if kind == "team":
        t = db.one("SELECT * FROM teams WHERE id = ?", (id,)) if id else None
        team = dict(t) if t else {"id": None, "name": title}
        if not team["name"]:
            return JSONResponse({"ok": False, "error": "Pick a team."}, status_code=400)
        pass_id, label, made = record._make_pass("team", team=team, update=False, who=who)
    elif kind == "announced":
        source, _, source_id = id.partition(":")
        got = pass_routes.api_announced_follow(source=source, source_id=source_id,
                                               title=title)
        body = json.loads(got.body)
        if not body.get("ok"):
            return JSONResponse(body, status_code=got.status_code)
        if who:
            with db.tx() as c:
                c.execute("UPDATE passes SET recorder = ? WHERE id = ?",
                          (who, body["pass_id"]))
        return {"ok": True, "message": pass_routes.added_message("series", title)}
    elif kind == "series":
        if not title:
            return JSONResponse({"ok": False, "error": "Pick a series."}, status_code=400)
        pass_id, label, made = record._make_pass("series", series=title, update=False,
                                                 who=who)
    else:
        return JSONResponse({"ok": False, "error": "Unknown kind of pass."},
                            status_code=400)
    if not made:
        with db.tx() as c:
            c.execute("UPDATE passes SET enabled = 1 WHERE id = ?", (pass_id,))
    done = passes.run_passes()
    booked = len([d for d in done if d["action"] == "scheduled"])
    if not made:
        return {"ok": True, "message": f"Already following {label}. It is switched on."}
    if not booked:
        return {"ok": True, "message": pass_routes.added_message(kind, label)}
    return {"ok": True, "message": f"Following {label}. {booked} set to record so far."}


@router.get("/api/tv/passes/options")
def tv_pass_options(kind: str, id: str = "", title: str = ""):
    """What a new pass from the + button can be set to, before it is made:
    the web's Add panel, for an app, in the shape `/api/tv/record/options`
    has, so the apps draw both with one screen.

    The templates come from `/api/rules/options`, as the web's panel takes
    them. Something the guide has not reached yet (an announced series, a
    team not playing this week) gets the settings each booking will carry.
    """
    if kind == "series":
        got = pass_routes.api_rule_options(kind="series", series=title)
    elif kind == "team" and id:
        got = pass_routes.api_rule_options(kind="team", team_id=id)
    elif kind in ("team", "announced"):
        got = pass_routes.api_rule_options(kind="any", ce_pass=1,
                                           sporty=1 if kind == "team" else 0)
    else:
        return JSONResponse({"ok": False, "error": "Unknown kind of pass."},
                            status_code=400)
    body = json.loads(got.body)
    if not body.get("ok"):
        return JSONResponse(body, status_code=got.status_code if got.status_code != 200
                            else 400)
    if body.get("sporty") and kind == "team":
        # Sport runs over, so the padding is filled in, as the web does it.
        pad = body.get("sports_padding") or {}
        for t in body["templates"]:
            for s in t["settings"]:
                if s["id"] in pad:
                    s["value"] = str(pad[s["id"]])
    sources = json.loads(pass_routes.api_sources().body)
    available = recorder.available()
    return {"ok": True, "title": title, "templates": body["templates"],
            "pick": body["templates"][0]["index"] if body["templates"] else 0,
            "recorder": {"available": available,
                         "default": "couchelephant" if available else "plex"},
            "networks": sources["networks"], "channels": sources["channels"]}


@router.post("/api/tv/passes/create")
async def tv_pass_create(kind: str = Form(...), id: str = Form(""), title: str = Form(""),
                         template: int = Form(0), settings: str = Form("{}"),
                         networks: str = Form("[]"), channels: str = Form("[]"),
                         recorder_choice: str = Form("couchelephant", alias="recorder"),
                         channels_per_game: str = Form("")):
    """Make the pass with the options chosen in the app. A series or a team
    goes through the web's own Add route, so the two cannot drift."""
    title = (title or "").strip()
    if kind in ("series", "team"):
        return await pass_routes.api_rule_create(
            kind=kind, team_id=id if kind == "team" else "",
            series=title if kind == "series" else "", networks=networks,
            channels=channels, template=template, settings=settings, filter="",
            name="", confirm="", team=title if kind == "team" else "",
            recorder=recorder_choice, channels_per_game=channels_per_game)
    if kind != "announced":
        return JSONResponse({"ok": False, "error": "Unknown kind of pass."},
                            status_code=400)
    if not title:
        return JSONResponse({"ok": False, "error": "Pick a series."}, status_code=400)
    who = pass_routes._who_records(recorder_choice)
    if who == "couchelephant" and record.recorder_off():
        return record.recorder_off()
    # The pass with its options first, then the follow, which finds it and
    # adds what TVmaze or TMDB expect.
    _, label, made = await asyncio.to_thread(
        pass_routes._make_pass, "series", None, title, db.unjs(networks, []) or [],
        db.unjs(channels, []) or [], pass_routes._pass_prefs(db.unjs(settings, {}) or {}),
        False, None, "", who)
    if not made:
        return JSONResponse({"ok": False, "error": f"You already follow {label}."},
                            status_code=409)
    source, _, source_id = id.partition(":")
    got = pass_routes.api_announced_follow(source=source, source_id=source_id, title=title)
    if not json.loads(got.body).get("ok"):
        return got
    return {"ok": True, "message": pass_routes.added_message("series", label)}


@router.post("/api/tv/passes/{pass_id}")
async def tv_pass_edit(pass_id: int, recorder_choice: str = Form("", alias="recorder"),
                       enabled: str = Form(""), networks: str = Form(""),
                       start_minutes: str = Form(""), end_minutes: str = Form(""),
                       channels_per_game: str = Form("")):
    """Change a pass from a television. Only what is sent is changed.

    The web app's own edit clears whatever it is not sent, which is right for
    a form that always sends everything and wrong for a remote that changes
    one thing at a time.
    """
    p = db.one("SELECT * FROM passes WHERE id = ?", (pass_id,))
    if not p:
        return JSONResponse({"ok": False, "error": "That pass is gone."}, status_code=404)
    if recorder_choice == "couchelephant" and record.recorder_off():
        return record.recorder_off()
    who = recorder_choice if recorder_choice in ("plex", "couchelephant") else p["recorder"]
    on = p["enabled"] if enabled == "" else (0 if enabled in ("0", "false") else 1)
    nets = db.unjs(networks, None) if networks else None
    per_game, bad = pass_routes._per_game(channels_per_game, p["kind"])
    if bad:
        return JSONResponse({"ok": False, "error": bad}, status_code=400)
    prefs = dict(db.unjs(p["prefs"], {}) or {})
    for key, sent, allowed in (("startOffsetMinutes", start_minutes, PAD_START),
                               ("endOffsetMinutes", end_minutes, PAD_END)):
        if sent != "":
            try:
                value = int(sent)
            except ValueError:
                continue
            if value in allowed:
                prefs[key] = str(value)
    with db.tx() as c:
        c.execute("UPDATE passes SET recorder = ?, enabled = ?, prefs = ?, "
                  "networks = COALESCE(?, networks), "
                  "channels_per_game = COALESCE(?, channels_per_game) WHERE id = ?",
                  (who, on, db.js(prefs), db.js(nets) if nets is not None else None,
                   per_game, pass_id))
    moved = 0
    if passes.pass_recorder(p) != ("couchelephant" if who == "couchelephant" else "plex"):
        # Who records changed, so what the pass already booked goes with it.
        try:
            moved, done = await asyncio.to_thread(passes.change_recorder, pass_id)
        except Exception as e:
            return JSONResponse({"ok": False, "error":
                                 "The pass is saved, and its booked recordings could not "
                                 f"be moved: {e}"}, status_code=502)
    else:
        done = await asyncio.to_thread(passes.run_passes)
    made = len([d for d in done if d["action"] == "scheduled"])
    try:
        await asyncio.to_thread(sync.check_recorder_bookings)
        # The recordings Plex already holds for this pass take the new padding
        # now, and not at the next sync.
        if plex_set_up():
            with _plex() as plex:
                await asyncio.to_thread(sync.sync_recordings, plex)
                await asyncio.to_thread(sync.check_bookings, plex)
    except Exception:
        # The pass is saved. Plex not answering for a moment must not fail it,
        # and the next sync carries the change.
        pass
    if moved:
        to = "CouchElephant" if who == "couchelephant" else "Plex"
        return {"ok": True, "message": f"Saved. {moved} booked recording(s) moved to {to}."}
    return {"ok": True, "message": "Saved." + (f" {made} more set to record." if made else "")}


@router.post("/api/tv/passes/{pass_id}/delete")
def tv_pass_delete(pass_id: str, who: str = Form("ce"),
                   cancel_upcoming: str = Form("0")):
    """Stop following. `cancel_upcoming=1` also cancels what the pass booked
    and has not started, and the answer says how many. Without it, what is
    already booked stays, as before."""
    if who == "plex":
        return pass_routes.api_plexrule_delete(pass_id)
    if pass_id.startswith("lost:") and pass_id[5:].isdigit():
        # A lost pass's row, deleted the usual way by an older app.
        if cancel_upcoming in ("1", "true", "yes"):
            return tv_lost_cancel(int(pass_id[5:]))
        return {"ok": True, "cancelled": 0, "message": "Nothing changed. Use Cancel all "
                "or Follow again for a pass that was deleted."}
    if not pass_id.isdigit():
        return JSONResponse({"ok": False, "error": "No such pass."}, status_code=404)
    body, code = pass_routes.delete_pass(int(pass_id),
                                         cancel_upcoming in ("1", "true", "yes"))
    return JSONResponse(body, status_code=code)


@router.get("/api/tv/passes/lost")
def tv_passes_lost():
    """Bookings left behind by passes that were deleted, one per lost pass."""
    return {"ok": True, "lost": passes.orphans()}


@router.post("/api/tv/passes/lost/{lost_id}/cancel")
def tv_lost_cancel(lost_id: int):
    """Cancel every upcoming booking of a pass that is gone."""
    try:
        n = passes.cancel_upcoming(lost_id)
    except Exception as e:
        done = getattr(e, "done", 0)
        what = ("A recording could not be canceled" if getattr(e, "where", "") == "recorder"
                else "Plex could not cancel the recordings")
        return JSONResponse({"ok": False, "cancelled": done, "error":
                             what + "." + (f" {done} were already canceled." if done else "")
                             + f" ({e})"}, status_code=502)
    left = passes.keyless(lost_id)
    msg = f"{n} upcoming recording(s) canceled." if n else "Nothing to cancel."
    if left:
        msg += f" {left} booking(s) in Plex have to be removed in Plex itself."
    return {"ok": True, "cancelled": n, "message": msg}


@router.post("/api/tv/passes/lost/{lost_id}/follow")
def tv_lost_follow(lost_id: int):
    """Make the series pass again, with default settings, and hand it the
    bookings. Only a series can be rebuilt: it is named by its title, which
    the bookings carry. A team is not, so that is refused rather than guessed."""
    lost = next((o for o in passes.orphans() if o["lost_id"] == lost_id), None)
    if not lost:
        return JSONResponse({"ok": False, "error": "Nothing is left of that pass."},
                            status_code=404)
    if not lost["can_follow"]:
        return JSONResponse({"ok": False, "error": "This pass cannot be rebuilt from "
                             "its recordings. Cancel them, or follow the team again."},
                            status_code=409)
    pid, label, _ = record._make_pass("series", series=lost["title"], update=False,
                                      who=lost["recorder"])
    with db.tx() as c:
        for table in ("recordings", "our_grabs"):
            c.execute(f"UPDATE {table} SET pass_id = ?, pass_uid = "
                      "(SELECT uid FROM passes WHERE id = ?) WHERE pass_id = ?",
                      (pid, pid, lost_id))
    passes.run_passes()
    return {"ok": True, "pass_id": pid, "message": f"Following {label} again."}


@router.post("/api/tv/record/move")
async def tv_record_move(airing_id: str = Form(...),
                         recorder_choice: str = Form(..., alias="recorder")):
    """Hand one booked broadcast to the other recorder.

    Booked with the new one first is not possible: each recorder refuses a
    broadcast the other already has. So it is canceled, then booked, and if
    the booking fails the reply says the recording is now not set at all.
    """
    row = record._airing_row(airing_id, booked=True)
    if not row:
        return JSONResponse({"ok": False, "error":
                             "That broadcast is no longer in the guide."}, status_code=404)
    to_ours = recorder_choice == "couchelephant"
    mine = recorder.booked(row)
    if to_ours:
        if mine:
            return {"ok": True, "message": "CouchElephant already records this."}
        if record.recorder_off():
            return record.recorder_off()
        if plex_set_up() and not db.one(
                "SELECT 1 FROM our_grabs WHERE airing_id = ?", (airing_id,)):
            return JSONResponse({"ok": False, "error":
                                 "Plex booked this by its own rule, so it is Plex's to "
                                 "record."}, status_code=409)
        if plex_set_up():
            gone = await record.api_record_cancel(airing_id=airing_id)
            if gone.status_code >= 400:
                return gone
        made = await asyncio.to_thread(record._record_ourselves, row, {})
        if made.status_code >= 400:
            said = json.loads(made.body).get("error", "")
            return JSONResponse({"ok": False, "error":
                                 ("Plex's booking" if plex_set_up() else "The booking")
                                 + " was canceled, and CouchElephant could "
                                 f"not book it: {said} It is not set to record now."},
                                status_code=409)
        return {"ok": True, "message": "CouchElephant records this now."}
    if not mine:
        return {"ok": True, "message": "CouchElephant does not have this one."}
    if mine["state"] != "scheduled":
        return JSONResponse({"ok": False, "error":
                             "It is already recording. It stays with CouchElephant."},
                            status_code=409)
    if not passes.plex_can_record(row):
        # No Plex, or a channel Plex does not guide: it stays with us.
        return {"ok": True, "message": "Only CouchElephant can record this one, "
                "so it stays with CouchElephant."}
    await asyncio.to_thread(recorder.cancel, mine["id"])
    try:
        with plex_session(row) as plex:
            await asyncio.to_thread(passes._schedule, plex, row, None, "manual")
            await asyncio.to_thread(sync.sync_recordings, plex)
    except Exception as e:
        return JSONResponse({"ok": False, "error":
                             "CouchElephant's booking was canceled, and Plex could not "
                             f"book it: {e} It is not set to record now."}, status_code=409)
    return {"ok": True, "message": "Plex records this now."}


@router.post("/api/tv/recordings/{rec_id}/delete")
def tv_recording_delete(request: Request, rec_id: int, in_plex: str = Form("")):
    """Delete a recording for good, from here and from Plex. A Plex
    recording follows the setting, or `in_plex` ("1" or "0") when sent."""
    if not _may_delete(request):
        return JSONResponse({"ok": False, "error":
                             "This device is not allowed to delete recordings. Allow it "
                             "in the app's Settings, or in the web page under "
                             "Settings, Devices and remote access."}, status_code=403)
    rec = recorder.get(rec_id)
    if not rec or rec["kind"] != "recording":
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    try:
        if (rec["recorded_by"] or "couchelephant") == "plex":
            from ..plexrec import rows as plex_rows
            asked = in_plex.strip()
            plex_rows.delete(rec, None if asked == "" else asked == "1")
        else:
            handover.delete(rec)
    except handover.HandoverError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=409)
    return {"ok": True, "message": "Deleted."}


@router.post("/api/tv/recordings/{rec_id}/retry")
def tv_recording_retry(rec_id: int):
    """Give a finished recording to Plex again now, without waiting for the
    automatic try, and say what happened. `outcome` is one of `started`,
    `queued` (another is being copied first), `copying` (this one already is),
    `converting` (the viewing copy is still being made), `watched` (somebody
    watched it a moment ago, so it waits for them), `library` (Plex is not set
    to take it, so it is being filed in the CouchElephant library folder) or
    `held` (the handover is set up but cannot go, and the message says what is
    missing: a problem to fix, not a wait)."""
    rec = recorder.get(rec_id)
    if not rec or rec["kind"] != "recording":
        return JSONResponse({"ok": False, "error": "That recording is gone."},
                            status_code=404)
    if rec["state"] == "moving":
        return {"ok": True, "outcome": "copying",
                "message": "It is being copied to Plex right now."}
    if rec["state"] != "finished":
        return JSONResponse({"ok": False, "error":
                             "That recording is not waiting to go to Plex."},
                            status_code=409)
    if recorder.watched_recently(rec):
        return {"ok": True, "outcome": "watched", "message":
                "Somebody watched it a moment ago. It goes to Plex when they stop."}
    if recorder.busy(rec_id):
        return {"ok": True, "outcome": "converting", "message":
                "Its viewing copy is still being made. It goes to Plex when that is done."}
    recorder._set(rec_id, tried_at=0)
    started = handover.tick()
    if started == rec_id:
        from .. import library
        if library.off_by_config(recorder.get(rec_id)):
            return {"ok": True, "outcome": "library", "message":
                    "Plex is not set to take it, so it is saved in the "
                    "CouchElephant library folder."}
        return {"ok": True, "outcome": "started", "message": "Copying it to Plex now."}
    held = handover.why_unavailable(recorder.get(rec_id))
    if held:
        # Not set up: the real reason, not a wait for somebody else's copy.
        return {"ok": True, "outcome": "held", "message": held}
    w = handover._worker
    if w and w.is_alive():
        return {"ok": True, "outcome": "queued", "message":
                "Another recording is being copied first. This one goes next."}
    return {"ok": True, "outcome": "queued", "message":
            "It is next in line and is tried again in a moment."}


# ---------- live ----------

# Before /api/tv/live/{vcn}, which would take "cancel" for a channel.
@router.post("/api/tv/live/cancel")
def live_cancel(request: Request, token: str = Form("")):
    """The player left before the start it named `token` played. The session
    that start made ends now, or as soon as the start lands; one another
    player joined is never ended. A token is this device's own."""
    if token:
        recorder.cancel_live_start(token[:100], who=_recon_client_key(request))
    return {"ok": True}


@router.post("/api/tv/live/{vcn}")
def live_start(request: Request, vcn: str, height: str = Form(""), token: str = Form("")):
    """Watch a channel. `height` (240 to 1080) asks for a smaller copy, which
    rounds up to 360, 540 or 720; absent or above 720 is full size. `token`
    names this start, so the player can take it back with /api/tv/live/cancel."""
    made: list[int] = []
    out = None
    try:
        out = _live_start_now(request, vcn, height, made)
    finally:
        # Settled even when the start broke, so its cancel never lingers.
        ok = out is not None and not isinstance(out, JSONResponse)
        row = (out.get("recording") or {}).get("id") if ok else None
        landed = token and recorder.live_start_landed(
            token[:100], made, who=_recon_client_key(request), ok=ok,
            row=int(row) if row is not None else None)
    if landed and out is not None:
        return JSONResponse({"ok": False, "error": "That start was canceled."},
                            status_code=410)
    return out


def _live_start_now(request: Request, vcn: str, height: str, made: list[int]):
    note = recorder.why_unavailable()
    if note:
        return JSONResponse({"ok": False, "error": note}, status_code=400)
    try:
        size = recorder.live_height(height)
    except ValueError:
        return JSONResponse({"ok": False, "error": "The height must be a whole number "
                             "from 240 to 1080."}, status_code=400)
    now = int(time.time())
    on = db.one(
        """SELECT p.title, p.grandparent_title, p.section, a.channel_title FROM airings a
           JOIN programs p ON p.guid = a.program_guid
           WHERE a.channel_vcn = ? AND a.begins_at <= ? AND a.ends_at > ?
             AND """ + HIDDEN_OFF, (vcn, now, now))
    # A paused session whose app went quiet (closed or updated mid-show) gives
    # its tuner to this start, one at a time, before every tuner counts as busy.
    while True:
        try:
            tuner.check(vcn)           # refuses an encrypted or ATSC 3.0 channel
            break
        except tuner.NoTunerFree as e:
            if not recorder.reclaim_silent_hold(vcn):
                return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        except tuner.TunerError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    title = (_names(on["grandparent_title"], on["title"], on["section"] == "sports")[0]
             if on else f"Channel {vcn}")
    while True:
        try:
            rec_id = recorder.start_live(vcn, title, on["channel_title"] if on else None,
                                         height=size, made=made,
                                         who=_recon_client_key(request))
            break
        except recorder.NoTunerForLive as e:
            if not recorder.reclaim_silent_hold(vcn):
                return JSONResponse({"ok": False, "no_tuner": True, "error": str(e)},
                                    status_code=409)
        except recorder.LiveLimit as e:
            return JSONResponse({"ok": False, "no_tuner": False, "error": str(e)},
                                status_code=409)
    return {"ok": True, "recording": recording_json(request, recorder.get(rec_id))}


@router.post("/api/tv/live/{rec_id}/stop")
def live_stop(request: Request, rec_id: int):
    """The player closed. Gives the tuner back without waiting out the pause
    limit, unless another device joined the session and still watches it."""
    recorder.stop_live(rec_id, who=_recon_client_key(request))
    return {"ok": True}


@router.post("/api/tv/live/{rec_id}/keepalive")
def live_keepalive(request: Request, rec_id: int, paused: str = Form("")):
    """The player is still on this channel. `paused` is "1" when the person
    paused it, which is what holds the tuner for the pause limit; "0" while it
    plays. An app that sends neither is held as before."""
    rec = recorder.get(rec_id)
    why = recorder.ended_why(rec_id)
    if not rec or rec_id in recorder._kept:
        # Kept only for other sizes: its own viewer is done with it.
        # The server's reason when it ended the session, else the old words.
        return JSONResponse({"ok": False, "error": why or "That session has ended."},
                            status_code=404)
    recorder.watching(rec_id, paused={"1": True, "0": False}.get(paused),
                      who=_recon_client_key(request) if rec["kind"] == "live" else None)
    return {"ok": True, **_source_wait(rec_id)}


@router.post("/api/tv/live/{rec_id}/record")
def live_record(rec_id: int):
    """Record the broadcast currently showing on a live session's channel."""
    rec = recorder.get(rec_id)
    if not rec or rec["kind"] not in ("live", "recording") or rec["state"] not in recorder.ACTIVE:
        return JSONResponse({"ok": False, "error": "That session has ended."}, status_code=404)
    if rec["kind"] == "recording":
        return JSONResponse({"ok": False, "error": "This is already set to record."},
                            status_code=400)
    if passes.dry_run_on():
        return JSONResponse(
            {"ok": False, "error": "Preview mode is on. Turn it off in Settings to record."},
            status_code=400,
        )
    off = record.recorder_off()
    if off:
        return off
    now = int(time.time())
    row = db.one(
        """SELECT a.*, p.rating_key, p.title, p.grandparent_title, p.teams, p.section
           FROM airings a JOIN programs p ON p.guid = a.program_guid
           WHERE a.channel_vcn = ? AND a.begins_at <= ? AND a.ends_at > ?
             AND """ + HIDDEN_OFF + " ORDER BY a.begins_at DESC LIMIT 1",
        (rec["channel_vcn"], now, now),
    )
    if not row:
        return JSONResponse(
            {"ok": False, "error":
             "No guide data for this channel right now, so there is nothing to record."},
            status_code=400,
        )
    if row["drm"]:
        return JSONResponse(
            {"ok": False, "error": "This channel is encrypted and cannot be recorded."},
            status_code=400,
        )
    if recorder.booked(row):
        return JSONResponse({"ok": False, "error": "This is already set to record."},
                            status_code=400)
    resp = record._record_ourselves(row, {})
    if resp.status_code != 200:
        return resp
    body = json.loads(resp.body)
    body["airing"] = _names(
        row["grandparent_title"], row["title"], row["section"] == "sports"
    )[0]
    recorder.tick()
    return JSONResponse(body, status_code=resp.status_code)


# ---------- the video ----------

@router.get("/hls/{uid}/master.m3u8")
def master_playlist(uid: str, start: str = "", at: str = "", e: str = ""):
    """One picture and the broadcast's captions, CC1, inside it. Without this
    line Apple's player never offers captions, even though they are there."""
    od_rec = ondemand.use(uid) if _UID.match(uid) else None
    if not _UID.match(uid) or not (os.path.exists(recorder.playlist_path(uid)) or od_rec):
        return Response(status_code=404)
    is_cut = isinstance(od_rec, dict) and od_rec.get("_cut")
    ep = ""
    if is_cut:
        from ..plexrec import tidy
        tidy.mark_cut_played(uid)
    else:
        row = od_rec or db.one("SELECT recorded_by, source_epoch FROM recordings WHERE uid = ?", (uid,))
        if e != "":
            if not _epoch_matches(row, e):
                return Response(status_code=404)
            ep = e
        else:
            ep = _epoch_str(row) or ""
    params = []
    if start == "0" or is_cut:
        params.append("start=0")
    elif _AT.fullmatch(at):
        params.append(f"at={at}")
    if ep:
        params.append(f"e={ep}")
    variant = "index.m3u8" + ("?" + "&".join(params) if params else "")
    # No language: CC1 is whatever the station captions in, English on most,
    # French or Spanish on others, and a wrong label is worse than none.
    text = ("#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-INDEPENDENT-SEGMENTS\n"
            '#EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID="cc",NAME="Captions",'
            'INSTREAM-ID="CC1",DEFAULT=NO,AUTOSELECT=YES\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=8000000,CLOSED-CAPTIONS="cc"\n'
            f"{variant}\n")
    return Response(text, media_type="application/vnd.apple.mpegurl",
                    headers={"Cache-Control": "no-store"})


_SEGMENT_LINE = re.compile(r"^(seg[0-9]{5}\.ts)$", re.M)
_TARGET_LINE = re.compile(r"^#EXT-X-TARGETDURATION:([0-9]+)$", re.M)


@router.get("/hls/{uid}/index.m3u8")
def playlist(uid: str, start: str = "", at: str = "", e: str = ""):
    if not _UID.match(uid):
        return Response(status_code=404)
    rec = ondemand.use(uid)
    if rec:
        is_cut = isinstance(rec, dict) and rec.get("_cut")
        if is_cut:
            from ..plexrec import tidy
            tidy.mark_cut_played(uid)
        elif not _epoch_matches(rec, e):
            return Response(status_code=404)
        # "at" is where a resume begins: the player opens there, and no
        # ffmpeg is wasted on the first seconds it was never going to show.
        ep = int(e) if (e != "" and not is_cut) else None
        text = ondemand.playlist(rec, start == "0" or bool(is_cut),
                                 None if is_cut else (float(at) if _AT.fullmatch(at) else None),
                                 epoch=ep)
        if text is None:
            return Response(status_code=404)
        return Response(text, media_type="application/vnd.apple.mpegurl",
                        headers={"Cache-Control": "no-store"})
    row = db.one("SELECT id, kind, channel_vcn, tuner_box, recorded_by, source_epoch "
                 "FROM recordings WHERE uid = ?", (uid,))
    if not _epoch_matches(row, e):
        return Response(status_code=404)
    path = recorder.playlist_path(uid)
    if not os.path.exists(path):
        return Response(status_code=404)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return Response(status_code=404)
    if start == "0":
        # A player opens a playlist that is still growing at its live end,
        # and Apple's ignores a seek made before it has loaded. This tag is
        # the playlist itself saying "start at the first second", which every
        # player obeys. Asked for by the address, so "Join live" still can.
        text = text.replace("#EXTM3U\n", "#EXTM3U\n#EXT-X-START:TIME-OFFSET=0,PRECISE=YES\n", 1)
    elif (row and row["kind"] == "live" and not _AT.fullmatch(at)
          and "#EXT-X-ENDLIST" not in text
          and "#EXT-X-START:" not in text):
        buf = recorder.live_buffer_seconds(row)
        if buf > 0:
            text = text.replace("#EXTM3U\n",
                                f"#EXTM3U\n#EXT-X-START:TIME-OFFSET=-{buf},PRECISE=NO\n", 1)
    # The copy opens with one-second segments, so ffmpeg's target duration
    # starts at 1 and grows. A player holds the target it first read, so it
    # is given the longest a segment will be from the start.
    text = _TARGET_LINE.sub(
        lambda m: f"#EXT-X-TARGETDURATION:{max(int(m.group(1)), recorder.SEGMENT_SECONDS)}", text)
    token = recorder.copy_token(uid)
    ep_str = e if e != "" else (_epoch_str(row) or "")
    if token and ep_str:
        # Both the copy token and the epoch belong on the segment address so a
        # player never mixes segments across restarts or source switches.
        text = _SEGMENT_LINE.sub(rf"\1?c={token}&e={ep_str}", text)
    elif token:
        # A copy made again has segments with the old names; a player keeps
        # a segment for a day, so each start gets its own addresses.
        text = _SEGMENT_LINE.sub(rf"\1?c={token}", text)
    elif ep_str:
        text = _SEGMENT_LINE.sub(rf"\1?e={ep_str}", text)
    # Never cached: it is the one file that changes while a recording runs.
    return Response(text, media_type="application/vnd.apple.mpegurl",
                    headers={"Cache-Control": "no-store"})


@router.get("/hlsk/{token}/{uid}/master.m3u8")
def master_playlist_k(token: str, uid: str, start: str = "", at: str = "", e: str = ""):
    return master_playlist(uid, start, at, e)


@router.get("/hlsk/{token}/{uid}/index.m3u8")
def playlist_k(token: str, uid: str, start: str = "", at: str = "", e: str = ""):
    return playlist(uid, start, at, e)


@router.get("/hlsk/{token}/{uid}/{segment}")
async def segment_k(token: str, uid: str, segment: str, request: Request, e: str = ""):
    return await segment_(uid, segment, request, e)


@router.get("/hls/{uid}/{segment}")
async def segment_(uid: str, segment: str, request: Request, e: str = ""):
    if not _UID.match(uid) or not _SEGMENT.fullmatch(segment):
        return Response(status_code=404)
    if e != "":
        row = db.one(
            "SELECT source_epoch FROM recordings WHERE uid = ? OR plex_cut_uid = ?",
            (uid, uid),
        )
        if not _epoch_matches(row, e):
            return Response(status_code=404)
    # A recording made on demand: the segment is made now if it is not there
    # yet. Waited for without holding a thread, and given up when the player
    # has gone.
    ticket = await anyio.to_thread.run_sync(ondemand.begin_request, uid, segment)
    if ticket:
        while True:
            how = ondemand.poll(ticket)
            if how == ondemand.READY:
                path = ticket.path
                break
            if how == ondemand.FAIL or await request.is_disconnected():
                return Response(status_code=404)
            if how == ondemand.RESTART:
                # Starting again can be slow: not on the event loop.
                if not await anyio.to_thread.run_sync(ondemand.restart, ticket):
                    return Response(status_code=404)
            await asyncio.sleep(0.05)
    else:
        path = os.path.join(recorder.view_dir(uid), segment)
    if not os.path.exists(path):
        return Response(status_code=404)
    return FileResponse(path, media_type="video/mp2t",
                        headers={"Cache-Control": "max-age=86400"})
