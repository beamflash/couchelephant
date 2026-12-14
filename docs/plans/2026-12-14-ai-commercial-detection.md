# Server-Side AI Commercial Detection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an opt-in, server-only AI commercial detection system backed by a reusable `AI services` Settings layer (HTTP APIs + power-user CLI web terminal), dynamic non-flagship model selection, per-service token caps, graceful `comskip` fallback, and strictly once-per-issue alerts, while fixing baseline `comskip` break-duplication bugs for all installs.

**Architecture:** Fix overlapping/split breaks directly in `app/adskip.py`. Build a feature-agnostic AI services core (`app/aimodels.py`, `app/aiservices.py`) storing multi-provider credentials, cached model catalogs, daily token counters, and per-provider circuit breakers in SQLite (`ai_providers`, `ai_usage_daily`). Layer a two-pass contact-sheet vision worker (`app/advision.py`) over `comskip` (never delaying handover or wiping `comskip` breaks on failure), expose a dedicated `AI services` Settings section plus admin-only `xterm.js` web terminal (`app/routes/aiterm.py`, `app/routes/ai.py`), and enforce zero-flood once-only alerts in `app/health.py` and `app/notify.py`.

**Tech Stack:** Python 3.12, FastAPI, Uvicorn/WebSockets, SQLite, httpx, Pillow, bundled `ffmpeg`, vendored `xterm.js` + `@xterm/addon-fit` (MIT), pytest + Playwright.

**Spec:** [docs/specs/2026-12-14-ai-commercial-detection.md](../specs/2026-12-14-ai-commercial-detection.md)

## Global Constraints

- **Server-only:** Zero changes under `clients/apple/`; `GET /api/tv/recordings/{id}/breaks` response schema stays identical.
- **Off by default:** `adskip_ai_enabled = "0"`, `adskip_ai_live = "0"`, `daily_tokens_in_limit = 0` (unlimited), `daily_tokens_out_limit = 0` (unlimited).
- **No Plex assumptions:** Public UI, settings, notices, and help copy must pass `tests/test_plex_words.py` (Plex is optional, never required).
- **No new Python dependencies:** Use existing `fastapi`, `uvicorn[standard]`, `httpx`, `Pillow`, stdlib `pty`/`fcntl`/`termios`.
- **No pre-bundled external CLIs:** Never bake `claude`, `codex`, or `agy` binaries into `Dockerfile` or installers; Docker only adds minimal prerequisites (`curl`, `bash`, `ca-certificates`, `nodejs`, `npm`) and persistent `/data/ai`.
- **Graceful fallback and zero-crash isolation always:** Every AI entry point (`advision.tick()`, worker thread, `aiservices`, `aimodels`, `aiterm`, and `routes/ai.py`) catches and isolates all unexpected exceptions, malformed CLI/API outputs, corrupt JSON, missing binaries, and broken PTYs. Nothing in the AI stack may ever crash the server process, kill `sync_loop()`/`adskip.tick()`, corrupt `ad_breaks`, or disrupt recording, handover, or playback.
- **Strictly once-per-issue notifications:** AI fault notices fire once on open, never send `remind_hours` repeats, and clear silently on recovery.
- **No flagship auto-defaults:** `fable`, `opus`, `neon`, `ultra`, `max`, `xhigh`, `orchestrator`, `pro` (non-flash), `o1`, `o3` are never auto-selected; pinned-model renames only upgrade within the same non-flagship family and tier.
- **Secret & terminal security:** Admin-only web routes (never exposed via `/api/tv/settings` or away-from-home remote access), disabled in demo mode (`403`), `reportscrub.py` scrubs all AI secrets and base URLs.

## Review Focus

1. **WebSocket bypasses HTTP middleware (`@app.middleware("http")`):** FastAPI HTTP middlewares (`_away_gate`, `demo.lock`, sign-in gate) do not intercept WebSocket upgrades. `app/routes/aiterm.py` must explicitly enforce demo lock, home-only away gate, admin session auth, and same-origin `Origin` check before `websocket.accept()` (pinned in Task 7).
2. **Provider model rename/deprecation during scheduled runs:** A user pins `claude-sonnet-4-5`, then Anthropic retires it months later. `aimodels.resolve_model()` must refresh once, upgrade only within the same non-flagship family/tier (`claude-sonnet-5-5`), and never escalate to `opus`/`fable` (pinned in Task 3 and Task 4).
3. **Concurrent `handover.py` deleting `broadcast.ts` mid-`ffmpeg` frame extract:** Handover must not wait for queued/paused AI jobs, yet must not delete `broadcast.ts` during the few seconds `advision` is actively reading it; `advision.busy(rec_id)` gates deletion cleanly, and after move `advision` reads `library_path`/`plex_path` (pinned in Task 6).
4. **Alert storm across 20 failed recordings or multi-day outages:** Repeated failures, restarts, or `remind_hours` ticks must never send a second notification until a genuine recovery or config change clears the notice (pinned in Task 5).
5. **CLI hangs or malformed/hallucinated vision output (>55% ads or non-JSON):** Subprocesses must enforce hard timeouts and process-group kill (`os.killpg` / `terminate`+`kill`), and invalid or >55%-ad outputs must be discarded without touching existing `comskip` breaks (pinned in Task 4 and Task 6).

---

## File Structure

- Modify: `app/adskip.py` (interval merger, `_store_live` overlap fix, wake `advision.tick()`)
- Modify: `app/db.py` (`ai_providers`, `ai_usage_daily`, `recordings.ads_ai_*`, `ad_breaks.source`, `DEFAULTS`, `'skipped'` backfill migration)
- Modify: `app/reportscrub.py` (allowlist non-secret AI settings; scrub `ai_providers.api_key` and `base_url`)
- Create: `app/aimodels.py` (catalog parsers, flagship-blocking tier classifier, numeric version ranker, `auto:balanced`/`auto:fast` & safe same-tier successor resolver)
- Create: `app/aiservices.py` (provider CRUD, persistent `/data/ai` env builder, HTTP + CLI vision runners, auth/expiry checks, daily token budgets, per-provider circuit breaker)
- Modify: `app/health.py` (`AI_ADSKIP_*` prefix constants, notice helpers, `AI_ADSKIP_PREFIXES` ownership)
- Modify: `app/notify.py` (`ONCE_ONLY_FAULT_PREFIXES`, prefix matching, skip reminders, silent clear, `add_ai_adskip_events()`)
- Create: `app/advision.py` (background worker, `ffmpeg`+Pillow contact-sheet builder, Pass 1 coarse sweep + cross-sheet stitch, Pass 2 2-second edge snap + expand loop, live-chunk scanner, sanity guardrails, `busy(rec_id)`, backfill helpers)
- Modify: `app/handover.py`, `app/library.py`, `app/plexrec/switch.py` (`advision.busy(rec_id)` guard, reset `ads_ai_state` on Plex switch)
- Create: `app/routes/aiterm.py` (admin-only WebSocket PTY in `/data/ai`, preset helpers, 1-session lock, 10-min idle timeout)
- Create: `app/routes/ai.py` (admin web routes for `AI services`, `AI commercial detection`, backfill, and `POST /api/recordings/{rec_id}/redetect-ads`)
- Modify: `app/web.py` (register `ai` and `aiterm` routers, add AI paths to `_OUT_NEVER`, call `notify.add_ai_adskip_events()`, call `advision.shutdown()` and `aiterm.shutdown()`)
- Modify: `app/templates/_settings.html`, `app/routes/settings.py`, `app/static/js/app.js` (new top-level `AI services` tab, `Recording > AI commercial detection` controls, recording panel `Re-detect ads` button)
- Create: `app/static/js/ai.js`, `app/static/js/vendor/xterm.min.js`, `app/static/js/vendor/xterm-addon-fit.min.js`, `app/static/css/xterm.css`
- Modify: `Dockerfile`, `docker-entrypoint.sh`, `THIRD_PARTY.md`, `CHANGELOG.md`

---

### Task 1: Baseline `adskip.py` Merge and `_store_live` Overlap Fix

**Files:**
- Modify: `app/adskip.py:173-210,276-291`
- Test: `tests/test_adskip.py`

**Interfaces:**
- Consumes: `db.query`, `db.tx`
- Produces:
  - `adskip.MERGE_GAP_SECONDS: float = 20.0`
  - `adskip.merge_breaks(breaks: list[tuple[float, float]], min_gap_s: float = MERGE_GAP_SECONDS) -> list[tuple[float, float]]`
  - `adskip._store(rec_id: int, breaks, final: bool, source: str = "comskip") -> None`

- [ ] **Step 1: Write failing tests in `tests/test_adskip.py`**

```python
def test_merge_breaks_combines_overlaps_and_short_gaps_but_keeps_real_segments():
    raw = [(100.0, 200.0), (195.0, 210.0), (226.4, 340.0), (438.7, 560.0), (50.0, 50.0)]
    assert adskip.merge_breaks(raw, min_gap_s=20.0) == [(100.0, 340.0), (438.7, 560.0)]


def test_store_live_does_not_create_back_to_back_duplicates_when_edge_shifts(tuner):
    rec = _record()
    adskip._store_live(rec["id"], [(100.0, 210.0), (900.0, 1020.0)], edge=1100)
    # Comskip shifts the first break slightly and splits a mid-break promo (16s gap).
    adskip._store_live(rec["id"], [(100.5, 160.0), (176.0, 212.0)], edge=250)
    rows = db.query("SELECT start_s, end_s FROM ad_breaks WHERE recording_id = ? ORDER BY start_s",
                    (rec["id"],))
    assert [(r["start_s"], r["end_s"]) for r in rows] == [(100.5, 212.0), (900.0, 1020.0)]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_adskip.py -k "merge_breaks or back_to_back" -v`
Expected: FAIL (`AttributeError: module 'app.adskip' has no attribute 'merge_breaks'`).

- [ ] **Step 3: Implement `merge_breaks`, fix `_store_live`, and normalize final scans in `app/adskip.py`**

1. Add `MERGE_GAP_SECONDS = 20.0` and `merge_breaks(breaks, min_gap_s=MERGE_GAP_SECONDS)` sorting by `(start, end)`, dropping `end <= start`, and merging when `next_start <= cur_end + min_gap_s` (rounded to 2 decimals).
2. Update `_store_live(rec_id, breaks, edge)` to keep prior rows where `start_s > edge` (instead of `end_s > edge`), then pass `merge_breaks(list(breaks) + kept)` into `_store(...)`.
3. Pass `merge_breaks(scan.breaks())` into `_store(rec_id, ..., final=True)` when a final scan finishes.

- [ ] **Step 4: Run `tests/test_adskip.py` and verify all pass**

Run: `pytest tests/test_adskip.py -v`
Expected: PASS (all existing + 2 new tests).

- [ ] **Step 5: Commit**

```bash
git add app/adskip.py tests/test_adskip.py
git commit -m "Fix live ad break overlap duplicates and merge short mid-break splits"
```

---

### Task 2: Database Schema, Settings Defaults, and Report Scrubbing

**Files:**
- Modify: `app/db.py` (tables `ai_providers`, `ai_usage_daily`; column migrations on `recordings` and `ad_breaks`; `DEFAULTS`; one-time `'skipped'` migration for pre-existing finished recordings)
- Modify: `app/reportscrub.py` (`SETTINGS_ALLOW`, `NEVER_SENT_PLAIN`, plus `ai_providers` secrets/hosts helper)
- Create: `tests/test_db_ai.py`
- Modify: `tests/test_reportscrub.py`

**Interfaces:**
- Consumes: `db.init()`, `db.tx()`, `db.query()`, `db.get_setting()`, `db.set_setting()`
- Produces:
  - Tables: `ai_providers` (`id`, `api_key`, `base_url`, `cli_path`, `daily_tokens_in_limit DEFAULT 0`, `daily_tokens_out_limit DEFAULT 0`, `models_json DEFAULT '[]'`, `models_fetched_at`, `auth_state`, `auth_checked_at`, `auth_expires_at`, `paused_reason`, `paused_until`, `consecutive_fails DEFAULT 0`, `updated_at`), `ai_usage_daily` (`provider_id`, `day`, `tokens_in`, `tokens_out`, `calls`)
  - Columns: `recordings.ads_ai_state`, `recordings.ads_ai_tried_at`, `recordings.ads_ai_error`; `ad_breaks.source DEFAULT 'comskip'`
  - Defaults in `db.DEFAULTS`: `adskip_ai_enabled="0"`, `adskip_ai_onboarded="0"`, `adskip_ai_recorded_provider=""`, `adskip_ai_recorded_model="auto:balanced"`, `adskip_ai_live="0"`, `adskip_ai_live_provider="same"`, `adskip_ai_live_model="auto:fast"`, `adskip_ai_auto_backfill_failed="1"`
  - `reportscrub.ai_provider_secrets() -> tuple[list[str], list[str]]` (returns `(secret_values, host_urls)` from `ai_providers`)

- [ ] **Step 1: Write failing tests in `tests/test_db_ai.py` and `tests/test_reportscrub.py`**

```python
def test_ai_tables_defaults_and_preexisting_recordings_marked_skipped(tmp_path, monkeypatch):
    # Pre-seed an older finished recording before running the new migration logic,
    # then verify db.init() marks it ads_ai_state='skipped', while newly inserted
    # recordings keep NULL, and defaults are off with 0/unlimited token caps.
    ...
    assert db.get_setting("adskip_ai_enabled") == "0"
    assert db.get_setting("adskip_ai_live") == "0"
    assert db.get_setting("adskip_ai_recorded_model") == "auto:balanced"
    assert db.get_setting("adskip_ai_live_model") == "auto:fast"
    assert db.get_setting("adskip_ai_auto_backfill_failed") == "1"
```

And in `tests/test_reportscrub.py`: assert that an `ai_providers` row with `api_key="sk-ant-supersecret999"` and `base_url="http://192.168.1.50:11434/v1"` is scrubbed from report payloads and logs, and that every new `db.DEFAULTS` key is accounted for in `reportscrub.py` (matching existing exhaustiveness tests!).

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_db_ai.py tests/test_reportscrub.py -v`
Expected: FAIL (missing tables, columns, defaults, or unaccounted settings keys).

- [ ] **Step 3: Implement schema, migration, defaults, and scrubber wiring**

1. Add `CREATE TABLE IF NOT EXISTS ai_providers (...)` and `ai_usage_daily (...)` in `app/db.py`.
2. Add `recordings` columns (`ads_ai_state TEXT`, `ads_ai_tried_at INTEGER`, `ads_ai_error TEXT`) and `ad_breaks` column (`source TEXT DEFAULT 'comskip'`) to both table definitions and the `ALTER TABLE` migration list.
3. Add a one-time idempotent migration guard (via `settings` flag or checking `ads_ai_state IS NULL` when the column is first added) that sets `ads_ai_state = 'skipped'` on already-existing finished/moving/in_plex recordings so upgrading never triggers a surprise backfill.
4. Add the 8 new keys to `db.DEFAULTS`.
5. Update `app/reportscrub.py` (`SETTINGS_ALLOW`, `NEVER_SENT_PLAIN`) and wire `ai_providers` `api_key` and `base_url` into report building/scrubbing (`app/reportbuild.py` + `app/reportscrub.py`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_db_ai.py tests/test_reportscrub.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/db.py app/reportscrub.py app/reportbuild.py tests/test_db_ai.py tests/test_reportscrub.py
git commit -m "Add AI provider schema, defaults, and report secret scrubbing"
```

---

### Task 3: Dynamic Model Discovery and Safe Tier Defaults (`app/aimodels.py`)

**Files:**
- Create: `app/aimodels.py`
- Create: `tests/test_aimodels.py`

**Interfaces:**
- Consumes: none (pure Python logic + parsers for API/CLI outputs)
- Produces:
  - `AUTO_BALANCED = "auto:balanced"`
  - `AUTO_FAST = "auto:fast"`
  - `classify_tier(model_id: str, label: str = "") -> str` (returns `"flagship" | "balanced" | "fast" | "unknown" | "excluded"`)
  - `parse_api_models(provider: str, payload: dict) -> list[dict]` (returns `[{"id", "label", "tier", "family", "version", "effort"}]`)
  - `parse_cli_models(provider: str, stdout: str) -> list[dict]`
  - `pick_default(models: list[dict], role: str = "balanced") -> str | None` (never returns `"flagship"` or `"excluded"`; returns `None` if only `"unknown"` exist)
  - `resolve_model(chosen: str, models: list[dict], role: str = "balanced") -> tuple[str | None, str | None]` (returns `(resolved_id, note)`; handles `auto:balanced`, `auto:fast`, exact match, or safe same-family same-tier non-flagship successor; returns `(None, reason)` rather than escalating tier)
  - `group_for_picker(models: list[dict]) -> dict` (grouped lists `balanced`, `fast`, `flagship`, `other`, plus resolved `auto_balanced` and `auto_fast`)

- [ ] **Step 1: Write failing tests in `tests/test_aimodels.py`**

```python
AGY_SAMPLE = """Fetching available models...
gemini-4-neon-high\tGemini 4 Neon (High)
gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)
gemini-4-carbon-medium\tGemini 4 Carbon (Medium)
gemini-4-carbon-high\tGemini 4 Carbon (High)
gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)
gemini-pro-orchestrator-neon\tOrchestrator (Neon)
claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)
claude-fable-6-0-medium\tClaude Fable 6.0 (Medium)
claude-sonnet-5-5-medium\tClaude Sonnet 5.5 (Medium)
claude-sonnet-4-5-medium\tClaude Sonnet 4.5 (Medium)
"""

def test_agy_parser_never_defaults_to_flagship_and_picks_newest_mid_tier():
    models = aimodels.parse_cli_models("cli_agy", AGY_SAMPLE)
    assert aimodels.classify_tier("claude-fable-6-0-medium") == "flagship"
    assert aimodels.classify_tier("gemini-4-neon-high") == "flagship"
    assert aimodels.classify_tier("gemini-pro-orchestrator-neon") == "excluded"
    rec = aimodels.pick_default(models, role="balanced")
    fast = aimodels.pick_default(models, role="fast")
    assert rec in ("gemini-4-carbon-medium", "claude-sonnet-5-5-medium")
    assert fast == "gemini-4-hydrogen-medium"

def test_pinned_model_upgrades_within_same_family_and_never_escalates_to_flagship():
    models = aimodels.parse_api_models("anthropic", {"data": [
        {"id": "claude-fable-6-0"},
        {"id": "claude-opus-5-5"},
        {"id": "claude-sonnet-5-5"},
    ]})
    resolved, note = aimodels.resolve_model("claude-sonnet-4-5", models, role="balanced")
    assert resolved == "claude-sonnet-5-5" and note

    only_flagship = aimodels.parse_api_models("anthropic", {"data": [{"id": "claude-fable-6-0"}]})
    resolved2, reason = aimodels.resolve_model("claude-sonnet-4-5", only_flagship, role="balanced")
    assert resolved2 is None and reason

def test_all_unknown_models_do_not_guess_default():
    models = aimodels.parse_api_models("openai_compat", {"data": [{"id": "mystery-v9"}]})
    assert aimodels.pick_default(models, role="balanced") is None
```

Also test OpenAI (`gpt-5-pro` flagship, `gpt-5-mini` fast/balanced, `text-embedding-3-large`/`whisper-1` excluded), Gemini (`models/gemini-2.5-flash` strips `models/`, `gemini-2.5-pro` flagship, `gemini-2.5-flash-lite` fast), Ollama (`/api/tags` shape), and `cli_claude` / `cli_codex` safe alias catalogs.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_aimodels.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.aimodels'`).

- [ ] **Step 3: Implement `app/aimodels.py`**

Implement token-based regex tier classification, non-vision exclusion, numeric version extraction (`re.findall(r"\d+", ...)` excluding 8-digit date stamps when comparing major/minor versions), effort preference (`medium`/none > `low` > `high`, `xhigh` -> flagship), family extraction (`sonnet`, `haiku`, `carbon`, `hydrogen`, `flash`, `gpt-mini`, `qwen-vl`, etc.), and `resolve_model()` with strict non-escalation.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_aimodels.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/aimodels.py tests/test_aimodels.py
git commit -m "Add dynamic AI model catalog parser and non-flagship tier resolver"
```

---

### Task 4: Reusable AI Services, HTTP/CLI Vision Execution, Token Budgets, and Circuit Breaker (`app/aiservices.py`)

**Files:**
- Create: `app/aiservices.py`
- Create: `tests/test_aiservices.py`

**Interfaces:**
- Consumes: `app/db.py`, `app/aimodels.py`, `app/paths.py`, `httpx`
- Produces:
  - `PROVIDERS: tuple[str, ...]` = `("anthropic", "openai", "gemini", "openai_compat", "cli_claude", "cli_codex", "cli_agy")`
  - `class AIError(RuntimeError)` with `.kind: str` (`"auth_expired" | "auth_expiring" | "limit" | "quota" | "config" | "network" | "runtime"`) and `.provider: str`
  - `ai_home() -> str` (returns `/data/ai` in Docker / when `/data` is used, else user home; creates subdirs when `/data/ai`)
  - `cli_env(base_env=None) -> dict[str, str]` (strips CouchElephant secrets, injects persistent `HOME`/`PATH`/`npm_config_prefix`/`CLAUDE_CONFIG_DIR`/`CODEX_HOME`/`XDG_*` in Docker)
  - `list_providers() -> list[dict]` (configured state, detected CLI binary path, parsed models, today's usage, limits, auth state)
  - `save_provider(provider_id: str, *, api_key=None, base_url=None, cli_path=None, daily_tokens_in_limit=None, daily_tokens_out_limit=None) -> dict`
  - `disconnect_provider(provider_id: str) -> None`
  - `refresh_models(provider_id: str) -> list[dict]`
  - `check_auth(provider_id: str) -> dict` (checks CLI auth status / JWT expiry <=48h or HTTP probe)
  - `test_provider(provider_id: str) -> dict` (auth + tiny 1x1 JPEG vision probe + model refresh; clears paused state on pass)
  - `today_usage(provider_id: str) -> dict` and `reset_today_usage(provider_id: str) -> None`
  - `check_budget(provider_id: str) -> None` (raises `AIError(kind="limit")` if `daily_tokens_in_limit > 0` or `daily_tokens_out_limit > 0` reached)
  - `analyze_vision(provider_id: str, chosen_model: str, image_bytes: bytes, prompt: str, schema: dict, *, role: str = "balanced", timeout: float = 90.0) -> dict` (handles dynamic model resolution + one auto-refresh retry on `model_not_found`, enforces `max_output_tokens=1024`, records token usage, updates circuit breaker state on errors)
  - `is_paused(provider_id: str, now: int | None = None) -> str | None`

- [ ] **Step 1: Write failing tests in `tests/test_aiservices.py`**

Cover:
1. HTTP adapters (`anthropic`, `openai`, `gemini`, `openai_compat`) with mocked `httpx` transport: exact request shapes, `max_output_tokens=1024`, exact token accounting into `ai_usage_daily`, fallback conservative estimate when provider omits `usage`.
2. Daily token budget enforcement: `0` = unlimited allows calls; setting `daily_tokens_in_limit=1000` blocks the next call with `AIError(kind="limit")` before any network call; `reset_today_usage()` unblocks.
3. CLI adapters (`cli_claude`, `cli_codex`, `cli_agy`) using fake Python executable scripts: `shell=False`, isolated `0700` temp dir deleted in `finally`, CouchElephant secrets stripped from env, hard timeout kills process group cleanly, parses JSON output and token usage.
4. Model-not-found auto-refresh: when provider returns 404 model_not_found on pinned `claude-sonnet-4-5`, refreshes models once and retries with safe same-tier `claude-sonnet-5-5`, never escalating to `fable`/`opus`.
5. Circuit breaker: `401`/`403` sets `paused_reason="auth_expired"` immediately; transient `429`/timeout backs off `5m -> 30m -> 2h` and pauses after 3 consecutive fails; `test_provider()` clears paused state.
6. Expiry detection: CLI auth status or JWT `exp` within 48 hours sets `auth_state="expiring"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_aiservices.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.aiservices'`).

- [ ] **Step 3: Implement `app/aiservices.py`**

Implement provider CRUD, `ai_home()` + `cli_env()`, HTTP vision + `/models` clients, CLI vision + status runners (using `start_new_session=True` on POSIX so timeouts kill the whole process group cleanly), token budget check & recording (in server timezone via `db.get_setting("timezone")`), safe model resolution retry, and per-provider circuit breaker helpers.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_aiservices.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/aiservices.py tests/test_aiservices.py
git commit -m "Add reusable AI services layer with HTTP/CLI adapters, token caps, and circuit breaker"
```

---

### Task 5: Once-Only AI Health Notices and Anti-Flood Notifications

**Files:**
- Modify: `app/health.py`
- Modify: `app/notify.py`
- Modify: `app/web.py:344-352`
- Create: `tests/test_ai_notify.py`

**Interfaces:**
- Consumes: `app/health.py`, `app/notify.py`, `app/aiservices.py`
- Produces:
  - `health.AI_ADSKIP_AUTH_EXPIRING = "ai_adskip_auth_expiring"`
  - `health.AI_ADSKIP_AUTH_EXPIRED = "ai_adskip_auth_expired"`
  - `health.AI_ADSKIP_LIMIT = "ai_adskip_limit"`
  - `health.AI_ADSKIP_ERROR = "ai_adskip_error"`
  - `health.AI_ADSKIP_PREFIXES = (...,)`
  - `health.record_ai_adskip(raised: list[dict], now: int) -> None` (owns only `AI_ADSKIP_PREFIXES`, never touches Plex/guide/booking notices)
  - `notify.ONCE_ONLY_FAULT_PREFIXES`
  - `notify.add_ai_adskip_events() -> None`

- [ ] **Step 1: Write failing tests in `tests/test_ai_notify.py`**

```python
def test_ai_fault_notifies_strictly_once_never_reminds_and_clears_silently(monkeypatch):
    # Create webhook destination with remind_hours=1 subscribed to ai_adskip_error.
    # Open ai_adskip_error_anthropic at t=1000.
    # Call notify.dispatch(1000) -> 1 delivery.
    # Re-record the same error 10 times across t=1000..t=200000 (well past remind_hours) -> still 1 delivery total.
    # Resolve notice at t=210000 -> notify.dispatch(210000) sends 0 ("Cleared" suppressed) and forgets state.
    # Re-open a genuinely new incident at t=220000 -> sends 1 delivery (total 2).
```

Also verify:
- `notify.faults_for(plex=False)` includes all four AI fault catalog entries (non-Plex houses get them too, zero Plex wording).
- Unassigned providers do not raise notices; turning `adskip_ai_enabled` off clears all AI notices.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_ai_notify.py -v`
Expected: FAIL.

- [ ] **Step 3: Update `app/health.py`, `app/notify.py`, and `app/web.py`**

1. Add the four `AI_ADSKIP_*` constants, `AI_ADSKIP_PREFIXES`, and `record_ai_adskip()` in `app/health.py`.
2. Add the four entries to `notify.FAULTS`, support prefix matching in `notify._faults()` (generalizing the existing `SOURCE_SHORT_PREFIX` query), skip `remind_hours` and suppress `"Cleared"` messages for `ONCE_ONLY_FAULT_PREFIXES` (still calling `_forget()` on resolve so a future incident after real recovery can alert once), and add `notify.add_ai_adskip_events()`.
3. Call `notify.add_ai_adskip_events()` in `app/web.py` `startup()`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_ai_notify.py tests/test_notify.py tests/test_health.py tests/test_plex_words.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/health.py app/notify.py app/web.py tests/test_ai_notify.py
git commit -m "Add once-only AI health notices with strict anti-flood notifications"
```

---

### Task 6: Two-Pass Vision Pipeline, Backfill Engine, and Handover Coordination (`app/advision.py`)

**Files:**
- Create: `app/advision.py`
- Modify: `app/adskip.py` (call `advision.tick(now)` and `advision.shutdown()`, support `source` column in `_store`)
- Modify: `app/handover.py:450-459` (`and not advision.busy(r["id"])`)
- Modify: `app/library.py:68-77` (`if advision.busy(rec["id"]): return False`)
- Modify: `app/plexrec/switch.py:199,500-509` (reset `ads_ai_state=None` when Plex file changes)
- Create: `tests/test_advision.py`

**Interfaces:**
- Consumes: `app/adskip.py`, `app/aiservices.py`, `app/aimodels.py`, `app/health.py`, `app/db.py`, `app/recorder.py`, `app/paths.py`, `Pillow`, `ffmpeg`
- Produces:
  - `advision.tick(now: int | None = None) -> None` (wakes single background worker + runs 6-hour auth/expiry check + midnight limit rollover auto-backfill)
  - `advision.busy(rec_id: int) -> bool` (True only while `ffmpeg` is actively reading that recording's file)
  - `advision.queue_recording(rec_id: int) -> bool` (manual re-detect)
  - `advision.queue_backfill(scope: str) -> int` (`"existing"` or `"failed"`)
  - `advision.backfill_counts() -> dict` (`{"existing": int, "failed": int, "queued": int}`)
  - `advision.build_sheet(frames, start_s, step_s, cols, title) -> bytes` and `build_pair_sheet(...) -> bytes`
  - `advision.scan_recording(rec, *, live_window: tuple[float, float] | None = None) -> list[tuple[float, float]]`
  - `advision.shutdown() -> None`

- [ ] **Step 1: Write failing tests in `tests/test_advision.py`**

Cover:
1. Two-pass pipeline end-to-end with synthetic JPEGs + fake `aiservices.analyze_vision`:
   - Pass 1 coarse sweep stitches breaks across sheet boundaries (`continues_right` + `continues_left`) and unions with existing `comskip` breaks.
   - Pass 2 fine 2 s edge snap drops false positives (`is_ad: false`), expands left/right up to 2 steps when `needs_expand_left`/`needs_expand_right` is true, and atomically replaces `ad_breaks` with `source='ai'` and `ads_ai_state='done'`.
2. Sanity guardrails and crash isolation: >55% commercial ratio, malformed JSON, or an unexpected `RuntimeError` inside `aiservices`/`aimodels`/`ffmpeg` leaves original `comskip` `ad_breaks` completely intact, marks `ads_ai_state='failed'`, and never lets an exception escape `advision.tick()` or kill the background worker thread.
3. Handover/library coordination: `handover.due()` and `library.ready()` do NOT wait on queued/failed AI recordings, DO wait while `advision.busy(rec_id)` is True, and `advision` reads `library_path` or `plex_path` after a move.
4. `recorded_by='plex'` recording scanned from `plex_path`, and `plexrec.switch.map_breaks()` resets `ads_ai_state=None`.
5. Live AI (`adskip_ai_live="1"`): runs ONLY on `kind='recording'`, never `kind='live'`, using `adskip_ai_live_provider`/`adskip_ai_live_model` (or Recorded when `"same"`).
6. Backfill helpers: `queue_backfill("failed")` and `queue_backfill("existing")` transition matching rows to `'queued'`; recovery auto-backfill queues `'failed'` when `adskip_ai_auto_backfill_failed == "1"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_advision.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.advision'`).

- [ ] **Step 3: Implement `app/advision.py` and wire hooks**

Implement contact-sheet extraction (`nice -n 19 ffmpeg` with `-skip_frame nokey` for Pass 1, exact decode for Pass 2, PIL `MM:SS (NNNs)` tile stamps), bounded `ThreadPoolExecutor(max_workers=3)` for HTTP providers (sequential `max_workers=1` for CLI providers), Pass 1 + Pass 2 + 2-step expand loop, sanity checks (`15s..660s`, `<=55%` total), atomic `ad_breaks` swap, `busy(rec_id)` tracking during `ffmpeg` reads, and wire into `adskip.py`, `handover.py`, `library.py`, `plexrec/switch.py`, and `web.py` shutdown.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_advision.py tests/test_adskip.py tests/test_handover.py tests/test_plexrec_switch.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/advision.py app/adskip.py app/handover.py app/library.py app/plexrec/switch.py app/web.py tests/test_advision.py
git commit -m "Add two-pass AI vision commercial detection worker and handover coordination"
```

---

### Task 7: Power-User `xterm.js` Web Terminal and Persistent Docker `/data/ai` Environment

**Files:**
- Create: `app/routes/aiterm.py`
- Create: `app/static/js/vendor/xterm.min.js`, `app/static/js/vendor/xterm-addon-fit.min.js`, `app/static/css/xterm.css`
- Modify: `Dockerfile`, `docker-entrypoint.sh`, `THIRD_PARTY.md`, `app/web.py`
- Create: `tests/test_aiterm.py`

**Interfaces:**
- Consumes: `app/aiservices.py` (`ai_home`, `cli_env`), `app/auth.py`, `app/demo.py`, `app/exposure.py`
- Produces:
  - `WebSocket /ws/settings/ai-terminal` (query `?preset=shell|login_claude|login_codex|login_agy|status_claude|status_codex|status_agy`)
  - `aiterm.available() -> bool` (False on Windows where `pty` is absent)
  - `aiterm.shutdown() -> None` (reaps any live PTY on server exit)

- [ ] **Step 1: Write failing tests in `tests/test_aiterm.py`**

Test using FastAPI `TestClient.websocket_connect`:
1. Demo mode rejects connection (`403` / close `1008`).
2. Away-from-home remote request rejects connection (`403` / close `1008`).
3. When `auth.mode() != "none"`: unauthenticated and non-admin (`role="viewer"`) rejected; authenticated `admin` accepted.
4. Bad/cross-site `Origin` header rejected.
5. Second concurrent connection rejected while 1 PTY is active; disconnecting closes and reaps child process cleanly.
6. Child PTY runs with `HOME=aiservices.ai_home()`, does not inherit `PLEX_TOKEN`, handles JSON resize messages `{"type": "resize", "cols": 100, "rows": 30}`, and echoes stdout/stdin.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_aiterm.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `app/routes/aiterm.py`, vendor `xterm.js`, and update Docker environment**

1. Vendor official MIT `@xterm/xterm` and `@xterm/addon-fit` UMD/IIFE bundles into `app/static/js/vendor/` and `app/static/css/xterm.css`; add MIT notice to `THIRD_PARTY.md`.
2. Implement `app/routes/aiterm.py` with explicit WebSocket auth/demo/home/Origin checks before `accept()`, `pty.openpty()` + `TIOCSWINSZ` resize, 1-session lock, 10-minute idle timeout, and preset startup commands (`bash -l` or login/status helpers inside `/data/ai`).
3. Register `aiterm.router` in `app/web.py`, add `/ws/settings` to `_OUT_NEVER`, call `aiterm.shutdown()` in `web.shutdown()`.
4. Update `Dockerfile` to install `curl`, `ca-certificates`, `bash`, `nodejs`, `npm` (no CLI binaries) and update `docker-entrypoint.sh` to create and chown `/data/ai` (plus `.local/bin`, `npm-global/bin`) to `PUID:PGID`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_aiterm.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/routes/aiterm.py app/static/js/vendor/ app/static/css/xterm.css app/web.py Dockerfile docker-entrypoint.sh THIRD_PARTY.md tests/test_aiterm.py
git commit -m "Add admin-only xterm.js AI tools terminal and persistent Docker /data/ai environment"
```

---

### Task 8: Dedicated `AI services` Settings Tab, `Recording > AI commercial detection` UI, and Backfill Routes

**Files:**
- Create: `app/routes/ai.py`
- Create: `app/static/js/ai.js`
- Modify: `app/templates/_settings.html`, `app/templates/base.html` (or settings page script includes), `app/static/js/app.js`, `app/routes/settings.py`, `app/web.py`
- Create: `tests/test_ai_routes.py`, `tests/ui/test_ai_settings.py`

**Interfaces:**
- Consumes: `app/aiservices.py`, `app/aimodels.py`, `app/advision.py`, `app/routes/aiterm.py`
- Produces:
  - `GET /api/ai/status` (providers, cached grouped models, live usage/limits, backfill counts, settings)
  - `POST /settings/ai-services/{provider}` (save API key/base URL/CLI path/token caps, or `action=disconnect`)
  - `POST /settings/ai-services/{provider}/test` (test connection, refresh models, auto-backfill failed if enabled)
  - `POST /settings/ai-services/{provider}/models` (refresh model catalog)
  - `POST /settings/ai-services/{provider}/reset-usage` (reset today's token counters)
  - `POST /settings/ai-ads` (save `adskip_ai_enabled`, recorded/live provider & model, `adskip_ai_live`, `adskip_ai_auto_backfill_failed`, `adskip_ai_onboarded`)
  - `POST /settings/ai-ads/backfill` (`scope=existing|failed|dismiss_onboard`)
  - `POST /api/recordings/{rec_id}/redetect-ads` (queue one recording for AI re-scan)

- [ ] **Step 1: Write failing API and Playwright UI tests**

In `tests/test_ai_routes.py`:
- Verify `/api/tv/settings` NEVER exposes or accepts `adskip_ai_*` or provider API keys.
- Verify saving multiple providers (e.g. `anthropic` + `cli_agy` + `openai_compat`) side by side, assigning different services/models to Recorded vs Live, token limits defaulting to `0`, initial backfill prompt state, and `POST /api/recordings/{id}/redetect-ads`.
- Verify admin-only & demo-mode `403` enforcement on all new routes.

In `tests/ui/test_ai_settings.py` (Playwright):
- Open Settings -> click **AI services** tab -> verify all 7 service cards render, token-in/token-out limits default to `0`, and **Open terminal** modal opens `xterm.js` cleanly on Linux.
- Open **Recording** tab -> verify **AI commercial detection** is OFF by default and collapsed; check it -> verify inline initial backfill prompt appears when existing recordings exist, **Still-airing / live** is OFF by default with the token-churn disclaimer visible, and Recorded/Live model dropdowns group **Auto (tracks updates)**, **Recommended**, **Fast / lower cost**, and **Flagship (higher cost)** without auto-selecting flagship.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_ai_routes.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `app/routes/ai.py`, `app/static/js/ai.js`, and Settings UI updates**

1. Build `app/routes/ai.py`, register in `app/web.py`, add `/api/ai` and `/api/recordings/*/redetect-ads` to `_OUT_NEVER` and `app/demo.py` `blocked()` so demo visitors and away-from-home callers cannot inspect or trigger AI endpoints.
2. Add top-level nav button `<button type="button" class="nav-item" data-sec="ai">AI services</button>` and `<section data-sec="ai" data-tab="ai-services" data-tab-label="AI services" hidden>` in `app/templates/_settings.html`, plus the `AI commercial detection` card in `data-sec="recording"` with in-place switch button to `data-sec="ai"` when no service is connected.
3. Add `Re-detect ads` button on recording detail panels in `app/static/js/app.js` when `adskip_ai_enabled == "1"`.
4. Implement `app/static/js/ai.js` for provider cards, dynamic grouped model pickers, token usage/limit display, backfill prompt/buttons, and the `xterm.js` modal with quick preset buttons + automatic re-check on close.
5. Verify zero Plex wording (`tests/test_plex_words.py`) and zero CSP violations in Playwright.

- [ ] **Step 4: Run API, UI, and convention tests**

Run: `pytest tests/test_ai_routes.py tests/test_plex_words.py tests/test_reportscrub.py tests/test_conventions.py -v` and Docker Playwright `tests/ui/test_ai_settings.py`.
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/routes/ai.py app/routes/settings.py app/templates/_settings.html app/static/js/ai.js app/static/js/app.js app/web.py tests/test_ai_routes.py tests/ui/test_ai_settings.py
git commit -m "Add AI services Settings section, commercial detection controls, and backfill UI"
```

---

### Task 9: Live CLI Smoke Test, Real-Recording Benchmark, Full Suite, and Docs

**Files:**
- Modify: `CHANGELOG.md`, `README.md` (short mention of optional AI commercial detection, standalone/Plex-optional wording)
- Test: live smoke test on `sirtoolio` + full Docker `./scripts/test.sh`

- [ ] **Step 1: Smoke-test all three local CLIs (`agy`, `claude`, `codex`) live on `sirtoolio`**

Run a one-shot verification script invoking `aiservices.analyze_vision(...)` against our saved spike JPEG (`jj_b3_edges_2s.jpg`) via `cli_agy`, `cli_claude`, and `cli_codex` (using non-flagship mid/fast models) to confirm exact non-interactive CLI flags, clean temp cleanup, JSON parsing, and token-usage parsing on real installed binaries. Fix any CLI flag mismatch immediately with regression tests.

- [ ] **Step 2: Validate real recordings read-only**

Run `advision.scan_recording` read-only against Judge Judy `#268` (confirming all 5 breaks within `<= 2 s` of Robert's ground truth) and verify Chiefs `#139`/`#97` break accuracy and zero back-to-back duplicates.

- [ ] **Step 3: Run full Docker test suite and linter**

Run: `ruff check app tests` and `sg docker -c ./scripts/test.sh` (unit, API, UI, US spelling, Plex words, conventions).
Expected: 0 failures, `ruff` clean.

- [ ] **Step 4: Update `CHANGELOG.md` and commit**

Record the release entry in `CHANGELOG.md` (and bump version + release/deploy only once ready to ship).
