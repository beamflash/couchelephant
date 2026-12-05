# Apple TV Test Notes (1.5.60) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the three bugs the owner found testing multiview on his Apple TV (multiview missing from the first overlay, no ring on "Add a channel", the guide hold-down loop) and ship the eight features from his notes (one Multiview button, "Add to a new multiview session", auto-hiding controls, saved layouts, Record from a tile, Focus view, subtitles on other tiles, Search Filters) as release 1.5.60.

**Architecture:** The guide grid is rebuilt around one `GuideCursor` (channel number, time, column) with a single UIKit input view as the grid's only focusable element, a pure `step` function, one scroll driver and a store window that never moves the cursor. Multiview gets a ring style shared by every non-tile control, a chrome idle timer, a Focus view layout from a pure `focusFrames`, a captions rule from a pure `wantsCaptions`, and a profile menu backed by four new household-wide server routes. The server gains one table (`multiview_layouts`), four layout routes and one live record route; nothing else on the server changes.

**Tech Stack:** Python 3.12 / FastAPI / SQLite, pytest + Playwright (`scripts/test.sh`, Docker); Swift / SwiftUI / UIKit / AVFoundation, XCUITest and unit bundles in the funtimes macOS VM (`ios-run`, skill apple-mac-deploy).

**Spec:** `docs/specs/2026-12-05-tv-test-notes.md` (read all of it, section 9 is the owner's final answer). Context: `docs/specs/2026-11-29-multiview.md`, `docs/plans/2026-12-02-multiview.md`, `docs/specs/2026-12-04-large-guide-filters.md`. Owner's own words: `docs/PENDING.md`, section "Apple TV test notes (owner, 2026-12-05)".

## Before you start

- [ ] Check usage: `usage5h` and `usage7d`. At 92% or more on either, stop and tell the owner.
- [ ] Read the spec in full, then "Rulings on the spec" below.
- [ ] Work on `main` in both repos (`~/gitrepos/couchelephant` at a5e21b8 or later, `clients/apple` at fec1710 or later). No branches or worktrees unless the owner asks. `git pull --rebase` (and `git -C clients/apple pull --rebase`) before every push.
- [ ] Line numbers in the spec are as of 1.5.59 and drift; find every place by its symbol name.
- [ ] No AI attribution in any commit, tag or release: no Co-Authored-By line, no "Generated with" line.

## Rulings on the spec

1. **3.3 is in scope.** The spec's non-goal line "Fixing or diagnosing the guide hold-down loop here (3.3 is a placeholder)" predates the 3.3 design section and the owner's approval of the whole spec. The design in 3.3 is built here, first.
2. **3.1 and 4.1 split along one line.** Task 7 (3.1) adds the **Multiview** transport bar item and removes the `barHasHidden` gate so the item is on the first bar; it opens today's `LiveMenu` unchanged. Task 9 (4.1) rewrites that menu and removes `LiveActionsRow`, `liveRow`, `upPressed` and the second dialog.
3. **"Start new multiview session" (section 9, final):** the playing channel stays as tile 1, the guide opens in pick mode for tile 2, nothing stops. The spec's 4.1 text "pick the first channel" is read as "pick the first channel to add".
4. **Lineup position** means the channel's index in the full lineup sorted by `PagedGuideModel.cursorKey(for:)` order (major, minor, number). The app's trace logs channel numbers; tests turn them into positions from the test server's full lineup (`TestServer.bigGuideNumbers()`), never from the app's loaded rows.
5. **The 4.4 profile button is the 4.3 menu.** One control, id `multiviewProfile`.
6. **Older server:** a 404 from any layout route or from `/api/tv/live/{id}/record` shows "Update the CouchElephant server to use this" in the multiview message line. The test server gets a switch to answer 404 on those routes so this is clicked, not assumed.
7. **Captions in tests** come from a test-server stream with a CEA-608 track. Before writing Task 18's tests, find what the existing multiview captions test uses (`MultiviewTVTests`, `testCaptions*`, and `scripts/format_matrix.py` for how a 608 track is made); reuse it, do not make a new stream type.
8. **iPad/iPhone/web for 3.3 is "check", not rebuild:** `Phone/GuideView.swift` and the web guide have no focus engine and are not rewritten; their existing hold and scroll tests run as regression in Task 6.

## Global Constraints

- The server is free and MIT: no unlock or purchase check anywhere in `app/` (`tests/test_no_unlock_check.py`), no `multiview` route or flag beyond the layouts table. Nothing implies Plex is required; every new route works with no Plex.
- US spelling (`tests/test_us_spelling.py`); no em dash and no emoji in code, comments, UI text, docs or commits.
- Patch bump only: `app/version.py` 1.5.59 -> 1.5.60.
- iPhone never offers multiview (`Hub.multiviewOffered`); iPhone gets 4.8 only.
- Values from the spec: chrome idle 5 s (`MultiviewRules.chromeIdle`), fade 0.25 s; layout name 1 to 40 characters after trim, unique case-insensitive; 2 to 9 channels per layout; at most 30 layouts ("Delete one first"); default name "Multiview N"; Focus view featured tile asks 720, small tiles 360, size switch after the view holds 3 s; ring 6 pt accent on tvOS; message line 6 s; Search Filters server debounce 250 ms.
- Copy, exact: "Multiview"; "Resume previous multiview session ({n} channels)"; "Start new multiview session"; "Cancel"; "Add to a new multiview session"; "Multiview sessions" (profile button label); "Save this multiview..."; "{name}, {n} channels"; "Replace \"{name}\"?" with **Replace** / **Cancel**; "Delete \"{name}\"?"; **Rename**, **Delete**; "Replace the {n} channels playing now?"; "Started {k} of {n}. No free tuner for {vcn}."; "Delete one first"; **Record**; "Recording" (disabled); "Recording {title}."; "No guide data for this channel right now, so there is nothing to record."; "This is already set to record."; **Focus view**, **Return to regular view**; "Subtitles on other tiles" with **Always**, **Never**, **Only when I have subtitles on**; "Search Filters"; "No matching filters"; "Update the CouchElephant server to use this".
- Accessibility ids: `multiviewProfile`, `addTile`, `tileRec-N`, `filterNoMatches`, `playerMultiview` (iPad, kept); probe words `ring <id>`, `chrome shown|hidden`, `view regular|focus featured N`.
- Debug launch arguments: `-MultiviewChromeIdle <s>`, `-MultiviewCap <n>` (exists), `-uitesting YES` (exists).
- Commits name their paths: `git add <files>` then `git commit <paths> -m "..."`. Never `git add -A` or `git commit -a`. Apple commits use `git -C clients/apple`.
- Server/web tests run in Docker: `scripts/test.sh --unit -k <name>`, `scripts/test.sh --ui -k <name>`, full `scripts/test.sh`. Never in the production container.
- Apple builds and tests run in the funtimes VM only (`ios-run`, skill apple-mac-deploy; `clients/apple/README.md` "Test it" for the `xcodebuild test` lines, add `-only-testing:<Target>/<Class>/<test>`) against `scripts/apple_test_server.sh` on port 8790. Apple UI tests CLICK the UI: Siri Remote through `XCUIRemote` on the Apple TV simulator, taps on the iPad simulator (`iPad Pro 13-inch (M5)`), iPhone simulator only for 4.8. Web UI tests are Playwright (`tests/ui/`). Run one `xcodebuild test` at a time on the VM; parallel Apple tasks take turns.
- New Swift files go into the right targets in `CouchElephant.xcodeproj/project.pbxproj`; pure files (`GuideCursor.swift`) also into both UI test bundles, as `MultiviewRules.swift` is. Two tasks that add files never run at the same time (pbxproj).
- Public repo: no host names, LAN addresses or people's names in code, tests or docs.

## Review Focus

1. **The window changes under a hold.** A held Down crosses a `loadNextPage`, a 60-row eviction and the 5-minute reload in one press, and the filter changes while the cursor sits on a channel that leaves. Expected: lineup position never decreases during the hold; the step queues rather than jumps; a removed channel resets to the nearest remaining channel by lineup order. Pinned in Task 4 (`testEvictionNeverDropsRowsNearTheCursor`, `testReloadKeepsTheCursor`, `testFilterRemovingTheCursorChannelResetsToNearest`) and Task 6 (`testHoldDownAcrossAReloadStaysMonotonic`).
2. **Layout names a person types.** "Game Night" then "game night", a name of spaces, a name with quotes or accented letters, and exactly 40 vs 41 characters. Expected: case-insensitive 409, spaces-only refused, quotes and Unicode round-trip, 40 accepted. Pinned in Task 11 (`test_layout_name_edges`).
3. **Loading a saved layout that no longer fits.** Channels gone from the lineup, more channels than this device's cap, and tuners running out midway. Expected: gone channels dropped, first `cap` loaded with a line saying so, "Started k of n. No free tuner for X.", ring and featured restored only when those tiles started. Pinned in Task 15 (`testLoadingALayoutWithAGoneChannelAndTooFewTuners`).
4. **Record at a program boundary and on a channel with no guide.** The program changes while the tile menu is open, and Record on the No guide channel. Expected: the server records whatever is on at the call, and the No guide channel answers the exact "No guide data..." sentence. Pinned in Task 12 (`test_record_resolves_the_airing_at_call_time`, `test_record_with_no_guide_row_says_so`).
5. **Focus view meets a failed or removed tile.** The featured tile fails, the ring tile is removed while in Focus view, and the auto-hide timer fires while a tile menu is open. Expected: a failed featured tile keeps its Try again / Remove buttons visible; removing the featured tile returns to regular view with sound on exactly one tile; the chrome stays shown while a menu is open. Pinned in Task 17 (`testAFailedFeaturedTileKeepsItsButtons`, `testRemovingTheFeaturedTileReturnsToRegular`) and Task 14 (`testAnOpenMenuKeepsTheControlsShown`).

## Parallel lanes

| Lane | Tasks | Runs on | Touches (owned files) |
|---|---|---|---|
| S (server) | 1, then 11, then 12 | Docker (`scripts/test.sh`) | `scripts/apple_test_server.py`, `tests/fake_bigguide.py`, `app/db.py`, `app/routes/tv.py`, `tests/test_multiview_layouts.py`, `tests/test_live_record.py` |
| G (guide) | 2, 3, 4, 5, 6, then 10 | funtimes VM | `TV/GuideView.swift`, `Shared/GuideStore.swift`, new `Shared/GuideCursor.swift`, new `TV/GuideInputView.swift`, `UITests/TV/GuideCursorTests.swift`, new `UITests/TV/GuideHoldTests.swift`, `UITests/Shared/GuideStoreUnitTests.swift`, new `UITests/Shared/GuideCursorUnitTests.swift`, `Phone/GuideView.swift` (Task 10 only) |
| R (rules) | 13 | funtimes VM (unit bundle) | `Shared/MultiviewRules.swift`, `UITests/Shared/MultiviewRulesUnitTests.swift` |
| F (filters) | 19 | VM + Docker | `TV/GuideFilterBar.swift`, `Phone/GuideFilterBar.swift`, `UITests/TV/TVTests.swift`, `UITests/Phone/PhoneTests.swift`, `tests/ui/test_guide_large.py` |
| M (multiview) | 8, then 14, 15, 16, 17, 18 | funtimes VM | `Shared/MultiviewScreen.swift`, `Shared/Multiview.swift`, `Shared/SettingsView.swift`, `Shared/LiveSession.swift`, new `Shared/MultiviewLayoutsClient.swift`, `UITests/TV/MultiviewTVTests.swift`, `UITests/Phone/MultiviewTests.swift`, `UITests/Shared/MultiviewSupport.swift` |
| P (player) | 7, then 9 | funtimes VM | `Shared/PlayerView.swift`, `Shared/Hub.swift`, new `UITests/TV/LiveMenuTVTests.swift`, new `UITests/Phone/LiveMenuTests.swift` |

Start order and gates:

- **Wave 1, at once:** S (Task 1 first), R (Task 13), F (Task 19), and G once Task 1 is committed (Task 2 needs `/test/bigguide`).
- **Wave 2, after Task 6:** P (Task 7) and M (Task 8) in parallel. G continues with Task 10 after Tasks 6, 12 and 19 (Task 10's tests go in `TVTests.swift`/`PhoneTests.swift`, owned by F until it ends, and it may touch `scripts/apple_test_server.py`, owned by S).
- **Gates inside M:** Task 14 needs Tasks 8 and 13; Task 15 needs Tasks 9, 11 and 14 (it edits `Hub.swift`, owned by P); Task 16 needs Task 12; Task 17 needs Task 13; Task 18 needs Task 13. Task 9 needs Task 7 and Task 8 (it edits the old `liveMenu-*` ids in `MultiviewTVTests.swift`, so it runs between M tasks, not during one).
- **pbxproj:** Tasks 2, 3, 5, 7 and 15 add files. Lane G's 2, 3, 5 are sequential; Task 7 runs after Task 6; Task 15 runs after Task 7. So no two file-adding tasks overlap.
- Task 20 (release) runs last, after every other task.

---

## Part 1: the guide cursor (3.3)

### Task 1: Test server large-guide mode [server, lane S]

**Files:**
- Create: `tests/fake_bigguide.py`, `tests/test_fake_bigguide.py`
- Modify: `scripts/apple_test_server.py` (new routes next to `_mv_reset`), `clients/apple/UITests/Shared/TestServer.swift` (helpers)

**Interfaces:**
- `tests/fake_bigguide.py`: `big_lineup(n: int, seed: int = 7) -> list[dict]` gives `n` channels with real-looking numbers (majors 2 to 999, some with minors .1 to .4, sorted by `app.guides.index.parse_vcn`), names, and per channel a day of programs with uneven lengths (15, 30, 45, 60, 90, 120, 180 minutes, seeded) starting before now; `install(conn, n: int) -> None` writes them as channels and airings the paged `/api/tv/guide` serves (shown, `source_kind` antenna, materialized columns and FTS rebuilt through `app.guides.index`).
- Test server: `POST /test/bigguide?n=2000` installs the lineup (replacing the demo lineup's guide rows; the `_cursor_rows` middleware stays off while it is on); `GET /test/bigguide` -> `{"numbers": [...]}` in lineup order; `POST /test/bigguide/off` restores the demo lineup.
- `TestServer.bigGuide(_ n: Int)`, `TestServer.bigGuideNumbers() -> [String]`, `TestServer.bigGuideOff()`.

- [ ] **Step 1: Write the failing tests** in `tests/test_fake_bigguide.py`: `test_big_lineup_is_sorted_and_unique` (2000 numbers, sorted by `parse_vcn`, no duplicates), `test_program_lengths_are_uneven` (at least 5 distinct lengths in the first 50 rows, every row covers now), `test_paged_guide_pages_past_the_first_window` (after `install(conn, 2000)`, `GET /api/tv/guide?paged=1&limit=60` returns 60 rows and a `next_cursor`; following it 4 times reaches row 240 with no gaps or repeats; `direction=around` with an anchor at position 30 returns `has_prev` true).
- [ ] **Step 2: Run** `scripts/test.sh --unit -k fake_bigguide`. Expected: FAIL (`ModuleNotFoundError: tests.fake_bigguide`).
- [ ] **Step 3: Implement** the module, the three test-server routes and the Swift helpers.
- [ ] **Step 4: Run** `scripts/test.sh --unit -k fake_bigguide`. Expected: PASS. Then start `scripts/apple_test_server.sh`, `curl -X POST :8790/test/bigguide?n=2000`, and check `GET /api/tv/guide?paged=1&limit=60` pages as in the test.
- [ ] **Step 5: Commit** main repo `tests/fake_bigguide.py tests/test_fake_bigguide.py scripts/apple_test_server.py`: `Apple test server: a 2000-channel guide with uneven programs`; `git -C clients/apple` `UITests/Shared/TestServer.swift`: `UI tests: big guide helpers`.

### Task 2: Lineup-position trace and the failing hold tests [Apple, lane G]

**Files:**
- Create: `clients/apple/UITests/TV/GuideHoldTests.swift` (TV UI test target)
- Modify: `clients/apple/TV/GuideView.swift` (trace only: `GuideGrid`'s `ups`/`downs` and `lastRow` compare channel order, not row index), `clients/apple/CouchElephant.xcodeproj/project.pbxproj`

**Interfaces:**
- Trace on `guideTimes` (unchanged words, `-uitesting YES` only): `trail` entries are channel numbers with box index (`"51.1/1"`, as `short()` gives today); `ups` and `downs` count moves whose channel sorts before / after the previous one by `PagedGuideModel.cursorKey(for:)` order. New word `at <vcn>` (the focused box's channel, `-` outside the grid).
- In `GuideHoldTests`: `lineupPosition(_ vcn: String) -> Int` from `TestServer.bigGuideNumbers()`; `positions(_ trail: [String]) -> [Int]`.

- [ ] **Step 1: Write the failing tests** (all start with `TestServer.bigGuide(2000)`, end with `bigGuideOff()`):
  - `testOverlayHoldDownFromAProgramIsMonotonic`: `-watch <number at position 30>`, open the overlay guide with Down, Right onto a program, `remote.press(.down, forDuration: 12)`, wait 1.5 s. Assert every trail position is >= the one before, end position >= start + 120, `at` is a program box, then one Down moves exactly +1 position and one Up exactly -1.
  - `testMainGuideHoldDownFromAProgramIsMonotonic`: the same from the main guide's grid.
  - `testMainGuideHoldDownFromTheChannelColumnIsMonotonic`: the control case, same assertions from a channel box.
  - `testHoldUpLeftAndRightStayInTheirWay`: hold Up 6 s from position 200 (positions never increase), hold Right 6 s (channel never changes, time never decreases), hold Left 6 s (channel never changes).
  - `testHoldAfterQuickJumpIsMonotonic`: Quick-Jump to a number at position 900, then hold Down 8 s with the same assertions.
- [ ] **Step 2: Change the trace** in `GuideView.swift` as in Interfaces. Nothing else in the file.
- [ ] **Step 3: Run** `GuideHoldTests` on the Apple TV simulator in the VM. Expected: FAIL, at least the two program-cell tests, with trails showing a position decrease (the owner's loop). Save the failing trails in the commit message body.
- [ ] **Step 4: Run** `GuideCursorTests` to show the trace change broke nothing. Expected: same results as before the change.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Guide: trace by lineup order, and hold tests that show the loop`.

### Task 3: GuideCursor and the pure step [Apple, lane G]

**Files:**
- Create: `clients/apple/Shared/GuideCursor.swift` (TV target and both UI test bundles), `clients/apple/UITests/Shared/GuideCursorUnitTests.swift`
- Modify: `project.pbxproj`

**Interfaces:**
- `struct GuideCursor: Equatable { var vcn: String; var time: Int; var column: Column; enum Column { case channel, program } }`.
- `protocol GuideLineup { func order(of vcn: String) -> Int?; func vcn(at order: Int) -> String?; func isLoaded(_ vcn: String) -> Bool; var first: String? { get }; var last: String? { get }; func boxes(_ vcn: String) -> [GuideBox] }` where `struct GuideBox: Equatable { let id: String; let start: Int; let end: Int; let noGuide: Bool }`.
- `enum GuideStep: Equatable { case moved(GuideCursor), queued(GuideCursor), exitUp, stay }`.
- `enum GuideCursorMath { static func step(_ c: GuideCursor, _ dir: MoveCommandDirection, _ lineup: GuideLineup, visibleStart: Int, visibleEnd: Int) -> GuideStep; static func box(for c: GuideCursor, in lineup: GuideLineup) -> GuideBox? }`. `box` is the program on at `time`, else the next, else the last, else the No guide box. Up/Down keep `time`, never go the other way, Up from the first channel is `exitUp`, Down from the last is `stay`, a target row not loaded is `queued` with the target cursor. Left/Right stay in the row, set `time` to the new box's start clamped to `visibleStart...visibleEnd`; Left from the first box goes to `.channel`; Right from `.channel` goes to the box at `visibleStart`.
- `struct ArrayLineup: GuideLineup` (test and preview helper in the same file).

- [ ] **Step 1: Write the failing unit tests:** `testDownKeepsTimeAcrossUnevenWidths`, `testDownNeverGoesUp` (1000 random steps on a 2000-row seeded lineup: order strictly +1 or `stay`), `testUpFromFirstRowExits`, `testDownIntoAnUnloadedRowQueues`, `testLeftRightStayInTheRow`, `testRightFromChannelLandsAtTheVisibleStart`, `testBoxFallsBackToNextThenLastThenNoGuide`, `testFillerAndGapsNeedNoSpecialCase`.
- [ ] **Step 2: Run** `GuideCursorUnitTests` in the VM. Expected: FAIL (no `GuideCursor`).
- [ ] **Step 3: Implement** `GuideCursor.swift`.
- [ ] **Step 4: Run** `GuideCursorUnitTests`. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Guide: one cursor and a pure step`.

### Task 4: A store window that never moves the cursor [Apple, lane G]

**Files:**
- Modify: `clients/apple/Shared/GuideStore.swift` (`PagedGuideModel`: `applyVerticalPage`, `loadNextPage`, `loadPrevPage`, `jump(vcn:)`, `jump(position:)`, `applyFilter`, the 5-minute reload), `clients/apple/UITests/Shared/GuideStoreUnitTests.swift`

**Interfaces:**
- `PagedGuideModel` conforms to `GuideLineup` over its loaded rows plus known order.
- `@Published private(set) var cursor: GuideCursor?`; `func setCursor(vcn: String, time: Int) async` (the only way Quick-Jump, the Day bar and Jump move it: loads a window around `vcn` if needed, then sets it); `func ensureLoaded(around vcn: String) async` (pages so at least 30 rows on each side are loaded when they exist).
- `applyVerticalPage(current:incoming:direction:maxChannels:pageSize:keep:)` gains `keep: String?`: eviction never drops rows within 30 of `keep`; if it cannot evict without that, the window grows past `maxChannels` (temporarily) rather than drop them.
- After `applyFilter`, if `cursor.vcn` is gone, `cursor` becomes the nearest remaining channel by lineup order (prefer the next, else the previous), `time` kept.

- [ ] **Step 1: Write the failing unit tests:** `testEvictionNeverDropsRowsNearTheCursor`, `testPagingInOrOutLeavesTheCursorAlone` (cursor equal before and after `after` and `before` pages), `testReloadKeepsTheCursor`, `testFilterRemovingTheCursorChannelResetsToNearest`, `testSetCursorLoadsAroundAFarChannel` (fake transport; cursor on the asked vcn with 30 rows loaded each side).
- [ ] **Step 2: Run** `GuideStoreUnitTests`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `GuideStoreUnitTests` (all, old ones unchanged). Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Guide store: the window follows the cursor and never moves it`.

### Task 5: The grid has one focusable element [Apple, lane G]

**Files:**
- Create: `clients/apple/TV/GuideInputView.swift` (TV target)
- Modify: `clients/apple/TV/GuideView.swift` (`GuideGrid`, `GuideRow`, `GuideCell`, `GuideCellStyle`; delete `GuideAim`, `GuideScrollShot`, `GuideScrollDriver`, `GuideScrollDriver18`, `reachable()`, `neighbour(of:_:)`, `followed()`, the `land` fallback, `held`, `pending`, `holdWay`, `letGoWay`, `consume`, `lastEngine`, `holdFrom`, `lastEscape`), `project.pbxproj`

**Interfaces:**
- `GuideInputView: UIViewRepresentable` around `GuideInputUIView: UIView` (`canBecomeFocused` true, draws nothing). Callbacks: `onStep(MoveCommandDirection)`, `onSelect()`, `onLongSelect()`, `onPlayPause()`, `onMenu() -> Bool` (true = handled). `pressesBegan`/`pressesEnded` for arrows, select and play/pause; a `UIPanGestureRecognizer` for swipes (one step per 1/6 of the view's height or width). A held arrow: one step at press, then repeats from its own `Timer` after 0.4 s at 8/s, rising to 20/s after 2 s, 40/s after 4 s; stops at `pressesEnded`/`pressesCancelled`. A tap after a hold is one new step.
- `GuideGrid` draws rows virtually from `store.cursor` (like `GuideChannels`, a plain `VStack` positioned from a computed offset, no `ScrollView`): the viewport keeps the cursor's row visible with one row to spare and the cursor's time visible. The cursor's box draws the focus look (`GuideCellStyle`'s focused look moved into a `focused: Bool` parameter).
- Cells keep their accessibility ids (`program-<id>`, `channel-<vcn>`, `noGuide-<vcn>`) as non-focusable elements; the input view's `accessibilityValue` is the cursor box's id, and the cursor's cell has the `.isSelected` trait so `GuideCursorTests.focused(_:)` can be pointed at it (update its helper to read the input view's value; no test's assertions change).
- Select opens what the box opens today; long press opens `ProgramMenu` for the cursor's box.

- [ ] **Step 1: Run** `GuideHoldTests` and `GuideCursorTests` once to record today's result.
- [ ] **Step 2: Implement** the input view and the grid as above for the main guide (overlay and picker still compile; they get their exits in Task 6).
- [ ] **Step 3: Run** `GuideCursorUnitTests`, `GuideStoreUnitTests`, `GuideHoldTests` (main guide tests), `GuideCursorTests`, `TVTests`. Expected: `testMainGuideHoldDown*`, `testHoldUpLeftAndRightStayInTheirWay`, `testHoldAfterQuickJumpIsMonotonic` and every `GuideCursorTests` test PASS; trace `fixes` and `deadends` read 0.
- [ ] **Step 4: Commit** with `git -C clients/apple`: `Guide: one input view drives one cursor; cells are drawn, not focused`.

### Task 6: Overlay, picker, exits and jumps on the one cursor [Apple, lane G]

**Files:**
- Modify: `clients/apple/TV/GuideView.swift` (exits, `GuideStoreView`, Day bar, Jump), `clients/apple/Shared/PlayerView.swift` (overlay guide host near `GuideGrid(` use and Quick-Jump `jumpMode`), `clients/apple/Shared/MultiviewScreen.swift` (picker `GuideGrid` uses only), `clients/apple/TV/JumpPadSheet.swift`
- Test: `clients/apple/UITests/TV/GuideHoldTests.swift`

**Interfaces:**
- `GuideGrid(start: GuideCursor?, ...)`: only the start cursor differs between the main guide, the overlay and the picker. A `UIFocusGuide` above the grid takes Up from the first row (`exitUp`) to the filter bar; Menu goes out the way it does today; coming back to the grid restores `store.cursor` unchanged.
- Quick-Jump, the Day bar and the Jump pad call `store.setCursor(vcn:time:)` and nothing else.

- [ ] **Step 1: Add the failing tests** to `GuideHoldTests`: `testHoldDownAcrossAReloadStaysMonotonic` (hold Down 12 s while the test calls the guide reload hook halfway: a `-guideReloadSeconds 5` debug launch argument shortening the 5-minute reload), `testUpFromTheFirstRowLeavesAndComesBack` (Up exits to the filter bar, Down returns to the same box), `testPickerHoldDownIsMonotonic` (multiview pick guide, same assertions as the overlay test).
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the whole guide set on tvOS: `GuideHoldTests`, `GuideCursorTests`, `TVTests`, `MultiviewTVTests`. Expected: PASS, including `testOverlayHoldDownFromAProgramIsMonotonic`. Then the 3.3 "check" set: `PhoneTests` on the iPad and iPhone simulators, and `scripts/test.sh --ui -k "guide_large or player_guide"`. Expected: PASS, unchanged.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Guide: overlay and picker on the same cursor; jumps set it; exits are explicit`.

---

## Part 2: the bugs (3.1, 3.2)

### Task 7: Multiview on the first player bar (3.1) [Apple, lane P]

**Files:**
- Create: `clients/apple/UITests/TV/LiveMenuTVTests.swift`, `clients/apple/UITests/Phone/LiveMenuTests.swift`
- Modify: `clients/apple/Shared/PlayerView.swift` (`transportBarCustomMenuItems`, `playerViewController(_:willTransitionToVisibilityOfTransportBar:)`, `barHasHidden`), `project.pbxproj`

**Interfaces:**
- tvOS: a `UIAction` titled "Multiview" (image `rectangle.split.2x2`, identifier `playerMultiview`) in `transportBarCustomMenuItems` after Guide, present while `Hub.multiviewOffered` and the item is live (a live session, or a recording CouchElephant is still making). It sets `controller.liveMenu = true`.
- `barHasHidden` is deleted; nothing waits for the bar to hide first.

- [ ] **Step 1: Write the failing tests:** TV `testMultiviewIsOnTheFirstBar` (fresh launch, `-watch 5.1`, one Select press shows the bar, the "Multiview" item exists and can take focus by moving to it; no earlier bar timeout), `testMultiviewIsStillThereAfterTheBarHidesAndReturns`; iPad `testMultiviewButtonIsOnTheFirstOverlay` (`playerMultiview` exists on the first tap).
- [ ] **Step 2: Run.** Expected: TV FAIL, iPad PASS (the check the spec asks for).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `LiveMenuTVTests`, `LiveMenuTests` (iPad), `MultiviewTVTests`, and TV `testPlayPauseOnTheRemotePausesLiveTV`, `testLiveTVPlaysThroughTheProxy`. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Player: Multiview on the first bar`.

### Task 8: Every multiview control draws its own ring (3.2) [Apple, lane M]

**Files:**
- Modify: `clients/apple/Shared/MultiviewScreen.swift` (`TileButtonStyle`, `addCell`, `addRow`, `TileView`, `MultiviewProbe`), `clients/apple/UITests/Shared/MultiviewSupport.swift` (parse `ring`), `clients/apple/UITests/TV/MultiviewTVTests.swift`

**Interfaces:**
- `MultiviewRingStyle: ButtonStyle` (reads `@Environment(\.isFocused)`; accent ring 6 pt on tvOS, the tile's corner shape; dims on press like `TileButtonStyle`). Used by the Add cell, the add row's button, and later the profile button (Task 14).
- `@FocusState`-backed `controlFocused: Bool` on the screen: true while the Add cell, add row or profile button has focus. `TileView` draws its ring only when `focused && !controlFocused`. `model.focus`, sound and captions do not move.
- Probe word `ring <id>`: `addTile`, `addRow`, `multiviewProfile`, or `tile-N`. `MultiviewState.ring: String?`.

- [ ] **Step 1: Write the failing tests** (TV): `testTheRingDrawsOnTheAddCell` (3 tiles, cap 4: Right/Down onto Add, `app.buttons["addTile"].hasFocus`, the last tile's `hasFocus` false, probe `ring addTile`; sound still on the old tile), `testTheRingDrawsOnTheAddRowAtTwoTiles`, `testTheRingDrawsOnTheAddRowAtFourTilesWithCapNine` (`-MultiviewCap 9`), `testTheRingReturnsToTheTile` (back off Add: probe `ring tile-N`). Keep `testTheAddCellIsNotFocusedBeforeTheTiles` unchanged.
- [ ] **Step 2: Run** them. Expected: FAIL (probe has no `ring`; the tile keeps it).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** all of `MultiviewTVTests` and iPad `MultiviewTests`. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: the ring is where the remote is, Add included`.

---

## Part 3: the features (4.1 to 4.8)

### Task 9: One Multiview button and its menu (4.1) [Apple, lane P]

**Files:**
- Modify: `clients/apple/Shared/PlayerView.swift` (`LiveMenu`, delete `LiveActionsRow`, `controller.liveRow`, `upPressed` and the up tap/swipe recognizers, the `second` dialog), `clients/apple/Shared/Hub.swift` (`multiviewFromLive`, `LiveChoice`), `UITests/TV/LiveMenuTVTests.swift`, `UITests/Phone/LiveMenuTests.swift`, `UITests/TV/MultiviewTVTests.swift` and `UITests/Phone/MultiviewTests.swift` (only the tests using `liveMenu-add`, `liveMenu-multiview`, `liveActions`)

**Interfaces:**
- `Hub.LiveChoice` becomes `{ case startNew, resume }`. `startNew` = today's `addChannel` path (playing channel is tile 1, guide in pick mode for tile 2, nothing stops; section 9). `resume` unchanged.
- `LiveMenu` entries in order: "Resume previous multiview session ({n} channels)" (id `liveMenu-resume`, only when `MultiviewRules.SavedLayout.load()` is non-nil), "Start new multiview session" (id `liveMenu-new`), "Cancel". With no saved layout the button runs `startNew` with no menu.
- The long press on Select or Play/Pause opens the same menu (`heldDown` stays). Down still opens the guide.

- [ ] **Step 1: Write the failing tests** (TV and iPad): `testWithNoSavedLayoutTheButtonStartsNewDirectly` (pick banner "Adding to multiview: ..." shows; pick 6.1; 2 tiles, tile 1 is the playing channel), `testWithASavedLayoutTheMenuOffersResumeAndNew` (exact texts), `testResumeOpensTheSavedChannels`, `testTheLongPressOpensTheSameMenu` (TV), `testNoLiveActionsRowEverAppears` (Up while the bar is down: `liveActions` never exists), `testDownStillOpensTheGuide` (TV).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement**, then update the old ids in `MultiviewTVTests`/`MultiviewTests` to `playerMultiview`, `liveMenu-new`, `liveMenu-resume`.
- [ ] **Step 4: Run** `LiveMenuTVTests`, `LiveMenuTests`, `MultiviewTVTests`, `MultiviewTests` (iPad), `TVTests` player tests. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Player: one Multiview button, resume or start new`.

### Task 10: "Add to a new multiview session" on live programs (4.2) [Apple, lane G]

**Files:**
- Modify: `clients/apple/Shared/Models.swift` (the guide program type), `clients/apple/TV/GuideView.swift` (`ProgramMenu` and its "Watch live" test), `clients/apple/Phone/GuideView.swift` (the inline program menu and its "Watch live" test), `UITests/TV/TVTests.swift`, `UITests/Phone/PhoneTests.swift`, `scripts/apple_test_server.py` only if the demo guide has no ended program row (coordinate with lane S: Task 10 runs after Task 12)

**Interfaces:**
- `func isAiring(at now: Date = Date()) -> Bool` on the guide program model: `beginsAt <= now && endsAt > now`. Used by "Watch live" (replacing `p.beginsAt <= start`) and by the new item.
- Item "Add to a new multiview session" (id `programMenu-multiview`): shown when `isAiring()`, `row.watchable`, `Hub.multiviewOffered`, and not in pick mode. Action `hub.addToMultiview(number, name)`.

- [ ] **Step 1: Write the failing tests** (TV with the remote, iPad with long press): `testAddToANewMultiviewIsOnALiveProgram`, `testItIsNotOnAFutureProgram`, `testItIsNotOnAnEndedProgram` (scroll the grid back so the program's start is past the left edge but it has ended), `testChoosingItWithLiveTVPlayingMakesTwoTiles` (playing channel tile 1, chosen tile 2), `testWatchLiveIsNotOfferedOnAnEndedProgram`; iPhone: `testNoMultiviewItemOnIPhone`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new tests, `GuideCursorTests`, `GuideHoldTests`, `PhoneTests` (iPad, iPhone). Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Guide: add a live program to a new multiview; Watch live by the real clock`.

### Task 11: Saved layouts on the server (4.3) [server, lane S]

**Files:**
- Modify: `app/db.py` (`SCHEMA`: `multiview_layouts` exactly as spec 4.3, `name TEXT NOT NULL UNIQUE COLLATE NOCASE`), `app/routes/tv.py` (four routes beside the favorites routes), `scripts/apple_test_server.py` (`_mv_reset` also clears `multiview_layouts`; `POST /test/oldserver?on=1|0` makes the layout and live record routes answer 404), `clients/apple/UITests/Shared/TestServer.swift` (`setOldServer(_ on: Bool)`, `layouts() -> [[String: Any]]`)
- Create: `tests/test_multiview_layouts.py`

**Interfaces:**
- `GET /api/tv/multiview/layouts` -> `{"ok": true, "layouts": [{"id", "name", "channels": [{"number", "name", "missing"?}], "focus", "featured", "updated_at"}]}`, newest first.
- `POST /api/tv/multiview/layouts` form `name`, `channels` (JSON array of vcn strings), `focus`, `featured` (optional), `replace` (`"1"`). 409 `{"ok": false, "exists": true, "error": "A layout named \"{name}\" exists."}`; 400 for name/channels/count errors with plain words; the 31st: 400 `"Delete one first"`. Replace keeps the row id and `created_at`, sets `updated_at`.
- `POST /api/tv/multiview/layouts/{id}/rename` form `name` (same name rules, 409 on a taken name, 404 unknown id). `POST /api/tv/multiview/layouts/{id}/delete` (404 unknown id).
- Same write guard as `favorites_add`. Reachable with a paired device key.

- [ ] **Step 1: Write the failing tests** in `tests/test_multiview_layouts.py`: `test_create_and_list_newest_first`, `test_name_collision_409_then_replace`, `test_name_is_unique_ignoring_case`, `test_layout_name_edges` (Review Focus 2: spaces only refused, 40 accepted, 41 refused, quotes and "Fútbol" round-trip, leading and trailing spaces trimmed), `test_rename_and_rename_collision`, `test_delete`, `test_31st_layout_refused`, `test_one_and_ten_channels_refused`, `test_missing_channel_is_flagged`, `test_backup_and_restore_round_trip` (through the backup path `tests/test_backups.py` uses), `test_paired_device_key_reaches_all_four`, `test_works_with_no_plex`. Run `tests/test_no_unlock_check.py` with them.
- [ ] **Step 2: Run** `scripts/test.sh --unit -k multiview_layouts`. Expected: FAIL (404).
- [ ] **Step 3: Implement** the table, routes and test-server additions.
- [ ] **Step 4: Run** `scripts/test.sh --unit -k "multiview_layouts or multiview_server or no_unlock or backups or us_spelling"`. Expected: PASS.
- [ ] **Step 5: Commit** main repo: `Multiview: named layouts for the household, on the server`; `git -C clients/apple` `TestServer.swift`: `UI tests: layouts and old-server helpers`.

### Task 12: Record what a live session is showing (4.5 server) [server, lane S]

**Files:**
- Modify: `app/routes/tv.py` (`POST /api/tv/live/{rec_id}/record` beside `live_stop` and `live_keepalive`), `app/recorder.py` only if the takeover check below fails
- Create: `tests/test_live_record.py`

**Interfaces:**
- `live_record(rec_id: int)`: 404 unknown session; finds the airing on `channel_vcn` now with the query `live_start` uses; answers what `tv_record` scope `one` answers via `record._record_ourselves`, plus `"airing": title`. Errors (400, exact words from Global Constraints): no guide row, encrypted, preview mode on, recorder off, already set to record.
- The recording joins the live session's capture (no extra tuner); the live tile keeps its picture.

- [ ] **Step 1: Write the failing tests:** `test_record_records_the_airing_on_now`, `test_record_resolves_the_airing_at_call_time` (Review Focus 4: move the clock past a program boundary between session start and the call; the second program is booked), `test_record_with_no_guide_row_says_so`, `test_record_refuses_encrypted`, `test_record_refuses_with_the_recorder_off`, `test_record_refuses_in_preview_mode`, `test_a_second_call_is_already_set`, `test_recording_and_tile_share_one_tuner` (free count unchanged), `test_the_tile_keeps_playing_when_the_recording_takes_over` (the live playlist keeps growing for 10 s after the booking), `test_stopping_the_tile_leaves_the_recording`, `test_works_with_no_plex`.
- [ ] **Step 2: Run** `scripts/test.sh --unit -k live_record`. Expected: FAIL.
- [ ] **Step 3: Implement.** If the takeover test fails, fix `recorder` so a booking on a channel a live session holds joins that capture without restarting it.
- [ ] **Step 4: Run** `scripts/test.sh --unit -k "live_record or multiview_server or recorder or no_unlock"`. Expected: PASS.
- [ ] **Step 5: Commit** main repo: `Live TV: record what a session is showing, on the same tuner`.

### Task 13: Multiview rules for Focus view, captions, idle and saved layouts [Apple, lane R]

**Files:**
- Modify: `clients/apple/Shared/MultiviewRules.swift`, `clients/apple/UITests/Shared/MultiviewRulesUnitTests.swift`

**Interfaces:**
- `static func focusGrid(tiles: Int) -> (cols: Int, rows: Int)`: the spec 4.6 table (2: 2x2, 3: 3x2, 4: 3x3, 5 and 6: 4x3, 7 and 8: 4x4, 9: 5x4).
- `static func focusFrames(tiles: Int, featured: Int, in area: CGRect, gap: CGFloat, margin: CGFloat) -> [CGRect]` indexed by tile order: the featured tile spans the top left `(c-1) x (r-1)` cells; the others fill slots in order (right column top to bottom, then bottom row right to left), skipping none. Each frame is the 16:9 picture fitted in its cell.
- `static func focusAddSlot(tiles: Int, in area: CGRect, gap: CGFloat, margin: CGFloat) -> CGRect?`: the next free slot, nil when none.
- `static func height(featured: Bool, focusView: Bool, tiles: Int) -> Int?`: 720 featured, 360 small in Focus view, else `height(tiles:)`.
- `static let chromeIdle: TimeInterval = 5`, overridden by `-MultiviewChromeIdle` in DEBUG.
- `enum OtherCaptions: String { case always, never, follows }` with `static let key = "multiviewOtherCaptions"`, default `.always`. `static func wantsCaptions(isRing: Bool, normal: Bool, other: OtherCaptions) -> Bool`.
- `SavedLayout` gains `featured: Int?`, decoded with `decodeIfPresent` so stored values without it still load.

- [ ] **Step 1: Write the failing unit tests:** `testFocusGridPerCount` (the whole table), `testFocusFramesFillOrder` (2, 3, 6, 7, 9 tiles on 1920x1080 and 1366x1024: small frames' centers go down the right column then right to left along the bottom; with 9 the last is bottom left), `testFocusFramesNeverOverlap`, `testFeaturedIsLargestAndTopLeftAndSixteenByNine`, `testFocusAddSlotIsTheNextFreeSlot`, `testHeightsInFocusView`, `testWantsCaptionsTruthTable` (3 x 2 x 2 cases), `testOldSavedLayoutStillLoads` (JSON without `featured`), `testChromeIdleIsFiveSeconds`.
- [ ] **Step 2: Run** `MultiviewRulesUnitTests`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `MultiviewRulesUnitTests`. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview rules: Focus view frames, other-tile captions, idle time`.

### Task 14: The profile button and auto-hiding controls (4.4) [Apple, lane M]

**Files:**
- Modify: `clients/apple/Shared/MultiviewScreen.swift` (profile button, idle timer, `addCell`, `addRow`, `MultiviewProbe`), `UITests/Shared/MultiviewSupport.swift` (parse `chrome`), `UITests/TV/MultiviewTVTests.swift`, `UITests/Phone/MultiviewTests.swift`

**Interfaces:**
- Profile button: circular, SF Symbol `person.crop.rectangle.stack` (fall back to `rectangle.stack.person.crop` if the first is missing on tvOS 18), id `multiviewProfile`, label "Multiview sessions", `MultiviewRingStyle`. Placed per spec 4.4 (top trailing corner of the Add cell, right of the add row's button, at the trailing edge of the "Most this device plays" text; at 9 tiles the row overlays the bottom edge and tile labels in the bottom row move to the top while it shows). Opens an empty menu for now (Task 15 fills it).
- `@State chromeShown: Bool`, reset by any press, focus move, tap, pointer move or key; hidden after `MultiviewRules.chromeIdle`; fade 0.25 s; hidden controls are `.disabled` and `.focusable(false)`. A press that would land on a hidden control only shows it. Open menus or dialogs keep it shown and restart the timer on close. Full screen hides both regardless. Failed-tile buttons, labels, ring, pause mark and message line never hide.
- Probe word `chrome shown|hidden`.

- [ ] **Step 1: Write the failing tests** (TV and iPad, `-MultiviewChromeIdle 1`): `testControlsShowAtOpen`, `testControlsHideAfterIdle`, `testAPressShowsThemAndStillMoves` (TV: Right after hide shows the controls; the ring moves as usual unless the target was hidden), `testHiddenControlsNeverTakeFocus` (`hasFocus` never true for `addTile`/`multiviewProfile` while `chrome hidden`), `testTheProfileButtonHidesAloneAtTheCap`, `testFailedTileButtonsDoNotHide`, `testAnOpenMenuKeepsTheControlsShown` (Review Focus 5), `testTheRingDrawsOnTheProfileButton` (TV), and one `testRealIdleIsFiveSeconds` without the argument.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `MultiviewTVTests`, `MultiviewTests` (iPad). Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: a sessions button, and controls that hide when idle`.

### Task 15: Save and load layouts from the profile button (4.3 client) [Apple, lane M]

**Files:**
- Create: `clients/apple/Shared/MultiviewLayoutsClient.swift` (TV and Phone targets)
- Modify: `clients/apple/Shared/MultiviewScreen.swift` (profile menu), `clients/apple/Shared/Multiview.swift` (load), `clients/apple/Shared/Hub.swift` (`resumeMultiview` takes a channel list), `project.pbxproj`, `UITests/TV/MultiviewTVTests.swift`, `UITests/Phone/MultiviewTests.swift`

**Interfaces:**
- `struct MultiviewLayout: Decodable, Identifiable { id: Int; name: String; channels: [Channel]; focus: Int; featured: Int?; updatedAt: Int; struct Channel: Decodable { number: String; name: String; missing: Bool? } }`.
- `enum MultiviewLayoutsClient { static func list() async throws -> [MultiviewLayout]; static func save(name: String, channels: [String], focus: Int, featured: Int?, replace: Bool) async throws -> SaveResult; static func rename(_ id: Int, to: String) async throws; static func delete(_ id: Int) async throws }`, `enum SaveResult { case saved, exists }`, and `struct LayoutsUnavailable: Error` for a 404 (shown as "Update the CouchElephant server to use this").
- `Hub.resumeMultiview(_ channels: [String]? = nil, focus: Int? = nil, featured: Int? = nil) async -> String`: nil = today's saved last layout; same keep/stop/start algorithm; trims to `MultiviewRules.cap` and adds the "only the first N" line; drops `missing` channels; returns "Started {k} of {n}. No free tuner for {vcn}." when short.
- Menu: "Save this multiview..." (2+ tiles; text field default "Multiview N"; on `.exists` asks "Replace \"{name}\"?"), then one row per layout "{name}, {n} channels" (select loads; hold-select on tvOS, context menu on iPad: Rename, Delete with "Delete \"{name}\"?"). Loading with 2+ tiles open asks "Replace the {n} channels playing now?". The list is re-read each time the menu opens.

- [ ] **Step 1: Write the failing tests** (TV and iPad): `testSaveAndLoadALayout` (3 tiles, save "Game Night", leave, open 2 other tiles, load: the 3 saved channels, ring restored), `testANameCollisionAsksToReplace`, `testRenameAndDelete`, `testLoadingALayoutWithAGoneChannelAndTooFewTuners` (Review Focus 3: layout saved through `TestServer` with a gone channel and 4 channels, `TestServer.hold` takes 2 tuners; the message says "Started 2 of 3. No free tuner for ..."), `testALayoutOverTheCapLoadsTheFirstCap` (`-MultiviewCap 4`, 6-channel layout), `testTwoLaunchesSeeTheSameList` (save, terminate, relaunch, the row is there), `testAnOldServerSaysToUpdate` (`TestServer.setOldServer(true)`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `MultiviewTVTests`, `MultiviewTests` (iPad), `LiveMenuTVTests` (resume still works). Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: save, load, rename and delete named layouts`.

### Task 16: Record from the tile menu (4.5 client) [Apple, lane M]

**Files:**
- Modify: `clients/apple/Shared/LiveSession.swift` (`record`), `clients/apple/Shared/MultiviewScreen.swift` (`tileMenu`, iPad `contextMenu`, rec dot), `clients/apple/Shared/Multiview.swift`, `UITests/TV/MultiviewTVTests.swift`, `UITests/Phone/MultiviewTests.swift`

**Interfaces:**
- `LiveSession.record(_ id: String) async -> RecordAnswer` with `enum RecordAnswer { case started(String), refused(String), unavailable }` (404 from an older server = `unavailable`).
- **Record** after "Change channel", before "Remove", on healthy tiles; hidden on failed or tuning tiles; a tile whose `kind == "recording"` shows disabled "Recording". Result through `model.say`: "Recording {title}." or the server's words; `unavailable` says "Update the CouchElephant server to use this". A recorded tile shows a red dot by its label, id `tileRec-N`.

- [ ] **Step 1: Write the failing tests** (TV and iPad): `testRecordIsInTheTileMenu` (order: ..., Change channel, Record, Remove), `testRecordingATileSaysSoAndTheServerHasIt` (`/api/tv/recordings` lists the airing; `tileRec-N` exists), `testTheOtherTilesKeepPlaying` (probe states stay Playing), `testARecordingTileShowsRecordingDisabled`, `testRecordOnTheNoGuideChannelSaysWhy`, `testAnOldServerSaysToUpdate`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `MultiviewTVTests`, `MultiviewTests` (iPad). Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: record a tile from its menu`.

### Task 17: Focus view (4.6) [Apple, lane M]

**Files:**
- Modify: `clients/apple/Shared/MultiviewScreen.swift` (layout switch, `tileMenu`, iPad `key(_:)`, focus sections, `MultiviewProbe`), `clients/apple/Shared/Multiview.swift` (`featured`, swap/remove/add rules, size switch after 3 s, last layout saves `featured`), `UITests/Shared/MultiviewSupport.swift` (parse `view`), `UITests/TV/MultiviewTVTests.swift`, `UITests/Phone/MultiviewTests.swift`

**Interfaces:**
- `MultiviewModel.featured: Int?` (nil = regular view). `func enterFocusView(_ tile: Int)` (sets featured and ring), `func returnToRegular()`. Swap with the featured tile makes the other featured; removing the featured tile calls `returnToRegular()`; adding puts the new tile in `focusAddSlot`.
- Frames from `MultiviewRules.focusFrames` when `featured != nil`, animated 0.25 s; streams keep playing (layer resize only). Sizes from `MultiviewRules.height(featured:focusView:tiles:)` through `TilePlayer.switchSize(to:)` only after the view holds 3 s.
- Menu: **Focus view** on any tile with 2+ tiles (on a small tile in Focus view it swaps featured); **Return to regular view** on the featured tile. iPad arrows move the ring along slot order in Focus view.
- Probe word `view regular` or `view focus featured N`.

- [ ] **Step 1: Write the failing tests** (TV and iPad, `-MultiviewCap 9` where needed): `testFocusViewAtTwoFourAndNineTiles` (featured frame top left and larger than every small frame; small frames ordered down the right then right to left along the bottom), `testFocusViewOnASmallTileSwapsFeatured`, `testReturnToRegularViewKeepsTileOrder`, `testRingAndSoundSurviveTheSwitch` (probe `sound` on the same tile, never two), `testRemovingTheFeaturedTileReturnsToRegular` (Review Focus 5), `testAFailedFeaturedTileKeepsItsButtons` (Review Focus 5: `TestServer.endSession` on the featured tile), `testAddingInFocusViewUsesTheNextSlot`, `testFullScreenAndBackReturnsToFocusView`, iPad `testIPadArrowsFollowSlotOrder` (hardware keyboard arrows move the ring down the right column, then along the bottom), `testFocusViewIsSavedAndLoaded` (save layout, load: probe `view focus featured N`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `MultiviewTVTests`, `MultiviewTests` (iPad), `MultiviewRulesUnitTests`. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: Focus view, one large tile and the rest along the side`.

### Task 18: Subtitles on other tiles (4.7) [Apple, lane M]

**Files:**
- Modify: `clients/apple/Shared/SettingsView.swift` (picker in the section with Background play), `clients/apple/Shared/Multiview.swift` (`setFocus` and every place tile captions are set), `UITests/TV/MultiviewTVTests.swift`, `UITests/Phone/MultiviewTests.swift`

**Interfaces:**
- Settings picker "Subtitles on other tiles" (id `settingsOtherCaptions`) bound to `UserDefaults` `MultiviewRules.OtherCaptions.key`, options **Always**, **Never**, **Only when I have subtitles on**.
- `MultiviewModel.applyCaptions()`: every tile's captions = `MultiviewRules.wantsCaptions(isRing:normal:other:)`. Called on open, add, focus move, Focus view switch, the setting changing (observe `UserDefaults`), and the normal toggle changing.

- [ ] **Step 1: Write the failing tests** (TV with the remote through Settings, iPad with taps; 2 tiles on a test stream with a 608 track, Ruling 7): `testAlwaysShowsCaptionsOnTheOtherTile` (probe `:cc` on both with normal off: ring tile off, other on), `testNeverShowsNoneOnTheOtherTile`, `testFollowsMatchesTheNormalChoice`, `testMovingTheRingMovesTheNormalChoice`, `testTogglingClosedCaptionsUpdatesBoth`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `MultiviewTVTests`, `MultiviewTests` (iPad), the existing captions tests in `TVTests`. Expected: PASS.
- [ ] **Step 5: Commit** with `git -C clients/apple`: `Multiview: choose subtitles for the tiles without the ring`.

### Task 19: Search Filters (4.8) [Apple + web, lane F]

**Files:**
- Modify: `clients/apple/TV/GuideFilterBar.swift` (`showGroupSearch`, the groups field, facet list, `.task(id: groupQuery)`), `clients/apple/Phone/GuideFilterBar.swift` (same), `UITests/TV/TVTests.swift`, `UITests/Phone/PhoneTests.swift`, `tests/ui/test_guide_large.py`

**Interfaces:**
- One `TextField` "Search Filters" (id `filterSearch`) pinned at the top of the Filters sheet, always shown; it is `groupQuery`. The separate "Search groups..." field is removed.
- `static func matches(_ name: String, _ query: String) -> Bool` (trimmed, case- and diacritic-insensitive `contains`; empty matches all) in the filter bar file, used by both bars for facet rows, Category genres and IPTV groups. Source buttons never narrow. Group headings with no matching rows hide. "No matching filters" (id `filterNoMatches`) when nothing matches anywhere. The server group lookup keeps its 250 ms debounce. Text resets when the sheet closes. Include/Exclude state untouched.

- [ ] **Step 1: Write the failing tests:** TV, iPad and iPhone `testSearchFiltersNarrowsTheList` (type a fragment: `facet-*` count drops, non-matching headings gone), `testSearchFiltersSaysWhenNothingMatches`, `testClearingRestoresEverything`, `testAnAppliedIncludeSurvivesBeingHidden`, `testSearchFiltersFindsATruncatedIPTVGroup` (test server with more groups than sent); Playwright `test_fq_narrows_on_every_keystroke` (type "sp" one key at a time, the row count after each key equals the rows containing the typed text so far).
- [ ] **Step 2: Run** them (VM; `scripts/test.sh --ui -k fq_narrows`). Expected: Apple FAIL; Playwright PASS (web already has it: this pins it).
- [ ] **Step 3: Implement** the Apple bars.
- [ ] **Step 4: Run** `TVTests` and `PhoneTests` (iPad, iPhone) filter tests and `scripts/test.sh --ui -k "guide_large or player_guide"`. Expected: PASS.
- [ ] **Step 5: Commit** main repo `tests/ui/test_guide_large.py`: `Web guide: pin live narrowing of Search filters`; `git -C clients/apple`: `Guide filters: one Search Filters box over every list`.

---

## Part 4: release

### Task 20: Release 1.5.60

**Files:**
- Modify: `app/version.py`, `CHANGELOG.md`, `docs/PENDING.md`, `docs/API.md` (the five routes), `docs/DATA.md` (`multiview_layouts`), the Apple version and build numbers (as `fec1710` did)
- Wiki (`~/gitrepos/ce-wiki-pages`): `Multiview.md` (one Multiview button, resume or start new, auto-hiding controls, the sessions button and saved layouts, Record from a tile, Focus view, subtitles on other tiles), `The-guide.md` (Search Filters on Apple, "Add to a new multiview session", holding a direction), `The-apps.md` (the new setting), `Changelog.md`
- Test: `tests/test_wiki_build.py`, `tests/test_us_spelling.py`

- [ ] **Step 1: Full checks.** `scripts/test.sh` (all, slow included); every Apple suite in the VM: TV (`TVTests`, `GuideCursorTests`, `GuideHoldTests`, `MultiviewTVTests`, `LiveMenuTVTests`, the rest), Phone suite on iPad and iPhone, all unit bundles. Run each twice; a flaky test is fixed, not retried.
- [ ] **Step 2: Review.** Flagship-model review of `git diff a5e21b8..HEAD` and `git -C clients/apple diff fec1710..HEAD`, focus on the Review Focus list, the guide cursor invariants (spec 3.3, 1 to 8) and tuner use of Record; fix every real finding with a test first.
- [ ] **Step 3: Docs.** Bump `app/version.py` to `1.5.60`. `CHANGELOG.md`: "Apple TV: holding a direction in the guide now moves steadily, from any box. Multiview: one Multiview button on the first player bar, resume or start new; the ring shows on Add a channel; add a live program to a new multiview from the guide; a sessions button that saves and loads named layouts for the whole household; controls that hide when idle; record a tile; Focus view; subtitles for the other tiles. Guide filters on Apple have a Search Filters box." Update `docs/API.md`, `docs/DATA.md` and the wiki pages above (every copy string from Global Constraints that the pages mention appears word for word). Remove the "Apple TV test notes (owner, 2026-12-05)" section from `docs/PENDING.md`. Run `scripts/test.sh --unit -k "wiki_build or us_spelling"`. Expected: PASS.
- [ ] **Step 4: Commit** main repo `Release 1.5.60` (version, changelog, docs, PENDING); wiki repo `Docs: 1.5.60 multiview and guide`.
- [ ] **Step 5: Ship.** Per `docs/RELEASING.md`: `git pull --rebase`, `git tag v1.5.60 && git push origin main v1.5.60`; watch the Release CI with one `gh run list` every 2 to 5 minutes (never parallel `gh run watch`); push the wiki and run the Site workflow; deploy and check live TV, the guide and multiview on the live house. Apple: bump build numbers, commit `TV build N, phone build M (1.5.60: ...)`, push `clients/apple`, then `couchelephant-tv-testflight-upload` and `couchelephant-testflight-upload` (standing OK, no ask) and confirm both builds reach `VALID`.
- [ ] **Step 6: Real device.** On the owner's Apple TV 4K from TestFlight: the three bugs in the order he met them (first bar Multiview, ring on Add, hold Down from a program in the overlay guide), then a 4-tile Focus view with the remote. Write the result under the spec's test plan, dated.
