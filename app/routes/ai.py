"""Admin-only AI services configuration, AI ad-detection settings, and backfill routes."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .. import advision, aimodels, aiservices, auth, db, demo, health, recorder
from . import aiterm
from ._shared import current_user

log = logging.getLogger("couchelephant.ai_routes")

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
        return {k: v for k, v in form.items()}
    except Exception:
        return {}


def _as_bool_str(val: Any, default: str = "0") -> str:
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


def _as_limit(val: Any) -> int:
    if val is None or str(val).strip() == "":
        return 0
    try:
        return max(0, int(str(val).strip()))
    except (TypeError, ValueError):
        return 0


def _is_masked_secret(val: str) -> bool:
    s = (val or "").strip()
    return not s or all(ch in "•*" for ch in s)


def _serialize_provider(p: dict[str, Any]) -> dict[str, Any]:
    pid = p["id"]
    kind = "cli" if p.get("kind") == "cli" else "api"
    models = p.get("models") or []
    grouped = p.get("grouped_models")
    if not models and pid in ("cli_claude", "cli_codex"):
        grouped = aimodels.group_for_picker(aimodels.default_cli_models(pid))
    auth_state = p.get("auth_state") or ""
    paused_reason = p.get("paused_reason") or ""
    configured = bool(p.get("configured"))
    connected = (
        configured
        and auth_state not in ("missing", "expired", "update_needed", "error")
        and paused_reason not in ("auth_expired", "update_needed", "config")
    )
    usage = p.get("usage") or {}
    extra = p.get("extra") if isinstance(p.get("extra"), dict) else {}
    return {
        "id": pid,
        "label": p.get("label") or pid,
        "kind": kind,
        "installed": bool(p.get("installed")),
        "configured": configured,
        "connected": connected,
        "auth_state": auth_state,
        "auth_expires_at": p.get("auth_expires_at"),
        "cli_version": p.get("cli_version") or "",
        "base_url": p.get("base_url") or "",
        "cli_path": p.get("cli_path") or "",
        "detected_cli_path": p.get("detected_cli_path") or "",
        "extra_args": str(extra.get("extra_args") or ""),
        "prompt_prefix": str(extra.get("prompt_prefix") or ""),
        "has_api_key": bool(p.get("has_api_key")),
        "daily_tokens_in_limit": int(p.get("daily_tokens_in_limit") or 0),
        "daily_tokens_out_limit": int(p.get("daily_tokens_out_limit") or 0),
        "today_usage": {
            "tokens_in": int(usage.get("tokens_in") or 0),
            "tokens_out": int(usage.get("tokens_out") or 0),
            "calls": int(usage.get("calls") or 0),
        },
        "limit_reached": bool(p.get("limit_reached")),
        "paused_reason": paused_reason,
        "paused_until": p.get("paused_until"),
        "models_grouped": grouped,
        "models_count": len(models),
    }


def _backfill_counts() -> dict[str, int]:
    c = advision.backfill_counts()
    return {
        "existing": int(c.get("existing") or 0),
        "failed": int(c.get("failed") or 0),
        "queued": int(c.get("queued") or 0),
        "pending": int(c.get("queued") or 0),
    }


def _adskip_status() -> dict[str, Any]:
    rec_prov = (db.get_setting("adskip_ai_recorded_provider") or "").strip()
    rec_model = (db.get_setting("adskip_ai_recorded_model") or "").strip() or aimodels.AUTO_FAST
    live_prov = (db.get_setting("adskip_ai_live_provider") or "same").strip() or "same"
    live_model = (db.get_setting("adskip_ai_live_model") or "").strip() or aimodels.AUTO_FAST
    return {
        "adskip_ai_enabled": db.get_setting("adskip_ai_enabled") == "1",
        "adskip_ai_recorded_provider": rec_prov,
        "adskip_ai_recorded_model": rec_model,
        "adskip_ai_provider": rec_prov,
        "adskip_ai_model": rec_model,
        "adskip_ai_live": db.get_setting("adskip_ai_live") == "1",
        "adskip_ai_live_provider": live_prov,
        "adskip_ai_live_model": live_model,
        "adskip_ai_auto_backfill_failed": db.get_setting("adskip_ai_auto_backfill_failed") != "0",
        "adskip_ai_onboarded": db.get_setting("adskip_ai_onboarded") == "1",
        "adskip_ai_recorded_lanes": advision.recorded_lanes(),
        "backfill_counts": _backfill_counts(),
        # How the AI checks did in the last 24 hours, in one line.
        "summary": advision.summary(),
        "summary_line": advision.summary_line(),
    }


def _status_payload() -> dict[str, Any]:
    return {
        "ok": True,
        "terminal_available": aiterm.available(),
        "show_advanced_settings": db.get_setting("show_advanced_settings") == "1",
        "providers": [_serialize_provider(p) for p in aiservices.list_providers()],
        "adskip": _adskip_status(),
    }


def _bad_provider(provider: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": f"Unknown AI service: {provider}"}, status_code=400)


def _provider_secret(provider: str) -> str:
    try:
        row = aiservices._get_row(provider)
        return str(row["api_key"] or "") if row else ""
    except Exception:
        return ""


@router.get("/api/ai/status")
def ai_status(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    return _status_payload()


@router.post("/settings/ai-advanced")
async def ai_advanced_toggle(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    data = await _read_payload(request)
    raw = data.get("show_advanced_settings")
    if raw is None:
        raw = data.get("enabled")
    val = _as_bool_str(raw, "0")
    db.set_setting("show_advanced_settings", val)
    return {"ok": True, "show_advanced_settings": val == "1"}


@router.post("/settings/ai-services/{provider}")
async def ai_service_save(request: Request, provider: str):
    denied = _require_admin(request)
    if denied:
        return denied
    if provider not in aiservices.PROVIDERS:
        return _bad_provider(provider)

    data = await _read_payload(request)
    if str(data.get("action") or "").strip().lower() == "disconnect":
        aiservices.disconnect_provider(provider)
        if (db.get_setting("adskip_ai_recorded_provider") or "").strip() == provider:
            db.set_setting("adskip_ai_recorded_provider", "")
        if (db.get_setting("adskip_ai_live_provider") or "").strip() == provider:
            db.set_setting("adskip_ai_live_provider", "same")
        health.refresh_ai_adskip()
        return {
            "ok": True,
            "provider": _serialize_provider(aiservices.get_provider(provider)),
            "adskip": _adskip_status(),
        }

    raw_key = data.get("api_key")
    api_key = None if raw_key is None or _is_masked_secret(str(raw_key)) else str(raw_key)
    base_url = str(data["base_url"]) if "base_url" in data and data["base_url"] is not None else None
    cli_path = str(data["cli_path"]) if "cli_path" in data and data["cli_path"] is not None else None
    extra_args = str(data["extra_args"]) if "extra_args" in data and data["extra_args"] is not None else None
    prompt_prefix = (
        str(data["prompt_prefix"]) if "prompt_prefix" in data and data["prompt_prefix"] is not None else None
    )
    in_limit = _as_limit(data["daily_tokens_in_limit"]) if "daily_tokens_in_limit" in data else None
    out_limit = _as_limit(data["daily_tokens_out_limit"]) if "daily_tokens_out_limit" in data else None

    updated = aiservices.save_provider(
        provider,
        api_key=api_key,
        base_url=base_url,
        cli_path=cli_path,
        daily_tokens_in_limit=in_limit,
        daily_tokens_out_limit=out_limit,
        extra_args=extra_args,
        prompt_prefix=prompt_prefix,
    )
    health.refresh_ai_adskip()
    return {"ok": True, "provider": _serialize_provider(updated)}


@router.post("/settings/ai-services/{provider}/test")
def ai_service_test(request: Request, provider: str):
    denied = _require_admin(request)
    if denied:
        return denied
    if provider not in aiservices.PROVIDERS:
        return _bad_provider(provider)

    try:
        result = aiservices.test_provider(provider)
    except Exception as exc:  # noqa: BLE001
        health.refresh_ai_adskip()
        secret = _provider_secret(provider)
        msg = (
            aiservices._scrub_text(str(exc), secret=secret)
            or f"{aiservices.PROVIDER_LABELS.get(provider, provider)} test failed."
        )
        return {
            "ok": False,
            "error": msg,
            "provider": _serialize_provider(aiservices.get_provider(provider)),
        }

    health.refresh_ai_adskip()
    backfilled = 0
    rec_provider = (db.get_setting("adskip_ai_recorded_provider") or "").strip()
    if (
        db.get_setting("adskip_ai_enabled") == "1"
        and db.get_setting("adskip_ai_auto_backfill_failed") != "0"
        and provider == rec_provider
    ):
        backfilled = advision.queue_backfill("failed")
        if backfilled > 0:
            advision.tick()

    return {
        "ok": True,
        "result": result,
        "backfilled": backfilled,
        "provider": _serialize_provider(aiservices.get_provider(provider)),
        "adskip": _adskip_status(),
    }


@router.post("/settings/ai-services/{provider}/models")
def ai_service_models(request: Request, provider: str):
    denied = _require_admin(request)
    if denied:
        return denied
    if provider not in aiservices.PROVIDERS:
        return _bad_provider(provider)

    try:
        aiservices.refresh_models(provider)
        err = ""
    except Exception as exc:  # noqa: BLE001
        secret = _provider_secret(provider)
        err = aiservices._scrub_text(str(exc), secret=secret) or "Could not refresh models."

    prov = _serialize_provider(aiservices.get_provider(provider))
    return {
        "ok": not bool(err),
        "error": err,
        "models_grouped": prov["models_grouped"],
        "models_count": prov["models_count"],
        "provider": prov,
    }


@router.post("/settings/ai-services/{provider}/reset-usage")
def ai_service_reset_usage(request: Request, provider: str):
    denied = _require_admin(request)
    if denied:
        return denied
    if provider not in aiservices.PROVIDERS:
        return _bad_provider(provider)

    aiservices.reset_today_usage(provider)
    health.refresh_ai_adskip()
    prov = _serialize_provider(aiservices.get_provider(provider))
    return {"ok": True, "today_usage": prov["today_usage"], "provider": prov}


@router.post("/settings/ai-ads")
async def ai_ads_save(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    data = await _read_payload(request)

    rec_prov = data.get("adskip_ai_recorded_provider")
    if rec_prov is None:
        rec_prov = data.get("adskip_ai_provider")
    if rec_prov is not None:
        rec_prov_s = str(rec_prov).strip()
        if rec_prov_s and rec_prov_s not in aiservices.PROVIDERS:
            return _bad_provider(rec_prov_s)
        db.set_setting("adskip_ai_recorded_provider", rec_prov_s)

    rec_model = data.get("adskip_ai_recorded_model")
    if rec_model is None:
        rec_model = data.get("adskip_ai_model")
    if rec_model is not None:
        db.set_setting("adskip_ai_recorded_model", str(rec_model).strip() or aimodels.AUTO_FAST)

    if "adskip_ai_live_provider" in data and data["adskip_ai_live_provider"] is not None:
        live_prov_s = str(data["adskip_ai_live_provider"]).strip() or "same"
        if live_prov_s != "same" and live_prov_s not in aiservices.PROVIDERS:
            return _bad_provider(live_prov_s)
        db.set_setting("adskip_ai_live_provider", live_prov_s)

    if "adskip_ai_live_model" in data and data["adskip_ai_live_model"] is not None:
        db.set_setting("adskip_ai_live_model", str(data["adskip_ai_live_model"]).strip() or aimodels.AUTO_FAST)

    if "adskip_ai_enabled" in data:
        db.set_setting("adskip_ai_enabled", _as_bool_str(data["adskip_ai_enabled"], "0"))
    if "adskip_ai_live" in data:
        db.set_setting("adskip_ai_live", _as_bool_str(data["adskip_ai_live"], "0"))
    if "adskip_ai_auto_backfill_failed" in data:
        db.set_setting("adskip_ai_auto_backfill_failed", _as_bool_str(data["adskip_ai_auto_backfill_failed"], "1"))
    if "adskip_ai_recorded_lanes" in data:
        try:
            lanes = int(str(data["adskip_ai_recorded_lanes"]))
        except ValueError:
            lanes = 1
        db.set_setting("adskip_ai_recorded_lanes", str(max(1, min(advision.MAX_RECORDED_LANES, lanes))))
    if "adskip_ai_onboarded" in data:
        db.set_setting("adskip_ai_onboarded", _as_bool_str(data["adskip_ai_onboarded"], "0"))

    health.refresh_ai_adskip()
    if db.get_setting("adskip_ai_enabled") == "1":
        advision.tick()
    return {"ok": True, "adskip": _adskip_status()}


@router.post("/settings/ai-ads/backfill")
async def ai_ads_backfill(request: Request):
    denied = _require_admin(request)
    if denied:
        return denied
    data = await _read_payload(request)
    scope = str(data.get("scope") or "").strip().lower()
    if scope not in ("existing", "failed", "dismiss_onboard"):
        return JSONResponse({"ok": False, "error": "Unknown backfill scope."}, status_code=400)

    if scope == "dismiss_onboard":
        db.set_setting("adskip_ai_onboarded", "1")
        queued = 0
    elif scope == "existing":
        db.set_setting("adskip_ai_onboarded", "1")
        queued = advision.queue_backfill("existing")
    else:
        queued = advision.queue_backfill("failed")

    if queued > 0 and db.get_setting("adskip_ai_enabled") == "1":
        advision.tick()

    return {
        "ok": True,
        "queued": queued,
        "backfill_counts": _backfill_counts(),
        "adskip_ai_onboarded": db.get_setting("adskip_ai_onboarded") == "1",
    }


@router.post("/api/recordings/{rec_id}/redetect-ads")
def redetect_recording_ads(request: Request, rec_id: int):
    denied = _require_admin(request)
    if denied:
        return denied
    rec = recorder.get(rec_id)
    if not rec or rec["kind"] != "recording":
        return JSONResponse({"ok": False, "error": "Recording not found."}, status_code=404)
    if db.get_setting("adskip_ai_enabled") != "1":
        return JSONResponse({"ok": False, "error": "AI commercial detection is disabled."}, status_code=400)
    rec_prov = (db.get_setting("adskip_ai_recorded_provider") or "").strip()
    if rec_prov not in aiservices.PROVIDERS:
        return JSONResponse({"ok": False, "error": "No AI service is selected."}, status_code=400)

    queued = advision.queue_recording(rec_id)
    if queued:
        advision.tick()
    return {"ok": True, "queued": bool(queued)}
