# CouchElephant Large Guide Filtering, Paging, Jump, and Split Search Design

Date: 2026-12-04
Status: Draft design for review (no code changes made)

## 1. Intent and Why This Change Is Needed

CouchElephant currently builds the TV guide by loading every visible channel and 24 hours of airings into a single payload (`GET /api/tv/guide` in `app/routes/tv.py`), sorting and grouping rows in Python, and shipping the entire graph to the client (`Hub.guide` in `clients/apple/Shared/Hub.swift`). On the web (`app/routes/guide.py` and `app/templates/guide.html`), `/api/grid` pages channels with `LIMIT ... OFFSET ...`, but still runs `ORDER BY CAST(vcn AS REAL)`, per-row `NOT EXISTS` checks in `shown_ch()`, full-table `MIN/MAX` scans on `airings`, and unindexed `LIKE '%...%'` searches.

That architecture works for 50 over-the-air (OTA) channels, where 24 hours of guide data is a few hundred kilobytes. It breaks completely for 18,000 to 100,000 IPTV channels:

- **Server latency and memory spikes:** 100,000 channels with 16 airings per day means 1.6 million airing rows. Serializing all of them into one JSON response takes seconds and hundreds of megabytes of RAM, plus `/api/tv/guide` runs an N+1 query (`_channel()`) per channel.
- **Client memory exhaustion and UI stalls:** An Apple TV, iPad, or resource-constrained smart TV (Roku, Fire TV, webOS, Android TV) cannot hold 100,000 channels and 1.6 million program blocks in memory or run linear scans in Swift (`GuideGrid.spot()`) or BrightScript/DOM trees.
- **Broken navigation at scale:** Four fixed tabs (`All | Favorites | News | Sports`) give no way to isolate one IPTV playlist, browse custom `group-title` folders (such as groups created by Threadfin or playlist proxies), or jump directly to channel `402` or `51200` without scrolling past thousands of rows.
- **Buried channel searches:** Searching `"HBO"` or `"Comedy Central"` mixes channel matches into an episode list, burying the live channel under hundreds of upcoming airings, and misses channels that have no guide listings.

The core architectural rule for this redesign is simple: **all filtering, channel-window paging, channel-number jump resolution, and split search happen on the server using indexed SQLite queries; clients hold only the active window of channels in memory.**

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Deliver identical, snappy guide responsiveness (sub-50 ms server query time, sub-second first paint) for both 50 OTA channels and 100,000 IPTV channels.
- Replace the fixed `All | Favorites | News | Sports` tabs with a composable filter bar: `Source`, `Category`, `Favorites` toggle, and `Jump` button.
- Support direct channel-number jump that lands the cursor on the target channel without immediately tuning live TV, and temporarily clears hiding filters without overwriting the user's saved defaults.
- Separate search into `Channels` and `Programs` tabs with result counts, defaulting to `Channels` whenever any channel matches.
- Keep memory and payload sizes small enough for future Roku, Fire TV, webOS, and Android TV clients alongside Web, Apple TV, iPhone, and iPad.
- Keep existing released Apple app builds working during rollout.

### Non-Goals
- Changing how playlists are parsed, numbered, or enabled in Settings (except bulk SQL optimizations needed when writing large channel sets).
- Rebuilding the DVR recording scheduler, pass matcher, or player transport.
- Adding multi-select OR combinations across multiple sources or multiple categories at once (`(our call)`: single `Source` + single `Category` + `Favorites` toggle covers the common hierarchy cleanly and keeps TV remote UX simple; web's secondary `Filters` popover can stay for advanced airing flags/teams).
- Cross-device sync of active guide filters (`(our call)`: filters persist per client device so the living room Apple TV can stay on Favorites while a phone browses an IPTV sports group).

### Anti-Goals
- **Never ship the full channel list to a client** for client-side filtering, sorting, or search.
- **Never use SQLite `OFFSET` on large pages** (scanning and discarding 90,000 rows breaks the sub-50 ms budget).
- **Never use unindexed `LIKE '%term%'` or `json_each()` scans** in hot guide or search endpoints.
- **Never overwrite the user's persisted filter defaults** as a side effect of a channel-number jump or live-TV overlay anchor.
- **Never auto-tune live TV** when jumping to a channel number in the guide.

## 3. Platform and Memory Constraints

| Platform | Typical App Heap / Memory Budget | Key UI / Focus Constraint | How This Design Respects It |
| --- | --- | --- | --- |
| Apple TV (tvOS) | 200-400 MB practical UI budget | Focus engine requires bounded rendered rows; keyboard input hijacks screen | Windowed 60-channel pages, max 3-4 pages in memory; on-screen D-pad number pad for Jump; dedicated Search screen |
| iPhone / iPad (iOS) | 250-500 MB practical UI budget | Compact phone width vs regular iPad split/overlay; touch sheets | Compact filter chips/sheets, searchable picker for long group lists, bounded sliding window |
| Web (Desktop & Mobile) | Browser tab; DOM node count is the bottleneck | `querySelectorAll('.gprog')` in scroll handler degrades above ~2,000 DOM nodes | Windowed DOM rows (`(our call)` trim off-screen top/bottom pages past ~240 channels), no 100k channel list in `/api/facets` |
| Roku (future) | 40-80 MB graphics/heap on Express/Stick | Single-threaded BrightScript XML/JSON parse stalls >100 ms on large payloads | Compact flat JSON pages (~60 channels x 6h, ~60-150 KB), no nested redundancy |
| Fire TV / Android TV (future) | 128-256 MB heap on Stick Lite (1 GB RAM) | Low-memory killer terminates heavy background allocations | Same 60-channel window + server-side search/jump; 5-way D-pad number pad |
| webOS / Tizen (future) | 150-300 MB WebView budget | Slow single/dual-core ARM JS + CSS layout | Small JSON pages, bounded DOM window, server-side sorting |

## 4. Requirements Audit: Owner-Settled vs `(our call)` Decisions

### Owner-Settled Requirements (2026-12-04)
1. **Scale and targets:** Equal speed and usability for 50 OTA channels and 18,000 to 100,000 IPTV channels across Web, Apple TV, iOS, and future Roku, Fire TV, webOS, and Android TV.
2. **Server-side authority:** All filtering, channel-window paging (~50 to 100 channels per page), split search, and channel-number jump resolution execute on the server via indexed SQLite queries. Clients keep only the visible window in memory.
3. **Top filter bar (replaces `All | Favorites | News | Sports`):**
   - **Source** dropdown: `All`, `Antenna` (HDHomeRun tuners), and each IPTV playlist by name with channel counts.
   - **Category** dropdown: adapts to Source. Selected IPTV playlist syncs dynamically with that playlist's `group-title` groups (including custom groups from Threadfin or playlist proxies), searchable when long. `Antenna` or `All` shows the curated EPG genre list (`All`, `Sports`, `News`, `Movies`, `Kids`, `Comedy`, `Drama`, `Documentary`, `Reality`, `Sci-Fi`, `Music`, `Talk`, plus IPTV groups when `All` is selected).
   - **Favorites** toggle (on/off): composes with Source and Category.
   - **Persistence:** Remembers Source, Category, and Favorites toggle per client across launches, falling back cleanly to `All` if a saved playlist or group no longer exists.
4. **Direct channel number jump:**
   - Dedicated **Jump** button in the filter bar (on-screen number pad on TV remotes; quick number input on web/phone/iPad).
   - Lands cursor directly on that channel without immediately tuning live TV.
   - If active filters hide the target channel, temporarily clears the filter without overwriting saved defaults, showing a brief non-blocking notice/pill to restore the saved filter in one click.
5. **Split search (`Channels` | `Programs`):**
   - Separates channel matches (name, call sign, number, group) from program matches (title, subtitle, description) into two tabs with result counts on each.
   - Defaults to `Channels` whenever any channel matches; falls back to `Programs` if zero channels match.

### Summary of `(our call)` Design Decisions
- **Page size, time span, and 2D eviction:** 60 channels per page (capped 1..100), 6 hours per TV fetch (`hours` param 1..24, 4h horizontal chunks on Web), max 3 channel pages (~180 channels) x max 2 time chunks (~12 hours) retained in memory `(our call)`.
- **Source normalization:** `channels.source_kind` (`'antenna'` vs `'m3u'`) and `channels.playlist_id`; `Antenna` appears in Source dropdown only when active antenna channels or enabled HDHR tuners exist `(our call)`.
- **Empty `group-title` and duplicate group names:** Channels with NULL/empty `group_title` in an IPTV playlist map to an `"Ungrouped"` option (`source_kind = 'm3u'` only, never Antenna). When `Source = All`, identical `group-title` names across multiple playlists merge into one cross-playlist group entry; picking a single playlist scopes to that playlist alone `(our call)`.
- **Category disambiguation when `Source = All`:** Separate `category_kind` (`"genre"` vs `"group"`) in API/storage so an IPTV group named `"Sports"` does not collide with EPG genre `"Sports"`. Under `Source = All` + a curated genre, both Antenna and XMLTV-backed IPTV channels match; under `Source = <IPTV Playlist>`, `Category` uses that playlist's `group-title` folders (falling back to curated genres only if the playlist defines zero groups) `(our call)`.
- **Curated EPG genre matching:** 11-bit `genre_mask` on `programs` and `airings` plus `channel_genres` index table covering the 24-hour guide horizon. Matching channels remain stable while scrolling horizontally and render all programs in `[start, end)` without blank timeline gaps `(our call)`.
- **Numeric channel keyset sort:** `(vcn_major, vcn_minor, vcn)` integer-first keyset cursor instead of `CAST(vcn AS REAL)` + `OFFSET` `(our call)`.
- **Search scoping and tab counts:** Channel and upcoming-airing search honors active `Source`, `Category`, and `Favorites` filters when set, with a one-click `"Search all channels"` fallback if 0 results match. Saved `recordings` are always searched unscoped inside the `Programs` tab (below upcoming airings), and the `Programs` tab badge shows `programs_count + recordings_count` `(our call)`.
- **Overlay and Multiview Pick interactions:** Live TV overlay and Multiview picker both use the paginated guide, anchored on the live/active channel, with compact Source/Category/Favorites/Jump controls whose filter changes stay ephemeral to the overlay session and never overwrite the Guide tab's `savedFilter` `(our call)`.
- **Legacy client compatibility:** `GET /api/tv/guide` keeps the legacy unpaged JSON shape when called without pagination/filter params, capped safely so an old app does not OOM the server `(our call)`.

## 5. Data Model and SQLite Indexes

Python 3.12's SQLite 3.45.1 (already verified in this environment) includes `ENABLE_FTS5` (with both `unicode61` and `trigram` tokenizers) and built-in JSON functions. To guarantee sub-50 ms queries at 100,000 channels and 1.6M+ airings, we remove every per-row subquery, `CAST`, `OFFSET`, and `LIKE '%...%'` from hot guide paths.

### 5.1 Materialized Columns on `channels` `(our call)`

Currently, `shown_ch()` in `app/guides/__init__.py` runs a correlated `NOT EXISTS (SELECT 1 FROM playlist_channels pc JOIN playlists pl ...)` per channel row, `channels` has no `playlist_id` or `group_title`, and ordering uses `CAST(vcn AS REAL)` (which cannot use an index and misorders `4.10` before `4.2`).

Add these columns to `channels` via `MIGRATIONS` in `app/db.py`:

```sql
ALTER TABLE channels ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'antenna'; -- 'antenna' | 'm3u'
ALTER TABLE channels ADD COLUMN playlist_id INTEGER;                         -- playlists.id when source_kind='m3u'
ALTER TABLE channels ADD COLUMN group_title TEXT;                            -- synced from playlist_channels.group_title
ALTER TABLE channels ADD COLUMN active INTEGER NOT NULL DEFAULT 1;           -- 1 when source/entry enabled
ALTER TABLE channels ADD COLUMN shown INTEGER NOT NULL DEFAULT 1;            -- 1 iff active=1 AND COALESCE(hidden,0)=0
ALTER TABLE channels ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0;      -- synced with favorite_channels
ALTER TABLE channels ADD COLUMN vcn_major INTEGER NOT NULL DEFAULT 999999999;-- integer part before '.' (or sentinel)
ALTER TABLE channels ADD COLUMN vcn_minor INTEGER NOT NULL DEFAULT 0;        -- integer part after '.'
```

`(our call)` **Why `(vcn_major, vcn_minor, vcn)`:**
- `"4.1"` -> `(4, 1, "4.1")`, `"4.10"` -> `(4, 10, "4.10")`, `"1001"` -> `(1001, 0, "1001")`, non-numeric VCN -> `(999999999, 0, vcn)`.
- Sorts ATSC subchannels accurately (`4.2` before `4.10`), sorts 100,000 numeric IPTV channels natively in an integer B-tree, and enables O(log N) keyset pagination:
  `WHERE (vcn_major, vcn_minor, vcn) > (?, ?, ?)`.

Indexes on `channels`:

```sql
-- Default guide browse (All, Antenna, or Favorites)
CREATE INDEX IF NOT EXISTS idx_channels_shown_order
    ON channels(shown, vcn_major, vcn_minor, vcn)
    WHERE shown = 1;

-- Filtered by Source (Antenna or Playlist) + optional Favorites
CREATE INDEX IF NOT EXISTS idx_channels_source_order
    ON channels(shown, source_kind, playlist_id, vcn_major, vcn_minor, vcn)
    WHERE shown = 1;

-- Filtered by Source + IPTV group-title (and single-playlist Category count queries)
CREATE INDEX IF NOT EXISTS idx_channels_group_order
    ON channels(shown, playlist_id, group_title, vcn_major, vcn_minor, vcn)
    WHERE shown = 1;

-- Filtered by cross-playlist IPTV group-title when Source = All
CREATE INDEX IF NOT EXISTS idx_channels_all_group_order
    ON channels(shown, group_title, vcn_major, vcn_minor, vcn)
    WHERE shown = 1 AND source_kind = 'm3u';

-- Favorites-only browse
CREATE INDEX IF NOT EXISTS idx_channels_fav_order
    ON channels(shown, is_favorite, vcn_major, vcn_minor, vcn)
    WHERE shown = 1 AND is_favorite = 1;

-- Fast Jump / short-query lookup on call_sign prefix
CREATE INDEX IF NOT EXISTS idx_channels_callsign_lower
    ON channels(ulower(call_sign))
    WHERE shown = 1;
```

`(our call)` Notice the partial `WHERE shown = 1` indexes: if a 100,000-entry playlist starts disabled (`BIG_PLAYLIST = 500`), disabled channels take zero space in these browse indexes!

### 5.2 Curated EPG Genre Normalization `(our call)`

The 11 curated genres (`All` is no filter) map to fixed bit positions in an integer `genre_mask`:

| Bit | Value | Curated Genre | Raw Genre / Section Mapping Rule (`normalize_genre_mask`) |
| --- | --- | --- | --- |
| 0 | 1 | `Sports` | `section == 'sports'` or raw genre contains `sport` |
| 1 | 2 | `News` | raw genre matches/contains `news`, `weather`, `public affairs`, `newsmagazine` |
| 2 | 4 | `Movies` | `section == 'movies'`, `type == 'movie'`, or raw genre matches `movie`, `film`, `feature film`, `cinema` |
| 3 | 8 | `Kids` | raw genre matches `kids`, `children`, `family`, `animation`, `animated`, `cartoon`, `youth` |
| 4 | 16 | `Comedy` | raw genre matches `comedy`, `sitcom`, `stand-up`, `standup`, `sketch` |
| 5 | 32 | `Drama` | raw genre matches `drama`, `crime`, `mystery`, `thriller`, `suspense`, `soap`, `medical`, `legal` |
| 6 | 64 | `Documentary` | raw genre matches `documentary`, `docuseries`, `docudrama`, `biography`, `history`, `nature`, `science` |
| 7 | 128 | `Reality` | raw genre matches `reality`, `game show`, `cooking`, `home & garden`, `travel`, `lifestyle`, `competition` |
| 8 | 256 | `Sci-Fi` | raw genre matches `sci-fi`, `science fiction`, `fantasy`, `supernatural` |
| 9 | 512 | `Music` | raw genre matches `music`, `musical`, `concert`, `arts` |
| 10 | 1024 | `Talk` | raw genre matches `talk`, `interview`, `late night`, `panel` |

Schema additions for EPG genre filtering and fast windowing:

```sql
ALTER TABLE programs ADD COLUMN genre_mask INTEGER NOT NULL DEFAULT 0;
ALTER TABLE airings  ADD COLUMN genre_mask INTEGER NOT NULL DEFAULT 0;

-- Channel-window airing lookup (fetching airings for the 60 channels on screen)
CREATE INDEX IF NOT EXISTS idx_airings_ch_window
    ON airings(channel_vcn, begins_at, ends_at, id);

-- Horizon span lookup without full scan on MAX(ends_at)
CREATE INDEX IF NOT EXISTS idx_airings_ends_at
    ON airings(ends_at);

-- Materialized per-channel genre index for the active guide horizon (next ~24-48h)
-- Prevents scanning 100,000 channels when a curated genre matches only a few (or 0) channels.
CREATE TABLE IF NOT EXISTS channel_genres (
    genre_bit   INTEGER NOT NULL,
    vcn_major   INTEGER NOT NULL,
    vcn_minor   INTEGER NOT NULL,
    channel_vcn TEXT NOT NULL,
    PRIMARY KEY (genre_bit, vcn_major, vcn_minor, channel_vcn)
) WITHOUT ROWID;
```

How `channel_genres` makes worst-case queries sub-millisecond and keeps horizontal scrolling stable `(our call)`:
- `channel_genres` indexes every channel that has at least one airing matching `genre_bit` inside the active 24-hour guide horizon (`[now, now + 24h)`), across both Antenna and XMLTV-backed IPTV channels.
- If a user picks `Source = All` (or `Antenna`) and `Category = Sci-Fi`, the query seeks directly into `channel_genres` by `(genre_bit, vcn_major, vcn_minor, channel_vcn)` in O(log N) and stops at `LIMIT 61` without scanning `airings` during channel selection. That stays under 20 ms whether 0 channels or 50,000 channels carry the genre, and guarantees the channel list never mutates while scrolling horizontally across the 24-hour guide.
- For each of the 60 returned channels, the server fetches **all** airings in `[start, end)` so rows never display blank timeline gaps, and sets `matches_category: true` on airings matching the selected genre bit.
- `channel_genres` is rebuilt in one bulk `INSERT INTO channel_genres ... SELECT ...` at the end of guide sync (`sync.py`, `xmltv.py`, `sd.py`) and takes ~50-150 ms once per hourly sync, keeping every interactive UI request under 50 ms.

### 5.3 Playlist Group Materialization `(our call)`

For `GET /api/tv/guide/meta`, computing channel counts per `Source` and `group-title` across 100,000 rows on every guide load would scan 100,000 rows repeatedly if not indexed or cached:

```sql
-- Covers "SELECT playlist_id, group_title, COUNT(*) FROM channels WHERE shown=1 AND source_kind='m3u' GROUP BY 1, 2"
CREATE INDEX IF NOT EXISTS idx_channels_meta_counts
    ON channels(shown, source_kind, playlist_id, group_title)
    WHERE shown = 1;
```

Because `idx_channels_meta_counts` is a narrow covering index (only ~4 small columns, no `airings` join), SQLite satisfies `GROUP BY source_kind, playlist_id, group_title` with a single sequential index-only scan (~10-20 ms at 100k rows), and we can optionally cache the JSON result in memory in Python keyed by a monotonic `guide_meta_version` integer bumped whenever playlists, channels, or favorites change `(our call)`.

### 5.4 Split Search Indexes (FTS5) `(our call)`

Two virtual tables keep both tabs sub-50 ms:

1. **Channels search (`channels_fts` using `trigram` + numeric/short-prefix fallback):**
   ```sql
   CREATE VIRTUAL TABLE IF NOT EXISTS channels_fts USING fts5(
       vcn,
       call_sign,
       title,
       network,
       group_title,
       content='channels',
       content_rowid='rowid',
       tokenize='trigram'
   );
   ```
   - Why `trigram` on `channels_fts` `(our call)`: IPTV channel names frequently concatenate words or separators (`"US|HBO-East"`, `"ESPN2HD"`, `"WNBC"`). `trigram` indexes every 3-character substring so searching `"HBO"` or `"NBC"` matches `"US|HBO-East"` and `"WNBC"` in <5 ms across 100,000 rows.
   - Short queries (`len(q) < 3`, e.g., `"4"` or `"FX"`): `trigram` requires at least 3 characters. For 1-2 character queries, the server queries:
     - Numeric `q`: exact `vcn = ?` or `vcn_major = ?` (via `idx_channels_shown_order` or `vcn` PK, <0.2 ms).
     - Alpha `q`: `ulower(call_sign) LIKE ?` (prefix `'fx%'`, uses `idx_channels_callsign_lower` because `ulower` is `deterministic=True` and prefix `LIKE` uses an expression index when `PRAGMA case_sensitive_like` or binary prefix range `>= 'fx' AND < 'fy'` is used! `(our call)`: use `ulower(call_sign) >= ? AND ulower(call_sign) < ?` range predicate so SQLite always uses the B-tree index regardless of `LIKE` pragmas).
   - **Ranking `(our call)`:** Exact `vcn` match first, then `vcn` prefix, then exact `call_sign`, then `call_sign`/`title` prefix, then remaining FTS5 matches ordered by `(vcn_major, vcn_minor, vcn)`.

2. **Programs search (`programs_fts` using `unicode61`):**
   ```sql
   CREATE VIRTUAL TABLE IF NOT EXISTS programs_fts USING fts5(
       title,
       grandparent_title,
       summary,
       content='programs',
       content_rowid='rowid',
       tokenize='unicode61 remove_diacritics 2'
   );
   ```
   - Why `unicode61 remove_diacritics 2` instead of `trigram` for `programs_fts` `(our call)`: `programs` can hold 300k-500k rows with multi-sentence summaries. `unicode61` keeps the FTS index compact (roughly 3-5x smaller than trigram on long text), preserves diacritic folding (`"muller"` matches `"MÜLLER"` as `ulower()` did), and supports prefix matching (`term*`) joined against active future airings (`a.ends_at > now` via `idx_airings_program`) and `SHOWN` channel predicates.
   - **Sanitizing user input:** Tokenize `q` into alphanumeric words, quote each token for FTS5 (`"term"*`), and join with `AND` so special characters (`-`, `:`, `"`, `*`, `AND`, `OR`) never cause FTS5 syntax errors.

### 5.5 Sync and Bulk Maintenance Rules `(our call)`

To avoid making 100,000-channel playlist refreshes slow:
- Keep `channels_fts` and `programs_fts` updated via **bulk sync** (drop/repopulate or incremental batch update inside `playlist._write_channels()`, `tunerbox.sync_channels()`, `sync.py`, `xmltv.py`, `sd.py`, and `purge.py`) rather than 100,000 row-by-row FTS triggers during bulk imports. Single-channel edits in Settings (`settings.py`, `favorites/add|remove`) update the single row directly.
- Replace per-row `_in_use(c, vcn)` queries in `playlist._write_channels()` and `purge.purge_playlist()` with set-based SQL (`TEMP TABLE` or `LEFT JOIN`) when more than ~50 channels are removed.
- When `favorites/add` or `favorites/remove` runs, update `channels.is_favorite` alongside `favorite_channels` inside the same transaction, and bump `guide_meta_version`.

### 5.6 Expected Query Plans and Latency Budgets (100,000 Channels)

| Query | Expected `EXPLAIN QUERY PLAN` Strategy | Target Latency (p95) |
| --- | --- | --- |
| `GET /api/tv/guide/meta` | `SEARCH channels USING COVERING INDEX idx_channels_meta_counts` | < 15 ms (cached: < 1 ms) |
| `GET /api/tv/guide` (page 1 or cursor page 90,000) | `SEARCH channels USING INDEX idx_channels_*` (stops at `limit + 1`) + `SEARCH airings USING INDEX idx_airings_ch_window` for 60 VCNs | < 15 ms |
| `GET /api/tv/guide` (Curated Genre, e.g. `Sci-Fi`) | `SEARCH cg USING PRIMARY KEY (genre_bit=?)` + `SEARCH channels USING PRIMARY KEY` + `SEARCH airings USING INDEX idx_airings_ch_window` | < 20 ms (0 matches: < 1 ms) |
| `GET /api/tv/guide/jump` | `SEARCH channels USING PRIMARY KEY (vcn=?)` + 1 `before` keyset query (N rows) + 1 `after` keyset query (M rows) | < 15 ms |
| `GET /api/tv/guide/search` (Channels tab) | `SCAN channels_fts VIRTUAL TABLE` (FTS5 trigram) + `SEARCH channels USING PRIMARY KEY` (`LIMIT 51`) | < 20 ms |
| `GET /api/tv/guide/search` (Programs tab) | `SCAN programs_fts VIRTUAL TABLE` + `SEARCH airings USING INDEX idx_airings_program` + `SEARCH channels USING PRIMARY KEY` (`LIMIT 61`) | < 35 ms |

## 6. Server API Contract (`/api/tv/guide*`)

All new routes live under `/api/tv/guide*` so they inherit existing auth middleware for both web session cookies and Apple/TV Bearer tokens (with read-only demo compatibility in `app/demo.py` verified by the builder).

### 6.1 `GET /api/tv/guide/meta`

Returns available filter options, counts, and guide time bounds.

Query parameters:
- `source` (optional): if provided (e.g. `m3u:3`), also scopes `groups` to that source; if omitted, returns all playlists' summary counts and groups `(our call)`.

Response:
```json
{
  "ok": true,
  "version": 42,
  "guide_start": 1733328000,
  "guide_end": 1733414400,
  "favorites_count": 14,
  "total_channels": 24850,
  "sources": [
    { "id": "all", "kind": "all", "name": "All", "count": 24850 },
    { "id": "antenna", "kind": "antenna", "name": "Antenna", "count": 48 },
    { "id": "m3u:1", "kind": "m3u", "playlist_id": 1, "name": "Main IPTV", "count": 18200 },
    { "id": "m3u:2", "kind": "m3u", "playlist_id": 2, "name": "Threadfin Sports", "count": 6602 }
  ],
  "curated_genres": [
    { "id": "all", "name": "All" },
    { "id": "Sports", "name": "Sports" },
    { "id": "News", "name": "News" },
    { "id": "Movies", "name": "Movies" },
    { "id": "Kids", "name": "Kids" },
    { "id": "Comedy", "name": "Comedy" },
    { "id": "Drama", "name": "Drama" },
    { "id": "Documentary", "name": "Documentary" },
    { "id": "Reality", "name": "Reality" },
    { "id": "Sci-Fi", "name": "Sci-Fi" },
    { "id": "Music", "name": "Music" },
    { "id": "Talk", "name": "Talk" }
  ],
  "groups": [
    { "id": "US | Sports", "name": "US | Sports", "count": 412 },
    { "id": "US | News", "name": "US | News", "count": 118 }
  ],
  "groups_truncated": false
}
```

`(our call)` **Group scoping and large group-list handling:**
- When `source=all` (or omitted), `groups` deduplicates and sums counts by exact `group_title` across all active `source_kind = 'm3u'` playlists (so identical group names like `"US | Sports"` appear once, merged). When `source=m3u:<id>`, `groups` lists only that playlist's groups (and if a playlist defines zero `group-title` values, `groups` is empty and the client falls back to `curated_genres`).
- `"__ungrouped__"` counts and matches only `source_kind = 'm3u' AND (group_title IS NULL OR group_title = '')`; Antenna channels are never included in `"__ungrouped__"`.
- A 100,000-channel playlist can have 800+ distinct `group-title` values. `meta` caps inline `groups` at 250 items when `source=all` (or returns up to 500 for a single playlist) and sets `groups_truncated: true` if exceeded. `GET /api/tv/guide/groups?source=m3u:1&q=...&limit=100` provides server-side searchable group lookup whenever the Category picker needs to search a huge group list `(our call)`.

### 6.2 `GET /api/tv/guide` (Paginated Window Mode & Legacy Compatibility)

Query parameters:
- **Windowing (new):**
  - `limit`: integer `1..100` (default `60` when `paged=1` or any new filter param is passed).
  - `cursor`: keyset cursor token (e.g. `"1004:0:1004"`). Empty means start from the beginning of the filtered list.
  - `direction`: `"after"` (default, page forward), `"before"` (page backward above `cursor`), or `"around"` (center around `anchor` channel `(our call)`).
  - `anchor`: channel number (`vcn`) to center around when `direction=around` (used on restore or overlay open).
  - `vcns`: optional comma-separated list of up to `60` channel VCNs `(our call)` used strictly for horizontal time-chunk paging (`start=endTs, hours=6`) on the already-loaded channel pages, keeping every single HTTP response capped at `<= 60` channels (`< 150 KB`).
  - `start`: Unix epoch seconds (default `now` rounded back to current 30-min slot minus 30 min on web, or `now` on TV `(our call)`).
  - `hours`: integer `1..24` (default `6` in paged mode `(our call)`; web can request `4`, Apple TV `6`).
- **Filters (new):**
  - `source`: `"all"` (default), `"antenna"`, or `"m3u:<id>"`.
  - `category`: `"all"` (default), curated genre name (e.g. `"Sports"`), or playlist `group_title` (or `"__ungrouped__"` for empty/NULL group-title `(our call)`).
  - `category_kind`: `""` / `"auto"`, `"genre"`, or `"group"` `(our call)` (disambiguates `"Sports"` genre vs `"Sports"` IPTV group when `source=all`).
  - `favorites`: `0` or `1`.
  - `f`, `x`: optional web advanced filter tokens (kept compatible with web's secondary `Filters` popover `(our call)`).
- **Legacy parameters:**
  - `tab`: `"" | "favorites" | "news" | "sports"` (mapped onto `favorites=1` or `category_kind="genre"`).

Response (Paginated Mode, triggered when `paged=1` OR `limit`/`cursor`/`anchor`/`source`/`category`/`favorites` is passed):
```json
{
  "ok": true,
  "now": 1733330000,
  "start": 1733328000,
  "end": 1733349600,
  "guide_start": 1733328000,
  "guide_end": 1733414400,
  "applied_filter": {
    "source": "m3u:1",
    "category": "US | Sports",
    "category_kind": "group",
    "favorites": false,
    "fallback_applied": false
  },
  "prev_cursor": "1001:0:1001",
  "next_cursor": "1065:0:1065",
  "has_prev": true,
  "has_next": true,
  "channels": [
    {
      "channel": {
        "number": "1002",
        "name": "Sports Network East",
        "logo": "http://.../logo/1002",
        "source_id": "m3u:1",
        "group_title": "US | Sports"
      },
      "watchable": true,
      "no_guide": false,
      "favorite": true,
      "programs": [
        {
          "id": "xmltv1#1002@1733328000",
          "title": "Live Match",
          "subtitle": "Team A vs Team B",
          "begins_at": 1733328000,
          "ends_at": 1733335200,
          "live": true,
          "sport": true,
          "recording": null,
          "recordable": true
        }
      ]
    }
  ]
}
```

**Fallback behavior on stale saved filter `(our call)`:**
If a client sends a saved `source=m3u:99` (deleted playlist) or `category=OldGroup` (removed from playlist), the server detects it does not exist, falls back cleanly to `All` (`source="all"` or `category="all"`), and sets `"fallback_applied": true` along with the resolved `applied_filter` so the client updates its persisted state without showing an error screen.

**Backward compatibility for older Apple app builds `(our call)`:**
When `GET /api/tv/guide` is called with ONLY legacy params (`hours`, `tab`) and none of the new params (`paged`, `limit`, `cursor`, `anchor`, `source`, `category`, `favorites`), the server returns the legacy unpaged object `{ "ok": true, "now", "start", "end", "channels" }`, with a safety cap of `500` channels (prioritizing favorites and Antenna channels first, then lowest VCNs) so an old client version connecting to a 100,000-channel server cannot crash the server or itself.

**Web `/api/grid` migration `(our call)`:**
Update `guide.html` to consume `/api/tv/guide` (paginated) + `/api/tv/guide/meta` + `/api/tv/guide/jump` + `/api/tv/guide/search`, or keep `/api/grid` as a thin compatibility wrapper around the same query builder for any external bookmarks/tests until retired.

### 6.3 `GET /api/tv/guide/jump`

Resolves a channel number and returns a guide window centered on that channel.

Query parameters:
- `vcn` (required): typed channel number (e.g. `"4"`, `"4.1"`, `"50420"`).
- `source`, `category`, `category_kind`, `favorites`: the user's current active filter.
- `start`, `hours` (default `6`), `limit` (default `60`, `before = min(10, limit // 5)` rows above target `(our call)`).

Server behavior:
1. Normalize `vcn` (`_norm()`). Look up `WHERE vcn = ? AND shown = 1`.
2. `(our call)` If exact `"4"` is not found and `vcn` has no decimal point, check if `"4.1"` exists (common OTA shorthand); if still not found, return HTTP `404` `{ "ok": false, "error": "Channel <vcn> is not in the guide." }`.
3. Check whether that channel matches the active `(source, category, category_kind, favorites)` filter:
   - **Matches:** keep active filter (`filter_cleared: false`). Fetch `before` channels `< target` and `limit - before` channels `>= target` under the active filter.
   - **Hidden by active filter:** temporarily evaluate the window against `All` (`source="all"`, `category="all"`, `favorites=false`), set `filter_cleared: true`, and include `cleared_reason` (e.g., `"hidden_by_filter"`).

Response:
```json
{
  "ok": true,
  "target_vcn": "4.1",
  "filter_cleared": true,
  "cleared_reason": "Showing all channels to reach 4.1",
  "window": {
    "now": 1733330000,
    "start": 1733328000,
    "end": 1733349600,
    "prev_cursor": "2.1:2:1:2.1",
    "next_cursor": "120:0:120",
    "has_prev": true,
    "has_next": true,
    "channels": [ ... ]
  }
}
```

### 6.4 `GET /api/tv/guide/search`

Split search endpoint returning `Channels` and `Programs` separately with exact result counts.

Query parameters:
- `q` (required, trimmed).
- `source`, `category`, `category_kind`, `favorites` (optional; `(our call)` scopes search to active filter when `scope=filtered` [default], or searches everything when `scope=all`).
- `ch_limit` (default `50`, max `100`), `ch_offset` (default `0`).
- `prog_limit` (default `50`, max `100`), `prog_offset` (default `0`).

Response:
```json
{
  "ok": true,
  "q": "hbo",
  "scope": "filtered",
  "default_tab": "channels",
  "channels_count": 14,
  "programs_count": 182,
  "recordings_count": 2,
  "channels": [
    {
      "channel": {
        "number": "1401",
        "name": "HBO East HD",
        "logo": "http://.../logo/1401",
        "source_name": "Main IPTV",
        "group_title": "US | Movies"
      },
      "watchable": true,
      "favorite": true,
      "no_guide": false,
      "on_now": {
        "id": "xmltv1#1401@1733328000",
        "title": "The Movie",
        "subtitle": "2024",
        "begins_at": 1733328000,
        "ends_at": 1733335200
      }
    }
  ],
  "airings": [ ... ],
  "recordings": [ ... ]
}
```

Rules:
- `default_tab` is `"channels"` if `channels_count > 0`, otherwise `"programs"`.
- Under `scope=filtered`, `channels` and `airings` honor the active `(source, category, category_kind, favorites)` filter, while `recordings` are always searched unscoped across the household's saved DVR library `(our call)` (recordings do not store playlist/group metadata and may outlive playlist edits).
- The `Programs` tab badge renders `programs_total = programs_count + recordings_count` `(our call)` so the tab count matches every item shown under `"Upcoming"` and `"Recordings"` inside the tab.
- `channels_count` and `programs_count` are exact counts up to 1,000 with a `has_more` flag beyond that (or exact `COUNT(*)` when under 35 ms) `(our call)`.
- Legacy `GET /api/tv/search` remains intact for older Apple app builds, internally calling the updated FTS5 queries `(our call)`.

## 7. Client Architecture: Sliding Window and Persistence

### 7.1 Sliding Window State Machine `(our call)`

All clients (Apple `PagedGuideModel`, Web grid controller, and future Roku/Fire TV/webOS/Android TV stores) implement the same small state machine:

```
State:
  channels: [GuideChannel]   // max ~180 channels (3 pages of 60)
  prevCursor: String?
  nextCursor: String?
  hasPrev: Bool
  hasNext: Bool
  startTs: Int
  endTs: Int
  activeFilter: GuideFilter  // currently rendered (may be temporarily cleared after Jump)
  savedFilter: GuideFilter   // persisted user preference
  filterTemporarilyCleared: Bool
  inFlightToken: UUID        // discards stale responses when filter/jump changes
```

- **Scrolling down** near the bottom (within 15 rows of the end when `hasNext == true`): fetch `GET /api/tv/guide?cursor=<nextCursor>&direction=after&limit=60&start=<windowStart>&hours=<windowHours>...` for ONLY the currently retained horizontal time window (max 12h; never backfilling evicted earlier hours). Append new channels; if `channels.count > 180`, drop the oldest 60 rows from the front and update `prevCursor` to the new first row's key `(our call)` (`hasPrev = true`), adjusting scroll offset so the viewport does not jump.
- **Scrolling up** near the top (within 15 rows of the start when `hasPrev == true`): fetch `GET /api/tv/guide?cursor=<prevCursor>&direction=before&limit=60&start=<windowStart>&hours=<windowHours>...`. Prepend rows; if `channels.count > 180`, drop 60 rows from the tail and update `nextCursor` (`hasNext = true`).
- **Scrolling right / left (2D horizontal time paging & eviction) `(our call)`:** Clients retain at most **2 time chunks** (`12 hours` on TV, `8 hours` on Web) across the active `<= 180` channels. Scrolling within 2 hours of `endTs` fetches the next 6-hour chunk (`start=endTs, hours=6`) in batches of `<= 60` VCNs via `vcns=...` (so every response stays `< 150 KB`) and evicts the earliest 6-hour chunk once more than 2 chunks are held. Scrolling left past `startTs` fetches the previous 6-hour chunk the same way. Total client memory stays strictly bounded to `<= 180 channels x <= 12 hours` on every device, including 40-80 MB Roku/Fire TV sticks.
- **Race / stale response guard:** Every filter change, jump, or reload increments `requestEpoch` / `UUID`. Any in-flight fetch whose token does not match the current state is discarded.

### 7.2 Persistence and Temporary Override Model

- **Persisted per client:**
  - Web: `localStorage` key `ce.guide.filter.v1` (`{ source, category, categoryKind, favorites }`), plus URL query params override for shareable links `(our call)`.
  - Apple (`tvOS` & `iOS`): `UserDefaults` (`ce.guide.filter.<serverInstallId>` so switching servers does not leak playlist IDs `(our call)`).
  - Future TV platforms: platform local key-value store (`roRegistrySection` on Roku, `SharedPreferences` on Android TV, `localStorage` on webOS).
- **Clean fallback:** On launch, the client loads `savedFilter`, fetches `/api/tv/guide/meta` and page 1 of `/api/tv/guide`. If `fallback_applied == true` (for instance, the saved playlist was deleted or its group disappeared), the client updates `savedFilter` to the server's resolved `applied_filter` (`All`).
- **Temporary clear on Jump:** `savedFilter` is NEVER written when `filter_cleared == true`. Instead, `activeFilter` becomes `All`, `filterTemporarilyCleared = true`, and a non-blocking banner/pill shows `"Showing all channels to reach <vcn> · Restore <Saved Filter Label>"`. Clicking `Restore` (or changing Source/Category/Favorites manually) clears the temporary override and reloads from `savedFilter` (or the newly chosen filter, updating `savedFilter`).

## 8. Web UI and Apple TV / iOS / iPadOS UI Flows

### 8.1 Top Filter Bar

Replaces `#gtabs` (`All | Favorites | News | Sports`) on Web and `GuideTabs` on Apple TV / iPhone / iPad:

```
[ Source: All v ]  [ Category: All v ]  [ * Favorites ]  [ # Jump ]   [ Search... ]
```

- **Source dropdown:**
  - Options: `All (24,850)`, `Antenna (48)`, and one entry per enabled IPTV playlist (`Main IPTV (18,200)`, `Threadfin Sports (6,602)`).
  - Changing Source resets `Category` to `All` (unless keeping `All` across sources) `(our call)` and immediately fetches page 1 from `/api/tv/guide`.
- **Category dropdown:**
  - Adapts dynamically to `Source`:
    - When `Source = <IPTV Playlist>`: displays `All`, followed by that playlist's `group-title` groups with channel counts (plus `Ungrouped` if applicable; if a playlist defines zero `group-title` values, falls back to the 11 curated EPG genres `(our call)`). When the list exceeds `15` groups `(our call)`, the dropdown/sheet includes a search/filter input at the top (`Search groups...`, backed by `/api/tv/guide/groups` if `groups_truncated`).
    - When `Source = Antenna`: displays `All` + the 11 curated EPG genres (`Sports`, `News`, `Movies`, `Kids`, `Comedy`, `Drama`, `Documentary`, `Reality`, `Sci-Fi`, `Music`, `Talk`).
    - When `Source = All`: displays `All`, then a `Genres` section (the 11 curated genres), then an `IPTV Groups` section (searchable when >15 groups).
- **Favorites toggle:**
  - Single pill/button (`Favorites` with a star icon), visibly active when on, composes with Source and Category (e.g., `Main IPTV` + `US | Sports` + `Favorites`).
  - Empty state adapts to the active combination (e.g., `"No favorite channels in US | Sports"` with a `"Show all in US | Sports"` or `"Clear filters"` action `(our call)`).
- **Web advanced `Filters` button `(our call)`:**
  - Remains beside the search box as a secondary popover for airing flags (`Live broadcast`, `HD`, `Being recorded`) and `Teams`, with the 100k-row `Channels` section removed from `/api/facets`.
- **Apple TV focus integration (`TV/GuideView.swift`):**
  - The top bar sits inside a `.focusSection()` above `GuideGrid`. Moving Up from row 0 of `GuideGrid` (or pressing Menu) moves focus into the bar; moving Down from the bar returns focus to `GuideGrid`'s `home()` box via the existing `GuideGrid.catcher` strip.
  - `Source` and `Category` open native tvOS selection sheets (`Picker` / modal list with search field for long IPTV group lists) rather than multi-level menus that trap D-pad focus `(our call)`.

### 8.2 Direct Channel Number Jump Flow

- **Web / iPhone / iPad:**
  - Clicking `Jump` opens a small numeric popover/sheet (`inputmode="decimal"`, auto-focused on web/iPad, quick keypad or decimal keyboard on iPhone) with `Go` (`Enter`) and `Cancel` (`Escape`).
  - Keyboard shortcut `#` or `g` on Web focuses Jump `(our call)`.
- **Apple TV (and future Roku / Fire TV / webOS / Android TV):**
  - Selecting `Jump` opens a compact **on-screen number pad** modal (`0`-`9`, `.`, `Backspace`, `Clear`, `Go`, `Cancel`) usable with a 5-way D-pad without invoking the full-screen tvOS keyboard.
- **Landing behavior:**
  - Calls `GET /api/tv/guide/jump?vcn=...`.
  - If `404` ("Channel 999 is not in the guide"): keeps the Jump sheet open with an inline error so the user can edit the digits without re-typing `(our call)`.
  - On `200`: closes the Jump modal, loads the returned `window` into the guide store, scrolls the target channel row into view, and places cursor/focus directly on `channel-<target_vcn>` (or its `"On now"` cell `(our call)`: focusing the channel cell `channel-<target_vcn>` makes it unmistakable which channel was reached). **Never calls `watch()`.**
  - If `filter_cleared == true`: displays the non-blocking pill above the grid (`"Showing all channels to reach 4.1  [Restore <filter>]"`).

### 8.3 Split Search Flow (`Channels` | `Programs`)

- **Triggering search:**
  - Web: typing in `#sbinput` and submitting (or debounced live switch `(our call)`).
  - iPhone / iPad: typing in `GuideSearchField` (350 ms debounce, same as today).
  - Apple TV: selecting `Search` opens `GuideSearchScreen` with the system `.searchable` / Siri dictation field.
- **Results layout:**
  - Below the search bar (and optional `"Searching in <Source> · <Category> [Search all]"` indicator `(our call)`), render two tabs:
    - `Channels (<channels_count>)`
    - `Programs (<programs_total>)` (where `programs_total = programs_count + recordings_count` `(our call)`)
  - **Default selection:** Automatically select `Channels` if `channels_count > 0`, else select `Programs`. Users can switch freely between the two tabs without re-querying.
  - **Channels tab rows:** Channel logo, channel number, channel name/call sign, source/group badge (`Main IPTV · US | Sports` or `Antenna`), star toggle, and a single-line `"On now: <Program Title>"` preview if guide data exists.
    - Selecting a channel row in normal Guide mode opens channel details (`ChannelDetailView` / jump to channel in grid `(our call)`: offer both `"Watch live"` and `"Show in guide"` on the row/details, or in live-TV overlay tune directly).
  - **Programs tab rows:** Matching upcoming airings (with channel number/logo, day & time, title/subtitle, record badge) followed by matching `Recordings` at the bottom (keeping existing `foundrec-` navigation).

### 8.4 Live TV Guide Overlay and Multiview Pick Guide `(our call)`

Both **Live TV Guide Overlay** (`PlayerView.swift` `GuideOverlay` and Web `/guide?overlay=1`) and **Multiview Pick Guide** (`MultiviewScreen.swift` `MultiviewPicker`) currently render the full unpaged `hub.guide` (or hide the filter bar on Web). At 100,000 channels, neither can load the full channel list.

`(our call)` **Design for both overlays:**
1. **Shared paged window, ephemeral overlay filter:** Both overlays use the same paginated `PagedGuideModel` / `/api/tv/guide` windowing in an isolated overlay store instance. Opening an overlay reads `savedFilter` as its starting state, and any `Source`, `Category`, or `Favorites` change made inside the overlay stays ephemeral to that overlay session and never overwrites the main Guide tab's persisted `savedFilter` `(our call)`.
2. **Initial anchor:**
   - Live TV Overlay anchors on `hub.liveChannel` (via `/api/tv/guide/jump?vcn=<liveChannel>`), using the same temporary-clear rule if the user's saved filter hides the currently playing channel, with the non-blocking `Restore filter` pill.
   - Multiview Pick Guide anchors on the tile being changed (for `.change(tileId)`) or on the top of the user's `savedFilter` (for `.add`).
3. **Compact overlay controls:**
   - Unhide/add a compact single-row filter strip (`Source`, `Category`, `Favorites`, `Jump`) at the top of both Web `/guide?overlay=1` (removing `.filterbar` from the `display:none` rule in `app/static/css/app.css`) and Apple `GuideOverlay` / `MultiviewPicker` (next to `PickBanner` / `Close`).
   - Omit full-text `Search` inside the half-height tvOS overlays so the system keyboard never covers the live video picture (`(our call)`).
4. **Action semantics stay unchanged:** Pressing a channel or `"On now"` program in Live TV Overlay tunes it (or in Multiview Picker adds/replaces the tile); pressing a future program opens details to record.

## 9. Testing and Verification Strategy

### 9.1 Synthetic 100,000-Channel Benchmark & SQLite Query-Plan Gate
Add a dedicated pytest benchmark suite (e.g. `tests/test_guide_scale.py`, runnable on CI / dev with a marker or fast seed):
1. **Synthetic generator:** Populate a temp SQLite database with:
   - `1` Antenna source (`50` channels) + `3` IPTV playlists (`100,000` active channels across `400` `group-title` groups, plus `20,000` disabled channels).
   - `1,600,000` airings across `300,000` programs spanning 24 hours with mixed `genre_mask` bits.
   - Build all schema indexes, `channel_genres`, and `channels_fts` / `programs_fts`.
2. **Query-plan assertions (`EXPLAIN QUERY PLAN`):**
   - Assert zero full `SCAN channels` or `SCAN airings` or `USE TEMP B-TREE FOR ORDER BY` on:
     - `/api/tv/guide/meta`
     - `/api/tv/guide` (page 1, page at VCN `95000`, Source filter, Group filter, Curated Genre filter including a 0-match genre, Favorites filter)
     - `/api/tv/guide/jump`
     - `/api/tv/guide/search` (Channels tab & Programs tab)
3. **Latency & payload size gates:**
   - Measure wall-clock query + JSON serialization time (warm cache) for each endpoint at 100,000 channels: assert `< 50 ms` server latency per page/jump/search call, and `< 250 KB` response size for a 60-channel, 6-hour page.
   - Verify legacy `GET /api/tv/guide` (no pagination params) completes under the safety cap without OOM.

### 9.2 Server Unit and API Contract Tests (pytest)
- Keyset pagination correctness across `4.1`, `4.2`, `4.10`, `1000`, `100000` with both `direction=after` and `direction=before` (no skipped or duplicated channels at page boundaries).
- `meta` counts accurately reflect `shown = 1` channels per Source and `group-title` (including `Ungrouped` and Threadfin-style groups).
- Stale saved filter fallback (`source=m3u:999` or missing `category` returns `fallback_applied=true` and `All` results, never 500/404).
- `/api/tv/guide/jump`: exact match, `.1` fallback when unambiguous, `404` on missing channel, `filter_cleared=true` when hidden by active Source/Category/Favorites, and `filter_cleared=false` when visible.
- `/api/tv/guide/search`: verifies `default_tab == "channels"` when channel matches exist, `default_tab == "programs"` when 0 channels match, accurate `channels_count` and `programs_count`, and diacritic + trigram substring matching (`"HBO"` matches `"US|HBO-East"`).

### 9.3 Web UI Tests (Playwright)
Replace/update `tests/ui/test_guide_tabs.py` and add new tests in `tests/ui/`:
- Filter bar renders `Source`, `Category`, `Favorites`, `Jump`, `Search`.
- Selecting an IPTV playlist swaps `Category` to that playlist's `group-title` groups (including searching inside a long group list); selecting `Antenna` or `All` shows the curated genre list (plus groups on `All`).
- `Favorites` composes with `Source` and `Category`.
- Persistence across page reloads (`localStorage`) and clean fallback if a playlist is deleted.
- `Jump` lands on target channel without starting playback; when filtered out, shows the restore-filter pill, restores saved filter in one click, and leaves `localStorage` unchanged.
- Split search shows `Channels (N)` and `Programs (M)` tabs, defaults to `Channels` on channel match, falls back to `Programs` when 0 channels match.
- Guide overlay (`/guide?overlay=1`) shows the compact filter bar and Jump control.

### 9.4 Apple TV and iOS/iPadOS Tests (XCUITest)
Update `clients/apple/UITests/TV/TVTests.swift`, `clients/apple/UITests/Phone/PhoneTests.swift`, and `MultiviewTVTests.swift` / `MultiviewTests.swift` (replacing `guideTab-*` tests):
- `Source`, `Category` (including searchable IPTV group list), and `Favorites` composition and persistence across app relaunch (`XCUIApplication` terminate + relaunch).
- tvOS `Jump` on-screen number pad driven exclusively with `XCUIRemote.shared`, landing focus on the target channel without starting live playback (`app.playing == nil`), and verifying the non-blocking restore-filter pill.
- Split search `Channels` / `Programs` tab counts and automatic tab selection.
- Sliding window scroll test (paging down and back up past page boundaries without losing focus on tvOS).
- Multiview picker and Live TV overlay filter + Jump smoke tests.

## 10. Left to the Builder

The following details are intentionally left to the builder during implementation:
1. Exact visual styling (CSS tokens, spacing, popover widths, SwiftUI corner radii, and animations) matching the existing CouchElephant theme.
2. Exact cursor encoding format (`"1004:0:1004"` plain string vs URL-safe base64 token).
3. Whether Web `/api/grid` is retired in the same PR or kept as a thin wrapper for one release cycle.
4. Exact threshold (`N > 15` vs `N > 20`) for showing the inline search input inside the `Category` dropdown.
5. Batch transaction size during `channels_fts` / `programs_fts` / `channel_genres` rebuilds inside `playlist.py` and `xmltv.py`.
6. Exact `XCUITest` accessibility identifiers for the new filter controls (keeping existing `channel-<vcn>`, `program-<id>`, `found-<id>`, and `foundrec-<id>` identifiers stable where unchanged).
