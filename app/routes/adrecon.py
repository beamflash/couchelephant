"""Admin-only ad recon settings, status, manual sync, and local clear routes."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .. import adrecon, auth, db, demo
from ._shared import current_user

log = logging.getLogger("couchelephant.adrecon_routes")

router = APIRouter()


def _require_admin(request: Request) -> JSONResponse | None:
    if demo.enabled():
        return JSONResponse({"ok": False, "error": demo.NOT_HERE}, status_code=403)
    if auth.mode() != "none":
        user = current_user(request)
        if not user:
            return JSONResponse({"ok": False, "error": "sign in required"}, status_code=401)
        if user.get("role") != "admin":
            return JSONResponse({"ok": False, "error": "administrators only"}, status_code=403)
    return None


async def _read_payload(request: Request) -> dict[str, Any]:
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}
    try:
        form = await request.form()
        out: dict[str, Any] = {}
        for k in form.keys():
            vals = form.getlist(k)
            out[k] = vals[-1] if vals else ""
        return out
    except Exception:
        return {}


def _as_bool_str(val: Any, default: str = "0") -> str:
    if isinstance(val, list):
        val = val[-1] if val else None
    if val is None:
        return default
    if isinstance(val, bool):
        return "1" if val else "0"
    s = str(val).strip().lower()
    if s in ("1", "true", "on", "yes"):
        return "1"
    if s in ("0", "false", "off", "no"):
        return "0"
    return default


def _status_payload() -> dict[str, Any]:
    return {
        "ok": True,
        "adrecon_enabled": (db.get_setting("adrecon_enabled") or "1") == "1",
        "adrecon_share": (db.get_setting("adrecon_share") or "0") == "1",
        "stats": adrecon.stats(),
    }


@router.get("/api/adrecon/status")
def adrecon_status(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    return _status_payload()


@router.post("/settings/adrecon")
async def adrecon_save(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    data = await _read_payload(request)
    if "adrecon_enabled" in data and data["adrecon_enabled"] is not None:
        cur_enabled = (db.get_setting("adrecon_enabled") or "1") == "1"
        db.set_setting(
            "adrecon_enabled",
            _as_bool_str(data["adrecon_enabled"], "1" if cur_enabled else "0"),
        )
    if "adrecon_share" in data and data["adrecon_share"] is not None:
        cur_share = (db.get_setting("adrecon_share") or "0") == "1"
        db.set_setting(
            "adrecon_share",
            _as_bool_str(data["adrecon_share"], "1" if cur_share else "0"),
        )
    return _status_payload()


@router.post("/settings/adrecon/sync")
def adrecon_sync(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    try:
        res = adrecon.sync_once(force=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("adrecon manual sync failed", exc_info=True)
        res = {
            "ok": False,
            "pulled": 0,
            "pushed": 0,
            "note": f"sync failed: {type(exc).__name__}",
        }
    return {
        "ok": bool(res.get("ok")),
        "pulled": int(res.get("pulled") or 0),
        "pushed": int(res.get("pushed") or 0),
        "note": str(res.get("note") or ""),
        "stats": adrecon.stats(),
    }


@router.post("/settings/adrecon/clear")
def adrecon_clear(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    cleared = adrecon.clear_local()
    return {
        "ok": True,
        "cleared": int(cleared),
        "stats": adrecon.stats(),
    }
