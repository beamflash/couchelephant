# One Bar Shows Program Time on Live TV (1.5.64) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development
> (recommended) or superpowers:executing-plans to carry out this plan task by task.
> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On live TV every platform shows exactly one scrub bar, spanning the
current program, with the playhead and the recorded part, moving on when the
program ends. Recordings keep today's controls.

**Spec:** `docs/specs/2026-12-09-one-bar-program-time.md` (owner approved
2026-12-09; do not reopen the design).

**Architecture:** No server change. Apple TV keeps `AVPlayerViewController` and
feeds the program's dates to its own bar through `externalMetadata`. iPad and
iPhone hide Apple's controls on live only and show one control layer of ours
built around the recovered 1.5.62 `LiveScrubBar`. The web drops `controls` on
live only and shows one control row of ours built around the recovered 1.5.62
web bar. All three read `scrub` from `GET /api/tv/recordings/{id}/now`.

**Tech stack:** Swift/SwiftUI/AVKit (tvOS 27.2, iOS 27.2, Xcode 27.2 in the
funtimes VM), XCUITest; vanilla JS + hls.js, Playwright (Python); FastAPI
(unchanged), pytest.

**Repos:** public `/home/tbird/gitrepos/couchelephant` (main) and the Apple
repo `/home/tbird/gitrepos/couchelephant/clients/apple` (main). Work on main in
both.

## Global Constraints

These bind every task. A reviewer rejects a task that breaks any of them.

1. **One bar only.** On live TV there is exactly one scrub bar on every screen
   and in every player state. Never add a bar beside an existing one. If a
   step seems to need a second bar, stop and ask the owner. Every task that
   touches a player ends with a screenshot that a person or agent has LOOKED
   at, plus an accessibility-tree count of bars.
2. **Recordings are unchanged.** Finished recordings, resumes, from-start
   opens, cut versions and Plex recordings keep today's controls on every
   platform. A test proves it.
3. **Recover, do not rewrite.** The 1.5.62 code is the starting point:
   - Apple: `git -C clients/apple show e2da34a^:Shared/Models.swift`,
     `...:Shared/PlayerView.swift`, `...:UITests/Phone/LiveScrubTests.swift`,
     `...:UITests/Shared/LiveScrubUnitTests.swift`,
     `...:UITests/TV/LiveScrubTVTests.swift` (diff: `git show e2da34a`).
     `UITests/Shared/TestServer.swift` still has `airingNow`, `noGuide` and
     `ScrubReading`; `UITests/Shared/scrub_corpus.json` is still there.
   - Web: `git show bf8466b^:app/static/js/player.js`,
     `...:app/static/css/app.css`, `...:tests/ui/test_player_guide.py`
     (diff: `git show bf8466b`).
4. **Writing:** US spelling (program, canceled, color). No em dash and no
   emoji anywhere: code, comments, commit messages, docs, test names. Short
   plain comments in the existing voice.
5. **Apple tests click the UI** (XCUITest taps, drags and `XCUIRemote`
   presses), never only call code. They run in the funtimes VM through
   `ios-run`, holding the VM lock (`mkdir /tmp/ce-xcode.lock`, removed on exit
   with a trap) so no other agent builds at the same time. One test server
   (`sg docker -c scripts/apple_test_server.sh` on sirtoolio, port 8790),
   restarted between full runs; never remove it while another agent uses it.
   Never boot a second simulator during a run. Known quirks are in memory
   `couchelephant-apple-ui-tests` (tap at 30% height to show iPhone controls,
   iOS 27 switch needs `press(forDuration: 0.2)`, scope guide queries to
   `guideOverlay`, do not set an orientation the device already has).
6. **Tests force each edge case** in the spec's table (fresh tune, program
   change, copy before the program, no guide, no `scrub`, tuner hole, joined
   recording, joined Plex recording, Multiview, From start / Live / Skip ad,
   guide open, paused). Write the failing test first (TDD), then the code.
7. **Screenshot check of every player state** listed under "Done looks like"
   in the spec, on Apple TV, iPad, iPhone and web, taken with
   `XCUIScreen.main.screenshot()` (Apple) or Playwright, saved as test
   attachments, and LOOKED at. If the simulator capture leaves out the player
   controls or our overlay, say so and check layout through frames from
   `app.snapshot()` instead, but still look at what was captured.
8. **No server product change** unless a task finds a real gap; if it does,
   stop and report it before changing `app/`. Test fixtures under `tests/` and
   `scripts/apple_test_server.py` may change.
9. Agents: Sonnet for implementers; flagship only for the final whole-branch
   review. Check `usage5h`/`usage7d` before each dispatch; at 92% or more stop
   and leave everything committed.

## Task order and dependencies

```
Task 1 (fixtures) ─┬─> Task 3 (tvOS)
Task 2 (model)  ───┤
                   ├─> Task 4 (iOS bar) ──> Task 5 (iOS controls) ──> Task 6 (iOS PiP/AirPlay/menus)
Task 7 (web) <─────┘ (needs Task 1 only)
Tasks 3, 6, 7 ──> Task 8 (one-bar screenshot matrix) ──> Task 9 (docs) ──> Task 10 (release)
```

Tasks 3, 4 and 7 can run at the same time once 1 and 2 are in. Only one Apple
task builds in the VM at a time (the lock).

---

### Task 1: Test fixtures for the edge cases

**Files:**
- Modify: `tests/fake_tuner.py` (a stall flag on `State`)
- Modify: `scripts/apple_test_server.py` (a `/test/tuner_stall` route)
- Modify: `clients/apple/UITests/Shared/TestServer.swift` (`tunerStall`)
- Test: `tests/test_live_scrub_e2e.py`

The suites must be able to force a mid-program hole. `airingNow` (program
began 5 min ago), `airingNow(minutes: 2)`-style short programs (program change
and "copy starts before the program": the copy holds the end of program A when
program B begins), `noGuide`, and `/test/record_now` (joined recording) already
exist.

- [ ] Write a failing pytest in `tests/test_live_scrub_e2e.py`: start a live
  session on the fake tuner, set the stall for 12 s, wait, and assert
  `/now`'s `scrub.captured` has two slices with a gap of about 12 s between
  them, and `player_captured` stays continuous across it.
- [ ] Add `State.stall_until` (epoch seconds; the stream handler sends nothing
  while `time.time() < stall_until`, then carries on) and `reset()` clears it.
- [ ] Add `POST /test/tuner_stall?seconds=N` (N clamped 1..60) to
  `scripts/apple_test_server.py`, documented in its header comment with the
  other `/test/` routes.
- [ ] Add `TestServer.tunerStall(_ seconds: Int)` in Swift.
- [ ] Run `pytest tests/test_live_scrub_e2e.py -q`; it passes. If the recorder
  does not leave a hole (it restarts the copy instead), report what `/now`
  shows rather than changing `app/`.
- [ ] Commit (public repo): `Test fixtures: the fake tuner can stall mid-stream, so live tests can force a hole`.

### Task 2: Apple shared scrub model, without any bar

**Files:**
- Modify: `clients/apple/Shared/Models.swift` (`OneNowShowing.scrub`, `LiveScrub`)
- Modify: `clients/apple/Shared/PlayerView.swift` (`PlayerController`: `ScrubModel`,
  `wantsScrub`, `refreshNow`, `updateScrub`, `seekProgram`, the 10 s ask)
- Create: `clients/apple/UITests/Shared/LiveScrubUnitTests.swift` (recovered)
- Modify: `clients/apple/CouchElephant.xcodeproj/project.pbxproj` (test file membership)

- [ ] Recover `LiveScrubUnitTests.swift` from `e2da34a^` and add it to the
  project the way it was before (`git show e2da34a -- CouchElephant.xcodeproj`
  shows the removed entries). It fails to build: `LiveScrub` is missing.
- [ ] Recover `LiveScrub` and `OneNowShowing.scrub` into `Models.swift`
  verbatim from `e2da34a^`.
- [ ] Recover into `PlayerController`: `scrubModel`, `scrub`, `scrubAsked`,
  `wantsScrub`, `updateScrub(_:)` (called from the periodic time observer),
  `seekProgram(_:)`, the `&live=1` on `refreshNow`, and the `scrubModel`
  updates in its answer. Do NOT recover `snapped(_:)`, the tvOS
  `timeToSeekAfterUserNavigatedFromTime` delegate, `ScrubModel`'s bar view, or
  any `LiveScrubBar` placement.
- [ ] Ask cadence: iOS live asks `/now` every 10 s (`captured` grows); tvOS
  keeps once a minute plus `updateScrub`'s `isOutside` ask (at most every 3 s).
  Recordings keep once a minute.
- [ ] Add unit tests: an answer for a no-guide channel decodes with
  `fallback == true`; an answer with no `scrub` leaves `scrubModel.scrub` nil;
  `isOutside` triggers at `duration + 2` and `-2` exactly.
- [ ] Build both schemes and run the unit tests in the VM:
  `ios-run 'cd <build folder> && xcodebuild test -scheme CouchElephantPhone -only-testing:CouchElephantUITests/LiveScrubUnitTests ...'`
  under the VM lock. They pass.
- [ ] A quick check that nothing is drawn: launch iPhone live with
  `-playerbar 1` and assert no `liveScrub` element exists (the bar comes in
  Task 4).
- [ ] Commit (Apple repo): `Live scrub model back in the player (no bar yet): the program window and what is recorded, asked every 10 s on iPad and iPhone live`.

### Task 3: Apple TV: program dates on the system bar

Depends on: Task 1, Task 2.

**Files:**
- Modify: `clients/apple/Shared/LiveSession.swift` (`StreamItem.metadata` unchanged for recordings; a new `StreamItem.programMetadata(_ s: LiveScrub) -> [AVMetadataItem]`, tvOS only)
- Modify: `clients/apple/Shared/PlayerView.swift` (apply it when `scrubModel.scrub` changes, tvOS only)
- Create: `clients/apple/UITests/TV/LiveProgramBarTVTests.swift`
- Modify: `clients/apple/CouchElephant.xcodeproj/project.pbxproj`

- [ ] Write the failing tvOS UI tests first (`XCUIRemote` presses; the bar
  comes up with a press of up or select). Read the system bar from one
  snapshot: the `Media Controls` element, `AXElapsedTime` and
  `AXRemainingTime` labels (the prototype's `uitv_ev_m1_tree.txt` shows the
  tree). Tests:
  - `testTheSystemBarSpansTheProgram`: `airingNow("2.1", minutes: 25)`, tune;
    `AXRemainingTime` reads the program's end clock (from the seed's
    `ends_at`, formatted with the simulator's locale), and the scrub needle's
    x is well inside the bar (not at its right end only).
  - `testTheBarMovesToTheNextProgram`: a 2 minute program; after it ends the
    end label changes to the next program's end, within 10 s, while the probe
    shows the same live session still playing.
  - `testWithNoGuideTheBarIsApplesNormalLiveBar`: `noGuide("2.1")`;
    `AXRemainingTime` has no label.
  - `testAJoinedRecordingGetsTheProgramSpan`: `/test/record_now` then tune the
    same channel live; the end label is the program's end.
  - `testScrubbingBackStopsAtWhatIsRecorded`: left x45 from live; the elapsed
    label never reads earlier than the tune; select plays from there; right
    x60 returns to LIVE.
  - `testScrubbingBackPastTheProgramStart`: a 1 minute program so the copy
    begins inside program A; wait into program B; left until the needle stops.
    Assert the picture keeps playing (probe time advances) and the bar's
    window is either B's (stopped at B's start) or A's (re-windowed) within
    5 s. Record which one in the test's output and the task report.
  - `testAMidProgramHoleDoesNotStall`: `tunerStall(12)`; after it, press up,
    go to live; the probe time keeps advancing (no stall). The hole is not
    expected on the bar (accepted limit).
  - `testTheBarsOwnButtonsStillWork`: Go to live, Guide, Multiview, Info,
    Skip ad on the seeded ad-break recording, and Start from beginning on a
    joined recording, each pressed through the bar, each doing its job.
  - `testThereIsOneBar`: in every test above, one `Media Controls` element and
    no `liveScrub` element.
- [ ] Implement `programMetadata`: title
  (`commonIdentifierTitle`), `AVKitMetadataIdentifierExactStartDate` and
  `AVKitMetadataIdentifierExactEndDate` as `NSDate` from `begins_at` and
  `ends_at`, each `extendedLanguageTag = "und"`. Return `[]` when `fallback`.
- [ ] In `PlayerController`, tvOS only: when `scrubModel.scrub`'s
  `(beginsAt, endsAt, title, fallback)` changes, set
  `player.currentItem?.externalMetadata` on the main thread. No item
  replacement, no seek. Recordings never get it (`wantsScrub` false). When the
  item is replaced (`resumeThroughProxy`), set it again on the new item.
- [ ] Verify the served playlists carry `EXT-X-PROGRAM-DATE-TIME` for a live
  session and for a joined recording (curl the 8790 test server). If one does
  not, stop and report (that is a server gap).
- [ ] Check `NowHeader` against the system title line in the screenshot. The
  design sets the title; if the title shows twice (header and system line),
  note it in the report for the owner rather than changing the header.
- [ ] Run the tvOS suite in the VM (lock held): the new tests plus
  `TVTests`, `LiveMenuTVTests`, `MultiviewTVTests`, `ScreenshotTests`. All pass.
- [ ] Screenshots (looked at): live mid-program with labels, paused, after
  the program change, no guide, joined recording, captions on, Skip ad
  contextual action, a recording (unchanged), Multiview (no bar).
- [ ] Commit (Apple repo): `Apple TV: the system bar spans the program on live TV (start and end dates on the live item, renewed when the program changes)`.

### Task 4: iPad and iPhone: the program bar view

Depends on: Task 2.

**Files:**
- Modify: `clients/apple/Shared/PlayerView.swift` (`LiveScrubBar`, recovered, not yet placed in the player)
- Create: `clients/apple/UITests/Shared/LiveScrubBarUnitTests.swift` (pure label and value tests)

- [ ] Recover `ScrubModel` (already back in Task 2) and `LiveScrubBar` from
  `e2da34a^`, iOS only. Change it to be the one bar, not an overlay:
  - always `interactive` on iOS (drag and tap seek, start and end on the
    track); hit area at least 44 pt tall;
  - a "LIVE" mark at the right end of the recorded part when the playhead is
    within 15 s of the live edge (`isNearLiveEdge`), tappable to go live;
  - before any `scrub` (or an older server): span
    `player.currentItem?.seekableTimeRanges.last` with no clock labels, and
    seek within it;
  - while dragging, the playhead follows the finger and the label shows the
    clock time under it; the seek happens on release.
- [ ] VoiceOver: one element, `accessibilityLabel("Program bar")`,
  `accessibilityValue` like "10:04 PM, 6 minutes recorded" (or "4:12 of 9:30
  on this channel" in fallback), `.accessibilityAdjustableAction` stepping
  10 s through `seekProgram`. Keep the machine-readable `said(_:_:)` text for
  the tests in a DEBUG-only `accessibilityHint` or in the `TestProbe`, so
  `ScrubReading` keeps working; update `ScrubReading`'s reader if it moves.
- [ ] Unit tests (written first): the VoiceOver value for a normal, a
  fallback and a no-scrub bar; the clock labels; the step clamps at the first
  recorded second and at live.
- [ ] Build both schemes; unit tests pass in the VM.
- [ ] Commit (Apple repo): `iPad and iPhone: the program bar view, ready to replace the player's own bar on live`.

### Task 5: iPad and iPhone: one control layer on live

Depends on: Task 4.

**Files:**
- Modify: `clients/apple/Shared/PlayerView.swift` (`SystemPlayer` and `PlayerScreen`, iOS)
- Create: `clients/apple/UITests/Phone/LiveControlsTests.swift`
- Recover and update: `clients/apple/UITests/Phone/LiveScrubTests.swift`
- Modify: `clients/apple/CouchElephant.xcodeproj/project.pbxproj`

- [ ] Recover `LiveScrubTests.swift` from `e2da34a^` and update it for one
  bar: it now also asserts no system scrubber exists on live (the system
  slider and its "skip to live" button are absent from the tree), and
  `testABrushOffTheBarDoesNotSeek` checks the bar is the bottom control.
- [ ] Write failing `LiveControlsTests` (iPhone and iPad), all by taps:
  - controls show on a tap at 30% height, hide 3.5 s later while playing, stay
    while paused, and a tap on any of our controls keeps them up;
  - play/pause, back 10 s, forward 10 s (forward stops at live);
  - info, Guide, Multiview, Live, and From start on a joined recording, each
    tapped and doing its job; Skip ad on the ad-break recording joined live
    sits above the bar (frames do not overlap) and skips;
  - swipe up and swipe down still open the guide; with the guide up the layer
    is hidden;
  - a recording opened from Recordings still shows Apple's controls and no
    `liveScrub` (Global Constraint 2);
  - `testThereIsOneBar` on live: exactly one `liveScrub`, no system slider.
- [ ] Implement, iOS only, when `controller.wantsScrub` (make it internal):
  - `vc.showsPlaybackControls = false` on live, decided once in
    `makeUIViewController`;
  - one `LiveControls` SwiftUI layer in `PlayerScreen` replacing today's
    floating button row on live: top row (Close, PiP placeholder, AirPlay
    placeholder, then info, Guide, Multiview, From start, Live), center
    (back 10, play/pause, forward 10), bottom (`LiveScrubBar`, media menu
    placeholder). Placeholders are filled in Task 6. On recordings the
    existing button row stays exactly as it is.
  - Close does what Apple's Done did (the existing dismissal path).
  - show and hide on `barVisible` with the existing `showBar`,
    `hideLater` and `screenTapped`; on live, `tapped(_:)` treats taps on our
    layer as on-controls (the layer takes its own taps; the picture's tap
    recognizer only sees taps outside it);
  - with `UIAccessibility.isVoiceOverRunning` the layer does not auto-hide;
    listen for `voiceOverStatusDidChangeNotification`;
  - Skip ad moves above the bar on live.
- [ ] Run the iPhone and iPad suites in the VM (lock held), including
  `PhoneTests`, `LiveMenuTests`, `MultiviewTests`, `ScreenshotTests`. All pass.
  `testThePlayerButtonsDoNotCoverThePlayersOwn` keeps checking recordings and
  gains a live variant that checks our controls do not overlap each other.
- [ ] Screenshots (looked at), iPhone and iPad: live controls up, paused,
  after the program change, no guide, joined recording, Skip ad, guide open,
  a recording (Apple's controls, unchanged).
- [ ] Commit (Apple repo): `iPad and iPhone live TV: one bar of ours in place of the player's controls (play, skip, the program bar and the overlay buttons in one layer)`.

### Task 6: iPad and iPhone: Picture in Picture, AirPlay, subtitles and audio

Depends on: Task 5.

**Files:**
- Modify: `clients/apple/Shared/PlayerView.swift` (iOS live host and the three controls)
- Create: `clients/apple/UITests/Phone/LiveSystemControlsTests.swift`

- [ ] Write failing tests (taps): the subtitles and audio menu opens, lists
  Off and the stream's caption track, choosing it turns captions on (the
  probe or `captionsOn` says so) and the choice carries to the next video;
  the AirPlay button exists and opens the route picker; the PiP button
  starts Picture in Picture (`pipActive` in the probe) and the restore button
  brings the player back; with Background play on, putting the app away
  starts PiP on its own (the existing test for this, run on live).
- [ ] Picture in Picture: on live only, host the picture on an
  `AVPlayerLayer` view (Multiview's `PlayerLayerView` pattern in
  `Shared/Multiview.swift`) inside the `SystemPlayer` slot instead of
  `AVPlayerViewController`, with an `AVPictureInPictureController(playerLayer:)`.
  Port the live parts of the coordinator to it: the tap and swipe
  recognizers, `watchApp` (detach the layer's player when put away without
  PiP, reattach on return), and the PiP delegate mapped to `pipActive`,
  `pipStopped()` and the restore handler.
  `canStartPictureInPictureAutomaticallyFromInline = PlayerController.backgroundPlay`.
  The PiP button is hidden when `AVPictureInPictureController.isPictureInPictureSupported()` is false.
- [ ] AirPlay: `AVRoutePickerView` wrapped in `UIViewRepresentable`, tinted
  white, `prioritizesVideoDevices = true`.
- [ ] Subtitles and audio: a `Menu` built from the controller's `legible` and
  `audible` groups (load them with `loadMediaSelectionGroup` as today), with a
  checkmark on the current option; choosing a legible option goes through the
  existing caption path so `captionsKey` is saved.
- [ ] Now Playing: on live the system writer is gone, so the controller writes
  Now Playing and the remote commands on live always (not only with
  Background play on). Lock screen play and pause work.
- [ ] Run the iPhone and iPad suites in the VM (lock held). All pass.
- [ ] Screenshots (looked at): the media menu open, captions on (captions do
  not sit on the bar), VoiceOver on with the layer up (`XCUIDevice` cannot
  turn on VoiceOver; launch with a DEBUG argument that makes the controller
  treat VoiceOver as running, and say so in the test).
- [ ] Commit (Apple repo): `iPad and iPhone live TV: Picture in Picture, AirPlay and the subtitle and audio menu in our controls`.

### Task 7: Web: one control row on live

Depends on: Task 1.

**Files:**
- Modify: `app/static/js/player.js`
- Modify: `app/static/css/app.css`
- Modify: `tests/ui/test_player_guide.py`

- [ ] Rewrite `test_live_tv_shows_one_scrub_bar_the_players_own` (it now
  asserts the opposite of today: on live `video.controls` is false and there
  is exactly one `[role=slider]` program bar; on a recording `controls` is
  true and there is no program bar). Recover the five removed bar tests from
  `bf8466b^` and add, all clicking or keying through the page:
  - play/pause button and Space/K; mute button, volume slider and M;
    fullscreen button and F (the row is inside the fullscreen element);
    captions button and C; audio menu when hls.js lists two tracks (route a
    two-track master playlist);
  - Left/Right step 10 s, Home goes to the first recorded second, End to
    live; `aria-valuetext` reads clock time and minutes recorded;
  - a click in a hole goes to the nearest recorded edge (routed `scrub` with
    two slices);
  - the program changes: a routed `/now` answer with a new window
    re-windows the bar, same session;
  - no `scrub` in the answer: the bar spans `video.seekable`;
  - Tab reaches every control in order with a visible focus ring;
  - From the start, Live and Skip ad still work on live.
- [ ] Recover from `bf8466b^`: `scrub`, `scrubAsked`, `liveTune`,
  `programPosition`, `drawScrub`, `seekProgram`, `scrubSeek`, the 10 s `/now`
  on live, the `.tvscrub*` CSS and `--scrub-held` in both themes.
- [ ] Turn it into the one row: on `open(r, at)` with `liveTune`, remove the
  `controls` attribute; build the row (`#tvscrub`) with play/pause, the bar,
  the clock labels, mute, volume, captions (move `#tvpcc` into the row on
  live and back to the header on recordings), audio (hidden with one track),
  and fullscreen. On a recording, the row is hidden and `controls` is set
  again; `stop()` resets both.
- [ ] Keys go through the existing `document` keydown handler, only while
  the player is open on live and focus is not in a text field.
- [ ] Run `pytest tests/ui/test_player_guide.py -q` (the Playwright suite
  against the Docker server, as CI does). Then the whole UI suite. All pass.
- [ ] Screenshots (looked at), desktop and phone width, light and dark: live
  mid-program, paused, after the program change, no guide, joined recording,
  captions on, Skip ad, audio menu open, fullscreen, a recording (native
  controls), Multiview if the web has it (no bar).
- [ ] Commit (public repo): `Web live TV: one control row of ours in place of the native bar (the program bar, play, volume, captions, audio and fullscreen)`.

### Task 8: One-bar screenshot matrix, every platform

Depends on: Tasks 3, 6, 7.

**Files:**
- Modify: `clients/apple/UITests/TV/ScreenshotTests.swift`
- Modify: `clients/apple/UITests/Phone/ScreenshotTests.swift`
- Create: `tests/ui/test_player_one_bar.py`

- [ ] Add one test per player state from the spec's "Done looks like" list
  (12 states, the ones that apply per platform), on Apple TV, iPhone, iPad
  and web. Each test reaches the state by clicking or pressing, attaches a
  screenshot, and asserts the bar count from the accessibility tree:
  tvOS one `Media Controls` and no `liveScrub`; iOS live one `liveScrub` and
  no system slider; web live one program `[role=slider]` and
  `video.controls === false`; recordings the platform's own controls and no
  program bar; Multiview no bar.
- [ ] Run all suites once more from a freshly restarted test server: tvOS,
  iPhone, iPad (VM lock held, one at a time) and the web UI suite.
- [ ] Export the Apple attachments (`xcresulttool export attachments`), tile
  them with ffmpeg per platform, and LOOK at every tile. Count the bars by
  eye. Write a short table (state x platform: one bar yes/no, notes) into the
  task report. Any "no" fails the task.
- [ ] Commit (each repo): `One-bar screenshot checks for every live player state`.

### Task 9: Docs

Depends on: Task 8.

**Files:**
- Modify: `docs/API.md` (the `/now` row: which clients read which fields; tvOS reads `begins_at`, `ends_at`, `title`, `fallback`)
- Modify: `docs/PENDING.md` (remove the 1.5.62 "tvOS remote scrub snap" item; add the accepted limits and the "scrubbing before the start" result from Task 3)
- Modify: `CHANGELOG.md` (a 1.5.64 entry, plain words)
- Modify: the wiki pages that describe the live player (search the repo's wiki folder for "scrub" and "live TV")

- [ ] Write the entries. CHANGELOG 1.5.64 "Changed": live TV's one bar now
  spans the program on now on Apple TV, iPad, iPhone and the web, shows
  what is recorded, and moves on when the program ends; recordings unchanged.
- [ ] Run the wiki and US-spelling tests (`pytest tests/test_conventions.py -q` and the wiki checks CI runs). Pass.
- [ ] Commit (public repo): `Docs: live TV's one bar (API, pending, changelog, wiki)`.

### Task 10: Release 1.5.64 (TV 49, phone 39)

Depends on: Task 9, and a final flagship whole-branch review of both repos
with every finding fixed.

- [ ] Final review: a flagship reviewer reads both diffs since `v1.5.63` and
  the Task 8 screenshot table, and checks the Global Constraints, most of all
  one bar and recordings unchanged. Fix real findings; re-review.
- [ ] Versions: `app/version.py` `VERSION = "1.5.64"`; `CHANGELOG.md` dated;
  `docs/PENDING.md`, `docs/API.md`, `docs/DATA.md` version mentions; Apple
  `MARKETING_VERSION = 1.5.64` in every target, `CURRENT_PROJECT_VERSION`
  48 -> 49 for TV and TopShelf, 38 -> 39 for phone (patch bump only).
- [ ] Full verification: Docker server tests and the Playwright UI suite,
  wiki/US-spelling tests, Apple tvOS, iPhone and iPad suites (VM lock held).
- [ ] Commit both repos: `Release 1.5.64` (public) and
  `1.5.64 (TV 49, phone 39)` (Apple). No AI attribution lines.
- [ ] Tag `v1.5.64`, push both repos, watch GitHub Actions with single
  `gh run list` checks every 2 to 5 minutes (CI, Installers, Release, Site).
- [ ] Deploy `ghcr.io/beamflash/couchelephant:1.5.64` to production on
  mightymouse when no recording is active or due within 30 minutes.
- [ ] TestFlight: upload TV 49 and phone 39 from the VM; confirm both
  `VALID`.
- [ ] Ask the owner for the real-device check: Apple TV (Siri Remote swipe
  scrub, labels, program change) and an iPhone (our controls, PiP, AirPlay).
- [ ] `leftovers.py scan` clean, VM lock removed, test servers stopped if
  this session started them (cpdd).
