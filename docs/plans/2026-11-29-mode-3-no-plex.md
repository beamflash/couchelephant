# Mode 3: No Plex, plus IPTV and Schedules Direct Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** CouchElephant runs as a complete DVR with no Plex: its own guide (XMLTV, Schedules Direct), its own tuners (HDHomeRun and M3U playlists) and its own library, while Plex houses see no change.

**Architecture:** A `guide_sources` table and a small `app/guides/` package make the guide pluggable; the Plex sync becomes the first kind (`plex`), then `xmltv` and `sd` join it. A `plex_set_up()` gate decides whether any Plex client is built. M3U playlists become a second tuner kind in `app/tunerbox.py`, captured through ffmpeg into the same `broadcast.ts`. Finished recordings move into a `library_folder` when no Plex handover is on. Each phase ships on its own.

**Tech Stack:** Python 3 / FastAPI / httpx / sqlite, Jinja + plain JS, ffmpeg, pytest + Playwright, Swift / SwiftUI + XCUITest in the funtimes VM.

**Spec:** `docs/specs/2026-11-29-mode-3-no-plex.md` (read it first; its "Decisions after review" section is binding).

## Before you start

- [ ] Check usage: run `usage5h` and `usage7d`. At 92% or more on either, stop and tell the owner.
- [ ] Read the spec in full, including "Decisions after review". Read `docs/plans/2026-11-27-several-tuners.md` for house style.
- [ ] Work on `main`. No branches, no worktrees unless the owner asks.
- [ ] No AI attribution in any commit, tag or release: no Co-Authored-By line, no "Generated with" line.
- [ ] Before the Phase 4 release (Task 24), check robby@beamflash.com for a Schedules Direct reply to the 2026-11-29 approval request. The answer decides the value of `SD_ENABLED` (Task 20).
- [ ] Production is a Plex house. Every phase must leave Modes 1 and 2 unchanged. Task 1 writes the regression file that every release re-runs.

## Global Constraints

- No emoji and no em dash anywhere (code, comments, copy, commits, docs).
- Comments: short and human, the house style of the file you edit.
- Patch version bumps only: Phase 1 = 1.5.49, Phase 2 = 1.5.50, Phase 3 = 1.5.51, Phase 4 = 1.5.52, Phase 5 = 1.5.53. Current is 1.5.48 (`app/version.py`).
- The server is free and complete. No code in `app/` reads an unlock state or a purchase state. Task 1 adds a test that greps for it.
- A playlist URL, an SD password or SHA1, a station id or guide text never appears in a log, report, notice, API reply or page. Logs name a playlist by its name.
- SD: `User-Agent: CouchElephant/<version>`, `Accept-Encoding: gzip, deflate`, token valid 24 h (max 100 token requests a day), store SHA1 hex only, sync at most once an hour, at most 5000 ids per request, 4 lineups per account, 6 lineup adds per 24 h.
- `program_guid` prefixes: `plex://...` (unchanged), `sd:<programID>`, `xmltv:<source id>:<key>`.
- Same station on two tuner kinds = two channel rows; `channels.vcn` stays the key (spec decision 1).
- `dry_run` is Plex-only: off and hidden with no Plex (decision 6).
- No Plex words ("Plex", "In Plex", "Plex records this", "Record with Plex instead") on the web or in the apps when `plex_set_up()` is false.
- Commits name their paths: `git add <files>` then `git commit <paths> -m "..."`. Never `git add -A` or `git commit -a`.
- Public repo: no host names, LAN addresses or people's names in code, tests or docs.
- Python tests: `.venv/bin/python -m pytest <path> -v`, or `scripts/test.sh --unit -k <name>`. Lint: `.venv/bin/ruff check app tests`. Browser: `scripts/test.sh --ui -k <name>`. Full suite: `scripts/test.sh`.
- Apple code lives in `clients/apple` (private nested repo; commit with `git -C clients/apple`). Builds and tests run in the funtimes VM only (skill apple-mac-deploy).

## Review Focus

1. A playlist URL like `http://user:pass@host/get.php?username=u&password=p` in a report, log line, notice, API reply and an exception message. Must never appear. Tested in Task 17.
2. An XMLTV file of hundreds of MB, gzip, with bad time offsets or channels with no id. Memory stays flat, the sync does not stop, bad entries are counted. Tested in Task 6.
3. A guide source removed while a recording from it is running or an upcoming booking depends on it. The running recording is untouched; upcoming bookings found only through that source are cancelled and counted in the dialog. Tested in Task 10.
4. Two playlist channels (or one playlist channel and one HDHomeRun channel) that want the same number. The first by rule order keeps it, the other gets the next free number and is marked. Tested in Task 14.
5. SD returns 4009 or 4010 (too many logins or IPs) or 3000 offline mid-sync. The code backs off per the table, does not hammer, and never retries a token request more than the daily cap allows. Tested in Task 21.

---

## Phase 1: the guide-source layer (pure refactor, 1.5.49)

### Task 1: Regression guard and the no-unlock test

**Files:**
- Create: `tests/test_modes_unchanged.py`, `tests/test_no_unlock_check.py`
- Create: `tests/fake_noplex.py` (a `NoPlex` guard: patches `app.plex.Plex.__init__` to raise `AssertionError("Plex was built in a house with no Plex")`; used from Phase 2)

**Interfaces:**
- Produces fixture `plex_house` (existing `synced` fixture plus one finished handover) and `no_plex_guard` (autouse-off, opt in per test) in `tests/conftest.py`.

- [ ] **Step 1: Write the tests.** `test_modes_unchanged.py` with the `synced` fixture: `test_plex_guide_counts_are_pinned` (programs, airings, channels counts after `sync.full_sync()` equal fixed numbers read from the fake Plex data), `test_a_pass_books_through_plex_template` (a pass books; `plex_subscriptions` row exists; `recorder` is `plex`), `test_a_ce_recording_hands_over_to_plex` (existing handover flow ends `in_plex`), `test_settings_page_names_plex`. `test_no_unlock_check.py`: `test_nothing_in_app_reads_an_unlock_state` greps `app/` for `unlock`, `entitle`, `paywall`, `purchase`, `storekit`, `subscribed` (case-insensitive) outside comments in `app/static/vendor`; expects no hits.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_modes_unchanged.py tests/test_no_unlock_check.py -v`. Expected: PASS on current main (these pin today's behavior; fix any assertion that guessed wrong, never the app).
- [ ] **Step 3: Commit** `Tests: pin Plex-house behaviour and the no-unlock rule`.

### Task 2: guide_sources table and the Plex kind

**Files:**
- Create: `app/guides/__init__.py` (registry, `Source` base, `run_due`, `plex_set_up`), `app/guides/plex.py` (wraps `sync.full_sync`)
- Modify: `app/db.py` (schema near line 465: new table `guide_sources`; MIGRATIONS at line 574: `programs.source_id INTEGER`, `channels.guide_source_id INTEGER`; `init()` at 717 seeds one `plex` row when `plex_url` and `plex_token` are set)
- Modify: `app/web.py:431-436` (`sync_loop`) to call `guides.run_due()` then `passes.run_passes()`
- Test: `tests/test_guide_sources.py`

**Interfaces:**
- Table `guide_sources(id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, settings TEXT DEFAULT '{}', enabled INTEGER DEFAULT 1, last_ok_at INTEGER, last_error TEXT, next_run_at INTEGER DEFAULT 0, added_at INTEGER)`. `settings` is JSON via `db.js`/`db.unjs`.
- `guides.plex_set_up() -> bool`: `plex_url` and `plex_token` both set. Replaces the inline test at `web.py:434` and `account._configured` body (Task 4 widens it).
- `guides.Source` (abstract): `kind: str`, `run(row) -> tuple[bool, str]` (ok, short detail), `purge_counts(row) -> dict`, `purge(row) -> dict`, `interval_seconds(row) -> int`.
- `guides.register(kind: str, cls)`, `guides.sources(enabled_only=False) -> list[Row]`, `guides.run_due(now: int | None = None) -> list[tuple[int, bool, str]]`: runs each enabled source whose `next_run_at <= now`, sets `last_ok_at`, `last_error`, `next_run_at = now + interval_seconds`, never raises, one source failing does not stop the next.
- `guides.plex.PlexSource.run` calls `sync.full_sync()` unchanged and returns its `(ok, detail)`. Interval is the existing `sync_minutes` setting (default 60).

- [ ] **Step 1: Write the failing tests** in `tests/test_guide_sources.py`: `test_a_plex_house_gets_one_plex_source_row` (init with Plex settings seeds one row, twice is still one), `test_a_house_with_no_plex_gets_no_row`, `test_run_due_runs_a_due_source_and_sets_next_run`, `test_one_failing_source_does_not_stop_the_next` (register a fake kind that raises), `test_a_disabled_source_is_skipped`, `test_the_plex_kind_calls_full_sync_once` (monkeypatch `sync.full_sync`, count calls), `test_sync_loop_still_runs_passes_after_a_good_sync`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_guide_sources.py -v`. Expected: FAIL (no module).
- [ ] **Step 3: Implement** the table, migrations, package and `sync_loop` change. `sync_loop` keeps its `sync_minutes` pause and its `asyncio.to_thread` shape. Do not change `sync.py`.
- [ ] **Step 4: Run** the new tests, `tests/test_modes_unchanged.py`, then the full suite `scripts/test.sh`. Expected: PASS, with no existing test edited.
- [ ] **Step 5: Commit** `Guide: a table of guide sources, Plex as the first kind`.

### Task 3: Source-neutral program keys and Phase 1 release

**Files:**
- Create: `app/guides/keys.py` (`guid_source(guid) -> str`, `make_xmltv(source_id, key) -> str`, `make_sd(program_id) -> str`)
- Modify: `app/sync.py:27` (`_airing_id` stays; add no behavior), `app/sync.py:60` (`_upsert_program` sets `source_id` to the Plex source row id)
- Test: `tests/test_guide_keys.py`
- Modify: `app/version.py`, `CHANGELOG.md`

**Interfaces:**
- `guides.keys.guid_source("plex://show/abc") == "plex"`, `"sd:EP0123"` is `"sd"`, `"xmltv:3:abc"` is `"xmltv"`, anything else `"plex"` (old rows keep working).

- [ ] **Step 1: Write the failing tests** for the three helpers, a bad value, and `test_existing_plex_airing_ids_do_not_change` (the id of every airing in the `synced` fixture equals its value before the change).
- [ ] **Step 2: Run** `tests/test_guide_keys.py`. Expected: FAIL.
- [ ] **Step 3: Implement** the helpers and the one `source_id` write.
- [ ] **Step 4: Release checklist.**
  - [ ] Full suite `scripts/test.sh`; only known local-environment failures may fail. `tests/test_modes_unchanged.py` must pass.
  - [ ] Opus review of the Phase 1 diff (`git diff v1.5.48..HEAD`); fix every real finding.
  - [ ] Bump `VERSION` in `app/version.py` to 1.5.49; add a `CHANGELOG.md` entry ("Internal: the guide is read through a list of sources; nothing changes for Plex").
  - [ ] Tag and release per `docs/RELEASING.md` (`git tag v1.5.49 && git push origin main v1.5.49`), then deploy with `deploy.sh`; check the live Guide page loads and a sync finishes.
- [ ] **Step 5: Commit** `Guide: source-neutral program keys` and `Release 1.5.49`.

---

## Phase 2: no Plex, XMLTV, library, Welcome (1.5.50)

### Task 4: The Plex gate

**Files:**
- Modify: `app/guides/__init__.py` (`plex_set_up`), `app/routes/_shared.py:113` (`_plex()` returns `None` when not set up; add `plex_or_none()`), `app/routes/account.py:17` (`_configured`), `app/passes.py:1086,1091,1212`, `app/handover.py:459`, `app/recart.py:309-328`, `app/web.py:373-379` (`_find_tuners`), `app/routes/record.py:455-500`, `app/sync.py:1329` (`_attempt_sync` is only reached through the Plex source)
- Test: `tests/test_no_plex_start.py`

**Interfaces:**
- `account._configured() -> bool`: `plex_set_up()` or (at least one enabled tuner box and one enabled guide source). Uses `tunerbox.rows(enabled_only=True)` and `guides.sources(enabled_only=True)`.
- Every site above checks `plex_set_up()` before building `Plex(...)`, and returns its no-Plex result: `recart.tick` skips the Plex branch, `handover.delete` skips the `in_plex` branch only for rows that are not `in_plex`.
- Fixture `no_plex` in `tests/conftest.py`: clears Plex settings, turns on the `NoPlex` guard from Task 1.

- [ ] **Step 1: Write the failing tests** with `no_plex`: `test_configured_is_true_with_a_tuner_and_a_guide_source`, `test_configured_is_false_with_only_a_tuner`, `test_every_page_loads_with_no_plex` (GET `/`, `/guide`, `/recordings`, `/passes`, `/settings`, `/tv`, `/api/tv/tuners`: none 4xx or 5xx), `test_recart_tick_builds_no_plex`, `test_handover_delete_of_a_finished_recording_builds_no_plex`, `test_the_recorder_loop_runs_with_no_plex`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_no_plex_start.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the gate at each anchor. Never wrap a Plex call in a bare try to hide it: the guard test must catch a missed site.
- [ ] **Step 4: Run** the new tests, `tests/test_modes_unchanged.py`, `tests/test_api.py`, `tests/test_recorder.py`. Expected: PASS.
- [ ] **Step 5: Commit** `No Plex: nothing builds a Plex client when Plex is not set up`.

### Task 5: Guide channels and linking

**Files:**
- Create: `app/guides/linking.py`
- Modify: `app/db.py` (new table `guide_channels`; MIGRATIONS: `channels.guide_channel_id INTEGER`, `channels.guide_link_by TEXT`)
- Test: `tests/test_linking.py`

**Interfaces:**
- Table `guide_channels(id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, ext_id TEXT NOT NULL, name TEXT, callsign TEXT, number_hint TEXT, logo_url TEXT, UNIQUE(source_id, ext_id))`.
- `linking.link_all(source_id: int | None = None) -> dict` returns `{"linked": n, "unlinked": n}`. Rules in spec order: (1) M3U `tvg-id` equals `guide_channels.ext_id` (XMLTV), (2) SD lineup number equals HDHomeRun `GuideNumber`, (3) name or call sign equal ignoring case and spaces, (4) else unlinked. A link the user set (`guide_link_by = 'user'`) is never changed.
- `linking.set_link(vcn: str, guide_channel_id: int | None) -> None` marks `guide_link_by = 'user'`.
- `linking.normal(name: str) -> str` (lowercase, no spaces or punctuation).

- [ ] **Step 1: Write the failing tests:** one per rule in order, `test_a_user_link_survives_a_relink`, `test_an_unlinked_channel_stays_listed`, `test_ambiguous_name_match_stays_unlinked` (two guide channels with the same normal name: no guess).
- [ ] **Step 2: Run** `tests/test_linking.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_linking.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Guide: guide channels and the linking rules`.

### Task 6: The XMLTV source

**Files:**
- Create: `app/guides/xmltv.py`, `tests/fake_xmltv.py` (writes small and huge generated files; serves them over a local HTTP server, plain and gzip)
- Test: `tests/test_xmltv.py`

**Interfaces:**
- `XmltvSource` registered as kind `xmltv`. Settings JSON: `{"location": str, "hours": int = 12, "offset_hours": int = 0}`. `location` is an http(s) URL or a file path; treated as a secret (never logged, never in a reply).
- `xmltv.parse(stream, source_id: int, offset_hours: int = 0, now: int = ...) -> dict` streams with `xml.etree.ElementTree.iterparse` and clears elements; writes `guide_channels`, `programs` (`program_guid = xmltv:<source id>:<key>`), `airings`. Key is `episode-num system="dd_progid"` when present, else a hash of title, sub-title, episode-num and start. Series key for passes is the `dd_progid` series part, else the title. Returns counts `{"channels", "programs", "airings", "skipped"}`.
- Gzip is detected by magic bytes, not by name. Airings that ended before `now` are dropped; rows older than the file's reach are tidied by `xmltv.tidy(source_id)`.

- [ ] **Step 1: Write the failing tests:** `test_a_small_file_fills_channels_programs_airings`, `test_gzip_url_and_file_both_load`, `test_dd_progid_is_the_key_when_present` and `test_the_hash_key_is_stable_across_two_runs`, `test_a_channel_without_an_id_is_skipped_and_counted` (Review Focus 2), `test_bad_offsets_are_fixed_by_offset_hours`, `test_a_huge_file_is_streamed` (generated 300 MB file; peak RSS growth under 150 MB via `resource.getrusage`; mark `@pytest.mark.slow` and run in the release step), `test_a_failed_download_sets_last_error_and_keeps_old_guide`, `test_the_location_never_shows_in_last_error_or_logs` (location holds `user:pass@`; scan `last_error` and captured log).
- [ ] **Step 2: Run** `tests/test_xmltv.py`. Expected: FAIL.
- [ ] **Step 3: Implement**, then call `linking.link_all(source_id)` at the end of `run`.
- [ ] **Step 4: Run** `tests/test_xmltv.py` and `tests/test_linking.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Guide: an XMLTV source that streams its file`.

### Task 7: Book, pass and cancel without Plex

**Files:**
- Modify: `app/routes/record.py:455-500` (cancel), the booking route in the same file, `app/passes.py:582` (`templates`), `:640-700` (`_schedule`), `:1086` (`rehome`), `:1205-1217` (`run_passes`), `pass_recorder` at the end of the section after `_schedule`
- Modify: `app/recorder.py:72-80` (`default_choice`: with no Plex, always `"couchelephant"`)
- Test: `tests/test_no_plex_booking.py`

**Interfaces:**
- With `plex_set_up()` false: `pass_recorder(p)` returns `"couchelephant"`; `run_passes` builds no `Plex`; `default_choice()` returns `"couchelephant"`; booking a one-off creates a `recordings` row with `recorder = 'couchelephant'` and no call to `plex.template` or `plex.find_subscription`.
- Spec decision 2 helper `passes.plex_can_record(row) -> bool`: true only when Plex is set up and the airing's channel guide is the Plex source. `record.py` refuses a `recorder=plex` request for other channels with `{"ok": false, "error": "Only CouchElephant can record this channel."}`.
- Spec decision 5: `passes.match_airings` falls back to series title plus channel when the stored series key matches nothing. A pass with no airing for 14 days after a source change raises notice `pass_no_match_after_source_change` through `health`.

- [ ] **Step 1: Write the failing tests** with `no_plex`: `test_a_one_off_books_with_no_plex_call`, `test_a_series_pass_books_with_no_plex_call`, `test_a_pass_survives_a_move_to_another_guide_source` (same title and channel, new key, still matches), `test_a_pass_with_no_airing_for_14_days_gets_a_notice`, `test_plex_recorder_is_refused_for_a_non_plex_channel` (mixed house, `plex_house` fixture plus an xmltv channel), `test_cancel_a_booking_with_no_plex`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.** In a Plex house nothing changes for Plex-guide channels (the mixed rule only adds the refusal).
- [ ] **Step 4: Run** the new tests, `tests/test_passes.py`, `tests/test_pass_delete.py`, `tests/test_modes_unchanged.py`. Expected: PASS.
- [ ] **Step 5: Commit** `No Plex: bookings and passes record with CouchElephant`.

### Task 8: The library folder and finished recordings

**Files:**
- Modify: `app/handover.py:49` (`why_unavailable`), `:134` (`relative_path` reused), `:201` (`target_dir`), `:347-398` (`due`, `tick`), `:451` (`_library_present`), `app/folders.py:250-272` (`_root_settings`, `library_roots`; `library_folder` root added, worded without "Plex" when not set up), `app/db.py` (setting default `library_folder`)
- Create: `app/library.py` (`library_dir() -> str`, `file_into_library(rec) -> str`)
- Test: `tests/test_library.py`

**Interfaces:**
- `library.library_dir()`: setting `library_folder`, else `<REC_DIR>/library` (`/recordings/library` in Docker). Created on first use.
- `library.file_into_library(rec) -> str`: renames `{uid}/broadcast.ts` to `handover.relative_path(rec, library_dir())` (same filesystem so a rename; falls back to the existing `_copy` when not), stores `rec["plex_path"]`'s sibling column `library_path`, state stays `finished` (builder call: no new state; the player reads `library_path`). Idempotent.
- `handover.tick` calls `file_into_library` for a finished recording when handover is not on (always with no Plex, and in a Plex house with handover off, per decision 7), once its viewing copy and ad map are done. With handover on later, `hand_over` reads from the library path like any other source file.
- Decision 8: HLS viewing copy stays under `{uid}` until the existing tidy rule; playback then uses on-demand HLS from `library_path`. `recorder.ensure_view` takes the library path as a source.
- Migration: `recordings.library_path TEXT`.

- [ ] **Step 1: Write the failing tests:** `test_a_finished_recording_moves_into_the_library_layout`, `test_it_stays_finished_and_playable` (GET its playback route, 200), `test_the_move_is_a_rename_on_one_filesystem` (inode unchanged), `test_two_recordings_with_one_name_do_not_overwrite`, `test_a_plex_house_with_handover_off_files_into_the_library`, `test_turning_handover_on_later_hands_over_a_library_recording`, `test_folder_check_words_have_no_plex_when_plex_is_not_set` (`folders.cannot_write` text).
- [ ] **Step 2: Run** `tests/test_library.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_library.py tests/test_handover_numbering.py tests/test_folders.py tests/test_recorder.py tests/test_modes_unchanged.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Library: recordings file into the CouchElephant library when Plex does not take them`.

### Task 9: Delete and keep rules

**Files:**
- Modify: `app/handover.py:459` (`delete`), `app/db.py` (MIGRATIONS: `passes.keep TEXT DEFAULT 'all'`, `passes.keep_n INTEGER`, `recordings.watched_at INTEGER`), `app/passes.py` (new `keep_next_delete(p) -> list`), `app/recorder.py` (new `tidy_keep(now)` called from the recorder loop), `app/routes/passes.py` (set the keep rule), `app/routes/tv.py` (delete route reads no Plex), settings key `oneoff_keep`, `oneoff_keep_days`
- Test: `tests/test_keep_rules.py`

**Interfaces:**
- Pass `keep` is `all` (default), `last_n` (uses `keep_n`), or `days_after_watched` (uses `keep_n` as days). One-off setting `oneoff_keep` is `all` or `days_after_watched`.
- `recorder.tidy_keep(now: int | None = None) -> list[int]` deletes by the rule and returns deleted recording ids. Only recordings that are not `in_plex` (a recording handed to Plex follows Plex).
- `GET /api/passes/{id}` carries `keep_next: [{"id", "title", "when"}]`, what the rule will delete next, so the page can say it.
- `handover.delete(rec)` with a non-`in_plex` row never builds a Plex client.

- [ ] **Step 1: Write the failing tests:** `test_keep_all_deletes_nothing`, `test_keep_last_3_deletes_the_oldest_beyond_three`, `test_delete_n_days_after_watched`, `test_a_recording_in_plex_is_never_deleted_by_a_keep_rule`, `test_a_pass_page_says_what_it_will_delete_next`, `test_manual_delete_with_no_plex_builds_no_plex`, `test_an_unwatched_recording_is_not_deleted_by_days_after_watched`.
- [ ] **Step 2: Run** `tests/test_keep_rules.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** `watched_at` is set from the existing resume/position path when a recording reaches its end.
- [ ] **Step 4: Run** `tests/test_keep_rules.py tests/test_pass_delete.py tests/test_modes_unchanged.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Keep rules: keep all, the last N, or delete N days after watched`.

### Task 10: Remove a source with counts and the red confirm

**Files:**
- Create: `app/purge.py` (`counts(source_or_playlist) -> dict`, `purge(...) -> dict`), `app/templates/_confirm_remove.html` (the red dialog partial), `app/static/js/confirm_remove.js`
- Modify: `app/routes/settings.py` (new routes below), `app/guides/__init__.py` (`Source.purge_counts` and `Source.purge` called by `app/purge.py`)
- Test: `tests/test_purge.py`, `tests/ui/test_remove_source.py`

**Interfaces:**
- `GET /api/guide-sources/{id}/remove-preview` returns `{"lineups": n, "days_of_guide": n, "pictures": n, "cancels": n, "recordings_stay": n, "text": str}`. `text` is the dialog sentence, for example `Removes 3 lineups, 14 days of guide, 2,140 pictures, and cancels 6 upcoming recordings. Your 41 recordings stay.` Zero parts are left out.
- `DELETE /api/guide-sources/{id}` requires form `confirm=1`; without it, 400 and nothing changes. Admin only.
- Purge removes: the source's stored settings and login, its `guide_channels`, links to them (`channels.guide_channel_id` set NULL, channel rows stay), `programs` and `airings` with its `source_id`, cached pictures under the picture cache, picture paths copied onto recordings (they fall back to the drawn title card via `recart`), and cancels bookings that exist only through that source. Recordings, titles, episode text and library file names stay. Passes stay.
- A running recording is untouched (Review Focus 3).
- The dialog has a red Remove button (CSS class `danger`); the same dialog is used for playlists in Task 17.

- [ ] **Step 1: Write the failing tests:** `test_preview_counts_are_real` (seeded source with 2 lineups, N airings, M picture files, K upcoming bookings, J recordings; the numbers match), `test_delete_without_confirm_changes_nothing`, `test_purge_removes_every_trace` (query every table and the picture cache dir for the source id: zero), `test_recordings_titles_and_files_stay`, `test_recording_art_falls_back_to_the_title_card`, `test_a_running_recording_is_not_stopped` (Review Focus 3), `test_a_booking_found_only_through_this_source_is_cancelled_and_one_also_in_another_source_is_not`, `test_passes_stay_and_match_again_after_another_guide_covers_the_channel`. Playwright `test_remove_shows_red_counts_then_deletes`: click Remove, see the sentence with the real counts, assert the confirm button's computed color is red, click it, source row gone.
- [ ] **Step 2: Run** `tests/test_purge.py` and `scripts/test.sh --ui -k remove_source`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** both. Expected: PASS.
- [ ] **Step 5: Commit** `Sources: remove with real counts, a red confirm, and a full purge`.

### Task 11: Guide source and channel settings (web)

**Files:**
- Modify: `app/routes/settings.py` (new routes), `app/templates/_settings.html` (a "Guide sources" block near the recorder block at line 396), `app/static/js/app.js`
- Test: `tests/test_guide_source_routes.py`, `tests/ui/test_guide_sources.py`

**Interfaces:**
- `GET /api/guide-sources` returns `[{"id", "kind", "name", "enabled", "last_ok_at", "last_error", "interval_hours", "next_run_at"}]` and never the location, URL, username, SHA1 or token. `POST /api/guide-sources` form `kind=xmltv`, `name`, `location`, `hours`, `offset_hours` (tests the location once; 400 with a plain error if it cannot be read). `POST /api/guide-sources/{id}` for rename, enable, interval, offset. `POST /api/guide-sources/{id}/refresh` runs now (XMLTV: allowed any time; SD floor is in Task 21). All admin only.
- `GET /api/channels` and `POST /api/channels/{vcn}` (number, hide, favorite, guide link via `linking.set_link`, `prefer` kind). Number clash rule is in Task 14; this task stores the user number in `channels.user_number`.

- [ ] **Step 1: Write the failing tests:** list shape without secrets, add XMLTV (good file), add with a bad path (400, nothing saved), rename, turn off (its airings stay hidden from the guide but not purged), refresh now, 403 for a non-admin, edit a channel number and link. Playwright: add an XMLTV source from Settings, see it listed with "Last result", edit a channel's number and pick a guide link.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_api.py`, `scripts/test.sh --ui -k settings`. Expected: PASS.
- [ ] **Step 5: Commit** `Settings: guide sources and channels`.

### Task 12: Plex words follow the server

**Files:**
- Modify: server info route in `app/routes/tv.py` (add `"plex": bool` from `guides.plex_set_up()`), `app/routes/settings.py:316` (`recorder_status` carries `plex`), `app/templates/home.html:54`, `app/templates/recordings.html:1042,1374`, `app/static/js/ce.js:106`, `app/static/js/app.js:901`, `app/templates/_settings.html` (hide the Plex block, `dry_run` and the handover section when `plex` is false)
- Test: `tests/test_plex_words.py`, `tests/ui/test_no_plex_words.py`

**Interfaces:**
- Templates read `plex` from the page context (`page()` in `_shared.py` adds `plex=guides.plex_set_up()`). JS reads it from `/api/tv/info`.

- [ ] **Step 1: Write the failing tests:** `test_info_says_plex_false_with_no_plex`; `test_no_page_names_plex_with_no_plex` fetches `/`, `/guide`, `/recordings`, `/passes`, `/settings`, `/welcome` and each JS file the pages load, and asserts none of the strings in Global Constraints appears in the rendered HTML or in JS strings shown in the UI (a small allow-list for words inside code, listed in the test); `test_a_plex_house_still_says_plex` (regression). Playwright: with no Plex, open Recordings and Settings, `page.content()` has no "Plex".
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests and `tests/test_modes_unchanged.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Words: no Plex words in a house with no Plex`.

### Task 13: The No Plex Welcome, end to end, and Phase 2 release

**Files:**
- Modify: `app/routes/account.py:21-60` (`/welcome` and its POST), `app/templates/welcome.html`, `app/static/js` for the three steps
- Test: `tests/test_no_plex_e2e.py`, `tests/ui/test_first_run_no_plex.py`

**Interfaces:**
- `/welcome` offers "I use Plex" (today's flow, unchanged) or "No Plex". No Plex shows three steps, each skippable: Tuners (boxes found, Add by address, "Add a playlist" shown disabled until Phase 3), Guide ("XMLTV file or link"; the SD box arrives in Phase 4), Library folder with the permission check (`folders.describe`). `POST /welcome/no-plex` form `timezone`, `preferred_language`; `/welcome` is still open (403) after setup, as today.
- After the last step the guide pulls and the user lands on `/guide` with a progress line from `guides.sources()` states.

- [ ] **Step 1: Write the failing tests.** `test_e2e_no_plex`: start with no Plex settings and the `no_plex` guard; run `/welcome` No Plex with the fake tuner and `fake_xmltv` file; book a one-off and a pass; record from the fake tuner; the recording finishes and files into the library; GET its playback; the guard never fired. Playwright `test_no_plex_welcome_to_guide`: click through the three steps and land on a guide with channels.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Release checklist.**
  - [ ] Full suite `scripts/test.sh` (include the `slow` XMLTV test); `tests/test_modes_unchanged.py` passes; first-run Plex UI tests unchanged and green.
  - [ ] Privacy test now: `tests/test_reportbuild.py::test_guide_source_location_never_in_a_report` (add): a report from a house with an XMLTV location holding `user:pass@` contains neither. Update `app/reportbuild.py:84-127` `server_part` with `"guide_sources": counts by kind and last result code`, and `app/reportscrub.py` to treat `location` as secret. Failing test first.
  - [ ] Opus review of the phase diff; fix every real finding.
  - [ ] Bump to 1.5.50, `CHANGELOG.md`, tag, release, deploy; check the live Plex house is unchanged (Guide loads, a Plex booking page loads, Settings names Plex).
- [ ] **Step 5: Commit** `Welcome: a No Plex path`, then `Release 1.5.50`.

---

## Phase 3: M3U playlists as tuners (1.5.51)

### Task 14: The M3U parser and numbering

**Files:**
- Create: `app/playlist.py`, `tests/data/sample.m3u`
- Modify: `app/db.py` (tables below)
- Test: `tests/test_playlist.py`

**Interfaces:**
- Tables: `playlists(id INTEGER PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL, hours INTEGER DEFAULT 24, max_streams INTEGER DEFAULT 1, user_agent TEXT, headers TEXT DEFAULT '{}', number_start INTEGER, number_from_name INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1, last_ok_at INTEGER, last_error TEXT, added_at INTEGER)` and `playlist_channels(id INTEGER PRIMARY KEY, playlist_id INTEGER NOT NULL, ext_key TEXT NOT NULL, name TEXT, tvg_id TEXT, group_title TEXT, logo_url TEXT, url TEXT NOT NULL, number TEXT, vcn TEXT, enabled INTEGER DEFAULT 1, UNIQUE(playlist_id, ext_key))`. `location` and `url` are secrets.
- `playlist.parse(text_or_stream) -> Iterator[dict]` reads `#EXTINF` with `tvg-id`, `tvg-name`, `tvg-chno`, `channel-number`, `tvg-logo`, `group-title`; quoted and unquoted attribute forms; a missing URL line is skipped and counted.
- `playlist.assign_numbers(playlist_id) -> dict` applies the spec's number rules in order: user number, HDHomeRun `GuideNumber`, `tvg-chno`, `channel-number`, number in `tvg-name` when `number_from_name`, else the next free number in the range (`number_start`, default 1000 for the first playlist, 2000 for the second). A clash keeps the first by that order; the other gets the next free number and `number_clash = 1`.
- `playlist.refresh(playlist_id) -> dict` fetches (URL or path; User-Agent and headers applied), parses, upserts, writes `channels` rows (`vcn` text form) for enabled entries. A playlist over `BIG_PLAYLIST = 500` entries starts every group off (builder choice); a smaller one starts on.

- [ ] **Step 1: Write the failing tests:** each attribute form, `test_numbering_rules_in_order`, `test_a_clash_keeps_the_first_and_moves_the_other` (Review Focus 4, including a clash with an HDHomeRun `GuideNumber`), `test_second_playlist_starts_at_2000`, `test_number_from_name_only_when_the_knob_is_on`, `test_a_big_playlist_starts_with_groups_off`, `test_a_bad_download_keeps_the_old_channels`, `test_entries_missing_a_url_are_counted_not_fatal`.
- [ ] **Step 2: Run** `tests/test_playlist.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_playlist.py tests/test_linking.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Playlists: parse M3U and number the channels`.

### Task 15: The m3u tuner kind in pick and counts

**Files:**
- Modify: `app/tunerbox.py` (`rows` includes playlists as virtual boxes of `kind='m3u'`; `lineup(box)` returns playlist channels; `status(box)` is None), `app/tuner.py:96-214` (`_carry`, `pick`, `_count`, `free`, `total`, `box_tuners`), `app/db.py` (MIGRATIONS: `tuner_boxes.kind TEXT DEFAULT 'hdhr'`)
- Test: `tests/test_tuner_m3u.py`

**Interfaces:**
- A playlist is an `m3u` entry in the `tuner_boxes` table (`address` = `playlist:<id>`, `tuner_count` = `max_streams`, `kind = 'm3u'`), kept in step by `playlist.refresh`. Existing HDHomeRun code paths (`discover`, `broadcast`, `_probe`) skip rows whose kind is not `hdhr`.
- `tuner.pick(vcn)` for an m3u channel returns `[(box, url)]` where `url` is the entry's secret URL. Busy state comes from our own holds only (`tuner.hold`), so `free = max_streams - holds`.
- `tuner.refusal` says `In use by another app` never for m3u; at capacity it raises `NoTunerFree("Every tuner is in use.")` as for HDHomeRun.
- Preference (Settings, Tuner kinds): setting `prefer_kind` is `hdhr`, `iptv` or `none`; `tuner.pick` orders by it when two channel rows for one game exist (Task 17 wires the setting; this task reads it).

- [ ] **Step 1: Write the failing tests:** `test_a_playlist_channel_picks_its_playlist`, `test_max_streams_limits_picks` (1 stream held: `NoTunerFree`), `test_free_and_total_count_playlists`, `test_hdhr_discovery_ignores_m3u_rows`, `test_two_boxes_fixture_tests_still_pass_unchanged` (run `tests/test_tuner_pick.py`), `test_the_pick_error_never_contains_the_url`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_tuner_m3u.py tests/test_tuner_pick.py tests/test_tunerbox.py tests/test_tuner_discovery.py tests/test_recorder_boxes.py tests/test_tuner_routes.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Tuners: a playlist is a tuner with a stream limit`.

### Task 16: Capture through ffmpeg

**Files:**
- Modify: `app/recorder.py` (`Capture._stream`, `Job.start_capture` at 728), `app/ondemand.py` and live start where a tuner URL is opened (grep `tuner.pick` callers)
- Create: `tests/fake_iptv.py` (serves a short TS test pattern over HTTP and as an HLS playlist; a mode that serves a stream ffmpeg cannot copy until audio is re-encoded; a mode that fails)
- Test: `tests/test_capture_m3u.py`

**Interfaces:**
- For an m3u box, `Capture._stream` starts `ffmpeg -i <url> -c copy -f mpegts pipe:1` (with the playlist's User-Agent and headers) and appends its stdout to `broadcast.ts` the same way HTTP bytes are appended; gap and failover logic is unchanged. The command line and URL never reach a log line or `rec.error`; errors use the playlist name.
- A stream that fails to copy gets one retry with `-c:v copy -c:a aac`. A failure after that sets the recording error `Could not read the playlist stream <name>.`
- No failover between m3u and HDHomeRun for one recording (spec: failover stays within HDHomeRun boxes carrying the same `vcn`); two playlists carrying the same `vcn` may fail over.

- [ ] **Step 1: Write the failing tests:** `test_a_playlist_recording_appends_to_broadcast_ts`, `test_the_viewing_copy_and_ad_map_still_run`, `test_a_stream_that_needs_aac_gets_one_retry`, `test_a_failure_after_the_retry_is_a_notice_on_the_recording`, `test_the_url_is_not_in_the_log_or_error` (Review Focus 1), `test_user_agent_and_headers_are_sent` (fake server records them), `test_a_hdhr_recording_is_unchanged` (`tests/test_recorder_boxes.py`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_capture_m3u.py tests/test_recorder.py tests/test_recorder_boxes.py tests/test_ondemand.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Recorder: capture a playlist stream through ffmpeg`.

### Task 17: Playlist settings, the Channels page and privacy

**Files:**
- Modify: `app/routes/settings.py`, `app/templates/_settings.html`, `app/static/js/app.js`, `app/templates/welcome.html` (enable the "Add a playlist (M3U)" button), `app/reportbuild.py:84-127`, `app/reportscrub.py` (playlist `location` and entry URLs are secrets), `app/logring.py` if it needs a filter
- Test: `tests/test_playlist_routes.py`, `tests/test_playlist_privacy.py`, `tests/ui/test_playlists.py`

**Interfaces:**
- `GET/POST /api/playlists`, `POST /api/playlists/{id}` (rename, enable, hours, max_streams, user agent, headers, number_start, number_from_name), `POST /api/playlists/{id}/refresh`, `GET /api/playlists/{id}/groups` and `POST .../groups` (turn groups or single channels on or off), `GET /api/playlists/{id}/remove-preview`, `DELETE /api/playlists/{id}` (confirm required, red dialog from Task 10). No reply carries the URL, path, header values or entry URLs. Admin only.
- Setting `prefer_kind` in Settings, Channels.
- Report: `"playlists": {"count", "channels", "last_codes": [...]}`; no names of providers, no URLs.

- [ ] **Step 1: Write the failing tests:** route shapes; `test_a_playlist_url_with_credentials_is_never_in_a_report` (Review Focus 1: playlist location `http://user:pass@host/get.php?username=u&password=p`, entries with `http://host/live/u/p/123.ts`; build a report with logs and a failed recording; assert `user`, `pass`, `password=p`, `/live/u/p/` absent in `json.dumps(report)`); `test_it_is_not_in_the_app_log_ring`; `test_it_is_not_in_any_api_reply` (hit every `/api/` GET with a playlist present, search bodies); `test_it_is_not_in_a_notice` (force a refresh failure, read `/api/notices`); `test_remove_a_playlist_shows_counts_then_purges`. Playwright: add a playlist from Settings with the fake IPTV server, turn a group off, see the Channels page numbers and the clash mark, remove it through the red dialog.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_reportbuild.py tests/test_reportscrub.py tests/test_report_routes.py`, `scripts/test.sh --ui -k playlists`. Expected: PASS.
- [ ] **Step 5: Commit** `Settings: playlists, the channels list, and nothing secret in reports`.

### Task 18: Mixed houses and "No guide" channels

**Files:**
- Modify: `app/routes/guide.py` (rows with no guide link carry `no_guide: true`), `app/templates` guide partials, `app/passes.py` (`rehome`), `app/guides/linking.py` (`set_link` moves a Plex-tuner channel off the Plex guide), `app/routes/record.py` (manual recording by time for a No guide channel), `app/routes/tv.py` (live view of a No guide channel)
- Test: `tests/test_mixed_house.py`, `tests/ui/test_no_guide_channel.py`

**Interfaces:**
- `POST /api/record/manual` form `vcn`, `starts_at`, `stops_at`, `title` (new, CouchElephant only). A "No guide" channel shows in the guide with a "No guide" row, can be watched live and recorded by time.
- Spec decision 2: `linking.set_link(vcn, gc_id)` for a channel on the Plex guide to a non-Plex guide channel cancels its future Plex bookings and rebooks them with CouchElephant, with notice code `rebooked_off_plex` listing the count.
- "Channels per game" treats an HDHomeRun row and a playlist row linked to the same guide channel as one game (booked once), per `prefer_kind`.

- [ ] **Step 1: Write the failing tests:** `test_an_unlinked_channel_shows_no_guide_and_plays_live`, `test_a_manual_recording_by_time_records`, `test_relinking_a_plex_channel_rebooks_with_ce_and_posts_a_notice`, `test_a_game_on_a_box_and_a_playlist_books_once` and `test_prefer_kind_picks_the_playlist_when_asked`, `test_plex_guide_channels_behave_as_today`. Playwright: watch a No guide channel from the guide.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_passes.py tests/test_modes_unchanged.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Guide: No guide channels, mixed Plex houses, one booking per game across tuner kinds`.

### Task 19: Threadfin, Phase 3 e2e and release

**Files:**
- Modify: `tests/test_no_plex_e2e.py` (add playlist and Threadfin-shaped emulator), `docs/specs/2026-11-29-mode-3-no-plex.md` (Testing: real results)
- Test: `tests/test_e2e_playlist.py`

- [ ] **Step 1: Write the failing test** `test_e2e_playlist_no_plex`: no Plex, `fake_iptv` playlist plus `fake_xmltv`, link by `tvg-id`, book, record, play, the guard never fires; and a second recording from a Threadfin-shaped `fake_tuner` (`status=False`) at once.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Fix** whatever it finds (this task owns only gaps found, not new features).
- [ ] **Step 4: Release checklist.**
  - [ ] Real test on the owner's network, a second CouchElephant container with no Plex (not production): the Flex 4K, a Threadfin container, a playlist of LAN test streams, XMLTV from a public sample. Record two at once, stop one mid-recording, read results into the spec's Testing section.
  - [ ] Full suite `scripts/test.sh`; `tests/test_modes_unchanged.py` green.
  - [ ] Opus review of the phase diff; fix every real finding.
  - [ ] Bump to 1.5.51, `CHANGELOG.md`, tag, release, deploy; check the live Plex house is unchanged.
- [ ] **Step 5: Commit** `Test: a no-Plex house records from a playlist and a Threadfin box`, then `Release 1.5.51`.

---

## Phase 4: Schedules Direct (1.5.52)

### Task 20: The SD fake server and the off switch

**Files:**
- Create: `tests/fake_sd.py`, `app/guides/sd.py` (constants only in this task)
- Test: `tests/test_fake_sd.py`

**Interfaces:**
- `app/guides/sd.py`: `SD_ENABLED = True` (the one constant; if SD refuses, set it `False` and the release ships with the SD source off), `SD_BASE = "https://json.schedulesdirect.org/20141201"`, `SD_HOURLY_FLOOR = 3600`. When `SD_ENABLED` is false, `guides.register("sd", ...)` is skipped, `POST /api/guide-sources` with `kind=sd` returns 400 `Schedules Direct is not available in this version. Use XMLTV.`, and the setup UI hides the SD choice.
- `fake_sd.start(error: dict | None = None) -> (base_url, stop, state)`. Serves `/token`, `/headends`, `/lineups` (PUT, DELETE, GET), `/lineups/{id}`, `/schedules`, `/schedules/md5`, `/programs`, `/metadata/programs`, `/image/{uri}` (redirect valid 120 s), in SD's documented shapes, gzip aware, and records every request (headers included) in `state.requests`. `state.fail(code=4006, on="/schedules")` makes a path return an SD error body. Token expiry is simulated by `state.expire_token()`. The base URL is injected through `sd.SD_BASE` monkeypatch.

- [ ] **Step 1: Write the failing tests:** each endpoint's shape, `test_error_injection_returns_the_documented_body`, `test_sd_off_hides_the_choice_and_refuses_the_kind` (patch `SD_ENABLED = False`).
- [ ] **Step 2: Run** `tests/test_fake_sd.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `SD: a fake Schedules Direct server and the off switch`.

### Task 21: The SD client

**Files:**
- Create: `app/guides/sd_client.py`
- Test: `tests/test_sd_client.py`

**Interfaces:**
- `SdClient(username: str, sha1: str, base: str = SD_BASE)` with: `token() -> str` (reused until 24 h or a 4006; a request counter in setting `sd_token_requests_day` keeps under 100 per day), `headends(country, postal) -> list`, `lineups() -> dict`, `add_lineup(id)`, `remove_lineup(id)`, `schedule_md5(station_ids: list, dates: list)`, `schedules(station_ids)`, `programs(ids)`, `program_images(ids)`, `image(uri) -> bytes`. Every call sends `User-Agent: CouchElephant/<VERSION>` and `Accept-Encoding: gzip, deflate`. Lists over 5000 ids are split.
- `SdError(code: int, message: str, action: str)`; `action` is one of `retry_30m`, `wait_15m`, `new_token`, `stop` (4001, 4007, 4011), `backoff` (4009, 4010), `show` (4100, 4101). Table is in one dict `ERROR_ACTIONS`.
- `sha1_of(password: str) -> str` lowercase hex. The password is never stored or logged.

- [ ] **Step 1: Write the failing tests** against `fake_sd`: `test_every_request_carries_the_user_agent_and_gzip`, `test_token_is_reused_for_24_hours`, `test_a_4006_gets_one_new_token_and_retries_once`, `test_100_token_requests_a_day_is_a_hard_stop`, `test_ids_over_5000_are_batched`, one test per code in the spec list (4001, 4004, 4006, 4007, 4009, 4010, 4011, 3000, 4100, 4101) asserting its `action` and that no code loops; `test_4009_and_4010_back_off_and_never_hammer` (Review Focus 5: after a 4009 the next call within the backoff does not touch the network), `test_the_password_never_appears_in_a_request_log` (only the SHA1 is sent).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_sd_client.py`. Expected: PASS.
- [ ] **Step 5: Commit** `SD: a client that handles every documented error`.

### Task 22: The SD source (guide, lineups, pictures)

**Files:**
- Modify: `app/guides/sd.py` (`SdSource`), `app/db.py` (MIGRATIONS: `guide_channels.lineup_id TEXT`, table `sd_images(program_key TEXT PRIMARY KEY, path TEXT, fetched_at INTEGER)`)
- Test: `tests/test_sd_source.py`

**Interfaces:**
- Settings JSON: `{"username": str, "sha1": str, "lineups": [id], "adds": [timestamps]}`. `sha1` and `username` are secrets.
- `SdSource.run(row)`: refuses to run within `SD_HOURLY_FLOOR` of `last_ok_at` (a manual "Refresh now" too: returns `(False, "Schedules Direct was read less than an hour ago.")`), reads `/lineups`, maps stations to `guide_channels` (`ext_id` = station id, number hint from the lineup map), calls `/schedules/md5` and fetches only changed station-days, then `/programs` for new or changed ids (`program_guid = sd:<programID>`), caches images from `/metadata/programs` then `/image/{uri}` straight away into the picture cache (the file, not the link), runs `linking.link_all`. Event teams, when present, fill the team catalogue match (title parse stays as overtime does today).
- Default interval 24 h at a random minute (stored once as `minute`). Errors by `ERROR_ACTIONS`: `stop` sets `enabled = 0` and posts notice `sd_stopped_<code>`; `show` leaves the lineup list visible in setup.
- Lineup helpers: `lineup_slots(row) -> {"used", "max": 4, "adds_left_today"}`.

- [ ] **Step 1: Write the failing tests:** `test_a_first_run_fills_channels_programs_airings`, `test_a_second_run_inside_an_hour_is_refused`, `test_md5_unchanged_skips_the_schedule_fetch` (`state.requests` has no `/schedules` POST on the second run after the floor is faked past), `test_only_changed_station_days_are_fetched`, `test_images_are_downloaded_at_once_and_the_file_is_cached`, `test_a_4001_stops_the_source_with_a_notice`, `test_a_3000_retries_in_30_minutes`, `test_lineup_add_limit_6_per_24h`, `test_station_and_program_ids_are_not_in_the_log` (log scan), `test_sd_airing_ids_are_source_neutral`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/test_sd_source.py tests/test_guide_sources.py tests/test_linking.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Guide: a Schedules Direct source`.

### Task 23: SD setup, purge and privacy

**Files:**
- Modify: `app/routes/settings.py`, `app/templates/_settings.html`, `app/templates/welcome.html` (SD inline steps), `app/purge.py` (SD counts: lineups, days of guide, pictures), `app/reportbuild.py`, `app/reportscrub.py`
- Test: `tests/test_sd_routes.py`, `tests/test_sd_privacy.py`, `tests/ui/test_sd_setup.py`

**Interfaces:**
- `POST /api/guide-sources` with `kind=sd`, `username`, `password` (hashed to SHA1 in the handler, the plain value dropped at once). `GET /api/sd/headends?country=&postal=`, `PUT /api/sd/lineups/{id}`, `DELETE /api/sd/lineups/{id}`. The reply shows the count used and adds left today.
- Inline steps text (exact, in `welcome.html` and Settings): `Make an account at schedulesdirect.org. It has a free 7-day trial, then costs US$35 a year. Then enter the username and password here.` Each user owns their account; CouchElephant holds no shared account.
- SD data never leaves the server: not in reports, not in logs beyond counts, not on the demo server (`demo.enabled()` hides the SD choice), not in the backing store (`backingstore` skips `guide_sources` rows of kind `sd` and `sd_images`).
- Purge (Task 10 pattern) for SD removes the login, lineups, SD rows, SD channels, links, every cached picture, and pictures copied onto recordings.

- [ ] **Step 1: Write the failing tests:** `test_the_password_is_never_stored` (settings JSON has only the SHA1; DB dump search for the plain password), `test_headends_and_lineup_add_against_the_fake`, `test_adds_left_today_is_shown`, `test_remove_preview_counts_lineups_days_and_pictures`, `test_purge_leaves_no_sd_trace_in_any_table_or_file` (walk `sqlite_master`, every text column, and the picture directory), `test_sd_data_is_not_in_a_report`, `test_sd_data_is_not_in_the_backing_store_sync`, `test_the_demo_server_hides_sd`, `test_sd_terms_text_is_shown`. Playwright: Welcome inline steps, enter an account, pick country and postal, pick a lineup from the fake, see the guide fill; remove SD through the red dialog.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_backingstore.py tests/test_demo.py tests/test_reportbuild.py tests/test_reportscrub.py`, `scripts/test.sh --ui -k sd_setup`. Expected: PASS.
- [ ] **Step 5: Commit** `Settings: Schedules Direct setup, purge and privacy`.

### Task 24: Phase 4 release

- [ ] Check robby@beamflash.com for the Schedules Direct reply. If SD said no or has not agreed and the owner has not cleared it: set `SD_ENABLED = False` in `app/guides/sd.py`, keep every SD test running against a patched `True`, and say so in the CHANGELOG. If SD approved: leave it `True`. Tell the owner which.
- [ ] Full suite `scripts/test.sh`; `tests/test_modes_unchanged.py` green; `tests/test_no_unlock_check.py` green.
- [ ] Real SD test only if the owner makes a trial account (ask then; never use a shared account).
- [ ] Opus review of the phase diff; fix every real finding.
- [ ] Bump to 1.5.52, `CHANGELOG.md`, tag, release, deploy; check the live Plex house is unchanged and Settings shows the SD choice only if `SD_ENABLED`.
- [ ] Commit `Release 1.5.52`.

---

## Phase 5: Apple apps, wiki, final release (1.5.53)

### Task 25: Apple apps read `plex`

**Files:**
- Modify (in `clients/apple`): `Shared/Models.swift:93` and the server-info model (add `plex: Bool`, default true for older servers), `Shared/SettingsView.swift:202` (hide "Plex DVR"), `Phone/RecordingsView.swift:133-138` ("Record with Plex instead"), `:296` and `:333` (default recorder is the server's default, not `"plex"`), `Phone/GuideView.swift:387,447`, `Shared/ScheduleView.swift:12`, `Shared/TunerBoxes.swift:44` ("found from Plex" only when `plex`), guide rows for "No guide" channels, live playback of them
- Modify: `scripts/apple_test_server.py` (a no-Plex state flag: no Plex settings, fake tuner, `fake_xmltv`, one No guide channel)
- Test: `clients/apple/UITests`: `testNoPlexWordsOnIPhone`, `testNoPlexWordsOnIPad`, `testNoPlexWordsOnAppleTV`, `testNoGuideChannelPlays`, `testPlexHouseStillShowsPlexWords`

- [ ] **Step 1: Write the failing UI tests** (names above). Each walks Guide, Recordings, Settings and asserts no static text contains "Plex" with the no-Plex test server; `testNoGuideChannelPlays` taps a No guide channel and sees the player.
- [ ] **Step 2: Run in the VM** (`ios-run`, skill apple-mac-deploy; test server per `docs/DEVELOPING.md`). Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run on iPhone, iPad and Apple TV simulators.** Expected: PASS. Look at a screenshot of each.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Apps: hide Plex words when the server has no Plex`.

### Task 26: Wiki pages, README and site statement

**Files:**
- Modify: `README.md` (feature list), `site/` (the plain statement), `docs/INSTALL.md`, `docs/ARCHITECTURE.md`, `docs/DATA.md`, `docs/API.md`
- Wiki repo `beamflash/couchelephant.wiki` (clone beside this repo; source of the site's wiki build, see `scripts/wiki_build.py` and `tests/test_wiki_build.py`):
  - New: `Using-CouchElephant-without-Plex.md`, `Schedules-Direct.md` (account steps, lineups, limits 4 lineups and 6 adds a day, cost US$35 a year as of 2026-11-29, link to SD), `XMLTV-guides.md`, `IPTV-playlists.md` (M3U knobs, connection limits, numbering rules), `Threadfin-and-Dispatcharr.md`
  - Update: install and first-run pages, Settings, the Guide, Recording
- Test: `tests/test_wiki_build.py` (extend: every new page is in the sidebar and builds; no em dash; no emoji; no URL or address examples that look real)

**Interfaces:**
- The plain statement, on the site and the wiki home: `The server is free and complete. Every feature works from its own web pages with no app. The apps are optional viewers.`
- If `SD_ENABLED` is false, the Schedules Direct page says to use XMLTV (written from the Task 24 decision).

- [ ] **Step 1: Write the failing test** extension in `tests/test_wiki_build.py`.
- [ ] **Step 2: Run** it. Expected: FAIL.
- [ ] **Step 3: Write the pages and README text.**
- [ ] **Step 4: Run** `tests/test_wiki_build.py`. Expected: PASS. Push the wiki, run the Site workflow by hand (`gh workflow run`), and check the live pages.
- [ ] **Step 5: Commit** in both repos: `Docs: Mode 3 wiki pages, README and the free-server statement`.

### Task 27: Final release

- [ ] Full suite `scripts/test.sh`; `tests/test_modes_unchanged.py` and `tests/test_no_unlock_check.py` green.
- [ ] Opus review of the whole Mode 3 diff (`git diff v1.5.48..HEAD`), security focus on every secret path (playlist, XMLTV location, SD login); fix every real finding.
- [ ] Bump to 1.5.53, `CHANGELOG.md` summary of Mode 3, tag, release, deploy; check the live Plex house.
- [ ] TestFlight the Apple apps (standing OK for every finished version).
- [ ] Move done items out of `docs/PENDING.md` and note anything left there.
- [ ] Commit `Release 1.5.53`.
