# Multiview handoff (paused 2026-12-03)

Plan: `docs/plans/2026-12-02-multiview.md`. Rules: the parallel-run rules (work only in this worktree, no releases, funtimes lock).

## Where the code is

- Server: this repo, branch `multiview`, worktree `~/gitrepos/couchelephant-multiview`.
- Apps: `clients/apple` is a separate clone of `couchelephant-apple` on its own branch `multiview` (pushed to origin). It is gitignored here.
- Branch heads: main repo is the commit that adds this file; Apple repo `3008715`.

## Tasks

| Task | State | Commits |
|---|---|---|
| 1 Fast refusal | done | d2ed4b8 |
| 2 Smaller copy, followers | done | d2ed4b8 |
| 3 Session names, why ended, fast free | done | d2ed4b8 |
| 4 Live copies limit, test streams, soak | done | d2ed4b8 (and a5df443: report setting classified) |
| 5 Apple test server routes and helpers | done | ad3b681, 9c8d89b; apple f9d66a4 |
| 6 LiveSession / StreamItem extraction | done | apple e27be94 |
| 7 Decode test screen | code done, its TV UI test fails (focus on Run) | apple de660f5 |
| 8 Release 1.5.60 | notes only (rule 2) | - |
| 9 Measured run | PROVISIONAL, needs owner | - |
| 10 Layout and rules | done, 15 unit tests green on tvOS | apple 3c4723f |
| 11-14, 16-18, 20, 22, 23 | code done; most TV UI tests green, failures listed below; iPad suite written, never run | apple e27be94, WIP 3008715 |
| 15, 19, 24 | release notes only | - |
| 21 Pick costs | server done 22e2e69 (tests green); apps e27be94 (TV test green) | |
| 25 End to end | tests written (TV testTheSpecSuccessRun, iPad testTheSpecSuccessRun, testSplitViewKeepsTheLayoutsAndTheCap); TV one fails | |
| 26 Real-device test, cap | PROVISIONAL, needs owner | - |
| 27 Docs and wiki | written early in bbfc425 | |
| 28 Release 1.5.64 | notes only | - |

**Next task:** finish Task 11-25 verification: make the failing TV UI tests below pass (the WIP commit 3008715 is unverified and is where to start), then run the iPad suite (`MultiviewTests` on the iPad simulator, and `testAddToMultiviewIsNotOnIPhone` on the iPhone), then the whole TV and Phone suites twice (Task 25 step 2).

## Known failing or flaky tests (TV run 4, on WIP 3008715 minus nothing)

Last full TV multiview run (run 2, before the WIP) passed 31 of 52; after fixes run 3 passed 13 of 23 rerun. Still failing in run 4:

- `testAddToMultiviewFromTheGuideStartsLiveTVAndAsksForASecond`, `testBackingOutOfTheFirstPickLeavesLiveTV`, `testTheBannerCountsTunersInUse`: the held Select on a guide channel never shows "Add to multiview" from the test's way into the guide. TVTests reaches the same menu with holdSelect after toGuideTabs; compare focus paths.
- `testTheAddCellOpensThePickAndAddsATile` (passed in run 3, failed in run 4 at the pick: suspect the WIP `.position` change or `toChannel`), `testLeavingWhileATileIsStillTuningLeavesNoSession` and `testTheSpecSuccessRun` ("a channel box has focus" in the pick guide reached from the add row).
- `testMenuAsksThenStopsEverySession`, `testTheLastLayoutResumesFromTheLiveMenu`: the "Stop" button of the "Stop all N channels?" dialog never gets the focus (up and down presses). Leaving by Home works (`testHomeStopsEveryTileAfter5Seconds` passes), so closeMultiview is fine; it is the dialog's focus.
- `testSwapMovesTilesWithoutReloading`: after "Swap with..." the next Select does not complete the swap.
- `testTheDecodeTestRunsTwoTilesAndReports`: `decodeRun` exists but never gets the focus with up or down in the Form (`-tab decode`).
- `testUpOnLiveTVShowsTheRowAndItGoesAway`: an Up press on live TV never shows `liveActions`; the system player seems to take Up. The WIP shows the row when the bar comes up on live TV; still not seen.
- TVTests `testDownOpensTheGuideOverLiveTVAndMenuClosesIt`: failed in two runs (also before any multiview UI change, in the Task 6 regression run), passed in none here. Check whether the WIP live row interferes, and whether it fails on main too.
- Server: full suite green except `test_reportscrub::test_every_default_setting_is_classified`, fixed in a5df443 (the suite was not rerun whole after that fix; the test passes alone).

## Rulings

- Ruling: the Apple repo is a fresh clone in clients/apple on its own branch `multiview`, pushed to origin - rule 1 forbids touching ~/gitrepos/couchelephant, and a clone leaves the main checkout alone - cost if wrong: the controller merges one more branch in couchelephant-apple.
- Ruling: Tasks 1 to 4 share one commit - they edit the same functions in recorder.py and the same test file, so splitting them after the fact would make commits that do not build alone - cost if wrong: a coarser history for the server half.
- Ruling: a new live session is refused when tuner.free(vcn) minus our own captures still connecting (started < 15 s ago) is 0, read fresh from the boxes (status cache dropped) - Ruling 5 assumed "no job", but an HDHomeRun that is full still gets a job whose capture meets 503 and waits; the box status lags a connecting capture and is cached 5 s - cost if wrong: a refusal while a tuner was about to free, or one extra wait.
- Ruling: tests/teststreams.py does not exist; scripts/teststream_server.py makes its two programs with ffmpeg lavfi (testsrc2, mpeg2video, 1080i via +ilme+ildct, 720p at 59.94) - cost if wrong: none for the measuring, the picture differs.
- Ruling: a follower that finds no sequence start begins at the broadcast's end at that moment, not at the size when it was made - otherwise it fed 3 s of backlog (the scan's wait) - cost if wrong: a follower a moment behind.
- Ruling: test_a_follower_starts_at_the_live_end checks the bytes in the first look (under a fifth of the holder's broadcast), not a segment count - the stand-in ffmpeg cuts a segment per pipe read - cost if wrong: none, the slow real-ffmpeg test covers the picture.
- Ruling: the multiview test server uses its own 4-tuner box (FAKE0004); reset turns the other boxes off, /test/multiview/restore turns them back on - the house box has a recording under way (the ad-skip test's), which would hold one of 4 tuners and make every count off by one - cost if wrong: a suite run after multiview without restore sees boxes off.
- Ruling: my Apple test server runs as NAME=couchelephant-apple-mv on PORT 8780 / ALIAS 8781 / FIRESTORE 8782 - the plex agent may use the default 8790 container - cost if wrong: none.
- Ruling: -e FAKE_TUNER_VIDEO=1 is not added to apple_test_server.sh - the .py already sets it before the fakes import - cost if wrong: none.
- Ruling: one Apple commit covers Tasks 11 to 23 - the model, screen and hub grew together and each later task edits the same three files - cost if wrong: coarser history.
- Ruling: TV tiles are focusable views with a tap and a 0.6 s long press (our own tile menu dialog), not Buttons with .contextMenu - under XCUIRemote a held Select never opened a SwiftUI context menu on them - cost if wrong: none for a person; the menu looks like a dialog, not a context menu.
- Ruling: tile sizes follow the count 3 s after it settles: each tile starts a follower at the new size and swaps players only once the new one plays (no tuner, never black) - spec gives sizes per count but not what happens to tiles already open - cost if wrong: one extra server copy for a few seconds per change.
- Ruling: at 4 tiles with a cap above 4, the add lives in the row under the grid (a full 2x2 has no empty cell) - cost if wrong: layout detail.
- Ruling: captions on a tile use RelativeFontSize = clamp(100 * (screen/2)/tile, 100, 200) - Ruling 22 as written shrinks text on mid-size tiles below small ones; a player layer already shrinks captions with the tile, so this only raises them - cost if wrong: caption size.
- Ruling: XCUITest has no two-finger swipe; testTheCloseButtonLeaves covers the close button, the gesture calls the same leave - cost if wrong: the swipe is untested.
- Ruling: Apple tests pick channels the guide lists and nothing records (/api/tv/guide intersected with on-now), since on-now listed 62.1 which the guide does not.

## Found and fixed outside the plan

- Found: run outside the container, the app's own discovery (recorder_loop, 2 s after start) broadcasts on the LAN and adds the real HDHomeRun to a test's house. My fixture patches tunerbox.broadcast; other suites run in scripts/test.sh's container are unaffected. Left for the controller: a suite-wide guard would also change test_tuner_discovery.
- Fixed: tests/fake_tuner.py removed a finished stream from the NEXT test's live list (STATE.reset assigns a new list, the old handler removed from st.live), which made a following test see a free tuner.

## PROVISIONAL, needs owner

- Task 9 (measured run on the owner's devices and server, soak, YouTube TV / Channels layout measurements): not done. Defaults used: gaps 12 pt TV / 8 pt iPad, margin 0 (MultiviewRules.gapTV/gapPad/margin), sizes 720/540/360 (MultiviewRules.height), live_copies_max 0, 4-tile area reference 0.85 of the screen (MultiviewRules.referenceFourTileArea, a guess until measured).
- Task 26 (real-device test, the cap): not done. Cap is MultiviewRules.defaultCap = 4 on every model, one constant; cap(model:) is where per-model caps go.

### Release 1 notes (1.5.60, Task 8) - not released here (rule 2)
CHANGELOG: "Live TV says at once when no tuner is free, instead of trying for a minute. Live TV can ask for a smaller picture, and a second size of a channel uses no extra tuner. Settings names what holds each tuner, and can limit how many live channels the server makes at once."
Live checks: live TV plays on the web and on the Apple TV; Settings, Recording, CouchElephant DVR lists the tuners and shows "Most live channels at once (0 for no limit)"; with every tuner busy, the web player says "No free tuner for X." at once.
Measuring build (DECODE_TEST): the TestFlight wrapper ~/.local/bin/couchelephant-testflight-upload cannot pass it today. Its archive line needs OTHER_SWIFT_FLAGS=-DDECODE_TEST appended (the project sets no OTHER_SWIFT_FLAGS, so nothing is lost). Exact archive command for the measuring build, in the VM build folder:
  xcodebuild archive -project CouchElephant.xcodeproj -scheme CouchElephant -configuration Release -destination 'generic/platform=tvOS' -archivePath <archive> -derivedDataPath build-release-tv CODE_SIGNING_ALLOWED=NO DEVELOPMENT_TEAM=R2WL3RVV3S BASE_BUNDLE_ID=com.beamflash.couchelephant CURRENT_PROJECT_VERSION=<next build> OTHER_SWIFT_FLAGS=-DDECODE_TEST
  (scheme CouchElephantPhone and 'generic/platform=iOS' for the iPad build), then the wrapper's usual -exportArchive, internal group only.

### Release 2 notes (1.5.61, Task 15)
CHANGELOG: "Multiview on Apple TV and iPad: in the guide, press and hold a channel and choose Add to multiview to watch up to 4 channels at once, each on its own tuner. The focused channel has the sound."
Live checks: on the Apple TV, Guide, hold a channel, Add to multiview, pick a second: two tiles, sound on the first; Menu, Stop: Settings shows every tuner free within seconds.

### Release 3 notes (1.5.62, Task 19)
CHANGELOG: "Multiview: make one channel full screen and back, swap or change a tile, captions and pause on the focused channel."
Live checks: Select a tile (full screen, full size after 3 s), Menu back; tile menu Swap with... and Change channel; Play/Pause pauses only the focused tile.

### Release 4 notes (1.5.63, Task 24)
CHANGELOG: "Multiview: start it from live TV, see what each channel costs before you add it, resume your last layout, and plain words when no tuner is free or a channel stops."
Live checks: on live TV hold Play/Pause (and press Up) for Add a channel / Multiview; the pick guide marks On screen / Recording, no extra tuner; with every tuner busy the no-tuner sentence names the holders; Resume your last multiview (N channels) from the live menu.

### Release 5 notes (1.5.64, Task 28)
CHANGELOG: "Multiview (piece 5 of the January launch): up to 4 live channels at once on Apple TV and iPad, each on its own tuner, with the sound and captions on the focused one; full screen, swap, change channel, pause; started from the guide or live TV; resume the last layout; the server refuses live TV at once when no tuner is free, makes smaller copies for small tiles on the same tuner, names what holds each tuner, and can limit how many live channels it makes at once."
Also at release: copy docs/wiki-pending/ into ce-wiki-pages per its README, run the Site workflow, mark piece 5 done in docs/specs/2026-11-27-january-launch.md.
Live checks: the whole spec success run on the owner's Apple TV; free count back within 5 s of Stop.


## Early docs to check against the final build (bbfc425)

Written before the apps were finished; check each against what ships:
- `docs/API.md` (live start `height` and 409s, keepalive reasons, tuner lines `session`/`vcn`/`kind`, `feeds`, `free_by_channel`),
- `docs/DATA.md` (`live_height`, `live_source`), `docs/RECORDING.md`, `docs/ARCHITECTURE.md`, `README.md` (says "up to 4"),
- `docs/wiki-pending/Multiview.md` and its README (controls table: Apple TV tile menu is now a held Select dialog; the Up row; two-finger swipe untested), and `tests/test_wiki_build.py` (every message word for word),
- `clients/apple/README.md` (launch arguments, multiview section).

## Commands

Server suite (in its container, under the pytest lock):

    cd ~/gitrepos/couchelephant-multiview
    flock ~/.cache/ce-pytest.lock sg docker -c scripts/test.sh
    # quick: .venv/bin/python -m pytest tests/test_multiview_server.py tests/test_tuner_routes.py -q   (add -m "slow or not slow" for the slow ones)

Apple test server (my own container and ports, so it never clashes with 8790):

    cd ~/gitrepos/couchelephant-multiview
    NAME=couchelephant-apple-mv PORT=8780 ALIAS_PORT=8781 FIRESTORE_PORT=8782 sg docker -c scripts/apple_test_server.sh
    docker rm -f couchelephant-apple-mv      # when done

Apple builds and tests, always through the funtimes lock (`.superpowers/sdd/multiview/vm.sh` holds `flock ~/.cache/ce-funtimes.lock` for every call; VM folder `~/Documents/aiplayground/couchelephant-multiview-build`, its own DerivedData `dd`; runs are detached in the VM and polled, because a quiet ssh is closed by the relay):

    V=.superpowers/sdd/multiview/vm.sh
    $V sync                       # ship clients/apple to the VM
    $V build tv                   # or pad, phone (build-for-testing)
    $V test tv -only-testing:CouchElephantTVUITests/MultiviewTVTests
    $V test pad -only-testing:CouchElephantPhoneUITests/MultiviewTests
    $V test phone -only-testing:CouchElephantPhoneUITests/MultiviewTests/testAddToMultiviewIsNotOnIPhone
    $V test tv -only-testing:CouchElephantTVUITests/MultiviewRulesUnitTests

`vm.sh` lives in the gitignored `.superpowers` folder; a copy is committed as `docs/plans/HANDOFF-multiview-vm.sh` (copy it back there to use it). Tests talk to http://172.25.1.16:8780 (TEST_RUNNER_CE_TEST_SERVER) and the fake Firestore on 8782. The VM has about 6 GB free; builds still work.

## Resuming in a new session

1. Read the parallel rules, this file, then `.superpowers/sdd/multiview/progress.md` (the ledger; first line names the plan).
2. `git -C ~/gitrepos/couchelephant-multiview log --oneline 9be23be..` and `git -C ~/gitrepos/couchelephant-multiview/clients/apple log --oneline 0391133..`.
3. Usage gate (`usage5h`, `usage7d`).
4. Start the Apple test server (above), `$V sync && $V build tv`, run the failing tests listed above one by one, fix, then the full TV suite, then the iPad and iPhone runs.
5. Measuring build for the owner (Task 8/9): see Release 1 notes for the exact archive command with OTHER_SWIFT_FLAGS=-DDECODE_TEST.
