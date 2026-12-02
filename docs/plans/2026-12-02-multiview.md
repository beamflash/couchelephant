# Multiview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On Apple TV and iPad, a viewer watches up to 4 live channels at once (9 once the device test allows), each tile on its own tuner, sound and captions on the focused tile only, one tile full screen and back, and every tuner free within seconds of leaving.

**Architecture:** The server stays generic (MIT, no unlock check, no `multiview` route): `POST /api/tv/live/{vcn}` refuses at once with 409 when no tuner is free, takes an optional `height` that scales the live copy in the encoder, and a second size of one channel reads the first session's capture so it costs no tuner. `GET /api/tv/tuners` names the session and channel on each of our tuners. The apps get a new `MultiviewScreen` (a grid of bare `AVPlayerLayer` tiles, one `TilePlayer` each) owned by `Hub.multiview`, with pure layout and rules in `Shared/MultiviewRules.swift` so they can be unit tested. The tile video cost is measured on the owner's devices before any multiview screen is built.

**Tech Stack:** Python 3 / FastAPI / sqlite, ffmpeg (libx264 and VAAPI `scale_vaapi`), pytest + Playwright; Swift / SwiftUI / AVFoundation, XCUITest in the funtimes VM (skill apple-mac-deploy).

**Spec:** `docs/specs/2026-11-29-multiview.md` (read all of it; owner choices are settled as of commit 6164cd2). Context: `docs/specs/2026-11-27-january-launch.md` (piece 5), `docs/specs/2026-11-27-several-tuners.md`.

## Before you start

- [ ] Check usage: run `usage5h` and `usage7d`. At 92% or more on either, stop and tell the owner.
- [ ] Read the spec in full, then this plan's "Rulings on the spec" below. Read `docs/plans/2026-12-01-plex-recordings.md` for house style.
- [ ] Plex recordings (1.5.55 to 1.5.59) ships first. Line numbers below are as of 6164cd2; that work moves them, so find each place by its name.
- [ ] Work on `main`. No branches, no worktrees unless the owner asks. Other agents push to `main`: `git pull --rebase` before every push.
- [ ] No AI attribution in any commit, tag or release: no Co-Authored-By line, no "Generated with" line.
- [ ] `TV/GuideView.swift` may be under another agent's hands. Before a task that edits it (Task 21 only), `git -C clients/apple pull --rebase` and check `git -C clients/apple status` shows no one else's uncommitted change in it; if it does, ask the owner before touching the file.
- [ ] Task 9 (the measured run) runs before any multiview screen code (Tasks 10 on). Its numbers can change values in Tasks 10, 11 and 16; update those tasks' text in this plan in the same commit as the spec's "Measured" section.

## Rulings on the spec

Gaps and contradictions found while planning. Each is decided here so no task has to guess. The owner can overturn any of them.

1. **One tile is never two tiles in multiview's eyes, but one session can be.** The same channel in two tiles, or a tile on a channel that is recording, shares one server session. The app stops a session only when no other tile holds its id, and never sends `/stop` for a session whose `kind` is `recording` (the server ignores it anyway; the app does not rely on that).
2. **A second size of one channel follows the first session's capture** (the spec's "builder's call"). It is its own `recordings` row (`kind 'live'`, `live_height`, `live_source` = the row that holds the capture) with a `Job` that has no capture and a `Converter` on the holder's `broadcast.ts`. The tuner count does not change. A follower's converter starts at the holder file's current end, not its first byte, so it is live at once.
3. **A holder with followers is kept, not ended.** Stopping (or idling out) a holder that still has followers stops only its own converter and view; its capture runs on for them, hidden from the idle close, and it ends when its last follower ends. `_make_room` (a recording needs the tuner) ends the holder and all its followers together. A viewer who later joins the kept holder at its own size restarts its converter.
4. **`height` rounds up** to the first of 360, 540, 720 at or above the asked value; above 720 means full size (today's command). Outside 240 to 1080, or not a whole number: 400. A channel that is recording ignores `height` and serves the recording's own full-size copy (spec step 2).
5. **The fast refusal is made after the tune is tried, not guessed before it.** `start_live` runs `tick()` as today; when the new row got no job because no tuner was free, the row is removed and `recorder.NoTunerForLive` is raised. `live_start` answers 409 `{"ok": false, "no_tuner": true, "error": "No free tuner for 41.1. Every tuner is in use."}` (the second sentence is `_busy_words(vcn)`). A join never refuses.
6. **The server says why it ended a session.** A live row ended by `_make_room`, the idle close or the 12-hour limit leaves its reason in memory for 10 minutes; a keepalive for it answers 404 with that reason as `error`: `"Ended: a recording of {title} needed this tuner."`, `"Ended: nobody was watching it."`, `"Ended: live TV stops after 12 hours."`. With no reason kept (a restart): today's `"That session has ended."`, which the app shows as "The server ended this channel."
7. **"Sessions listed" is the same route.** Each `ours` line of `GET /api/tv/tuners` gains `session` (the row id as a string), `vcn` and `kind` (`live` or `recording`). Followers hold no tuner and are not listed.
8. **"The server can feed N tiles"** is a setting, `live_copies_max` (0 to 9, 0 = no limit, the default), on the Recording settings tab with the label "Most live channels at once (0 for no limit)". The soak sets the owner's value. `GET /api/tv/tuners` gains `"feeds": N` when it is 1 to 8 (else null), the web tuner list and the app's tuner section say "This server can feed N live channels at once." A new live copy past it (a join is not one) is refused with 409 `{"ok": false, "no_tuner": false, "error": "This server is already making N live channels. Remove a tile first."}`.
9. **Free count per channel** for the pick guide is one answer for all: `GET /api/tv/tuners?channels=1` adds `"free_by_channel": {vcn: n}` from one status read of every box (Task 21). Generic: the web could use it.
10. **Keepalives stay per session** (no batch route): every 15 s per tile, tile `i` of `n` offset by `15 * i / n` seconds. Stops on leave are sent together in a task group, not awaited by the screen, each retried once.
11. **A multiview always has 2 or more tiles.** One tile is ordinary live TV (`PlayerScreen`). "Add to multiview" with nothing open starts that channel as live TV and opens the guide in pick mode at once ("Adding to multiview: pick a second channel"); backing out leaves ordinary live TV. Removing down to 1 hands the last session to `hub.playing` without tuning again.
12. **Where "add" lives at 2 tiles:** a row under the two halves with **Add a channel** (the halves leave space below them). At the cap there is no add cell and the row says **Most this device plays: N**.
13. **The live-TV menu items.** **Add a channel** opens the pick guide; the pick becomes tile 2 and the playing channel tile 1. **Multiview** is the same, except that with a saved layout it first offers **Resume your last multiview (N channels)** and **Start new**. Resume reuses the playing channel's session when it is in the saved list, else stops it first, then starts the saved channels in order and stops at the first refusal.
14. **The way in on Apple TV:** a long press on Select or a held Play/Pause opens the small menu; an Up press (or swipe up) while the player's bar is down shows a row with **Add a channel** and **Multiview** over the picture's top, gone after 5 s or on Menu. If the system player eats the long press on Select (spec's "Left to the builder"), the held Play/Pause and the Up row ship and the plan's test for the Select long press is dropped with a note in the spec. Down is never used.
15. **iPhone:** the code runs, but **Multiview**, **Add to multiview** and the live-TV menu items show only on iPad and Apple TV (`UIDevice.current.userInterfaceIdiom`).
16. **"Leaving the foreground for more than a short time"** is 5 seconds: background for 5 s stops every tile. Coming back finds ordinary Home, not multiview.
17. **The decode measuring screen** compiles under `#if DEBUG || DECODE_TEST`. The owner's devices get it through a separate internal TestFlight build archived with `OTHER_SWIFT_FLAGS=-DDECODE_TEST`; the regular build of the same version never has it.
18. **Cap of 4 until the device test** (owner, 2026-12-01). `MultiviewRules.cap` returns 4 on every model until Task 26 records a passing real-device run; layouts for 5 to 9 are built and tested in the simulator through the DEBUG launch argument `-MultiviewCap 9`.
19. **Layout and rules in their own file.** The spec's file list has `Multiview.swift` and `MultiviewScreen.swift`; the pure parts (frames, caps, sizes, focus and mute order, saved layout) go in `Shared/MultiviewRules.swift`, which the UI test bundles also compile (as `Pinning.swift` is), so they get plain unit tests.
20. **Tiles keep 16:9.** Each cell holds a 16:9 picture centered in it (`resizeAspect`); on a 4:3 iPad the grid is letterboxed. The 4-tile rule (no less screen than Channels and YouTube TV) is checked on the summed picture area.
21. **Video off for hidden tiles past 4** (full screen with more than 4 tiles): the tile's player is paused with its session kept (keepalive says `paused=0`, it is not the person's pause) and on return jumps to the live edge.
22. **Caption size** follows the tile: `AVTextStyleRule` with `kCMTextMarkupAttribute_RelativeFontSize` set from the tile height over the screen height, floored at 100 percent of the system's size on tiles under a third of the screen height so it never goes below the system minimum.
23. **US spelling** in all copy, "color" and "canceled" included, even where the spec spells them the other way.

## Global Constraints

- No emoji and no em dash anywhere (code, comments, copy, commits, docs). US spelling everywhere (`tests/test_us_spelling.py`, from 1.5.54).
- Comments: short and human, the house style of the file you edit.
- Patch bumps only. Plex recordings ends at 1.5.59. Release 1 = 1.5.60, Release 2 = 1.5.61, Release 3 = 1.5.62, Release 4 = 1.5.63, Release 5 = 1.5.64.
- The server stays free and complete: no unlock or purchase check in `app/`, no `multiview` route, no multiview flag. `tests/test_no_unlock_check.py` runs in every release.
- Never steal a recording's tuner: only `_make_room` ends a live session for a recording, and nothing here adds a path that ends a recording for a tile. Never ask a box for a named tuner.
- Spec values: up to 9 tiles; 2 tiles side by side; 3 or 4 tiles 2x2; 5 to 9 tiles 3x3; gap 12 pt Apple TV, 8 pt iPad, no outer margin beyond the safe area (working numbers until Task 9); sizes 2 tiles 720, 3 to 4 tiles 540, 5 to 9 tiles 360; full size after 3 s full screen; grid change animation 0.25 s; no-tuner message 6 s; buffering shown after 2 s, one retry after 15 s; tune poll 45 times at 1.5 s; keepalive 15 s; idle close 60 s (`LIVE_IDLE_SECONDS`); free count back within 5 s of leaving; box tuner free within 3 s of a stop; transport overlay 4 s in full screen.
- Decode test pass bar: under 1 percent dropped frames per tile, no stall over 2 s, no memory warning, no item error, for 5 minutes. Grid N of 2, 4, 6, 9; sizes 1080, 540, 360; sources 1080i/60 and 720p/60.
- Copy, exact: "Adding to multiview: {used} of {total} tuners in use"; "No free tuner for {vcn}. All {total} are in use: {parts}. Remove a tile or wait for the recording to end." (parts joined with ", ": "{n} by multiview", "{n} by a recording of {title}", "{n} by another app (Plex or something else)"); "Stop all {n} channels?" with **Stop** and **Keep watching**; "Remove this tile first, then add."; "Most this device plays: {n}"; "Resume your last multiview ({n} channels)"; "Ended: a recording of {title} needed this tuner."; "The server ended this channel."; tile states "Tuning", "Buffering", "Paused"; tile buttons **Try again**, **Remove**; tile menu **Full screen**, **Swap with...**, **Change channel**, **Closed captions**, **Remove**; guide row marks **On screen**, **Recording, no extra tuner**, **No free tuner**.
- Commits name their paths: `git add <files>` then `git commit <paths> -m "..."`. Never `git add -A` or `git commit -a`.
- Public repo: no host names, LAN addresses or people's names in code, tests or docs.
- Python tests: `.venv/bin/python -m pytest <path> -v`, or `scripts/test.sh --unit -k <name>`. Lint: `.venv/bin/ruff check app tests scripts`. Browser: `scripts/test.sh --ui -k <name>`. Full suite: `scripts/test.sh`. Never run a suite inside the production container.
- Apple code lives in `clients/apple` (private nested repo; commit with `git -C clients/apple`). New Swift files are added to the TV and Phone targets in `CouchElephant.xcodeproj/project.pbxproj`; `MultiviewRules.swift` also to both UI test bundles. Builds and tests run in the funtimes VM only (`ios-run`, skill apple-mac-deploy) against the test server on 8790 (`scripts/apple_test_server.sh`). Apple UI regression tests are XCUITests that drive the UI: the Siri Remote through `XCUIRemote` on Apple TV, taps and gestures on iPad. Web UI tests are Playwright.
- Every finished version goes to TestFlight (standing OK, no ask).
- Measure tile video quality first: Task 9 runs before Task 10. Cap at 4 tiles until the device test (Task 26).

## Review Focus

1. **One session, two holders.** Two tiles on one channel, or a tile on a channel that is recording, then one tile removed or changed: the other keeps playing, and a recording is never stopped. Tested in Task 14 (`testRemovingOneOfTwoTilesOnOneChannelKeepsTheOther`, `testRemovingATileOnARecordingLeavesTheRecording`).
2. **The holder of a smaller copy goes away first.** A full-size tile and a 540 follower on one channel; the full one is removed, idles out, or a recording takes its tuner. Removed or idle: the follower plays on and the tuner stays held until it ends. Taken: both end with the reason, the recording starts. Tested in Task 2 (`test_stopping_the_holder_keeps_the_follower_playing`, `test_make_room_ends_holder_and_followers_never_the_recording`).
3. **Sound during a focus move or removing the focused tile.** At no moment two tiles unmuted, and after the move exactly one. Tested in Task 13 (`testSoundNeverPlaysFromTwoTiles`, probe `twoSounds` stays false across 40 fast moves) and Task 14 (`testRemovingTheFocusedTileMovesSoundToTheNearest`).
4. **Leaving while a tile is still tuning.** The start reply comes back after the stop-all ran: that session must be stopped at once, not left holding a tuner for a minute. Tested in Task 14 (`testLeavingWhileATileIsStillTuningLeavesNoSession`, test server session list empty within 5 s).
5. **Full screen asks for full size and cannot get it** (the server's `live_copies_max`, or the follower's converter fails). The small copy keeps playing full screen, nothing goes black, no error alert. Tested in Task 16 (`testAFullScreenTileThatCannotGetFullSizeKeepsPlayingSmall`).

---

## Release 1: the server, and the measuring screen (1.5.60)

### Task 1: Live TV refuses at once when no tuner is free

**Files:**
- Modify: `app/recorder.py` (`start_live` :1218, new `NoTunerForLive`), `app/routes/tv.py:1626` (`live_start`)
- Create: `tests/test_multiview_server.py`, `tests/ui/test_live_no_tuner.py`

**Interfaces:**
- `recorder.NoTunerForLive(tuner.TunerError)`: raised by `start_live` when the row it made has no job after `tick()` because `tuner.NoTunerFree` was met; the row is deleted first (`_end_live`). Message `f"No free tuner for {vcn}. {_busy_words(vcn)}"`.
- `live_start`: `NoTunerForLive` gives 409 `{"ok": False, "no_tuner": True, "error": str(e)}`. Every other answer is unchanged.

- [ ] **Step 1: Write the failing tests** in `tests/test_multiview_server.py` (fixture `tuner`, lineup set to 6 channels on one fake box with `total = 4`): `test_a_fifth_session_is_refused_at_once` (four live sessions on four channels, the fifth answers 409 in under 2 s with `no_tuner` true and the exact text, `SELECT COUNT(*) FROM recordings WHERE kind = 'live'` is 4, `fake_tuner.STATE.streams` has 4 entries), `test_the_same_channel_joins_with_every_tuner_busy` (same id back, 200), `test_a_recording_channel_joins_with_every_tuner_busy`, `test_an_encrypted_channel_still_answers_400_with_why`, `test_plex_held_tuners_refuse_too` (`plex_holds` fill the box). Playwright `test_live_tv_with_every_tuner_busy_says_so_at_once`: `plex_holds` on all 4, `CE.Player.watch('5.1')`, the page shows "No free tuner for 5.1." within 3 s.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_multiview_server.py -v` and `scripts/test.sh --ui -k live_no_tuner`. Expected: FAIL (the session waits instead).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_recorder.py tests/test_tv_api.py tests/test_tuner_pick.py`, `scripts/test.sh --ui -k player`. Expected: PASS with no existing test edited.
- [ ] **Step 5: Commit** `Live TV: refuse at once, with the reason, when no tuner is free`.

### Task 2: A live session at a smaller size, on the same tuner

**Files:**
- Modify: `app/db.py:676` (MIGRATIONS), `app/recorder.py` (`convert_args` :297, `Converter` :806, `Job` :970, `start_live`, `_start_due` :1356, `_watch_running` :1426, `_make_room` :1408, `_close_idle_live` :1479, `stop_live` :1487, `_end_live` :1495), `app/routes/tv.py` (`live_start` takes `height: str = Form("")`; `recording_json` adds `"height"`)
- Test: `tests/test_multiview_server.py`, `tests/test_recorder.py` (the byte-for-byte command test)

**Interfaces:**
- Migrations on `recordings`: `live_height INTEGER` (NULL = full size), `live_source INTEGER` (the row whose capture this session reads; NULL = its own).
- `recorder.LIVE_HEIGHTS = (360, 540, 720)`. `recorder.live_height(asked: str) -> int | None`: Ruling 4; raises `ValueError` outside 240 to 1080 or for a non-number; `""` is None.
- `convert_args(..., height: int | None = None) -> list[str]`: None gives exactly today's list. Software: `-vf bwdif=mode=send_frame:deint=interlaced,scale=-2:'min(ih,N)'`. VAAPI progressive: `-vf format=nv12,hwupload,scale_vaapi=w=-2:h=N`. VAAPI interlaced: `VAAPI_CAPTIONS_ONCE + ";[v]scale_vaapi=w=-2:h=N[o]"` and `-map [o]`. Quality settings unchanged. If the owner's ffmpeg refuses `w=-2` on `scale_vaapi`, use `w=N*16/9` rounded to even and say so in a comment.
- `Converter(src, out_dir, growing, enc=None, quick=True, height: int | None = None, from_end: bool = False)`: `from_end` starts the sequence scan at the file's size at start, rounded down to 188 bytes.
- `Job(rec, source: "Job | None" = None)`: with a source, no capture; `start_converter` reads `broadcast_path(source.uid)` with `growing = lambda: source.capturing`, `from_end=True`, and the row's `live_height`.
- `start_live(vcn, title=None, channel_title=None, height: int | None = None) -> int`, join order: a `kind 'recording'` row recording on the channel (height ignored); a live row on the channel with the same `live_height` (state `scheduled` or `recording`; joining a kept holder restarts its converter); a live row on the channel with its own capture and another height (new follower row, no tuner); else a new row with its own capture.
- `recorder._kept: set[int]`, Ruling 3. `_end_live(rec, why: str | None = None, force: bool = False)`: a holder with followers and not `force` stops its converter, removes `view/` only, joins `_kept`; a follower ends its own job and folder and row, then ends its source if that is kept with no followers left. `_make_room` calls `_end_live(holder, why, force=True)` which ends its followers first. `_close_idle_live` skips `_kept`.
- `recording_json` adds `"height": rec["live_height"]`.

- [ ] **Step 1: Write the failing tests:** `test_absent_height_is_todays_command_byte_for_byte` (software and VAAPI, interlaced and not, against lists saved in the test), `test_height_rounds_up_to_a_step` (300 to 360, 360 to 360, 361 to 540, 700 to 720, 721 to None, 1080 to None), `test_height_out_of_range_is_400` (239, 1081, "x"), `test_height_makes_a_smaller_copy` (`@pytest.mark.slow`, `FAKE_TUNER_VIDEO=1` at 1280x720, software encoder, ffprobe of the first segment: 360 high at `height=360`), `test_vaapi_scales_on_the_chip` (`skipif` no `/dev/dri/renderD128`), `test_one_channel_at_two_sizes_is_one_tuner` (two rows, one `fake_tuner.STATE.streams` entry, `tuner.free()` down by 1, follower `live_source` set), `test_a_follower_starts_at_the_live_end` (holder running 20 s; the follower's first playlist lists at most 3 segments), `test_stopping_the_holder_keeps_the_follower_playing` (Review Focus 2: stop the holder, the follower's playlist keeps growing for 10 s, the holder's row is not in `/api/tv/tuners`' free count; stop the follower, the box shows the tuner free within 3 s, both rows and folders gone), `test_a_recording_channel_is_joined_at_full_size`, `test_make_room_ends_holder_and_followers_never_the_recording` (Review Focus 2), `test_an_idle_follower_ends_and_takes_a_kept_holder_with_it`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_multiview_server.py -v -k "height or follower or holder or byte"`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests with slow ones, `tests/test_recorder.py tests/test_recorder_boxes.py tests/test_ondemand.py tests/test_tv_api.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Live TV: an optional smaller copy, and a second size of a channel on the same tuner`.

### Task 3: Who holds each tuner, why a session ended, and a fast free

**Files:**
- Modify: `app/tuner.py:259` (`box_tuners`), `app/recorder.py` (`describe_session`, `_ended_why`, `_end_live` callers, `stop_live`, `Job.stop_capture`), `app/routes/tv.py:1654` (`live_keepalive`)
- Test: `tests/test_multiview_server.py`, `tests/test_tuner_routes.py`

**Interfaces:**
- `tuner.describe_session` hook beside `describe_hold`: `recorder.describe_session(job_id: int) -> dict | None` gives `{"session": str(id), "vcn": str, "kind": "live" | "recording"}`. Each `ours` line of `box_tuners` merges it in. Followers are never on a line.
- `recorder._ended_why: dict[int, tuple[str, int]]` (row id to reason and time, kept 10 minutes). Reasons and words: Ruling 6. `_make_room` passes the due recording's title.
- `live_keepalive`: 404 `{"ok": False, "error": reason}` when one is kept, else today's text.
- `stop_live` must leave the box's tuner free within 3 s: the capture's stream is closed before any join wait. If `Job.stop_capture`'s `join(timeout=20)` holds the reply, close the connection first and join after the reply (on a thread), keeping today's order for recordings.

- [ ] **Step 1: Write the failing tests:** `test_ours_lines_name_session_channel_and_kind` (a live and a recording on one box), `test_followers_hold_no_line`, `test_four_sessions_then_all_stopped_free_is_back_within_5_s` (from `/api/tv/tuners` `free`), `test_stop_frees_the_box_tuner_within_3_s` (the fake box's `/status.json`), `test_nine_sessions_at_360_leave_nothing` (`@pytest.mark.slow`, a fake box with `total = 9` and 9 channels: after stopping all, `recorder._jobs` is empty, every converter's `proc.poll()` is not None, no `rec_dir` left), `test_a_recording_due_with_four_tiles_open_ends_one_live_session` (the recording starts, exactly one live row gone, its keepalive answers 404 with "Ended: a recording of {title} needed this tuner."), `test_idle_and_12_hour_reasons`, `test_no_reason_after_10_minutes_is_the_old_text`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_multiview_server.py tests/test_tuner_routes.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `tests/test_recorder.py tests/test_tuner_routes.py tests/test_reportbuild.py`, `scripts/test.sh --ui -k tuner_boxes`. Expected: PASS.
- [ ] **Step 5: Commit** `Tuners: name the session on each of ours, say why a session ended, and free a tuner at once`.

### Task 4: How many live channels the server can feed, and the LAN test streams

**Files:**
- Create: `scripts/teststream_server.py`, `scripts/live_soak.py`
- Modify: `app/db.py` (DEFAULTS `live_copies_max = "0"`), `app/recorder.py` (`start_live` counts own-converter live rows), `app/routes/tv.py` (`live_start` 409), `app/routes/settings.py` (`NUMBERS` `live_copies_max: (0, 9)`, `_tuners_out` adds `feeds`), `app/templates/_settings.html` (the number field on the Recording tab), `app/static/js/app.js:944` (the feeds line under the tuner list)
- Test: `tests/test_multiview_server.py`, `tests/ui/test_tuner_boxes.py`

**Interfaces:**
- `recorder.LiveLimit(tuner.TunerError)`, Ruling 8 words; 409 with `no_tuner: false`. A join or a recording never counts against it.
- `scripts/teststream_server.py --port 8799 [--seconds 60]`: makes (once, into a cache folder) a 1080i/60 MPEG-2 and a 720p/60 MPEG-2 program with `tests/teststreams.py` (`program(..., clock=True)`), serves `/playlist.m3u` with 9 channels (`900.1` to `900.9`, odd ones 1080i, even ones 720p) and each stream as an endless `ffmpeg -re -stream_loop -1 -c copy -f mpegts` pipe. Never a real channel.
- `scripts/live_soak.py --server URL --key-env NAME --channels 900.1,... --height 360 --most 9 --minutes 5`: starts 1, 2, ... up to `--most` sessions on distinct channels, and for each count records per session the segments made per wall second over the last 4 minutes and the host's load (`/proc/loadavg`, and `intel_gpu_top -J` when present). A count passes when every session makes segments at 0.98 of real time or better. Prints the largest passing count and writes JSON lines.

- [ ] **Step 1: Write the failing tests:** `test_the_limit_refuses_a_new_copy_with_its_words`, `test_a_join_is_not_counted`, `test_feeds_is_said_only_from_1_to_8`, `test_live_copies_max_bounds`, `test_teststream_playlist_has_9_channels_that_play` (`@pytest.mark.slow`: the server up on a free port, the M3U parses, ffprobe of `900.1` is 1080 interlaced and `900.2` is 720 progressive). Playwright `test_the_feeds_line_shows_under_the_tuners` (setting 4: "This server can feed 4 live channels at once."; setting 0: no line).
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests and `tests/test_tuner_m3u.py tests/test_capture_m3u.py`, `scripts/test.sh --ui -k "tuner_boxes or settings"`. Expected: PASS.
- [ ] **Step 5: Commit** `Live TV: a limit on live copies the server makes, LAN test streams, and a soak script`.

### Task 5: The Apple test server for multiview

**Files:**
- Modify: `scripts/apple_test_server.py` (routes below), `scripts/apple_test_server.sh` (`-e FAKE_TUNER_VIDEO=1` so every live stream is an endless picture), `clients/apple/UITests/Shared/TestServer.swift` (helpers below)
- Test: run the routes against the container

**Interfaces:**
- `POST /test/multiview/reset`: the main fake box at `total = 4` with the demo lineup, `plex_holds` cleared, the garage box removed, every live session ended, `live_copies_max = 0`. `GET /test/live`: `{"sessions": [{"id", "vcn", "height", "source", "kind"}], "free": int, "total": int}`. `POST /test/hold?vcn=`: another app holds a tuner. `POST /test/record_now?vcn=&title=`: books a recording from now for 30 minutes and runs `recorder.tick()`. `POST /test/end?id=&why=`: ends a live session with that reason (Task 3's store). `POST /test/feeds?n=`: sets `live_copies_max`.
- `TestServer.resetMultiview()`, `TestServer.liveSessions() -> [[String: Any]]`, `TestServer.freeTuners() -> Int`, `TestServer.hold(_ vcn: String)`, `TestServer.recordNow(_ vcn: String, title: String)`, `TestServer.endSession(_ id: String, why: String)`, `TestServer.setFeeds(_ n: Int)`, and `TestServer.waitForNoSessions(within: TimeInterval = 5) -> Bool`.

- [ ] **Step 1: Start** the test server (`scripts/apple_test_server.sh`) and check each route with `curl`: reset, three `POST /api/tv/live/{vcn}` calls, `GET /test/live` lists 3 and `free` is 1, `hold` makes it 0, `end` removes one and its keepalive answers 404 with the reason.
- [ ] **Step 2: Run** an existing TV suite (`TVTests`) and the Phone suite on the iPad simulator in the VM, to see nothing changed. Expected: PASS.
- [ ] **Step 3: Commit** main repo `Apple test server: sessions, holds, recordings now and ended sessions for the multiview tests`; `git -C clients/apple`: `UI tests: test server helpers for multiview`.

### Task 6: The player's shared pieces, pulled out

**Files:**
- Create: `clients/apple/Shared/LiveSession.swift`
- Modify: `clients/apple/Shared/PlayerView.swift` (`makeItem` :139 calls `StreamItem.make`; `report` :1011 keepalive through `LiveSession`), `clients/apple/Shared/Hub.swift` (`watch` uses `LiveSession.start` and `LiveSession.stop`)

**Interfaces:**
- `enum StreamItem { static func make(_ address: String, recording: Recording) -> (item: AVPlayerItem, viaProxy: Bool) }`: today's `makeItem` body (pinning, loopback proxy, header fields, metadata), unchanged.
- `enum LiveSession`: `static func start(_ number: String, height: Int? = nil) async throws -> Recording` (`POST /api/tv/live/{vcn}`, form `height` only when set; a 409 throws `LiveRefusal(message: String, noTuner: Bool)`); `static func stop(_ id: String) async` (`/api/tv/live/{id}/stop`); `static func keepalive(_ id: String, paused: Bool) async -> KeepaliveAnswer` with `enum KeepaliveAnswer { case ok, ended(String), unknown }` (404 is `ended` with the server's `error`, other failures `unknown`); `static func playable(_ id: String) async throws -> Recording?` (one `GET /api/tv/recordings/{id}`, the recording when `playable && seconds > 0`, else nil).
- No behavior change for the single player.

- [ ] **Step 1: Run** the regression set first, to have it green before the move: TV `testLiveTVPlaysThroughTheProxy`, `testWatchingAChannelBeingRecordedPlaysIt`, `testPlayPauseOnTheRemotePausesLiveTV`, `GuideCursorTests`; Phone `PhoneTests` on the iPad simulator. Expected: PASS.
- [ ] **Step 2: Move** the code.
- [ ] **Step 3: Run** the same set again, plus the whole TV and Phone suites. Expected: PASS with no test edited.
- [ ] **Step 4: Commit** with `git -C clients/apple`: `Player: the stream item and the live session calls in one place`.

### Task 7: The decode measuring screen

**Files:**
- Create: `clients/apple/Shared/Multiview.swift` (only `TileVideoView` for now), `clients/apple/Shared/DecodeTest.swift`, `clients/apple/UITests/TV/DecodeTestTests.swift`, `clients/apple/UITests/Phone/DecodeTestTests.swift`
- Modify: `clients/apple/Shared/SettingsView.swift` (a "Decode test" row under `#if DEBUG || DECODE_TEST`), the TestFlight wrapper's archive line if it cannot pass `OTHER_SWIFT_FLAGS` (skill apple-mac-deploy)

**Interfaces:**
- `TileVideoView: UIViewRepresentable` around a `UIView` whose layer is an `AVPlayerLayer` (`videoGravity = .resizeAspect`, no controls, no focus of its own). Used again by Task 11.
- `struct DecodeTestPlan { count: Int; height: Int?; channel: String; seconds: Int = 300 }`. `struct DecodeTileResult { dropped: Int; frames: Int; longestStall: Double; stallsOver2s: Int; firstFrame: Double; failed: String? }`. `struct DecodeRunResult { plan; tiles: [DecodeTileResult]; memoryPeakMB: Int; memoryWarnings: Int; ended: Bool; var pass: Bool }` (Global Constraints pass bar; `frames` = `durationWatched` times the video track's `nominalFrameRate`, 60 when unknown).
- `DecodeTestView`: pickers for count (2, 4, 6, 9), size (Full, 540, 360) and channel (the server's lineup), a Run button, and a results table with the device's model identifier, OS version and one line per run. Each tile starts `LiveSession.start(channel, height:)` (one channel: every tile joins one session); dropped frames from `AVPlayerItemAccessLog` events; stalls from `timeControlStatus` waiting time; memory from `task_info` `phys_footprint`. Every result line also goes to `AppLog` so an issue report carries it. The run stops its session at the end and on leaving.
- Launch argument `-DecodeTestSeconds N` shortens a run for tests.

- [ ] **Step 1: Write the failing UI tests:** `testTheDecodeTestRunsTwoTilesAndReports` (TV, with the remote, and iPad with taps: open Settings, Decode test, count 2, size 360, Run with `-DecodeTestSeconds 20`; a result line shows "2 tiles, 360" and "pass" or "fail"; `TestServer.waitForNoSessions()` is true after it ends).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators. Expected: PASS. Look at a screenshot of the results table on each.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Apps: a decode test screen for measuring tiles (debug and measuring builds only)`.

### Task 8: Release 1.5.60

- [ ] Full suite `scripts/test.sh` with slow tests; `tests/test_no_unlock_check.py`, `tests/test_us_spelling.py`, `tests/test_multiview_server.py` green.
- [ ] Opus review of `git diff v1.5.59..HEAD`, focus on Review Focus 2, the follower's lifetime, and that `height` absent is exactly today; fix every real finding.
- [ ] Bump `app/version.py` to 1.5.60; `CHANGELOG.md`: "Live TV says at once when no tuner is free, instead of trying for a minute. Live TV can ask for a smaller picture, and a second size of a channel uses no extra tuner. Settings names what holds each tuner, and can limit how many live channels the server makes at once."
- [ ] Tag and release per `docs/RELEASING.md` (`git pull --rebase`, `git tag v1.5.60 && git push origin main v1.5.60`), deploy with `deploy.sh`, check the live house: live TV plays on the web and the Apple TV, Settings lists the tuners.
- [ ] TestFlight the Apple apps. Then upload the measuring build (same version, next build number, `OTHER_SWIFT_FLAGS=-DDECODE_TEST`) to the internal group only.
- [ ] Commit `Release 1.5.60`.

---

## Release 2: measure, then tiles (1.5.61)

### Task 9: The measured run on the owner's devices

**Files:**
- Modify: `docs/specs/2026-11-29-multiview.md` (new section "Measured, <date>"), this plan (constants in Tasks 10, 11 and 16 if they change)

- [ ] **Step 1: Set up** a staging CouchElephant container at 1.5.60 on the owner's server hardware (never the production container), with `scripts/teststream_server.py` on the LAN as its only playlist box. The measuring build goes on the owner's Apple TV and iPad, paired to the staging server; pair them back to the house server after.
- [ ] **Step 2: Run the soak** (`scripts/live_soak.py`) at 360, 540 and full size, VAAPI. Record the largest passing count for each.
- [ ] **Step 3: Run the decode grid** on each device: N of 2, 4, 6, 9, sizes full, 540, 360, sources 1080i (`900.1`) and 720p (`900.2`), 5 minutes each. Record model identifier, OS version, every result line (from the screen or an issue report).
- [ ] **Step 4: Measure the layouts.** While the owner has YouTube TV, he takes a screenshot (or a straight-on photo when a screenshot cannot be had) of its 2-tile and 4-tile multiview on his Apple TV and iPad. Take Channels' numbers from its published screenshots. For each: outer margin, gap and tile size as fractions of the screen, and the summed picture area of 4 tiles.
- [ ] **Step 5: Decide and write it down** in the spec's "Measured" section: gap and margin constants (never less 4-tile area than either app), the size per tile count (keep 720/540/360 unless the grid says otherwise; if 360 passes no more tiles than full size, the app stops sending `height`, the server keeps it), the proposed cap per device (applied only in Task 26), and `live_copies_max` for the owner's server. Report to the owner in plain words.
- [ ] **Step 6: Commit** `Multiview spec: measured tile cost on the owner's devices and server`.

### Task 10: Layout and rules

**Files:**
- Create: `clients/apple/Shared/MultiviewRules.swift`, `clients/apple/UITests/Shared/MultiviewRulesUnitTests.swift` (in both UI test bundles)

**Interfaces:**
- `enum MultiviewRules`:
  - `static func columns(_ tiles: Int) -> Int` (1: 1, 2: 2, 3 to 4: 2, 5 to 9: 3), `static func cells(_ tiles: Int) -> Int` (1, 2, 4, 4, then 9).
  - `static func frames(tiles: Int, in area: CGRect, gap: CGFloat, margin: CGFloat) -> [CGRect]`: one rect per cell, row by row, each the largest 16:9 rect centered in its cell (Ruling 20); 2 tiles are two 16:9 halves side by side, centered vertically.
  - `static func addCell(tiles: Int, cap: Int) -> Int?`: the first empty cell's index; nil at 2 tiles, at the cap, and at 9 (Ruling 12).
  - `static func height(tiles: Int) -> Int?`: 1: nil, 2: 720, 3 to 4: 540, 5 to 9: 360 (Task 9 may change these).
  - `static func cap(model: String) -> Int`: 4 for every model until Task 26 (Ruling 18); DEBUG reads `-MultiviewCap`.
  - `static let gapTV: CGFloat = 12`, `static let gapPad: CGFloat = 8`, `static let margin: CGFloat = 0` (each with a comment naming its source; Task 9 replaces them).
  - `static func muteSteps(from old: Int?, to new: Int) -> [(tile: Int, muted: Bool)]`: mute the old first, then unmute the new.
  - `static func nearest(removing index: Int, count: Int) -> Int?`: the tile that takes focus.
  - `static func sessionsToStop(removing index: Int, sessions: [String?], kinds: [String?]) -> [String]`: none when another tile holds the id or the kind is `recording` (Ruling 1).
  - `static func keepaliveOffset(index: Int, count: Int) -> TimeInterval` (Ruling 10).
  - `struct SavedLayout: Codable, Equatable { channels: [String]; focus: Int }` with `static let key = "multiviewLast"`, `load() -> SavedLayout?`, `save()`.

- [ ] **Step 1: Write the failing unit tests:** `testTwoTilesAreTwoHalvesSideBySide`, `testThreeAndFourTilesAreA2x2`, `testFourTilesUseNoLessScreenThanChannelsOrYouTubeTV` (the summed area against the Task 9 fractions), `testFiveToNineAreA3x3`, `testTheAddCellIsTheFirstEmptyCellAndNeverAt2OrTheCapOr9`, `testSizesPerCount`, `testTheCapIs4OnEveryModelUntilTheDeviceTest`, `testASplitViewHalfWidthStillFits` (507 by 768 area), `testMuteComesBeforeUnmute`, `testNearestAfterRemoving`, `testASharedOrRecordingSessionIsNotStopped`, `testKeepalivesAreStaggered`, `testSavedLayoutRoundTrips`.
- [ ] **Step 2: Run** the unit tests in the VM. Expected: FAIL (no file).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: layout and rules, with unit tests`.

### Task 11: Tiles, the model and the grid

**Files:**
- Modify: `clients/apple/Shared/Multiview.swift` (`TilePlayer`, `MultiviewModel`, `TileView`), `clients/apple/Shared/Hub.swift` (`multiview`), `clients/apple/TV/RootView.swift:118` and `clients/apple/Phone/RootView.swift:119` (present `MultiviewScreen` over `hub.multiview`), `clients/apple/Shared/CouchElephantApp.swift` (DEBUG `-MultiviewChannels`)
- Create: `clients/apple/Shared/MultiviewScreen.swift`, `clients/apple/UITests/TV/MultiviewTVTests.swift`, `clients/apple/UITests/Phone/MultiviewTests.swift`

**Interfaces:**
- `enum TileState: Equatable { case tuning, playing, buffering, paused, failed(String) }`.
- `@MainActor final class TilePlayer: ObservableObject, Identifiable`: `let id = UUID()`, `let number: String`, `let name: String`, `@Published var state: TileState`, `@Published private(set) var session: Recording?`, `let player: AVPlayer` (`isMuted = true` at start), `init(number:name:)`, `init(session: Recording)` (an existing session, no tune), `func start(height: Int?) async` (`LiveSession.start`, then up to 45 `LiveSession.playable` polls 1.5 s apart, then `StreamItem.make`; a `LiveRefusal` becomes `.failed(message)`), `func setSound(_ on: Bool)`, `func beginKeepalive(offset: TimeInterval)` (every 15 s; `.ended(why)` becomes `.failed(why)`, with "The server ended this channel." for the old text), `func end()` (timers off, item released; the model decides about `/stop`).
- `@MainActor final class MultiviewModel: ObservableObject`: `@Published private(set) var tiles: [TilePlayer]`, `@Published var focus: UUID?`, `@Published var fullScreen: UUID?`, `let cap: Int`, `var twoSounds = false` (set if a check ever sees two unmuted), `init(first: TilePlayer, cap: Int)`, `func add(_ number: String, _ name: String) async`, `func setFocus(_ id: UUID)` (applies `MultiviewRules.muteSteps`), `func heightNow() -> Int?` (`MultiviewRules.height(tiles:)`), `var canAdd: Bool`.
- `Hub`: `@Published var multiview: MultiviewModel?`; `func openMultiview(with first: TilePlayer)` sets `playing = nil` without stopping the first tile's session.
- `MultiviewScreen`: black background, `TileView`s at `MultiviewRules.frames`, an **Add a channel** cell at `addCell`, the row of Ruling 12 at 2 tiles, layout changes animated 0.25 s without replacing any `AVPlayerLayer`. Each tile has accessibility id `tile-<index>`, label `"<number> <name>"` and value its state word; the add cell `addTile`; the bottom row `addRow`.
- DEBUG `MultiviewProbe` (id `multiviewProbe`): label `"tiles <n> focus <i> full <j or none> cap <c>"`, value one entry per tile `"<i>:<number>:<state>:<sound|mute>:<session>"` joined by spaces, plus `"twoSounds"` when set.
- DEBUG launch argument `-MultiviewChannels 5.1,9.1,41.1` opens multiview on those channels at launch, for tests.

- [ ] **Step 1: Write the failing UI tests** (each test starts with `TestServer.resetMultiview()`): `testTwoTilesSplitSideBySide` (two tiles, same y, equal size, frames match `MultiviewRules.frames` for the screen), `testThreeTilesAreA2x2WithAnAddCell`, `testFourTilesAreA2x2AndTheAddCellIsGone` (`addRow` says "Most this device plays: 4"), `testEveryTileGetsItsOwnTuner` (`TestServer.liveSessions()` has 3 rows, `freeTuners()` is 1), `testTheSameChannelTwiceIsOneSession`, `testATileOnARecordingChannelJoinsTheRecording` (`recordNow`, then that channel: the probe's session is the recording's id), `testOnlyTheFirstTileHasSoundAtStart`, `testSmallTilesAskForTheirSize` (4 tiles: each session's `height` is 540), `testTheCapIs4` (`-MultiviewChannels` with 5 channels opens 4), `testFiveToNineAreA3x3InTheSimulator` (`-MultiviewCap 9`, 5 then 9 channels). TV and iPad versions; iPad in portrait and landscape.
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators, plus the existing TV and Phone suites. Expected: PASS. Look at a screenshot of 2, 3, 4 and 9 tiles on each.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: tiles, each on its own session, in the grid for 2 to 9`.

### Task 12: Adding from the guide: pick mode and the tuner banner

**Files:**
- Modify: `clients/apple/Shared/Hub.swift` (`picking`, `watch` routes a pick, `ChannelMenu` gets **Add to multiview**), `clients/apple/Shared/MultiviewScreen.swift` (`MultiviewPicker`), `clients/apple/Shared/PlayerView.swift` (the pick guide over ordinary live TV, Ruling 11), `clients/apple/Shared/TunerBoxes.swift` (`TunerUse` read)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- `enum MultiviewPick: Equatable { case second, add, change(UUID) }`. `Hub`: `@Published var picking: MultiviewPick?`; `func addToMultiview(_ number: String, _ name: String)` (Ruling 11: with multiview open, `multiview.add`; with live TV playing, that channel as tile 2; with nothing, watch it and set `picking = .second`); `watch(_:_:)` first checks `picking` and hands the choice to the pick (a picked channel never retunes the single player).
- `MultiviewPicker`: the guide grid in overlay mode (`GuideGrid(guide:overlay: true)`, unchanged) under a banner, accessibility id `pickBanner`, text "Adding to multiview: {used} of {total} tuners in use", read when it opens and every 10 s from `GET /api/tv/tuners` (`used = total - free`); Menu or **Close** ends the pick.
- `struct TunerUse: Decodable { free: Int; total: Int; feeds: Int?; lines: [Line] }` with `Line { state: String; label: String; session: String?; vcn: String?; kind: String? }`, `static func load() async throws -> TunerUse` (reads the existing `TunerBoxes` answer and flattens the boxes' tuners).
- **Add to multiview** shows on Apple TV and iPad only (Ruling 15) and only for a watchable channel.

- [ ] **Step 1: Write the failing UI tests:** `testAddToMultiviewFromTheGuideStartsLiveTVAndAsksForASecond` (Guide tab, long press a channel, **Add to multiview**: the player plays it and `pickBanner` reads "Adding to multiview: 1 of 4 tuners in use"; choose another: two tiles), `testBackingOutOfTheFirstPickLeavesLiveTV`, `testTheAddCellOpensThePickAndAddsATile`, `testTheAddRowAtTwoTilesAddsATile`, `testTheBannerCountsTunersInUse` (`hold` one first: "2 of 4" with one tile), `testAddToMultiviewIsNotOnIPhone` (Phone suite on the iPhone simulator: the menu has no such item). TV and iPad versions.
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV, iPad and iPhone simulators, plus `GuideCursorTests` and the guide-over-live-TV tests. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: add from the guide, with how many tuners are in use`.

### Task 13: Focus and sound

**Files:**
- Modify: `clients/apple/Shared/MultiviewScreen.swift` (focus ring and label, TV focus engine, iPad tap), `clients/apple/Shared/Multiview.swift` (`setFocus` check for `twoSounds`)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- Apple TV: each `TileView` is focusable (`.focusable()` with `@FocusState` bound to `MultiviewModel.focus`); the empty add cell is focusable only after every tile in reading order (`.focusSection()` around the tiles); focus changes call `setFocus`. Focused tile: a 6 pt ring in `Theme.accent` and the name label at full opacity; others at 0.6.
- iPad: one tap on a tile calls `setFocus`. Hardware keyboard arrows move focus by grid position.
- `setFocus` runs `muteSteps` on the main actor in one pass, then checks that exactly one tile is unmuted; any other count sets `twoSounds` (DEBUG probe) and logs.

- [ ] **Step 1: Write the failing UI tests:** `testFocusMovesWithTheRemoteAndTheSoundFollows` (4 tiles, right, down, left: the probe's `sound` moves to each), `testSoundNeverPlaysFromTwoTiles` (Review Focus 3: 40 moves as fast as the remote sends them; `twoSounds` never appears, exactly one `sound` after), `testTheAddCellIsNotFocusedBeforeTheTiles` (3 tiles: focus starts on tile 0), `testATapOnATileMovesTheSound` (iPad), `testArrowKeysMoveFocus` (iPad with `XCUIElement.typeKey` arrows).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators. Expected: PASS. Look at a screenshot of the focus ring on each.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: focus moves the sound, one tile at a time`.

### Task 14: Remove and leave

**Files:**
- Modify: `clients/apple/Shared/Multiview.swift` (`remove`, `stopAll`, late-start guard), `clients/apple/Shared/MultiviewScreen.swift` (tile menu with **Remove**, Menu confirm, iPad close button and two-finger swipe down), `clients/apple/Shared/Hub.swift` (`closeMultiview`, hand the last tile to `playing`)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- `MultiviewModel.remove(_ id: UUID)`: `MultiviewRules.sessionsToStop`, `LiveSession.stop` for each, focus to `nearest`, re-lay. Down to 1: `Hub` gets `playing = Playback(recording: last.session, start: .live)` and `multiview = nil`, no new tune.
- `MultiviewModel.stopAll()`: every tile's `end()`, then every distinct live session id stopped in one task group, each retried once on failure, not awaited by the screen. Sets `leaving = true`: a `start` that finishes after it stops its new session at once (Review Focus 4).
- Long press (TV) or long press (iPad) opens the tile menu; this task ships it with **Remove** only (Task 17 adds the rest).
- Menu on the grid: with 2 or more tiles the confirm "Stop all {n} channels?" with **Stop** and **Keep watching**. iPad: a close button top left (id `multiviewClose`) and a two-finger swipe down do the same.
- The saved layout (`MultiviewRules.SavedLayout`) is written on every add, remove, swap and focus change.

- [ ] **Step 1: Write the failing UI tests:** `testRemoveStopsThatSessionOnly`, `testRemovingOneOfTwoTilesOnOneChannelKeepsTheOther` (Review Focus 1), `testRemovingATileOnARecordingLeavesTheRecording` (Review Focus 1: the recording's row is still `recording` on the server), `testRemovingTheFocusedTileMovesSoundToTheNearest` (Review Focus 3), `testRemovingDownToOneIsOrdinaryLiveTVOnTheSameSession` (the player's probe shows the tile's session id), `testMenuAsksThenStopsEverySession` (**Keep watching** keeps them; **Stop**: `TestServer.waitForNoSessions(within: 5)` and `freeTuners()` back to 4), `testLeavingWhileATileIsStillTuningLeavesNoSession` (Review Focus 4: add a tile and leave at once), `testTheCloseButtonAndTwoFingerSwipeLeave` (iPad).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators, plus the existing TV and Phone suites. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: remove a tile, and leaving frees every tuner at once`.

### Task 15: Release 1.5.61

- [ ] Full suite `scripts/test.sh`; every XCUITest suite on the Apple TV, iPad and iPhone simulators.
- [ ] Opus review of the apps' diff since 1.5.60, focus on Review Focus 1, 3 and 4 and that the single player behaves as before; fix every real finding.
- [ ] Bump to 1.5.61; `CHANGELOG.md`: "Multiview on Apple TV and iPad: in the guide, press and hold a channel and choose Add to multiview to watch up to 4 channels at once, each on its own tuner. The focused channel has the sound."
- [ ] Tag, release, deploy; check the live house.
- [ ] TestFlight the Apple apps.
- [ ] Commit `Release 1.5.61`.

---

## Release 3: full screen, the tile menu, captions and pause (1.5.62)

### Task 16: Full screen and back

**Files:**
- Modify: `clients/apple/Shared/Multiview.swift` (`TilePlayer.upgrade`, `videoOff`), `clients/apple/Shared/MultiviewScreen.swift` (full-screen state, overlay, Down for the guide)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- `MultiviewModel.setFullScreen(_ id: UUID?)`: the tile's `TileView` grows to the whole screen in 0.25 s with the same `AVPlayerLayer`; the others keep playing muted underneath; past 4 tiles the hidden ones get `videoOff(true)` (Ruling 21), and `videoOff(false)` on return.
- `TilePlayer.upgrade(after: TimeInterval = 3) async`: after 3 s still full screen, `LiveSession.start(number, height: nil)` (a follower on the same tuner); when the new item is `readyToPlay` and its time is advancing, the tile shows the new player and the old session stops (only if no other tile holds it). A refusal or a failed new item leaves the small one playing, with no alert (Review Focus 5). Back to the grid: the reverse, at the grid's size, 3 s later.
- Full screen shows a header with the channel number and name for 4 s; on Apple TV a Down press (and on iPad a swipe up or down) opens `MultiviewPicker` with `.change(id)`.
- Apple TV: Select on a focused tile goes full screen; Menu goes back with focus on that tile. iPad: a second tap or a double tap, a pinch out, or Return; back with a pinch in, Escape, or the close button.

- [ ] **Step 1: Write the failing UI tests:** `testSelectGoesFullScreenAndMenuComesBack` (the tile's frame fills the screen, the probe's `full` is it, the other sessions still on the server; back, focus on it), `testFullScreenGetsFullSizeAfter3Seconds` (after 5 s the tile's session has `height` null and `freeTuners()` did not change), `testAQuickPeekDoesNotRestart` (back within 2 s: same session), `testAFullScreenTileThatCannotGetFullSizeKeepsPlayingSmall` (Review Focus 5: `TestServer.setFeeds(4)` with 4 tiles; full screen 5 s: same session, state playing, no alert), `testDownInFullScreenOpensTheGuideToChangeTheTile`, `testDoubleTapPinchAndEscape` (iPad), `testHiddenTilesPastFourPauseAndCatchUp` (`-MultiviewCap 9`, 6 tiles).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: one tile full screen and back, at full size after 3 seconds`.

### Task 17: The tile menu: swap and change channel

**Files:**
- Modify: `clients/apple/Shared/Multiview.swift` (`swap`, `change`), `clients/apple/Shared/MultiviewScreen.swift` (the full menu, swap pick, iPad drag)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- Tile menu: **Full screen**, **Swap with...**, **Change channel**, **Closed captions** (focused tile only; Task 18 wires it), **Remove**.
- `MultiviewModel.swap(_ a: UUID, _ b: UUID)`: positions only; no player or session changes. **Swap with...** puts the grid in a pick state (id `swapPick`) where Select or a tap on another tile completes it and Menu cancels.
- `MultiviewModel.change(_ id: UUID, to number: String, _ name: String) async`: starts the new session first at the tile's size; when it plays, the tile shows it and the old session stops (Rule 1). A refusal leaves the old tile playing and tells "Remove this tile first, then add." when `noTuner` is true, else the server's words.
- iPad: dragging a tile onto another swaps them (`onDrag`/`onDrop` with the tile id).

- [ ] **Step 1: Write the failing UI tests:** `testSwapMovesTilesWithoutReloading` (both sessions and the probe's per-tile `at` keep counting), `testChangeChannelStartsTheNewBeforeStoppingTheOld` (`liveSessions()` sampled every 0.5 s never shows the tile without a session), `testChangeWithNoFreeTunerSaysRemoveFirst` (4 tiles, so every tuner is busy; change tile 0 to a channel no tile shows: the old tile still plays and "Remove this tile first, then add." shows), `testDragSwaps` (iPad).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: the tile menu, swap and change channel`.

### Task 18: Captions and pause on the focused tile

**Files:**
- Modify: `clients/apple/Shared/Multiview.swift` (`TilePlayer.captions(_:)`, `pause(_:)`), `clients/apple/Shared/MultiviewScreen.swift` (Play/Pause, pause mark, menu item)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- `TilePlayer.captions(_ on: Bool) async`: selects or clears the legible option of the item's `AVMediaSelectionGroup` (as `PlayerController.applyCaptions` does), and sets `textStyleRules` per Ruling 22 from the tile's height. `MultiviewModel.setFocus` turns captions off on the old tile and, when `UserDefaults` `PlayerController.captionsKey` is on, on in the new one, in the same pass as the sound. The tile menu's **Closed captions** flips the setting.
- `TilePlayer.pause(_ on: Bool)`: pauses or plays; the keepalive sends `paused=1` while paused; the tile shows a pause mark and the state `paused`. Play/Pause on the Siri Remote (and Space on an iPad keyboard) acts on the focused tile only.
- A tile paused past the server's pause limit ends with the server's reason as any ended tile does (Task 20 shows it).

- [ ] **Step 1: Write the failing UI tests:** `testCaptionsFollowTheFocus` (captions on in Settings; the probe's per-tile value adds `cc` on the focused tile only, and moves), `testATileWithNoCaptionTrackSaysNothing`, `testPlayPausePausesTheFocusedTileOnly` (the other tiles' `at` keeps counting; the server session list still has the paused one), `testAPausedTileSaysPausedToTheServer` (`/test/live` shows it is held past 60 s with no other keepalive change).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators. Expected: PASS. Look at a screenshot of captions on a 540 tile.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: captions and pause on the focused tile`.

### Task 19: Release 1.5.62

- [ ] Full suite `scripts/test.sh`; every XCUITest suite on the three simulators.
- [ ] Opus review of the apps' diff since 1.5.61, focus on Review Focus 5 and the change-channel order; fix every real finding.
- [ ] Bump to 1.5.62; `CHANGELOG.md`: "Multiview: make one channel full screen and back, swap or change a tile, captions and pause on the focused channel."
- [ ] Tag, release, deploy; check the live house.
- [ ] TestFlight the Apple apps.
- [ ] Commit `Release 1.5.62`.

---

## Release 4: messages, the way in from live TV, and resume (1.5.63)

### Task 20: No free tuner, a failed tile, and an ended tile

**Files:**
- Modify: `clients/apple/Shared/Multiview.swift` (stall watch, retry, `TilePlayer.retry()`), `clients/apple/Shared/MultiviewScreen.swift` (the 6 s message over the grid, failed tile view)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- `MultiviewModel.noTunerSentence(_ vcn: String, _ use: TunerUse) -> String`: the exact sentence from Global Constraints, counting `ours` lines whose `session` is a tile's as "by multiview", other `ours` recording lines as "by a recording of {title}" (one part per recording, the title from the line's label after "Recording: "), and `other` lines as "by another app (Plex or something else)". A refused add shows it for 6 s (id `multiviewMessage`); no tile is made.
- Failed tile (id `tile-<i>` value `failed`): the reason in words, **Try again** (`retry()`: a new session) and **Remove**. Its session is stopped when it fails. A failed tile never reflows the grid.
- Stall: `timeControlStatus == .waitingToPlayAtSpecifiedRate` for 2 s shows **Buffering**; at 15 s the tile asks `LiveSession.playable` once: gone means one new `start`, present means a fresh item; still stalled, the tile fails with "The channel stopped and did not come back."
- Ended by the server: the keepalive's reason (Ruling 6) shows on the tile; for a recording that took the tuner the tile's cell becomes an **Add a channel** cell after the message is read (on Select or 6 s).

- [ ] **Step 1: Write the failing UI tests:** `testNoFreeTunerSaysWhoHoldsThem` (3 tiles and one `hold`; add a fourth channel: the message reads exactly "No free tuner for {vcn}. All 4 are in use: 3 by multiview, 1 by another app (Plex or something else). Remove a tile or wait for the recording to end."), `testARecordingTakingATunerEndsATileWithItsTitle` (4 tiles, `recordNow` on a fifth channel: one tile says "Ended: a recording of {title} needed this tuner.", then is an add cell; the others play on), `testAServerEndedTileSaysSo` (`endSession` with no reason: "The server ended this channel."), `testAFailedTileTriesAgain` (`endSession`, **Try again**: plays on a new session), `testOneFailedTileLeavesTheOthersPlaying` (their `at` keeps counting).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators. Expected: PASS. Look at a screenshot of the no-tuner message and a failed tile.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: say who holds the tuners, and a failed tile stays a small problem`.

### Task 21: What each pick costs, in the guide

**Files:**
- Modify: `app/tuner.py` (`free_by_channel`), `app/routes/settings.py` (`tuners_list` takes `channels: str = ""`), `clients/apple/Shared/TunerBoxes.swift` (`TunerUse.load(channels: true)`), `clients/apple/Shared/Hub.swift` (`pickCosts`), `clients/apple/TV/GuideView.swift` (`GuideChannelBox`, read the Before-you-start rule first), `clients/apple/Phone/GuideView.swift` (the channel cell)
- Test: `tests/test_tuner_routes.py`, `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- `tuner.free_by_channel() -> dict[str, int]`: one `tunerbox.statuses` read of every allowed box, then per channel in the lineup the free count on the boxes that carry it (as `free(vcn)` counts). `GET /api/tv/tuners?channels=1` adds `"free_by_channel"`.
- `enum PickCost { case free, onScreen, recording, noTuner }`. `Hub.pickCosts: [String: PickCost]`, filled while `picking` is set from `TunerUse` and the tiles: a tile's channel is `onScreen`, an `ours` recording line's `vcn` is `recording`, `free_by_channel[vcn] == 0` is `noTuner`.
- The guide's channel cell, when `hub.picking != nil`, shows **On screen**, **Recording, no extra tuner** or **No free tuner** under the channel name, and a `noTuner` row is dimmed and not chosen (a press says the no-tuner sentence). Outside pick mode nothing changes.

- [ ] **Step 1: Write the failing tests:** `test_free_by_channel_counts_only_boxes_that_carry_it` (two boxes, a channel on one), `test_free_by_channel_is_one_status_read` (count fake `/status.json` hits). UI: `testThePickGuideSaysWhatEachChannelCosts` (a tile on 5.1 and a recording on 9.1: rows read **On screen** and **Recording, no extra tuner**; with every tuner held, a free channel reads **No free tuner** and pressing it does not add).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_tuner_routes.py -v` and the UI tests in the VM. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them, `GuideCursorTests`, the guide-over-live-TV tests and the Guide tab tests on all three simulators. Expected: PASS with no guide test edited.
- [ ] **Step 5: Commit** main repo `Tuners: free count per channel in one answer`; `git -C clients/apple`: `Multiview: the guide says what each pick costs`.

### Task 22: The way in from live TV

**Files:**
- Modify: `clients/apple/Shared/PlayerView.swift` (`SystemPlayer.Coordinator.listen` :1133 tvOS: long press on Select, held Play/Pause, Up; `PlayerScreen` :1463: the live menu, the Up row, the iPad **Multiview** button in the top row), `clients/apple/Shared/Hub.swift` (`multiviewFromLive(_ choice:)`)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`, `TVTests.swift` (regression only)

**Interfaces:**
- Apple TV: a `UILongPressGestureRecognizer` (0.6 s) for Select and one for Play/Pause on the player's view, both recognizing alongside the player's own; an Up press or swipe up while `barVisible` is false shows `LiveActionsRow` (id `liveActions`) at the top with **Add a channel** and **Multiview**, hidden after 5 s or by Menu. Only on live TV (`controller.growing` and `isLiveSession`), and not while the guide is over the player. Down still opens the guide.
- iPad: a **Multiview** button (id `playerMultiview`) in `PlayerScreen`'s top row on live TV.
- `Hub.multiviewFromLive(_ choice: LiveChoice)` with `enum LiveChoice { case addChannel, multiview, resume }` (Ruling 13): the playing session becomes tile 1 through `TilePlayer(session:)`, never stopped and asked for again.
- The small menu (id `liveMenu`): **Add a channel**, **Multiview**; with a saved layout **Multiview** opens a second step with **Resume your last multiview ({n} channels)** and **Start new**.

- [ ] **Step 1: Write the failing UI tests:** `testHoldingSelectOnLiveTVOffersMultiview` (falls under Ruling 14 if the system eats it), `testHoldingPlayPauseOnLiveTVOffersMultiview`, `testUpOnLiveTVShowsTheRowAndItGoesAway`, `testAddAChannelFromLiveTVKeepsTheSameSessionAsTileOne` (the probe's tile 0 session is the player's), `testTheIPadMultiviewButton`, `testDownStillOpensTheGuideOverLiveTV`, `testARecordingHasNoMultiviewWayIn`. Regression: `TVTests` (Play/Pause on live TV still pauses: `testPlayPauseOnTheRemotePausesLiveTV`, `testTwoPlayPauseToggles500msApartPauseOnce`).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators, plus the whole TV and Phone suites. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: from live TV, by a held button, an Up press or the iPad's button`.

### Task 23: Resume the last multiview, and no background play

**Files:**
- Modify: `clients/apple/Shared/Hub.swift` (`resumeMultiview`), `clients/apple/Shared/Multiview.swift` (scene phase), `clients/apple/Shared/MultiviewScreen.swift` (`.onChange(of: scenePhase)`)
- Test: `MultiviewTVTests.swift`, `MultiviewTests.swift`

**Interfaces:**
- `Hub.resumeMultiview() async -> String`: Ruling 13; channels not in today's lineup are dropped quietly; it adds in order and stops at the first refusal; returns the sentence shown for 4 s: "Started {k} of {n} channels." (or nothing when all started).
- Background for 5 s (Ruling 16) calls `stopAll()` and closes multiview; a return within 5 s changes nothing. The single player's Background play setting does not apply here.
- Nothing starts by itself at launch.

- [ ] **Step 1: Write the failing UI tests:** `testTheLastLayoutResumesFromTheLiveMenu` (leave with 3 tiles, watch a channel, **Multiview**, **Resume your last multiview (3 channels)**: the same channels in the same order with the same focus), `testResumeStopsAtTheFirstRefusalAndSaysHowMany`, `testAChannelGoneFromTheLineupIsDropped`, `testHomeStopsEveryTileAfter5Seconds` (`XCUIDevice.shared.press(.home)` on iPad, `XCUIRemote.shared.press(.home)` on TV: `waitForNoSessions(within: 10)`), `testNothingStartsAtLaunch` (relaunch: no sessions).
- [ ] **Step 2: Run in the VM.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** on the Apple TV and iPad simulators. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: resume the last layout when asked, and stop when the app is put away`.

### Task 24: Release 1.5.63

- [ ] Full suite `scripts/test.sh`; every XCUITest suite on the three simulators.
- [ ] Opus review of the diff since 1.5.62 (both repos), focus on the live-TV gestures against the system player and the no-tuner sentence; fix every real finding.
- [ ] Bump to 1.5.63; `CHANGELOG.md`: "Multiview: start it from live TV, see what each channel costs before you add it, resume your last layout, and plain words when no tuner is free or a channel stops."
- [ ] Tag, release, deploy; check the live house.
- [ ] TestFlight the Apple apps.
- [ ] Commit `Release 1.5.63`.

---

## Release 5: the device test, docs, and the last release (1.5.64)

### Task 25: The whole feature, clicked through

**Files:**
- Modify: `MultiviewTVTests.swift`, `MultiviewTests.swift` (one end-to-end test each, and the iPad sizes)

- [ ] **Step 1: Write the end-to-end tests:** `testTheSpecSuccessRun` (TV: live TV, **Multiview**, add three channels from the pick guide, move the sound with the remote, one tile full screen and back, Menu, **Stop**: `freeTuners()` back to 4 within 5 s), and the same on iPad with taps, double tap, long press, drag swap and pinch in portrait, landscape and Split View at half width (`testSplitViewKeepsTheLayoutsAndTheCap`, Ruling 18 cap 4).
- [ ] **Step 2: Run** every suite (TV, Phone on iPad and iPhone, all unit tests) in the VM, twice, and the server suite. Expected: PASS both times. A flaky test is fixed, not retried.
- [ ] **Step 3: Commit** with `git -C clients/apple`: `Multiview: the whole feature clicked through on Apple TV and iPad`.

### Task 26: The real-device test, and the cap

**Files:**
- Modify: `docs/specs/2026-11-29-multiview.md` (Testing: real results, dated), `clients/apple/Shared/MultiviewRules.swift` (`cap` only if the results allow), `clients/apple/UITests/Shared/MultiviewRulesUnitTests.swift`

- [ ] **Step 1: Set up** the owner's four-tuner house (the FLEX 4K and the second box) with the LAN test streams beside it, on a staging container at 1.5.63; the owner's Apple TV and iPad on TestFlight 1.5.63.
- [ ] **Step 2: Run** the decode limit test again on each device (Task 9's grid at the chosen sizes), then 10 minutes of 4 tiles with the focus moved every 15 s. Then 6 and 9 tiles if the decode test passed them (a DEBUG build with `-MultiviewCap 9`, or the measuring build). Record dropped frames, stalls, whether the Apple TV stays responsive, the server's CPU or GPU, and that the free count returns within 5 s after leaving.
- [ ] **Step 3: One run with real over-the-air channels**, the owner watching, after the test streams pass.
- [ ] **Step 4: Decide the cap.** Only when both the decode test and the 10-minute run pass at N on a device class: `MultiviewRules.cap(model:)` returns N for model identifiers at or above the tested one, 4 below it, and the unit test `testTheCapIs4OnEveryModelUntilTheDeviceTest` becomes `testTheCapFollowsTheDeviceTest` with the recorded models. Otherwise the cap stays 4 and nothing else changes.
- [ ] **Step 5: Write** the results in the spec against the pass bar. A failure goes back to its task as a failing test first.
- [ ] **Step 6: Commit** main repo `Multiview spec: results of the real-device test`; apps (if the cap changed) `Multiview: the cap the device test allows`.

### Task 27: Docs and wiki

**Files:**
- Modify: `README.md` (feature list for the apps), `docs/API.md` (`height` and the 409 answers on `POST /api/tv/live/{vcn}`, `height` in a recording, the keepalive 404 reasons, `session`/`vcn`/`kind` on tuner lines, `feeds`, `free_by_channel`), `docs/DATA.md` (`live_height`, `live_source`), `docs/RECORDING.md` (follower sessions and kept holders), `docs/ARCHITECTURE.md`
- Wiki (`~/gitrepos/ce-wiki-pages`): new `Multiview.md` (how to start it on Apple TV and iPad, the remote and touch controls, tuner use and what each tile costs, the cap and why, what each message means, the "Most live channels at once" setting); update `The-apps.md`, `Troubleshooting.md` (one paragraph: no free tuner in multiview), `_Sidebar.md`, `Changelog.md`
- Test: `tests/test_wiki_build.py` (extend), `tests/test_us_spelling.py`

- [ ] **Step 1: Write the failing test** extension: `Multiview.md` is in the sidebar and builds, and every exact message in Global Constraints' copy line appears on it word for word.
- [ ] **Step 2: Run** `tests/test_wiki_build.py`. Expected: FAIL.
- [ ] **Step 3: Write** the pages and docs.
- [ ] **Step 4: Run** `tests/test_wiki_build.py tests/test_us_spelling.py`. Expected: PASS. Push the wiki, run the Site workflow by hand (`gh workflow run`), and check the live pages.
- [ ] **Step 5: Commit** in both repos: `Docs: multiview`.

### Task 28: Release 1.5.64

- [ ] Full suite `scripts/test.sh` with slow tests; `tests/test_no_unlock_check.py`, `tests/test_us_spelling.py`, `tests/test_multiview_server.py` green; every XCUITest suite on the three simulators.
- [ ] Opus review of the whole piece (`git diff v1.5.59..HEAD` and the apps since 1.5.59), focus on tuners: nothing left busy, a recording never delayed, no unlock check; fix every real finding.
- [ ] Bump to 1.5.64; `CHANGELOG.md` summary of piece 5. Tag, release, deploy; check the live house.
- [ ] TestFlight the Apple apps.
- [ ] Mark piece 5 done in `docs/specs/2026-11-27-january-launch.md`; move anything left into `docs/PENDING.md`.
- [ ] Commit `Release 1.5.64`.
