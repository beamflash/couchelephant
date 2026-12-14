# Server-Side AI Commercial Detection (Design Spec)

Date: 2026-12-14
Status: Approved (2026-12-14)
Scope: Server + Web UI only (`beamflash/couchelephant`). Zero Apple app changes.

## 1. Intent and Why

Standard `comskip` leaves too many commercial detection errors across real broadcasts:

- It misses whole commercial breaks when stations lack clean black frames or steady logos (2 of 5 breaks missed on Judge Judy `#268`; 3 straight breaks missed across 33 minutes of Prime Thursday Night Football `#97`).
- It cuts long breaks off mid-commercial (Judge Judy `#268` Break 3 ended 105 seconds early).
- It produces back-to-back duplicate or split breaks that force two Skip presses for one commercial block.

The Apple TV, iPhone, and iPad apps are currently in App Store review and already fetch breaks from `GET /api/tv/recordings/{id}/breaks`. Every change in this design is 100% server-side and immediately upgrades all existing apps without a new Apple build.

### Measured Spike Proof (2026-12-14)

A throwaway spike tested blind Gemini Flash vision on timestamped `ffmpeg` contact sheets (`-skip_frame nokey` keyframes, 240x135 tiles with `MM:SS (NNNs)` pills):

- **Judge Judy `#268` (34 min, 3 coarse sheets, 16.5 s `ffmpeg`):** `comskip` found 3 of 5 breaks; Flash found **5 of 5** with 0 false positives.
- **Judge Judy `#268` Break 2 (`816..966`):** `comskip` missed it; Flash 2-second edge sheet returned **`816..966`** (0 s error).
- **Judge Judy `#268` Break 3 (`1232..1412`):** `comskip` stopped at `1307.4` (105 s early); Flash 2-second edge sheet returned **`1232..1412`** (0 s error).
- **Chiefs vs Rams `#97` 33-minute gap (`540..2550`, 1 sheet, 10.2 s `ffmpeg`):** `comskip` found 0 breaks; Flash found **all 3 missed breaks**, ignored a black fade transition, and snapped Break 2 to `1336..1487` (1 s error vs `1335..1486`).
- **Chiefs vs Bengals `#139` halftime and close pair:** Flash separated the halftime studio desk and 20 s teaser from commercials, and confirmed real 3rd-quarter plays between two close breaks.

## 2. Goals, Non-Goals, and Anti-Goals

### Goals

1. **Fix baseline `comskip` bugs for everyone** (`app/adskip.py`): fix the live overlap duplication bug in `_store_live` and merge closely split adjacent breaks.
2. **Opt-in AI vision detection, OFF by default:** users turn it on in Settings; default behavior for existing and new installs is unchanged.
3. **Two-pass contact-sheet vision pipeline** (`app/advision.py`): Pass 1 coarse sweep finds all breaks (including ones `comskip` misses); Pass 2 fine 2-second edge snap (with left/right edge expansion if an edge still lands inside a commercial) locks exact boundaries.
4. **Dedicated reusable AI Services layer (`app/aiservices.py` + Settings > AI services):**
   - Top-level **AI services** section in Settings manages all configured AI accounts so commercial detection and future server features share the same connections.
   - Supports both **HTTP APIs** (`anthropic`, `openai`, `gemini`, `openai_compat` / Ollama) and **Local CLI harnesses** (`cli_claude`, `cli_codex`, `cli_agy`) side by side.
   - **Persistent CLI environment + admin web terminal:** Docker provides a persistent `/data/ai` environment (with `curl`, `bash`, `ca-certificates`, `nodejs`/`npm`) so power users can open the `xterm.js` terminal in **Settings > AI services**, install/update `claude`, `codex`, or `agy` themselves, complete normal sign-in, and troubleshoot if an upstream CLI changes, with everything surviving container upgrades.
   - **Dynamic model discovery + safe tier defaults (`app/aimodels.py`):** parses live model catalogs from each provider as model names evolve, groups them by tier, and **never** auto-defaults to flagship/expensive models (`fable`, `opus`, `neon`, `ultra`, `pro`, `xhigh`, `orchestrator`).
   - **Per-service token limits (`daily_tokens_in_limit`, `daily_tokens_out_limit`):** each service in **AI services** has configurable daily input and output token caps (default `0` = unlimited, plus a hard per-call output cap) with live usage counters.
   - In **Recording > AI commercial detection**, pick one configured service + model for **Finished recordings** and optionally a separate configured service + model for **Still-airing / live recordings** (off by default, with a clear disclaimer that live AI is off by default to avoid constant token usage churn).
5. **Graceful degradation and easy backfill:**
   - Any login/auth, expiry, quota, timeout, parse, or model error falls back silently to `comskip` breaks and never disrupts recording, handover, or playback.
   - On initial setup, ask whether to backfill existing recordings right away; keep Settings buttons to backfill existing recordings or failed recordings, plus an auto-backfill-on-recovery option when a broken login/provider is fixed.
6. **Strictly once-per-issue notifications:** alert once per provider issue via `health.py` + `notify.py` for expiring login, expired login, or persistent AI errors. Zero alert floods and zero repeating reminders.

### Non-Goals

- No Apple TV, iPhone, or iPad app changes; `/api/tv/recordings/{id}/breaks` response shape stays identical.
- No automatic commercial skipping; the Skip button remains user-triggered.
- No pre-bundling proprietary or rapidly changing `claude`, `codex`, or `agy` binaries into CouchElephant's Docker image or Windows/Mac/Linux installers (users install and update them themselves inside the persistent environment).
- No terminal access for non-admin users or in demo mode.

### Anti-Goals

- Alert flooding: never notify per recording, per break, per retry, or on daily reminder ticks for an unfixed AI issue.
- Destructive fallback: never wipe existing `comskip` breaks when an AI scan fails, times out, or returns invalid output.
- Blocking live capture or playback: AI frame extraction and vision calls must never starve recording, HLS conversion, or SQLite.
- Secret leaks: API keys, tokens, and CLI login output must never appear in issue reports, logs, or unauthenticated routes.

## 3. Baseline `adskip.py` Fixes (Always On)

These fixes apply to all installs whether AI detection is enabled or not:

1. **Interval merge helper (`merge_breaks(breaks, min_gap_s=20.0)`):**
   - Sorts breaks by `(start_s, end_s)` and drops invalid rows (`end_s <= start_s`).
   - Always merges overlapping or touching intervals (`next_start <= cur_end`).
   - Merges adjacent breaks separated by `<= min_gap_s` seconds (default `20.0` s for raw `comskip` output; eliminates mid-break bumper splits like Chiefs `#10`'s 16.4 s gap while preserving real 60-100 s sports game segments).
2. **Fix `_store_live` overlap duplication:**
   - Currently `_store_live` unions `list(breaks) + kept` with a Python `set`, so whenever `comskip` shifts a break boundary by even 0.5 s while following a live stream, both the old and shifted intervals remain back-to-back in `ad_breaks`.
   - New rule: keep previously stored rows only where `start_s > edge` (strictly past the settled frontier), then pass `list(breaks) + kept` through `merge_breaks(..., min_gap_s=20.0)` before writing.
3. **Final scan normalization:**
   - Pass final `comskip` `.edl` breaks through `merge_breaks(..., min_gap_s=20.0)` before storing.

## 4. Two-Pass AI Vision Pipeline (`app/advision.py`)

### 4.1 Execution Model and Coexistence with `comskip`

- **`comskip` runs first and unchanged.** Users get standard `comskip` breaks as soon as `comskip` finishes (or settles live), even if AI is enabled.
- **AI upgrades breaks in place.** When `adskip_ai_enabled == "1"`, finished recordings (and optionally still-airing recordings if `adskip_ai_live == "1"`, default `"0"`) are queued for an AI pass.
- **Atomic replacement only on full success:** AI builds its complete validated break list first. Only when the pass succeeds with valid output does it atomically replace the recording's `ad_breaks` rows (`source = 'ai'`) and set `recordings.ads_ai_state = 'done'`.
- **Initial setup backfill prompt and Settings backfill controls:**
  - DB migration marks pre-existing finished recordings `ads_ai_state = 'skipped'` so enabling AI never silently sweeps an entire back catalog without asking.
  - When the user enables AI commercial detection for the first time (and `'skipped'` recordings exist on disk), Settings immediately prompts inline: **"Backfill N existing recordings now?"** with **Backfill now** and **Not now** buttons.
  - Settings always shows two one-click backfill actions (with live counts when > 0):
    1. **Backfill failed recordings (N):** re-queues every recording where AI failed (`ads_ai_state = 'failed'`, e.g. while a login was expired or a provider errored during initial `comskip`).
    2. **Backfill existing recordings (N):** queues previously skipped recordings (`ads_ai_state = 'skipped'`) on demand.
  - **Automatic backfill on recovery (`adskip_ai_auto_backfill_failed`, default ON when AI is enabled):** when a previously paused/failing recorded provider recovers (via fresh sign-in or a passing **Test connection**), automatically queue `ads_ai_state = 'failed'` recordings for AI detection (one at a time in the background, newest first).
- **Handover, library filing, and Plex recordings:**
  - AI detection **never blocks** `handover.py` or `library.py` waiting for an AI job to start or finish. Recordings still move to the library or Plex right after `comskip`.
  - Expose `advision.busy(rec_id)` (matching `adskip._scans` and `ondemand.running`) solely so `handover.py` / `library.py` waits a few seconds if `ffmpeg` is actively reading `broadcast.ts` right that moment, avoiding mid-read deletion.
  - `advision.py` resolves the source path in the same order as `adskip._start_final` (`broadcast.ts`, then `library_path`, then `plex_path`), so recordings already moved to the library or Plex scan cleanly in place.
  - Includes `recorded_by = 'plex'` recordings when `plex_path` is readable on disk; `app/plexrec/switch.py` resets `ads_ai_state = NULL` whenever `map_breaks()` or a Plex file change resets `ads_final = 0`.
- **On any error:** `ad_breaks` keeps `comskip`'s breaks untouched; `recordings.ads_ai_state` records `'failed'` with `ads_ai_tried_at` so the recording is not re-hammered in a loop.
- **Concurrency and priority:**
  - Dedicated background worker thread in `advision.py` (woken by `adskip.tick()`), completely decoupled from `recorder.tick()`.
  - At most **1 recording** processed by AI at a time.
  - Inside a single recording job: up to **3 concurrent HTTP vision calls** for HTTP providers; **1 sequential call** for local CLI providers.
  - All `ffmpeg` extraction runs under `nice -n 19` (POSIX) or `BELOW_NORMAL_PRIORITY_CLASS` (Windows).
  - Contact sheets stay in memory (`io.BytesIO`) for HTTP providers; for CLI providers, each sheet is written to a private `0700` temp folder removed immediately in `finally`.

### 4.2 Pass 1: Coarse Keyframe Sweep

Purpose: find every commercial block across the recording, including blocks `comskip` completely missed.

- **Sampling cadence (builder default, tunable constants):**
  - Regular shows and movies (`duration <= 5400 s`): `step_s = 15`, 48 tiles per sheet (`6x8`, 12 min/sheet). A 34-min show is 3 sheets.
  - Sports or long recordings (`duration > 5400 s`): `step_s = 20`, 48 tiles per sheet (`6x8`, 16 min/sheet). A 4-hour NFL game is 15 sheets.
- **Extraction:**
  - `ffmpeg -hide_banner -loglevel error -skip_frame nokey -ss <t0> -t <dur> -i <src> -vf fps=1/<step>,scale=240:135 -q:v 6 -f image2pipe -vcodec mjpeg pipe:1`
  - Pillow stitches frames into a `1468x1142` JPEG (`quality=85`) with a solid black pill and yellow bold `MM:SS (NNNs)` stamp on every tile.
- **Prompt and JSON output:**
  - Prompt gives show title, section (`sports`/`shows`/`movies`), sheet time range, and any `comskip` breaks overlapping that sheet as hints (explicitly instructing the model to verify hints and report any breaks `comskip` missed).
  - Strict JSON schema:
    ```json
    {
      "breaks": [
        {
          "start_s": 810,
          "end_s": 960,
          "continues_left": false,
          "continues_right": false
        }
      ]
    }
    ```
- **Cross-sheet stitching:**
  - If sheet `N` has a break with `continues_right: true` (or `end_s` within `step_s` of sheet `N`'s end) and sheet `N+1` has a break with `continues_left: true` (or `start_s` within `step_s` of sheet `N+1`'s start), stitch them into one candidate break.
  - Union coarse candidates with `comskip` breaks (merging overlaps) so Pass 2 verifies every candidate from either source.

### 4.3 Pass 2: Fine 2-Second Edge Snap + Expand Loop

Purpose: snap each candidate break to 1 to 2 second accuracy, drop false positives, and expand any edge that landed mid-commercial.

- **Pair contact sheet (1 image per candidate break):**
  - Top half (`START EDGE`): `[c_start - 20s .. c_start + 20s]` at `step_s = 2` (20 tiles, `5x4`).
  - Bottom half (`END EDGE`): `[c_end - 20s .. c_end + 20s]` at `step_s = 2` (20 tiles, `5x4`).
  - Normal decode (no `-skip_frame nokey`) because each 40-second window takes ~1.5 seconds in `ffmpeg` and needs exact 2-second frames.
- **Prompt and JSON output:**
  - Strict JSON schema:
    ```json
    {
      "is_ad": true,
      "start_s": 816,
      "end_s": 966,
      "needs_expand_left": false,
      "needs_expand_right": false
    }
    ```
- **Edge expansion loop:**
  - If `needs_expand_left` is true, extract a 5-second-step expansion sheet covering `[c_start - 120s .. c_start + 15s]` (up to `MAX_EXPAND_STEPS = 2` rounds) to locate the real start, then run one final 2-second edge snap.
  - Same on the right if `needs_expand_right` is true (`[c_end - 15s .. c_end + 120s]`).
- **Sanity guardrails before storing:**
  - Drop candidates where `is_ad` is false.
  - Clamp `start_s` / `end_s` to `[0, duration]`.
  - Drop breaks shorter than `15 s` or longer than `660 s` (11 min, protects against a runaway misclassification eating an entire show).
  - Reject the entire AI result (falling back to `comskip`) if total flagged commercial time exceeds **55%** of recording duration (sanity floor against hallucinated full-show cuts).
  - Run `merge_breaks(..., min_gap_s=15.0)` to guarantee zero overlapping or adjacent duplicates.
  - Keep existing sports `start_s < 1` guard in `adskip.breaks_for()`.

### 4.4 Still-Airing Recordings (`adskip_ai_live`, Default OFF)

- **OFF by default** even when AI detection is enabled (`adskip_ai_live = "0"`).
- Settings displays a clear disclaimer right beside the toggle: **"Off by default to avoid constant token usage churn while shows are still recording."**
- **Independent service and model:** when turned on, the user can pick any configured provider + model for live scans (for example, a fast/cheap Flash or local Ollama model for live, while keeping a Sonnet-tier model for finished recordings), or choose **"Same as recorded"**.
- **Scope (`kind = 'recording'` only):** runs only on scheduled/manual recordings (`kind = 'recording'`), never on temporary live-TV channel-surfing sessions (`kind = 'live'`, whose buffers are discarded when watching stops), preventing unintended API/CLI spend when someone leaves live TV on.
- When turned on: once a still-airing recording grows by another 12-minute settled chunk (behind `LIVE_SETTLE_SECONDS = 60`), run Pass 1 + Pass 2 on that new chunk and merge verified breaks into `ad_breaks` without wiping earlier breaks.
- When the recording ends, the finished-recording pass runs using the **Recorded** provider/model and stitches any chunk-boundary breaks cleanly.

### 4.5 Manual Re-Scan for Existing Recordings

- Add an admin-authenticated endpoint `POST /api/recordings/{rec_id}/redetect-ads` (and a small "Re-detect ads" button on the recording details panel in the web UI when AI is enabled) that resets `ads_ai_state = NULL` and queues that recording for an AI pass.
- Lets users (and testing) run AI commercial detection on already-saved recordings like past NFL games without re-recording.

## 5. Reusable AI Services, Dynamic Model Parsing, and Auth (`app/aiservices.py`, `app/aimodels.py`)

This layer is feature-agnostic so future CouchElephant server features (metadata enrichment, smart summaries, troubleshooting, etc.) can call `aiservices.analyze_vision(...)` / `aiservices.list_models(provider)` without duplicating credentials, login flows, or circuit breakers.

### 5.1 Supported Providers

| Provider ID | Kind | Model discovery source | Auth mechanism |
| --- | --- | --- | --- |
| `anthropic` | HTTP API | `GET /v1/models` | API key (`x-api-key`) |
| `openai` | HTTP API | `GET /v1/models` | Bearer API key |
| `gemini` | HTTP API | `GET /v1beta/models` (`generateContent`) | API key (`x-goog-api-key`) |
| `openai_compat` | HTTP API | `GET /v1/models` (fallback Ollama `/api/tags`) | Base URL + optional Bearer key (Ollama, LM Studio, OpenRouter, local proxies) |
| `cli_claude` | Local CLI | Stable tier aliases (`sonnet`, `haiku`, `opus`) + parsed catalog when available | Locked web terminal (`claude auth login`) |
| `cli_codex` | Local CLI | Codex/OpenAI model catalog + safe alias fallback (`mini`) | Locked web terminal (`codex login --device-auth`) |
| `cli_agy` | Local CLI | Parses live `agy models` tab-separated `<id>\t<label>` output | Locked web terminal (`agy login`) |

- **Multi-provider configuration:** Users can add, configure, and sign into as many providers as they want at the same time (including all three local CLIs `cli_claude`, `cli_codex`, and `cli_agy`, plus HTTP APIs). Each provider stores its own credentials/path, cached model catalog, auth status, expiry timestamp, and circuit-breaker state independently in the `ai_providers` table.
- **Role assignment (in Recording > AI commercial detection):**
  - **Finished recordings:** picks any configured provider (`adskip_ai_recorded_provider`) and model (`adskip_ai_recorded_model`, default `auto:balanced`, which dynamically tracks the latest non-flagship mid-tier model).
  - **Still-airing / live (off by default):** picks `"same"` or any configured provider (`adskip_ai_live_provider`) and model (`adskip_ai_live_model`, default `auto:fast`, which dynamically tracks the latest fast/low-cost model).
  - If the Live provider fails or expires, Live silently falls back to `comskip` without affecting Finished recordings when Finished uses a different provider (and vice versa).
- **Persistent CLI environment (Docker + native):**
  - CouchElephant never pre-bundles `claude`, `codex`, or `agy` binaries in its images or installers.
  - **Docker (`Dockerfile`):** includes lightweight installer prerequisites (`curl`, `ca-certificates`, `bash`, `nodejs`, `npm`) and configures a persistent user-owned directory `/data/ai` (`HOME=/data/ai`, `PATH=/data/ai/.local/bin:/data/ai/npm-global/bin:$PATH`, `npm_config_prefix=/data/ai/npm-global`, `XDG_CONFIG_HOME=/data/ai/.config`, `XDG_DATA_HOME=/data/ai/.local/share`, `XDG_CACHE_HOME=/data/ai/.cache`, `CLAUDE_CONFIG_DIR=/data/ai/.claude`, `CODEX_HOME=/data/ai/.codex`). Any CLI binary or OAuth login the user sets up via the Settings web terminal survives container recreates and CouchElephant upgrades.
  - **Native installs (Linux, macOS, Windows):** detect CLIs already on the host `PATH` (or custom `cli_path`) and inherit the host user's normal home/config directories so existing logins work immediately.
  - For `cli_*` providers, CouchElephant checks `cli_path` (if set), `/data/ai/.local/bin/<name>`, `/data/ai/npm-global/bin/<name>`, and system `PATH`. If not installed yet, the service card shows `Not installed` with an **Open terminal** button so the user can install and sign in right there.

### 5.2 Dynamic Model Parsing and Safe Tier Defaults (`app/aimodels.py`)

Model IDs change constantly (`claude-sonnet-4-5` -> `claude-sonnet-5-5`, `gemini-2.5-flash` -> `gemini-4-carbon-medium` / `gemini-4-hydrogen-medium`, `gpt-4o-mini` -> `gpt-5-mini`). Hardcoded model lists go stale and naive "pick the first/newest model" logic accidentally defaults to expensive flagship models (for example, `agy models` lists `gemini-4-neon-high` first!).

- **Catalog caching:** Discovered models are cached in `ai_providers.models_json` with `models_fetched_at`, refreshed on connect, **Test**, **Refresh models**, and once every 24 hours when enabled.
- **Non-vision / non-chat filter:** Excludes embedding, TTS, Whisper/STT, image-generation (`imagen`, `dall-e`), moderation, realtime audio, and orchestrator entries from the vision picker.
- **Version-agnostic tier classification (by parsed tokens in ID and label):**
  - **`flagship` (NEVER auto-defaulted):** matches `fable`, `opus`, `neon`, `ultra`, `max`, `xhigh`, `orchestrator`, `-pro` / ` pro` (except `flash`), `o1`, `o3`. Still shown in the picker under **"Flagship (higher cost)"** if a user explicitly wants it, but **blocked from ever being chosen automatically**.
  - **`balanced` (default target for Finished recordings):** matches `sonnet` (preferring base/`medium` over `high`), `carbon` (preferring `medium`), `flash` (non-lite), `gpt-*-mini`, `gpt-4o`, `qwen*vl*`.
  - **`fast` (default target for Live recordings):** matches `flash-lite`, `flash`, `hydrogen` (preferring `medium`/`low`), `haiku`, `nano`, `mini`, `low`.
  - **`unknown` (brand-new unrecognized codenames or custom local models):** never auto-selected if any `balanced`/`fast` match exists. If a provider returns **only** unrecognized model IDs (e.g., an unfamiliar new family or custom Ollama name), CouchElephant leaves the default **unselected** and prompts the user to choose one explicitly rather than risking an accidental flagship pick.
- **Numeric version ranking within tier:** Parses version tuples (e.g. `(5, 5) > (4, 5)`) and effort suffixes (`medium`/none > `low` > `high`, never `xhigh`) so newer mid-tier models automatically become the recommended pick without a server release.
- **Dynamic tier choices (`auto:balanced` / `auto:fast`) and safe successor matching:**
  - The top two options in every model dropdown are **`auto:balanced`** (*"Auto: Recommended mid-tier — currently `<resolved>`"*) and **`auto:fast`** (*"Auto: Fast / lower cost — currently `<resolved>`"*). Both resolve dynamically against the refreshed catalog at runtime so provider version bumps never break scheduled jobs.
  - When a user pins a specific model ID (e.g. `claude-sonnet-4-5` or `gemini-4-carbon-medium`) and the provider later renames or retires it (missing from refreshed catalog or `model_not_found` error), `aimodels.resolve_model()` refreshes the catalog once and checks for a **same-family, same-tier successor** (same family token like `sonnet` or `carbon`, same effort if present, same non-flagship tier, newer version).
  - **Hard safety rule:** automatic resolution **never** escalates tiers (never maps `sonnet` -> `opus`/`fable`, `carbon` -> `neon`, or `mini` -> `pro`). If no safe same-family/same-tier match exists, CouchElephant refuses to guess, falls back cleanly to `comskip`, and raises the once-only `ai_adskip_error_<provider>` notice asking the user to pick a model.
- **Resilient catalog parser:** tolerates format drift across APIs (`data[].id`, `models[].name` stripping `models/`, Ollama `models[].name`) and CLI text outputs (`agy models` TSV/whitespace lines, ignoring status/spinner lines like `Fetching available models...`), keeping the last known good catalog if a refresh temporarily fails.
- **Picker UI:** Grouped dropdown (`Auto (tracks updates)`, `Recommended`, `Fast / lower cost`, `Flagship (higher cost)`, `Other`) showing the live resolved model beside Auto choices, plus a **Custom model ID** input so any newly released model works immediately.

### 5.3 CLI Non-Interactive Vision Invocation

Each CLI provider runs with zero workspace access, strict timeout (`120 s` per call), and an isolated temp directory holding only the JPEG sheet:

- **`cli_claude`:** `[bin, "-p", "--model", model, "--output-format", "json", "--json-schema", schema_str, "--allowedTools", "Read", prompt]` with `cwd=sheet_dir`.
- **`cli_codex`:** `[bin, "exec", "-i", sheet_path, "-m", model, "--output-schema", schema_file, "--ephemeral", "--skip-git-repo-check", "-s", "read-only", prompt]` with `cwd=sheet_dir`.
- **`cli_agy`:** `[bin, "-p", "--model", model, "--output-format", "json", "--json-schema", schema_str, "--disable-slash-commands", "--add-dir", sheet_dir, prompt]` with `cwd=sheet_dir`.

All subprocesses use `shell=False` and strip CouchElephant's own unrelated secret env vars (`PLEX_TOKEN`, DB passwords, etc.).

### 5.4 Auth Status and Expiry Checks

- **HTTP providers:** `Test connection` sends a tiny 1x1 JPEG vision probe. HTTP `401` / `403` maps to `auth_expired`; HTTP `429` maps to `quota`; HTTP `404`/`400` bad-model maps to `config`.
- **CLI providers:**
  - `cli_claude`: `claude auth status` (parses logged-in state and token expiry if reported).
  - `cli_codex`: `codex login status` (and inspects `$CODEX_HOME/auth.json` JWT `exp` claim if readable to warn 48 h before expiry).
  - `cli_agy`: checks auth status / lightweight probe (`agy` login status or test call; parses auth-required exit/stderr).
- **Periodic check:** when `adskip_ai_enabled == "1"`, check auth status at most once every **6 hours** (never on every `tick()`) to catch expiring logins ahead of time.
- **Limitation (explicit):** Only providers that expose token expiry metadata (e.g., OAuth JWT `exp`) can trigger `ai_adskip_auth_expiring` ahead of time; API keys and opaque tokens without expiry metadata alert on first `401`/`403` (`ai_adskip_auth_expired`).

### 5.5 Per-Service Token Limits and Usage Tracking

Each configured service in **Settings > AI services** has its own independent daily budget and hard per-call ceiling:

- **Configurable daily caps per service (default `0` = unlimited):**
  - `daily_tokens_in_limit`: default **`0`** (unlimited; user can set a daily cap such as `500,000` input tokens/day, roughly 15 to 20 hours of shows/sports at ~15k per 30-min show and ~80k per 4-hour game).
  - `daily_tokens_out_limit`: default **`0`** (unlimited; user can set a daily cap such as `50,000` output tokens/day; JSON break replies use ~150 to 300 tokens per call).
- **Hard per-call output ceiling:** every API request enforces `max_output_tokens = 1024` so a bad response can never stream thousands of garbage tokens.
- **Usage accounting (`ai_usage_daily` table, keyed by `(provider_id, day)` in server timezone):**
  - Reads exact reported input/output token counts from HTTP API responses (`usage` / `usageMetadata`) and CLI JSON output (`claude`, `codex`, `agy`).
  - When a provider omits token stats (such as some local Ollama models), falls back to a deterministic conservative estimate (`(w * h) / 750 + len(text) / 4`) so the cap still protects against loops.
- **Enforcement on cap hit:**
  - Checked before every vision call (`aiservices.check_budget(provider_id)`).
  - Once either limit is reached, CouchElephant stops calling that service until local midnight (or until the user raises the limit / clicks **Reset today's counter**), falls back cleanly to standard `comskip`, marks skipped recordings `ads_ai_state = 'failed'` (reason `"Daily token limit reached"`), and fires **one** once-only `ai_adskip_limit_<provider>` notice.
  - At local midnight (or cap raise), the limit clears automatically and any skipped recordings auto-backfill if `adskip_ai_auto_backfill_failed` is enabled.

## 6. Power-User AI Tools Web Terminal (`app/routes/aiterm.py`)

Reuses Paneopticon's `xterm.js` web-terminal pattern so power users can install, sign into, update, and repair `claude`, `codex`, and `agy` right from **Settings > AI services** (especially inside Docker where users do not want to `docker exec` by hand):

- **Endpoint:** `WebSocket /ws/settings/ai-terminal` (optional query `?preset=login_claude|login_codex|login_agy|shell`).
- **Security gates:**
  1. **Admin-only:** requires an authenticated **admin** web session whenever sign-in is enabled (rejects viewers and unauthenticated requests with `403`), plus strict same-origin `Origin` check. (When sign-in is disabled on a local-only server, behaves like the rest of `/settings` and rejects remote/non-same-origin requests.)
  2. **Disabled in demo mode (`403`)** and **never exposed to Apple TV / mobile `/api/tv/*` clients**.
  3. **Scoped non-root environment:** runs as the server's non-root user (`PUID`/`PGID` in Docker), rooted in `/data/ai` (Docker) or the user's home directory (native), with CouchElephant's unrelated secrets (`PLEX_TOKEN`, DB passwords) stripped from the child environment.
  4. **Resource caps:** at most 1 active terminal PTY server-wide; 10-minute idle timeout; immediate `SIGTERM` -> `SIGKILL` cleanup on WebSocket disconnect or server shutdown.
- **Preset helper buttons in the modal header:**
  - Opening from a service card can pre-run a normal helper action (**Sign in**, **Check status**, **Check version**) or open a clean bash prompt in `/data/ai` so the user can install, upgrade (`npm update`, official installer), paste OAuth codes, or troubleshoot if an upstream harness changes.
  - Clear one-line notice in the modal: *"Runs in CouchElephant's persistent `/data/ai` environment so installed tools and logins survive container updates."*
- **Platform support (my call):**
  - Linux and macOS (including Docker): Python stdlib `pty.openpty()` + `fcntl`/`termios` resize (`TIOCSWINSZ`).
  - Windows native server: shows the exact install/login command to run in the user's local terminal (Windows lacks `pty.openpty()`; avoids adding native ConPTY C dependencies to the Windows installer).
- **Frontend:**
  - Vendor `xterm.js` + `@xterm/addon-fit` (MIT license) under `app/static/vendor/xterm/` and credit in `THIRD_PARTY.md` (zero CDN calls).
  - When the user closes the modal (or clicks **Done & test**), automatically refreshes binary detection, auth status, and the live model catalog for the selected service.

## 7. Failure Handling, Circuit Breaker, and Once-Per-Issue Notifications

### 7.1 Health Notices (`app/health.py`)

Add three per-provider notice prefixes under `AI_ADSKIP_PREFIXES` (keyed by provider ID, matching the `SOURCE_SHORT_PREFIX` pattern already used in `health.py` and `notify.py`):

| Code pattern | Severity | When raised | When cleared |
| --- | --- | --- | --- |
| `ai_adskip_auth_expiring_<provider>` | `warn` | That provider's token/login expiry is within 48 hours | Fresh login / test succeeds with >48 h left, provider unassigned, or AI turned off |
| `ai_adskip_auth_expired_<provider>` | `bad` | That provider's auth is rejected (`401`/`403` or CLI logged out) | Fresh login / test succeeds, provider unassigned, or AI turned off |
| `ai_adskip_limit_<provider>` | `warn` | That provider hits its configured `daily_tokens_in_limit` or `daily_tokens_out_limit` | Midnight rollover, cap raised/reset, provider unassigned, or AI turned off |
| `ai_adskip_error_<provider>` | `warn` | Permanent config error (`400`/`404` bad model, missing binary) OR **2 consecutive recording failures** on that provider (timeout, quota, parse, network) | Any AI scan or Test connection on that provider succeeds, provider updated, or AI turned off |

Only providers currently assigned to Recorded (or Live when `adskip_ai_live == "1"`) raise health notices. All four notices clearly state that **CouchElephant is still running standard `comskip` in the meantime** and include a direct fix hint pointing to Settings.

### 7.2 Anti-Flood Guarantee (`app/notify.py`)

Add four catalog entries (`ai_adskip_auth_expiring`, `ai_adskip_auth_expired`, `ai_adskip_limit`, `ai_adskip_error`) to `FAULTS` (available in both Plex and non-Plex houses, matched by prefix just like `SOURCE_SHORT_PREFIX`) and mark them once-only:

```python
ONCE_ONLY_FAULT_PREFIXES = (
    health.AI_ADSKIP_AUTH_EXPIRING + "_",
    health.AI_ADSKIP_AUTH_EXPIRED + "_",
    health.AI_ADSKIP_LIMIT + "_",
    health.AI_ADSKIP_ERROR + "_",
)
```

Rules enforced in `notify._faults()`:

1. **Alert strictly once when an issue opens (`st is None`).**
2. **Never send `remind_hours` repeat reminders** for codes matching `ONCE_ONLY_FAULT_PREFIXES`.
3. **No flap-flooding:** a notice stays open across all subsequent failed recordings until an actual AI scan or `Test connection` succeeds on that provider (or the user turns AI off / unassigns it). Even if 20 recordings fail over a weekend, the user receives **1 notification total**.
4. **Cleared message (my call):** when an open AI notice resolves after a real recovery, clear `notify_state` silently without sending a second "Cleared" notification so a single issue truly produces at most 1 notification.

### 7.3 Per-Provider Circuit Breaker

- On `ai_adskip_auth_expired_<provider>` or permanent `config` error: **pause** only that provider (`ai_providers.paused_reason`) so CouchElephant stops making failing calls until the user signs in, saves new credentials, or clicks "Test connection". Standard `comskip` continues normally on every recording, and any other configured provider stays active.
- On transient errors (`network`, `quota`, `timeout`): exponential backoff (`5 min -> 30 min -> 2 h`) on that provider, pausing after 3 consecutive recording failures until the next 24-hour window or manual test/save.
- On recovery (fresh sign-in or passing **Test connection** on the Recorded provider): clear `paused_reason` and, if `adskip_ai_auto_backfill_failed == "1"`, automatically queue `ads_ai_state = 'failed'` recordings so shows that fell back to `comskip` during the outage get upgraded.

## 8. Database, Settings, and Secret Hygiene

### 8.1 Database Schema (Migrations in `app/db.py`)

- New table `ai_providers`:
  - `id TEXT PRIMARY KEY` (`anthropic`, `openai`, `gemini`, `openai_compat`, `cli_claude`, `cli_codex`, `cli_agy`)
  - `api_key TEXT NOT NULL DEFAULT ''`
  - `base_url TEXT NOT NULL DEFAULT ''`
  - `cli_path TEXT NOT NULL DEFAULT ''`
  - `daily_tokens_in_limit INTEGER NOT NULL DEFAULT 0` (`0` = unlimited)
  - `daily_tokens_out_limit INTEGER NOT NULL DEFAULT 0` (`0` = unlimited)
  - `models_json TEXT NOT NULL DEFAULT '[]'` (cached parsed model catalog `[{id, label, tier}]`)
  - `models_fetched_at INTEGER`
  - `auth_state TEXT NOT NULL DEFAULT ''` (`''`, `'ready'`, `'expiring'`, `'expired'`, `'missing'`, `'error'`)
  - `auth_checked_at INTEGER`
  - `auth_expires_at INTEGER`
  - `paused_reason TEXT NOT NULL DEFAULT ''`
  - `paused_until INTEGER`
  - `consecutive_fails INTEGER NOT NULL DEFAULT 0`
  - `updated_at INTEGER`
- New table `ai_usage_daily`:
  - `provider_id TEXT NOT NULL`
  - `day TEXT NOT NULL` (`YYYY-MM-DD` in server timezone)
  - `tokens_in INTEGER NOT NULL DEFAULT 0`
  - `tokens_out INTEGER NOT NULL DEFAULT 0`
  - `calls INTEGER NOT NULL DEFAULT 0`
  - `PRIMARY KEY (provider_id, day)`
- `recordings` columns:
  - `ads_ai_state TEXT` (`NULL` = eligible for AI, `'skipped'` = pre-existing recording before migration or AI disabled when finished, `'queued'` = manually or recovery-queued, `'done'`, `'failed'`)
  - `ads_ai_tried_at INTEGER`
  - `ads_ai_error TEXT` (short scrubbed reason, max 200 chars, for UI status only)
- `ad_breaks` column:
  - `source TEXT DEFAULT 'comskip'` (`'comskip'` or `'ai'`)
- New `settings` keys (all in `db.DEFAULTS`):
  - `adskip_ai_enabled`: `"0"` (OFF by default)
  - `adskip_ai_onboarded`: `"0"` (tracks whether initial backfill prompt was answered)
  - `adskip_ai_recorded_provider`: `""` (configured provider ID for finished recordings)
  - `adskip_ai_recorded_model`: `""` (empty = provider default)
  - `adskip_ai_live`: `"0"` (OFF by default)
  - `adskip_ai_live_provider`: `"same"` (`"same"` or any configured provider ID)
  - `adskip_ai_live_model`: `""` (empty = provider default or same as recorded)
  - `adskip_ai_auto_backfill_failed`: `"1"` (auto-queue failed recordings when AI recovers)

### 8.2 Settings UI (`app/templates/_settings.html` + `app/routes/settings.py`)

- Dedicated admin-only web routes (never exposed through `/api/tv/settings` or `settings.KEYS`, keeping API keys and CLI paths strictly server-side web-admin only):
  - `POST /settings/ai-services/{provider}` (save API key / base URL / CLI path, or disconnect a provider)
  - `POST /settings/ai-services/{provider}/test` (run live auth/vision probe, refresh model catalog, clear paused state, trigger failed-recording auto-backfill if enabled)
  - `POST /settings/ai-services/{provider}/models` (refresh cached model list on demand and return grouped tiers + recommended defaults)
  - `POST /settings/ai-ads` (commercial detection master toggle, recorded/live provider + model selection, auto-backfill toggle)
  - `POST /settings/ai-ads/backfill` (`scope=existing|failed`, queues matching recordings and marks `adskip_ai_onboarded = "1"`)
- **Dedicated top-level Settings section: `AI services` (`data-sec="ai"`):**
  - Added to the Settings nav bar alongside `Recording` and `Alerts` (zero Plex wording, `tests/test_plex_words.py` clean).
  - Shows all supported services (`Claude CLI`, `Codex CLI`, `AGY CLI`, `Anthropic API`, `OpenAI API`, `Google Gemini API`, `OpenAI-compatible / Ollama`) as independent cards, each with status badge (`Ready`, `Expiring soon`, `Expired`, `Limit reached`, `Not installed`), credentials/path controls, daily **Token in limit** and **Token out limit** fields (`0` = unlimited) with live today's counter and **Reset today** action, **Sign in** button (locked `xterm.js` modal for CLIs), **Test**, and **Refresh models** showing the parsed model count and recommended default.
  - Designed as a shared server service layer so future CouchElephant features can reuse the exact same configured accounts.
- **Commercial detection controls inside `Recording` (`data-sec="recording"`):**
  - Master toggle **"AI commercial detection"** (OFF by default; collapsed when off).
  - If no AI service is connected yet, shows an in-place **"Set up an AI service"** button that switches straight to the `AI services` tab in Settings.
  - **Model assignment:**
    - **Finished recordings:** Service dropdown (connected services) + tiered Model picker (`Recommended`, `Fast / lower cost`, `Flagship (higher cost)`, `Custom`) auto-defaulted to the parsed `balanced` model (never flagship).
    - **Still-airing / live recordings:** checkbox (OFF by default) + disclaimer *"Off by default to avoid constant token usage churn."* + Service dropdown (`Same as recorded` or any connected service) + tiered Model picker auto-defaulted to the parsed `fast` model (never flagship).
  - **Backfill section:**
    - On first enable when existing recordings are on disk (`adskip_ai_onboarded == "0"`), inline prompt asking whether to backfill those `N` existing recordings now (**Backfill existing recordings** / **Skip for now**).
    - **Automatically backfill failed recordings when AI recovers** toggle (default ON).
    - One-click **Backfill failed recordings (N)** and **Backfill existing recordings (N)** buttons whenever counts are non-zero.

### 8.3 Report Scrubbing (`app/reportscrub.py`)

- `SETTINGS_ALLOW`: add `adskip_ai_enabled`, `adskip_ai_live`, `adskip_ai_recorded_provider`, `adskip_ai_recorded_model`, `adskip_ai_live_provider`, `adskip_ai_live_model`, `adskip_ai_auto_backfill_failed`.
- `NEVER_SENT_PLAIN`: add `adskip_ai_onboarded`.
- `ai_providers` table secrets (`api_key`, `base_url`) are passed to the report scrubber's secret/host lists (just like `guide_sources` secrets in `SECRET_SOURCE_KEYS`) so no API key or private Ollama URL can ever leak into logs or issue reports.

## 9. Verification Plan

1. **Unit & API tests (`tests/test_adskip.py`, `tests/test_advision.py`, `tests/test_aiterm.py`):**
   - Baseline `merge_breaks` and `_store_live` overlap/shift tests (proving zero back-to-back duplicates).
   - Two-pass coarse sweep + cross-sheet stitching + 2 s edge snap + left/right expand loop using fake vision providers and synthetic generated JPEGs.
   - Sanity guardrails (>55% ad ratio rejected, bad JSON rejected, timeout rejected) preserving existing `comskip` breaks intact.
   - Circuit breaker pauses on `401`/`403` and resumes after test/save; backoff on `429`/timeout.
   - Strictly-once notification test: 10 consecutive failed recordings + advancing `now` past `remind_hours` -> **exactly 1 notification sent**.
   - AI tools PTY tests (`tests/test_aiterm.py`): demo mode rejected `403`, unauthenticated/non-admin rejected `403`, bad Origin rejected `403`, max-1-session guard enforced, persistent `/data/ai` env wired with CouchElephant secrets stripped, and child process cleanly reaped on disconnect.
   - Dynamic model parser (`tests/test_aimodels.py`): parses live `agy models`, Anthropic, OpenAI, Gemini, and Ollama catalogs; verifies flagship models (`fable`, `opus`, `neon`, `ultra`, `pro`, `xhigh`, `orchestrator`) are never auto-defaulted, newest mid-tier/fast versions win automatically, and all-unknown catalogs stay unselected rather than guessing a flagship.
   - `tests/test_reportscrub.py` and `tests/test_plex_words.py` pass cleanly.
2. **Real-recording validation (before deploy):**
   - Run the finished `advision` pipeline against saved Judge Judy `#268` and Chiefs `#139`/`#97` recordings (read-only) and verify break accuracy matches the spike (`<= 2 s` error, zero missed breaks, zero back-to-back duplicates).

## 10. Decisions Confirmed and Designer Calls

**Owner-confirmed:**
- Server-only (zero Apple app changes); OFF by default.
- Dedicated top-level **AI services** Settings section + reusable `app/aiservices.py` layer so other server features can share configured providers/models.
- Dynamic live model parsing (`app/aimodels.py`) with strict flagship exclusion (`fable`, `opus`, `neon`, `ultra`, `pro`, `xhigh`, `orchestrator` are never auto-defaulted, even as model names change).
- Multi-provider setup (users can configure/sign into all 3 CLIs and API providers side by side) with independent service + model pickers for **Finished recordings** vs **Still-airing / live**.
- Live AI OFF by default with a clear token-churn disclaimer; scoped to scheduled recordings (`kind = 'recording'`).
- Initial setup prompts to backfill existing recordings; Settings includes one-click **Backfill failed recordings** and **Backfill existing recordings** buttons, plus automatic backfill of failed recordings on recovery.
- Per-service daily **token-in** and **token-out** limits (default `0` = unlimited) with live daily usage counters, automatic fallback to `comskip`, and a single once-only notice if reached.
- Persistent `/data/ai` Docker environment (with `curl`, `bash`, `ca-certificates`, `nodejs`/`npm`) plus an admin-only `xterm.js` web terminal in **Settings > AI services** so power users can install, sign into, update, and repair `claude`, `codex`, and `agy` themselves without CouchElephant bundling those CLIs.
- Graceful fallback to `comskip` on any AI error; strictly once-per-issue notifications with zero alert floods.

**Designer calls remaining:**
1. **Two-pass pipeline over `comskip`-only refinement:** Pass 1 coarse sweep + Pass 2 fine 2 s snap catches breaks `comskip` completely misses (proven on Judge Judy `#268` and Prime TNF `#97`), while still folding `comskip` breaks in as candidates.
2. **Never block handover / include Plex recordings:** `handover.py` and `library.py` never wait on AI to start/finish (only wait a moment if `ffmpeg` is actively reading `broadcast.ts`), and `recorded_by = 'plex'` recordings are scanned from `plex_path` when readable.
3. **Baseline `comskip` merge gap = `20.0 s`:** merges mid-break promo splits without merging real game play or show segments.
4. **Silent clear on recovery:** once-only AI notices send 1 alert on open, 0 reminders, and clear silently on recovery (no second "Cleared" ping).
5. **Windows CLI terminal fallback:** the `xterm.js` web PTY runs on Linux/macOS/Docker via stdlib `pty`; Windows native server shows the install/login commands to run locally.
