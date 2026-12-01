"""A fake Schedules Direct server for tests, on 127.0.0.1 and a free port.

Shapes follow SD's JSON API 20141201 wiki page (API-20141201): the token,
headends, lineups, station map, schedules, md5, programs, program art and
image sections, and its Error Response Body and error code table. It never
talks to the real service. Every request is kept in state.requests."""
import gzip
import hashlib
import http.server
import json
import threading
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

STATION = "10021"
PROGRAM_ID = "EP000000010001"
# A 1x1 PNG, served behind the image redirect.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")

# Error bodies by code: name and message, from SD's error code table.
ERRORS = {
    1004: ("TOKEN_MISSING", "Token not in header or URL"),
    1006: ("MAX_CHUNK_EXCEEDED", "Maximum number of elements exceeded"),
    1009: ("MAX_CHUNK_EXCEEDED", "Maximum of 500 elements exceeded"),
    2100: ("DUPLICATE_LINEUP", "Lineup already in account"),
    2103: ("INVALID_LINEUP_DELETE", "Delete of lineup not in account"),
    3000: ("SERVICE_OFFLINE", "Server offline for maintenance"),
    4002: ("INVALID_HASH", "Password hash is not a 40 character lowercase sha1"),
    4003: ("INVALID_USER", "Invalid user or password"),
    4004: ("ACCOUNT_LOCKOUT", "Account locked for 15 minutes"),
    4006: ("TOKEN_EXPIRED", "Token has expired, request a new one"),
    4009: ("TOO_MANY_LOGINS", "More than 100 token requests in 24 hours"),
    4100: ("MAX_LINEUPS", "Account has the most lineups it may have"),
}
MAX_LINEUPS = 4
MAX_ADDS = 6


def iso(t=None):
    return datetime.fromtimestamp(t if t is not None else time.time(), UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def error_body(code, extra=None):
    name, msg = ERRORS.get(code, ("ERROR", "Error"))
    body = {"response": name, "code": code, "serverID": "fake-sd", "message": msg,
            "datetime": iso(), "serverTime": int(time.time())}
    body.update(extra or {})
    return body


class State:
    def __init__(self, error=None):
        self.requests = []
        self.lock = threading.Lock()
        self.tokens = set()
        self.expired = set()
        self.lineups = []          # lineup ids on the account
        self.adds_left = MAX_ADDS
        self.failures = {}         # path prefix -> error body
        if error:
            self.fail(**error)
        self.base = ""

    def fail(self, code=4006, on="/schedules", **extra):
        """Make a path (and anything below it) answer with an SD error body."""
        self.failures[on] = error_body(code, extra)

    def expire_token(self):
        """Every token handed out so far stops working (4006)."""
        with self.lock:
            self.expired |= self.tokens

    def paths(self):
        return [r["path"] for r in self.requests]


def _program(pid, start):
    return {"programID": pid, "airDateTime": iso(start), "duration": 1800,
            "md5": hashlib.md5(f"{pid}{start}".encode()).hexdigest(), "new": True}


def _day_programs(date):
    base = int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=UTC).timestamp())
    return [_program(PROGRAM_ID, base + 3600), _program("SH000000010000", base + 5400)]


def _program_obj(pid):
    return {"programID": pid, "resourceID": pid,
            "titles": [{"title120": "Evening News"}],
            "descriptions": {"description100": [
                {"descriptionLanguage": "en", "description": "Local news."}]},
            "originalAirDate": "2026-01-01", "showType": "Series", "entityType": "Episode",
            "genres": ["News"], "episodeTitle150": "Tonight", "duration": 1800,
            "metadata": [{"Gracenote": {"season": 1, "episode": 1}}],
            "hasImageArtwork": True, "md5": hashlib.md5(pid.encode()).hexdigest()}


def make_handler(state):
    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, obj, status=200, raw=None, headers=None):
            body = raw if raw is not None else json.dumps(obj).encode()
            h = dict(headers or {})
            if raw is None and "gzip" in self.headers.get("Accept-Encoding", ""):
                body = gzip.compress(body)
                h["Content-Encoding"] = "gzip"
            self.send_response(status)
            h.setdefault("Content-Type", "application/json")
            h["Content-Length"] = str(len(body))
            for k, v in h.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            if self.headers.get("Content-Encoding") == "gzip" and raw:
                raw = gzip.decompress(raw)
            return json.loads(raw) if raw else None

        def _go(self, method):
            u = urlparse(self.path)
            path = u.path
            body = self._body()
            with state.lock:
                state.requests.append({"method": method, "path": path, "query": u.query,
                                       "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": body})
            for prefix, err in state.failures.items():
                if path == prefix or path.startswith(prefix + "/"):
                    return self._send(err)
            if path.startswith("/pic/"):
                return self._send(None, raw=PNG, headers={"Content-Type": "image/png"})
            if path == "/token" and method == "POST":
                return self._token(body or {})
            tok = self.headers.get("token") or parse_qs(u.query).get("token", [""])[0]
            if not tok:
                return self._send(error_body(1004))
            if tok in state.expired or tok not in state.tokens:
                return self._send(error_body(4006))
            self._route(method, path, u.query, body)

        def _token(self, b):
            pw = b.get("password", "")
            if len(pw) != 40 or pw != pw.lower():
                return self._send(error_body(4002))
            tok = hashlib.md5(f"{len(state.tokens)}{time.time()}".encode()).hexdigest()
            with state.lock:
                state.tokens.add(tok)
            self._send({"code": 0, "message": "OK", "serverID": "fake-sd",
                        "datetime": iso(), "token": tok,
                        "tokenExpires": int(time.time()) + 86400,
                        "serverTime": int(time.time())})

        def _lineup_ok(self, extra=None):
            return {"response": "OK", "code": 0, "serverID": "fake-sd",
                    "message": "OK", "changesRemaining": state.adds_left,
                    "datetime": iso(), **(extra or {})}

        def _route(self, m, path, query, body):
            if path == "/headends" and m == "GET":
                return self._send([{"headend": "KS12345", "transport": "Antenna",
                                    "location": "Kansas City",
                                    "lineups": [{"name": "Local Broadcast Listings",
                                                 "lineup": "USA-KS12345-X",
                                                 "uri": "/lineups/USA-KS12345-X"}]}])
            if path == "/lineups" and m == "GET":
                return self._send({"code": 0, "serverID": "fake-sd", "datetime": iso(),
                                   "lineups": [{"lineup": x, "name": "Local Broadcast Listings",
                                                "transport": "Antenna", "location": "Kansas City",
                                                "uri": "/20141201/lineups/" + x}
                                               for x in state.lineups]})
            if path.startswith("/lineups/"):
                lid = path[len("/lineups/"):]
                if m == "PUT":
                    if lid in state.lineups:
                        return self._send(error_body(2100))
                    if len(state.lineups) >= MAX_LINEUPS or state.adds_left <= 0:
                        return self._send(error_body(4100))
                    state.lineups.append(lid)
                    state.adds_left -= 1
                    return self._send(self._lineup_ok())
                if m == "DELETE":
                    if lid not in state.lineups:
                        return self._send(error_body(2103))
                    state.lineups.remove(lid)
                    return self._send(self._lineup_ok({"changesRemaining": str(state.adds_left)}))
                if m == "GET":
                    return self._send({
                        "map": [{"stationID": STATION, "channel": "5.1", "atscMajor": 5,
                                 "atscMinor": 1}],
                        "stations": [{"stationID": STATION, "name": "KCTV", "callsign": "KCTV",
                                      "affiliate": "CBS", "broadcastLanguage": ["en"],
                                      "descriptionLanguage": ["en"],
                                      "logo": {"URL": state.base + "/pic/logo", "height": 1,
                                               "width": 1, "md5": "x"}}],
                        "metadata": {"lineup": lid, "modified": iso(), "transport": "Antenna"}})
            if path in ("/schedules", "/schedules/md5") and m == "POST":
                if len(body or []) > 5000:
                    return self._send(error_body(1006))
                return self._schedules(path, body or [])
            if path == "/programs" and m == "POST":
                if len(body or []) > 5000:
                    return self._send(error_body(1006))
                return self._send([_program_obj(p) if p.startswith(("EP", "SH", "MV"))
                                   and len(p) == 14 else
                                   {"programID": p, "code": 6000, "message": "Invalid programID"}
                                   for p in body or []])
            if path == "/metadata/programs" and m == "POST":
                if len(body or []) > 500:
                    return self._send(error_body(1009))
                return self._send([{"programID": p, "data": [
                    {"width": 240, "height": 360, "uri": f"assets/{p}.jpg", "ratio": "2x3",
                     "aspect": "2x3", "category": "Poster Art", "tier": "Series",
                     "lastUpdate": iso()}]} for p in body or []])
            if path.startswith("/image/") and m == "GET":
                # SD sends a 303 to the picture host; the link lives 120 s.
                return self._send(None, status=303, raw=b"",
                                  headers={"Location": state.base + "/pic/" + path[7:],
                                           "Cache-Control": "max-age=120"})
            self._send(
                       {"response": "INVALID_ENDPOINT", "code": 4000, "serverID": "fake-sd",
                        "message": "Invalid endpoint", "datetime": iso()}, 404)

        def _schedules(self, path, body):
            if path == "/schedules":
                out = []
                for r in body:
                    for d in r.get("date", []):
                        out.append({"stationID": r["stationID"], "programs": _day_programs(d),
                                    "metadata": {"modified": iso(), "startDate": d,
                                                 "md5": hashlib.md5(d.encode()).hexdigest()}})
                return self._send(out)
            res = {}
            for r in body:
                days = res.setdefault(r["stationID"], {})
                for d in r.get("date") or ["2026-12-01"]:
                    days[d] = {"code": 0, "message": "OK", "lastModified": iso(),
                               "md5": hashlib.md5(d.encode()).hexdigest()}
            self._send(res)

        def do_GET(self): self._go("GET")
        def do_POST(self): self._go("POST")
        def do_PUT(self): self._go("PUT")
        def do_DELETE(self): self._go("DELETE")

    return H


def start(error: dict | None = None):
    """Start the fake. Returns (base_url, stop, state). Call stop() in teardown."""
    state = State(error)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    srv.daemon_threads = True
    state.base = f"http://127.0.0.1:{srv.server_address[1]}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    def stop():
        srv.shutdown()
        srv.server_close()
        t.join(5)

    return state.base, stop, state
