"""Dynamic AI model catalog parsing and non-flagship tier resolution.

Parses model catalogs returned by HTTP APIs (Anthropic, OpenAI, Gemini,
OpenAI-compatible / Ollama) and local CLIs (claude, codex, agy), filters out
non-vision/non-chat entries, classifies models by cost/capability tier using
token rules instead of hardcoded model lists, and resolves `auto:fast`,
`auto:balanced`, or retired pinned models without ever escalating to flagship.
"""

import json
import re
from typing import Any

AUTO_BALANCED = "auto:balanced"
AUTO_FAST = "auto:fast"

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_DATE_COMPACT_RE = re.compile(r"(?<!\d)(?:19|20)\d{6}(?!\d)")
_DATE_DASHED_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}-\d{2}-\d{2}(?!\d)")
_PREVIEW_DATE_RE = re.compile(r"(?:preview|exp)(?:-\d{2}-\d{2})?", re.IGNORECASE)
_PARAM_SIZE_RE = re.compile(r"(?<![a-z0-9])\d+b(?![a-z0-9])", re.IGNORECASE)
_CLI_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$")

_EXCLUDED_TOKENS = frozenset(
    {
        "orchestrator",
        "embedding",
        "embeddings",
        "embed",
        "tts",
        "whisper",
        "stt",
        "transcribe",
        "imagen",
        "dalle",
        "moderation",
        "realtime",
        "veo",
        "sora",
        "lyria",
        "aqa",
    }
)
_EXCLUDED_ID_TOKENS = frozenset({"audio"})
_EXCLUDED_PHRASES = (
    "dall-e",
    "gpt-image",
    "flash-image",
    "image-gen",
    "image-generation",
    "text-embedding",
    "native-audio",
)

_FLAGSHIP_TOKENS = frozenset(
    {"fable", "opus", "neon", "astra", "ultra", "max", "xhigh", "o1", "o3"}
)
_EFFORT_ORDER = ("xhigh", "medium", "low", "high", "minimal")
_EFFORT_RANK = {"medium": 3, None: 3, "low": 2, "minimal": 1, "high": 0}
_KNOWN_SINGLE_TOKEN_ALIASES = frozenset(
    {"haiku", "sonnet", "opus", "o1", "o3", "flash", "carbon", "hydrogen", "mini"}
)


def _s(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _strip_prefix(model_id: str) -> str:
    if model_id.lower().startswith("models/"):
        return model_id[7:].strip()
    return model_id


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _is_gpt_balanced(id_lower: str, id_tokens: set[str]) -> bool:
    if "gpt" not in id_tokens:
        return False
    return bool(re.search(r"\bgpt-(?:4o|4\.\d+|4-turbo|[5-9](?:\b|[._-]))", id_lower))


def classify_tier(model_id: str, label: str = "") -> str:
    """Classify a model as flagship, balanced, fast, unknown, or excluded."""
    mid = _strip_prefix(_s(model_id))
    lbl = _s(label)
    if not mid and not lbl:
        return "unknown"

    id_lower = mid.lower()
    combined_lower = f"{mid} {lbl}".lower()
    id_tokens = set(_tokens(mid))
    all_tokens = set(_tokens(combined_lower))

    if (
        (all_tokens & _EXCLUDED_TOKENS)
        or (id_tokens & _EXCLUDED_ID_TOKENS)
        or any(phrase in combined_lower for phrase in _EXCLUDED_PHRASES)
    ):
        return "excluded"

    if all_tokens & _FLAGSHIP_TOKENS:
        return "flagship"
    if "pro" in all_tokens and "flash" not in all_tokens:
        return "flagship"

    if "flash" in all_tokens and "lite" in all_tokens:
        return "fast"
    if all_tokens & {"hydrogen", "haiku", "nano", "mini", "micro", "luna", "spark"}:
        return "fast"
    if "lite" in id_tokens:
        return "fast"

    if all_tokens & {"sonnet", "carbon", "flash", "sol", "terra"}:
        return "balanced"
    if re.search(r"\bqwen[a-z0-9._:-]*vl", combined_lower) or (
        "qwen" in id_lower and "vl" in id_lower
    ):
        return "balanced"
    if _is_gpt_balanced(id_lower, id_tokens):
        return "balanced"

    # Check bare effort "low" only after balanced families so sonnet-low stays balanced.
    if "low" in all_tokens:
        return "fast"

    return "unknown"


def _extract_date(model_id: str) -> int:
    dashed = _DATE_DASHED_RE.findall(model_id)
    if dashed:
        return int(dashed[-1].replace("-", ""))
    compact = _DATE_COMPACT_RE.findall(model_id)
    if compact:
        return int(compact[-1])
    return 0


def _extract_version(model_id: str) -> tuple[int, ...]:
    cleaned = _strip_prefix(model_id)
    cleaned = _DATE_DASHED_RE.sub(" ", cleaned)
    cleaned = _DATE_COMPACT_RE.sub(" ", cleaned)
    cleaned = _PREVIEW_DATE_RE.sub(" ", cleaned)
    cleaned = _PARAM_SIZE_RE.sub(" ", cleaned)
    nums = re.findall(r"\d+", cleaned)
    return tuple(int(n) for n in nums[:4])


def _extract_effort(model_id: str, label: str = "") -> str | None:
    toks = set(_tokens(f"{model_id} {label}"))
    for effort in _EFFORT_ORDER:
        if effort in toks:
            return effort
    return None


def _extract_family(model_id: str, label: str = "") -> str:
    mid = _strip_prefix(model_id).lower()
    combined = f"{mid} {label}".lower()
    toks = set(_tokens(combined))

    if re.search(r"\bqwen[a-z0-9._:-]*vl", combined) or ("qwen" in mid and "vl" in mid):
        return "qwen-vl"
    if "flash" in toks and "lite" in toks:
        return "flash-lite"
    for family in (
        "flash",
        "sonnet",
        "haiku",
        "opus",
        "fable",
        "carbon",
        "hydrogen",
        "neon",
        "astra",
        "sol",
        "terra",
        "luna",
        "spark",
    ):
        if family in toks:
            return family
    if "gpt" in toks:
        if "mini" in toks:
            return "gpt-mini"
        if "nano" in toks:
            return "gpt-nano"
        if "pro" in toks:
            return "gpt-pro"
        return "gpt"
    if "o4" in toks and "mini" in toks:
        return "o4-mini"
    if "o3" in toks:
        return "o3"
    if "o1" in toks:
        return "o1"
    if "gemini" in toks and "pro" in toks:
        return "gemini-pro"
    if "gemini" in toks and "ultra" in toks:
        return "gemini-ultra"
    return "unknown"


def _make_entry(model_id: str, label: str = "") -> dict[str, Any]:
    mid = _strip_prefix(_s(model_id))
    lbl = _s(label) or mid
    if lbl.lower().startswith("models/"):
        lbl = _strip_prefix(lbl)
    return {
        "id": mid,
        "label": lbl,
        "tier": classify_tier(mid, lbl),
        "family": _extract_family(mid, lbl),
        "version": _extract_version(mid),
        "effort": _extract_effort(mid, lbl),
    }


def _dedupe_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for entry in entries:
        mid = entry["id"]
        if mid in seen:
            continue
        seen.add(mid)
        out.append(entry)
    return out


def parse_api_models(provider: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse HTTP API model discovery payloads into normalized model entries."""
    if not isinstance(payload, dict):
        return []

    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        raw_items = payload.get("models")
    if not isinstance(raw_items, list):
        return []

    prov = _s(provider).lower()
    entries: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        # OpenRouter lists hundreds of models; keep the ones that read images.
        arch = item.get("architecture")
        if prov == "openrouter" and isinstance(arch, dict):
            mods = arch.get("input_modalities")
            if isinstance(mods, list) and "image" not in mods:
                continue
            outs = arch.get("output_modalities")
            if isinstance(outs, list) and outs != ["text"]:
                continue                 # makes pictures or sound, not an answer
        if prov == "openrouter" and ":batch" in _s(item.get("id")):
            continue                     # answers hours later
        methods = item.get("supportedGenerationMethods")
        if prov == "gemini" and isinstance(methods, list) and methods:
            if "generateContent" not in methods:
                continue

        raw_id = _s(item.get("id") or item.get("name") or item.get("model"))
        mid = _strip_prefix(raw_id)
        if not mid:
            continue

        label = _s(
            item.get("display_name")
            or item.get("displayName")
            or item.get("label")
            or item.get("name")
            or mid
        )
        entry = _make_entry(mid, label)
        if entry["tier"] == "excluded":
            continue
        entries.append(entry)

    return _dedupe_entries(entries)


def parse_cli_models(provider: str, stdout: str) -> list[dict[str, Any]]:
    """Parse CLI model output (TSV, whitespace columns, or JSON) safely."""
    text = _s(stdout)
    if not text:
        return []

    text = _ANSI_RE.sub("", text).replace("\r", "")
    stripped = text.strip()
    if not stripped:
        return []

    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return parse_api_models(provider, parsed)
            if isinstance(parsed, list):
                items = [{"id": x} if isinstance(x, str) else x for x in parsed]
                return parse_api_models(provider, {"data": items})
        except Exception:
            pass

    entries: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "-", "=", "*", "|")):
            continue

        label = ""
        if "\t" in line:
            parts = [p.strip() for p in line.split("\t") if p.strip()]
            mid = parts[0]
            label = parts[1] if len(parts) > 1 else ""
        elif re.search(r"\s{2,}", line):
            parts = re.split(r"\s{2,}", line, maxsplit=1)
            mid = parts[0].strip()
            label = parts[1].strip() if len(parts) > 1 else ""
        else:
            if " " in line:
                continue
            mid = line
            if (
                not any(ch in mid for ch in ("-", ":", "/"))
                and mid.lower() not in _KNOWN_SINGLE_TOKEN_ALIASES
            ):
                continue

        mid = _strip_prefix(mid)
        if not mid or mid.lower() in {"id", "model", "name", "models"}:
            continue
        if mid.endswith(("...", ":")) or not _CLI_ID_RE.match(mid):
            continue

        entry = _make_entry(mid, label)
        if entry["tier"] == "excluded":
            continue
        entries.append(entry)

    return _dedupe_entries(entries)


def default_cli_models(provider: str) -> list[dict[str, Any]]:
    """Return safe fallback alias entries when live CLI catalog fetch is unavailable."""
    prov = _s(provider).lower()
    if prov == "cli_claude":
        return [
            _make_entry("haiku", "Claude Haiku (Fast)"),
            _make_entry("sonnet", "Claude Sonnet"),
            _make_entry("opus", "Claude Opus"),
        ]
    if prov == "cli_codex":
        return [
            _make_entry("gpt-5-mini", "GPT-5 Mini"),
            _make_entry("gpt-4o-mini", "GPT-4o Mini"),
            _make_entry("gpt-5", "GPT-5"),
        ]
    return []


def _normalize_models(models: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not isinstance(models, list):
        return []
    out: list[dict[str, Any]] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        mid = _s(item.get("id") or item.get("name"))
        if not mid:
            continue
        lbl = _s(item.get("label") or item.get("display_name") or item.get("displayName") or mid)
        entry = _make_entry(mid, lbl)
        if entry["tier"] != "excluded":
            out.append(entry)
    return _dedupe_entries(out)


def _rank_key(entry: dict[str, Any]) -> tuple[Any, ...]:
    mid = entry["id"]
    mid_lower = mid.lower()
    ver = tuple(entry.get("version") or ())
    effort_score = _EFFORT_RANK.get(entry.get("effort"), 0)
    stable_score = 0 if any(w in mid_lower for w in ("preview", "exp", "alpha", "beta")) else 1

    toks = set(_tokens(mid_lower))
    if toks & {"mini", "haiku", "hydrogen"}:
        subtier = 2
    elif "lite" in toks:
        subtier = 1
    else:
        subtier = 0

    date_val = _extract_date(mid)
    undated = 1 if date_val == 0 else 0
    return (ver, effort_score, stable_score, subtier, undated, date_val, mid)


def pick_default(models: list[dict[str, Any]], role: str = "balanced") -> str | None:
    """Pick the newest safe non-flagship model for the requested role."""
    norm = _normalize_models(models)
    safe = [m for m in norm if m["tier"] in ("balanced", "fast")]
    if not safe:
        return None

    target = "fast" if _s(role).lower() == "fast" else "balanced"
    fallback = "balanced" if target == "fast" else "fast"
    candidates = [m for m in safe if m["tier"] == target]
    if not candidates:
        candidates = [m for m in safe if m["tier"] == fallback]
    if not candidates:
        return None

    return max(candidates, key=_rank_key)["id"]


def resolve_model(
    chosen: str, models: list[dict[str, Any]], role: str = "balanced"
) -> tuple[str | None, str | None]:
    """Resolve auto presets, exact pins, or safe same-family same-tier successors."""
    norm = _normalize_models(models)
    choice = _strip_prefix(_s(chosen))

    if not choice or choice in (AUTO_BALANCED, AUTO_FAST):
        target_role = "fast" if (choice == AUTO_FAST or (not choice and _s(role).lower() == "fast")) else "balanced"
        picked = pick_default(norm, role=target_role)
        if picked is None:
            return (None, "No safe non-flagship model available.")
        return (picked, None)

    for entry in norm:
        if entry["id"] == choice or entry["id"].lower() == choice.lower():
            return (entry["id"], None)

    chosen_tier = classify_tier(choice)
    chosen_family = _extract_family(choice)
    if chosen_tier not in ("balanced", "fast") or chosen_family in ("", "unknown"):
        return (None, f"Model '{choice}' is unavailable and cannot be auto-upgraded.")

    chosen_ver = _extract_version(choice)
    chosen_effort = _extract_effort(choice)
    candidates = [
        m
        for m in norm
        if m["tier"] == chosen_tier
        and m["family"] == chosen_family
        and tuple(m["version"]) >= chosen_ver
    ]
    if chosen_effort is not None:
        effort_matches = [m for m in candidates if m["effort"] == chosen_effort]
        if effort_matches:
            candidates = effort_matches

    if not candidates:
        return (None, f"Model '{choice}' is unavailable and no same-tier successor exists.")

    best = max(candidates, key=_rank_key)
    return (best["id"], f"Model '{choice}' is unavailable; using '{best['id']}'.")


def group_for_picker(models: list[dict[str, Any]]) -> dict[str, Any]:
    """Group catalog models by tier and resolve live auto:balanced / auto:fast picks."""
    norm = _normalize_models(models)
    balanced = sorted(
        [m for m in norm if m["tier"] == "balanced"],
        key=_rank_key,
        reverse=True,
    )
    fast = sorted(
        [m for m in norm if m["tier"] == "fast"],
        key=_rank_key,
        reverse=True,
    )
    flagship = sorted(
        [m for m in norm if m["tier"] == "flagship"],
        key=_rank_key,
        reverse=True,
    )
    other = sorted(
        [m for m in norm if m["tier"] == "unknown"],
        key=_rank_key,
        reverse=True,
    )
    return {
        "auto_balanced": pick_default(norm, role="balanced"),
        "auto_fast": pick_default(norm, role="fast"),
        "balanced": balanced,
        "fast": fast,
        "flagship": flagship,
        "other": other,
    }
