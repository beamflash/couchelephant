"""What every route module needs: the template engine, the page helper,
who is asking, and the configured Plex client."""
import contextlib
import datetime
import os
import time
import zoneinfo

import anyio
from fastapi.responses import FileResponse, Response
from fastapi.templating import Jinja2Templates

from .. import auth, cf_access, db, guides, health, passes, recorder, tunerbox
from ..guides import plex_set_up, sd
from ..plex import Plex
from ..version import VERSION

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
templates = Jinja2Templates(directory=os.path.join(BASE, "templates"))

# What the browser should call this build of the scripts and the stylesheet.
# The version alone is not enough: it does not change between deploys, so a
# fix would sit on the server while the browser served yesterday's copy from
# cache. That happened, and the fix looked like it had not been made.
def _asset_version():
    # BASE, not this module's own directory. static/ and templates/ are
    # siblings of routes/, not children of it, so this walked a path that does
    # not exist. Every miss was swallowed as OSError and the version pinned
    # itself at "1.0.1-0" for every build ever made. The cache-busting this
    # function exists for was never happening, which is the exact fault the
    # comment above describes. So the walk has to find something.
    newest = 0
    for root, _dirs, files in os.walk(os.path.join(BASE, "static")):
        for f in files:
            try:
                newest = max(newest, int(os.path.getmtime(os.path.join(root, f))))
            except OSError:
                pass
    # Some pages still carry their own script and style, so they count too.
    for f in ("templates/base.html", "templates/recordings.html", "templates/schedules.html",
              "templates/guide.html", "templates/_settings.html"):
        try:
            newest = max(newest, int(os.path.getmtime(os.path.join(BASE, f))))
        except OSError:
            pass
    if not newest:
        raise RuntimeError("asset version found no files to date; check BASE")
    return f"{VERSION}-{newest}"


ASSET_V = _asset_version()

# Walking the tzdata directory on every settings render costs more than the
# list is worth. It cannot change while the process runs.
# UTC first: it is the default, and a select whose default is not in its list
# quietly shows the first entry instead (Africa/Abidjan, once, in a screenshot).
ZONES = ["UTC"] + sorted(z for z in zoneinfo.available_timezones() if "/" in z)



# ---------- helpers ----------

class MayGoFile(FileResponse):
    """A file that can be deleted between the look at it and the answer: a
    segment of a live copy, a picture of a recording, a logo.
    Gone is a 404."""

    async def __call__(self, scope, receive, send):
        try:
            self.stat_result = await anyio.to_thread.run_sync(os.stat, self.path)
        except FileNotFoundError:
            gone = Response(status_code=404, headers={"Cache-Control": "no-store"})
            return await gone(scope, receive, send)
        self.set_stat_headers(self.stat_result)
        await super().__call__(scope, receive, send)


def tz():
    try:
        return zoneinfo.ZoneInfo(db.get_setting("timezone") or "UTC")
    except Exception:
        return zoneinfo.ZoneInfo("UTC")


# 24-hour, day before month. The server cannot know the viewer's locale, so
# it writes the form that reads correctly everywhere and lets ce.js correct
# it where the markup carries a timestamp to correct from.
def fmt(ts, pattern="%a %d %b, %H:%M"):
    if not ts:
        return ""
    return datetime.datetime.fromtimestamp(int(ts), tz()).strftime(pattern)


def ago(ts):
    """How long ago, in the words a person would use.

    A health notice is about duration, not about a clock time. "4 days ago"
    says the thing; "Sat 22 Aug, 06:00" makes you do the subtraction.
    """
    if not ts:
        return "just now"
    secs = max(0, int(time.time()) - int(ts))
    if secs < 90:
        return "just now"
    mins = secs // 60
    if mins < 60:
        return f"{mins} minutes ago"
    hours = mins // 60
    if hours < 36:
        return "an hour ago" if hours == 1 else f"{hours} hours ago"
    days = round(secs / 86400)
    return "a day ago" if days == 1 else f"{days} days ago"


templates.env.filters["fmt"] = fmt
templates.env.filters["ago"] = ago
templates.env.filters["unjs"] = db.unjs


def _int(v, default=0):
    """A form field as an int, or the default. Never a 500 for a bad query."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _plex():
    """The configured server. Use it as a context manager, so the connection
    pool is closed when the request is done rather than when the garbage
    collector gets round to it. None when Plex is not set up, so a caller that
    forgot to ask plex_set_up() fails on the spot, not with an empty address."""
    return plex_or_none()


@contextlib.contextmanager
def plex_session(row=None):
    """A Plex connection for this airing, or None when Plex cannot record it
    (no Plex, or it came from another guide). Closed when the block ends."""
    if not plex_set_up() or (row is not None and not passes.plex_can_record(row)):
        yield None
        return
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        yield plex


def plex_or_none():
    if not plex_set_up():
        return None
    return Plex(db.get_setting("plex_url"), db.get_setting("plex_token"))


def _logo_map():
    """vcn -> True when a logo is cached, so the template can skip the <img>."""
    return {r["vcn"]: True for r in db.query(
        "SELECT vcn FROM channels WHERE logo_path IS NOT NULL AND logo_path != ''")}


def current_user(request):
    """Who is asking, by whichever route the install allows.

    With sign-in off there is no user, and everything is public. That is the
    state a fresh install starts in.

    Resolved once per request and kept on the request, because the gate and
    the page render both ask, and in Cloudflare mode each ask verifies a JWT.
    """
    cached = getattr(request.state, "ce_user", _MISSING)
    if cached is not _MISSING:
        return cached
    user = _resolve_user(request)
    try:
        request.state.ce_user = user
    except Exception:
        pass
    return user


_MISSING = object()


def _resolve_user(request):
    m = auth.mode()
    if m == "none":
        return None
    user = auth.session_user(request.cookies.get(auth.SESSION_COOKIE))
    if user:
        return user
    if m == "cloudflare":
        token = (request.headers.get("Cf-Access-Jwt-Assertion")
                 or request.cookies.get("CF_Authorization"))
        email = cf_access.verify_email(token, db.get_setting("cf_team_domain"),
                                       db.get_setting("cf_aud"))
        if email:
            return auth.user_for_email(email)
    return None


def house_configured() -> bool:
    """Plex is set up, or there is a tuner and a guide source to run on."""
    if plex_set_up():
        return True
    return bool(tunerbox.rows(enabled_only=True) and guides.sources(enabled_only=True))


def setup_done() -> bool:
    """True once the house has been set up. Losing a tuner or a guide later
    does not make it a new house: Welcome stays closed."""
    return db.get_setting("setup_done") == "1"


def page(request, name, **ctx):
    user = ctx.get("user") or current_user(request)
    ctx.setdefault("user", user)
    # A signed-in person's theme is theirs, so it follows them to any browser.
    # Signed out there is nobody to attach it to and the browser's own copy is
    # the only record.
    ctx.setdefault("theme", auth.get_pref(user["id"], "theme") if user else None)
    ctx.setdefault("auth_mode", auth.mode())
    raw_settings = db.all_settings()
    if raw_settings.get("recorder_default") not in ("couchelephant", "plex"):
        raw_settings["recorder_default"] = "couchelephant"
    ctx.setdefault("settings", raw_settings)
    # Plex words on a page follow this, so a house with no Plex never reads one.
    ctx.setdefault("plex", plex_set_up())
    # Not a Plex house, but finished recordings go to a Plex server.
    ctx.setdefault("plex_library", guides.plex_role() == "library")
    # The SD choice in setup and Settings only renders while SD is on.
    ctx.setdefault("sd_enabled", sd.available())
    ctx.setdefault("configured", house_configured())
    ctx.setdefault("last_sync", db.one("SELECT * FROM sync_log ORDER BY id DESC LIMIT 1"))
    # Rendered into the header on every page, so a problem with Plex is visible
    # wherever you happen to be rather than only on the page that noticed it.
    ctx.setdefault("notices", health.open_notices())
    ctx.setdefault("now", int(time.time()))
    # Whether our own recorder can run here, and what a new booking starts
    # with. Every page that offers the "Recorded by" choice reads this.
    ctx.setdefault("recorder_info", {
        "available": recorder.available(),
        "why": recorder.why_unavailable(),
        "default": recorder.default_choice(),
        "plex": ctx["plex"],
        "plex_library": ctx["plex_library"],
    })
    ctx.setdefault("version", VERSION)
    ctx.setdefault("asset_v", ASSET_V)
    ctx["request"] = request
    return templates.TemplateResponse(name, ctx)


# Reachable without signing in: the sign-in screens themselves, the health
# check, and the static files that render them.
