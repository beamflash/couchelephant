# Large Guide Filtering, Paging, Jump, and Split Search Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver sub-50 ms server-side guide filtering (`Source`, dynamic `Category`, `Favorites`), 2D windowed paging, direct channel-number `Jump` with non-destructive temporary filter clear, and split `Channels` | `Programs` search across Web, Apple TV, iPhone, and iPad for 50 to 100,000 channels.

**Architecture:** Materialize channel browse metadata (`source_kind`, `playlist_id`, `group_title`, `active`, `shown`, `is_favorite`, `vcn_major`, `vcn_minor`), 11-bit EPG `genre_mask` + 24-hour `channel_genres`, and FTS5 tables (`channels_fts`, `programs_fts`) in SQLite. Expose keyset-paged `/api/tv/guide*` endpoints (`meta`, `groups`, paged `guide`, `jump`, `search`) and back Web, Apple TV, and iOS/iPadOS guides (plus Live TV Overlay and Multiview Picker) with a bounded 3-page (180-channel) x 2-chunk (12-hour) sliding window.

**Tech Stack:** Python 3.12, FastAPI, SQLite 3.45 (FTS5 `trigram` + `unicode61`, partial B-tree indexes), Jinja2 + Vanilla JS + CSS, SwiftUI (tvOS / iOS / iPadOS), pytest, Playwright, XCUITest.

**Spec:** `docs/specs/2026-12-04-large-guide-filters.md` (draft at `/home/tbird/.gemini/antigravity-cli/brain/186b8820-132f-4d6a-a0ab-21de1e8851eb/scratch/2026-12-04-large-guide-filters.md`; copied into `docs/specs/` on branch start after `1.5.56` ships).

## Global Constraints

- Equal responsiveness (< 50 ms warm server p95, < 250 KB per 60-ch 6-h page) for 50 OTA channels and 100,000 IPTV channels.
- Never ship the full channel list to a client; never use SQLite `OFFSET` on large pages; never run unindexed `LIKE '%...%'` or `json_each()` on hot guide/search routes.
- Clients hold at most 3 channel pages (180 channels) vertically x 2 time chunks (12 hours on TV, 8 hours on Web) horizontally to fit 40 to 80 MB future TV platforms (Roku, Fire TV, webOS, Android TV).
- Direct channel Jump lands the cursor on `channel-<vcn>` without tuning live TV; if active filters hide the channel, clear filters temporarily without overwriting saved defaults and show a one-click restore pill.
- Legacy unpaged `GET /api/tv/guide` (no pagination/filter params) and `GET /api/tv/search` remain compatible with older Apple builds, with a 500-channel safety cap (Favorites and Antenna first).
- US spelling everywhere (`tests/test_us_spelling.py`), zero em dashes, zero emoji, no AI attribution in commits, and standalone free DVR positioning (Plex optional).

## Review Focus

1. **Special-character, duplicate, and empty `group-title` values** (`"US | Sports & News"`, quotes, Unicode, `NULL`/`""`, duplicate names across playlists): must round-trip cleanly through URL/SQL, merge under `Source = All`, and keep Antenna `NULL` rows out of IPTV `"__ungrouped__"` (pinned in Tasks 1 and 3).
2. **Stale / out-of-order HTTP responses on rapid filter, scroll, or Jump actions:** clients must cancel/discard responses whose `requestEpoch` / `AbortController` no longer matches current state (pinned in Tasks 5 and 6).
3. **Jump edge cases (`shown = 0` hidden/disabled channel, `"4"` -> `"4.1"` shorthand, missing `"99999"`):** hidden channels must return `404` (never leak), `"4"` maps to `"4.1"` only if `"4"` does not exist, and `404` leaves the Jump sheet open without clearing active filters (pinned in Tasks 3, 5, and 7).
4. **FTS5-hostile search inputs (`"A&E"`, `"C++"`, `"NOT"`, `"OR"`, `'"unclosed'`, `"*"`, 1-2 char `"FX"` / `"4"`):** query builder must sanitize tokens so SQLite never raises `OperationalError`, and 1-2 char queries must use B-tree prefix/exact indexes (pinned in Task 4).
5. **Playlist refresh / channel deletion across active cursors:** bulk sync must use set-based SQL (no per-row `_in_use` N+1) and a keyset cursor whose anchor channel was just deleted must advance cleanly to the next keyset row without returning a false empty page (pinned in Tasks 2 and 3).

---

### Task 1: Materialized Channel Columns, Genre Bitmask, FTS5 Tables, and Browse Indexes

**Files:**
- Create: `app/guides/index.py`
- Modify: `app/db.py:25-95`, `app/db.py:691-917`
- Modify: `app/guides/__init__.py:25-66`
- Test: `tests/test_guide_index.py`

**Interfaces:**
- Consumes: `app/db.py` (`SCHEMA`, `MIGRATIONS`, `tx`, `connect`, `ulower`)
- Produces (`app/guides/index.py`):
  - `CURATED_GENRES: tuple[tuple[int, str], ...]` (11 bits: `1=Sports`, `2=News`, `4=Movies`, `8=Kids`, `16=Comedy`, `32=Drama`, `64=Documentary`, `128=Reality`, `256=Sci-Fi`, `512=Music`, `1024=Talk`)
  - `GENRE_BIT_BY_NAME: dict[str, int]`
  - `parse_vcn(vcn: str) -> tuple[int, int]`
  - `normalize_genre_mask(genres, section: str = "", ptype: str = "") -> int`
  - `sync_channel_metadata(conn, vcns: list[str] | None = None) -> None`
  - `rebuild_channel_genres(conn, now: int | None = None) -> None`
  - `rebuild_channels_fts(conn) -> None`
  - `rebuild_programs_fts(conn) -> None`
  - `bump_meta_version() -> int`
  - `meta_version() -> int`

- [ ] **Step 1: Write failing tests in `tests/test_guide_index.py`**

```python
def test_parse_vcn_orders_subchannels_and_non_numeric():
    assert parse_vcn("4.2") < parse_vcn("4.10")
    assert parse_vcn("1001") == (1001, 0)
    assert parse_vcn("ABC") == (999999999, 0)

def test_normalize_genre_mask_maps_all_11_curated_genres():
    assert normalize_genre_mask(["NFL Football"], section="sports") & 1
    assert normalize_genre_mask(["Weather", "Newsmagazine"]) & 2
    assert normalize_genre_mask([], ptype="movie") & 4
    assert normalize_genre_mask(["Science Fiction", "Comedy"]) == (256 | 16)

def test_sync_channel_metadata_populates_source_group_shown_and_favorites(tmp_db):
    # Verify antenna vs m3u, hidden=1 -> shown=0, disabled playlist -> active=0/shown=0,
    # favorite_channels -> is_favorite=1, and special-char group_title preserved.

def test_rebuild_channel_genres_and_fts_populate_indexes(tmp_db):
    # Verify 24h channel_genres excludes >24h airings, channels_fts matches trigram "HBO"
    # inside "US|HBO-East", programs_fts folds diacritics ("muller" -> "MÜLLER").
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_guide_index.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.guides.index'`.

- [ ] **Step 3: Add schema migrations, partial browse indexes, `channel_genres`, and FTS5 tables in `app/db.py` and implement `app/guides/index.py`**

Add the 8 `channels` columns (`source_kind`, `playlist_id`, `group_title`, `active`, `shown`, `is_favorite`, `vcn_major`, `vcn_minor`), `programs.genre_mask`, `airings.genre_mask`, `channel_genres` (`WITHOUT ROWID`), `channels_fts` (`trigram`), `programs_fts` (`unicode61 remove_diacritics 2`), and the 9 indexes from Spec Section 5 (`idx_channels_shown_order`, `idx_channels_source_order`, `idx_channels_group_order`, `idx_channels_all_group_order`, `idx_channels_fav_order`, `idx_channels_meta_counts`, `idx_channels_callsign_lower`, `idx_airings_ch_window`, `idx_airings_ends_at`). Run one-time backfill in `db.init()` when `channels` has rows with default `vcn_major = 999999999` or empty `channels_fts`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_guide_index.py -v`
Expected: PASS (4/4).

- [ ] **Step 5: Commit**

```bash
git add app/db.py app/guides/__init__.py app/guides/index.py tests/test_guide_index.py
git commit -m "Guide index: materialize channel columns, genre bitmask, and FTS5 tables"
```

---

### Task 2: Bulk Sync, Playlist, Favorites, and Settings Index Maintenance

**Files:**
- Modify: `app/playlist.py:348-453`
- Modify: `app/tunerbox.py:546-568`
- Modify: `app/sync.py:61-210`, `app/sync.py:1163-1263`
- Modify: `app/guides/xmltv.py:161-317`
- Modify: `app/guides/sd.py:170-191`, `app/guides/sd.py:438-556`
- Modify: `app/purge.py:286-310`
- Modify: `app/routes/settings.py:768-1142`
- Modify: `app/routes/tv.py:1006-1021`
- Test: `tests/test_guide_sync_index.py`

**Interfaces:**
- Consumes: `app/guides/index.py` (`parse_vcn`, `normalize_genre_mask`, `sync_channel_metadata`, `rebuild_channel_genres`, `rebuild_channels_fts`, `rebuild_programs_fts`, `bump_meta_version`)
- Produces: Every write path (`playlist.refresh`, `tunerbox.sync_channels`, `sync.sync_guide`, `xmltv._write`/`tidy`, `sd._airings`/`_tidy`, `purge.purge_playlist`, `settings.channel_edit`/`playlist_*`, `tv.favorites_add|remove`) leaves materialized columns, `genre_mask`, `channel_genres`, FTS5 tables, and `meta_version()` consistent.

- [ ] **Step 1: Write failing tests in `tests/test_guide_sync_index.py`**

```python
def test_playlist_refresh_and_group_toggle_update_materialized_columns_and_fts(tmp_db):
    # Refresh playlist with 600 entries (> BIG_PLAYLIST) across groups, enable one group,
    # assert shown=1 only for enabled group, vcn_major/minor populated, channels_fts updated,
    # and meta_version incremented.

def test_bulk_purge_playlist_uses_set_based_in_use_check(tmp_db):
    # Purge playlist with 200 channels where 2 have active passes/recordings; verify only
    # unused channels are removed and materialized metadata + FTS stay clean.

def test_favorites_and_channel_hide_sync_channels_table(tmp_db):
    # POST /api/tv/favorites/add|remove and POST /api/channels/{vcn} hidden=1 update
    # channels.is_favorite, channels.shown, and meta_version in same transaction.

def test_guide_sync_writes_genre_mask_and_rebuilds_channel_genres_and_programs_fts(tmp_db):
    # XMLTV / Plex sync populates programs.genre_mask, airings.genre_mask, channel_genres,
    # and programs_fts cleanly.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_guide_sync_index.py -v`
Expected: FAIL (materialized columns and FTS not updated by sync/playlist/favorite routes).

- [ ] **Step 3: Wire bulk maintenance into sync, playlist, purge, settings, and favorites**

Replace per-row `_in_use(c, vcn)` loops in `playlist._write_channels()` and `purge.purge_playlist()` with set-based SQL (`TEMP TABLE` or `IN`/`LEFT JOIN`) when >50 channels change. Write `genre_mask` on program/airing upserts and call `rebuild_channel_genres` + `rebuild_programs_fts` once at the end of guide syncs; call `sync_channel_metadata` + `rebuild_channels_fts` + `bump_meta_version` after playlist refresh/edit (including `playlist_edit` toggling `enabled` or renaming `name`), group toggle, delete, tuner sync, and channel hide/edit. Update `channels.is_favorite` alongside `favorite_channels` in `favorites_add`, `favorites_remove`, and `channel_edit`.

- [ ] **Step 4: Run tests and existing sync/playlist suites**

Run: `pytest tests/test_guide_sync_index.py tests/test_playlist.py tests/test_xmltv.py tests/test_purge.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/playlist.py app/tunerbox.py app/sync.py app/guides/xmltv.py app/guides/sd.py app/purge.py app/routes/settings.py app/routes/tv.py tests/test_guide_sync_index.py
git commit -m "Guide sync: maintain materialized columns, genre index, and FTS in bulk"
```

---

### Task 3: Server Guide Meta, Groups, Keyset Paginated Guide, and Jump Endpoints

**Files:**
- Create: `app/guides/query.py`
- Modify: `app/routes/tv.py:895-960`
- Modify: `app/routes/guide.py:127-238`
- Modify: `app/filters.py:86-148`
- Test: `tests/test_guide_api.py`

**Interfaces:**
- Consumes: `app/guides/index.py` (`CURATED_GENRES`, `GENRE_BIT_BY_NAME`, `parse_vcn`, `meta_version`)
- Produces (`app/guides/query.py` + `app/routes/tv.py`):
  - `GET /api/tv/guide/meta?source=...` -> `{ok, version, guide_start, guide_end, favorites_count, total_channels, sources, curated_genres, groups, groups_truncated}` (cached by `(meta_version, source)`; `groups` deduplicated across playlists when `source=all`; `"__ungrouped__"` strictly `source_kind='m3u'`; `groups` capped at 250 for `all` / 500 for single playlist).
  - `GET /api/tv/guide/groups?source=...&q=...&limit=100` -> `{ok, groups, total, truncated}`.
  - `GET /api/tv/guide` (paginated when `paged=1` or any of `limit`, `cursor`, `anchor`, `vcns`, `source`, `category`, `category_kind`, `favorites` is passed):
    - Keyset `(vcn_major, vcn_minor, vcn)` cursor `"major:minor:vcn"`, `direction=after|before|around`, `limit` 1..100 (default 60), `vcns` (up to 60 VCNs for horizontal time-chunk fetch), `start`, `hours` 1..24 (default 6).
    - `applied_filter` with `fallback_applied: bool` when saved playlist/group no longer exists.
    - Legacy unpaged mode (only `hours` / `tab`) capped at `500` channels (Favorites first, then Antenna, then lowest VCN).
  - `GET /api/tv/guide/jump?vcn=...&source=...&category=...&category_kind=...&favorites=...&start=...&hours=6&limit=60` -> `200 {ok, target_vcn, filter_cleared, cleared_reason, window}` or `404 {ok: false, error}`.
  - Removes the unbounded `Channels` group from `app/filters.py:facets()`, switches `HIDDEN_CH` / `ON_SHOWN_CHANNEL` to use indexed `channels.shown = 1`, and defers `/api/facets` fetch on Web until the secondary `Filters` button is opened.

- [ ] **Step 1: Write failing API contract tests in `tests/test_guide_api.py`**

```python
def test_guide_meta_counts_dedupes_duplicate_groups_and_excludes_antenna_from_ungrouped(client, seed_guide):
    # Two playlists sharing "US | Sports & News" + empty group_title + Antenna channels.
    # Assert source=all merges counts, omits Antenna from __ungrouped__, and source=m3u:<id> scopes.

def test_guide_keyset_pagination_after_before_and_deleted_cursor_recovery(client, seed_guide):
    # Verify ordering 4.1 < 4.2 < 4.10 < 1001, zero duplicates/gaps across after & before,
    # and deleting the cursor channel mid-browse still advances cleanly to the next row.

def test_guide_curated_genre_uses_24h_channel_genres_and_returns_full_row_programs(client, seed_guide):
    # Verify Sports filter includes XMLTV IPTV + Antenna channels carrying Sports in 24h,
    # returns all programs in [start, end) without blank gaps, and marks matches_category.

def test_guide_vcns_horizontal_chunk_and_stale_filter_fallback(client, seed_guide):
    # Verify vcns= (capped at 60) returns time chunk for exact channels; deleted playlist
    # m3u:999 returns fallback_applied=True and All results (200, never 500/404).

def test_guide_jump_exact_shorthand_hidden_404_and_temporary_filter_clear(client, seed_guide):
    # Verify "4" -> "4.1" shorthand, shown=0 returns 404, missing "99999" returns 404,
    # hidden-by-filter channel returns filter_cleared=True with window centered on target.

def test_legacy_unpaged_tv_guide_enforces_500_channel_cap(client, seed_600_channels):
    # Legacy GET /api/tv/guide?hours=6 returns <= 500 channels with Favorites & Antenna first.
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_guide_api.py -v`
Expected: FAIL (404 on `/api/tv/guide/meta`, `/api/tv/guide/groups`, `/api/tv/guide/jump`).

- [ ] **Step 3: Implement `app/guides/query.py` and wire routes in `app/routes/tv.py`, `app/routes/guide.py`, and `app/filters.py`**

Implement keyset window query builder (`fetch_page`, `fetch_around`, `fetch_vcns`, `get_meta`, `search_groups`, `jump_to_channel`) with strict `WHERE shown = 1` predicates matching the partial indexes in Task 1. Compute `guide_start`/`guide_end` via separate scalar subqueries (`SELECT (SELECT MIN(begins_at) FROM airings), (SELECT MAX(ends_at) FROM airings)`) so SQLite uses B-tree index endpoints instead of scanning 1.6M rows. Avoid N+1 `_channel()` calls by hydrating channel dicts from the single page query. Keep `/api/grid` delegating to the same query builder for compatibility.

- [ ] **Step 4: Run tests and existing guide/tv suites**

Run: `pytest tests/test_guide_api.py tests/test_tv.py tests/test_guide.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/guides/query.py app/routes/tv.py app/routes/guide.py app/filters.py tests/test_guide_api.py
git commit -m "Guide API: add meta, groups, keyset-paged guide, and jump endpoints"
```

---

### Task 4: Split Search Endpoint (`Channels` | `Programs`) and 100,000-Channel Benchmark

**Files:**
- Create: `app/guides/search.py`
- Modify: `app/routes/tv.py:962-986`
- Test: `tests/test_guide_search.py`
- Test: `tests/test_guide_scale.py`

**Interfaces:**
- Consumes: `app/guides/index.py`, `app/guides/query.py` (filter resolution + channel hydration)
- Produces (`app/guides/search.py` + `app/routes/tv.py`):
  - `sanitize_fts_query(q: str) -> str`
  - `GET /api/tv/guide/search?q=...&source=...&category=...&category_kind=...&favorites=...&scope=filtered|all&ch_limit=50&ch_offset=0&prog_limit=50&prog_offset=0`
    -> `{ok, q, scope, default_tab, channels_count, programs_count, recordings_count, programs_total, channels_has_more, programs_has_more, channels, airings, recordings}`
  - Updates legacy `GET /api/tv/search` to call FTS5 under the hood while preserving its response schema.

- [ ] **Step 1: Write failing search and scale tests**

In `tests/test_guide_search.py`:
```python
def test_split_search_defaults_to_channels_when_channel_matches_else_programs(client, seed_search):
    # "hbo" matches "US|HBO-East" (trigram) -> default_tab="channels", channels_count>=1.
    # "jeopardy" matches airings only -> default_tab="programs", channels_count==0.

def test_split_search_sanitizes_hostile_fts_queries_and_short_queries(client, seed_search):
    # Test "A&E", "C++", "NOT", "OR", '"unclosed', "*", "FX", "4" -> all 200, no SQL errors.

def test_split_search_scope_filtered_keeps_recordings_unscoped_and_totals_match(client, seed_search):
    # Verify channels & airings honor source/category/favorites, recordings remain unscoped,
    # programs_total == programs_count + recordings_count, and scope=all searches everything.
```

In `tests/test_guide_scale.py`:
- Seed 100,000 active IPTV channels (400 groups, 3 playlists) + 20,000 disabled channels + 50 Antenna channels + 300,000 programs + 1,600,000 airings in a temp SQLite DB (fixture scoped per module, built via bulk `executemany`).
- Assert `EXPLAIN QUERY PLAN` contains zero full `SCAN channels`, zero full `SCAN airings`, and zero `USE TEMP B-TREE FOR ORDER BY` across `meta`, `guide` (page 1, cursor at VCN 95000, Source, Group, Curated Genre incl. 0-match, Favorites), `jump`, and `search` (`Channels` & `Programs`).
- Assert warm wall-clock latency `< 50 ms` for every interactive endpoint and `< 250 KB` JSON payload for a 60-channel 6-hour page.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_guide_search.py -v`
Expected: FAIL (404 on `/api/tv/guide/search`).

- [ ] **Step 3: Implement `app/guides/search.py` and wire `/api/tv/guide/search` + `/api/tv/search` in `app/routes/tv.py`**

Use `channels_fts` (`trigram`) for `len(q) >= 3`, and B-tree exact `vcn`/`vcn_major` + `ulower(call_sign) >= ? AND ulower(call_sign) < ?` range scan for `len(q) < 3`. Rank exact `vcn` -> `vcn` prefix -> exact `call_sign` -> `call_sign`/`title` prefix -> remaining FTS matches ordered by `(vcn_major, vcn_minor, vcn)`. Use `programs_fts` (`unicode61`) with sanitized `"token"*` `AND`-joined query joined to `airings.ends_at > now` via `idx_airings_program`. Cap count queries cleanly at 1,000 (`LIMIT 1001` subquery) so even massive matches finish under 35 ms.

- [ ] **Step 4: Run search and 100,000-channel scale benchmark**

Run: `pytest tests/test_guide_search.py tests/test_guide_scale.py -v`
Expected: PASS (all query plans indexed, all warm latencies < 50 ms, 60-ch payload < 250 KB).

- [ ] **Step 5: Commit**

```bash
git add app/guides/search.py app/routes/tv.py tests/test_guide_search.py tests/test_guide_scale.py
git commit -m "Guide search: add FTS5 split search and 100k-channel scale benchmark"
```

---

### Task 5: Web Guide Filter Bar, 2D Sliding Grid, Jump Popover, Split Search, and Overlay

**Files:**
- Create: `app/static/js/guide.js`
- Modify: `app/templates/guide.html:50-806`
- Modify: `app/static/css/app.css:757-790`, `app/static/css/app.css:1209-1231`
- Modify: `tests/ui/test_guide_tabs.py`
- Modify: `tests/ui/test_player_guide.py`
- Create: `tests/ui/test_guide_large.py`

**Interfaces:**
- Consumes: `/api/tv/guide/meta`, `/api/tv/guide/groups`, `/api/tv/guide`, `/api/tv/guide/jump`, `/api/tv/guide/search`.
- Produces:
  - Top bar DOM controls: `#g-source` (Source dropdown), `#g-category` (adaptive Category dropdown with `#g-category-search` when >15 items), `#g-favorites` (Favorites toggle), `#g-jump` (Jump button + `#g-jump-pop` numeric popover, `#` / `g` keyboard shortcuts), `#g-restore-pill` (non-blocking restore pill on temporary clear), `#sbinput` + split search tabs `#search-tab-channels` (`Channels (N)`) and `#search-tab-programs` (`Programs (M)`) with `#search-all-btn`.
  - `localStorage` key `ce.guide.filter.v1` (`{ source, category, categoryKind, favorites }`), bypassed (ephemeral) when `body.guideoverlay` (`?overlay=1`).

- [ ] **Step 1: Write/update Playwright UI tests in `tests/ui/test_guide_large.py` and `tests/ui/test_guide_tabs.py`**

Test:
- Source dropdown (`All`, `Antenna`, IPTV playlists with counts) swaps Category between curated genres and playlist `group-title` groups (including searching >15 groups).
- Favorites composes with Source and Category, persists across `page.reload()`, and falls back cleanly to `All` when a saved playlist is removed.
- Jump popover lands cursor/highlight on `channel-<vcn>` without starting live playback; when hidden by filter, shows `#g-restore-pill`, restores saved filter in one click, and never overwrites `localStorage`; invalid channel keeps popover open with inline error.
- Rapid filter switching cancels/ignores stale in-flight fetches (`AbortController` / epoch counter).
- Split search renders `Channels (N)` and `Programs (M)` tabs, auto-selects `Channels` when `N > 0` and `Programs` when `N == 0`, and offers `"Search all channels"` when scoped filter yields 0 results.
- Live TV overlay (`/guide?overlay=1`) shows the compact filter bar + Jump, stays ephemeral (never mutates `localStorage`), and keeps existing live tune behavior.

- [ ] **Step 2: Run Playwright tests to verify they fail**

Run: `pytest tests/ui/test_guide_large.py -v`
Expected: FAIL (missing `#g-source`, `#g-category`, `#g-jump`, split search tabs).

- [ ] **Step 3: Extract `app/static/js/guide.js` and update `app/templates/guide.html` and `app/static/css/app.css`**

Implement the 2D sliding window (max 3 pages / 180 channels vertically x max 2 chunks / 8 hours horizontally, trimming off-screen DOM rows cleanly and preserving scroll offset), `AbortController` + monotonic epoch cancellation, adaptive searchable Category popover, Jump popover, restore pill, split search tabs, and compact overlay bar (removing `.filterbar` from `body.guideoverlay` `display:none`).

- [ ] **Step 4: Run all guide and player Playwright suites**

Run: `pytest tests/ui/test_guide_large.py tests/ui/test_guide_tabs.py tests/ui/test_guide.py tests/ui/test_player_guide.py tests/ui/test_no_guide_channel.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/static/js/guide.js app/templates/guide.html app/static/css/app.css tests/ui/test_guide_large.py tests/ui/test_guide_tabs.py tests/ui/test_player_guide.py
git commit -m "Web guide: add Source/Category/Favorites bar, 2D paging, Jump, and split search"
```

---

### Task 6: Apple Shared Models, PagedGuideModel State Machine, and Persistence

**Files (in `clients/apple/`):**
- Modify: `Shared/Models.swift:172-270`
- Create: `Shared/GuideStore.swift`
- Modify: `Shared/Hub.swift:33-140`, `Shared/Hub.swift:591-636`
- Create: `UnitTests/GuideStoreUnitTests.swift`

**Interfaces:**
- Consumes: `Server.send(...)` in `Shared/Server.swift`, `/api/tv/guide/*` JSON contracts from Tasks 3-4.
- Produces (`Shared/GuideStore.swift` & `Shared/Models.swift`):
  - `GuideFilter: Codable, Equatable` (`source`, `category`, `categoryKind`, `favorites`) persisted in `UserDefaults` under `"ce.guide.filter.<serverInstallId>"`.
  - `GuideMeta`, `GuideSourceOption`, `GuideGenreOption`, `GuideGroupOption`, `GuidePage`, `GuideJumpReply`, `GuideSplitSearch`, `GuideSearchChannel`.
  - `@MainActor @Observable final class PagedGuideModel` with `persistsFilter: Bool`, `maxChannels = 180` (3 pages of 60), `maxHours = 12` (2 chunks of 6h), `loadInitial()`, `applyFilter(_:)`, `loadNextPage()`, `loadPrevPage()`, `loadNextTimeChunk()`, `loadPrevTimeChunk()`, `jump(vcn:) async -> Result<String, String>`, `restoreSavedFilter()`, `search(_ q: String, scope: String) async throws -> GuideSplitSearch`.
  - `Hub.guideStore` (persisted main Guide tab) + factory `Hub.makeOverlayGuideStore()` (`persistsFilter: false`, starts from `savedFilter`).

- [ ] **Step 1: Write unit tests in `clients/apple/UnitTests/GuideStoreUnitTests.swift`**

Test:
- 3-page (180 ch) vertical eviction updates `prevCursor`/`nextCursor` and `hasPrev`/`hasNext`.
- 2-chunk (12h) horizontal eviction drops oldest 6-hour chunk and ensures subsequent vertical page fetches only request the active `[startTs, endTs)` window.
- Stale in-flight response from older `requestEpoch` is discarded.
- `jump(vcn:)` with `filter_cleared == true` sets `filterTemporarilyCleared = true` without modifying `UserDefaults`; `restoreSavedFilter()` restores `savedFilter`.
- `fallback_applied == true` updates persisted `savedFilter` to server's `applied_filter`.
- Overlay store (`persistsFilter: false`) never writes to `UserDefaults` on filter change.

- [ ] **Step 2: Implement `Shared/Models.swift`, `Shared/GuideStore.swift`, and `Shared/Hub.swift` updates**

Keep `Guide` struct decodable for any existing helper/test call sites while moving Guide tab, Live Overlay, and Multiview Picker to `PagedGuideModel`.

- [ ] **Step 3: Run unit tests on `funtimes` macOS VM**

Run: `ios-run` unit test target for `GuideStoreUnitTests` and `MultiviewRulesUnitTests`.
Expected: PASS.

- [ ] **Step 4: Commit in `clients/apple`**

```bash
git -C clients/apple add Shared/Models.swift Shared/GuideStore.swift Shared/Hub.swift UnitTests/GuideStoreUnitTests.swift
git -C clients/apple commit -m "Apple shared: add PagedGuideModel, 2D eviction, Jump state, and split search models"
```

---

### Task 7: Apple TV Guide Bar, On-Screen Jump Pad, Split Search, Live Overlay, and Multiview Picker

**Files (in `clients/apple/`):**
- Create: `TV/GuideFilterBar.swift`
- Create: `TV/JumpPadSheet.swift`
- Modify: `TV/GuideView.swift:8-220`, `TV/GuideView.swift:380-490`, `TV/GuideView.swift:835-880`
- Modify: `Shared/PlayerView.swift:1722-1792` (`GuideOverlay`)
- Modify: `Shared/MultiviewScreen.swift:481-519` (`MultiviewPicker`)
- Modify: `UITests/TV/TVTests.swift:445-630`
- Modify: `UITests/TV/MultiviewTVTests.swift:170-320`
- Modify: `UITests/Shared/TestServer.swift` (and `scripts/apple_test_server.py` if adding multi-source IPTV group seed fixtures for XCUITests)

**Interfaces:**
- Consumes: `Hub.guideStore`, `Hub.makeOverlayGuideStore()`, `PagedGuideModel`.
- Produces:
  - `.focusSection()` filter bar above `GuideGrid`: `guideSourceButton`, `guideCategoryButton`, `guideFavoritesButton`, `guideJumpButton`, `guideSearchButton`, plus non-blocking `guideRestoreFilterButton` pill.
  - `JumpPadSheet` modal driven purely by 5-way D-pad (`0`-`9`, `.`, `Backspace`, `Clear`, `Go`, `Cancel`, inline error on `404`), landing focus on `channel-<target_vcn>` without calling `hub.watch(...)`.
  - `GuideSearchScreen` with `Channels (N)` and `Programs (M)` tabs (`searchTab-channels`, `searchTab-programs`), auto-selecting `Channels` when `N > 0`, and channel rows offering `"Watch live"` and `"Show in guide"`.
  - `GuideOverlay` and `MultiviewPicker` backed by ephemeral `PagedGuideModel` anchored on live/selected channel, with compact `Source`, `Category`, `Favorites`, `Jump` controls (no system-keyboard Search).

- [ ] **Step 1: Implement `TV/GuideFilterBar.swift`, `TV/JumpPadSheet.swift`, and update `TV/GuideView.swift`, `Shared/PlayerView.swift`, and `Shared/MultiviewScreen.swift`**

Note tvOS gotcha from 1.5.56: avoid nested tvOS `Picker` widgets that blank screens; use clean sheet lists (`Button` rows + search field for >15 groups) so D-pad focus stays predictable. Trigger `loadNextPage()` / `loadPrevPage()` when focused row comes within 15 rows of top/bottom edge, and `loadNextTimeChunk()` when focus approaches within 2h of `endTs`.

- [ ] **Step 2: Update Apple TV XCUITests (`TVTests.swift`, `MultiviewTVTests.swift`)**

Verify:
- Source, adaptive Category (searchable IPTV groups), Favorites composition, and persistence across app terminate/relaunch.
- D-pad-only Jump pad (`XCUIRemote.shared`) landing focus on `channel-<vcn>` with `playing == nil`, temporary clear pill, and one-click restore; 404 keeps Jump pad open.
- Split search tabs `Channels (N)` / `Programs (M)` with automatic default selection.
- Sliding-window vertical paging across page boundaries without losing focus.
- Live TV Overlay and Multiview Picker filter + Jump smoke tests (ephemeral state).

- [ ] **Step 3: Run Apple TV XCUITests on `funtimes`**

Run: `ios-run` for `TVTests`, `GuideCursorTests`, and `MultiviewTVTests`.
Expected: PASS.

- [ ] **Step 4: Commit in `clients/apple`**

```bash
git -C clients/apple add TV/GuideFilterBar.swift TV/JumpPadSheet.swift TV/GuideView.swift Shared/PlayerView.swift Shared/MultiviewScreen.swift UITests/TV/TVTests.swift UITests/TV/MultiviewTVTests.swift UITests/Shared/TestServer.swift
git -C clients/apple commit -m "Apple TV: add Source/Category/Favorites bar, D-pad Jump pad, split search, and paged overlays"
```

---

### Task 8: Apple iPhone & iPad Guide Bar, Jump Sheet, Split Search, and Overlays

**Files (in `clients/apple/`):**
- Create: `Phone/GuideFilterBar.swift`
- Modify: `Phone/GuideView.swift:7-290`, `Phone/GuideView.swift:550-594`
- Modify: `UITests/Phone/PhoneTests.swift:69-210`
- Modify: `UITests/Phone/MultiviewTests.swift:135-205`

**Interfaces:**
- Consumes: `Hub.guideStore`, `Hub.makeOverlayGuideStore()`, `PagedGuideModel`.
- Produces: Touch filter bar (Source sheet, adaptive searchable Category sheet, Favorites toggle, numeric Jump sheet with decimal pad + inline 404 error, restore-filter pill) and split `Channels (N)` | `Programs (M)` search results on iPhone and iPad.

- [ ] **Step 1: Implement `Phone/GuideFilterBar.swift` and update `Phone/GuideView.swift`**

Wire the shared 2D sliding window, `GuideFilterBar`, numeric Jump sheet landing scroll + highlight on `channel-<vcn>` without tuning live TV, restore-filter pill, and split `Channels` | `Programs` search results.

- [ ] **Step 2: Update iOS/iPadOS XCUITests (`PhoneTests.swift`, `MultiviewTests.swift`)**

Verify Source/Category/Favorites composition & relaunch persistence, Jump + restore pill, split search tabs & counts, and iPad Multiview Picker compact filter bar.

- [ ] **Step 3: Run iPhone & iPad XCUITests on `funtimes`**

Run: `ios-run` for `PhoneTests` and `MultiviewTests`.
Expected: PASS.

- [ ] **Step 4: Commit in `clients/apple`**

```bash
git -C clients/apple add Phone/GuideFilterBar.swift Phone/GuideView.swift UITests/Phone/PhoneTests.swift UITests/Phone/MultiviewTests.swift
git -C clients/apple commit -m "Apple iOS/iPadOS: add Source/Category/Favorites bar, Jump sheet, and split search"
```

---

### Task 9: Documentation, Wiki, and Full End-to-End Verification

**Files:**
- Copy spec: `docs/specs/2026-12-04-large-guide-filters.md`
- Copy plan: `docs/plans/2026-12-04-large-guide-filters.md`
- Modify: `docs/API.md`, `docs/DATA.md`, `docs/ARCHITECTURE.md`, `CHANGELOG.md`
- Modify: `ce-wiki-pages/` (guide & search sections, `Changelog.md`)

- [ ] **Step 1: Update server docs (`docs/API.md`, `docs/DATA.md`, `docs/ARCHITECTURE.md`) and wiki pages**

Document `/api/tv/guide/meta`, `/api/tv/guide/groups`, paginated `/api/tv/guide`, `/api/tv/guide/jump`, `/api/tv/guide/search`, the materialized columns/FTS5 tables, and the client filter/Jump/split-search UX in plain US English with zero em dashes and zero emoji.

- [ ] **Step 2: Run full verification across server, scale benchmark, Web UI, spelling, wiki, and Apple suites**

Run:
- `ruff check app tests scripts`
- `flock ~/.cache/ce-pytest.lock sg docker -c scripts/test.sh`
- `pytest tests/test_guide_scale.py -v`
- `CE_WIKI_DIR=/home/tbird/gitrepos/ce-wiki-pages pytest tests/test_wiki_build.py tests/test_us_spelling.py -v`
- Full Apple TV + iPhone/iPad XCUITests on `funtimes`

Expected: All pass with 0 failures and 0 warnings.

- [ ] **Step 3: Commit docs and verify clean worktrees**

```bash
git add docs/ CHANGELOG.md
git commit -m "Docs: Large Guide filtering, paging, Jump, and split search"
```
