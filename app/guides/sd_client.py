"""The Schedules Direct client. It follows the API doc's rules: a token lasts
24 hours and is reused, at most 100 token requests a day, at most 5000 ids a
request, and a refusal is never retried in a loop.

The password never reaches this file, only its SHA1. The token is a secret:
it lives in memory only and is masked out of every message."""
import hashlib
import threading
import time
from datetime import UTC, datetime

import httpx

from .. import db
from ..version import VERSION
from .sd import SD_BASE

TOKEN_DAILY_CAP = 100
BATCH = 5000
IMAGE_BATCH = 500   # SD's own limit for /metadata/programs (code 1009)
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
# 4009 and 4010 start at 6 hours and double up to a day.
BACKOFF_FIRST = 6 * 3600
BACKOFF_MAX = 24 * 3600
WAITS = {"retry_30m": 30 * 60, "wait_15m": 15 * 60}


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
    for c in (4001, 4002, 4003, 4005, 4007, 4008, 4011, 4000, 1001, 1003, 1005,
              1007, 1008, 1011, 1012, 2055, 9999):
        t[c] = "stop"
    # Too many logins, IPs, or image grabs: a long wait that grows.
    for c in (4009, 4010, 1050, 5002, 5003, 5004):
        t[c] = "backoff"
    # The caller's request was refused; tell the person and do not retry.
    for c in (1006, 1009, 2002, 2004, 2005, 2006, 2020, 2050, 2054, 2100, 2101,
              2102, 2103, 2104, 2105, 2106, 2108, 2109, 2200, 2201, 4100, 4101,
              4102, 5000, 6000, 7000, 7010, 7020, 7030):
        t[c] = "show"
    return t


ERROR_ACTIONS = _table()
# Anything not in the table stops this run and shows SD's own message.
UNKNOWN_ACTION = "stop"


class SdError(Exception):
    def __init__(self, code: int, message: str, action: str):
        super().__init__(f"SD {code}: {message}")
        self.code, self.message, self.action = code, message, action


def sha1_of(password: str) -> str:
    return hashlib.sha1(password.encode()).hexdigest()


def _now() -> float:
    return time.time()


def _today() -> str:
    return datetime.fromtimestamp(_now(), UTC).date().isoformat()


# Tokens by (base, user, sha1): memory only, never written anywhere.
_tokens: dict[tuple, tuple[str, float]] = {}
_lock = threading.Lock()


def reset() -> None:
    """Forget the tokens in memory. The settings stay, like a restart."""
    with _lock:
        _tokens.clear()


def _setting_float(key: str) -> float:
    try:
        return float(db.get_setting(key, "0") or 0)
    except ValueError:
        return 0.0


class SdClient:
    def __init__(self, username: str, sha1: str, base: str = SD_BASE):
        self.username, self._sha1, self.base = username, sha1, base.rstrip("/")
        self._stopped: SdError | None = None

    def __repr__(self):
        return f"SdClient({self.username!r}, {self.base!r})"

    # ----- guards, token

    def _mask(self, text: str) -> str:
        key = (self.base, self.username, self._sha1)
        tok = _tokens.get(key)
        for secret in (tok[0] if tok else "", self._sha1):
            if secret:
                text = text.replace(secret, "***")
        return text

    def _gate(self) -> None:
        """Raise without touching the network while we are told to wait."""
        if self._stopped:
            raise self._stopped
        if _now() < _setting_float("sd_backoff_until"):
            raise SdError(int(_setting_float("sd_backoff_code")),
                          db.get_setting("sd_backoff_message", "") or "",
                          db.get_setting("sd_backoff_action", "backoff") or "backoff")

    def _fail(self, code: int, message: str) -> SdError:
        """Turn an SD code into an error and remember what it asks of us."""
        action = ERROR_ACTIONS.get(code, UNKNOWN_ACTION)
        err = SdError(code, self._mask(str(message or "")), action)
        if action == "stop":
            self._stopped = err
        elif action in WAITS or action == "backoff":
            if action == "backoff":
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
        day, _, n = (db.get_setting("sd_token_requests_day", "") or "").partition(":")
        count = int(n) if day == _today() and n.isdigit() else 0
        if count >= TOKEN_DAILY_CAP:
            raise SdError(1050, "The daily limit of token requests is used up.", "stop")
        db.set_setting("sd_token_requests_day", f"{_today()}:{count + 1}")

    def token(self) -> str:
        key = (self.base, self.username, self._sha1)
        with _lock:
            have = _tokens.get(key)
            if have and _now() < have[1]:
                return have[0]
        self._gate()
        self._count_token_request()
        data = self._send("POST", "/token",
                          json_body={"username": self.username, "password": self._sha1},
                          token=None)
        tok = data.get("token")
        if not tok:
            raise self._fail(9999, "SD sent no token.")
        # A margin so a token never dies mid-call.
        expires = min(float(data.get("tokenExpires") or 0) or _now() + 86400,
                      _now() + 86400) - 60
        with _lock:
            _tokens[key] = (tok, expires)
        db.set_setting("sd_backoff_step", 0)
        return tok

    # ----- one request

    def _http(self, method, path, json_body, token):
        headers = {"User-Agent": f"CouchElephant/{VERSION}",
                   "Accept-Encoding": "gzip, deflate"}
        if token:
            headers["token"] = token
        try:
            with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as c:
                return c.request(method, path, json=json_body, headers=headers)
        except httpx.HTTPError as e:
            # The class of error is enough; the URL and headers stay out.
            raise self._fail(3000, f"Could not reach Schedules Direct ({type(e).__name__}).") from None

    def _send(self, method, path, json_body=None, token="", want_bytes=False):
        resp = self._http(method, self.base + path, json_body, token)
        if want_bytes and resp.status_code == 303:
            # The picture lives on another host: no token goes there.
            resp = self._http("GET", resp.headers["location"], None, None)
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

    def _call(self, method, path, body=None, want_bytes=False):
        for attempt in (1, 2):
            self._gate()
            tok = self.token()
            try:
                return self._send(method, path, body, tok, want_bytes)
            except SdError as e:
                if e.action != "new_token" or attempt == 2:
                    raise
                # One fresh token, one more try, then give up.
                with _lock:
                    _tokens.pop((self.base, self.username, self._sha1), None)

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
        return self._call("GET", f"/headends?country={country}&postalcode={postal}")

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

    def schedules(self, station_ids: list):
        return self._batched("/schedules", list(station_ids), BATCH,
                             lambda part: [{"stationID": s} for s in part])

    def programs(self, ids: list):
        return self._batched("/programs", list(ids), BATCH, lambda part: part)

    def program_images(self, ids: list):
        return self._batched("/metadata/programs", list(ids), IMAGE_BATCH,
                             lambda part: part)

    def image(self, uri: str) -> bytes:
        return self._call("GET", "/image/" + uri.lstrip("/"), want_bytes=True)
