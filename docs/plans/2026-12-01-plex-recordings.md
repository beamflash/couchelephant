# Plex DVR Recordings Play in CouchElephant Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In Mode 1 (Plex records, CouchElephant plays), every Plex DVR recording shows in CouchElephant's one recordings list and plays, finished or in progress, and a viewer moves to Plex's final file at the same scene with no stop. Mode 2 gets one notice. Mode 3 runs none of it.

**Architecture:** Plex recordings are rows of the existing `recordings` table with a stored `recorded_by = 'plex'`, so lists, resume, delete and Skip ad keep working. A new package `app/plexrec/` finds Plex's growing `.grab` file, copies it read-only into `{recordings}/{uid}/broadcast.ts` (so `recorder`, `adskip` and `ondemand` need no new paths), finds Plex's final file, maps the copy's timeline to it by sound (chromaprint `fpcalc` plus PCM refine), and switches the row and any viewer to it. Every CouchElephant recorder path that could touch a Plex row is guarded by `recorded_by`, and a test fixture fails any write inside a Plex folder.

**Tech Stack:** Python 3 / FastAPI / httpx / sqlite, numpy (new), chromaprint `fpcalc` (new, bundled), ffmpeg, comskip, Jinja + plain JS, pytest + Playwright, Swift / SwiftUI + XCUITest in the funtimes VM.

**Spec:** `docs/specs/2026-11-29-plex-recordings.md` (read all of it, with the addendum; owner choices are settled as of commit 4905edf). Context: `docs/specs/2026-11-27-january-launch.md`.

## Before you start

- [ ] Check usage: run `usage5h` and `usage7d`. At 92% or more on either, stop and tell the owner.
- [ ] Read the spec in full, then this plan's "Rulings on the spec" below. Read `docs/plans/2026-11-29-mode-3-no-plex.md` for house style.
- [ ] Work on `main`. No branches, no worktrees unless the owner asks.
- [ ] No AI attribution in any commit, tag or release: no Co-Authored-By line, no "Generated with" line.
- [ ] Production is a Plex house. Every release must leave Mode 2, Mode 3 and CouchElephant's own recordings unchanged. `tests/test_modes_unchanged.py` runs in every release step.
- [ ] Task 2 (the probe) runs before any code that reads a fact the spec marks unconfirmed. Its answers can change values in Tasks 6, 13, 14, 17 and 18; update those tasks' text in this plan when they do, in the same commit as the spec addendum.

## Rulings on the spec

Gaps and contradictions found while planning. Each is decided here so no task has to guess. The owner can overturn any of them.

1. **What Mode 1 is in code.** No setting names the mode. `plexrec.mode()` returns 3 with no Plex, 1 when `recorder.default_choice()` is `"plex"` (setting `recorder_default` is `plex`, or CouchElephant's recorder cannot run), else 2. Copies and viewing segments live under the recordings folder, so `plexrec.on()` also needs `recorder.available()`. With no recordings folder the Settings block says why and nothing is listed.
2. **Plex recordings CouchElephant booked through Plex are followed too.** The spec says such a grab "is the old path (handover) and is left alone", but the handover only moves files CouchElephant's own recorder made; a grab booked through Plex never gets a `recordings` row today. In Mode 1 most recordings are booked that way, so leaving them out would empty the list. Every `inprogress` grab is followed unless a `recordings` row with `recorded_by = 'couchelephant'` has the same `channel_vcn` and `begins_at` (the real "left alone" case).
3. **No mark.** The success paragraph, Goal 1 and the Playwright line mention a "Plex" mark; the later owner decision (2026-12-01) says no new mark. No mark. The existing "In Plex" pill shows only for `recorded_by = 'couchelephant'`.
4. **Folder mapping is new code.** `folders._learn_plex_roots` stores Plex's own paths for the two handover sections, not a map to this machine. Task 5 adds the map: Plex `Location` to local folder by the longest matching path tail under the library mount, never a guess when two match.
5. **There is no disk check in the recorder today.** The disk guard (Task 16) counts the rest of Plex's recording and the rest of CouchElephant's own running recordings before and during a copy, so both come before the copy.
6. **The re-check window needs the copy.** The spec removes the copy 10 minutes after the switch, but a late change by Plex inside 24 hours needs the copy to map again. When Plex's commercial removal is on (read from the DVR's settings), the copy is kept through the 24-hour re-check window; when it is off (the owner's house, and Plex's default) it goes after the idle minutes. If the final file changes after the copy is gone, the mapped breaks are dropped, a final ad scan is queued, and the resume position is kept as it is.
7. **Delete while Plex still records (owner, 2026-12-01).** It follows the setting `plexrec_delete_in_plex`. On (the default): Delete stops and deletes the recording in Plex too (through Plex's own delete call on the in-progress item), then removes the copy and the row; the confirm says "Stops and deletes it in Plex too." Off: Delete removes the copy and the row, hides the grab, Plex keeps recording, and the confirm says "Removes it from CouchElephant. Plex is still recording it." Stopping a Plex recording is no longer a non-goal for this case only.
8. **`adskip.py` changes by one line.** The final scan of the final file needs `plex_path` as its source when a switched Plex row still has its copy. Nothing else in `adskip.py` changes.
9. **"Plex's cut version"** gets its own uid (`plex_cut_uid`) so its on-demand segments never mix with the copy's. It plays from 0 and stores no resume position.
10. **US spelling.** "canceled" is the US form, so the player line is "Plex canceled this recording." and the list note "Plex canceled this".
11. **Wiki page names.** The spec's "Recording" and "Using Plex" pages are `Record-your-teams.md` and `Connect-to-Plex.md`; the FAQ paragraph goes in `Troubleshooting.md`.
12. **`DvrComskipKeepOriginal`** is not used. The map is always built between CouchElephant's copy and Plex's playable final file.
13. **`tests/teststreams.py`** does not exist yet; Task 3 makes it.

## Global Constraints

- No emoji and no em dash anywhere (code, comments, copy, commits, docs). US spelling everywhere (Task 1 adds the test).
- Comments: short and human, the house style of the file you edit.
- Patch bumps only. Current is 1.5.54 (`app/version.py`). Release 1 = 1.5.55, Release 2 = 1.5.56, Release 3 = 1.5.57, Release 4 = 1.5.58, Release 5 = 1.5.59.
- Read-only toward Plex's files: never write, rename, move, delete or lock anything inside a Plex library folder or `.grab`. Plex calls are reads plus `plex.set_position` and `plex.delete_item` (delete goes through Plex only).
- Never stream video from Plex, not even as a fallback. A file that cannot be read shows "can't play here" with the reason.
- Quiet: no notice, banner or "Plex" word for something that went right.
- No Plex, no work: in Mode 3 nothing here runs, no row is made, no setting shows. Mode 2: no Plex DVR recording is listed or copied.
- Spec values: follower tick 5 s; grew within 60 s; match retry 2 min then notice; end when the grab leaves `inprogress`, the `.grab` path disappears, or no growth for 90 s after `ends_at` plus padding; final file stable 120 s; final not found 2 hours after the end gives a notice; re-check 24 hours; held copy kept 14 days; map retry after 1 hour then 24 hours then stop; position threshold 5 s; position read at most once an hour per row; copy removal after 10 idle minutes (setting).
- Map values: decode `-ac 1 -ar 11025 -f s16le`; fingerprint step about 0.124 s; windows of 64 values every 32; accept below 0.30 bit error rate and at least 0.10 better than the second best; join offsets within 0.25 s; PCM refine at 8 kHz with 1-second slices; offset refine across a 20 s slice; trusted only with at least 95 percent covered, no gap over 30 s, duration within 1 s, removed time at most 40 percent.
- Accuracy targets (measured in tests): position error inside a segment under 0.05 s at the 99th percentile; cut point under 0.10 s; landing scene under 0.25 s; 0 false maps in the test set; a 1-hour map under 60 s on the test box.
- Settings, "Plex recordings", Mode 1 only, keys and defaults: `plexrec_list` 1 ("Show Plex recordings in the list"), `plexrec_copy` 1 ("Copy Plex recordings while they record"), `plexrec_copies_max` 2 ("Most copies at once"), `plexrec_delete_in_plex` 1 ("Deleting a Plex recording also deletes it in Plex"), `plexrec_copy_idle_minutes` 10 ("Remove a copy this many minutes after the last watch"), `plexrec_cancel_keep_hours` 24 ("Keep a copy that was canceled in Plex for N hours"), `plexrec_scan_finished` 1 ("Look for already-finished Plex recordings", once an hour).
- Never run a test suite inside the production container. The production Plex is touched only by the probe (Task 2) and the real tests (Tasks 22 and 32), from outside, reading only, through a staging CouchElephant container with the library mounted read-only.
- Commits name their paths: `git add <files>` then `git commit <paths> -m "..."`. Never `git add -A` or `git commit -a`.
- Public repo: no host names, LAN addresses or people's names in code, tests or docs. Probe samples are scrubbed.
- Python tests: `.venv/bin/python -m pytest <path> -v`, or `scripts/test.sh --unit -k <name>`. Lint: `.venv/bin/ruff check app tests`. Browser: `scripts/test.sh --ui -k <name>`. Full suite: `scripts/test.sh`.
- Apple code lives in `clients/apple` (private nested repo; commit with `git -C clients/apple`). Builds and tests run in the funtimes VM only (skill apple-mac-deploy, `ios-run`). UI tests click the real UI: Playwright on web, XCUITest on Apple. The Phone suite runs on the iPhone and the iPad simulators.

## Review Focus

1. **CouchElephant's own recorder acting on a Plex row.** `recorder._start_due` starts a tuner capture for any `recording` row, `handover.due` hands any `finished` row to Plex, `library.due` files it, keep rules delete it, `handover.delete` calls `os.remove` on `plex_path`, and live TV joins `recorder.recording_on`. A Plex row must reach none of them. Tested in Task 4 (`test_ce_paths_never_touch_a_plex_row`).
2. **The mode changes under a running copy** (the owner flips "Who makes a new recording" from Plex to CouchElephant mid-game). Followers stop at once, a viewer keeps playing until idle, then copies go; Plex rows leave the lists; nothing is deleted in Plex. Tested in Task 18 (`test_leaving_mode_1_stops_copies_and_deletes_nothing_in_plex`).
3. **A player paused across the switch and the tidy.** On resume it must not restart from 0 or show an error: the first position post returns the switch, and a 404 on an old segment makes the player ask for the recording and reload at the mapped point. Tested in Task 29 (`test_a_paused_player_resumes_on_the_final_file`).
4. **Ambiguous folder mapping.** Two local folders match a Plex `Location` tail, or the mount is above the Plex path. No guess: the folder notice, nothing listed from that section. Tested in Task 5 (`test_two_matching_folders_map_to_none`).
5. **A first scan over years of Plex DVR history**, including files CouchElephant itself handed to Plex in Mode 2. The scan pages through hundreds of items without timing out, and an item that is a CouchElephant row's `plex_rating_key` or `plex_path` never becomes a second row. Tested in Task 6 (`test_first_scan_pages_and_skips_our_own_handovers`).

---

## Release 1: finished Plex recordings, delete and positions (1.5.55)

### Task 1: Ride-along: US spelling everywhere, and notice fix 8fe88a4

**SHIPPED in 1.5.54 (commits 9e85063 and 8fe88a4). Skip this task.**

**Files:**
- Create: `tests/test_us_spelling.py`
- Modify: `app/templates/**`, `app/static/js/*.js`, `app/static/*.css` (not `app/static/vendor`), user-visible string literals in `app/**/*.py`, `README.md`, `CHANGELOG.md`, `docs/**/*.md`, `site/` text files, Swift string literals in `clients/apple` (shipped with Task 11), wiki pages in `~/gitrepos/ce-wiki-pages`
- Modify: `app/templates/_settings.html:400` (label only: `data-tab-label="Behavior"`; the key `behaviour` stays)

**Interfaces:**
- `tests/test_us_spelling.py::UK` is one compiled regex of UK spellings (the PENDING list plus `cancelled`, `cancelling`, `grey`, `favourite`, `neighbour*`, `centre`, `honour`, `labelled`, `modelled`, `travelled`, and the `-ise`/`-isation` forms of normalize, serialize, initialize, optimize, customize, minimize, summarize, prioritize, authorize, recognize, organize, realize, apologize). `ALLOWED` is a list of `(path glob, exact text, reason)`: the `behaviour` tab key in `data-tab`, URLs and JS lookups, and status tokens other services send (`app/notify.py:141`).
- Markdown code spans and fenced blocks are skipped (identifiers live there). Python docstrings and comments are not shipped text and are skipped (string literals found with `ast`).

- [ ] **Step 1: Write the failing tests:** `test_no_uk_spelling_in_shipped_text` (walks the paths above; the wiki and `clients/apple` parts skip when their folder is absent; failure lists `path:line: word`), `test_the_behaviour_tab_key_still_opens_the_tab` (GET `/settings?tab=behaviour` renders the tab; and the anchor form the page uses), `test_the_tab_label_says_behavior`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_us_spelling.py -v`. Expected: FAIL with the list of hits.
- [ ] **Step 3: Respell** every hit. Change copy only, never a key, URL, setting name, column or API field. Wiki pages commit in their own repo.
- [ ] **Step 4: Run** `tests/test_us_spelling.py`, `tests/test_recording_art.py` (holds 8fe88a4's test), `scripts/test.sh --ui -k settings`. Expected: PASS.
- [ ] **Step 5: Commit** `Spelling: US spelling in every page, doc and message, with a test`; wiki: `US spelling`. Add to the 1.5.55 CHANGELOG draft: the spelling change, and "A house with no Plex is no longer told that Plex could not find a recording's title." (8fe88a4, already on main). Remove both from `docs/PENDING.md`.

### Task 2: The probe on the owner's Plex

**Status (2026-12-02):** steps 1 to 3 and 6 are done and committed; steps 4 and 5 (the run on the owner's Plex, and replacing the defaults in the spec's "Addendum: probe results, pending") wait for the owner. The plan's defaults stand until then.

**Files:**
- Create: `scripts/plex_probe.py`, `tests/test_plex_probe.py`, `tests/data/plex_probe/` (scrubbed samples: `scheduled_inprogress.json`, `scheduled_complete.json`, `item_inprogress.json`, `item_final.json`, `dvrs.json`, `sections.json`, `grab_tree.json`, `timeline.json`)
- Modify: `docs/specs/2026-11-29-plex-recordings.md` (new section "Addendum: probe results, <date>")

**Interfaces:**
- `scripts/plex_probe.py --plex URL --token-env NAME --library PATH --out FILE [--every 10] [--until-quiet 600]`. GET only. Every 10 s it records: the raw `MediaGrabOperation` items from `/media/subscriptions/scheduled`; `/library/sections` with `Location`; the newest 10 items of each section with `Media`, `Part` and every top-level field; `/library/metadata/{key}` for any new or in-progress item; `/livetv/dvrs` with its `Setting` list; under each section's `.grab` (path given as this machine sees it): every file's relative name, size, mtime, ctime, inode and `st_dev`; and for the final file the same stat line. Once per new `.grab` file: `ffprobe -show_programs -show_streams` (service name, provider, codecs). Writes JSON lines; `--summary` prints the answers below from a finished log.
- The token comes from an environment variable and never reaches the log or the output.

- [ ] **Step 1: Write the failing test** `test_the_probe_only_reads`: run the probe for two ticks against `fake_plex` with a growing file from Task 3's writer stubbed by a plain growing `.ts`; assert every request in `fake_plex.STATE.seen_urls` was a GET, the `plex_folder_guard` fixture (Task 4; until then a local monkeypatch of `os.open` write flags) saw no write, and the output holds no token.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plex_probe.py -v`. Expected: FAIL (no script).
- [ ] **Step 3: Write the probe.**
- [ ] **Step 4: Run the probe for real.** Ask the owner to book a 5 to 10 minute show through Plex DVR (CouchElephant never books it). Run the probe on the host that runs the CouchElephant container, against the library share path the container mounts, never inside the production container, from 2 minutes before the start until 10 minutes after the file stops changing. Run 1 with commercial removal off (the owner's setting). Run 2 only with the owner's OK: he sets "Detect and delete commercials" for one recording of a show with ads, and sets it back after.
- [ ] **Step 5: Write the addendum.** Replace every "unconfirmed" in the spec with the answer and its evidence: names inside `.grab`; the `status` values seen and when each appears; whether `/library/metadata` lists the in-progress item and gives `Media/Part/file`; when the item appears relative to the move; whether the move is a rename (same inode) or a copy; whether removal rewrites in place or writes a new file, before or after the move, and how long it takes; the field that marks a DVR item (Task 6 `is_dvr_item`); the DVR setting that says removal is on (Task 18 `removal_on`); the subscription's padding field names (Task 13). Save the scrubbed samples (titles to "Test Show", paths to `/media/video/tv/...`, no host, no token). Update the affected task text in this plan.
- [ ] **Step 6: Run** `tests/test_plex_probe.py` and `tests/test_us_spelling.py`. Expected: PASS.
- [ ] **Step 7: Commit** `Plex recordings: a read-only probe, and the facts it found on a real Plex`.

### Task 3: The fake Plex DVR library and test streams

**Files:**
- Create: `tests/teststreams.py`, `tests/fake_plex_dvr.py`, `tests/test_fake_plex_dvr.py`
- Modify: `tests/fake_plex.py` (state and routes below)

**Interfaces:**
- `teststreams.program(path: str, seconds: int, seed: int, *, video: str = "mpeg2", audio: str = "ac3", clock: bool = True, breaks: list[tuple[int, int]] = ()) -> None`: 320x180, keyframe every second, audio made from the seed (a new chord every 0.25 s, with a 20 s music-like stretch and a 10 s silence), ads in `breaks` use another seed and black frames at both ends (so comskip and `fake_comskip` find them). With `clock`, the top 16 rows carry 16 black or white blocks encoding tenths of a second since the program start (bit 0 leftmost).
- `teststreams.cut(src: str, dest: str, remove: list[tuple[int, int]]) -> list[tuple[float, float, float]]` stream copy with the ranges removed at whole seconds; returns the true segments `(final_start, final_end, copy_start)`. `teststreams.reencode(src, dest) -> None` H.264 and AAC. `teststreams.read_clock(frame_png: bytes) -> float`.
- `fake_plex_dvr.PlexDvr(library: str)`: `start(grab_id: str, vcn: str, title: str, section: str = "2", seconds: int = 120, odd_name: bool = True) -> str` (adds an `inprogress` grab to the fake's schedule and returns the `.grab` file path), `grow(grab_id, seconds: float) -> None` (appends 188-byte-aligned chunks), `finish(grab_id, how: str, **kw) -> str` with `how` in `rename`, `copy_delete`, `cut`, `reencode`, `replace_late`, `delete`, `cancel` (returns the final path; `cut` takes `remove=`), `item_for(grab_id) -> str` (the rating key once the item exists), `truth(grab_id) -> list[tuple]` (segments from `cut`).
- `fake_plex.STATE` gains `grabs: dict` (served by `/media/subscriptions/scheduled` with statuses `inprogress` then `complete`), `items: dict` (rating key to item with `Media`, `Part.file`, `viewOffset`, `lastViewedAt`, `viewCount`, `addedAt`, `originallyAvailableAt`, `grandparentTitle`, `parentIndex`, `index`), `dvr_settings: dict` (served in `/livetv/dvrs` `Setting`). New routes: `GET /library/metadata/{key}` (404 when gone), `GET /library/sections/{key}/all?type=4&sort=addedAt:desc` with `X-Plex-Container-Start/Size` paging, `DELETE /library/metadata/{key}` deletes the item and its file in the fake library. Shapes copy `tests/data/plex_probe/`.

- [ ] **Step 1: Write the failing tests** in `tests/test_fake_plex_dvr.py`: `test_a_grab_grows_then_moves_by_rename` (inode kept), `test_copy_delete_gives_a_new_inode`, `test_cut_returns_true_segments` (ffprobe durations agree within 0.05 s), `test_the_clock_reads_back` (frame at 12.3 s reads 12.3), `test_scheduled_shows_inprogress_then_complete`, `test_items_page_and_delete`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_fake_plex_dvr.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the two helpers and the fake's additions. Mark tests that run ffmpeg for more than 5 s `@pytest.mark.slow`.
- [ ] **Step 4: Run** the new tests and `tests/test_sync.py tests/test_plex_client.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Tests: a fake Plex DVR that records, moves and cuts, and test streams with a clock`.

### Task 4: Rows, mode, settings keys and the guards

**Files:**
- Create: `app/plexrec/__init__.py`, `tests/test_plexrec_guard.py`
- Modify: `app/db.py` (MIGRATIONS at :676, new table in SCHEMA, DEFAULTS at :568), `app/web.py:385-424` (`recorder_loop` calls `plexrec.tick`, `outside_loop` calls `plexrec.slow_tick`), `tests/conftest.py` (fixture `plex_folder_guard`, fixture `mode1`)
- Modify (guards, add `recorded_by = 'couchelephant'`): `app/recorder.py` `_start_due` (:1356), `_give_up_on_missed` (:1506), `_follow_guide` (:1332), `recording_on` (:1211), `_stop_due` (:1450, skip jobs whose capture is a follower); `app/handover.py` `due` (:355), `tidy` (:454), `delete` (:502: never `os.remove` unless `recorded_by = 'couchelephant'`); `app/library.py:81`; `app/passes.py:1388` (`_keepable`) and `keep_due`; `app/overtime.py:247,317`; `app/folders.py:515`

**Interfaces:**
- Migrations on `recordings`: `recorded_by TEXT NOT NULL DEFAULT 'couchelephant'`, `plex_grab_id TEXT`, `plex_section TEXT`, `plex_src_path TEXT`, `plex_copy_state TEXT`, `plex_final_path TEXT`, `plex_final_stat TEXT` (JSON `{"size","mtime","since"}`), `plex_map TEXT`, `plex_switch_state TEXT`, `plex_switched_at INTEGER`, `plex_map_tries INTEGER DEFAULT 0`, `plex_map_next_at INTEGER`, `plex_seen_at INTEGER`, `plex_pos_read_at INTEGER`, `plex_gone TEXT` (`deleted` or `canceled`), `plex_gone_at INTEGER`, `plex_cut_uid TEXT`, `source_epoch INTEGER DEFAULT 0`. On `plex_grabs`: `guid TEXT`, `part_file TEXT`. New table `plex_hidden(key TEXT PRIMARY KEY, hidden_at INTEGER)`; index `idx_recordings_grab ON recordings(plex_grab_id)`.
- `plex_copy_state` values: `none` (no copy needed), `off`, `looking`, `waiting`, `copying`, `complete`, `incomplete`, `no_room`. `plex_switch_state` values: `''`, `mapping`, `ready`, `held`.
- DEFAULTS: the seven settings in Global Constraints.
- `plexrec.mode() -> int` (Ruling 1). `plexrec.on() -> bool`: mode 1, `recorder.available()`, `plexrec_list` on. `plexrec.copying() -> bool`: `on()` and `plexrec_copy` on. `plexrec.flag(key: str) -> bool`, `plexrec.number(key: str) -> int`. `plexrec.shown(rec) -> bool`: true for a CouchElephant row; for a Plex row only when `on()` and `plex_gone` is not set past its keep.
- `plexrec.tick(now: int | None = None) -> None` (every 5 s) and `plexrec.slow_tick(now: int | None = None) -> None` (every 60 s): return at once unless `on()`; later tasks add their steps inside, each in its own try so one failing step never stops the next.
- Fixture `plex_folder_guard(path)`: patches `builtins.open`, `os.open` (write flags), `os.remove`, `os.unlink`, `os.rename`, `os.replace`, `os.makedirs`, `shutil.rmtree`, `shutil.move` to raise `AssertionError("wrote inside a Plex folder: <path>")` for anything under the fake library, and compares a tree snapshot (names, sizes, mtimes, inodes) before and after, ignoring changes `PlexDvr` made itself. Fixture `mode1`: `plex_house` plus `recorder_default = plex`, `COUCHELEPHANT_LIBRARY` set, `PlexDvr` ready.

- [ ] **Step 1: Write the failing tests** in `tests/test_plexrec_guard.py`: `test_mode_is_3_with_no_plex`, `test_mode_is_1_when_plex_records` (setting `plex`, and also when the recorder cannot run), `test_mode_is_2_when_ce_records`, `test_on_needs_mode_1_the_recorder_and_the_list_setting`, `test_ce_paths_never_touch_a_plex_row` (Review Focus 1: a Plex row in each of `recording`, `finished`, `in_plex`, inside its time window; run `recorder.tick`, `handover.tick`, `handover.tidy`, `library` tick, `recorder.tidy_keep`, `overtime.tick`, `folders.tick`; the row is unchanged, no tuner pick for its channel, the guard saw no write), `test_handover_delete_never_removes_a_plex_file`, `test_live_tv_does_not_join_a_plex_copy`, `test_mode_3_runs_nothing` (`no_plex`: `plexrec.tick` and `slow_tick` build no Plex and write no row), `test_defaults_are_the_spec_values`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_guard.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the migrations, package, wiring and guards. A guard is a `WHERE` clause, never a try around the call.
- [ ] **Step 4: Run** the new tests, `tests/test_modes_unchanged.py tests/test_recorder.py tests/test_library.py tests/test_keep_rules.py tests/test_overtime.py tests/test_folders.py tests/test_no_plex_start.py`. Expected: PASS with no existing test edited.
- [ ] **Step 5: Commit** `Plex recordings: rows, the mode, and guards that keep CouchElephant's recorder off Plex's rows`.

### Task 5: Plex's folders on this machine

**Files:**
- Create: `app/plexrec/places.py`, `tests/test_plexrec_places.py`
- Modify: `app/plex.py` (new methods below)

**Interfaces:**
- `Plex.library_item(rating_key: str) -> dict | None` (`/library/metadata/{key}`, first `Metadata`, None on 404). `Plex.recently_added(section: str, type_: int, start: int = 0, size: int = 100) -> list[dict]` (`sort=addedAt:desc`, paged). `Plex.dvr_settings() -> dict` (id to value from the first DVR's `Setting`).
- `places.learn(plex: Plex) -> list[dict]`: the DVR's target sections (keys in `plex_subscriptions.target_section`, plus `recorder_shows_section` and `recorder_movies_section`, plus any section whose local root holds `.grab`), stored as setting `plexrec_sections` JSON `[{"key", "title", "type", "locations": [{"plex": str, "local": str | None}]}]`. Called from `slow_tick` once an hour and at start.
- `places.local_root(plex_location: str) -> str | None`: the location itself when it is a folder here (native install); else the longest tail of its path parts that is a folder under `paths.library_dir()`; else the `recorder_*_folder` setting for that section. Two different folders of the same tail length: None.
- `places.to_local(plex_path: str) -> str | None`, `places.sections() -> list[dict]`, `places.grab_dirs(section_key: str | None = None) -> list[str]`, `places.unreadable() -> list[dict]` (`[{"key", "title", "plex"}]` for locations with no local root or not readable; Task 19 turns them into notices).

- [ ] **Step 1: Write the failing tests:** `test_plex_path_maps_to_the_mount_by_its_tail` (`/media/video/tv/X/a.ts` to `<LIB>/tv/X/a.ts`), `test_a_native_install_uses_the_path_itself`, `test_the_handover_folder_setting_is_the_fallback`, `test_two_matching_folders_map_to_none` (Review Focus 4), `test_a_missing_mount_is_unreadable`, `test_dvr_sections_come_from_subscriptions_and_grab_folders`, `test_library_item_404_is_none`, `test_recently_added_pages`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_places.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Reading a folder is `os.listdir` and `os.stat` only.
- [ ] **Step 4: Run** the new tests and `tests/test_plex_client.py tests/test_folders.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: where Plex's library folders are on this machine`.

### Task 6: Finished Plex recordings in the list, playing from Plex's file

**Files:**
- Create: `app/plexrec/rows.py`, `tests/test_plexrec_rows.py`, `tests/ui/test_plex_recordings.py`
- Modify: `app/routes/tv.py:476` (`recording_json`), `:560` (`_plex_now`), `:653` (`home`), `:1061` (`tv_recordings`), `app/templates/home.html:51-70`, `app/templates/recordings.html:1429`

**Interfaces:**
- `rows.is_dvr_item(item: dict) -> bool`: the probe's DVR flag (Task 2). Until the probe says otherwise: first `Media.container` is `mpegts` and the `Part.file` ends in `.ts`.
- `rows.scan_finished(plex: Plex, now: int) -> int`: for each section from `places.sections()`, pages `recently_added` newest first until an item older than setting `plexrec_scan_mark` (first run: all), and makes a row per DVR item that is not hidden and not already a row (by `plex_rating_key`, by `plex_path`, and by any CouchElephant row's `plex_rating_key` or `plex_path`). Runs from `slow_tick` at start and once an hour when `plexrec_scan_finished` is on. Returns rows made.
- `rows.row_from_item(item: dict, section_key: str, now: int) -> int`: `kind 'recording'`, `state 'in_plex'`, `recorded_by 'plex'`, `plex_copy_state 'none'`, `plex_rating_key`, `plex_path` (local), `plex_section`, titles, season and episode, `ptype` (`movie` for type 1), `section` (`sports` when the guide's program for its guid is sports), `begins_at = addedAt - duration`, `ends_at = addedAt`, `position = viewOffset / 1000`, `watched_through_at` when `viewCount > 0` and no `viewOffset`.
- `recording_json` gains `"recorded_by"` from the column and `"locked": bool` (true only for the old `_plex_now` cards and for a Plex row that cannot play yet). The lists drop rows where `plexrec.shown(rec)` is false. `_plex_now` skips a grab that has a Plex row. The "In Plex" pill shows only for `recorded_by == 'couchelephant'`.

- [ ] **Step 1: Write the failing tests:** `test_a_finished_dvr_item_becomes_an_in_plex_row`, `test_it_plays_on_demand_from_plex_file` (GET its `/hls/{uid}/index.m3u8`, 200, segments listed; `plex_folder_guard` on), `test_a_non_dvr_item_is_not_listed`, `test_first_scan_pages_and_skips_our_own_handovers` (Review Focus 5: 450 items over 5 pages, 3 of them CouchElephant handovers; 447 rows, the next scan adds none), `test_hidden_items_stay_hidden`, `test_scan_off_makes_no_rows`, `test_rows_leave_the_list_in_mode_2_and_with_list_off`, `test_no_in_plex_pill_on_a_plex_row` (rendered recordings page). Playwright `test_a_finished_plex_recording_is_listed_and_plays`: open Recordings, the card is there with the same look as a CouchElephant card and no "In Plex" pill, click Play, `video.currentTime` passes 2 s.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_rows.py -v` and `scripts/test.sh --ui -k plex_recordings`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_api.py tests/test_ondemand.py tests/test_modes_unchanged.py`, `scripts/test.sh --ui -k recordings`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: finished Plex DVR recordings list and play from Plex's file`.

### Task 7: Positions both ways

**Files:**
- Modify: `app/plexrec/rows.py`, `app/handover.py:430` (no change in behavior; add the test that pins it)
- Test: `tests/test_plexrec_positions.py`

**Interfaces:**
- `rows.read_positions(plex: Plex, now: int) -> int`: for `in_plex` Plex rows whose `plex_pos_read_at` is over an hour old and that nobody watched in the last 180 s (`recorder.watched_recently`), reads `viewOffset`, `lastViewedAt`, `viewCount` with `plex.library_item`. If `lastViewedAt > (watched_at or 0)` and the difference is 5 s or more, sets `position` and `plex_position` to Plex's (so `send_positions` does not echo it). Played to the end in Plex sets `watched_through_at`. A 404 is left to `check_gone` (Task 8). Returns rows changed.
- `handover.send_positions` sends a Plex row only when it is `in_plex` (copy and held rows are never `in_plex`), which keeps the copy timeline out of Plex.

- [ ] **Step 1: Write the failing tests:** `test_plex_position_newer_is_taken`, `test_ours_newer_is_kept`, `test_a_small_difference_is_ignored`, `test_not_read_while_watching`, `test_read_at_most_once_an_hour`, `test_watched_in_plex_marks_it_watched`, `test_our_position_reaches_plex_for_a_finished_plex_row`, `test_a_taken_position_is_not_sent_back`, `test_send_positions_never_sends_a_copy_timeline_row` (rows in `recording` and `finished` with `plex_rating_key` set: `fake_plex.STATE.positions` stays empty).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_positions.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** and call `read_positions` from `slow_tick`.
- [ ] **Step 4: Run** the new tests and `tests/test_recorder.py -k position`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: where you stopped reaches Plex, and Plex's newer position comes back`.

### Task 8: Delete rules

**Files:**
- Modify: `app/plexrec/rows.py`, `app/routes/tv.py:1558` (`tv_recording_delete`), `:476` (`recording_json`), `app/templates/recordings.html:1456-1468`, `app/templates/home.html`
- Test: `tests/test_plexrec_delete.py`, `tests/ui/test_plex_recordings.py`

**Interfaces:**
- `rows.delete(rec, also_in_plex: bool | None = None) -> None`: `None` means the setting `plexrec_delete_in_plex`. In Plex: `plex.delete_item(plex_rating_key)` first; a Plex error raises `handover.HandoverError("Plex did not answer, so nothing was deleted: ...")` and nothing changes. Then `recorder.cancel(rec_id)` (our folder only). Not in Plex: `recorder.cancel` and a `plex_hidden` row keyed by the rating key (or `grab:<id>` while recording, Ruling 7). Never touches a file in a Plex folder.
- `rows.check_gone(plex: Plex, now: int) -> int`: an `in_plex` Plex row whose item is 404 and whose local root is present (the `_library_present` idea for its section) is deleted with `recorder.cancel`; while someone watches (`watched_recently` or `ondemand.running`) it gets `plex_gone = 'deleted'` and goes on the first tick after they stop. From `slow_tick`.
- `POST /api/tv/recordings/{id}/delete` takes form `in_plex` (`""`, `"1"`, `"0"`); a Plex row goes to `rows.delete`. Same permission as today (`_may_delete`).
- `recording_json` gains `"delete_confirm": str` and `"delete_in_plex_too": str | None`. Plex row, setting on: `"Deletes it from CouchElephant and from Plex."`, none. Setting off: `"Removes it from CouchElephant. Plex still has it."`, `"Delete in Plex too"`. While Plex records, setting on: `"Stops and deletes it in Plex too."`, none; setting off: `"Removes it from CouchElephant. Plex is still recording it."`, none. CouchElephant rows keep today's words (the web builds them as now; the field carries the same sentence for the apps).
- `recording_json` gains `"end_note": str | None`: `"This recording was deleted in Plex."` when `plex_gone = 'deleted'`.

- [ ] **Step 1: Write the failing tests:** `test_delete_with_the_setting_on_deletes_in_plex_then_here`, `test_delete_with_it_off_keeps_plex_and_hides_the_row` (next scan does not make it again), `test_delete_in_plex_too_button_deletes_in_plex`, `test_plex_not_answering_deletes_nothing`, `test_delete_never_writes_in_a_plex_folder` (`plex_folder_guard`), `test_deleted_in_plex_removes_the_row`, `test_deleted_in_plex_while_watched_waits_and_says_so`, `test_a_television_without_delete_is_refused`. Playwright `test_delete_asks_the_red_question_and_leaves_the_file_with_the_setting_off`: setting off, click Delete, the red text reads exactly the off sentence, confirm, the row is gone, the file is still in the fake library; then setting on, the red text reads the on sentence.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_api.py -k delete`, `scripts/test.sh --ui -k recording_delete`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: delete follows the setting, Plex's own delete wins`.

### Task 9: The Mode 2 notice

**Files:**
- Modify: `app/plexrec/__init__.py`, `app/health.py` (code constant), `app/sync.py:1500` (after `sync_recordings` in `_sync_everything`)
- Test: `tests/test_plexrec_mode2.py`

**Interfaces:**
- `health.PLEX_DVR_RULES = "plex_dvr_rules"`, owns set `PLEX_DVR_RULE_CODES`.
- `plexrec.rules_notice(now: int) -> None`: in Mode 2, when `plex_subscriptions` has a row with `owned_by_us = 0`, raises severity `warn`, title `"Plex DVR still has recording rules. CouchElephant records for you, so you can remove them in Plex."`; clears when there are none, and in Modes 1 and 3.

- [ ] **Step 1: Write the failing tests:** `test_mode_2_with_plex_rules_raises_the_notice` (exact text), `test_it_clears_when_plex_has_no_rules_left`, `test_rules_we_made_do_not_count`, `test_mode_1_never_raises_it`, `test_mode_2_lists_and_copies_no_plex_recording` (a growing grab in Mode 2: no row, no file under the recordings folder), `test_the_locked_plex_card_is_unchanged_in_mode_2`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_mode2.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_health.py tests/test_sync.py tests/test_modes_unchanged.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Mode 2: a notice while Plex DVR still has recording rules of its own`.

### Task 10: The "Plex recordings" settings block

**Files:**
- Modify: `app/routes/settings.py:103-180` (`NUMBERS`, `KEYS`, the on/off list in `apply`), `app/templates/_settings.html` (new section `data-sec="recording" data-tab="plex-recordings" data-tab-label="Plex recordings"` after the `recorder` tab), `app/routes/settings.py` page context (`plexrec_mode`, `plexrec_why_off`)
- Test: `tests/test_plexrec_settings.py`, `tests/ui/test_plex_recordings.py`

**Interfaces:**
- This task adds the three knobs Release 1 uses: `plexrec_list`, `plexrec_delete_in_plex`, `plexrec_scan_finished`. Tasks 16 and 18 add their rows to the same block. `NUMBERS` later gains `plexrec_copies_max: (1, 8)`, `plexrec_copy_idle_minutes: (0, 1440)`, `plexrec_cancel_keep_hours: (0, 720)`.
- The tab renders only when `plexrec.mode() == 1`. With the recorder unavailable it shows `recorder.why_unavailable()` above the knobs.

- [ ] **Step 1: Write the failing tests:** `test_the_block_shows_only_in_mode_1` (Modes 2 and 3: no tab, no key names in the page), `test_toggles_save_through_apply`, `test_why_off_is_shown_without_a_recordings_folder`. Playwright `test_plex_recordings_settings`: open Settings, Recording, Plex recordings; the three labels read exactly as the spec; turn "Show Plex recordings in the list" off; Recordings has no Plex card; turn it on.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests and `scripts/test.sh --ui -k settings`. Expected: PASS.
- [ ] **Step 5: Commit** `Settings: a Plex recordings block, shown only when Plex records`.

### Task 11: Apple apps: finished Plex recordings and their delete question

**Files:**
- Modify (in `clients/apple`): `Shared/Models.swift:15-94` (`locked`, `deleteConfirm`, `deleteInPlexToo`, `endNote`; `byPlex` stays the stored field, the lock reads `locked`), `Shared/Hub.swift:185,314,336` (menu and delete use `locked` and the server's sentence; second red button when `deleteInPlexToo` is set, posting `in_plex=1`), `Phone/HomeView.swift:149-204`, `TV/Cards.swift:35-101` (no "In Plex" pill on a Plex row), Swift strings from Task 1
- Modify: `scripts/apple_test_server.py` (env `COUCHELEPHANT_TEST_MODE1=1`: `recorder_default = plex`, a temp library, `PlexDvr`; routes `POST /test/plex/finished` seeds a finished DVR item and runs the scan)
- Test: `clients/apple/UITests/Phone/PlexRecordingsTests.swift`, `clients/apple/UITests/TV/PlexRecordingsTVTests.swift`

**Interfaces:**
- `Recording.locked` decodes `locked`, defaulting to `recordedBy == "plex"` for older servers. `deleteConfirm` defaults to today's sentence.

- [ ] **Step 1: Write the failing UI tests:** `testAFinishedPlexRecordingPlays` (tap the card, the player shows and its time passes 2 s), `testDeletingAPlexRecordingAsksTheServersQuestion` (the alert text equals the on sentence; with the setting off, a second button "Delete in Plex too"), `testNoInPlexPillOnAPlexRecording`; the TV file has the same three, driven by the remote.
- [ ] **Step 2: Run in the VM** (`ios-run`, skill apple-mac-deploy; test server per `docs/DEVELOPING.md` with `COUCHELEPHANT_TEST_MODE1=1`). Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the iPhone, iPad and Apple TV simulators. Expected: PASS. Look at a screenshot of each.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Apps: Plex recordings play, and delete asks what the server says`. Main repo: `Apple test server: a Mode 1 house with a fake Plex DVR`.

### Task 12: Release 1.5.55

- [ ] Full suite `scripts/test.sh`; only known local-environment failures may fail. `tests/test_modes_unchanged.py`, `tests/test_plexrec_guard.py` and `tests/test_us_spelling.py` pass.
- [ ] Opus review of `git diff v1.5.54..HEAD`, focus on Review Focus 1, 4 and 5 and the delete path; fix every real finding.
- [ ] Bump `VERSION` to 1.5.55; `CHANGELOG.md`: "Plex DVR recordings that are finished now show in the recordings list and play, when Plex makes your recordings. Where you stopped reaches Plex, and Plex's newer position comes back. Delete follows a new setting. A CouchElephant DVR house is told when Plex still has recording rules." plus the two ride-alongs.
- [ ] Tag and release per `docs/RELEASING.md` (`git tag v1.5.55 && git push origin main v1.5.55`), deploy with `deploy.sh`, check the live house: Recordings loads, Guide loads, Settings shows the right blocks for its mode.
- [ ] TestFlight the Apple apps (standing OK for every finished version).
- [ ] Commit `Release 1.5.55`.

---

## Release 2: in-progress Plex recordings play from a copy (1.5.56)

### Task 13: Follow Plex's schedule, and a row per recording in progress

**Files:**
- Modify: `app/sync.py:1296` (split `refresh_grabs` out of `sync_recordings`), `app/plexrec/rows.py`, `app/routes/tv.py:560` (`_plex_now`)
- Test: `tests/test_plexrec_grabs.py`

**Interfaces:**
- `sync.refresh_grabs(plex: Plex) -> int`: the `plex_grabs` half of `sync_recordings` (which now calls it), also storing `guid` and `part_file` (the probe says whether Plex fills it in progress). `slow_tick` calls it every 60 s in Mode 1.
- `rows.from_grabs(now: int) -> list[int]`: one row per `inprogress` grab with no row (Ruling 2 skip; hidden grabs skipped): `state 'recording'`, `recorded_by 'plex'`, `plex_grab_id`, `plex_section` (the subscription's `target_section`), titles from `plex_grabs` (the addendum: `complete` items have none), channel, `begins_at`, `ends_at`, `starts_at` and `stops_at` widened by the subscription's padding (field names from the probe), program fields from `programs` by `guid`, `plex_copy_state 'looking'` when `plexrec.copying()` else `'off'`.
- `rows.grab_end(rec, now: int) -> str | None`: `'complete'` when the grab is `complete` (or the item appeared), `'canceled'` when the grab left the schedule or went to `error` before `ends_at`, else None.

- [ ] **Step 1: Write the failing tests:** `test_an_inprogress_grab_becomes_a_recording_row`, `test_a_grab_booked_through_plex_by_a_pass_is_followed` (Ruling 2), `test_a_grab_with_a_ce_recording_row_is_skipped`, `test_a_hidden_grab_is_not_made_again`, `test_scheduled_grabs_make_no_row`, `test_padding_comes_from_the_subscription`, `test_copy_off_makes_an_off_row`, `test_home_shows_one_card_not_a_locked_one`, `test_grab_end_complete_and_canceled`, `test_sync_recordings_still_mirrors_everything` (existing `tests/test_sync.py` unchanged).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_grabs.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_sync.py tests/test_passes.py tests/test_modes_unchanged.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: Plex's schedule every minute, and a row for each recording in progress`.

### Task 14: Finding the `.grab` file

**Files:**
- Create: `app/plexrec/find.py`, `tests/test_plexrec_find.py`

**Interfaces:**
- `find.Growth()`: `seen(path: str, size: int, now: float) -> bool` true when the size grew within the last 60 s.
- `find.candidates(dirs: list[str], growth: Growth, now: float) -> list[str]`: files under each `.grab` (any depth) ending `.ts`, or read as MPEG-TS by `ffprobe` when the probe shows another name, that grew within 60 s.
- `find.score(path: str, grab, callsign: str, now: float) -> float`: 0.5 when ctime is within 120 s of `begins_at` minus the start padding (linear to 0 at 600 s), plus 0.3 when the MPEG-TS service or provider name contains the channel's call sign (case and spaces ignored), plus 0.2 by how close the bytes-per-second-implied length is to the elapsed time.
- `find.choose(grab, paths: list[str], callsign: str, now: float) -> str | None`: one candidate wins outright; several need the best to beat the second by 0.25; else None.
- `find.locate(rec, growth: Growth, now: float) -> str | None`: `plex_grabs.part_file` through `places.to_local` first, then `choose` over the section's `.grab` dirs, skipping paths another row holds in `plex_src_path`. Stores `plex_src_path` once and never re-matches (the file moves under it).
- A row still `looking` keeps its `plex_seen_at` of the first try; Task 19 turns 120 s of looking into the notice.

- [ ] **Step 1: Write the failing tests:** `test_one_growing_file_is_it`, `test_two_at_once_are_told_apart_by_start_and_service_name`, `test_no_clear_winner_matches_nothing`, `test_part_file_from_plex_is_used_first`, `test_a_held_path_is_not_matched_twice`, `test_a_file_that_stopped_growing_is_not_a_candidate`, `test_odd_folder_names_do_not_matter` (names from the probe samples).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_find.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement**, and call `locate` from `plexrec.tick` for `looking` rows.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: find the file Plex is recording into`.

### Task 15: The follower: a read-only growing copy that plays, with Skip ad

**Files:**
- Create: `app/plexrec/follow.py`, `tests/test_plexrec_follow.py`
- Modify: `app/recorder.py` (`start_follow`, `follow_done`; `_watch_running` unchanged), `app/routes/tv.py:476` (`recording_json` note and `playable` for Plex rows)

**Interfaces:**
- `follow.Follower(threading.Thread)(rec_id: int, src: str, dest: str, reopen: bool)`: the surface `recorder._watch_running` reads from a capture (`bytes`, `error`, `gaps = []`, `box_id = None`, `connected_at`), plus `state: str` and `stop(drain: bool = True)`. Every 5 s it reads from its offset to the end in 1 MiB pieces, appends to `dest`, flushes. It starts at `os.path.getsize(dest)` (restart resume; the Plex file only grows). A source shorter than the copy sets `state = 'incomplete'` and stops, keeping the copy.
- `follow.open_readonly(path: str) -> int`: `os.open(path, os.O_RDONLY)`; on Windows `CreateFileW` with `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE` through `ctypes`, then `msvcrt.open_osfhandle`. Never a lock, never a write flag.
- `follow.needs_reopen(path: str) -> bool`: true on `nfs`, `nfs4`, `cifs`, `smb3`, `fuse.sshfs` (from `/proc/mounts`) and Windows UNC paths. Then the file is opened by path each tick and read from the offset.
- `follow.start(rec, src: str) -> None` and `follow.should_end(rec, now: int) -> bool` (any spec end condition). At the end the follower drains once more and `recorder.follow_done(rec_id, state)` sets `state 'finished'`, `ended_at`, `bytes`, `plex_copy_state` (`complete` or `incomplete`).
- `recorder.start_follow(rec, follower) -> None`: a `Job` whose `capture` is the follower, `capturing = True`, and a converter on `broadcast.ts` (the "still recording" viewing copy). `recorder.follow_done(rec_id: int, state: str) -> None` calls `job.stop_capture()`.
- `recording_json` for a Plex row: `playable` when the copy has segments; `note` `"Plex is recording. It plays here when Plex finishes."` for `off`; `"Plex is recording"` for `waiting`.
- Skip ad: `adskip` runs unchanged on the copy (live scan while `recording`, final scan when `finished`).

- [ ] **Step 1: Write the failing tests** (all with `plex_folder_guard` on): `test_copy_equals_source_through_a_rename_mid_read`, `test_copy_after_copy_then_delete_is_whole_or_shorter_never_rewritten`, `test_restart_resumes_from_the_copy_length` (no byte of the copy rewritten: compare a hash of the first part), `test_a_shrunk_source_keeps_the_copy_and_flags_it`, `test_two_grabs_are_followed_at_once`, `test_end_by_grab_status`, `test_end_by_path_gone`, `test_end_by_no_growth_after_ends_at`, `test_network_mount_reopens_by_path` (`needs_reopen` patched true), `test_windows_share_delete_allows_the_move` (`skipif(os.name != "nt")`), `test_it_plays_while_plex_records` (master and index 200, segment count grows across two ticks), `test_live_ad_scan_runs_on_the_copy` and `test_final_ad_scan_runs_on_the_finished_copy` (`fake_comskip`), `test_adskip_settings_off_are_obeyed_for_plex_rows`, `test_no_tuner_is_used` (fake tuner sees no stream request).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_follow.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement**, and start followers from `plexrec.tick` for rows `locate` matched.
- [ ] **Step 4: Run** the new tests, `tests/test_recorder.py tests/test_adskip.py tests/test_ondemand.py tests/test_plexrec_guard.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: a read-only growing copy that plays while Plex records`.

### Task 16: The disk guard and the copy limit

**Files:**
- Modify: `app/plexrec/follow.py`, `app/templates/_settings.html` (rows "Copy Plex recordings while they record" and "Most copies at once"), `app/routes/settings.py` (keys)
- Test: `tests/test_plexrec_disk.py`, `tests/ui/test_plex_recordings.py`

**Interfaces:**
- `follow.room_needed(rec, now: int) -> int`: the rest of Plex's recording, `(ends_at + end padding - now) * observed bytes per second * 1.10`, counted twice when `os.stat(recordings dir).st_dev == os.stat(plex source dir).st_dev`, plus the rest of each CouchElephant recording running on the recordings disk at its own rate (Ruling 5).
- `follow.room_ok(rec, now: int) -> bool`: `shutil.disk_usage(recordings dir).free >= room_needed`. Checked before a copy starts and every tick. Short: the follower stops first, `plex_copy_state = 'no_room'`, note `"Plex is recording, can't copy: disk full"`. Plex's recording goes on untouched.
- `follow.pick_to_copy(now: int) -> list[int]`: rows to copy within `plexrec_copies_max`, the one a person opened last first (`watched_at` desc), then `begins_at`. The others are `waiting` and start when a slot frees.

- [ ] **Step 1: Write the failing tests:** `test_disk_full_stops_the_copy_first` (patch `shutil.disk_usage`), `test_a_shared_disk_counts_twice`, `test_ce_recordings_come_before_the_copy`, `test_a_third_copy_waits_until_one_finishes`, `test_the_last_opened_is_copied_first`, `test_copy_off_lists_but_does_not_play`, `test_max_copies_bounds`. Playwright: the two new settings rows read as the spec and save.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests and `tests/test_plexrec_follow.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: Plex's recording comes first for disk space, and a limit on copies`.

### Task 17: Plex finishes: the final file, the quiet switch, and held rows

**Files:**
- Create: `app/plexrec/switch.py`, `app/plexrec/audiomap.py` (the `AudioMap` type and the byte check only; Release 3 builds sound maps), `tests/test_plexrec_switch.py`
- Modify: `app/plexrec/rows.py`, `app/ondemand.py:83-100` (`_source`, `use`), `app/routes/tv.py:455-500` (`_plex_file_gone`, `_on_demand_seconds`, `recording_json`), `app/templates/recordings.html` (menu item "Plex's cut version")

**Interfaces:**
- `rows.find_final(plex: Plex, rec, now: int) -> dict | None`: the item in `plex_section` from `recently_added` whose title, `grandparentTitle` and `originallyAvailableAt` (or season and episode) match the row, added after `started_at` minus the start padding; then `plex.library_item` for `Media/Part/file`. Sets `plex_rating_key` and `plex_final_path` (local).
- `audiomap.Segment = tuple[float, float, float]` (final start, final end, copy start). `audiomap.AudioMap(segments: list[Segment], trusted: bool, reason: str = "")` with `to_json() -> str`, `from_json(text: str) -> AudioMap`, `forward(copy_s: float) -> tuple[float, bool]` (final position, whether it fell in a removed range: then the start of the next kept segment), `back(final_s: float) -> float`. `audiomap.identity(seconds: float) -> AudioMap`. `audiomap.same_bytes(copy_path: str, final_path: str) -> bool` (same size, same first and last MiB).
- `switch.stable(rec, path: str, now: int) -> bool`: size and mtime unchanged for 120 s, kept in `plex_final_stat`.
- `switch.settle(rec, plex: Plex, now: int) -> None`, the per-row state machine from `plexrec.tick`: no copy (`none`, `off`, `waiting`, `looking`) goes straight to `in_plex` on the final file; with a copy, `same_bytes` gives `identity`; anything else is held here until Release 3 (`hold(rec, "no map yet", now)`, retried by the Release 3 worker).
- `switch.switch(rec, amap: AudioMap, final_path: str, now: int) -> None`: `state 'in_plex'`, `plex_path = final_path`, `plex_map`, `plex_switch_state 'ready'`, `plex_switched_at`, `source_epoch + 1`, `position = amap.forward(position)[0]`. In this release only when nobody watched within the idle minutes (Release 4 lifts that).
- `switch.hold(rec, reason: str, now: int) -> None`: `plex_switch_state 'held'`, row stays `finished` on the copy, `plex_cut_uid` set, `plex_map_next_at = now + 3600`.
- `ondemand.use(uid)` resolves a `plex_cut_uid` too (source `plex_final_path`, no resume stored), and serves an `in_plex` Plex row from `plex_path` even when its copy's viewing playlist is complete. `recording_json` gains `"cut_playlist": str | None` (`/hls/{cut uid}/master.m3u8?start=0` for held rows) and `"epoch"` (`source_epoch`).

- [ ] **Step 1: Write the failing tests:** `test_final_found_by_title_and_date`, `test_final_must_be_stable_for_120_s`, `test_final_not_found_stays_on_the_copy`, `test_same_bytes_switches_with_offset_0` (`PlexDvr.finish("rename")`), `test_a_row_without_a_copy_goes_straight_to_the_final_file`, `test_a_cut_final_is_held_on_the_copy`, `test_held_plays_the_copy_and_offers_the_cut_version` (cut playlist 200, from 0, a position post for it changes nothing), `test_no_switch_while_someone_watches`, `test_after_the_switch_playback_comes_from_plex_file` (index 200, `_source` is the final path), `test_position_is_mapped_at_the_switch`, `test_send_positions_sends_the_mapped_position_after_the_switch`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_switch.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_ondemand.py tests/test_plexrec_follow.py tests/test_plexrec_positions.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: move to Plex's final file when it is the same, hold the copy when it is not`.

### Task 18: Tidy, cancels, and leaving Mode 1

**Files:**
- Create: `app/plexrec/tidy.py`, `tests/test_plexrec_tidy.py`
- Modify: `app/plexrec/__init__.py` (ticks), `app/plexrec/rows.py` (`removal_on`), `app/routes/tv.py:476` (`note`, `end_note`), `app/templates/_settings.html` and `app/routes/settings.py` (rows "Remove a copy this many minutes after the last watch" and "Keep a copy that was canceled in Plex for N hours")

**Interfaces:**
- `tidy.tidy(now: int) -> None`: removes `broadcast.ts`, `view/`, `ads/` and `od/` of the copy (not the row) when the row is `in_plex` and `ready`, nobody watched for `plexrec_copy_idle_minutes`, no on-demand run uses it, the final file is stable, and (Ruling 6) the 24-hour re-check window is over or Plex's removal is off. Held copies stay 14 days or until the cut version is played; then the row moves to the final file with position 0, breaks cleared and a final scan queued. Done under `ondemand.lock(uid)`, as `handover.tidy` does.
- `rows.removal_on(plex: Plex) -> bool`: Plex's commercial removal is on, from `plex.dvr_settings()` (setting name from the probe), cached in setting `plexrec_removal_on` by `slow_tick`.
- `tidy.on_cancel(rec, now: int) -> None` (called when `rows.grab_end` says `canceled`): the follower drains and stops, `plex_gone = 'canceled'`, note `"Plex canceled this"`, `end_note` `"Plex canceled this recording."`; the row is removed `plexrec_cancel_keep_hours` later, not while watched.
- `tidy.orphans(now: int) -> int`: at start and once a day, any folder under the recordings folder named by a Plex row's `uid` or `plex_cut_uid` whose row is gone, or a row Plex deleted, is removed. Never a folder of a CouchElephant row.
- `tidy.leave_mode_1(now: int) -> None`: called by `tick` when `mode()` is no longer 1 and followers run: stop every follower, keep rows (hidden by `shown`), copies go by the tidy rules once nobody watches. Nothing is deleted in Plex.

- [ ] **Step 1: Write the failing tests:** `test_copy_removed_when_every_condition_holds_and_not_before` (one test per condition held back), `test_idle_minutes_setting_is_used`, `test_held_copy_kept_14_days_then_moves_to_the_final_file`, `test_playing_the_cut_version_ends_the_hold`, `test_copy_kept_through_recheck_when_plex_removal_is_on`, `test_cancel_keeps_the_copy_24_hours_then_removes_it`, `test_cancel_keep_hours_setting_is_used`, `test_cancel_while_watched_waits`, `test_delete_while_plex_records_hides_and_stops_the_copy` (Ruling 7), `test_orphans_are_removed_and_ce_folders_are_not`, `test_leaving_mode_1_stops_copies_and_deletes_nothing_in_plex` (Review Focus 2). Playwright: the two new settings rows read as the spec and save.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests and every `tests/test_plexrec_*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: copies go when they are no longer needed, and a cancel keeps the scene`.

### Task 19: Notices and issue-report counts

**Files:**
- Create: `app/plexrec/notices.py`, `tests/test_plexrec_notices.py`
- Modify: `app/reportbuild.py:126` (`server_part`), `app/plexrec/__init__.py` (`slow_tick` calls `sweep`)

**Interfaces:**
- `notices.sweep(now: int) -> None`: builds the raised list from row state and calls `health.record(raised, now, owns=...)` where `owns` is every open `plexrec_` code plus the raised ones. Codes and texts (`{title}` is the row's title, `{name}` the section's title, `{time}` `h:mm:ss`):
  - `plexrec_no_file_<id>` (looking for 120 s): `"Plex is recording {title} but CouchElephant can't see the file yet. It will keep looking."`
  - `plexrec_folder_<section key>` (`places.unreadable()`): `"CouchElephant can't read Plex's folder {name}. Plex recordings won't play here until it can."` with `folders.describe` text as the hint.
  - `plexrec_no_room_<id>`: `"Not enough room to copy {title} so it can play while recording. Plex's own recording is not affected."`
  - `plexrec_short_<id>` (`incomplete`): `"Part of {title} could not be copied. It plays up to {time}."`
  - `plexrec_no_final_<id>` (finished 2 hours ago, no final): `"Plex finished {title} but CouchElephant can't find the final file. The copy is still here."`
  - `plexrec_untrusted_<id>` (held): `"Plex changed {title} after recording and CouchElephant could not line the two up. It plays from its own copy."`
  Severity `warn`. No notice for a normal copy, a normal switch, a retry that worked, a deletion in Plex, a cancel, or a scan find.
- `notices.bump(name: str) -> None` and `notices.counts() -> dict` with keys `followed`, `copies`, `maps_trusted`, `maps_untrusted`, `held`, `notices` (setting `plexrec_counts` JSON). `server_part` adds `"plex_recordings": notices.counts()`.

- [ ] **Step 1: Write the failing tests:** one per code (raised with the exact text, cleared when the cause goes), `test_a_good_recording_raises_nothing` (a full `PlexDvr` run start to switch: `health.open_notices()` empty), `test_the_report_has_counts_and_no_title_or_path` (search `json.dumps(report)` for the title, the folder and the file name).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_notices.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_health.py tests/test_reportbuild.py tests/test_reportscrub.py`, `scripts/test.sh --ui -k notices`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: a notice for each problem and none for anything that went right`.

### Task 20: Web: in-progress Plex recordings play

**Files:**
- Modify: `app/templates/home.html:51-70` (a Plex row that can play is a normal card with the "Recording" badge, unlocked; a row that cannot shows its note), `app/templates/recordings.html` (row note, "Plex's cut version" menu, `end_note` at the end of play), `app/static/js/player.js` (show `end_note` when playback ends)
- Test: `tests/ui/test_plex_recordings.py`

- [ ] **Step 1: Write the failing Playwright tests** with `PlexDvr` growing a file: `test_plex_recording_plays_while_plex_records` (Home: the card has the "Recording" badge and no lock, click, plays from the start; Recordings: same card look, no "Plex" pill), `test_skip_ad_inside_a_break_on_a_plex_copy` (seek into the fixture's break, click Skip ad, time is past the break end), `test_scrub_inside_what_exists`, `test_copy_off_shows_the_note_and_no_play`, `test_held_row_offers_plex_cut_version` (menu item plays from 0), `test_a_canceled_recording_says_so_at_the_end`.
- [ ] **Step 2: Run** `scripts/test.sh --ui -k plex_recordings`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** it and `scripts/test.sh --ui -k "recordings or home"`. Expected: PASS.
- [ ] **Step 5: Commit** `Web: Plex recordings play while Plex records them`.

### Task 21: Apple apps: in-progress Plex recordings play

**Files:**
- Modify (in `clients/apple`): `Phone/HomeView.swift:149-204` and `TV/Cards.swift:35-101` (a playable Plex row is a normal card with the "Recording" badge), `Shared/Hub.swift` (`RecordingMenu`: Start from beginning, Join live, Resume for Plex rows; "Plex's cut version" when `cutPlaylist` is set), `Shared/Models.swift` (`cutPlaylist`, `epoch`), `Shared/PlayerView.swift` (show `endNote` when playback ends)
- Modify: `scripts/apple_test_server.py` (`POST /test/plex/start` starts a growing recording; `POST /test/plex/finish?how=rename|cut` finishes it)
- Test: `PlexRecordingsTests.swift`, `PlexRecordingsTVTests.swift`

- [ ] **Step 1: Write the failing UI tests:** `testAPlexRecordingPlaysWhilePlexRecords` (the card shows "Recording", tap, the player's time passes 2 s), `testSkipAdOnAPlexRecording`, `testPlexCutVersionIsInTheMenu` (finish with `cut` before the Release 3 map: held), `testACanceledRecordingSaysSo`.
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the iPhone, iPad and Apple TV simulators. Expected: PASS. Look at a screenshot of each.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Apps: Plex recordings play while Plex records them`.

### Task 22: Release 1.5.56

- [ ] Full suite `scripts/test.sh`; `tests/test_modes_unchanged.py` and `tests/test_plexrec_guard.py` green.
- [ ] Staging run on the owner's Plex (reads only): a staging CouchElephant container in Mode 1, the library mounted read-only, the owner books a 5 to 10 minute show. Play it in the staging web page from a few minutes in; check the copy grows, plays, the row moves to the final file when nobody watches, the copy is gone 10 minutes later, and no notice shows. Delete the staging container's rows; the owner deletes the test recording in Plex.
- [ ] Opus review of the Release 2 diff, focus on the follower (read-only, restart, rename), the disk guard and Review Focus 2; fix every real finding.
- [ ] Bump to 1.5.56; `CHANGELOG.md`: "Plex DVR recordings play in CouchElephant while Plex is still recording them, from a copy CouchElephant keeps only as long as it is needed. Skip ad works on them." Tag, release, deploy; check the live house.
- [ ] TestFlight the Apple apps.
- [ ] Commit `Release 1.5.56`.

---

## Release 3: the sound map (1.5.57)

### Task 23: Ship `fpcalc` and numpy

**Files:**
- Modify: `requirements.txt` (`numpy==2.1.3`), `Dockerfile` (`libchromaprint-tools`), `packaging/tools.json` and `packaging/fetch_tools.py` (chromaprint 1.5.1 `fpcalc` for Windows, macOS and Linux), `packaging/licenses/` (chromaprint LGPL 2.1 text), `packaging/couchelephant.spec` (numpy hidden imports if needed), `packaging/smoke.py` (`_check_fpcalc`), `app/paths.py:75` (docstring names `fpcalc`)
- Test: `tests/test_packaging_files.py`, `tests/test_frozen_imports.py`

**Interfaces:**
- `paths.tool("fpcalc")` resolves like ffmpeg (env `COUCHELEPHANT_FPCALC`, bundle, PATH).

- [ ] **Step 1: Write the failing tests:** `test_fpcalc_is_in_every_tools_entry_with_a_license`, `test_numpy_imports_in_the_frozen_build_list`, `test_smoke_checks_fpcalc`.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Add** the dependency, tool entries and smoke check.
- [ ] **Step 4: Run** them, then build the image locally and run `fpcalc -version` in it. Expected: PASS and a version line.
- [ ] **Step 5: Commit** `Packaging: chromaprint's fpcalc and numpy for the sound map`.

### Task 24: Fingerprints, anchors and segments

**Files:**
- Modify: `app/plexrec/audiomap.py`
- Test: `tests/test_audiomap.py`

**Interfaces:**
- `audiomap.pick_streams(copy_path: str, final_path: str) -> tuple[int, int]`: the copy's first audio stream; in the final file the stream with the same language and codec, else its first.
- `audiomap.fingerprint(path: str, stream: int) -> numpy.ndarray` (uint32): `ffmpeg -vn -map 0:a:<n> -ac 1 -ar 11025 -f s16le -` piped to `fpcalc -raw -length 0 -format s16le -rate 11025 -channels 1 -`, both under `nice -n 19`; nothing written to disk.
- `audiomap.Anchor = tuple[float, float, float]` (final s, copy s, bit error rate). `audiomap.anchors(final_fp, copy_fp) -> list[Anchor]`: windows of 64 values every 32 across the final print, best offset in the copy by bit error rate (XOR popcount / 32 / 64), accepted below 0.30 and at least 0.10 under the second best; the search may narrow to offsets at or after the previous accepted anchor's.
- `audiomap.segments_from(anchors: list[Anchor]) -> list[Segment]`: offsets within 0.25 s join; a larger offset is a cut; an offset that goes down is dropped.

- [ ] **Step 1: Write the failing tests** with `teststreams` and `cut` ground truth: `test_no_cut_is_one_segment`, `test_one_cut_is_found_within_a_fingerprint_step`, `test_three_cuts`, `test_cut_at_the_very_start`, `test_cut_at_the_very_end`, `test_a_reencoded_track_still_anchors`, `test_music_and_silence_do_not_make_false_anchors`, `test_a_reordered_audio_track_is_picked_by_language`, `test_an_offset_that_goes_down_is_dropped`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_audiomap.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with numpy (`np.unpackbits` or a 16-bit popcount table over XORed views).
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `Sound map: fingerprints, anchors and segments`.

### Task 25: Refine, gates, and the accuracy table

**Files:**
- Modify: `app/plexrec/audiomap.py`
- Test: `tests/test_audiomap_accuracy.py`

**Interfaces:**
- `audiomap.refine(segments: list[Segment], copy_path: str, final_path: str) -> list[Segment]`: 8 kHz mono PCM near each cut, normalized cross-correlation of 1-second slices stepping from both sides to the first differing sample; one cross-correlation across a 20 s slice per segment for its exact offset.
- `audiomap.gates(segments: list[Segment], final_seconds: float, copy_seconds: float) -> tuple[bool, str]`: the four spec gates; the reason names the first that failed.
- `audiomap.build(copy_path: str, final_path: str) -> AudioMap`: `same_bytes` first (identity), else streams, prints, anchors, segments, refine, gates.

- [ ] **Step 1: Write the failing tests**, each over speech-like, music and silence programs at 10 min and 60 min: `test_position_error_under_50_ms_at_p99`, `test_cut_points_within_100_ms`, `test_landing_scene_within_250_ms`, `test_a_different_program_is_never_trusted` (0 false maps across 10 seeds), `test_coverage_gap_and_duration_gates_each_refuse`, `test_more_than_40_percent_removed_is_untrusted`, `test_one_hour_maps_in_under_60_s` (`@pytest.mark.slow`).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_audiomap_accuracy.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run**, slow tests included. Expected: PASS. Write the measured numbers into the spec's accuracy table as a "measured" column.
- [ ] **Step 5: Commit** `Sound map: refine to the sample, the trust gates, and measured accuracy`.

### Task 26: The map in the flow: held rows, re-check and ad breaks

**Files:**
- Modify: `app/plexrec/switch.py`, `app/plexrec/rows.py`, `app/adskip.py:307-333` (`_start_final` source, Ruling 8)
- Test: `tests/test_plexrec_mapflow.py`

**Interfaces:**
- `switch.Mapper`: one background worker, one map at a time at `nice -n 19`, fed by `settle` (`plex_switch_state 'mapping'`). Trusted: `switch` (still only when idle until Release 4). Untrusted: `hold`, retry at `plex_map_next_at` (1 hour, then 24 hours, then stop; `plex_map_tries`).
- Consumes `rows.removal_on` (Task 18).
- `switch.recheck(rec, now: int) -> None`: inside 24 hours of `plex_switched_at`, a changed size or mtime of `plex_path` sets `mapping` and maps the copy against the new file, then switches again; with the copy gone, Ruling 6.
- `switch.map_breaks(rec_id: int, amap: AudioMap) -> int`: each copy break fully inside a removed range is dropped; the rest are moved by `forward` and clipped to their segment; rows rewritten with `final = 0`, and `ads_final`, `ads_fails`, `ads_tried_at` reset to 0 so the final scan runs on the final file and replaces them.
- `adskip._start_final`: a Plex row in `in_plex` scans `plex_path`, even while its copy exists.

- [ ] **Step 1: Write the failing tests:** `test_a_cut_final_gets_a_trusted_map_and_switches`, `test_a_wrong_final_is_held_and_retried_at_1_and_24_hours_then_stops`, `test_a_late_change_inside_24_hours_maps_again`, `test_a_late_change_after_the_copy_is_gone_keeps_position_and_rescans`, `test_breaks_inside_a_cut_are_dropped`, `test_breaks_outside_are_shifted`, `test_offset_0_keeps_breaks`, `test_the_final_scan_on_the_final_file_replaces_mapped_breaks`, `test_only_one_map_runs_at_a_time`, `test_untrusted_count_and_notice` (with Task 19).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_mapflow.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_adskip.py`, every `tests/test_plexrec_*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: map a changed final file by sound, move the ad breaks, check again for a day`.

### Task 27: Release 1.5.57

- [ ] Full suite `scripts/test.sh` with the slow tests; `tests/test_modes_unchanged.py` green.
- [ ] Opus review of the Release 3 diff, focus on false maps (Anti-goal: never a guess) and packaging on all three OSes; fix every real finding.
- [ ] Bump to 1.5.57; `CHANGELOG.md`: "When Plex removes commercials or changes a recording after it ends, CouchElephant lines its copy up with Plex's file by sound, so where you stopped and Skip ad still point at the right scene. If it cannot line them up, it keeps playing its own copy." Tag, release (check the installers carry `fpcalc`), deploy; check the live house.
- [ ] Commit `Release 1.5.57`.

---

## Release 4: the switch while you watch (1.5.58)

### Task 28: The server side of the live switch

**Files:**
- Modify: `app/routes/tv.py:767` (`position`), `:1669-1776` (epoch on playlist and segment addresses), `:683` (`recording_stream`), `app/plexrec/switch.py` (no idle wait), `app/ondemand.py` (`playlist` carries `e`)
- Test: `tests/test_plexrec_liveswitch.py`

**Interfaces:**
- `POST /api/tv/recordings/{id}/position` takes form `epoch: int = -1` (old clients: the current epoch). A position on an older epoch is stored as `switch.position_in(rec, seconds, client_epoch)`. The reply adds `"switch": {"epoch": int, "position": float, "removed_break": bool, "banner": str}` when the client's epoch is older.
- `switch.position_in(rec, seconds: float, client_epoch: int) -> float` and `switch.pending_for(rec, client_epoch: int, seconds: float) -> dict | None`. `banner` is `"Plex finished recording. You are now watching Plex's saved copy."`, with `" Plex removed the ad break you were in."` added when `removed_break`.
- Playlist addresses carry `?e=<epoch>` from `recording_json` and `/stream`; the master passes `e` to the variant, and segments carry `&e=<epoch>` beside `v` or `c`, so a player never reuses a segment of another source.
- `switch.settle` switches whether or not someone is watching.

- [ ] **Step 1: Write the failing tests:** `test_a_viewer_inside_a_removed_range_lands_after_it`, `test_a_viewer_at_a_kept_position_lands_within_250_ms`, `test_a_paused_player_gets_the_switch_on_its_next_post`, `test_an_old_epoch_post_is_mapped_before_it_is_stored`, `test_the_epoch_is_on_every_playlist_and_segment_address`, `test_an_old_client_without_epoch_gets_no_switch_and_stores_as_today`, `test_the_banner_text_with_and_without_a_removed_break`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_plexrec_liveswitch.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_api.py tests/test_ondemand.py`, every `tests/test_plexrec_*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Plex recordings: tell a playing viewer that the source changed, and where to land`.

### Task 29: The web player switches and shows the banner

**Files:**
- Modify: `app/static/js/player.js:209-237` (`report` sends `epoch`, reads `switch`; reload at `position` with the same captions and audio track; paused: hold the switch until play; a 404 on a playlist or segment of a Plex row asks `/api/tv/recordings/{id}` and reloads at the mapped point), `app/templates/base.html` (banner element `#tvpbanner` at the bottom edge, fades after 6 s), the player CSS
- Test: `tests/ui/test_plex_switch.py`

- [ ] **Step 1: Write the failing Playwright tests** with `PlexDvr`, `teststreams` clock and a canvas read of the clock blocks: `test_switch_while_playing_keeps_the_scene` (play from 30 s, `finish("cut", remove=[(60, 90)])`, the clock after the switch is within 0.25 s of the clock before, the banner shows its exact text then fades, no notice), `test_switch_inside_a_removed_break_lands_after_it_and_says_so`, `test_a_paused_player_resumes_on_the_final_file` (Review Focus 3: pause, switch, run `tidy` so the copy is gone, press play: no error, lands on the mapped clock), `test_untrusted_map_shows_one_notice_and_keeps_playing`, `test_skip_ad_after_the_switch_uses_the_mapped_breaks`.
- [ ] **Step 2: Run** `scripts/test.sh --ui -k plex_switch`. Expected: FAIL.
- [ ] **Step 3: Implement.** Keep `EXT-X-DISCONTINUITY` out unless it is better on every client.
- [ ] **Step 4: Run** it, `scripts/test.sh --ui -k "player or recordings"`. Expected: PASS.
- [ ] **Step 5: Commit** `Web: the player moves to Plex's saved copy at the same scene and says so`.

### Task 30: The Apple players switch and show the banner

**Files:**
- Modify (in `clients/apple`): `Shared/PlayerView.swift` (`report()` at :1011 sends `epoch` and reads `switch`; reload the item at `position` keeping the audio and caption choice; paused: apply on play; a failed item on a Plex row refetches the recording and reloads; a `SwitchBanner` view with accessibility id `switchBanner` at the bottom edge, about 6 s; with launch argument `-UITestClock` an accessibility element `uitestClock` whose value is the clock decoded from the current frame through `AVPlayerItemVideoOutput`), `Shared/Server.swift` (a `tell` that returns the reply body)
- Test: `PlexRecordingsTests.swift`, `PlexRecordingsTVTests.swift`

- [ ] **Step 1: Write the failing UI tests:** `testTheSwitchKeepsTheSceneAndShowsTheBanner` (read `uitestClock`, call `/test/plex/finish?how=cut`, the banner shows with the exact text, the clock after is within 0.25 s), `testAPausedPlayerSwitchesOnResume`, `testResumeAfterLeavingLandsOnTheMappedPoint`, `testDeleteAfterTheSwitch`.
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the iPhone, iPad and Apple TV simulators. Expected: PASS. Look at a screenshot of the banner on each.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Apps: the player moves to Plex's saved copy at the same scene and says so`.

### Task 31: Release 1.5.58

- [ ] Full suite `scripts/test.sh`; all Plex recordings UI tests green on web and the three simulators.
- [ ] Opus review of the Release 4 diff, focus on the epoch addresses, old clients, and Review Focus 3; fix every real finding.
- [ ] Bump to 1.5.58; `CHANGELOG.md`: "When Plex finishes a recording you are watching, the player moves to Plex's saved copy at the same scene, with one short pause and a note at the edge of the screen." Tag, release, deploy; check the live house.
- [ ] TestFlight the Apple apps.
- [ ] Commit `Release 1.5.58`.

---

## Release 5: the real test, docs, and the last release (1.5.59)

### Task 32: The real test on the owner's Plex

**Files:**
- Modify: `docs/specs/2026-11-29-plex-recordings.md` (Testing: real results, dated)

- [ ] **Step 1: Set up** a staging CouchElephant container at 1.5.58 in Mode 1, the real library mounted read-only, never the production container.
- [ ] **Step 2: Run 1, removal off.** The owner books a show with commercials. Play it in CouchElephant from a few minutes in, through the end and the move, on the web, an iPhone and the Apple TV. Check by eye the landing scene, Skip ad, the copy's disk use and that it is gone afterwards, and the position Plex shows.
- [ ] **Step 3: Run 2, removal on.** With the owner's OK he sets "Detect and delete commercials" for one recording, then back off. Same checks, and that a viewer inside a removed break lands after it with the banner saying so.
- [ ] **Step 4: Leave no mess.** The owner deletes the test recordings in Plex; the staging container has no copy or row left; stop and remove it.
- [ ] **Step 5: Write** the results against the pass bar (no stop, no wrong scene, no notice on the good runs, the one expected notice on a bad one, the accuracy table met). A failure goes back to its task as a failing test first.
- [ ] **Step 6: Commit** `Plex recordings spec: results of the real test`.

### Task 33: Docs and wiki

**Files:**
- Modify: `README.md` (feature list), `docs/ARCHITECTURE.md`, `docs/DATA.md` (new columns, `plex_hidden`), `docs/API.md` (`recorded_by`, `locked`, `delete_confirm`, `delete_in_plex_too`, `end_note`, `cut_playlist`, `epoch`, the delete `in_plex` field, the position `epoch` field and `switch` reply), `docs/RECORDING.md`, `docs/PLEX-NOTES.md` (the probe's facts)
- Wiki (`~/gitrepos/ce-wiki-pages`): new `Plex-recordings-in-CouchElephant.md` (what shows, why a copy, disk use, each setting with its default, what each notice means); update `Connect-to-Plex.md`, `Record-your-teams.md`, `Notices-and-alerts.md` (the six notices and the Mode 2 one), `The-apps.md` (the banner), `Troubleshooting.md` (one paragraph: why CouchElephant never streams from Plex), `_Sidebar.md`, `Changelog.md`
- Test: `tests/test_wiki_build.py` (extend), `tests/test_us_spelling.py`

- [ ] **Step 1: Write the failing test** extension: the new page is in the sidebar and builds, and every setting label in `_settings.html`'s Plex recordings block appears on it word for word.
- [ ] **Step 2: Run** `tests/test_wiki_build.py`. Expected: FAIL.
- [ ] **Step 3: Write** the pages and docs.
- [ ] **Step 4: Run** `tests/test_wiki_build.py tests/test_us_spelling.py`. Expected: PASS. Push the wiki, run the Site workflow by hand (`gh workflow run`), and check the live pages.
- [ ] **Step 5: Commit** in both repos: `Docs: Plex recordings in CouchElephant`.

### Task 34: Release 1.5.59

- [ ] Full suite `scripts/test.sh` with slow tests; `tests/test_modes_unchanged.py`, `tests/test_plexrec_guard.py`, `tests/test_us_spelling.py` and `tests/test_no_unlock_check.py` green.
- [ ] Opus review of the whole piece (`git diff v1.5.54..HEAD`), security focus on the read-only rule and every delete path; fix every real finding.
- [ ] Bump to 1.5.59; `CHANGELOG.md` summary of piece 4. Tag, release, deploy; check the live house in its own mode.
- [ ] TestFlight the Apple apps.
- [ ] Mark piece 4 done in `docs/specs/2026-11-27-january-launch.md`; move anything left into `docs/PENDING.md`.
- [ ] Commit `Release 1.5.59`.
