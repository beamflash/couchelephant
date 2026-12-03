# Handoff: Plex recordings plan (paused 2026-12-02)

Plan: `docs/plans/2026-12-01-plex-recordings.md`. Spec: `docs/specs/2026-11-29-plex-recordings.md`.
Branch `plex-recordings` in worktree `~/gitrepos/couchelephant-plex` (from main 9be23be). Paused by the owner at a clean point.

## Where it stands

- Last finished task: **Task 9** (Mode 2 notice), commit `e6b592b`. Tasks 2 to 9 are done; Task 1 shipped in 1.5.54.
- Next task: **Task 10** (the "Plex recordings" settings block). Not started, nothing stashed.
- Release 1 (Task 12) is not reached, so no release notes are collected yet.
- Apple repo: `clients/apple` is a fresh clone of beamflash/couchelephant-apple on local branch `plex-recordings` with no commits yet (Task 11 is the first Apple task). It is gitignored by the main repo; a new session re-clones it if absent.
- Commits per task: Task 3 `37b1401`, Task 2 `632ffed`, Task 4 `86316be`, Task 5 `66574fa`, Task 6 `29670ac`, Task 7 `63b393d`, Task 8 `30b4b38`, Task 9 `e6b592b`.

## Tests

- Baseline unit suite at 9be23be was clean in Docker (about 20 minutes).
- Each task ran its own tests and the plan's regression list green; the full suite has not been run on this branch yet. No known failing or flaky tests.
- Playwright's Chromium has no H.264 decoder, so the web play test proves the playlist and first segment, and checks `currentTime` only when the browser can decode H.264 (see Rulings).
- Server suite (lint plus unit and API, Docker): `cd ~/gitrepos/couchelephant-plex && flock ~/.cache/ce-pytest.lock scripts/test.sh --unit`
- Browser suite: `flock ~/.cache/ce-pytest.lock scripts/test.sh --ui` (or `-k plex_recordings`).
- Quick local: `.venv/bin/python -m pytest tests/test_plexrec_*.py -v` (the venv exists in the worktree).

## How a new session resumes

1. Read `/tmp/claude-1000/-home-tbird-aiplayground/76978b43-e044-4318-84bc-e5782ea69b25/scratchpad/parallel-rules.md` if it still exists (rules: own worktree and branch only, no release steps, flock for funtimes and pytest, usage gate 92%, no attribution lines). If it is gone, the summary is: work only in this worktree; never bump the version, tag, push main, deploy or TestFlight; write each release task's CHANGELOG text and live checks as "Release N notes" in the ledger; wrap every funtimes command in `flock ~/.cache/ce-funtimes.lock`; commit and push the branch after every task.
2. Read the ledger `.superpowers/sdd/plex-recordings/progress.md` (git-excluded, local only) and this file. Trust the ledger and `git log` over memory.
3. `cd ~/gitrepos/couchelephant-plex && git status && git log --oneline -3` (expect a clean tree at the head above).
4. Start Task 10, TDD, one commit per task with the plan's message, push `git push -u origin plex-recordings`, add `Task N: complete <sha>` to the ledger.

## Rulings (copied from the ledger)

- Ruling: teststreams.cut re-encodes the kept stretches (same codecs) instead of copying streams - a stream copy left the picture 0.3 s behind the sound after each join, so the truth could not be exact - the map tests see cleaner cuts than Plex's real removal might make; the owner's probe run covers the real shape.
- Ruling: numpy added to requirements-dev.txt and ffmpeg to Dockerfile.test now (teststreams needs both) - Task 23 adds numpy to requirements.txt for shipping - none.
- Ruling: fake_plex /library/sections/{k}/all with sort= serves handover-scan library entries first, then DVR items, so the existing handover find_file keeps working - a test mixing both sees handed-over entries on every section.
- Ruling: the probe also reads /media/subscriptions each tick (not in the plan's list) - padding field names need the subscription Setting list - GET only, no cost.
- Ruling: work on branch plex-recordings in the worktree, not main - parallel-rules.md rule 1 overrides the plan's "work on main" - none, the controller merges.
- Ruling: clients/apple cloned fresh from beamflash/couchelephant-apple into this worktree on branch plex-recordings, pushed as that branch - the worktree had no Apple clone and rule 1 forbids touching the main checkout - controller must merge the Apple branch too.
- Ruling: handover.delete raises HandoverError for any row with recorded_by != 'couchelephant' (no os.remove, no scan, no Plex call) - the plan wants no os.remove for Plex rows and Task 8 owns Plex delete rules - Task 8 must route Plex deletes around handover.delete.
- Ruling: handover.send_positions guarded to CE rows - Task 7 owns Plex-row positions both ways - none.
- Ruling: extra guards beyond the plan's list: recorder.booked (both queries), recorder.start_live join query, routes/tv.py _booked_slots and the "recording now" ours check, routes/guide.py booked airings, routes/record.py manual-overlap and cancel lookups, overtime._tuner_wanted - each asks "does CE hold this slot/airing", and a Plex row must neither block a CE booking (Mode 2 hidden rows) nor be cancelled by it - none.
- Ruling: left unguarded on purpose: adskip (_start_live/_start_final; plan Ruling 8 and Task 15 want ad scans of Plex rows, output goes only to the row's own rec dir, source read-only), recart (art/title repair of shown rows, no files), purge counts and scheduled-only queries (passes, purge, sync:684, demo), recorder cancel/give-up by id (guarded upstream), sync channel remap - they touch no tuner, file or Plex state of a Plex row.
- Ruling: plex_folder_guard is a factory fixture, `with plex_folder_guard(path) as g:`, with g.allow() / g.resync() for Plex's own writes - plan says "fixture plex_folder_guard(path)" - none.
- Ruling: places.local_root treats two same-length tail matches as None and does NOT fall back to the handover folder setting then - the plan says never a guess - a house with ambiguous mounts lists nothing until fixed.
- Ruling: setting plexrec_scan_mark is JSON {section key: newest addedAt} not one number - sections page independently - none.
- Ruling: a section with any Plex location lacking a local folder is skipped whole in scan_finished and its mark not moved - Review Focus 4, nothing listed from it - rows appear once the folder maps.
- Ruling: Playwright test asserts the playlist and first segment (200, MPEG-TS) and checks currentTime > 2 only when the browser reports H.264 support - Playwright Chromium has no H.264 decoder - the picture itself is not proven in CI.
- Ruling: a Plex row whose file is unreadable is locked with note "Can't play here: ..." and the Recordings list shows the note instead of Play - plan says a file that cannot be read shows can't play here.
- Ruling: rows.py and places.py were written before their tests (tests then run green at once for those parts; the list/JSON/UI tests were seen failing first) - none.
- Ruling: test_ce_paths_never_touch_a_plex_row edited so its in_plex Plex row already has plex_position=position - Task 7 makes send_positions send in_plex Plex rows, so the old row would be (correctly) sent - the test still proves a recording/finished Plex row is never sent; none.
- Ruling: read_positions stamps plex_pos_read_at even on a 404 and 'difference 5 s' means |Plex viewOffset - our position|; watched in Plex = viewCount>0 with no offset and lastViewedAt newer than watched_through_at - plan wording ambiguous - none.
- Ruling: check_gone asks Plex about each item at most once an hour (in-memory stamp per uid) - one request per row per minute would be hundreds of calls - a Plex-side delete shows up within the hour.
- Ruling: rows.delete with 'also in Plex' on an in-progress row with no plex_rating_key raises HandoverError (nothing to stop yet) - Task 13 should set plex_rating_key once the item exists - delete is refused until then.
- Ruling: with the setting off, delete hides item:<rk> (and grab:<id> while recording) - Task 13/17 must honor plex_hidden grab:<id> and add item:<rk> when the final item appears.
- Ruling: home.html has no delete control, so only recordings.html changed; end_note shown as a dim line under the row.
- Ruling: tests/ui plex_recording fixture now yields its PlexDvr (was None) - a second recording in one test needs the same dvr (a fresh PlexDvr reuses rating keys).


## PROVISIONAL, needs owner

- Probe run on real Plex (Task 2 steps 4 and 5, runs 1 and 2): not done. Defaults in use: is_dvr_item = mpegts container + .ts part; removal_on = DVR comskipEnabled; padding = startOffsetMinutes/endOffsetMinutes; .grab names, status timing, item-in-progress, move kind and removal behavior all unconfirmed. Listed in the spec's "Addendum: probe results, pending". tests/data/plex_probe/ is synthetic until then.

## Release notes

None yet (Release 1 is Task 12).
