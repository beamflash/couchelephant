"""The Schedules Direct client. It follows the API doc's rules: a token lasts
24 hours and is reused, at most 100 token requests a day, at most 5000 ids a
request, and a refusal is never retried in a loop.

The password never reaches this file, only its SHA1. The token is a secret:
it lives in memory only and is masked out of every message."""
import hashlib
import threading
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx

from .. import db
from ..version import VERSION
from .sd import SD_BASE

TOKEN_DAILY_CAP = 100
BATCH = 5000
IMAGE_BATCH = 500   # SD's own limit for /metadata/programs/ (code 1009)
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
# 4009 and 4010 start at 6 hours and double up to a day.
BACKOFF_FIRST = 6 * 3600
BACKOFF_MAX = 24 * 3600
# 5002 and 5003 reset at 00:00Z; 5004 waits a day.
IMAGE_LIMITS = (5002, 5003, 5004)
IMAGE_MAX = 6 * 1024 * 1024
IMAGE_REDIRECTS = 3
WAITS = {"retry_30m": 30 * 60, "wait_15m": 15 * 60}


# The documented account and application refusals. Only these hold until the
# login or the app version changes.
STOP_CODES = (4001, 4005, 4007, 4008, 4011)
DAY_OFF: set[int] = set()


def _table() -> dict[int, str]:
    t = {}
    # Offline, busy, read only, or "queued, try again".
    for c in (3000, 3001, 3002, 6001, 7100):
        t[c] = "retry_30m"
    t[4004] = "wait_15m"
    # A token that is missing, bad or old: one new token, one retry.
    for c in (4006, 1004, 1010):
        t[c] = "new_token"
    # Account or client trouble that waiting will not fix.
    for c in STOP_CODES:
        t[c] = "stop"
    # Our own mistakes and odd answers: a day off, never a permanent stop.
    for c in (4002, 4003, 4000, 1001, 1003, 1005, 1007, 1008, 1011, 1012, 2055, 9999):
        t[c] = "backoff"
        DAY_OFF.add(c)
    # Too many logins, IPs, or image grabs: a long wait that grows.
    for c in (4009, 4010, 1050):
        t[c] = "backoff"
    # Image limits block pictures only; see IMAGE_LIMITS.
    for c in (5002, 5003, 5004):
        t[c] = "backoff"
    # The caller's request was refused; tell the person and do not retry.
    for c in (1006, 1009, 2002, 2004, 2005, 2006, 2020, 2050, 2054, 2100, 2101,
              2102, 2103, 2104, 2105, 2106, 2108, 2109, 2200, 2201, 4100, 4101,
              4102, 5000, 6000, 7000, 7010, 7020, 7030):
        t[c] = "show"
    return t


ERROR_ACTIONS = _table()
# Anything not in the table backs off a day and shows SD's own message.
UNKNOWN_ACTION = "backoff"


class SdError(Exception):
    def __init__(self, code: int, message: str, action: str):
        super().__init__(f"SD {code}: {message}")
        self.code, self.message, self.action = code, message, action


class SdNetworkError(SdError):
    """A picture host that could not be reached. No wait is saved for it, but
    the picture run stops there."""


def sha1_of(password: str) -> str:
    return hashlib.sha1(password.encode()).hexdigest()


def _now() -> float:
    return time.time()


# One lock for the token, its counter and the login state: callers share them.
_lock = threading.RLock()
# Tokens by (base, user): memory only, never written anywhere.
_tokens: dict[tuple, dict] = {}


def reset() -> None:
    """Forget the tokens in memory. The settings stay, like a restart."""
    with _lock:
        _tokens.clear()


def _setting_float(key: str) -> float:
    try:
        return float(db.get_setting(key, "0") or 0)
    except ValueError:
        return 0.0


def _next_midnight_utc(now: float) -> float:
    t = datetime.fromtimestamp(now, UTC)
    return (t + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()


class SdClient:
    def __init__(self, username: str, sha1: str, base: str = SD_BASE):
        self.username, self._sha1, self.base = username, sha1, base.rstrip("/")

    def __repr__(self):
        return f"SdClient({self.username!r}, {self.base!r})"

    @property
    def _key(self):
        return (self.base, self.username)

    def _fingerprint(self) -> str:
        """Who we are and which build: a stop holds until one of them changes."""
        return hashlib.sha1(f"{self.username}:{self._sha1}:{VERSION}".encode()).hexdigest()

    # ----- guards

    def _mask(self, text: str) -> str:
        have = _tokens.get(self._key)
        # A very short username would mangle the text, so it is masked from 3 up.
        user = self.username if len(self.username) >= 3 else ""
        for secret in (have["token"] if have else "", self._sha1, user):
            if secret:
                text = text.replace(secret, "***")
        return text

    def _gate(self) -> None:
        """Raise without touching the network while we are told to wait."""
        if db.get_setting("sd_stop_for", "") == self._fingerprint():
            raise SdError(int(_setting_float("sd_stop_code")),
                          db.get_setting("sd_stop_message", "") or "", "stop")
        held_for = db.get_setting("sd_backoff_for", "")
        if _now() < _setting_float("sd_backoff_until") and \
                held_for in ("", self._fingerprint()):
            raise SdError(int(_setting_float("sd_backoff_code")),
                          db.get_setting("sd_backoff_message", "") or "",
                          db.get_setting("sd_backoff_action", "backoff") or "backoff")

    def _image_gate(self) -> None:
        if _now() < _setting_float("sd_images_until"):
            raise SdError(int(_setting_float("sd_images_code")),
                          db.get_setting("sd_images_message", "") or "", "backoff")

    def _fail(self, code: int, message: str) -> SdError:
        """Turn an SD code into an error and remember what it asks of us."""
        action = ERROR_ACTIONS.get(code, UNKNOWN_ACTION)
        err = SdError(code, self._mask(str(message or "")), action)
        if action == "stop":
            db.set_setting("sd_stop_for", self._fingerprint())
            db.set_setting("sd_stop_code", code)
            db.set_setting("sd_stop_message", err.message)
        elif code in IMAGE_LIMITS:
            now = _now()
            until = now + 86400 if code == 5004 else _next_midnight_utc(now)
            db.set_setting("sd_images_until", until)
            db.set_setting("sd_images_code", code)
            db.set_setting("sd_images_message", err.message)
        elif action in WAITS or action == "backoff":
            flat = action == "backoff" and (code in DAY_OFF or code not in ERROR_ACTIONS)
            db.set_setting("sd_backoff_for", self._fingerprint() if flat else "")
            if flat:
                wait = 86400
            elif action == "backoff":
                step = _setting_float("sd_backoff_step") or BACKOFF_FIRST / 2
                step = min(step * 2, BACKOFF_MAX)
                db.set_setting("sd_backoff_step", int(step))
                wait = step
            else:
                wait = WAITS[action]
            db.set_setting("sd_backoff_until", _now() + wait)
            db.set_setting("sd_backoff_code", code)
            db.set_setting("sd_backoff_action", action)
            db.set_setting("sd_backoff_message", err.message)
        return err

    def _count_token_request(self) -> None:
        """SD's cap is 100 in a rolling 24 hours from the first request."""
        first, _, n = (db.get_setting("sd_token_requests_day", "") or "").partition(":")
        try:
            first_at, count = float(first), int(n)
        except ValueError:
            first_at, count = 0.0, 0
        now = _now()
        if now >= first_at + 86400:
            first_at, count = now, 0
        if count >= TOKEN_DAILY_CAP:
            raise SdError(0, "CouchElephant asked for too many sign-ins today; "
                             "it tries again tomorrow.", "backoff")
        db.set_setting("sd_token_requests_day", f"{first_at}:{count + 1}")

    def token(self) -> str:
        with _lock:
            have = _tokens.get(self._key)
            if have and have["sha1"] == self._sha1 and _now() < have["expires"]:
                return have["token"]
            self._gate()
            self._count_token_request()
            data = self._send("POST", "/token", json_body={
                "username": self.username, "password": self._sha1}, token=None)
            tok = data.get("token")
            if not tok:
                raise self._fail(9999, "SD sent no token.")
            now = _now()
            # Use SD's own clock for the expiry, but never less than an hour:
            # only a 4006 may say a young token is dead.
            skew = float(data.get("serverTime") or now) - now
            theirs = float(data.get("tokenExpires") or now + 86400) - skew
            expires = max(now + 3600, min(theirs, now + 86400) - 60)
            _tokens[self._key] = {"token": tok, "sha1": self._sha1, "expires": expires}
            db.set_setting("sd_backoff_step", 0)
            return tok

    # ----- one request

    def _http(self, method, url, json_body, token, params=None):
        headers = {"User-Agent": f"CouchElephant/{VERSION}",
                   "Accept-Encoding": "gzip, deflate"}
        if token:
            headers["token"] = token
        try:
            with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as c:
                return c.request(method, url, json=json_body, params=params,
                                 headers=headers)
        except httpx.HTTPError as e:
            # The class of error is enough; the URL and headers stay out.
            raise self._fail(3000, f"Could not reach Schedules Direct ({type(e).__name__}).") from None

    def _read(self, resp, want_bytes=False):
        if want_bytes and resp.status_code == 200 and \
                "json" not in resp.headers.get("content-type", ""):
            return resp.content
        try:
            data = resp.json()
        except ValueError:
            code = 3000 if resp.status_code >= 500 else 9999
            raise self._fail(code, f"SD answered HTTP {resp.status_code}.") from None
        if isinstance(data, dict) and isinstance(data.get("code"), int) and data["code"] != 0:
            raise self._fail(data["code"], data.get("message", ""))
        return data

    def _send(self, method, path, json_body=None, token="", want_bytes=False, params=None):
        resp = self._http(method, self.base + path, json_body, token, params)
        if want_bytes and resp.status_code == 303:
            where = resp.headers.get("location")
            if not where:
                raise self._fail(5000, "SD sent no picture address.")
            # The picture lives on another host: no token goes there.
            resp = self._http("GET", where, None, None)
        return self._read(resp, want_bytes)

    def _call(self, method, path, body=None, want_bytes=False, params=None):
        for attempt in (1, 2):
            self._gate()
            tok = self.token()
            try:
                return self._send(method, path, body, tok, want_bytes, params)
            except SdError as e:
                if e.action != "new_token" or attempt == 2:
                    raise
                # One fresh token, one more try, then give up. If another
                # caller already renewed it, theirs is used.
                with _lock:
                    have = _tokens.get(self._key)
                    if have and have["token"] == tok:
                        del _tokens[self._key]

    def _batched(self, path, items, size, make):
        out = None
        for i in range(0, len(items), size):
            part = self._call("POST", path, make(items[i:i + size]))
            if isinstance(part, dict):
                out = {**(out or {}), **part}
            else:
                out = (out or []) + part
        return out if out is not None else ([] if path != "/schedules/md5" else {})

    # ----- the API

    def headends(self, country, postal) -> list:
        return self._call("GET", "/headends",
                          params={"country": country, "postalcode": postal})

    def lineups(self) -> dict:
        return self._call("GET", "/lineups")

    def lineup_map(self, lineup_id):
        return self._call("GET", f"/lineups/{lineup_id}")

    def add_lineup(self, lineup_id):
        return self._call("PUT", f"/lineups/{lineup_id}")

    def remove_lineup(self, lineup_id):
        return self._call("DELETE", f"/lineups/{lineup_id}")

    def schedule_md5(self, station_ids: list, dates: list):
        return self._batched("/schedules/md5", list(station_ids), BATCH,
                             lambda part: [{"stationID": s, "date": list(dates)}
                                           for s in part])

    def schedules(self, station_ids: list, dates: dict | None = None):
        """Whole schedules, or only the days named in `dates` (station -> days)."""
        return self._batched("/schedules", list(station_ids), BATCH,
                             lambda part: [{"stationID": s, **({"date": dates[s]}
                                                               if dates and s in dates else {})}
                                           for s in part])

    def programs(self, ids: list):
        return self._batched("/programs", list(ids), BATCH, lambda part: part)

    def program_images(self, ids: list):
        return self._batched("/metadata/programs/", list(ids), IMAGE_BATCH,
                             lambda part: part)

    def _whole_url(self, uri: str) -> bytes:
        """A whole URL is fetched as it is: no token, nothing of SD's. At most
        a few redirects, only to http(s), and no more than IMAGE_MAX bytes."""
        try:
            with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as c:
                for hop in range(IMAGE_REDIRECTS + 1):
                    with c.stream("GET", uri, headers={
                            "User-Agent": f"CouchElephant/{VERSION}"}) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            uri = str(resp.url.join(resp.headers.get("location", "")))
                            if hop == IMAGE_REDIRECTS or \
                                    urlparse(uri).scheme not in ("http", "https"):
                                raise SdError(0, "The picture address sent us somewhere "
                                                 "we do not go.", "show")
                            continue
                        return self._read_picture(resp)
        except httpx.HTTPError as e:
            # Another host's trouble is not SD's: no wait is saved.
            raise SdNetworkError(0, f"Could not fetch the picture ({type(e).__name__}).",
                                 "show") from None
        raise SdError(0, "The picture address sent us somewhere we do not go.", "show")

    @staticmethod
    def _read_picture(resp) -> bytes:
        if resp.status_code != 200:
            raise SdError(5000, f"The picture answered HTTP {resp.status_code}.", "show")
        if "image" not in resp.headers.get("content-type", "image"):
            raise SdError(0, "The picture address did not give a picture.", "show")
        body = bytearray()
        for chunk in resp.iter_bytes():
            body += chunk
            if len(body) > IMAGE_MAX:
                raise SdError(0, "The picture is too big.", "show")
        return bytes(body)

    def image(self, uri: str) -> bytes:
        self._image_gate()
        if urlparse(uri).scheme in ("http", "https"):
            return self._whole_url(uri)
        return self._call("GET", "/image/" + uri.lstrip("/"), want_bytes=True)
