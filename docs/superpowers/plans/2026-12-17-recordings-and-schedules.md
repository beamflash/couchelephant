# Recordings and Schedules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Split Recordings into Recordings (finished, with search, Program/Air time views, filter, Unwatched) and a new Schedules tab on web, iPhone/iPad and Apple TV, and add an optional storage bar plus a Biggest recordings list.

**Architecture:** The server adds fields and two small endpoints; the web gets a new `/schedules` page built from the "Set to record" half of `recordings.html`; the Apple apps get a fifth tab and a reworked Recordings view. All list logic (search, sort, filter) runs on the client over `/api/tv/recordings`.

**Tech Stack:** Python (Starlette routes in `app/routes/`), Jinja + vanilla JS + `app/static/css/app.css`, SwiftUI (`clients/apple`), pytest + Playwright (`scripts/test.sh`), XCUITest in the funtimes VM.

**Spec:** `docs/specs/2026-12-17-recordings-and-schedules.md` (read it first; it holds every value used here).

## Global Constraints

- Tab order everywhere: Home, Guide, Recordings, Schedules, Settings.
- View names: "Program", "Air time". Filter: "All", "Sports", "TV", "Movies". Switch: "Unwatched".
- Air time = `begins_at`, newest first. Program = groups A to Z, episodes newest first, a group of one is a single row.
- Watched = `bool(watched_through_at)`.
- Storage setting key `storage_bar`, default off, label "Show how full storage is". Low = free < `LOW_SPACE_BYTES` (50 GB).
- `/api/tv/recordings` keeps every existing field and list; only adds `watched`, `bytes`.
- No Plex words in new text (`tests/test_plex_words.py`), US spelling, no em dashes.
- iPhone/iPad and Apple TV match (owner rule); storage bar is not on Apple TV.
- Run server tests with `scripts/test.sh --unit <files>` (Docker); UI tests with `scripts/test.sh --ui <files>`.

## Review Focus

1. Search with no match: shows "No recordings match" and the switches still work; clearing restores the list. (Task 3, Task 5, Task 6)
2. Unwatched on with every recording watched: an empty-state line, not a blank page. (Task 3, Task 5)
3. Old links `/passes`, `/recordings?sub=season`, `/recordings?rec=12` land on the right page and pane. (Task 2)
4. Storage bar with `total == 0` or a missing folder: the endpoint returns `show: false`, never a 500. (Task 1)
5. Deleting from Biggest recordings removes the row in place and does not reload Settings. (Task 4)

---

### Task 1: Server fields and storage endpoints

**Files:**
- Modify: `app/routes/tv.py` (`recording_json` ~594, new route near `tv_recordings` ~1829)
- Modify: `app/routes/settings.py` (near `storage_info` ~2316, `_space` ~2293)
- Modify: settings save path for `storage_bar` (same form handler as Storage)
- Test: `tests/test_tv_api.py`, `tests/test_storage.py`

**Interfaces:**
- Produces: recording JSON fields `watched: bool`, `bytes: int | None` (None while recording).
- Produces: `GET /api/tv/storage` (any signed-in client, allowed in demo) -> `{"show": bool, "used_percent": int, "free": int, "total": int, "low": bool}`; measures `recorder.rec_root()`.
- Produces: `GET /api/storage/biggest` (admin, under `_ADMIN_PREFIX`) -> `{"items": [{"id", "title", "subtitle", "bytes", "begins_at"}]}`, 20 largest finished recordings, bytes desc.
- Produces: setting `storage_bar` ("1"/"0") saved by `POST /settings/recorder` partial save.

- [ ] Step 1: Tests: `test_recording_json_has_watched_and_bytes` (watched_through_at set -> true, unset -> false; bytes from column), `test_tv_storage_hidden_by_default` (`show` false), `test_tv_storage_shows_percent_when_on` (monkeypatch `shutil.disk_usage` to total=100, free=25 -> used_percent 75, low per threshold), `test_tv_storage_zero_total_is_hidden` (total 0 -> show false, 200), `test_biggest_orders_by_size_and_skips_recording` (3 rows, one state recording -> 2 rows biggest first), `test_biggest_is_admin_only`.
- [ ] Step 2: Run them, expect FAIL.
- [ ] Step 3: Implement. Reuse `_space()`; keep `/api/storage` unchanged.
- [ ] Step 4: Run `scripts/test.sh --unit tests/test_tv_api.py tests/test_storage.py`, expect PASS.
- [ ] Step 5: Commit "Recordings API: watched and size; storage bar endpoint; biggest recordings".

### Task 2: Web Schedules page and tab

**Files:**
- Create: `app/templates/schedules.html` (the `#addrule` header, `#plancard`, sub-tabs Scheduled / Sports pass / Season pass, panes `schedule` and `passes`, and their JS moved from `recordings.html`)
- Modify: `app/templates/recordings.html` (keep only the recorded pane and its JS; overlays used by both pages move to a shared partial `app/templates/_rule_panel.html` if the recorded rows need them, else stay in schedules)
- Modify: `app/routes/passes.py` (`/schedules` route, `/passes` -> `/schedules`, `/recordings?sub=schedule|sports|season` -> `/schedules?sub=...`)
- Modify: `app/templates/base.html:237-252` (tabs Home, Guide, Recordings, Schedules; `nav=='schedules'`)
- Test: `tests/ui/test_chrome.py`, `tests/ui/test_recordings.py`, new `tests/ui/test_schedules.py`, and every UI test listed in the spec's Tests line that clicks the old sub-tabs (switch them to `/schedules`)

**Interfaces:**
- Produces: route `/schedules?sub=schedule|sports|season`, nav key `schedules`, `data-t="schedules"`.

- [ ] Step 1: Tests: `test_the_tabs_are_the_expected_ones_and_they_fill_the_bar` asserts `["Home","Guide","Recordings","Schedules"]`; `test_schedules_has_the_set_to_record_sub_tabs` (Scheduled, Sports pass, Season pass); `test_old_links_land_on_schedules` (`/passes`, `/recordings?sub=season` -> `/schedules` with Season pass active); `test_recordings_has_no_set_to_record`; `test_rec_link_still_opens_a_recording` (`/recordings?rec=<id>`).
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement. Move code, do not rewrite it.
- [ ] Step 4: Update the other UI tests to open `/schedules`; run `scripts/test.sh --ui tests/ui/`, expect PASS.
- [ ] Step 5: Commit "Web: Schedules tab holds what is set to record".

### Task 3: Web Recordings search, views, filter, Unwatched

**Files:**
- Modify: `app/templates/recordings.html` (recorded JS ~1415-1671: `draw()`)
- Modify: `app/static/css/app.css` (reuse `.searchbox` with an always-open variant `.searchbox.fixed`)
- Test: `tests/ui/test_recordings.py`

**Interfaces:**
- Consumes: `watched` from Task 1.
- Produces: localStorage keys `ce-rec-view` (`program`|`airtime`), `ce-rec-cat`, `ce-rec-unwatched`.

- [ ] Step 1: Tests (seed recordings: two Friends episodes, one movie, one watched game): `test_search_filters_by_title_episode_and_channel`, `test_search_with_no_match_says_so_and_clear_restores`, `test_program_view_groups_shows_newest_first_inside`, `test_air_time_view_is_newest_first_flat`, `test_filter_works_in_both_views`, `test_unwatched_hides_watched`, `test_unwatched_all_watched_shows_empty_line`, `test_choices_survive_reload`.
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement in `draw()`: filter (search, category, unwatched) then either group (Program) or flat sort (Air time). Search matches case-insensitive substring on title, subtitle, channel name, channel number. Empty text: "No recordings match".
- [ ] Step 4: Run `scripts/test.sh --ui tests/ui/test_recordings.py`, expect PASS.
- [ ] Step 5: Commit "Web: search recordings, Program and Air time views, Unwatched".

### Task 4: Web storage switch, header bar, Biggest recordings

**Files:**
- Modify: `app/templates/_settings.html:722-760` (switch "Show how full storage is"; list "Biggest recordings")
- Modify: `app/static/js/app.js:851-865` (fill the list, delete in place via the existing `/api/tv/recordings/{id}/delete`)
- Modify: `app/templates/base.html` (bar in header right, before `#gearbtn`; hidden unless `show`)
- Modify: `app/static/css/app.css` (`.storebar`, amber when low)
- Test: new `tests/ui/test_storage_bar.py`

**Interfaces:**
- Consumes: `/api/tv/storage`, `/api/storage/biggest`, setting `storage_bar` (Task 1).

- [ ] Step 1: Tests: `test_bar_hidden_by_default`, `test_turning_it_on_shows_the_bar_with_percent`, `test_bar_is_amber_when_low` (monkeypatched space), `test_biggest_list_biggest_first`, `test_delete_from_biggest_removes_the_row_in_place`.
- [ ] Step 2: Run, expect FAIL.
- [ ] Step 3: Implement. The bar's title text: "<N>% full, <free> free".
- [ ] Step 4: Run `scripts/test.sh --ui tests/ui/test_storage_bar.py`, expect PASS.
- [ ] Step 5: Commit "Storage bar in the header and Biggest recordings in Settings".

### Task 5: iPhone and iPad

**Files:**
- Create: `clients/apple/Phone/SchedulesView.swift` (the "Set to record" part of `Phone/RecordingsView.swift`: booking picker, `ScheduleSection`, pass grid, + button)
- Modify: `clients/apple/Phone/RecordingsView.swift` (remove that part; add search field styled like `GuideSearchField` with id `recordingSearch`, Program/Air time picker id `recordingView`, filter picker, Unwatched toggle id `recordingUnwatched`; `@AppStorage` for the three choices)
- Modify: `clients/apple/Phone/RootView.swift:38-50` (Schedules tab, tag `schedules`, icon `calendar`, between Recordings and Settings)
- Modify: `clients/apple/Shared/Models.swift:69` (`watched: Bool?`, `bytes: Int?`, decode optional), new `StorageInfo` model
- Modify: `clients/apple/Shared/Theme.swift:67` (`TabBrand` gets the bar right-justified on the logo line on iPhone/iPad, from `/api/tv/storage`, hidden when `show` is false; `#if os(iOS)` only)
- Test: `clients/apple/UITests/Phone/RecordingRowsTests.swift` and the Phone tests that look for "Set to record" (go to the Schedules tab), new `UITests/Phone/RecordingsViewsTests.swift`

- [ ] Step 1: UITests: `testTheTabsAreHomeGuideRecordingsSchedulesSettings`, `testSearchFiltersRecordings`, `testAirTimeIsNewestFirst`, `testUnwatchedHidesWatched`, `testStorageBarShowsWhenTurnedOn`; move agenda/calendar tests to the Schedules tab.
- [ ] Step 2: Run on the iPhone simulator via the VM, expect FAIL.
- [ ] Step 3: Implement. Share the list logic in a pure function `RecordingList.arrange(_ items: [Recording], search: String, view: RecordingsView.Mode, category: String, unwatchedOnly: Bool) -> [RecordingGroup]` in `Shared/RecordingList.swift` so the TV uses the same one.
- [ ] Step 4: Run the touched test classes on iPhone then iPad (one after the other, never in parallel), expect PASS.
- [ ] Step 5: Commit "iPhone and iPad: Schedules tab, recordings search and views, storage bar".

### Task 6: Apple TV

**Files:**
- Create: `clients/apple/TV/SchedulesView.swift` (from the "Set to record" part of `TV/RecordingsView.swift`)
- Modify: `clients/apple/TV/RecordingsView.swift` (search via `.searchable` like `GuideSearchScreen`, view, filter, Unwatched; uses `RecordingList.arrange` from Task 5)
- Modify: `clients/apple/TV/RootView.swift:31-36` (Schedules tab between Recordings and Settings)
- Test: `UITests/TV/RecordingRowsTVTests.swift` and TV tests that look for "Set to record"; new `UITests/TV/RecordingsViewsTVTests.swift`

**Interfaces:**
- Consumes: `RecordingList.arrange` (Task 5), model fields (Task 5).

- [ ] Step 1: UITests: `testTheTabsMatchThePhone`, `testSearchFiltersRecordings`, `testAirTimeIsNewestFirst`, `testUnwatchedHidesWatched`.
- [ ] Step 2: Run on Apple TV 4K simulator, expect FAIL.
- [ ] Step 3: Implement.
- [ ] Step 4: Run touched TV classes, expect PASS.
- [ ] Step 5: Commit "Apple TV: Schedules tab, recordings search and views".

### Task 7: Home rows capped at 10, thousands of recordings

**Files:**
- Modify: `app/routes/tv.py` (`/api/tv/home` ~870: recent `LIMIT 10`, on_now first 10, add `recent_more: bool`, `on_now_more: bool`)
- Modify: `app/templates/home.html` (a "See all" card at the end of a row when `*_more`; recent -> `/recordings?view=airtime`, on now -> `/guide`)
- Modify: `app/templates/recordings.html` (accept `?view=airtime`; draw 100 at a time with a "Show more" button)
- Modify: `clients/apple/Phone/HomeView.swift`, `clients/apple/TV/HomeView.swift` ("See all" card switches to the Recordings tab with Air time, or the Guide tab)
- Modify: `clients/apple/Phone/RecordingsView.swift`, `clients/apple/TV/RecordingsView.swift` (100 at a time with "Show more", or a `LazyVStack` that only builds visible rows; pick the one that keeps focus working on tvOS)
- Test: `tests/test_tv_api.py` (`test_home_rows_are_capped_at_10`, `test_recordings_api_with_5000_is_under_2_s` seeding 5,000 rows), `tests/ui/test_home.py` (`test_see_all_opens_recordings_in_air_time`), `tests/ui/test_recordings.py` (`test_show_more_adds_100`, `test_search_finds_a_row_beyond_the_first_100`), Apple UITests `testHomeRowStopsAtTenWithSeeAll` (Phone and TV)

- Also test (owner "rock solid"): `test_search_keystroke_under_100ms_with_5000` (Playwright timing), `test_odd_rows_do_not_break_the_list` (no title, no channel, zero length, still recording, 500 episodes of one show, accented and emoji titles; search "cafe" finds "Café"), Apple UITests seeded with 5,000 (`CE_SEED_RECORDINGS=5000` on the test server) for list, search and Show more on iPhone and Apple TV.

- [ ] Step 1: Write the tests, run, expect FAIL.
- [ ] Step 2: Implement. If the 5,000 API test is over 2 s, profile `recording_json` (likely `recorder.view_info` per row) and batch it.
- [ ] Step 3: Run the touched suites, expect PASS.
- [ ] Step 4: Commit "Home rows stop at 10 with See all; Recordings stays quick with thousands".

### Task 8: Docs, version, release

- [ ] Step 1: Wiki pages that describe Recordings or the tabs (grep `ce-wiki-pages` for "Set to record" and "Recordings tab"); add Schedules and the storage bar. CHANGELOG entry under the next patch version, `app/version.py` bump.
- [ ] Step 2: Full server suite `scripts/test.sh`, expect 0 failed.
- [ ] Step 3: Release server (push main, CI green, tag), deploy mightymouse with the full flag list, check `/recordings`, `/schedules`, storage bar live.
- [ ] Step 4: Apple builds wait until tvOS 1.0 is approved; then bump TV and phone builds and upload.
