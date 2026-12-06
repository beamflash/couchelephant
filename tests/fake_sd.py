"""A fake Schedules Direct server for tests, on 127.0.0.1 and a free port.

Shapes follow SD's JSON API 20141201 wiki page (API-20141201): the token,
headends, lineups, station map, schedules, md5, programs, program art and
image sections, and its Error Response Body and error code table. It never
talks to the real service. Every request is kept in state.requests."""
import base64
import gzip
import hashlib
import http.server
import json
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

STATION = "10021"
PROGRAM_ID = "EP000000010001"
# A 1x1 PNG, served behind the image redirect.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")

# Every code in the doc's Error Codes table (name, message), plus 2105, 6001 and
# 7100 which the doc shows in its examples.
ERRORS = {
    1001: ('INVALID_JSON',
          'Unable to decode JSON'),
    1003: ('USERAGENT_REQUIRED',
          'Did not receive User-Agent in header. See https://github.com/SchedulesDirect/JSON-Service/wiki/API-20141201#tasks-your-client-must-perform'),
    1004: ('TOKEN_MISSING',
          'Token required but not provided in request header.'),
    1005: ('UNKNOWN_CLIENT',
          'Did not recognize the submitted client.'),
    1006: ('MAX_CHUNK_EXCEEDED',
          'The maximum number of elements in a single request is 5000.'),
    1007: ('EMPTY_REQUEST',
          'The request sent to the server was empty.'),
    1008: ('INCORRECT_REQUEST',
          'The request is improperly formatted.'),
    1009: ('MAX_CHUNK_EXCEEDED',
          'The maximum number of elements in a single request is 500.'),
    1010: ('TOKEN_INVALID',
          'Token is not 32 characters.'),
    1011: ('INCORRECT_CONTENT_TYPE',
          'The Content-Type header must be application/json.'),
    1012: ('METHOD_NOT_ALLOWED',
          'This endpoint does not support the HTTP method used.'),
    1050: ('MAX_NO_TOKEN_REQUESTS',
          'Exceeded maximum number of requests for TokenRequired:false endpoint in 24 hours.'),
    2002: ('REQUIRED_REQUEST_MISSING',
          'Did not receive request.'),
    2004: ('REQUIRED_PARAMETER_MISSING:COUNTRY',
          'In order to search for lineups, you must supply a 3-letter country parameter.'),
    2005: ('REQUIRED_PARAMETER_MISSING:POSTALCODE',
          'In order to search for lineups, you must supply a postal code parameter.'),
    2006: ('INVALID_PARAMETER:POSTALCODE',
          'The postal code you submitted is not valid for the country specified.'),
    2020: ('REQUIRED_PARAMETER_MISSING:PERSONID or NAMEID',
          'Request is missing the personID / namedID in the path.'),
    2050: ('INVALID_PARAMETER:COUNTRY',
          'The COUNTRY parameter must be ISO-3166-1 alpha 3. See http://en.wikipedia.org/wiki/ISO_3166-1_alpha-3'),
    2054: ('INVALID_PARAMETER:UNKNOWN REQUEST',
          'Your client may request available data for: COUNTRIES'),
    2055: ('INVALID_PARAMETER:DEBUG',
          'Unexpected debug connection from client.'),
    2100: ('DUPLICATE_LINEUP',
          'Lineup already in account.'),
    2101: ('LINEUP_NOT_FOUND',
          'Lineup not in account. Add lineup to account before requesting mapping.'),
    2102: ('UNKNOWN_LINEUP',
          'Invalid lineup requested. Check your COUNTRY / POSTALCODE combination for validity.'),
    2103: ('INVALID_LINEUP_DELETE',
          'Delete of lineup not in account.'),
    2104: ('LINEUP_WRONG_FORMAT',
          'Lineup must be formatted COUNTRY-LINEUP-DEVICE or COUNTRY-OTA-POSTALCODE'),
    2105: ('INVALID_LINEUP',
          "The lineup you submitted doesn't exist."),
    2106: ('LINEUP_DELETED',
          'The lineup you requested has been deleted from the server.'),
    2108: ('INVALID_COUNTRY',
          'The country you requested is either mis-typed or does not have valid data.'),
    2109: ('INVALID_PERSONID',
          'The personId you requested does not exist.'),
    2200: ('STATIONID_NOT_FOUND',
          'The stationID you requested is not in any of your lineups.'),
    2201: ('STATIONID_DELETED',
          'The stationID you requested has been marked as deleted and will be purged.'),
    3000: ('SERVICE_OFFLINE',
          'Server offline for maintenance.'),
    3001: ('SERVER_BUSY',
          'Server is busy processing other requests. Retry.'),
    3002: ('READ_ONLY',
          'The service is in read-only mode. Write operations are not allowed at this time.'),
    4000: ('INVALID_ENDPOINT',
          'Invalid endpoint.'),
    4001: ('ACCOUNT_EXPIRED',
          'Account expired.'),
    4002: ('INVALID_HASH',
          'Password hash must be lowercase 40 character sha1_hex of password.'),
    4003: ('INVALID_USER',
          'Invalid username or password.'),
    4004: ('ACCOUNT_LOCKOUT',
          'Too many login failures. Locked for 15 minutes.'),
    4005: ('JSON_ACCOUNT_ACCESS_DISABLED',
          'Access to account via JSON has been disabled. Please contact Schedules Direct support: service@schedulesdirect.org for more information or create a support ticket: https://www.schedulesdirect.org/lineupsupport'),
    4006: ('TOKEN_EXPIRED',
          'Token has expired. Request new token.'),
    4007: ('APPLICATION_DISABLED',
          'Application not authorized to use data service.'),
    4008: ('ACCOUNT_INACTIVE',
          'Account inactive.'),
    4009: ('TOO_MANY_LOGINS',
          'Exceeded maximum number of logins in 24 hours. Please contact Schedules Direct support: service@schedulesdirect.org for more information or create a support ticket: https://www.schedulesdirect.org/lineupsupport'),
    4010: ('TOO_MANY_UNIQUE_IPS',
          'Exceeded maximum number of unique IP addresses in 24 hours. Please contact Schedules Direct support: service@schedulesdirect.org for more information or create a support ticket: https://www.schedulesdirect.org/lineupsupport'),
    4011: ('CLIENT_UPGRADE_REQUIRED',
          'This version of the client software is no longer supported. Upgrade to a newer version.'),
    4100: ('MAX_LINEUP_CHANGES_REACHED',
          'Exceeded maximum number of lineup changes for today.'),
    4101: ('MAX_LINEUPS',
          'Exceeded number of lineups for this account.'),
    4102: ('NO_LINEUPS',
          'No lineups have been added to this account.'),
    5000: ('IMAGE_NOT_FOUND',
          'Could not find requested image. Post message to http://forums.schedulesdirect.org/viewforum.php?f=6 if you are having issues.'),
    5002: ('MAX_IMAGE_DOWNLOADS',
          'Maximum image downloads reached. Counter resets at 00:00Z. Post message to http://forums.schedulesdirect.org/viewforum.php?f=6'),
    5003: ('MAX_IMAGE_DOWNLOADS_TRIAL',
          'Maximum image downloads for trial user reached. Counter resets at 00:00Z. Post message to http://forums.schedulesdirect.org/viewforum.php?f=6'),
    5004: ('MAX_IMAGE_INVALID_URI_ERRORS',
          'Exceeded maximum number of invalid URIs in 24 hours. Application is requesting URIs which do not exist. Counter resets every 24h. Post message to http://forums.schedulesdirect.org/viewforum.php?f=6'),
    6000: ('INVALID_PROGRAMID',
          'Could not find requested programID. Permanent failure.'),
    6001: ('PROGRAMID_QUEUED',
          'The programID you requested has been queued for generation but is not yet ready for download. Retry.'),
    7000: ('SCHEDULE_NOT_FOUND',
          'The schedule you requested should be available. Post message to http://forums.schedulesdirect.org/viewforum.php?f=6'),
    7010: ('INVALID_SCHEDULE_REQUEST',
          "The server can't determine whether your schedule is valid or not. Open a support ticket."),
    7020: ('SCHEDULE_RANGE_EXCEEDED',
          "The date that you've requested is outside of the range of the data for that stationID."),
    7030: ('SCHEDULE_NOT_IN_LINEUP',
          'You have requested a schedule which is not in any of your configured lineups.'),
    7100: ('SCHEDULE_QUEUED',
          'The schedule you requested has been queued for generation but is not yet ready for download. Retry.'),
    9999: ('HCF',
          'Unknown error. Open support ticket.'),
}
MAX_LINEUPS = 4
MAX_ADDS = 6


def iso(t=None):
    return datetime.fromtimestamp(t if t is not None else time.time(), UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def error_body(code, extra=None):
    """The documented Error Response Body. 3000 also carries token fields."""
    name, msg = ERRORS[code]
    body = {"response": name, "code": code, "serverID": "20141201.web",
            "message": msg, "datetime": iso()}
    if code == 3000:
        body.update({"token": "CAFEDEADBEEFCAFEDEADBEEFCAFEDEADBEEFCAFE", "tokenExpires": 0})
    body.update(extra or {})
    return body


def md5_22(text):
    """SD's md5 form in schedules and programs: base64 of the digest, no padding."""
    return base64.b64encode(hashlib.md5(text.encode()).digest()).decode().rstrip("=")


def today():
    return datetime.now(UTC).date()


def days_from_today(n=14):
    return [(today() + timedelta(days=i)).isoformat() for i in range(n)]


LINEUP_ID = re.compile(r"^[A-Z]{3}-[A-Za-z0-9]+-[A-Za-z0-9]+$")


class State:
    def __init__(self, error=None):
        self.requests = []
        self.lock = threading.Lock()
        self.tokens = set()
        self.expired = set()
        self.lineups = []          # lineup ids on the account
        self.adds_left = MAX_ADDS
        self.failures = {}         # path prefix -> [body, times left or None]
        if error:
            self.fail(**error)
        self.base = ""

    def fail(self, code=4006, on="/schedules", times=None, **extra):
        """Make a path (and anything below it) answer with an SD error body.
        `times` limits it to that many answers, then the path works again."""
        with self.lock:
            self.failures[on] = [error_body(code, extra), times]

    def clear(self):
        """Drop every injected failure."""
        with self.lock:
            self.failures.clear()

    def failure_for(self, path):
        with self.lock:
            for prefix, item in list(self.failures.items()):
                if path == prefix or path.startswith(prefix + "/"):
                    if item[1] is not None:
                        item[1] -= 1
                        if item[1] <= 0:
                            del self.failures[prefix]
                    return item[0]
        return None

    def expire_token(self):
        """Every token handed out so far stops working (4006)."""
        with self.lock:
            self.expired |= self.tokens

    def paths(self):
        return [r["path"] for r in self.requests]


def _program(pid, start):
    return {"programID": pid, "airDateTime": iso(start), "duration": 1800,
            "md5": md5_22(f"{pid}{start}"), "new": True}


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
            "hasImageArtwork": True, "md5": md5_22(pid)}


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
            err = state.failure_for(path)
            if err:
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
            self._send({"code": 0, "message": "OK", "serverID": "20141201.web",
                        "datetime": iso(), "token": tok,
                        "tokenExpires": int(time.time()) + 86400,
                        "serverTime": int(time.time())})

        def _lineup_ok(self, extra=None):
            return {"response": "OK", "code": 0, "serverID": "20141201.web",
                    "message": "OK", "changesRemaining": state.adds_left,
                    "datetime": iso(), **(extra or {})}

        def _lineup(self, m, lid):
            if not LINEUP_ID.match(lid):
                return self._send(error_body(2104))
            with state.lock:
                if m == "PUT":
                    if lid.endswith("-NOPE"):
                        return self._send(error_body(2105))
                    if lid in state.lineups:
                        return self._send(error_body(2100))
                    if state.adds_left <= 0:
                        return self._send(error_body(4100))
                    if len(state.lineups) >= MAX_LINEUPS:
                        return self._send(error_body(4101))
                    state.lineups.append(lid)
                    state.adds_left -= 1
                    return self._send(self._lineup_ok({"message": "Added lineup."}))
                if m == "DELETE":
                    if lid not in state.lineups:
                        return self._send(error_body(2103))
                    state.lineups.remove(lid)
                    return self._send(self._lineup_ok(
                        {"message": "Deleted Lineup", "changesRemaining": str(state.adds_left)}))
                if m == "GET":
                    if lid not in state.lineups:
                        return self._send(error_body(2101))
            self._send({
                "map": [{"stationID": STATION, "channel": "5.1", "uhfVhf": 5,
                         "atscMajor": 5, "atscMinor": 1}],
                "stations": [{"stationID": STATION, "name": "KCTV", "callsign": "KCTV",
                              "affiliate": "CBS", "broadcastLanguage": ["en"],
                              "descriptionLanguage": ["en"],
                              "logo": {"URL": state.base + "/pic/logo", "height": 1,
                                       "width": 1, "md5": "x"}}],
                "metadata": {"lineup": lid, "modified": iso(), "transport": "Antenna"}})

        def _route(self, m, path, query, body):
            if path == "/headends" and m == "GET":
                return self._send([{"headend": "KS12345", "transport": "Antenna",
                                    "location": "Kansas City",
                                    "lineups": [{"name": "Local Broadcast Listings",
                                                 "lineup": "USA-KS12345-X",
                                                 "uri": "/lineups/USA-KS12345-X"}]}])
            if path == "/lineups" and m == "GET":
                if not state.lineups:
                    return self._send(error_body(4102))
                return self._send({"code": 0, "serverID": "20141201.web", "datetime": iso(),
                                   "lineups": [{"lineup": x, "name": "Local Broadcast Listings",
                                                "transport": "Antenna", "location": "Kansas City",
                                                "uri": "/20141201/lineups/" + x}
                                               for x in list(state.lineups)]})
            if path.startswith("/lineups/"):
                return self._lineup(m, path[len("/lineups/"):])
            if path in ("/schedules", "/schedules/md5") and m == "POST":
                if len(body or []) > 5000:
                    return self._send(error_body(1006))
                return self._schedules(path, body or [])
            if path == "/programs" and m == "POST":
                if len(body or []) > 5000:
                    return self._send(error_body(1006))
                return self._send([_program_obj(p) if p.startswith(("EP", "SH", "MV"))
                                   and len(p) == 14 else
                                   {"programID": p, "response": ERRORS[6000][0], "code": 6000,
                                    "message": ERRORS[6000][1]}
                                   for p in body or []])
            if path == "/metadata/programs" and m == "POST":
                return self._send(error_body(1008), 400)
            if path == "/metadata/programs/" and m == "POST":
                if len(body or []) > 500:
                    return self._send(error_body(1009))
                return self._send([{"programID": p, "data": [
                    {"width": 240, "height": 360, "uri": f"assets/{p}.jpg", "ratio": "2x3",
                     "aspect": "2x3", "category": "Poster Art", "tier": "Series",
                     "lastUpdate": iso()}]} for p in body or []])
            if path.startswith("/image/") and m == "GET":
                if not path.startswith("/image/assets/"):
                    return self._send(error_body(5000))
                # SD sends a 303 to the picture host; the link lives 120 s.
                return self._send(None, status=303, raw=b"",
                                  headers={"Location": state.base + "/pic/" + path[7:],
                                           "Cache-Control": "max-age=120"})
            self._send(error_body(4000), 404)

        def _schedules(self, path, body):
            if path == "/schedules":
                out = []
                for r in body:
                    for d in r.get("date") or days_from_today():
                        out.append({"stationID": r["stationID"], "programs": _day_programs(d),
                                    "metadata": {"modified": iso(), "startDate": d,
                                                 "md5": md5_22(d)}})
                return self._send(out)
            res = {}
            for r in body:
                days = res.setdefault(r["stationID"], {})
                for d in r.get("date") or days_from_today():
                    days[d] = {"code": 0, "message": "OK", "lastModified": iso(),
                               "md5": md5_22(d)}
            self._send(res)

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def do_PUT(self):
            self._go("PUT")

        def do_DELETE(self):
            self._go("DELETE")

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
