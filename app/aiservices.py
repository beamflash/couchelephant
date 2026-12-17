"""Reusable AI services layer: HTTP/CLI vision execution, budgets, auth, and circuit breaker."""

from __future__ import annotations

import base64
import datetime
import io
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import zoneinfo
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from . import aimodels, db, paths

log = logging.getLogger("couchelephant.aiservices")

PROVIDERS: tuple[str, ...] = (
    "anthropic",
    "openai",
    "gemini",
    "openrouter",
    "openai_compat",
    "cli_claude",
    "cli_codex",
    "cli_agy",
    "cli_opencode",
)

PROVIDER_LABELS: dict[str, str] = {
    "anthropic": "Anthropic API",
    "openai": "OpenAI API",
    "gemini": "Google Gemini API",
    "openrouter": "OpenRouter",
    "openai_compat": "OpenAI-compatible / Ollama",
    "cli_claude": "Claude CLI",
    "cli_codex": "Codex CLI",
    "cli_agy": "AGY CLI",
    "cli_opencode": "OpenCode",
}

CLI_PROVIDERS: tuple[str, ...] = ("cli_claude", "cli_codex", "cli_agy", "cli_opencode")

_CLI_BINARIES: dict[str, str] = {
    "cli_claude": "claude",
    "cli_codex": "codex",
    "cli_agy": "agy",
    "cli_opencode": "opencode",
}

MAX_OUTPUT_TOKENS = 1024
CLI_STATUS_TIMEOUT = 45.0
CLI_RULE = ("Look at the picture and answer. Open it with your file-reading tool only. "
            "Do not run commands, scripts or code, and do not write files. "
            "Reply with the JSON only.")
# Models that think first (GPT-5, o-series, Gemini 2.5) spend part of the
# reply limit on thinking; 1024 can leave nothing for the answer.
THINKING_OUTPUT_TOKENS = 4096
OPENROUTER_BASE = "https://openrouter.ai/api"
# OpenRouter shows these on its own usage pages.
OPENROUTER_HEADERS = {"HTTP-Referer": "https://couchelephant.app", "X-Title": "CouchElephant"}
EXPIRY_WARN_SECONDS = 48 * 3600
TRANSIENT_BACKOFF_SECONDS = (300, 1800, 7200, 86400)

_STRIP_ENV_VARS = frozenset(
    {
        "PLEX_TOKEN",
        "TMDB_KEY",
        "SPORTSDB_KEY",
        "PGPASSWORD",
        "PG_PASSWORD",
        "MYSQL_PWD",
        "DB_PASSWORD",
        "DATABASE_URL",
        "DEMO_CODE",
        "SECRET_KEY",
        "SESSION_SECRET",
        "AUTH_SECRET",
    }
)

_UPDATE_MARKERS = (
    "unknown option",
    "unknown flag",
    "unrecognized option",
    "unrecognized argument",
    "unrecognized arguments",
    "unexpected argument",
    "invalid option",
    "no such option",
    "deprecated flag",
    "flag provided but not defined",
    "minimum version",
    "please update",
    "update required",
    "needs an update",
    "upgrade required",
    "cli is out of date",
    "outdated version",
    "unsupported version",
)

_AUTH_MARKERS = (
    "not logged in",
    "not authenticated",
    "please log in",
    "please login",
    "login required",
    "sign in required",
    "auth expired",
    "authentication failed",
    "authentication error",
    "unauthorized",
    "invalid api key",
    "token expired",
    "expired token",
    "credentials expired",
    "claude auth login",
    "codex login",
    "agy login",
)

_QUOTA_MARKERS = (
    "rate limit",
    "too many requests",
    "quota exceeded",
    "usage limit",
    "credit balance",
    "http 429",
    "status 429",
    "error 429",
    "(429)",
    "429 too many",
)

_MODEL_NOT_FOUND_MARKERS = (
    "model_not_found",
    "model not found",
    "unknown model",
    "invalid model",
    "not_found_error",
)

_transport: httpx.BaseTransport | None = None
_PROBE_JPEG_CACHE: bytes | None = None


class AIError(RuntimeError):
    """Structured error raised by AI provider operations."""

    def __init__(self, message: str, *, kind: str = "runtime", provider: str = ""):
        super().__init__(message)
        self.kind = kind
        self.provider = provider


class BadReplyError(AIError):
    """The service answered, but not with the JSON asked for. The service
    itself works, so this is asked again and never pauses the service."""


class _ModelNotFoundError(Exception):
    """Internal signal to trigger a single catalog refresh + safe successor retry."""


def _now() -> int:
    return int(time.time())


def _require_provider(provider_id: str) -> str:
    if provider_id not in PROVIDERS:
        raise AIError(f"Unknown AI service: {provider_id}", kind="config", provider=provider_id)
    return provider_id


def _label(provider_id: str) -> str:
    return PROVIDER_LABELS.get(provider_id, provider_id)


def _probe_jpeg_bytes() -> bytes:
    global _PROBE_JPEG_CACHE
    if _PROBE_JPEG_CACHE is None:
        buf = io.BytesIO()
        Image.new("RGB", (1, 1), (0, 0, 0)).save(buf, format="JPEG")
        _PROBE_JPEG_CACHE = buf.getvalue()
    return _PROBE_JPEG_CACHE


def _server_day(now: int | float | None = None) -> str:
    tz_name = db.get_setting("timezone") or "UTC"
    try:
        tz = zoneinfo.ZoneInfo(tz_name)
    except Exception:
        tz = zoneinfo.ZoneInfo("UTC")
    ts = _now() if now is None else now
    return datetime.datetime.fromtimestamp(ts, tz=tz).strftime("%Y-%m-%d")


def _using_persistent_ai_dir() -> bool:
    return bool(os.environ.get("COUCHELEPHANT_AI_HOME", "").strip() or paths._in_container())


def ai_home() -> str:
    """Return persistent AI home directory, creating /data/ai subdirs in Docker."""
    override = os.environ.get("COUCHELEPHANT_AI_HOME", "").strip()
    if override:
        base = override
        create = True
    elif paths._in_container():
        base = "/data/ai"
        create = True
    else:
        base = str(Path.home())
        create = False

    if create:
        for rel in (
            ".local/bin",
            ".local/share",
            "npm-global/bin",
            ".config",
            ".cache",
            ".claude",
            ".codex",
        ):
            try:
                os.makedirs(os.path.join(base, rel), exist_ok=True)
            except OSError:
                pass
    return base


def cli_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a child env stripped of CouchElephant secrets and wired to ai_home in Docker."""
    source = dict(os.environ if base_env is None else base_env)
    env = {
        k: v
        for k, v in source.items()
        if k not in _STRIP_ENV_VARS and not k.startswith("COUCHELEPHANT_")
    }
    home = ai_home()
    if _using_persistent_ai_dir():
        env["HOME"] = home
        env["npm_config_prefix"] = os.path.join(home, "npm-global")
        env["XDG_CONFIG_HOME"] = os.path.join(home, ".config")
        env["XDG_DATA_HOME"] = os.path.join(home, ".local", "share")
        env["XDG_CACHE_HOME"] = os.path.join(home, ".cache")
        env["CLAUDE_CONFIG_DIR"] = os.path.join(home, ".claude")
        env["CODEX_HOME"] = os.path.join(home, ".codex")
        prepend = [
            os.path.join(home, ".local", "bin"),
            os.path.join(home, "npm-global", "bin"),
        ]
        existing = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        merged = prepend + [p for p in existing if p not in prepend]
        env["PATH"] = os.pathsep.join(merged)
    elif "HOME" not in env:
        env["HOME"] = home
    return env


def _find_cli_binary(provider_id: str, cli_path: str = "", env: dict[str, str] | None = None) -> str:
    if provider_id not in CLI_PROVIDERS:
        return ""
    search_env = env or cli_env()
    search_path = search_env.get("PATH", "")
    explicit = (cli_path or "").strip()
    if explicit:
        if os.path.sep in explicit or (os.path.altsep and os.path.altsep in explicit):
            return explicit if os.path.isfile(explicit) and os.access(explicit, os.X_OK) else ""
        return shutil.which(explicit, path=search_path) or ""

    bin_name = _CLI_BINARIES[provider_id]
    if _using_persistent_ai_dir():
        home = ai_home()
        for folder in (os.path.join(home, ".local", "bin"), os.path.join(home, "npm-global", "bin")):
            found = shutil.which(bin_name, path=folder)
            if found:
                return found
    return shutil.which(bin_name, path=search_path) or ""


def find_cli_binary(provider_id: str, cli_path: str = "", env: dict[str, str] | None = None) -> str:
    """Locate a configured or PATH-installed CLI binary for an AI CLI provider."""
    return _find_cli_binary(provider_id, cli_path, env)


def _parse_extra(raw: str | None) -> dict[str, Any]:
    data = db.unjs(raw, default={})
    return data if isinstance(data, dict) else {}


def _scrub_text(text: str, secret: str = "") -> str:
    cleaned = (text or "").strip()
    if secret and secret in cleaned:
        cleaned = cleaned.replace(secret, "[removed]")
    cleaned = " ".join(cleaned.split())
    return cleaned[:240]


def _row_to_provider_dict(provider_id: str, row: Any) -> dict[str, Any]:
    kind = "cli" if provider_id in CLI_PROVIDERS else "http"
    api_key = row["api_key"] if row else ""
    base_url = row["base_url"] if row else ""
    cli_path = row["cli_path"] if row else ""
    cli_version = row["cli_version"] if row else ""
    extra = _parse_extra(row["extra_json"] if row else "{}")
    in_limit = int(row["daily_tokens_in_limit"] or 0) if row else 0
    out_limit = int(row["daily_tokens_out_limit"] or 0) if row else 0

    raw_models = db.unjs(row["models_json"] if row else "[]", default=[])
    models = raw_models if isinstance(raw_models, list) else []
    detected = _find_cli_binary(provider_id, cli_path) if kind == "cli" else ""
    usage = today_usage(provider_id)

    if provider_id == "openai_compat":
        configured = bool(base_url.strip())
    elif kind == "http":
        configured = bool(api_key.strip())
    else:
        configured = bool(detected)

    limit_reached = (in_limit > 0 and usage["tokens_in"] >= in_limit) or (
        out_limit > 0 and usage["tokens_out"] >= out_limit
    )

    return {
        "id": provider_id,
        "label": _label(provider_id),
        "kind": kind,
        "configured": configured,
        "installed": True if kind == "http" else bool(detected),
        "has_api_key": bool(api_key),
        "base_url": base_url,
        "cli_path": cli_path,
        "detected_cli_path": detected,
        "cli_version": cli_version,
        "extra": extra,
        "daily_tokens_in_limit": in_limit,
        "daily_tokens_out_limit": out_limit,
        "models": models,
        "grouped_models": aimodels.group_for_picker(models),
        "models_fetched_at": row["models_fetched_at"] if row else None,
        "usage": usage,
        "limit_reached": limit_reached,
        "auth_state": row["auth_state"] if row else "",
        "auth_checked_at": row["auth_checked_at"] if row else None,
        "auth_expires_at": row["auth_expires_at"] if row else None,
        "paused_reason": row["paused_reason"] if row else "",
        "paused_until": row["paused_until"] if row else None,
        "consecutive_fails": int(row["consecutive_fails"] or 0) if row else 0,
        "updated_at": row["updated_at"] if row else None,
    }


def _get_row(provider_id: str) -> Any:
    return db.one("SELECT * FROM ai_providers WHERE id = ?", (provider_id,))


def _ensure_row(provider_id: str) -> None:
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO ai_providers (id) VALUES (?)", (provider_id,))


def list_providers() -> list[dict[str, Any]]:
    """Return all configured and available AI providers with usage and model metadata."""
    try:
        rows = {r["id"]: r for r in db.query("SELECT * FROM ai_providers")}
    except Exception:
        rows = {}
    return [_row_to_provider_dict(pid, rows.get(pid)) for pid in PROVIDERS]


def get_provider(provider_id: str) -> dict[str, Any]:
    """Return metadata for one AI provider."""
    _require_provider(provider_id)
    try:
        row = _get_row(provider_id)
    except Exception:
        row = None
    return _row_to_provider_dict(provider_id, row)


def save_provider(
    provider_id: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    cli_path: str | None = None,
    daily_tokens_in_limit: int | None = None,
    daily_tokens_out_limit: int | None = None,
    extra: dict[str, Any] | None = None,
    extra_args: str | None = None,
    prompt_prefix: str | None = None,
) -> dict[str, Any]:
    """Create or update an AI provider configuration and reset stale pauses on credential edits."""
    _require_provider(provider_id)
    _ensure_row(provider_id)
    row = _get_row(provider_id)

    updates: dict[str, Any] = {"updated_at": _now()}
    cred_changed = False

    if api_key is not None:
        updates["api_key"] = api_key.strip()
        cred_changed = True
    if base_url is not None:
        updates["base_url"] = base_url.strip().rstrip("/")
        cred_changed = True
    if cli_path is not None:
        updates["cli_path"] = cli_path.strip()
        cred_changed = True
    if daily_tokens_in_limit is not None:
        updates["daily_tokens_in_limit"] = max(0, int(daily_tokens_in_limit))
    if daily_tokens_out_limit is not None:
        updates["daily_tokens_out_limit"] = max(0, int(daily_tokens_out_limit))

    if extra is not None or extra_args is not None or prompt_prefix is not None:
        merged = _parse_extra(row["extra_json"] if row else "{}")
        if isinstance(extra, dict):
            merged.update(extra)
        if extra_args is not None:
            cleaned_args = extra_args.strip()
            if cleaned_args:
                merged["extra_args"] = cleaned_args
            else:
                merged.pop("extra_args", None)
        if prompt_prefix is not None:
            if prompt_prefix.strip():
                merged["prompt_prefix"] = prompt_prefix
            else:
                merged.pop("prompt_prefix", None)
        updates["extra_json"] = db.js(merged)
        cred_changed = True

    if cred_changed:
        updates["paused_reason"] = ""
        updates["paused_until"] = None
        updates["consecutive_fails"] = 0
        if row and row["auth_state"] in ("expired", "error", "update_needed", "missing"):
            updates["auth_state"] = ""

    cols = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [provider_id]
    with db.tx() as c:
        c.execute(f"UPDATE ai_providers SET {cols} WHERE id = ?", vals)
    return get_provider(provider_id)


def disconnect_provider(provider_id: str) -> None:
    """Remove stored credentials, cached catalog, and circuit-breaker state for a provider."""
    _require_provider(provider_id)
    with db.tx() as c:
        c.execute("DELETE FROM ai_providers WHERE id = ?", (provider_id,))


def today_usage(provider_id: str) -> dict[str, Any]:
    """Return today's token and call counters in the server's configured timezone."""
    _require_provider(provider_id)
    day = _server_day(_now())
    try:
        row = db.one(
            "SELECT tokens_in, tokens_out, calls FROM ai_usage_daily WHERE provider_id = ? AND day = ?",
            (provider_id, day),
        )
    except Exception:
        row = None
    return {
        "provider_id": provider_id,
        "day": day,
        "tokens_in": int(row["tokens_in"] or 0) if row else 0,
        "tokens_out": int(row["tokens_out"] or 0) if row else 0,
        "calls": int(row["calls"] or 0) if row else 0,
    }


def reset_today_usage(provider_id: str) -> None:
    """Reset today's token counters for a provider so blocked budgets resume immediately."""
    _require_provider(provider_id)
    day = _server_day(_now())
    with db.tx() as c:
        c.execute(
            "DELETE FROM ai_usage_daily WHERE provider_id = ? AND day = ?",
            (provider_id, day),
        )


def _record_usage(provider_id: str, tokens_in: int, tokens_out: int) -> None:
    day = _server_day(_now())
    tin = max(0, int(tokens_in))
    tout = max(0, int(tokens_out))
    with db.tx() as c:
        c.execute(
            "INSERT INTO ai_usage_daily (provider_id, day, tokens_in, tokens_out, calls) "
            "VALUES (?, ?, ?, ?, 1) "
            "ON CONFLICT(provider_id, day) DO UPDATE SET "
            "tokens_in = tokens_in + excluded.tokens_in, "
            "tokens_out = tokens_out + excluded.tokens_out, "
            "calls = calls + 1",
            (provider_id, day, tin, tout),
        )


def check_budget(provider_id: str) -> None:
    """Raise AIError(kind='limit') if the provider reached either configured daily token limit."""
    _require_provider(provider_id)
    row = _get_row(provider_id)
    if not row:
        return
    in_lim = int(row["daily_tokens_in_limit"] or 0)
    out_lim = int(row["daily_tokens_out_limit"] or 0)
    if in_lim <= 0 and out_lim <= 0:
        return
    usage = today_usage(provider_id)
    if in_lim > 0 and usage["tokens_in"] >= in_lim:
        raise AIError(
            f"{_label(provider_id)} daily input token limit reached.",
            kind="limit",
            provider=provider_id,
        )
    if out_lim > 0 and usage["tokens_out"] >= out_lim:
        raise AIError(
            f"{_label(provider_id)} daily output token limit reached.",
            kind="limit",
            provider=provider_id,
        )


def is_paused(provider_id: str, now: int | None = None) -> str | None:
    """Return the active pause reason if the provider circuit breaker is open, else None."""
    _require_provider(provider_id)
    try:
        row = db.one(
            "SELECT paused_reason, paused_until FROM ai_providers WHERE id = ?",
            (provider_id,),
        )
    except Exception:
        return None
    if not row or not row["paused_reason"]:
        return None
    until = row["paused_until"]
    if until is None or int(until) <= 0:
        return row["paused_reason"]
    cur = _now() if now is None else int(now)
    return row["paused_reason"] if cur < int(until) else None


def _record_success(provider_id: str, auth_state: str | None = None) -> None:
    _ensure_row(provider_id)
    row = _get_row(provider_id)
    cur_auth = row["auth_state"] if row else ""
    next_auth = auth_state if auth_state is not None else ("expiring" if cur_auth == "expiring" else "ready")
    with db.tx() as c:
        c.execute(
            "UPDATE ai_providers SET paused_reason = '', paused_until = NULL, "
            "consecutive_fails = 0, auth_state = ?, updated_at = ? WHERE id = ?",
            (next_auth, _now(), provider_id),
        )


def _record_failure(provider_id: str, err: AIError) -> None:
    if err.kind == "limit":
        return
    _ensure_row(provider_id)
    row = _get_row(provider_id)
    fails = (int(row["consecutive_fails"] or 0) if row else 0) + 1
    now = _now()

    if err.kind == "auth_expired":
        reason, until, auth_state = "auth_expired", None, "expired"
    elif err.kind == "update_needed":
        reason, until, auth_state = "update_needed", None, "update_needed"
    elif err.kind == "config":
        reason, until, auth_state = "config", None, (row["auth_state"] if row else "")
    else:
        idx = min(fails - 1, len(TRANSIENT_BACKOFF_SECONDS) - 1)
        reason = err.kind or "runtime"
        until = now + TRANSIENT_BACKOFF_SECONDS[idx]
        auth_state = row["auth_state"] if row else ""

    with db.tx() as c:
        c.execute(
            "UPDATE ai_providers SET paused_reason = ?, paused_until = ?, "
            "consecutive_fails = ?, auth_state = ?, updated_at = ? WHERE id = ?",
            (reason, until, fails, auth_state, now, provider_id),
        )


def _http_client(timeout: float) -> httpx.Client:
    kwargs: dict[str, Any] = {"timeout": timeout}
    if _transport is not None:
        kwargs["transport"] = _transport
    return httpx.Client(**kwargs)


def _run_cli(
    cmd: list[str],
    *,
    cwd: str,
    env: dict[str, str],
    timeout: float,
    provider_id: str,
) -> tuple[int, str, str]:
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "cwd": cwd,
        "env": env,
        "shell": False,
    }
    if os.name != "nt":
        kwargs["start_new_session"] = True
    else:
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    try:
        proc = subprocess.Popen(cmd, **kwargs)
    except FileNotFoundError as exc:
        raise AIError(
            f"{_label(provider_id)} is not installed.",
            kind="config",
            provider=provider_id,
        ) from exc
    except OSError as exc:
        raise AIError(
            f"{_label(provider_id)} failed to start: {_scrub_text(str(exc))}",
            kind="runtime",
            provider=provider_id,
        ) from exc

    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode or 0, stdout or "", stderr or ""
    except subprocess.TimeoutExpired as exc:
        if os.name != "nt":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            proc.kill()
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        raise AIError(
            f"{_label(provider_id)} timed out after {timeout:.1f}s.",
            kind="runtime",
            provider=provider_id,
        ) from exc


def _image_dimensions(image_bytes: bytes) -> tuple[int, int]:
    try:
        with Image.open(io.BytesIO(image_bytes)) as im:
            return im.size
    except Exception:
        return (1000, 1000)


def _estimate_tokens(image_bytes: bytes, prompt: str, reply_text: str) -> tuple[int, int]:
    w, h = _image_dimensions(image_bytes)
    tin = max(1, int((w * h) / 750 + len(prompt) / 4))
    tout = max(1, int(len(reply_text) / 4))
    return tin, tout


def _strip_code_fence(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    return s


def _extract_json_dict(text: str, provider_id: str) -> dict[str, Any]:
    cleaned = _strip_code_fence(text)
    if not cleaned:
        raise BadReplyError(f"{_label(provider_id)} returned an empty response.", kind="runtime", provider=provider_id)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError as exc:
                _log_bad_reply(provider_id, cleaned)
                raise BadReplyError(
                    f"{_label(provider_id)} returned invalid JSON.",
                    kind="runtime",
                    provider=provider_id,
                ) from exc
        else:
            _log_bad_reply(provider_id, cleaned)
            raise BadReplyError(
                f"{_label(provider_id)} returned non-JSON output.",
                kind="runtime",
                provider=provider_id,
            ) from None
    if not isinstance(parsed, dict):
        raise BadReplyError(f"{_label(provider_id)} returned unexpected JSON shape.", kind="runtime", provider=provider_id)
    return parsed


def _log_bad_reply(provider_id: str, text: str) -> None:
    # What came back, so a model that keeps answering in prose can be seen.
    log.info("%s reply was not JSON: %r", _label(provider_id), _scrub_text(text[:200]))


def _check_http_error(resp: httpx.Response, provider_id: str, secret: str = "") -> None:
    code = resp.status_code
    body = _scrub_text(resp.text, secret=secret)
    low = body.lower()

    # Gemini answers a wrong key with 400 API_KEY_INVALID, not 401.
    if code in (401, 403) or (code == 400 and ("api_key_invalid" in low or "api key not valid" in low)):
        raise AIError(
            f"{_label(provider_id)} authentication rejected ({code}).",
            kind="auth_expired",
            provider=provider_id,
        )
    if code == 402:
        # OpenRouter: the account is out of credit.
        raise AIError(
            f"{_label(provider_id)} has no credit left (402).",
            kind="quota",
            provider=provider_id,
        )
    if code == 429:
        raise AIError(
            f"{_label(provider_id)} rate limit reached (429).",
            kind="quota",
            provider=provider_id,
        )
    if code in (400, 404) and (
        any(m in low for m in _MODEL_NOT_FOUND_MARKERS) or ("model" in low and "not found" in low)
    ):
        raise _ModelNotFoundError(body)
    if code in (400, 404):
        raise AIError(
            f"{_label(provider_id)} configuration error ({code}): {body}".rstrip(": "),
            kind="config",
            provider=provider_id,
        )
    if code == 529:
        raise AIError(f"{_label(provider_id)} overloaded (529).", kind="quota", provider=provider_id)
    raise AIError(f"{_label(provider_id)} returned HTTP {code}: {body}".rstrip(": "), kind="runtime", provider=provider_id)


def _openai_compat_urls(base_url: str) -> tuple[str, str]:
    base = base_url.strip().rstrip("/")
    if base.endswith("/v1"):
        return base, base[:-3]
    return f"{base}/v1", base


def _parse_http_json_dict(resp: httpx.Response, provider_id: str) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError as exc:
        raise AIError(
            f"{_label(provider_id)} returned invalid JSON.",
            kind="runtime",
            provider=provider_id,
        ) from exc
    if not isinstance(data, dict):
        raise AIError(
            f"{_label(provider_id)} returned unexpected JSON shape.",
            kind="runtime",
            provider=provider_id,
        )
    return data


def _int_or_none(val: Any) -> int | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return int(val)
    return None


def _extract_anthropic_reply(data: dict[str, Any], provider_id: str) -> tuple[str, int | None, int | None]:
    blocks = data.get("content")
    if not isinstance(blocks, list):
        raise AIError(
            f"{_label(provider_id)} returned unexpected response shape.",
            kind="runtime",
            provider=provider_id,
        )
    text = "".join(
        b.get("text", "")
        for b in blocks
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    )
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return text, _int_or_none(usage.get("input_tokens")), _int_or_none(usage.get("output_tokens"))


def _extract_openai_reply(data: dict[str, Any], provider_id: str) -> tuple[str, int | None, int | None]:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AIError(
            f"{_label(provider_id)} returned unexpected response shape.",
            kind="runtime",
            provider=provider_id,
        )
    msg = choices[0].get("message")
    if not isinstance(msg, dict):
        raise AIError(
            f"{_label(provider_id)} returned unexpected response shape.",
            kind="runtime",
            provider=provider_id,
        )
    content = msg.get("content", "")
    if isinstance(content, list):
        text = "".join(
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and isinstance(p.get("text"), str)
        )
    elif isinstance(content, str):
        text = content
    elif content is None:
        text = ""
    else:
        raise AIError(
            f"{_label(provider_id)} returned unexpected response shape.",
            kind="runtime",
            provider=provider_id,
        )
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    tin = _int_or_none(usage.get("prompt_tokens", usage.get("input_tokens")))
    tout = _int_or_none(usage.get("completion_tokens", usage.get("output_tokens")))
    return text, tin, tout


def _extract_gemini_reply(data: dict[str, Any], provider_id: str) -> tuple[str, int | None, int | None]:
    cands = data.get("candidates")
    if not isinstance(cands, list) or not cands or not isinstance(cands[0], dict):
        raise AIError(
            f"{_label(provider_id)} returned unexpected response shape.",
            kind="runtime",
            provider=provider_id,
        )
    cand_content = cands[0].get("content")
    if not isinstance(cand_content, dict):
        raise AIError(
            f"{_label(provider_id)} returned unexpected response shape.",
            kind="runtime",
            provider=provider_id,
        )
    parts = cand_content.get("parts")
    if not isinstance(parts, list):
        raise AIError(
            f"{_label(provider_id)} returned unexpected response shape.",
            kind="runtime",
            provider=provider_id,
        )
    text = "".join(
        p.get("text", "")
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str)
    )
    usage = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
    return text, _int_or_none(usage.get("promptTokenCount")), _int_or_none(usage.get("candidatesTokenCount"))


def _fetch_http_models(provider_id: str, row: Any) -> list[dict[str, Any]]:
    api_key = row["api_key"] if row else ""
    base_url = row["base_url"] if row else ""
    timeout = 15.0

    try:
        with _http_client(timeout) as client:
            if provider_id == "anthropic":
                if not api_key:
                    raise AIError(f"{_label(provider_id)} API key is not set.", kind="config", provider=provider_id)
                base = base_url or "https://api.anthropic.com"
                resp = client.get(
                    f"{base}/v1/models",
                    headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
                )
                if resp.status_code >= 400:
                    _check_http_error(resp, provider_id, secret=api_key)
                return aimodels.parse_api_models("anthropic", _parse_http_json_dict(resp, provider_id))

            if provider_id == "openai":
                if not api_key:
                    raise AIError(f"{_label(provider_id)} API key is not set.", kind="config", provider=provider_id)
                base = base_url or "https://api.openai.com"
                resp = client.get(
                    f"{base}/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                if resp.status_code >= 400:
                    _check_http_error(resp, provider_id, secret=api_key)
                return aimodels.parse_api_models("openai", _parse_http_json_dict(resp, provider_id))

            if provider_id == "gemini":
                if not api_key:
                    raise AIError(f"{_label(provider_id)} API key is not set.", kind="config", provider=provider_id)
                base = base_url or "https://generativelanguage.googleapis.com"
                resp = client.get(
                    f"{base}/v1beta/models",
                    headers={"x-goog-api-key": api_key},
                )
                if resp.status_code >= 400:
                    _check_http_error(resp, provider_id, secret=api_key)
                return aimodels.parse_api_models("gemini", _parse_http_json_dict(resp, provider_id))

            if provider_id == "openrouter":
                if not api_key:
                    raise AIError(f"{_label(provider_id)} API key is not set.", kind="config", provider=provider_id)
                base = base_url or OPENROUTER_BASE
                resp = client.get(
                    f"{base}/v1/models",
                    headers={"Authorization": f"Bearer {api_key}", **OPENROUTER_HEADERS},
                )
                if resp.status_code >= 400:
                    _check_http_error(resp, provider_id, secret=api_key)
                # The model list is public, so a bad key still lists models:
                # ask for the key's own details to prove it works.
                key_resp = client.get(
                    f"{base}/v1/key",
                    headers={"Authorization": f"Bearer {api_key}", **OPENROUTER_HEADERS},
                )
                if key_resp.status_code >= 400:
                    _check_http_error(key_resp, provider_id, secret=api_key)
                return aimodels.parse_api_models("openrouter", _parse_http_json_dict(resp, provider_id))

            if provider_id == "openai_compat":
                if not base_url:
                    raise AIError(f"{_label(provider_id)} base URL is not set.", kind="config", provider=provider_id)
                v1_base, root_base = _openai_compat_urls(base_url)
                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                resp = client.get(f"{v1_base}/models", headers=headers)
                if resp.status_code in (401, 403):
                    _check_http_error(resp, provider_id, secret=api_key)
                models = (
                    aimodels.parse_api_models("openai_compat", _parse_http_json_dict(resp, provider_id))
                    if resp.status_code < 400
                    else []
                )
                if not models:
                    tags_resp = client.get(f"{root_base}/api/tags", headers=headers)
                    if tags_resp.status_code < 400:
                        models = aimodels.parse_api_models(
                            "openai_compat", _parse_http_json_dict(tags_resp, provider_id)
                        )
                    elif resp.status_code >= 400:
                        _check_http_error(resp, provider_id, secret=api_key)
                return models
    except AIError:
        raise
    except _ModelNotFoundError as exc:
        raise AIError(
            f"{_label(provider_id)} model catalog endpoint was not found: {exc}",
            kind="config",
            provider=provider_id,
        ) from exc
    except httpx.HTTPError as exc:
        raise AIError(
            f"{_label(provider_id)} network error: {_scrub_text(str(exc), api_key)}",
            kind="network",
            provider=provider_id,
        ) from exc
    return []


def _classify_cli_failure(provider_id: str, stdout: str, stderr: str, returncode: int) -> AIError | _ModelNotFoundError:
    combined = f"{stderr}\n{stdout}".strip()
    low = combined.lower()
    snippet = _scrub_text(combined)

    if any(m in low for m in _UPDATE_MARKERS):
        return AIError(
            f"{_label(provider_id)} needs an update ({snippet})." if snippet else f"{_label(provider_id)} needs an update.",
            kind="update_needed",
            provider=provider_id,
        )
    if any(m in low for m in _AUTH_MARKERS) or " 401" in low or " 403" in low:
        return AIError(
            f"{_label(provider_id)} sign-in expired.",
            kind="auth_expired",
            provider=provider_id,
        )
    if any(m in low for m in _MODEL_NOT_FOUND_MARKERS) or ("model" in low and ("not found" in low or "does not exist" in low)):
        return _ModelNotFoundError(snippet or "model_not_found")
    if any(m in low for m in _QUOTA_MARKERS) or re.search(r"(?:^|\s)429(?=$|[\s,;:.])", low):
        return AIError(
            f"{_label(provider_id)} rate limit reached.",
            kind="quota",
            provider=provider_id,
        )
    detail = f": {snippet}" if snippet else f" (exit {returncode})"
    return AIError(f"{_label(provider_id)} failed{detail}.", kind="runtime", provider=provider_id)


def _load_codex_models_cache(env: dict[str, str]) -> list[dict[str, Any]]:
    """Read Codex CLI's local server-synced models_cache.json when available."""
    codex_home = env.get("CODEX_HOME") or os.path.join(env.get("HOME", ai_home()), ".codex")
    cache_path = os.path.join(codex_home, "models_cache.json")
    if not os.path.isfile(cache_path):
        return []
    try:
        raw = json.loads(Path(cache_path).read_text(encoding="utf-8"))
    except Exception:
        return []
    items = raw.get("models") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        vis = str(item.get("visibility") or "list").strip().lower()
        if vis and vis != "list":
            continue
        modalities = item.get("input_modalities")
        if isinstance(modalities, list) and modalities and "image" not in modalities:
            continue
        slug = str(item.get("slug") or item.get("id") or "").strip()
        if not slug or slug in seen:
            continue
        label = str(item.get("display_name") or item.get("name") or slug).strip()
        tier = aimodels.classify_tier(slug, label)
        if tier == "excluded":
            continue
        seen.add(slug)
        out.append({"id": slug, "label": label, "tier": tier})
    return out


def _fetch_cli_models(provider_id: str, row: Any) -> list[dict[str, Any]]:
    cli_path = row["cli_path"] if row else ""
    env = cli_env()
    bin_path = _find_cli_binary(provider_id, cli_path, env)
    if not bin_path:
        if provider_id in ("cli_claude", "cli_codex"):
            return aimodels.default_cli_models(provider_id)
        raise AIError(f"{_label(provider_id)} is not installed.", kind="config", provider=provider_id)

    if provider_id == "cli_codex":
        cached = _load_codex_models_cache(env)
        if cached:
            return cached

    try:
        rc, out, err = _run_cli([bin_path, "models"], cwd=ai_home(), env=env, timeout=15.0, provider_id=provider_id)
    except AIError as exc:
        if provider_id in ("cli_claude", "cli_codex"):
            return aimodels.default_cli_models(provider_id)
        if provider_id == "cli_opencode":
            return []
        raise exc

    if rc == 0:
        parsed = aimodels.parse_cli_models(provider_id, out)
        if parsed:
            return parsed
    elif provider_id in ("cli_agy",):
        classified = _classify_cli_failure(provider_id, out, err, rc)
        if isinstance(classified, AIError) and classified.kind in ("auth_expired", "update_needed"):
            raise classified

    if provider_id in ("cli_claude", "cli_codex"):
        return aimodels.default_cli_models(provider_id)
    return []


def refresh_models(provider_id: str) -> list[dict[str, Any]]:
    """Fetch, parse, and cache the provider's model catalog without dropping last-known-good on error."""
    _require_provider(provider_id)
    _ensure_row(provider_id)
    row = _get_row(provider_id)
    if provider_id in CLI_PROVIDERS:
        models = _fetch_cli_models(provider_id, row)
    else:
        models = _fetch_http_models(provider_id, row)

    if models:
        with db.tx() as c:
            c.execute(
                "UPDATE ai_providers SET models_json = ?, models_fetched_at = ?, updated_at = ? WHERE id = ?",
                (db.js(models), _now(), _now(), provider_id),
            )
    return models


def _jwt_exp(token: str) -> int | None:
    if not isinstance(token, str) or token.count(".") != 2:
        return None
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        exp = data.get("exp")
        if isinstance(exp, (int, float)) and exp > 0:
            return int(exp)
    except Exception:
        return None
    return None


def _parse_iso_epoch(val: Any) -> int | None:
    if isinstance(val, (int, float)) and val > 0:
        return int(val)
    if isinstance(val, str) and val.strip():
        s = val.strip()
        if s.isdigit():
            return int(s)
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.UTC)
            return int(dt.timestamp())
        except ValueError:
            return _jwt_exp(s)
    return None


def _extract_expiry_from_obj(obj: Any) -> int | None:
    found: list[int] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in ("exp", "expires_at", "expiresat", "expiry"):
                ts = _parse_iso_epoch(v)
                if ts:
                    found.append(ts)
            elif isinstance(v, str):
                ts = _jwt_exp(v)
                if ts:
                    found.append(ts)
            elif isinstance(v, (dict, list)):
                nested = _extract_expiry_from_obj(v)
                if nested:
                    found.append(nested)
    elif isinstance(obj, list):
        for item in obj:
            nested = _extract_expiry_from_obj(item)
            if nested:
                found.append(nested)
    return min(found) if found else None


def _probe_cli_version(provider_id: str, bin_path: str, env: dict[str, str], prev_version: str) -> str:
    try:
        rc, out, err = _run_cli([bin_path, "--version"], cwd=ai_home(), env=env, timeout=5.0, provider_id=provider_id)
    except AIError:
        return prev_version
    if rc != 0:
        return prev_version
    raw = (out or err or "").strip()
    if not raw:
        return prev_version
    new_ver = raw.splitlines()[0].strip()[:120]
    if new_ver:
        with db.tx() as c:
            c.execute("UPDATE ai_providers SET cli_version = ? WHERE id = ?", (new_ver, provider_id))
        if prev_version and new_ver != prev_version:
            try:
                refresh_models(provider_id)
            except Exception:
                pass
    return new_ver or prev_version


def check_auth(provider_id: str) -> dict[str, Any]:
    """Check auth state and expiry for HTTP or CLI providers without failing on --version."""
    _require_provider(provider_id)
    _ensure_row(provider_id)
    row = _get_row(provider_id)
    now = _now()

    if provider_id not in CLI_PROVIDERS:
        api_key = row["api_key"] if row else ""
        base_url = row["base_url"] if row else ""
        configured = bool(base_url) if provider_id == "openai_compat" else bool(api_key)
        if not configured:
            state, detail = "missing", f"{_label(provider_id)} is not configured."
        else:
            try:
                _fetch_http_models(provider_id, row)
                state, detail = "ready", f"{_label(provider_id)} is ready."
            except AIError as exc:
                if exc.kind == "auth_expired":
                    state, detail = "expired", str(exc)
                else:
                    state, detail = "error", str(exc)
        with db.tx() as c:
            c.execute(
                "UPDATE ai_providers SET auth_state = ?, auth_checked_at = ? WHERE id = ?",
                (state, now, provider_id),
            )
        return {"provider_id": provider_id, "auth_state": state, "expires_at": None, "cli_version": "", "detail": detail}

    env = cli_env()
    bin_path = _find_cli_binary(provider_id, row["cli_path"] if row else "", env)
    prev_ver = row["cli_version"] if row else ""
    if not bin_path:
        with db.tx() as c:
            c.execute(
                "UPDATE ai_providers SET auth_state = 'missing', auth_checked_at = ? WHERE id = ?",
                (now, provider_id),
            )
        return {
            "provider_id": provider_id,
            "auth_state": "missing",
            "expires_at": None,
            "cli_version": prev_ver,
            "detail": f"{_label(provider_id)} is not installed.",
        }

    cli_ver = _probe_cli_version(provider_id, bin_path, env, prev_ver)
    expires_at: int | None = None
    state = "ready"
    detail = f"{_label(provider_id)} is ready."

    status_cmds = {
        "cli_claude": ([bin_path, "auth", "status"],),
        "cli_codex": ([bin_path, "login", "status"],),
        "cli_agy": ([bin_path, "models"],),
        "cli_opencode": ([bin_path, "auth", "list"], [bin_path, "models"]),
    }

    for idx, cmd in enumerate(status_cmds[provider_id]):
        try:
            # The first run after a restart can take well over 10 s (Claude
            # CLI did on 1.5.89); a slow first answer is not an error.
            rc, out, err = _run_cli(cmd, cwd=ai_home(), env=env, timeout=CLI_STATUS_TIMEOUT, provider_id=provider_id)
        except AIError as exc:
            state, detail = "error", str(exc)
            break
        combined = f"{out}\n{err}".strip()
        low = combined.lower()

        # If first subcommand is unsupported by a CLI version, fall back to probe command.
        if (
            rc != 0
            and idx == 0
            and len(status_cmds[provider_id]) > 1
            and ("unknown command" in low or "unexpected argument" in low)
        ):
            continue

        if any(m in low for m in _UPDATE_MARKERS):
            state = "update_needed"
            detail = f"{_label(provider_id)} needs an update."
            break

        parsed_json = None
        if out.strip().startswith("{"):
            try:
                parsed_json = json.loads(out.strip())
            except json.JSONDecodeError:
                parsed_json = None

        if isinstance(parsed_json, dict):
            if parsed_json.get("loggedIn") is False or parsed_json.get("logged_in") is False:
                state, detail = "expired", f"{_label(provider_id)} sign-in expired."
                break
            expires_at = _extract_expiry_from_obj(parsed_json)

        if rc != 0 or any(m in low for m in _AUTH_MARKERS):
            state, detail = "expired", f"{_label(provider_id)} sign-in expired."
            break
        break

    if provider_id == "cli_codex" and state not in ("expired", "update_needed"):
        codex_home = env.get("CODEX_HOME") or os.path.join(env.get("HOME", ai_home()), ".codex")
        auth_file = os.path.join(codex_home, "auth.json")
        if os.path.isfile(auth_file):
            try:
                auth_data = json.loads(Path(auth_file).read_text(encoding="utf-8"))
                tokens_obj = auth_data.get("tokens") if isinstance(auth_data, dict) else None
                has_refresh = bool(
                    (isinstance(tokens_obj, dict) and str(tokens_obj.get("refresh_token") or "").strip())
                    or (isinstance(auth_data, dict) and str(auth_data.get("refresh_token") or "").strip())
                )
                if not has_refresh:
                    file_exp = _extract_expiry_from_obj(auth_data)
                    if file_exp and (expires_at is None or file_exp < expires_at):
                        expires_at = file_exp
            except Exception:
                pass

    if expires_at is not None and state == "ready":
        if expires_at <= now:
            state, detail = "expired", f"{_label(provider_id)} sign-in expired."
        elif expires_at - now <= EXPIRY_WARN_SECONDS:
            state, detail = "expiring", f"{_label(provider_id)} sign-in expires soon."

    with db.tx() as c:
        c.execute(
            "UPDATE ai_providers SET auth_state = ?, auth_checked_at = ?, auth_expires_at = ? WHERE id = ?",
            (state, now, expires_at, provider_id),
        )
    return {
        "provider_id": provider_id,
        "auth_state": state,
        "expires_at": expires_at,
        "cli_version": cli_ver,
        "detail": detail,
    }


def _call_http_vision(
    provider_id: str,
    row: Any,
    model: str,
    image_bytes: bytes,
    prompt: str,
    schema: dict[str, Any],
    timeout: float,
) -> tuple[dict[str, Any], int, int]:
    api_key = row["api_key"] if row else ""
    base_url = row["base_url"] if row else ""
    b64_img = base64.b64encode(image_bytes).decode("ascii")
    schema_hint = f"\n\nRespond with raw JSON only matching schema: {json.dumps(schema)}" if schema else ""
    full_prompt = prompt + schema_hint

    try:
        with _http_client(timeout) as client:
            if provider_id == "anthropic":
                base = base_url or "https://api.anthropic.com"
                resp = client.post(
                    f"{base}/v1/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": model,
                        "max_tokens": MAX_OUTPUT_TOKENS,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "image",
                                        "source": {"type": "base64", "media_type": "image/jpeg", "data": b64_img},
                                    },
                                    {"type": "text", "text": full_prompt},
                                ],
                            }
                        ],
                    },
                )
                if resp.status_code >= 400:
                    _check_http_error(resp, provider_id, secret=api_key)
                data = _parse_http_json_dict(resp, provider_id)
                text, tin, tout = _extract_anthropic_reply(data, provider_id)

            elif provider_id in ("openai", "openai_compat", "openrouter"):
                headers = {"Content-Type": "application/json"}
                if provider_id == "openai":
                    v1_base = f"{base_url or 'https://api.openai.com'}/v1"
                    resp_fmt: dict[str, Any] | None = (
                        {"type": "json_schema", "json_schema": {"name": "vision_result", "schema": schema}}
                        if schema
                        else None
                    )
                elif provider_id == "openrouter":
                    v1_base = f"{base_url or OPENROUTER_BASE}/v1"
                    # Not every model behind OpenRouter takes a schema; the
                    # prompt carries it, and JSON mode is the common ground.
                    resp_fmt = {"type": "json_object"} if schema else None
                    headers.update(OPENROUTER_HEADERS)
                else:
                    v1_base, _ = _openai_compat_urls(base_url)
                    resp_fmt = {"type": "json_object"} if schema else None

                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                # OpenAI's newer models refuse max_tokens and want
                # max_completion_tokens; local servers know only max_tokens.
                if provider_id == "openai":
                    limit = {"max_completion_tokens": THINKING_OUTPUT_TOKENS}
                elif provider_id == "openrouter":
                    limit = {"max_tokens": THINKING_OUTPUT_TOKENS}
                else:
                    limit = {"max_tokens": MAX_OUTPUT_TOKENS}
                payload: dict[str, Any] = {
                    "model": model,
                    **limit,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": full_prompt},
                                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                            ],
                        }
                    ],
                }
                if resp_fmt is not None:
                    payload["response_format"] = resp_fmt
                resp = client.post(f"{v1_base}/chat/completions", headers=headers, json=payload)
                if resp.status_code >= 400:
                    _check_http_error(resp, provider_id, secret=api_key)
                data = _parse_http_json_dict(resp, provider_id)
                text, tin, tout = _extract_openai_reply(data, provider_id)

            elif provider_id == "gemini":
                base = base_url or "https://generativelanguage.googleapis.com"
                gen_cfg: dict[str, Any] = {
                    "maxOutputTokens": THINKING_OUTPUT_TOKENS,
                    "responseMimeType": "application/json",
                }
                if schema:
                    gen_cfg["responseSchema"] = schema
                resp = client.post(
                    f"{base}/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json={
                        "contents": [
                            {
                                "parts": [
                                    {"text": prompt},
                                    {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                                ]
                            }
                        ],
                        "generationConfig": gen_cfg,
                    },
                )
                if resp.status_code >= 400:
                    _check_http_error(resp, provider_id, secret=api_key)
                data = _parse_http_json_dict(resp, provider_id)
                text, tin, tout = _extract_gemini_reply(data, provider_id)
            else:
                raise AIError(f"Unsupported HTTP provider: {provider_id}", kind="config", provider=provider_id)

    except (AIError, _ModelNotFoundError):
        raise
    except httpx.HTTPError as exc:
        raise AIError(
            f"{_label(provider_id)} network error: {_scrub_text(str(exc), api_key)}",
            kind="network",
            provider=provider_id,
        ) from exc

    parsed = _extract_json_dict(text, provider_id)
    est_in, est_out = _estimate_tokens(image_bytes, full_prompt, text)
    final_in = int(tin) if isinstance(tin, (int, float)) else est_in
    final_out = int(tout) if isinstance(tout, (int, float)) else est_out
    return parsed, final_in, final_out


def _parse_cli_output(
    provider_id: str,
    stdout: str,
    image_bytes: bytes,
    prompt: str,
) -> tuple[dict[str, Any], int, int]:
    text_out = (stdout or "").strip()
    tin: int | None = None
    tout: int | None = None
    parsed_result: dict[str, Any] | None = None

    if provider_id == "cli_opencode":
        chunks: list[str] = []
        for line in text_out.splitlines():
            s = line.strip()
            if not s or not s.startswith("{"):
                continue
            try:
                ev = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
            if part.get("type") == "text" or ev.get("type") == "text":
                txt = part.get("text") or ev.get("text")
                if isinstance(txt, str):
                    chunks.append(txt)
            for key in ("content", "response", "result", "delta"):
                if isinstance(ev.get(key), str):
                    chunks.append(ev[key])
            toks = part.get("tokens") or ev.get("tokens") or ev.get("usage")
            if isinstance(toks, dict):
                if isinstance(toks.get("input", toks.get("input_tokens", toks.get("prompt_tokens"))), (int, float)):
                    tin = int(toks.get("input", toks.get("input_tokens", toks.get("prompt_tokens"))))
                if isinstance(toks.get("output", toks.get("output_tokens", toks.get("completion_tokens"))), (int, float)):
                    tout = int(toks.get("output", toks.get("output_tokens", toks.get("completion_tokens"))))
        if chunks:
            raw_reply = "".join(chunks)
            parsed_result = _extract_json_dict(raw_reply, provider_id)
            est_in, est_out = _estimate_tokens(image_bytes, prompt, raw_reply)
            return parsed_result, (tin if tin is not None else est_in), (tout if tout is not None else est_out)

    # JSONL handling (Codex exec or structured streams).
    lines = [ln.strip() for ln in text_out.splitlines() if ln.strip()]
    if len(lines) > 1 and all(ln.startswith("{") for ln in lines):
        chunks = []
        for ln in lines:
            try:
                ev = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            if isinstance(item.get("text"), str):
                chunks.append(item["text"])
            if isinstance(ev.get("text"), str):
                chunks.append(ev["text"])
            usage = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
            if isinstance(usage.get("input_tokens"), (int, float)):
                tin = int(usage["input_tokens"])
            if isinstance(usage.get("output_tokens"), (int, float)):
                tout = int(usage["output_tokens"])
        if chunks:
            raw_reply = "".join(chunks)
            parsed_result = _extract_json_dict(raw_reply, provider_id)
            est_in, est_out = _estimate_tokens(image_bytes, prompt, raw_reply)
            return parsed_result, (tin if tin is not None else est_in), (tout if tout is not None else est_out)

    # Single JSON envelope (Claude CLI, AGY CLI, or raw schema JSON).
    try:
        envelope = json.loads(_strip_code_fence(text_out))
    except json.JSONDecodeError:
        parsed_result = _extract_json_dict(text_out, provider_id)
        est_in, est_out = _estimate_tokens(image_bytes, prompt, text_out)
        return parsed_result, est_in, est_out

    if not isinstance(envelope, dict):
        raise BadReplyError(f"{_label(provider_id)} returned unexpected JSON shape.", kind="runtime", provider=provider_id)

    if envelope.get("is_error") is True or (
        envelope.get("error") and "structured_output" not in envelope and "response" not in envelope
    ):
        err_detail = envelope.get("result") or envelope.get("error") or json.dumps(envelope)
        if isinstance(err_detail, dict):
            err_detail = err_detail.get("message") or json.dumps(err_detail)
        classified = _classify_cli_failure(provider_id, str(err_detail), "", 1)
        raise classified

    usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    if isinstance(usage.get("input_tokens"), (int, float)):
        tin = int(usage["input_tokens"])
        for extra_k in ("cache_creation_input_tokens", "cache_read_input_tokens"):
            if isinstance(usage.get(extra_k), (int, float)):
                tin += int(usage[extra_k])
    if isinstance(usage.get("output_tokens"), (int, float)):
        tout = int(usage["output_tokens"])

    if isinstance(envelope.get("structured_output"), dict):
        parsed_result = envelope["structured_output"]
        raw_reply = json.dumps(parsed_result)
    elif isinstance(envelope.get("response"), dict):
        parsed_result = envelope["response"]
        raw_reply = json.dumps(parsed_result)
    elif isinstance(envelope.get("response"), str):
        raw_reply = envelope["response"]
        parsed_result = _extract_json_dict(raw_reply, provider_id)
    elif isinstance(envelope.get("result"), dict):
        parsed_result = envelope["result"]
        raw_reply = json.dumps(parsed_result)
    elif isinstance(envelope.get("result"), str):
        raw_reply = envelope["result"]
        parsed_result = _extract_json_dict(raw_reply, provider_id)
    else:
        parsed_result = envelope
        raw_reply = text_out

    est_in, est_out = _estimate_tokens(image_bytes, prompt, raw_reply)
    return parsed_result, (tin if tin is not None else est_in), (tout if tout is not None else est_out)


def _strict_schema(schema: Any) -> Any:
    """The schema with additionalProperties: false on every object, and every
    property required, as OpenAI's strict mode demands."""
    if isinstance(schema, dict):
        out = {k: _strict_schema(v) for k, v in schema.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
            if isinstance(out.get("properties"), dict):
                out["required"] = list(out["properties"])
        return out
    if isinstance(schema, list):
        return [_strict_schema(v) for v in schema]
    return schema


def _call_cli_vision(
    provider_id: str,
    row: Any,
    model: str,
    image_bytes: bytes,
    prompt: str,
    schema: dict[str, Any],
    timeout: float,
) -> tuple[dict[str, Any], int, int]:
    env = cli_env()
    bin_path = _find_cli_binary(provider_id, row["cli_path"] if row else "", env)
    if not bin_path:
        raise AIError(f"{_label(provider_id)} is not installed.", kind="config", provider=provider_id)

    extra = _parse_extra(row["extra_json"] if row else "{}")
    sheet_dir = tempfile.mkdtemp(prefix="ce-ai-")
    try:
        if os.name != "nt":
            os.chmod(sheet_dir, 0o700)
        sheet_path = os.path.join(sheet_dir, "sheet.jpg")
        with open(sheet_path, "wb") as fh:
            fh.write(image_bytes)

        schema_str = json.dumps(schema or {})
        # A CLI is an agent: left alone it may run a script to "inspect" the
        # picture, which is blocked here, and then stops with no answer
        # (Claude Haiku did, 2026-12-16). Every CLI gets the same rule.
        prompt = f"{CLI_RULE}\n\n{prompt}"
        file_prompt = prompt if "sheet.jpg" in prompt else f"The picture is sheet.jpg in the current folder.\n\n{prompt}"

        if provider_id == "cli_claude":
            cmd = [
                bin_path,
                "-p",
                "--model",
                model,
                "--output-format",
                "json",
                "--json-schema",
                schema_str,
                # Read is the only tool it has, not just the only one allowed.
                "--tools",
                "Read",
                "--allowedTools",
                "Read",
                "--disable-slash-commands",
                "--strict-mcp-config",
                "--",
                file_prompt,
            ]
        elif provider_id == "cli_codex":
            schema_file = os.path.join(sheet_dir, "schema.json")
            with open(schema_file, "w", encoding="utf-8") as fh:
                # Codex sends the schema in OpenAI's strict mode, which refuses
                # one without additionalProperties: false (HTTP 400, every call).
                fh.write(json.dumps(_strict_schema(schema or {})))
            cmd = [
                bin_path,
                "exec",
                "-i",
                sheet_path,
                "--output-schema",
                schema_file,
                "--ephemeral",
                "--skip-git-repo-check",
                "-s",
                "read-only",
            ]
            if model and model != "codex_default":
                cmd.extend(["-m", model])
            cmd.append(prompt)
        elif provider_id == "cli_agy":
            cmd = [
                bin_path,
                "--model",
                model,
                "--output-format",
                "json",
                "--json-schema",
                schema_str,
                "--disable-slash-commands",
                "--add-dir",
                sheet_dir,
                "-p",
                file_prompt,
            ]
        elif provider_id == "cli_opencode":
            extra_args = str(extra.get("extra_args") or "").strip()
            try:
                split_extra = shlex.split(extra_args) if extra_args else []
            except ValueError as exc:
                raise AIError(
                    f"OpenCode extra arguments are invalid: {exc}",
                    kind="config",
                    provider=provider_id,
                ) from exc
            prefix = str(extra.get("prompt_prefix") or "").strip()
            full_prompt = f"{prefix}\n\n{prompt}" if prefix else prompt
            if schema:
                full_prompt += f"\n\nRespond with raw JSON only matching schema: {schema_str}"
            model_args = ["--model", model] if model and model != "opencode_default" else []
            cmd = [
                bin_path,
                "run",
                *split_extra,
                *model_args,
                "--file",
                sheet_path,
                "--format",
                "json",
                full_prompt,
            ]
        else:
            raise AIError(f"Unsupported CLI provider: {provider_id}", kind="config", provider=provider_id)

        rc, out, err = _run_cli(cmd, cwd=sheet_dir, env=env, timeout=timeout, provider_id=provider_id)
        if rc != 0:
            raise _classify_cli_failure(provider_id, out, err, rc)
        return _parse_cli_output(provider_id, out, image_bytes, prompt)
    finally:
        shutil.rmtree(sheet_dir, ignore_errors=True)


def _resolve_for_call(provider_id: str, chosen_model: str, role: str) -> str:
    choice = (chosen_model or "").strip()
    if provider_id == "cli_opencode":
        if choice in ("", aimodels.AUTO_FAST, aimodels.AUTO_BALANCED, "opencode_default"):
            return "opencode_default"
        return choice

    row = _get_row(provider_id)
    cached = db.unjs(row["models_json"] if row else "[]", default=[])
    models = cached if isinstance(cached, list) else []

    if not models:
        models = refresh_models(provider_id)

    resolved, note = aimodels.resolve_model(choice, models, role=role)
    if resolved is None:
        models = refresh_models(provider_id)
        resolved, note = aimodels.resolve_model(choice, models, role=role)
    if resolved is None:
        raise AIError(
            note or f"No usable model is available on {_label(provider_id)}.",
            kind="config",
            provider=provider_id,
        )
    return resolved


# One reply in prose is a model's slip, not a broken service: ask again once.
BAD_REPLY_TRIES = 2


def _execute_vision_with_retry(*args, **kwargs) -> tuple[dict[str, Any], int, int]:
    for attempt in range(BAD_REPLY_TRIES):
        try:
            return _execute_vision_once(*args, **kwargs)
        except BadReplyError:
            if attempt + 1 >= BAD_REPLY_TRIES:
                raise
    raise AssertionError("unreachable")


def _execute_vision_once(
    provider_id: str,
    chosen_model: str,
    image_bytes: bytes,
    prompt: str,
    schema: dict[str, Any],
    *,
    role: str,
    timeout: float,
) -> tuple[dict[str, Any], int, int]:
    row = _get_row(provider_id)
    resolved = _resolve_for_call(provider_id, chosen_model, role)
    runner = _call_cli_vision if provider_id in CLI_PROVIDERS else _call_http_vision

    try:
        return runner(provider_id, row, resolved, image_bytes, prompt, schema, timeout)
    except _ModelNotFoundError as exc:
        if provider_id == "cli_opencode" and resolved == "opencode_default":
            raise AIError(
                f"{_label(provider_id)} model error: {exc}",
                kind="config",
                provider=provider_id,
            ) from exc
        models = refresh_models(provider_id)
        retry_model, note = aimodels.resolve_model(chosen_model, models, role=role)
        if retry_model is None or retry_model == resolved:
            raise AIError(
                note or f"Model '{resolved}' is unavailable on {_label(provider_id)}.",
                kind="config",
                provider=provider_id,
            ) from exc
        try:
            return runner(provider_id, _get_row(provider_id), retry_model, image_bytes, prompt, schema, timeout)
        except _ModelNotFoundError as exc2:
            raise AIError(
                f"Model '{retry_model}' is unavailable on {_label(provider_id)}: {exc2}",
                kind="config",
                provider=provider_id,
            ) from exc2


def analyze_vision(
    provider_id: str,
    chosen_model: str,
    image_bytes: bytes,
    prompt: str,
    schema: dict[str, Any],
    *,
    role: str = "fast",
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Run a vision analysis call with budget enforcement, model retry, and circuit breaker."""
    _require_provider(provider_id)
    row = _get_row(provider_id)
    if provider_id == "openai_compat":
        if not row or not row["base_url"].strip():
            raise AIError(f"{_label(provider_id)} base URL is not set.", kind="config", provider=provider_id)
    elif provider_id not in CLI_PROVIDERS:
        if not row or not row["api_key"].strip():
            raise AIError(f"{_label(provider_id)} API key is not set.", kind="config", provider=provider_id)
    else:
        if not _find_cli_binary(provider_id, row["cli_path"] if row else ""):
            raise AIError(f"{_label(provider_id)} is not installed.", kind="config", provider=provider_id)

    paused = is_paused(provider_id)
    if paused:
        raise AIError(
            f"{_label(provider_id)} is paused ({paused}).",
            kind=paused,
            provider=provider_id,
        )

    check_budget(provider_id)

    try:
        result, tokens_in, tokens_out = _execute_vision_with_retry(
            provider_id,
            chosen_model,
            image_bytes,
            prompt,
            schema,
            role=role,
            timeout=timeout,
        )
    except BadReplyError:
        # The service answered, so it stays on; the caller skips this step.
        raise
    except AIError as exc:
        _record_failure(provider_id, exc)
        raise

    _record_usage(provider_id, tokens_in, tokens_out)
    _record_success(provider_id)
    return result


def test_provider(provider_id: str) -> dict[str, Any]:
    """Verify auth, refresh models, run a 1x1 JPEG vision probe, and clear paused state on pass."""
    _require_provider(provider_id)
    auth = check_auth(provider_id)
    auth_state = auth["auth_state"]
    if auth_state in ("missing", "expired", "update_needed", "error"):
        kind = {
            "missing": "config",
            "expired": "auth_expired",
            "update_needed": "update_needed",
            "error": "network",
        }[auth_state]
        err = AIError(auth["detail"], kind=kind, provider=provider_id)
        if kind != "config":
            _record_failure(provider_id, err)
        raise err

    try:
        models = refresh_models(provider_id)
    except AIError as exc:
        _record_failure(provider_id, exc)
        raise

    if provider_id == "cli_opencode":
        probe_model = "opencode_default"
    else:
        probe_model = aimodels.pick_default(models, role="fast")
        if probe_model is None:
            non_flagship = [m for m in models if m.get("tier") != "flagship"]
            if non_flagship:
                probe_model = non_flagship[0]["id"]
        if probe_model is None:
            err = AIError(
                f"No usable non-flagship model found on {_label(provider_id)}.",
                kind="config",
                provider=provider_id,
            )
            _record_failure(provider_id, err)
            raise err

    probe_schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    try:
        _, tokens_in, tokens_out = _execute_vision_with_retry(
            provider_id,
            probe_model,
            _probe_jpeg_bytes(),
            'Reply with JSON only: {"ok": true}',
            probe_schema,
            role="fast",
            timeout=30.0,
        )
    except AIError as exc:
        _record_failure(provider_id, exc)
        raise

    _record_usage(provider_id, tokens_in, tokens_out)
    final_auth = "expiring" if auth_state == "expiring" else "ready"
    _record_success(provider_id, auth_state=final_auth)
    return {
        "ok": True,
        "provider_id": provider_id,
        "auth_state": final_auth,
        "expires_at": auth.get("expires_at"),
        "cli_version": auth.get("cli_version", ""),
        "model": probe_model,
        "models_count": len(models),
    }
