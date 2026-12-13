"""Plex Media Server client, scoped to Live TV and the DVR.

Plex's API is documented at developer.plex.tv but the server's real paths are
older and differ from the docs, so the paths here are the ones the web client
actually calls and that were verified against a live server.

Two quirks worth knowing:
  - The EPG provider is addressed as `tv.plex.providers.epg.cloud:<dvrKey>`.
  - Creating a recording needs the template's own `parameters` string PLUS
    targetLibrarySectionID and type. Posting the template params alone is a 400.
"""
import time
import urllib.parse

import httpx

TIMEOUT = httpx.Timeout(120.0, connect=15.0)


def delete_error_message(exc: BaseException) -> str:
    """Turn a Plex delete failure into a clear message for the user."""
    if isinstance(exc, PlexError) and exc.status in (400, 403):
        return (
            f"Plex refused to delete it (HTTP {exc.status}). "
            "Check folder permissions on your media share (set PUID and PGID "
            "to match Plex) and confirm Allow media deletion is on in Plex "
            "Settings, Library."
        )
    return f"Plex did not answer, so nothing was deleted: {exc}"


class PlexError(RuntimeError):
    """A Plex request failed.

    `status` is the HTTP status when the server answered, and None when it did
    not. Callers used to look for "401" inside the message, which also matched
    a port number in the URL.
    """

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def is_starting(exc: BaseException) -> bool:
    """Is Plex coming up, rather than broken?

    A restart passes through two shapes in order, and neither is a fault. For
    the first seconds nothing is listening, which is a transport error. Then
    the server listens but holds every request at 503 while it runs its startup
    maintenance tasks, which it says in the body. Measured on 2026-09-14: it
    was still answering 503 ninety seconds after the host rebooted.

    The word is the evidence, not the status. A 503 from a proxy in front of
    Plex, or from a server that is genuinely overloaded, is a fault and must
    still be reported.
    """
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, PlexError) and exc.status == 503:
        return "maintenance" in str(exc).lower()
    return False


def library_key(rk) -> str | None:
    """Return a real Plex library ratingKey, or None for EPG keys."""
    s = str(rk or "").strip()
    if not s:
        return None
    low = s.lower()
    if "://" in low or "%3a" in low:
        return None
    return s


class Plex:
    def __init__(self, base_url: str, token: str, timeout=None):
        if not base_url:
            raise PlexError("no Plex server URL configured")
        if not token:
            raise PlexError("no Plex token configured")
        self.base = base_url.rstrip("/")
        self.token = token
        self._http = None
        self._timeout = timeout or TIMEOUT

    def _client(self):
        """One connection pool per server, reused.

        A fresh client per call meant a new TCP handshake for every request,
        and a sync makes one per sports program. The pool is opened lazily
        so constructing a Plex object stays free.
        """
        if self._http is None:
            # The token travels as a header, never in the URL. A URL ends up
            # in exception messages, logs and error pages; a header does not.
            self._http = httpx.Client(timeout=self._timeout,
                                      headers={"Accept": "application/json",
                                               "X-Plex-Token": self.token})
        return self._http

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _get(self, path, params=None):
        r = self._client().get(self.base + path, params=dict(params or {}))
        if r.status_code >= 400:
            raise PlexError(f"GET {path} -> HTTP {r.status_code}: {r.text[:200]}",
                            r.status_code)
        try:
            return r.json().get("MediaContainer", {})
        except Exception:
            raise PlexError(f"GET {path} returned non-JSON: {r.text[:200]}") from None

    def _get_root(self, path, params=None):
        """The response body itself, not its MediaContainer.

        Almost everything Plex serves is wrapped in a MediaContainer. `/butler`
        is not: its root element is ButlerTasks. Unwrapping it the usual way
        returns an empty dict and reads as "no tasks", which is the wrong
        answer to give a health check.
        """
        r = self._client().get(self.base + path, params=dict(params or {}))
        if r.status_code >= 400:
            raise PlexError(f"GET {path} -> HTTP {r.status_code}: {r.text[:200]}",
                            r.status_code)
        try:
            return r.json()
        except Exception:
            raise PlexError(f"GET {path} returned non-JSON: {r.text[:200]}") from None

    # ---------- identity ----------

    def server_info(self) -> dict:
        return self._get("/")

    # ---------- maintenance ----------

    def butler_tasks(self) -> list[dict]:
        """Plex's own scheduled maintenance tasks, with their intervals.

        This is how the app knows how often Plex is *supposed* to refresh the
        guide, rather than assuming a number. `interval` is in days and
        `enabled` is a bool.
        """
        root = self._get_root("/butler").get("ButlerTasks") or {}
        return root.get("ButlerTask", []) or []

    # ---------- DVR ----------

    def dvrs(self) -> list[dict]:
        return self._get("/livetv/dvrs").get("Dvr", []) or []

    def grabber_devices(self) -> list[dict]:
        return self._get("/media/grabbers/devices").get("Device", []) or []

    def epg_sections(self, provider: str) -> list[dict]:
        return self._get(f"/{provider}/sections").get("Directory", []) or []

    def section_all(self, provider: str, section: str, **filters) -> list[dict]:
        """Everything in an EPG section. `type=4` means airings (episodes)."""
        return self._get(f"/{provider}/sections/{section}/all", filters).get("Metadata", []) or []

    def metadata(self, provider: str, rating_key: str) -> dict | None:
        """Full metadata for one program.

        The Team array only exists here. A bulk `/sections/N/all` listing
        returns Genre but NOT Team, which is why sports rows need enriching
        one at a time.
        """
        items = self._get(f"/{provider}/metadata/{rating_key}").get("Metadata", []) or []
        return items[0] if items else None

    def teams(self, provider: str, section: str) -> list[dict]:
        """Every team the guide knows about, with the ids used by `?team=<id>`."""
        return self._get(f"/{provider}/sections/{section}/team").get("Directory", []) or []

    # ---------- recordings ----------

    def subscriptions(self) -> list[dict]:
        return self._get("/media/subscriptions").get("MediaSubscription", []) or []

    def subscription(self, key: str) -> dict | None:
        subs = self._get(f"/media/subscriptions/{key}").get("MediaSubscription", []) or []
        return subs[0] if subs else None

    def subscription_state(self, key: str) -> tuple[str, dict | None]:
        """Plex's copy of one subscription: ('ok', body), ('gone', None) or
        ('unknown', None).

        Only a definite 404 means gone. A timeout, a refused connection or a
        500 means the question could not be asked, and answering "gone" to
        that would have the drift check cancel and re-book every recording on
        the server the first time Plex hiccupped.
        """
        try:
            r = self._client().get(f"{self.base}/media/subscriptions/{key}")
        except Exception:
            return "unknown", None
        if r.status_code == 404:
            return "gone", None
        if r.status_code >= 400:
            return "unknown", None
        try:
            subs = r.json().get("MediaContainer", {}).get("MediaSubscription") or []
        except Exception:
            return "unknown", None
        return ("ok", subs[0]) if subs else ("gone", None)

    def scheduled(self) -> list[dict]:
        return self._get("/media/subscriptions/scheduled").get("MediaGrabOperation", []) or []

    def template(self, guid: str) -> list[dict]:
        """Recording options for a program, including the parameters blob.

        Callers hold the guid in either form: some rows keep it already
        percent-encoded. httpx encodes params itself, so an encoded value
        reaches Plex encoded twice and the server answers 400. Normalize here,
        where every caller benefits, rather than at each call site.
        """
        c = self._get("/media/subscriptions/template",
                      {"guid": urllib.parse.unquote(guid)})
        return c.get("SubscriptionTemplate", []) or []

    def create_recording(self, parameters: str, target_section: int, type_: int,
                         prefs: dict | None = None):
        """Schedule a recording.

        `parameters` comes verbatim from the template and is already encoded, so
        it is concatenated rather than passed through a params dict. Anything in
        `prefs` pins the recording further, which is how a specific airing is
        chosen instead of leaving Plex to guess between duplicates.
        """
        url = f"{self.base}/media/subscriptions?{parameters}"
        url += f"&targetLibrarySectionID={target_section}&type={type_}"
        for k, v in (prefs or {}).items():
            key = urllib.parse.quote(str(k), safe="")
            val = urllib.parse.quote(str(v), safe="")
            url += f"&prefs%5B{key}%5D={val}"
        r = self._client().post(url)
        if r.status_code >= 400:
            raise PlexError(f"create recording -> HTTP {r.status_code}: {r.text[:300]}",
                            r.status_code)
        # The reply carries the new subscription, key included. Reading it here
        # is exact; hunting for it afterwards in the scheduled list is not.
        try:
            subs = r.json().get("MediaContainer", {}).get("MediaSubscription") or []
            key = subs[0].get("key") if subs else None
            return str(key) if key is not None else None
        except Exception:
            return None

    def update_subscription(self, key: str, prefs: dict) -> None:
        """Change settings on a subscription that already exists.

        `PUT /media/subscriptions/<key>?prefs[...]`, and it is a PARTIAL
        update: settings not sent keep their values, the pin is untouched, and
        whatever was scheduled stays scheduled. Verified against a live server
        on 2026-09-13, where `endOffsetMinutes` went 30, 31, 30 while
        `startTimeslot` and the grab did not move.

        This is what makes a settings change gapless. Canceling and booking
        again has a moment in the middle with nothing scheduled, which is why
        that path refuses to run close to a broadcast. Editing in place has no
        such moment, so it has no such deadline, and a padding change made
        minutes before kickoff still lands.

        The pin is not changed here. `lineupChannel` and `startTimeslot` name
        the broadcast rather than describe the recording, and nothing has
        established that the server will move a booking onto a different
        broadcast in place. A difference there is booked again instead.
        """
        url = f"{self.base}/media/subscriptions/{urllib.parse.quote(str(key), safe='')}"
        sep = "?"
        for k, v in (prefs or {}).items():
            name = urllib.parse.quote(str(k), safe="")
            val = urllib.parse.quote(str(v), safe="")
            url += f"{sep}prefs%5B{name}%5D={val}"
            sep = "&"
        r = self._client().put(url)
        if r.status_code >= 400:
            raise PlexError(f"update recording -> HTTP {r.status_code}: {r.text[:300]}",
                            r.status_code)

    def subscription_exists(self, key: str) -> bool | None:
        """Whether Plex still holds this subscription: True, False, or None.

        Plex will answer a create with 200 and a key, then drop the
        subscription on its own, for instance when the airing is a repeat and
        the rule is new-airings-only. Without this check the app reports a
        recording that does not exist.

        None means the question could not be answered. Only a definite 404
        proves the subscription is gone, so a network error must not be
        reported as "Plex discarded it".
        """
        try:
            r = self._client().get(f"{self.base}/media/subscriptions/{key}")
        except Exception:
            return None
        if r.status_code == 404:
            return False
        if r.status_code >= 500:
            return None
        return r.status_code < 400

    def find_subscription(self, guid: str, begins_at: int, tries: int = 1,
                          wait: float = 0.7) -> str | None:
        """The subscription key Plex just minted for this broadcast.

        Plex answers a create with the subscription body but no key we can rely
        on, so the key is read back from the scheduled operations, matched on
        the program guid and the start time of the airing actually chosen.
        That pair names exactly one broadcast.

        Straight after a create the operation is not always listed yet, hence
        the retries: without them the key is lost and canceling has to go
        looking for it again later.
        """
        for attempt in range(max(1, tries)):
            key = self._find_subscription_once(guid, begins_at)
            if key:
                return key
            if attempt + 1 < tries:
                time.sleep(wait)
        return None

    def _find_subscription_once(self, guid, begins_at):
        for op in self.scheduled():
            meta = op.get("Metadata") or op.get("Video") or {}
            if meta.get("guid") != guid:
                continue
            media = meta.get("Media")
            if isinstance(media, dict):
                media = [media]
            for m in (media or []):
                if int(m.get("beginsAt") or 0) == int(begins_at):
                    key = op.get("mediaSubscriptionID")
                    return str(key) if key is not None else None
        return None

    def delete_subscription(self, key: str) -> bool:
        r = self._client().delete(f"{self.base}/media/subscriptions/{key}")
        if r.status_code >= 400:
            raise PlexError(f"delete subscription {key} -> HTTP {r.status_code}",
                            r.status_code)
        return True


    # ---------- the library, for a recording we hand over ----------

    def library_sections(self) -> list[dict]:
        """Every library, with the folders it reads (`Location`)."""
        return self._get("/library/sections").get("Directory", []) or []

    def scan(self, section: str, path: str | None = None) -> None:
        """Ask Plex to look at a library, or at one folder of it."""
        params = {"path": path} if path else {}
        r = self._client().get(f"{self.base}/library/sections/{section}/refresh",
                               params=params)
        if r.status_code >= 400:
            raise PlexError(f"scan of library {section} -> HTTP {r.status_code}",
                            r.status_code)

    def find_file(self, section: str, type_: int, name: str,
                  title: str | None = None) -> dict | None:
        """The library item whose file has this name, or None.

        The newest items are asked first, because a recording handed over a
        minute ago is usually among them. But Plex attaches a file to an
        episode it already has as a second Part, and that episode is old, so
        with `title` (the show, or the movie) it falls back to that title's
        own items.
        """
        items = self._get(f"/library/sections/{section}/all", {
            "type": type_, "sort": "addedAt:desc",
            "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 60,
        }).get("Metadata", []) or []
        for m in items:
            if _has_file(m, name):
                return m
        if not title:
            return None
        if type_ == 1:
            for m in self._by_title(section, 1, title):
                if _has_file(m, name):
                    return m
            return None
        for show in self._by_title(section, 2, title):
            for ep in self.show_leaves(show.get("ratingKey")):
                if _has_file(ep, name):
                    return ep
        return None

    def _by_title(self, section: str, type_: int, title: str) -> list[dict]:
        """Items of this type whose title is exactly this one (Plex's own
        filter is a substring match)."""
        got = self._get(f"/library/sections/{section}/all",
                        {"type": type_, "title": title}).get("Metadata", []) or []
        return [m for m in got if norm_title(m.get("title")) == norm_title(title)]

    def show_leaves(self, key) -> list[dict]:
        """Every episode of a show, with its files."""
        return self._get(f"/library/metadata/{key}/allLeaves").get("Metadata", []) or []

    def episode_numbering(self, section: str, show: str, title: str):
        """(season, episode) Plex gives the episode of this show with this
        title, or None when the show is not there or the title is not one
        episode's alone."""
        want = norm_title(title)
        if not want or want == norm_title(show):
            return None
        found = []
        for s_ in self._by_title(section, 2, show):
            for ep in self.show_leaves(s_.get("ratingKey")):
                if (norm_title(ep.get("title")) == want
                        and ep.get("parentIndex") is not None
                        and ep.get("index") is not None):
                    found.append((int(ep["parentIndex"]), int(ep["index"])))
        return found[0] if len(set(found)) == 1 else None

    def library_item(self, rating_key: str) -> dict | None:
        """One library item, or None when Plex no longer has it."""
        try:
            got = self._get(f"/library/metadata/{rating_key}").get("Metadata", []) or []
        except PlexError as e:
            if e.status == 404:
                return None
            raise
        return got[0] if got else None

    def recently_added(self, section: str, type_: int, start: int = 0,
                       size: int = 100) -> list[dict]:
        """One page of a library's items, newest first."""
        return self._get(f"/library/sections/{section}/all", {
            "type": type_, "sort": "addedAt:desc",
            "X-Plex-Container-Start": start, "X-Plex-Container-Size": size,
        }).get("Metadata", []) or []

    def dvr_settings(self) -> dict:
        """The first DVR's settings, id to value."""
        dvrs = self.dvrs()
        return {s.get("id"): s.get("value")
                for s in ((dvrs[0].get("Setting") or []) if dvrs else [])
                if s.get("id")}

    def delete_item(self, rating_key: str) -> None:
        """Remove a library item, and its file where Plex is allowed to."""
        r = self._client().delete(f"{self.base}/library/metadata/{rating_key}")
        if r.status_code >= 400 and r.status_code != 404:
            raise PlexError(f"delete of item {rating_key} -> HTTP {r.status_code}",
                            r.status_code)

    def set_position(self, rating_key: str, seconds: float) -> None:
        """Where to resume, for the account whose token this is."""
        r = self._client().get(self.base + "/:/progress", params={
            "key": rating_key, "identifier": "com.plexapp.plugins.library",
            "time": int(seconds * 1000), "state": "stopped"})
        if r.status_code >= 400:
            raise PlexError(f"set position -> HTTP {r.status_code}", r.status_code)


def norm_title(t) -> str:
    """A title with case and punctuation taken out, to compare two spellings."""
    return "".join(ch for ch in (t or "").lower() if ch.isalnum())


def _has_file(item: dict, name: str) -> bool:
    for media in item.get("Media") or []:
        for part in media.get("Part") or []:
            if (part.get("file") or "").replace("\\", "/").rsplit("/", 1)[-1] == name:
                return True
    return False


def discover(plex: Plex) -> tuple[str, str | None, str | None, str | None]:
    """Work out the EPG provider id and which sections hold Shows and Sports.

    These are per-DVR and per-server, so they are discovered rather than
    configured. Returns (provider, shows, sports, movies).

    Movies matter: a channel showing films has NO entries in the Shows section,
    so leaving it out makes those channels look blank in the guide.
    """
    dvrs = plex.dvrs()
    if not dvrs:
        raise PlexError("no DVR is configured on this Plex server")
    provider = dvrs[0].get("epgIdentifier")
    if not provider:
        raise PlexError("the DVR has no EPG identifier")
    shows = sports = movies = None
    for d in plex.epg_sections(provider):
        title = (d.get("title") or "").lower()
        if title == "sports":
            sports = d.get("key")
        elif title == "shows":
            shows = d.get("key")
        elif title == "movies":
            movies = d.get("key")
    return provider, shows, sports, movies
