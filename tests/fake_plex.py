"""A Plex Media Server that answers like the real one, including its quirks.

Canned responses, served over real HTTP on localhost, so `plex.py` is exercised
through httpx rather than mocked away. The quirks are the point: the responses
here reproduce the behaviour that cost debugging rounds against the live
server, so a regression in the client is caught here rather than in front of a
DVR.

Reproduced faithfully:
  - a bulk section listing carries Genre but NOT Team
  - per-programme metadata carries Team
  - a sports programme that has no Team array at all, which is most of them
  - `/butler` is NOT wrapped in a MediaContainer, unlike everything else
  - a guid that arrives percent-encoded twice is answered 400
  - a create returns the new subscription key in its body
  - `oneShot` comes back as the string 'true'
  - `mediaIndex` is a string
  - a subscription body carries Directory for a series, Video for an event
"""
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

PROVIDER = "tv.plex.providers.epg.cloud:5"

# Verbatim from a live server on 2026-09-14, ninety seconds after the box it
# runs on had rebooted. A server that is coming up answers EVERY request this
# way, and the wording is the only thing that tells it apart from a server that
# is broken, so the fake reproduces it to the character.
MAINTENANCE = {
    "code": 503,
    "title": "Maintenance",
    "status": "Plex Media Server is currently running startup maintenance tasks.",
}

# One live game and its repeat, on two channels, plus an ordinary episode and
# a DRM-locked airing. Enough to exercise every choice the app makes.
GAME_GUID = "plex://episode/game1"
EPISODE_GUID = "plex://episode/ep1"
DRM_GUID = "plex://episode/drm1"
NO_TEAM_GUID = "plex://episode/shop1"

CHANNELS = {
    "41.1": ("KQGGDT", "41.1 KQGGDT (NBC)", "id-41-1"),
    "38.1": ("WQFFDT", "38.1 WQFFDT (Independent)", "id-38-1"),
    "9.1": ("WQDDDT", "9.1 WQDDDT (ABC)", "id-9-1"),
    "5.1": ("KQCCDT", "5.1 KQCCDT (CBS)", "id-5-1"),
}

# The guide has to sit inside the app's own horizons: `passes._future` looks
# thirty days ahead, and the grid draws around the current time. So the anchor
# is soon rather than a fixed far-future epoch, and every other time is derived
# from it, which keeps assertions exact without pinning them to a date.
#
# It is computed once, at import, so one run sees one guide.
#
# A FULL HOUR OF SLACK, NOT THE NEXT HALF HOUR. This used to round up to the
# next 1800-second boundary, which gives the suite anywhere between thirty
# minutes and nothing at all: start a run at :29:50 and the live game has
# already kicked off by the time the tests reach it. Every check that reads a
# FUTURE booking then finds no rows, silently, and reports zero of everything.
#
# It cost a release. On 2026-09-01 the publish job for v1.0.5 failed on
# `test_a_full_sync_runs_the_check` at 15:30:07 against an anchor of 15:30:00,
# while CI on the identical commit passed minutes earlier. A test that depends
# on which side of the half hour you push is not a test.
#
# Adding 90 minutes to the half-hour floor gives 60 to 90 minutes of runway for
# a suite that now takes ~35 minutes on CI, while staying well inside
# `verify.repair_lead` (two hours), so a repair is still refused for the live
# game and the tests that reach the repair path still have to move it themselves.
LIVE_AT = int(os.environ.get("COUCHELEPHANT_FAKE_ANCHOR")
              or (int(time.time()) // 1800) * 1800 + 5400)
REPEAT_AT = LIVE_AT + 2 * 86400
EPISODE_AT = LIVE_AT + 3600
DRM_AT = LIVE_AT + 7200
NO_TEAM_AT = LIVE_AT + 10800


def _media(vcn, begins, premiere=False, drm=False, res="720"):
    cs, title, ident = CHANNELS[vcn]
    m = {
        "id": f"{vcn}-{begins}", "channelVcn": vcn, "channelCallSign": cs,
        "channelTitle": title, "channelIdentifier": ident,
        "beginsAt": begins, "endsAt": begins + 7200,
        "videoResolution": res, "protocol": "livetv",
        "channelThumb": "http://127.0.0.1:1/logo.png",
    }
    if premiere:
        m["premiere"] = "1"
    if drm:
        m["drm"] = True
    return m


SPORTS_ITEMS = [{
    "guid": GAME_GUID, "ratingKey": "plex%3A%2F%2Fepisode%2Fgame1",
    "title": "Chiefs at Buccaneers", "grandparentTitle": "NFL Football",
    "summary": "A game.", "type": "episode", "year": 2026,
    "duration": 7_200_000,
    # No contentRating on purpose. Most sport in a real guide carries none,
    # which is what makes blank handling worth testing.
    "Genre": [{"tag": "Football"}],
    # A bulk listing carries no Team. This is the quirk B1 depended on.
    "Media": [_media("41.1", LIVE_AT, premiere=True),
              _media("38.1", REPEAT_AT)],
}, {
    # Sport, but not a game: a studio show with no Team array anywhere. Plex
    # answers 200 and simply omits Team, so enrichment can never fill this row
    # in. Most of a real guide's sports section looks like this, which is why
    # an attempt has to be written down even when it finds nothing.
    "guid": NO_TEAM_GUID, "ratingKey": "plex%3A%2F%2Fepisode%2Fshop1",
    "title": "Football Fan Shop", "grandparentTitle": "Football Fan Shop",
    "summary": "Merchandise.", "type": "episode", "year": 2026,
    "duration": 1_800_000,
    "Genre": [{"tag": "Sports talk"}],
    "Media": [_media("38.1", NO_TEAM_AT)],
}]

SHOW_ITEMS = [{
    "guid": EPISODE_GUID, "ratingKey": "plex%3A%2F%2Fepisode%2Fep1",
    "title": "Quiz Night", "grandparentTitle": "Quiz Show",
    "summary": "An episode.", "type": "episode", "year": 2026,
    "contentRating": "TV-PG", "duration": 3_600_000,
    "Genre": [{"tag": "Game Show"}, {"tag": "Comedy"}],
    "Media": [_media("9.1", EPISODE_AT, premiere=True, res="1080")],
}, {
    "guid": DRM_GUID, "ratingKey": "plex%3A%2F%2Fepisode%2Fdrm1",
    "title": "Locked Broadcast", "grandparentTitle": "Locked",
    "summary": "Encrypted.", "type": "episode", "year": 2020,
    "contentRating": "TV-MA", "duration": 5_400_000,
    "Genre": [{"tag": "Drama"}],
    "Media": [_media("5.1", DRM_AT, premiere=True, drm=True)],
}]

TEAMS = [{"key": "236", "title": "Kansas City Chiefs"},
         {"key": "237", "title": "Tampa Bay Buccaneers"}]

TEAM_TAGS = {GAME_GUID: [{"id": 236, "tag": "Kansas City Chiefs"},
                         {"id": 237, "tag": "Tampa Bay Buccaneers"}]}

MOVIE_ITEMS = []

# A guide big enough to photograph. Tests want the smallest one that proves
# the behaviour; the README wants a screen with television on it. Same server,
# same shapes, more rows. See tests/demo_guide.py.
if os.environ.get("COUCHELEPHANT_DEMO_GUIDE") == "1":
    from tests import demo_guide as _demo

    CHANNELS = {vcn: (call, title, f"id-{vcn.replace('.', '-')}")
                for vcn, (call, title) in _demo.CHANNELS.items()}
    SPORTS_ITEMS, SHOW_ITEMS, MOVIE_ITEMS, TEAM_TAGS = _demo.build(LIVE_AT, _media)
    TEAMS = [{"key": str(i), "title": n} for i, n in _demo.TEAMS]


def _settings(recurring=False):
    """As the real server sends them, summary and all.

    Plex writes a `summary` for every setting. They matter here because the
    panel shows them, and one of them ("Detect commercials") is long enough
    that rendering it inline pushed a single row past six hundred pixels.

    `recurring` says which template this is. A real server offers a different
    list per template, and the one-shot list is the shorter one. Sending it a
    setting it did not offer is a 400, so the two lists must not be merged
    here: that is what let a booking fail against Plex for three weeks while
    every test passed.
    """
    return [
        {"id": "minVideoQuality", "value": "0", "type": "int",
         "label": "Resolution", "enumValues": "0:Prefer HD|720:HD only",
         "summary": "Choose the minimum resolution for airings to be recorded."},
        {"id": "replaceLowerQuality", "value": "false", "type": "bool",
         "label": "Replace lower resolution items",
         "summary": "Set whether items in your library may be replaced by higher "
                    "resolution recordings."},
        {"id": "recordPartials", "value": "true", "type": "bool",
         "label": "Allow partial airings",
         "summary": "Choose whether a recording may begin for an airing already "
                    "in progress."},
        {"id": "startOffsetMinutes", "value": "0", "type": "int",
         "label": "Minutes before start",
         "summary": "Increase the recording duration by adding minutes before "
                    "the scheduled time."},
        {"id": "endOffsetMinutes", "value": "0", "type": "int",
         "label": "Minutes after end",
         # No list of allowed values, so the field takes any number.
         "summary": "Increase the recording duration by adding minutes after "
                    "the scheduled time."},
        {"id": "comskipMethod", "value": "0", "type": "int",
         "label": "Detect commercials",
         # A dropdown, and a wide one. The fake used to send this as a plain
         # number, so the option grid was easier here than on a real server
         # and a truncated label passed the test.
         "enumValues": "0:Disabled|1:Detect and delete commercials"
                       "|2:Detect commercials and mark for skip",
         # The long one. Inline it was twenty lines.
         "summary": "Attempt to automatically detect and remove commercials from "
                    "recordings. This process may take a long time and cause high "
                    "CPU usage. 'Detect and delete commercials' will delete "
                    "detected commercial footage from your video files."},
        {"id": "lineupChannel", "value": "", "type": "text",
         "label": "Limit to channel",
         "enumValues": ":Any|id-41-1:41.1 KQGGDT (NBC)"},
        {"id": "startTimeslot", "value": "-1", "type": "int",
         "label": "Limit to airing time",
         # URL encoded inside the enum, as Plex really sends it.
         "enumValues": f"-1:Any|{LIVE_AT}:07%3A00 PM"},
        # No label: plumbing, and must stay hidden.
        {"id": "oneShot", "value": "false", "type": "bool", "label": ""},
        {"id": "comskipEnabled", "value": "-1", "type": "int", "label": ""},
    ] + ([
        # A recurring rule can honour these. A one-shot booking cannot, so the
        # real server does not offer them on the one-shot template at all.
        {"id": "onlyNewAirings", "value": "1", "type": "int", "label": "Airings"},
        {"id": "autoDeletionItemPolicyWatchedLibrary", "value": "0", "type": "int",
         "label": "Delete episodes after playing"},
    ] if recurring else [])


def _public(item):
    return {k: v for k, v in item.items() if not k.startswith("_")}


def _remove_item_files(item):
    """Delete the item's file in the fake library, as a Plex allowed to would."""
    path = item.get("_local")
    if path and os.path.exists(path):
        os.remove(path)
    for g in list(STATE.grabs.values()):
        if g.get("_item") == item.get("ratingKey"):
            STATE.grabs.pop(g["id"], None)


def _setting_ids(recurring):
    return {s["id"] for s in _settings(recurring)}


# Which settings are booleans. Only those come back as "true"/"false"; an int
# setting comes back as the number it was given.
#
# This fake used to answer "true" to any value of "1", so `startOffsetMinutes:
# 1` read back as `true`. That is not what the real server does, and the
# difference hid a panel showing "Starts true" instead of "Starts 1 minute
# early". A fake that is merely DIFFERENT from the real server is as useless
# as one that is more permissive.
_BOOL_SETTINGS = {s["id"] for s in _settings(True) + _settings(False)
                  if s.get("type") == "bool"}


def _as_plex_answers(key, value):
    if key in _BOOL_SETTINGS:
        return "true" if str(value).lower() in ("1", "true") else "false"
    return str(value)


class State:
    """What the fake server remembers, so tests can assert on it."""

    def __init__(self):
        self.subscriptions = {}
        self.next_key = 100
        self.created = []          # every create, with its parsed parameters
        self.edited = []           # every settings edit in place
        self.deleted = []
        self.metadata_calls = 0
        self.drop_next_create = False   # make Plex discard what it just made
        self.seen_urls = []        # every request line, to check what leaks
        # What the DVR reports about its own upkeep. A health check reads
        # these, so a test drives them directly rather than waiting a week.
        self.refreshed_at = None        # None means "as of now"
        self.epg_task_enabled = True
        self.epg_task_interval = 1
        self.serve_butler = True        # a server too old to have /butler
        # How many more requests answer 503 Maintenance, the way a server that
        # has just started does. Set by `maintenance()`.
        self.maintenance_calls = 0
        self.maintenance_served = 0
        self.reset()

    def reset(self):
        self.subscriptions = {}
        self.next_key = 100
        self.created = []
        self.edited = []
        self.deleted = []
        self.metadata_calls = 0
        self.drop_next_create = False
        self.seen_urls = []
        self.refreshed_at = None
        self.epg_task_enabled = True
        self.epg_task_interval = 1
        self.serve_butler = True
        self.maintenance_calls = 0
        self.maintenance_served = 0
        # The library side, for a recording handed over. A scan lists whatever
        # .ts files are in the scratch library folder, the way the real one
        # lists what is on its disk. `scan_blind` is a Plex that is asked to
        # scan and finds nothing.
        self.scans = []         # (section, path) of every scan asked for
        self.library = {}       # file name -> ratingKey, as of the last scan
        self.scan_blind = False
        # Shows Plex already has: key -> {"title", "eps": [{ratingKey, title,
        # parentIndex, index, files}]}. A scanned file named SxxEyy joins the
        # episode with that number as another Part, as the real Plex does,
        # and that episode keeps its old addedAt: it is never a new item.
        self.shows = {}
        self.sections = None    # a test's own library sections, instead of the two below
        self.positions = {}     # ratingKey -> milliseconds
        self.library_deleted = []   # ratingKeys a client asked to delete
        # What the guide has since done to its own listings. A refresh re-times
        # a broadcast and renumbers it, and it drops programmes off the end of
        # the window. Both are ordinary, both move the identity the app books
        # against, so the fake has to be able to do them.
        self.moves = {}         # (programme guid, old beginsAt) -> new beginsAt
        self.gone = set()       # programmes the guide no longer carries
        # A guide refresh that renumbers everything without moving anything.
        # Plex does this on its own, and it is the half of a refresh that is
        # invisible from the outside: the same broadcast, a different id.
        self.id_suffix = ""
        # Sports listings a test adds on top of the fixed guide: a generic
        # "NFL Football" slot, and the named game that later replaces it.
        self.extra_sports = []
        self.extra_tags = {}
        # The DVR side, driven by tests/fake_plex_dvr.py. `grabs` is the
        # schedule's in-progress and finished operations (grab id -> the
        # MediaGrabOperation as Plex sends it). `items` is the library's
        # recordings (ratingKey -> item; keys starting "_" are private to the
        # fake and never served). `dvr_settings` is served in /livetv/dvrs.
        self.grabs = {}
        self.items = {}
        self.dvr_settings = {"comskipEnabled": "false", "comskipMethod": "0"}
        self.item_deleted = []   # ratingKeys deleted through the library
        self.requests = []       # (method, path) of every request, for read-only checks


STATE = State()


def maintenance(calls=1):
    """The next `calls` requests answer as a server that is still starting."""
    STATE.maintenance_calls = int(calls)


def move_broadcast(guid, was, now_at):
    """The guide re-times one broadcast, the way a guide refresh does."""
    STATE.moves[(guid, int(was))] = int(now_at)


def drop_from_guide(guid):
    """The guide stops carrying a programme at all."""
    STATE.gone.add(guid)


def renumber(suffix="r2"):
    """A guide refresh mints new ids for the same broadcasts.

    Plex does this by itself, and nothing about the broadcast changes: same
    channel, same time, new id. One game here collected nine ids over three
    weeks.
    """
    STATE.id_suffix = suffix


def generic_slot(guid, vcn, begins):
    """The guide lists a game in this slot without saying who is playing.

    Exactly as Gracenote sends a regional NFL window before the broadcaster
    assigns it: titled with the league, no Team array, a stock summary.
    Measured on a live guide on 2026-09-27, a week before kickoff.
    """
    STATE.extra_sports.append({
        "guid": guid, "ratingKey": urllib.parse.quote(guid, safe=""),
        "title": "NFL Football", "grandparentTitle": "NFL Football",
        "summary": "Football action from around the National Football League.",
        "type": "episode", "year": 2026, "duration": 10_800_000,
        "Genre": [{"tag": "Football"}],
        "Media": [_media(vcn, begins, premiere=True)],
    })


def name_the_game(generic_guid, guid, title, teams, vcn=None, begins=None):
    """The guide names the game: the generic listing goes, a named one comes.

    A different guid, not the old one edited. On the live guide the generic
    slots carry fresh guids minted with the week's paid programming, and the
    named games carry guids minted months earlier with the season.
    """
    old = next(m for m in STATE.extra_sports if m["guid"] == generic_guid)
    was = old["Media"][0]
    STATE.extra_sports.remove(old)
    STATE.extra_sports.append({
        "guid": guid, "ratingKey": urllib.parse.quote(guid, safe=""),
        "title": title, "grandparentTitle": "NFL Football",
        "summary": f"{title}.", "type": "episode", "year": 2026,
        "duration": 10_800_000, "Genre": [{"tag": "Football"}],
        "Media": [_media(vcn or was["channelVcn"],
                         begins if begins is not None else was["beginsAt"],
                         premiere=True)],
    })
    STATE.extra_tags[guid] = [{"id": 900 + i, "tag": t} for i, t in enumerate(teams)]


def _tags(guid):
    return STATE.extra_tags.get(guid) or TEAM_TAGS.get(guid)


def _as_the_guide_has_it(item):
    """One item as the guide carries it now, with any re-timing applied.

    The airing id is minted from the slot, so moving a broadcast renumbers it.
    That is not incidental: the renumbering is what breaks every lookup the
    app makes by airing id, and a fake that moved the time but kept the id
    would test a world that does not exist.
    """
    media = []
    for m in (item.get("Media") or []):
        moved = STATE.moves.get((item["guid"], int(m["beginsAt"])))
        if moved is not None:
            m = dict(m, beginsAt=moved, endsAt=moved + (m["endsAt"] - m["beginsAt"]))
            m["id"] = f"{m['channelVcn']}-{moved}"
        if STATE.id_suffix:
            m = dict(m, id=f"{m['id']}-{STATE.id_suffix}")
        media.append(m)
    return dict(item, Media=media)


def _items(src):
    """Everything in one section, as the guide stands now."""
    if src is SPORTS_ITEMS:
        src = list(src) + STATE.extra_sports
    return [_as_the_guide_has_it(m) for m in src if m["guid"] not in STATE.gone]


def _current_media(guid):
    for src in (SPORTS_ITEMS, SHOW_ITEMS, MOVIE_ITEMS):
        for m in _items(src):
            if m["guid"] == guid:
                return m.get("Media") or []
    return []


def _scheduled_meta(sub):
    """What this subscription has scheduled, or None if it has nothing.

    A pinned one-shot names one slot. Move that broadcast in the guide and the
    pin names nothing, so the server schedules nothing against the
    subscription. It does not delete the subscription either, which is how an
    orphan comes to exist.

    Measured on a live DVR on 2026-09-13: a game that shifted fifteen minutes
    left its old subscription holding no grab at all, while a second
    subscription booked at the new time recorded it. This fake used to answer
    with the frozen old listing for ever, which hid the whole consequence.
    """
    meta = sub["_meta"]
    if int(sub.get("type") or 4) != 4:
        return meta                       # a recurring rule is not pinned
    pinned = sub.get("_pinned")
    if not pinned or pinned == "-1":
        return meta
    media = [m for m in _current_media(meta["guid"])
             if str(m["beginsAt"]) == str(pinned)]
    return dict(meta, Media=media) if media else None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def parse_request(self):
        ok = super().parse_request()
        if ok:
            STATE.requests.append((self.command, self.path))
        return ok

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, text, code=200):
        """Plex's error pages are HTML, not JSON, which is half of why its 400
        on a bad setting reads as a network fault rather than a bad request."""
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _container(self, **kw):
        self._send({"MediaContainer": dict(kw)})

    def _still_starting(self):
        """Answer as a server in startup maintenance, if a test asked for one.

        Every verb, because the real server is not selectively available: it
        holds the whole API at 503 until its startup tasks finish.
        """
        if STATE.maintenance_calls <= 0:
            return False
        STATE.maintenance_calls -= 1
        STATE.maintenance_served += 1
        self._send(MAINTENANCE, 503)
        return True

    def do_GET(self):
        STATE.seen_urls.append(self.path)
        if self._still_starting():
            return
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path

        if p == "/":
            return self._container(friendlyName="fakeplex", version="1.0.0-test")

        if p == "/butler":
            if not STATE.serve_butler:
                return self._send({"error": "no such route"}, 404)
            # The trap: this one is NOT a MediaContainer. Unwrapping it the
            # usual way gives an empty dict, which a health check would read
            # as "Plex has no scheduled tasks" and act on.
            return self._send({"ButlerTasks": {"ButlerTask": [
                {"name": "BackupDatabase", "interval": 3, "enabled": True},
                {"name": "RefreshEpgGuides",
                 "interval": STATE.epg_task_interval,
                 "enabled": STATE.epg_task_enabled},
                {"name": "RefreshLibraries", "interval": 1, "enabled": True},
            ]}})

        if p == "/livetv/dvrs":
            return self._container(Dvr=[{
                "key": "5", "epgIdentifier": PROVIDER,
                "lineupTitle": "Test Lineup",
                "refreshedAt": (STATE.refreshed_at
                                if STATE.refreshed_at is not None
                                else int(time.time())),
                "Setting": [{"id": k, "value": v}
                            for k, v in STATE.dvr_settings.items()],
                "Device": [{"key": "1", "ChannelMapping": [
                    {"deviceIdentifier": v, "channelKey": c[2]}
                    for v, c in CHANNELS.items()]}],
            }])

        if p == f"/{PROVIDER}/sections":
            return self._container(Directory=[
                {"key": "1", "title": "Shows"},
                {"key": "2", "title": "Movies"},
                {"key": "3", "title": "Sports"}])

        if p.startswith(f"/{PROVIDER}/sections/") and p.endswith("/all"):
            section = p.split("/")[-2]
            itype = (q.get("type") or ["4"])[0]
            # Querying a section with the wrong type returns nothing rather
            # than erroring, exactly as the real server does.
            if section == "3" and itype == "4":
                return self._container(Metadata=_items(SPORTS_ITEMS))
            if section == "1" and itype == "4":
                return self._container(Metadata=_items(SHOW_ITEMS))
            if section == "2" and itype == "1":
                return self._container(Metadata=_items(MOVIE_ITEMS))
            return self._container(Metadata=[])

        if p.endswith("/team"):
            return self._container(Directory=TEAMS)

        if p.startswith(f"/{PROVIDER}/metadata/"):
            STATE.metadata_calls += 1
            key = urllib.parse.unquote(p.rsplit("/", 1)[-1])
            item = None
            for src in (SPORTS_ITEMS, SHOW_ITEMS, MOVIE_ITEMS):
                for m in _items(src):
                    if urllib.parse.unquote(m["ratingKey"]) == key:
                        item = dict(m)
            if not item:
                return self._send({"error": "no such item"}, 404)
            tags = _tags(item["guid"])
            if tags:
                item["Team"] = tags
            return self._container(Metadata=[item])

        if p == "/media/subscriptions/template":
            # A Plex server in another language localizes these titles. The
            # app must not care, so the suite can ask for German ones.
            de = os.environ.get("COUCHELEPHANT_FAKE_LANG") == "de"

            guid = (q.get("guid") or [""])[0]
            # The trap: a guid that was already percent-encoded and then
            # encoded again by the client. The real server answers 400.
            if "%3A" in guid or "%2F" in guid:
                return self._send({"error": "bad guid"}, 400)
            if not guid.startswith("plex://"):
                return self._send({"error": "bad guid"}, 400)
            g = urllib.parse.quote(guid, safe='')
            tags = _tags(guid)
            if tags:
                # A game, in the real server's order: the single event, then
                # the whole league, then one rule per team. The league sitting
                # in front of the team is what once turned "follow the
                # Chiefs" into "record every NFL game".
                league = next((m.get("grandparentTitle") for src in (SPORTS_ITEMS,)
                               for m in src if m["guid"] == guid), "Sport")
                subs = [{"title": "Diese Sendung" if de else "This Event",
                         "type": 4, "targetLibrarySectionID": 2,
                         "parameters": f"hints%5Bguid%5D={g}", "Setting": _settings()},
                        {"title": (f"Alle {league}-Sendungen" if de
                                   else f"All {league} Events"), "type": 2,
                         "targetLibrarySectionID": 2,
                         "parameters": f"hints%5Bguid%5D={g}&hints%5Bleague%5D=1",
                         "Setting": _settings(recurring=True)}]
                for t in tags:
                    # A real server answers 15 for a team, not 2. Only 4 means
                    # one broadcast; every other type recurs.
                    subs.append({"title": (f"Alle {t['tag']}-Sendungen" if de
                                          else f"All {t['tag']} Events"), "type": 15,
                                 "targetLibrarySectionID": 2,
                                 "parameters": f"hints%5Bguid%5D={g}&hints%5Bteam%5D={t['id']}",
                                 "Setting": _settings(recurring=True)})
                return self._container(SubscriptionTemplate=[{"MediaSubscription": subs}])
            return self._container(SubscriptionTemplate=[{
                "MediaSubscription": [
                    {"title": "Diese Folge" if de else "This Episode", "type": 4,
                     "targetLibrarySectionID": 2,
                     "parameters": f"hints%5Bguid%5D={g}",
                     "Setting": _settings()},
                    {"title": "Alle Folgen" if de else "All Episodes", "type": 2,
                     "targetLibrarySectionID": 2,
                     "parameters": f"hints%5Bguid%5D={g}",
                     "Setting": _settings(recurring=True)},
                ]}])

        if p == "/media/subscriptions":
            return self._container(
                size=len(STATE.subscriptions),
                MediaSubscription=list(STATE.subscriptions.values()))

        if p == "/media/subscriptions/scheduled":
            ops = []
            for key, sub in STATE.subscriptions.items():
                meta = _scheduled_meta(sub)
                if meta is None:
                    # Pinned to a slot the guide no longer has. The server
                    # schedules nothing and keeps the subscription.
                    continue
                ops.append({
                    "id": f"op-{key}",
                    "mediaSubscriptionID": key,
                    # A string, as the real server sends it.
                    "mediaIndex": "0",
                    "status": "scheduled",
                    "Metadata": meta,
                })
            ops.extend(_public(g) for g in STATE.grabs.values())
            return self._container(MediaGrabOperation=ops)

        if p.startswith("/media/subscriptions/"):
            key = p.rsplit("/", 1)[-1]
            sub = STATE.subscriptions.get(key)
            if not sub:
                return self._send({"error": "gone"}, 404)
            return self._container(MediaSubscription=[sub])

        if p == "/library/sections":
            if STATE.sections is not None:
                return self._container(Directory=STATE.sections)
            return self._container(Directory=[
                {"key": "1", "type": "movie", "title": "Films",
                 "Location": [{"id": 1, "path": "/media/video/films"}]},
                {"key": "2", "type": "show", "title": "TV Shows",
                 "Location": [{"id": 2, "path": "/media/video/tv"}]},
            ])

        if p.startswith("/library/sections/") and p.endswith("/refresh"):
            STATE.scans.append((p.split("/")[3], (q.get("path") or [None])[0]))
            if not STATE.scan_blind:
                for _dir, _sub, files in os.walk(os.environ["COUCHELEPHANT_LIBRARY"]):
                    if ".grab" in _dir.split(os.sep):
                        continue        # Plex never lists what is still recording
                    for f in files:
                        if f.endswith(".ts") and not self._attach(f, _dir):
                            STATE.library.setdefault(f, str(5000 + len(STATE.library)))
            return self._send({})

        if (p.startswith("/library/sections/") and p.endswith("/all")
                and "sort" in q):
            return self._items_page(p.split("/")[3], q)

        if p.startswith("/library/sections/") and p.endswith("/all") and "title" in q:
            want = q["title"][0].lower()
            kind = q.get("type", [""])[0]
            if kind == "2":
                return self._container(Metadata=[
                    {"ratingKey": k, "title": v["title"]} for k, v in STATE.shows.items()
                    if want in v["title"].lower()])
            return self._container(Metadata=[])

        if p.startswith("/library/metadata/") and p.endswith("/allLeaves"):
            show = STATE.shows.get(p.split("/")[3], {"eps": []})
            return self._container(Metadata=[
                {"ratingKey": e["ratingKey"], "title": e["title"],
                 "parentIndex": e["parentIndex"], "index": e["index"],
                 "Media": [{"Part": [{"file": f} for f in e["files"]]}]}
                for e in show["eps"]])

        if p.startswith("/library/sections/") and p.endswith("/all"):
            return self._container(Metadata=[
                {"ratingKey": key, "title": name,
                 "Media": [{"Part": [{"file": "/media/video/tv/x/" + name}]}]}
                for name, key in STATE.library.items()])

        if p.startswith("/library/metadata/") and p.count("/") == 3:
            item = STATE.items.get(p.rsplit("/", 1)[-1])
            if item is None:
                return self._send({"error": "no such item"}, 404)
            return self._container(Metadata=[_public(item)])

        if p == "/:/progress":
            STATE.positions[q["key"][0]] = int(q["time"][0])
            item = STATE.items.get(q["key"][0])
            if item is not None:
                item["viewOffset"] = int(q["time"][0])
                item["lastViewedAt"] = int(time.time())
            return self._send({})

        return self._send({"error": "not found"}, 404)

    def _items_page(self, section, q):
        """The DVR recordings of one section, newest first, paged.

        Paging rides the X-Plex-Container headers, as the real server's does;
        the same names in the query are honored too.
        """
        def num(name, default):
            raw = self.headers.get(name) or (q.get(name) or [None])[0]
            return int(raw) if raw not in (None, "") else default
        start = num("X-Plex-Container-Start", 0)
        size = num("X-Plex-Container-Size", 50)
        mine = sorted((i for i in STATE.items.values()
                       if i.get("_section") == section),
                      key=lambda i: i.get("addedAt") or 0, reverse=True)
        # What a handover scan put in the library comes first, in the shape
        # the plain listing always gave it (handover asks with this same sort).
        handed = [{"ratingKey": key, "title": name,
                   "Media": [{"Part": [{"file": "/media/video/tv/x/" + name}]}]}
                  for name, key in STATE.library.items()]
        mine = handed + mine
        page = mine[start:start + size]
        self._container(size=len(page), totalSize=len(mine), offset=start,
                        Metadata=[_public(i) for i in page])

    def _attach(self, name, folder) -> bool:
        """Join a scanned file to the existing episode it is numbered as."""
        import re
        m = re.search(r"S(\d+)E(\d+)", name)
        if not m:
            return False
        for show in STATE.shows.values():
            if not name.lower().startswith(show["title"].lower()):
                continue
            for e in show["eps"]:
                if (e["parentIndex"], e["index"]) == (int(m[1]), int(m[2])):
                    rel = os.path.relpath(os.path.join(folder, name),
                                          os.environ["COUCHELEPHANT_LIBRARY"])
                    path = "/media/video/" + rel
                    if path not in e["files"]:
                        e["files"].append(path)
                    return True
        return False

    def do_POST(self):
        STATE.seen_urls.append(self.path)
        if self._still_starting():
            return
        u = urllib.parse.urlsplit(self.path)
        if u.path != "/media/subscriptions":
            return self._send({"error": "not found"}, 404)
        q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
        prefs = {k[6:-1]: v[0] for k, v in q.items()
                 if k.startswith("prefs[") and k.endswith("]")}
        guid = (q.get("hints[guid]") or [""])[0]
        one_shot = prefs.get("oneShot") in ("1", "true")

        # The real server rejects a setting the chosen template did not offer.
        # It says nothing useful: an HTML 400 page, in zero milliseconds, with
        # no line in its own log. A pass sending `onlyNewAirings` at a one-shot
        # template failed this way against the live DVR every hour for three
        # weeks, and the suite was green throughout because this fake accepted
        # anything. So it does not any more.
        kind = (q.get("type") or ["4"])[0]
        allowed = _setting_ids(recurring=str(kind) != "4")
        if not set(prefs) <= allowed:
            return self._send_html(
                "<html><head><title>Bad Request</title></head>"
                "<body><h1>400 Bad Request</h1></body></html>", 400)

        STATE.created.append({"guid": guid, "prefs": prefs,
                              "type": (q.get("type") or [""])[0],
                              "section": (q.get("targetLibrarySectionID") or [""])[0]})

        key = str(STATE.next_key)
        STATE.next_key += 1

        meta = None
        for src in (SPORTS_ITEMS, SHOW_ITEMS, MOVIE_ITEMS):
            for m in _items(src):
                if m["guid"] == guid:
                    meta = m
        media = list((meta or {}).get("Media") or [])
        pinned = prefs.get("startTimeslot")
        if pinned and pinned != "-1":
            media = [m for m in media if str(m["beginsAt"]) == str(pinned)] or media

        # The reply is titled in the server's own language, like a real one.
        de = os.environ.get("COUCHELEPHANT_FAKE_LANG") == "de"
        every = (lambda w: f"Alle {w}-Sendungen") if de else (lambda w: f"All {w} Events")
        if q.get("hints[league]"):
            title = every((meta or {}).get("grandparentTitle"))
        elif q.get("hints[team]"):
            names = {str(t["id"]): t["tag"] for t in (_tags(guid) or [])}
            title = every(names.get(q["hints[team]"][0], "?"))
        elif one_shot:
            sport = meta in SPORTS_ITEMS
            title = (("Diese Sendung" if sport else "Diese Folge") if de
                     else ("This Event" if sport else "This Episode"))
        else:
            title = "Alle Folgen" if de else "All Episodes"
        sub = {
            "key": key, "type": 4 if one_shot else 2,
            "targetLibrarySectionID": 2, "title": title,
            # oneShot comes back as a string, not a 1.
            "Setting": [{"id": k, "value": _as_plex_answers(k, v)}
                        for k, v in prefs.items()],
            # The slot this booking is pinned to, which is what decides
            # whether it still has anything scheduled after a guide refresh.
            "_pinned": pinned,
            "_meta": {"guid": guid,
                      "title": (meta or {}).get("title"),
                      "grandparentTitle": (meta or {}).get("grandparentTitle"),
                      "Media": media},
        }
        # A series rule carries Directory; a single event carries Video.
        if one_shot:
            sub["Video"] = {"title": (meta or {}).get("title"),
                            "grandparentTitle": (meta or {}).get("grandparentTitle")}
        else:
            sub["Directory"] = {"title": (meta or {}).get("grandparentTitle")}

        if STATE.drop_next_create:
            # Plex answers 200 with a key and then discards the subscription.
            STATE.drop_next_create = False
        else:
            STATE.subscriptions[key] = sub
        return self._container(size=1, MediaSubscription=[sub])

    def do_PUT(self):
        """A settings edit on a subscription that already exists.

        A PARTIAL update, which is what the real server does: settings not sent
        keep the values they had, the pin is untouched, and whatever was
        scheduled stays scheduled. Verified against a live Plex server on
        2026-09-13, where `endOffsetMinutes` changed while `startTimeslot` and
        the grab were unchanged.
        """
        STATE.seen_urls.append(self.path)
        u = urllib.parse.urlsplit(self.path)
        key = u.path.rsplit("/", 1)[-1]
        if not u.path.startswith("/media/subscriptions/"):
            return self._send({"error": "not found"}, 404)
        sub = STATE.subscriptions.get(key)
        if not sub:
            return self._send({"error": "gone"}, 404)
        q = urllib.parse.parse_qs(u.query, keep_blank_values=True)
        prefs = {k[6:-1]: v[0] for k, v in q.items()
                 if k.startswith("prefs[") and k.endswith("]")}
        # The real server refuses a setting its template never offered, on this
        # route as much as on the create.
        allowed = _setting_ids(recurring=int(sub.get("type") or 4) != 4)
        if not set(prefs) <= allowed:
            return self._send_html(
                "<html><head><title>Bad Request</title></head>"
                "<body><h1>400 Bad Request</h1></body></html>", 400)
        have = {st["id"]: st["value"] for st in sub["Setting"]}
        for k, v in prefs.items():
            have[k] = _as_plex_answers(k, v)
        sub["Setting"] = [{"id": k, "value": v} for k, v in have.items()]
        STATE.edited.append({"key": key, "prefs": prefs})
        return self._container(size=1, MediaSubscription=[sub])

    def do_DELETE(self):
        STATE.seen_urls.append(self.path)
        key = urllib.parse.urlsplit(self.path).path.rsplit("/", 1)[-1]
        if self.path.startswith("/library/metadata/") and key in STATE.items:
            # A DVR recording: the item and its file go, and a grab still
            # recording into it stops.
            item = STATE.items.pop(key)
            STATE.item_deleted.append(key)
            _remove_item_files(item)
            return self._send({})
        if self.path.startswith("/library/metadata/"):
            # The library entry goes. The file stays, as it does on a server
            # that is not set to allow media deletion.
            STATE.library_deleted.append(key)
            STATE.library = {n: k for n, k in STATE.library.items() if k != key}
            return self._send({})
        if key in STATE.subscriptions:
            del STATE.subscriptions[key]
            STATE.deleted.append(key)
            return self._container(size=0)
        return self._send({"error": "gone"}, 404)


def start():
    """Run the fake server on a free localhost port. Returns (url, stop)."""
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    return url, srv.shutdown
