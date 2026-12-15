"""First run, sign in, sign out, theme."""
import logging
import os
import threading
import urllib.parse

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import auth, db, exposure, folders, guides, language, ratelimit, recorder, tunerbox
from ._shared import ZONES, current_user, house_configured, page, setup_done
from .settings import _may_change, _save_and_sync, _test_plex, _writable
from .tv import app_address

router = APIRouter()
log = logging.getLogger("couchelephant")

# ---------- first run ----------

_configured = house_configured


@router.get("/welcome", response_class=HTMLResponse)
def welcome(request: Request):
    if _configured() or setup_done():
        return RedirectResponse("/", status_code=303)
    return page(request, "welcome.html", zones=ZONES, nav="",
                languages=language.LANGUAGES, app_address=app_address(request))


@router.post("/welcome")
async def welcome_save(plex_url: str = Form(""), plex_token: str = Form(""),
                       timezone: str = Form("UTC"), preferred_language: str = Form("en")):
    """Test first, then save. A wrong address saved quietly is what makes the
    first five minutes confusing."""
    if _configured() or setup_done():
        return JSONResponse({"ok": False, "detail": "CouchElephant is already set up. "
                             "Change Plex under Settings."}, status_code=403)
    if timezone not in ZONES:
        return JSONResponse({"ok": False, "detail": "That timezone is not on the list."})
    if preferred_language not in language.LANGUAGES:
        return JSONResponse({"ok": False, "detail": "That language is not on the list."})
    url, token = plex_url.strip().rstrip("/"), plex_token.strip()
    if not url or not token:
        return JSONResponse({"ok": False,
                             "detail": "Both the address and the token are needed."})
    # Test the candidates without saving them. Writing first and reverting on
    # failure left a window for the sync loop to run against them.
    ok, detail = _test_plex(url, token)
    if not ok:
        return JSONResponse({"ok": False, "detail": detail})
    await _save_and_sync(url, token, timezone, preferred_language)
    return JSONResponse({"ok": True, "detail": detail})


# ---------- first run with no Plex ----------

def _closed():
    return JSONResponse({"ok": False, "detail": "CouchElephant is already set up. "
                         "Change things under Settings."}, status_code=403)


@router.post("/welcome/no-plex")
async def welcome_no_plex(timezone: str = Form("UTC"), preferred_language: str = Form("en")):
    """The first step of setup without Plex. Tuners, a guide and the library
    folder each have a route of their own and follow from here."""
    if _configured() or setup_done():
        return _closed()
    if timezone not in ZONES:
        return JSONResponse({"ok": False, "detail": "That timezone is not on the list."})
    if preferred_language not in language.LANGUAGES:
        return JSONResponse({"ok": False, "detail": "That language is not on the list."})
    db.set_setting("timezone", timezone)
    db.set_setting("preferred_language", preferred_language)
    db.set_setting("recorder_default", "couchelephant")
    return JSONResponse({"ok": True})


@router.post("/api/library-folder")
def library_folder(request: Request, folder: str = Form("")):
    """Check a library folder can be written, and keep it only if it can.
    Blank means the default one inside the recordings folder."""
    if not _may_change(request):
        return JSONResponse({"ok": False, "error": "Only an administrator may change this."},
                            status_code=403)
    folder = folder.strip()
    if folder.strip("/.") == "" and folder:
        return JSONResponse({"ok": False, "error": "Pick a folder, not the whole disk."})
    # Check the name before anything is made on disk.
    if ".." in folder.replace("\\", "/").split("/"):
        return JSONResponse({"ok": False, "error": "A folder name cannot go up a level."})
    path = os.path.join(recorder.rec_root(), folder) if folder else os.path.join(
        recorder.rec_root(), "library")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    why = _writable(path)
    if why:
        return JSONResponse({"ok": True, "writable": False, "why": why,
                             "label": folders.describe(path)["label"],
                             "fix": folders.describe(path)["cmd"]})
    db.set_setting("library_folder", folder)
    return JSONResponse({"ok": True, "writable": True,
                         "label": folders.describe(path)["label"]})


@router.post("/welcome/no-plex/find")
def welcome_find(request: Request):
    """Look for tuner boxes on the network now. Not in a house with Plex."""
    if guides.plex_set_up() or setup_done():
        return _closed()
    if not _may_change(request):
        return JSONResponse({"ok": False, "error": "Only an administrator may do this."},
                            status_code=403)
    try:
        found = tunerbox.discover()
        tunerbox.sync_channels()
    except Exception:
        log.exception("tuner search failed")
        return JSONResponse({"ok": False, "error": "The search did not finish."})
    return JSONResponse({"ok": True, **found})


def _pull():
    try:
        tunerbox.sync_channels()
        guides.run_due()
    except Exception:
        log.exception("the first guide pull failed")


@router.post("/welcome/no-plex/pull")
def welcome_pull(request: Request):
    """Pull the guide now, through the same run the loop uses, and answer at
    once. The guide page reads the progress. Not in a house with Plex."""
    if guides.plex_set_up() or setup_done():
        return _closed()
    if not _may_change(request):
        return JSONResponse({"ok": False, "error": "Only an administrator may do this."},
                            status_code=403)
    # The last step of setup: from here the house is set up for good.
    db.set_setting("setup_done", "1")
    threading.Thread(target=_pull, daemon=True, name="first-guide-pull").start()
    return JSONResponse({"ok": True})


@router.get("/api/guide-progress")
def guide_progress(request: Request):
    """Where each guide source is, in words and never a location."""
    if not _may_change(request):
        return JSONResponse({"ok": False, "error": "Only an administrator may see this."},
                            status_code=403)
    out = []
    running = guides.RUN_LOCK.locked()
    for r in guides.sources(enabled_only=True):
        if r["last_error"]:
            state = "failed"
        elif r["last_ok_at"]:
            state = "fine"
        else:
            state = "running" if running else "waiting"
        out.append({"name": r["name"], "state": state,
                    "detail": r["last_error"] if state == "failed" else ""})
    done = bool(out) and all(s["state"] in ("fine", "failed") for s in out)
    airings = db.one("SELECT COUNT(*) c FROM airings")["c"]
    return JSONResponse({"sources": out, "done": done, "airings": airings})


# ---------- sign in ----------

def _set_session(resp, token, secure=False):
    resp.set_cookie(auth.SESSION_COOKIE, token, httponly=True, samesite="lax", secure=secure,
                    max_age=auth.SESSION_TTL, path="/")
    return resp


@router.get("/setup", response_class=HTMLResponse)
def setup_form(request: Request, error: str = ""):
    if auth.mode() == "none" or not auth.needs_setup():
        return RedirectResponse("/", status_code=303)
    return page(request, "signin.html", setup=True, error=error, nav="")


@router.post("/setup")
def setup_save(request: Request, username: str = Form(""), password: str = Form("")):
    if auth.mode() == "none" or not auth.needs_setup():
        return RedirectResponse("/", status_code=303)
    try:
        uid = auth.create_user(username, password, role="admin")
    except ValueError as e:
        return RedirectResponse(f"/setup?error={urllib.parse.quote(str(e))}",
                                status_code=303)
    return _set_session(RedirectResponse("/", status_code=303), auth.create_session(uid),
                        secure=exposure.request_is_https(request))


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, error: str = ""):
    if auth.mode() == "none":
        return RedirectResponse("/", status_code=303)
    if auth.needs_setup():
        return RedirectResponse("/setup", status_code=303)
    if current_user(request):
        return RedirectResponse("/", status_code=303)
    return page(request, "signin.html", setup=False, error=error, nav="")


@router.post("/login")
def login_save(request: Request, username: str = Form(""), password: str = Form("")):
    addr = exposure.client_address(request)
    keys = [ratelimit.addr_key(addr)]
    # An account's own lock is for people outside. Someone at home who mistypes
    # must not be able to lock the owner out of it from the internet.
    if not exposure.is_home(request):
        keys.append("user:" + (username or "").strip().lower())
    wait = ratelimit.reserve(keys)
    if wait:
        resp = page(request, "signin.html", setup=False, error=ratelimit.say(wait),
                    nav="")
        resp.status_code = 429
        resp.headers["Retry-After"] = str(int(wait) + 1)
        return resp
    user = auth.verify(username, password)
    if not user:
        who = (username or "").strip()[:60] if auth.user_exists(username) else "unknown account"
        log.warning("sign-in failed for %s from %s", who, addr)
        return RedirectResponse(
            "/login?error=" + urllib.parse.quote("that username and password do not match"),
            status_code=303)
    # The address keeps what it was given, less this try; the account starts over.
    ratelimit.refund(keys[0])
    for k in keys[1:]:
        ratelimit.ok(k)
    # Secure over HTTPS only: a plain-HTTP sign-in on the LAN must keep its cookie.
    return _set_session(RedirectResponse("/", status_code=303),
                        auth.create_session(user["id"]),
                        secure=exposure.request_is_https(request))


@router.post("/logout")
def logout(request: Request):
    auth.delete_session(request.cookies.get(auth.SESSION_COOKIE))
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.SESSION_COOKIE, path="/")
    return resp


@router.post("/api/theme")
def api_theme(request: Request, theme: str = Form("dark")):
    """Remember the theme against the account, when there is one.

    With sign-in off the browser keeps it in local storage instead, which is
    the only place it can live when nobody is identified.
    """
    theme = theme if theme in ("light", "dark") else "dark"
    user = current_user(request)
    if user:
        auth.set_pref(user["id"], "theme", theme)
        return JSONResponse({"ok": True, "stored": "account"})
    return JSONResponse({"ok": True, "stored": "browser"})


