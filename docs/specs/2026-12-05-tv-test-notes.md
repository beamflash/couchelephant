# Apple TV test notes: multiview fixes, Focus view, saved layouts, Search Filters

Status: design, 2026-12-05. Ships as 1.5.60 (current: 1.5.59). Source of
truth for WHAT to build: the section "Apple TV test notes (owner, 2026-12-05)"
in `docs/PENDING.md`. The owner wrote it and this spec does not change its
intent. Where this spec decides something the owner did not, it is marked
**lead's call** (the lead engineer's, already made) or **builder's call**
(left to whoever implements it). Everything else is the owner's wording made
precise.

Builds on `2026-11-29-multiview.md`, `docs/plans/2026-12-02-multiview.md` and
`2026-12-04-large-guide-filters.md`. All Apple paths below are under
`clients/apple/` (a separate private repo, nested in this one). Line numbers
are as of 1.5.59 and will drift; the symbol names are the stable reference.

Owner rules that apply to every item: the server is free and MIT and never
gates a feature (no unlock check anywhere in `app/`); nothing here implies
Plex is required (every server route below works with no Plex); US spelling;
no em dashes or emoji in docs or UI text.

## 1. Intent

The owner tried multiview on his Apple TV and found three bugs and wanted ten
things. In his words, the app should:

1. Show multiview options in the first player overlay, not only after it
   times out.
2. Draw the cursor (focus ring) on "Add a channel" like on any other tile.
3. Not loop the guide when he holds Down on a program.
4. Have one Multiview button in the player overlay, shown from the start.
5. Offer "Add to a new multiview session" on live programs in the guide.
6. Auto-hide the "Add a channel" and profile buttons while he watches.
7. Save and load multiview configurations by name.
8. Record a tile from the hold-select menu.
9. Offer a Focus view (one big tile, the rest small).
10. Let him choose subtitles for the tiles that are not focused.
11. Have a search box in the Filters panel.

## 2. Summary table

| # | Item | Kind | Server change | tvOS | iPad | iPhone | Web |
|---|---|---|---|---|---|---|---|
| 1 | First overlay shows Multiview | bug | none | yes | check only | n/a | n/a |
| 2 | Focus ring on "Add a channel" | bug | none | yes | n/a (no focus engine) | n/a | n/a |
| 3 | Guide hold-down loop | bug | none | yes | check | check | check |
| 4 | One Multiview button | feature | none | yes | yes | n/a | n/a |
| 5 | Guide: "Add to a new multiview session" | feature | none | yes | yes | n/a | n/a |
| 6 | Auto-hide Add and profile buttons | feature | none | yes | yes | n/a | n/a |
| 7 | Saved multiview configurations | feature | yes (new table, 4 routes) | yes | yes | n/a | none (no multiview on web) |
| 8 | Record from tile menu | feature | yes (1 route) | yes | yes | n/a | none |
| 9 | Focus view | feature | none | yes | yes | n/a | none |
| 10 | Subtitles on other tiles | feature | none | yes | yes | n/a | none (browser-local, no multiview) |
| 11 | Search Filters | feature | none | yes | yes | yes | already there, test only |

iPhone: multiview is not offered on iPhone (`Hub.multiviewOffered`,
`Shared/Hub.swift:53`) and stays that way. Search Filters (11) is the only item
that reaches iPhone, because the Filters sheet is shared with the iPad.

## 3. Bugs

### 3.1 Multiview options missing from the first player overlay (tvOS)

What the owner sees: on the first channel, pressing a button shows the system
transport bar with no multiview option. They appear only after the bar times
out and he presses Up.

Cause (read in the code): the multiview row (`LiveActionsRow`,
`Shared/PlayerView.swift:2479`) is opened by `controller.liveRow`, and
`playerViewController(_:willTransitionToVisibilityOfTransportBar:)`
(`PlayerView.swift:1757-1773`) sets `liveRow` only when
`controller.barHasHidden` is true, so the first bar never brings it. The
transport bar's own menu items (`transportBarCustomMenuItems`,
`PlayerView.swift:1739`) hold Live, Guide and Start from beginning only.

Fix: this is solved by item 4 (the Multiview button is a transport bar item,
so it is on the first bar). Remove the `barHasHidden` gate and `liveRow`
entirely (item 4 removes the row). The long-press on Select or Play/Pause
(`PlayerView.swift:1519-1528`, `heldDown` at 1556) stays as a second way in and
opens the same menu as the button.

Test: tvOS XCUITest, start live TV on a fresh launch (no prior bar
timeout), bring the bar up once, assert the "Multiview" item is present and
focusable on that first bar. Regression: still present after the bar hides
and returns.

### 3.2 No focus ring on "Add a channel" (tvOS)

What the owner sees: in a 4-tile layout where "Add a channel" fills a tile (3
streams plus Add), moving Right or Down onto it plays the click sound but the
ring stays on the old tile. Select still works, so focus moved and nothing
drew it.

Cause (read in the code): the ring is drawn only inside `TileView`
(`Shared/MultiviewScreen.swift:473`, `lineWidth: focused ? 6 : 0`), keyed to
`model.focus`. The Add cell (`addCell`, `MultiviewScreen.swift:224-242`) is a
`Button` with `TileButtonStyle` (`MultiviewScreen.swift:408`), whose body only
dims on press and draws no focus. When the Add cell takes tvOS focus,
`$addFocused` becomes true, `model.focus` is deliberately left alone (the
`!addFocused` guard at `MultiviewScreen.swift:94`, so the sound stays), and so
the old tile keeps its ring and the Add cell shows nothing. The same applies
to `addRow` (`MultiviewScreen.swift:245-262`, the "Add a channel" button under
the grid at 2 tiles and when the cell is not used), and will apply to the new
profile button (item 6).

Fix, one rule for the whole screen: **every focusable control in multiview
draws its own ring when it has focus, and while a non-tile control has focus,
no tile draws the ring.** Concretely:

- Add cell, add row button and profile button read `@Environment(\.isFocused)`
  in a custom style and draw the same ring as a tile (accent color, 6 pt on
  tvOS, same corner shape).
- `TileView` draws its ring only when `focused && !addControlFocused`. The
  sound and the captions stay on the last tile (unchanged): the ring is
  where the remote is, the sound is where the viewer last chose.
- Do not move `model.focus` onto the Add cell (the existing "Add cell is never
  focused before the tiles" rule stays: `testTheAddCellIsNotFocusedBeforeTheTiles`).

Test: tvOS XCUITest on the 3-tile layout (cap 4 or `-MultiviewCap`): move
Right/Down onto Add; assert `app.buttons["addTile"].hasFocus == true`, that
`tile-N.hasFocus == false` for the previous tile, and that the probe reports
the ring on Add (add `ring addTile` / `ring tile-N` to `MultiviewProbe`,
`MultiviewScreen.swift:917`, so the draw state is testable, not only the
focus engine's state). Repeat for the add row at 2 tiles and at 4 tiles with
cap 9, and for moving back (ring returns to the tile).

### 3.3 Guide hold-down loops from a program cell (tvOS)

**Owner requirement:** the fix must be conceptually sound and work for any
combination of anything in the guide. Another symptom patch is not accepted.

**Root cause (diagnosis 2026-12-05).** Both guides use one view, `GuideGrid`
(`TV/GuideView.swift:484-1296`); the overlay (`Shared/PlayerView.swift:2238`)
and the multiview picker (`Shared/MultiviewScreen.swift:574`, `:661`) reuse
it. The grid has no single source of truth for where focus is:

- Two scroll drivers. Program cells sit in `ScrollView([.horizontal,
  .vertical])` + `LazyVStack` (541). The tvOS focus engine scrolls it, and a
  long hold starts fast scrolling (`_UIFocusFastScrollingIndex`), while `aim`
  also scrolls it with a 0.2 s animation.
- Stale copies of the focus spot: `held`, `pending`, `scroll.left`, `cursor`,
  `aim.point.y`. Recovery (`followed()` 893, `onChange(of: channels.first)`
  675, the `land` fallback 1196) puts focus back on stale rows. Guards rest on
  timing guesses (0.2 to 3 s) in `holdWay`, `letGoWay`, `consume`.
- Positions are row indexes into a moving window. `loadNextPage` at
  `count - 15` (1266), `loadPrevPage` below row 15, and 60-row evictions past
  180 channels (`GuideStore.swift:645`, `:668`) shift indexes while the scroll
  offset stays, so the focused row is torn down and focus escapes.
- `reachable()` (825) enables only the 4 neighbors, one render late, so fast
  repeats hit dead ends and recovery runs again.

The overlay starts near row 10 of an "around" window (`hasPrev` true), so it
pages early; that matches the 21.x to 9.x loop. The channel column works
because `GuideChannels` (1632) is a plain `VStack` laid out from `scroll.y`,
with no UIKit scroll view and no recovery code. The main guide runs the same
code and is likely affected after about 45 rows. Existing hold tests pass only
because the test guide (60 rows, filler only when `!hasNext`) never pages.

**Design: the grid owns one cursor.** Replace the focus-engine-driven grid with
one model both guides use. Invariants:

1. **One source of truth:** `GuideCursor(vcn, time, column: .channel |
   .program)`. It names a channel by its number, never a row index or a
   program id. The highlighted box is derived: the program on at `time`, else
   the next, else the last, else the No guide box.
2. **Exactly one focusable element in the grid:** a UIKit host view. The focus
   engine never picks a cell and never scrolls or fast-scrolls the grid.
   Cells are drawn, not focusable.
3. **Input:** `pressesBegan`/`pressesEnded` for arrows and select, a pan
   gesture for swipes. A hold is begin to end; the grid's own timer makes
   repeats (accelerating as the system does). No timing guesses. A quick tap
   after a hold is one new step.
4. **Steps are a pure function** `step(cursor, dir, lineup)`. Down never goes
   to an earlier channel; up never goes later. Left and right stay in the row
   and set `time` to the new box's start, clamped to the visible edge. Up and
   down keep `time`, so uneven widths and fillers need no special case.
   Unit-tested without UI.
5. **One scroll driver.** The viewport is computed only from the cursor (its
   row is always visible with one row to spare). Rows render virtually, like
   the channel column.
6. **Window changes never move the cursor.** Pages in or out, time chunks and
   the 5-minute reload only change the cache. Eviction never drops rows near
   the cursor. If the next row is not loaded, the step queues; it never jumps.
   If the cursor's channel disappears (filter change), the cursor resets to a
   defined place (nearest remaining channel by lineup order).
7. **Exits are explicit.** Up from the first row and Menu hand focus out
   through a focus guide; coming back restores the same cursor.
8. **Quick-Jump, the Day bar and Jump all call one `setCursor(vcn, time)`.**
   The store loads around it; the viewport follows.

Both guides and the multiview picker keep the one `GuideGrid`; only the start
cursor differs. Accessibility identifiers for drawn cells stay so XCUITest can
read the focused box (expose the cursor's box as the focused element value).

**Tests that must fail on today's code first:**

1. Test server large-guide mode (`/test/bigguide?n=2000`, real channels, uneven
   program lengths) so `/api/tv/guide` pages, evicts, and the "around" window
   behaves as at home.
2. The trace logs lineup position (channel number order), not row index.
3. Overlay: `-watch` a channel at lineup position 30 or more, open the
   overlay, press right onto a program, `remote.press(.down, forDuration: 12)`.
   Assert lineup positions never decrease, the end is at least 120 channels
   below the start (past a page load and an eviction), a box has focus, then
   one tap down = one channel and one tap up = one channel.
4. The same in the main guide from a program cell, and from the channel column
   as a control. Also hold up, left, right, and hold after Quick-Jump.

Bug description only. Holding Down with focus on a program cell loops over a
few rows and stops near the start. Holding Down from the channel column
scrolls far down as expected. Owner video `IMG_6695.mov` (2026-12-05) shows
the guide over the player (HBO Signature playing). Focus starts on 4.1
(Arizona vs St. John's). The hold runs down to about 21.x, jumps back up to
9.x and 10.x, runs down again, and repeats for about 12 seconds. It stops on
21.1 (The Expendables). Expected: the hold runs down continuously and
monotonically, as it does from the channel column, until the owner lets go or
the list ends. Suspected area: `TV/GuideView.swift` (program cells are focused
as `"p:\(n):\(p.id)"`, `open`, paging window), reached from the guide over
live TV.

## 4. Features

### 4.1 One Multiview button in the player overlay (tvOS and iPad)

**Lead's call:** the owner's "small multiview session button" and "profile
button" are one button (see 4.4 and 4.6). The player overlay's Multiview
button is a different control and is described here.

Behavior:

- On live TV (a live session, or a recording still being made by
  CouchElephant, as `Hub.addToMultiview` already allows,
  `Shared/Hub.swift:322`), the player overlay has exactly one button,
  **Multiview**, from the first time the overlay is shown.
- tvOS: a `UIAction` in `transportBarCustomMenuItems` (`PlayerView.swift:1739`,
  next to Guide) that sets `controller.liveMenu = true`. iPad: the existing
  `playerMultiview` button in the top row (`PlayerView.swift:1932`). iPad keeps
  its id.
- Selecting it opens one small menu (`LiveMenu`, `PlayerView.swift:2444`)
  with these entries, in this order:
  - **Resume previous multiview session**, shown only when a previous session
    exists (`MultiviewRules.SavedLayout.load()` is non-nil, key
    `multiviewLast`, `Shared/MultiviewRules.swift:193`). Text with the count:
    "Resume previous multiview session (4 channels)". Runs `hub.multiviewFromLive(.resume)`.
  - **Start new multiview session**. Opens the guide in pick mode (a banner,
    "Adding to multiview: N of M tuners in use", exists already) to pick the
    first channel of the new session. See open question 1 for what happens to
    the channel that is playing; the default is below.
  - **Cancel**.
- When there is no previous session the menu has one real entry. Selecting
  the button then starts the new session directly with no menu (**builder's
  call, minor**: one-item menus are noise).
- Remove: the second "Multiview / Start new" dialog (`second`,
  `PlayerView.swift:2466`), the "Add a channel" entry of the live menu
  (`PlayerView.swift:2453`), `LiveActionsRow` (`PlayerView.swift:2479-2507`),
  `controller.liveRow`, `upPressed` and the up gesture recognizers
  (`PlayerView.swift:1530-1538`, 1560). "Add a channel" remains inside
  multiview itself (the Add cell/row) where the owner asked for it.
- Keep: the long press on Select or Play/Pause opening this same menu. Down
  still opens the guide, never multiview.

Default for open question 1 (**lead's call pending owner**): the channel that
is playing becomes tile 1 of the new session (its session is handed over, as
`openMultiview(with:)` does today, so no tuner is released and re-asked) and
the guide picks tile 2. If the owner meant the picked channel replaces the
playing one, open question 1 says so and the playing session is stopped after
the pick starts (start-new-before-stop-old, as Change channel does).

Test (XCUITest, tvOS and iPad): Multiview button present on the first bar;
menu shows "Start new" only with no saved layout and both entries with one;
Resume opens the saved channels; Start new opens the pick guide with the
banner; no `liveActions` row ever appears. Update the existing ids in
`UITests/TV/MultiviewTVTests.swift` and `UITests/Phone/MultiviewTests.swift`
that use `liveMenu-add` / `liveMenu-multiview` / `liveActions`.

### 4.2 Guide context option "Add to a new multiview session" (tvOS and iPad)

- Where: the program cell's context menu (`ProgramMenu`,
  `TV/GuideView.swift:1872`, used at 1840) and the matching inline menu in
  `Phone/GuideView.swift:959-969`.
- When it shows: only on a **live airing**: the program has begun and has not
  ended, by the real clock (`p.beginsAt <= now && p.endsAt > now`) and
  `row.watchable`, and `Hub.multiviewOffered`. Never on a future program,
  never on a program that has ended. Not shown in pick mode.
- Note the existing "Watch live" test is `p.beginsAt <= start` where `start`
  is the grid's left edge (`TV/GuideView.swift:1840`, `Phone/GuideView.swift:960`);
  that can be true for a program that ended after the grid scrolled. Use the
  real-clock test for both "Watch live" and the new item (small real bug,
  fix it here).
- What it does: `hub.addToMultiview(number, name)` (`Hub.swift:319`). With
  live TV playing, the playing channel becomes tile 1 and this channel tile
  2 (`openMultiview(with:adding:)`); with nothing playing it plays this channel
  and opens the guide in pick mode for the second (existing behavior). The
  menu text is "Add to a new multiview session".
- The channel menu (`ChannelMenu`, `Hub.swift:605`) keeps "Add to multiview"
  as is. (The owner's note is about programs; a channel row is always live.)
- No tuner can be taken from a recording: unchanged server rule.

Test: tvOS and iPad XCUITest against the test server's guide: the item is on
a live program, absent on a future program and on an ended one; choosing it
produces a 2-tile multiview.

### 4.3 Saved multiview configurations (tvOS and iPad)

**Lead's call, storage:** server side, household-wide, so every client sees
the same names. Justification from the code: the server has no per-person
profile for its devices (`tv_devices` holds only a name, key and two
permission flags, `app/db.py:374`), and the household's other shared lists
are already server side and "one list for the whole household, so a star on
the web shows on the TV" (favorites, `app/routes/tv.py:1188`,
`favorite_channels`, `app/db.py:48`). The existing "last layout" stays
per device in `UserDefaults` (`multiviewLast`) because it means "what this
device was just doing"; saved layouts are named and intentional, so they are
shared. A new table gives the apps one place to look, and the data rides along
in the database backup and restore with no extra code. Nothing is gated and no
Plex is involved.

Data (new table in `app/db.py`, `CREATE TABLE IF NOT EXISTS`, no migration of
old rows):

```
multiview_layouts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL,          -- unique, case-insensitive (UNIQUE COLLATE NOCASE)
  channels    TEXT NOT NULL,          -- JSON array of channel numbers (vcn), tile order
  focus       INTEGER NOT NULL DEFAULT 0,   -- index of the tile with the ring
  featured    INTEGER,                -- index of the large tile in Focus view, NULL = regular view
  created_at  INTEGER NOT NULL,
  updated_at  INTEGER NOT NULL
)
```

Routes (all under `/api/tv/`, so a paired device reaches them with its key,
`app/web.py:_device_may`; JSON in and out like the favorites routes; same
guard as favorites for who may write, no new permission):

- `GET /api/tv/multiview/layouts` -> `{"ok": true, "layouts": [{id, name, channels: [{number, name}], focus, featured, updated_at}]}`,
  newest `updated_at` first. Channel names are resolved from `channels` so a
  client can show them; a channel no longer in the lineup comes back with
  `"missing": true`.
- `POST /api/tv/multiview/layouts` form `name`, `channels` (JSON array),
  `focus`, `featured` (optional), `replace` (`1` to overwrite the same name).
  Answers 409 `{"ok": false, "exists": true, "error": ...}` when the name is
  taken and `replace` is not set. Validation: name trimmed, 1 to 40
  characters; 2 to 9 channels; at most 30 saved layouts (**builder's call,
  minor**: a plain error "Delete one first" past 30).
- `POST /api/tv/multiview/layouts/{id}/rename` form `name`.
- `POST /api/tv/multiview/layouts/{id}/delete`.

The client keeps no copy except what it shows; it re-reads the list each time
the menu opens (cheap, tiny).

Client behavior (the profile button, item 4.4, holds all of this):

- **Save this multiview...** (offered with 2 or more tiles): asks for a name
  with the system text field (tvOS keyboard, iPad keyboard), default text "Multiview N" (**builder's call, minor**).
  An existing name asks "Replace "<name>"?" with Replace / Cancel, then
  re-posts with `replace=1`. It saves the channel numbers in tile order, the
  ring index, and the featured index if Focus view is on.
- **Saved list** (below Save): one row per layout, "Name, 4 channels". Select
  loads it. Hold-select (tvOS) or context menu (iPad) on a row offers
  **Rename** and **Delete** (Delete asks "Delete "<name>"?").
- **Load** replaces the current tiles: it reuses the resume algorithm
  (`Hub.resumeMultiview`, `Hub.swift:433`: sessions for channels in both lists
  are kept, the others stopped first, then each saved channel started in
  order, stopping at the first refusal) and says how many started ("Started 3
  of 4. No free tuner for 41.1."). Channels gone from the lineup are dropped
  quietly except for that count line. With 2 or more tiles open, asks first
  "Replace the 4 channels playing now?" (Replace / Cancel). The saved ring
  and featured tile are restored when those tiles started.
- Saved layouts are reached only from the profile button inside multiview
  (owner: "the profile button saves ... and loads them again"). The player
  overlay offers only "Resume previous" and "Start new".
- Cap: a saved layout with more channels than this device's cap
  (`MultiviewRules.cap`) loads the first cap channels and says so.

Server tests (pytest, `tests/test_multiview_server.py` pattern): create,
list order, name collision 409 and replace, case-insensitive uniqueness,
rename, delete, 31st layout refused, 1 channel and 10 channels refused, empty
and 41-character names refused, missing-channel flag, database backup and
restore round trip, paired-device key can reach all four, no `app/` code reads
an unlock state.

### 4.4 Auto-hiding Add and profile buttons (tvOS and iPad)

**Lead's call:** one button, the "multiview session (profile) button". It
sits next to the add control and opens the menu in 4.3 (Save this multiview,
the saved list). Icon: a small circular button with the system symbol
`person.crop.rectangle.stack` (or `rectangle.stack.person.crop`, builder's
call, whichever exists on tvOS 18 and later) and accessibility id
`multiviewProfile`, label "Multiview sessions".

Placement (**builder's call** within these rules): the "add control" is the
Add cell when one exists (`MultiviewRules.addCell`,
`MultiviewRules.swift:81`) and the add row otherwise (`addRow`,
`MultiviewScreen.swift:245`). The profile button is anchored at the trailing
edge of that control: inside the cell's top trailing corner for a cell, right
of the "Add a channel" button for the row. When the row only says "Most this
device plays: N" (at the cap), the profile button still sits at its trailing
edge. At 9 tiles there is no band under the grid; the row overlays the
bottom edge of the bottom tiles while visible and must not cover the tile
name labels (labels are top-aligned in the bottom row's tiles while the
overlay is up, or the row is inset, builder's call).

Hiding rule:

- Both the add control and the profile button hide after the **idle time**:
  no remote press or touch-surface event, no focus move, no tap, no pointer
  move, no keyboard key for **5 seconds** (**builder's call, minor**:
  the same 5 seconds the old live row used, `PlayerView.swift:2501`, and
  the system player's bar is about as long). Constant `MultiviewRules.chromeIdle`.
- Hiding fades (0.25 s, same as the grid animation) and removes both from
  the focus chain, so a hidden control can never hold the ring.
- Any input shows them again, and the same input still does its job (Right
  still moves focus). If the input would have moved onto a control that was
  hidden, the first press only shows it and the ring does not move
  (**builder's call, minor**).
- "With no Add a channel tile, the profile button hides alone." When there
  is no add control at all (nothing to add: at the cap with no row text, or
  while a tile is full screen), the profile button follows the same idle
  rule by itself. While a tile is full screen both are hidden regardless (as
  today, `MultiviewScreen.swift:57-65`).
- Not hidden: tile name labels, the ring, the pause mark, failed-tile
  buttons, the message line. A failed tile's "Try again" and "Remove" never
  auto-hide.
- A menu or dialog that is open keeps the controls shown and restarts the
  timer when it closes.

Test: tvOS and iPad XCUITest with a probe flag for chrome visibility
(`chrome shown|hidden` in `MultiviewProbe`) and a debug launch argument
`-MultiviewChromeIdle 1` so tests wait 1 s, not 5: shown at open, hidden after
the idle time, shown by a press, hidden controls are not focusable
(`hasFocus` never true), the profile button hides alone at the cap, and a
failed tile's buttons do not hide. One non-shortened run with the real 5 s.

### 4.5 Record from the hold-select menu (tvOS and iPad)

- Menu: `tileMenu` (`MultiviewScreen.swift:187-203`) gets **Record** (iPad:
  the same `contextMenu`). Placed after "Change channel", before "Remove".
  Shown for every healthy tile; hidden on a failed or tuning tile.
- Meaning: record the program that is on now on that tile's channel, this
  one broadcast, with CouchElephant's own recorder (the same as "Record
  this" in the guide, `POST /api/tv/record` scope `one`, `app/routes/tv.py:1271`).
- A live tile has no airing id on the client reliably (a live session row is
  made without one), and the program can change while the menu is open, so
  the server resolves it. **New route:** `POST /api/tv/live/{rec_id}/record`
  in `app/routes/tv.py`, next to `live_stop` and `live_keepalive`: looks up the
  live session's channel (`channel_vcn`), finds the airing on that channel now
  (the query `live_start` already uses, `tv.py:1952`), and answers exactly what
  `tv_record` scope `one` answers for it (`record._record_ourselves`), plus
  `{"airing": title}` so the app can say what it started. Errors, in words:
  nothing listed ("No guide data for this channel right now, so there is
  nothing to record."), encrypted channel, preview mode on, recorder off,
  already recording ("This is already set to record."), plus
  `no tuner` handled below. Works with no Plex.
- Tuner: a recording of the channel a tile is already on **joins the same
  capture** (`recorder.start_live` joins `recording_on`; the multiview spec's
  server test "A live session on a channel that is recording joins it"), so
  it costs no extra tuner. The builder verifies the converse (booking while a
  live session holds the tuner) takes over that capture without interrupting
  the tile, and fixes the server if it drops the tile's picture.
- A tile that is already a recording (it joined a recording, `kind ==
  "recording"`) shows the entry as disabled text "Recording" with no action.
- Feedback: the multiview message line (6 s, `model.say`) says "Recording
  Chiefs at Bills." or the error. The tile then shows a small red dot with
  the name label while its channel is being recorded (**builder's call,
  minor**; id `tileRec-N`).
- Stopping a recording from the tile is not in scope: it is done in
  Recordings (non-goal).

Server tests: route records the airing on now; refuses with no guide row;
refuses encrypted; refuses with the recorder off; a second call is "already
set to record"; recording and live tile share one tuner (free count
unchanged); stop the live session and the recording continues.
XCUITest: tile menu has Record; choosing it shows the message and the
test server's recording list gains the airing; the other tiles keep playing.

### 4.6 Focus view (tvOS and iPad)

Names: **featured tile** is the large one. **Ring tile** is the tile with the
ring, the sound and the normal captions (unchanged meaning of "focused" from
the multiview spec). Entering Focus view puts the ring on the featured tile;
afterwards the viewer can move the ring to a small tile (sound follows, as
always) and the featured tile does not change until chosen.

Menu entries (`tileMenu`):

- On any tile, when the multiview has 2 to 9 tiles (and at most the device cap
  of tiles; with 1 tile there is no entry): **Focus view**. Makes that tile
  featured and switches to the Focus layout. On a small tile while Focus view
  is already on: it becomes featured (the old featured tile takes its slot,
  a swap), view stays Focus.
- On the featured tile: **Return to regular view** (instead of Focus view).
  Equal tiles, same tile order as before entering (order is never changed by
  Focus view; only the screen positions are).

Layout (`MultiviewRules`, a new `focusFrames(tiles:in:gap:margin:)` beside
`frames`, so the XCUITest unit bundle compiles it too, `MultiviewRulesUnitTests`):

- The featured tile is large, anchored top left.
- **Fill order (owner's):** small tiles start at the top right, run down the
  right side to the bottom right corner, then wrap left along the bottom to the
  bottom left corner. 9 tiles = 1 large + 8 small.
- **Grid per count (lead's call, replaces an earlier square-grid draft):** the
  screen splits into `c` columns by `r` rows of equal cells. The large tile
  spans the top left `(c-1) x (r-1)` cells. Slots in order: the right column
  top to bottom (`r` slots, the last is the bottom right corner), then the
  bottom row right to left (`c-1` slots, the last is the bottom left corner).
  So there are `r + c - 1` slots. Video keeps its aspect inside each cell
  (aspect fit, no crop).

  | Tiles (1 large +) | s small | c x r | Slots | Small tile |
  |---|---|---|---|---|
  | 2 | 1 | 2 x 2 | 3 | 1/2 width, top right only |
  | 3 | 2 | 3 x 2 | 4 | 1/3 width |
  | 4 | 3 | 3 x 3 | 5 | 1/3 |
  | 5 | 4 | 4 x 3 | 6 | 1/4 |
  | 6 | 5 | 4 x 3 | 6 | 1/4 |
  | 7 | 6 | 4 x 4 | 7 | 1/4 |
  | 8 | 7 | 4 x 4 | 7 | 1/4 |
  | 9 | 8 | 5 x 4 | 8 | 1/5 |

  With 9 tiles the 8 small tiles end exactly in the bottom left corner, as the
  owner described. Unused slots stay empty and black. The Add cell, if there
  is room under the cap, takes the next free slot after the last small tile.
- 2 tiles: large left, small top right (`2 x 2`, one cell at the top right).
  **Lead's call.**
- Gap and margin use the same constants as regular view
  (`gapTV`, `gapPad`, `margin`, `MultiviewRules.swift:112-114`).
- Moving between layouts animates the same 0.25 s as grid changes, and the
  streams keep playing (the layer resizes, it does not reload; per-tile
  quality asks follow the tile's new size, see below).

Per-tile quality: the size asked of the server follows the tile's on-screen
size, not only the count (`MultiviewRules.height(tiles:)`,
`MultiviewRules.swift:93`). In Focus view the featured tile asks for the
height of a full-screen-ish tile (720, one step up from its regular size as the
2026-11-29 spec allows) and small tiles ask 360. Switching view uses the
existing `TilePlayer.switchSize(to:)` start-new-before-stop-old path
(`Shared/Multiview.swift:366`), only after the view has held for 3 seconds (as
full screen does), so flipping between views does not churn tuners or
sessions. **Builder's call, minor.**

Interactions:

- Select on a tile still goes full screen; Menu returns to the view it came
  from (Focus view stays Focus view).
- Swap and Change channel work in Focus view; swapping with the featured tile
  makes the other one featured.
- Removing the featured tile returns to regular view. Removing down to 1
  leaves multiview as today. Removing small tiles shrinks `k` per the table.
- Adding a tile in Focus view adds a small tile in the next slot and may
  change `k`.
- iPad: the same menu in the long-press context menu; hardware keyboard arrows
  move the ring by the on-screen order (right column, then bottom row), not by
  `index +/- cols` (the regular-view rule in `key(_:)`,
  `MultiviewScreen.swift:309`). tvOS focus uses geometry and needs no change
  but the focus sections must follow the real frames (placed, not offset, as
  the current code already comments at `MultiviewScreen.swift:46`).
- Saved layouts and the per-device last layout store `featured` (4.3;
  `SavedLayout` gets an optional `featured: Int?`, decoded with a default so
  existing stored values still load).
- Debug probe: `view regular|focus featured N` added to `MultiviewProbe` and
  the `MultiviewState` parser.

Test: unit tests for `focusFrames` (slot positions for 2, 3, 6, 7, 9 tiles on
the TV and iPad sizes; no frame overlaps; large is 16:9; fill order). XCUITest
on tvOS and iPad: enter from the tile menu at 2, 4 and 9 tiles (`-MultiviewCap
9`); assert the featured tile's frame is top left and the large frame is
larger than every small frame; assert slot order by frame position; hold-select
the featured tile and choose Return to regular view; ring and sound survive
the switch; remove the featured tile returns to regular.

### 4.7 Subtitles on non-focused tiles (setting in every client that has multiview)

**Lead's call:** default "Always". **Scope (lead's call):** every client
that has the matching screen. Multiview exists on tvOS and iPad only. Web has
no multiview, and the existing web captions choice is browser local
(`app/static/js/player.js:14`, key `ce.captions`), not server stored, so web
gets nothing from this item. **Storage (builder's justification, matches the
existing captions choice):** per device in `UserDefaults`, key
`multiviewOtherCaptions`, next to `PlayerController.captionsKey = "captions"`
(`PlayerView.swift:129`). Captions are a per-screen taste (one TV, one phone);
the server stores nothing and no new route exists.

Setting: **Subtitles on other tiles** in Settings (`Shared/SettingsView.swift`,
the section with Background play, line 72), a three-way picker:

- **Always**: every tile without the ring shows its subtitles, whatever the
  viewer's own subtitle choice. (default)
- **Never**: tiles without the ring show none.
- **Only when I have subtitles on**: tiles without the ring follow the
  viewer's normal choice (`captions`, the one toggled by "Closed captions" in
  the tile menu and the player).

The tile with the ring always follows the viewer's normal choice, as today
(`MultiviewModel.setFocus`, `Shared/Multiview.swift:603-622`, which turns
captions off on the old tile and on, per `captionsOn`, on the new one). Change
those two lines to ask `MultiviewRules.wantsCaptions(isRing:, normal:, other:)`
(a pure function, unit tested): ring tile -> `normal`; others -> `always`
true, `never` false, `follows` -> `normal`. Apply on: open, add, focus move,
Focus view switch, the setting changing, and the normal toggle changing. A
tile with no caption track shows nothing and says nothing (unchanged). The
caption size on small tiles keeps `MultiviewRules.captionPercent`
(`MultiviewRules.swift:149`).

This is the same rule in Focus view: "non-focused" means the tile does not
have the ring, so moving the ring to a small tile moves the "normal" captions
there and gives the featured tile the "other" choice (consistent with the
sound; the alternative, keying to the featured tile, would silence a tile the
viewer is listening to. Builder's call, minor).

Test: unit tests for `wantsCaptions` (the 3 settings x ring/other x normal
on/off). XCUITest on tvOS and iPad: set each option in Settings (the picker is
clickable with the remote/touch), open a 2-tile multiview on test-server
streams with a caption track, read `:cc` for each tile from the probe
(`MultiviewState.Tile.cc`), move the ring and read again, switch the normal
toggle and read again. Test streams in `tests/` that carry a CEA-608 track
are needed on the test server (check what `teststreams.py` already makes; the
existing captions test shows it works).

### 4.8 Search Filters (tvOS, iPad, iPhone; web already has it)

What the owner asked for: a search box in the Filters panel that narrows the
filter list as the user types.

State today (read in the code):

- **Web:** already has it. `#fq` ("Search filters...",
  `app/templates/guide.html:85`) filters the Airing Filters rows live
  (`renderFacetMenu`, `app/static/js/guide.js:986-1010`, listener at 1101)
  and has tests (`tests/ui/test_guide_large.py:476`, `tests/ui/test_player_guide.py:107`).
  Category has its own separate "Search groups..." box (`#g-category-search`).
  No change to web except a regression test for this item (and, see below,
  that the box narrows what the owner expects).
- **Apple (tvOS and the iPad/iPhone sheet):** the Airing Filters list has no
  search. Only the Category groups have a "Search groups..." field, shown only
  when there are more than 15 groups (`showGroupSearch`,
  `TV/GuideFilterBar.swift:125`, field at 217; same in
  `Phone/GuideFilterBar.swift`). The Airing Filters list is the long one (the
  facets, `store.facetGroups`, `TV/GuideFilterBar.swift:262-281`,
  `Phone/GuideFilterBar.swift:401-420`).

Behavior (**lead's call on scope, settled here; the owner's wording is one
box that narrows "the filter list"**): one text field, **Search Filters**,
pinned at the top of the Filters sheet on Apple, always shown (not only
above 15 groups). As the user types:

- The Airing Filters rows narrow to those whose name contains the text,
  case-insensitive; group headings with no matching rows disappear; a group
  with matches shows them (no collapsed groups on Apple).
- The Category genres and IPTV group lists narrow the same way. It replaces
  the separate "Search groups..." field: the existing `groupQuery` state and
  its server-side truncated-groups lookup (`.task(id: groupQuery)`,
  `TV/GuideFilterBar.swift:285-306`) is driven by this one field, so a large
  IPTV lineup still searches on the server past what was sent.
- The Source buttons are not narrowed (there are few, and hiding the way to
  change source while typing is confusing).
- Include/Exclude state of a hidden row is untouched. A "No matching filters"
  line when nothing in any list matches (id `filterNoMatches`). Clearing the
  text restores everything. The text is not remembered after the sheet closes.
- Web: the box stays Airing Filters only (its Category has its own box), per
  "never widen without asking"; only Apple changes.
- Typing on tvOS opens the system keyboard (a `TextField` as the groups
  field does); filtering updates as characters arrive, with the 250 ms
  debounce the remote group lookup already uses for the server part only.

Test: tvOS and iPad XCUITest on the test server's facet list (the existing
guide filter tests, `UITests/TV/TVTests.swift`, `UITests/Phone/PhoneTests.swift`):
type a fragment, rows narrow (assert counts of `facet-*` ids), non-matching
group headings gone, "No matching filters", clear restores, an applied
Include stays applied after being hidden and shown. Playwright: the existing
web `#fq` tests plus one that proves it narrows live on every keystroke.

## 5. Data and API changes (all items)

Server (`app/`), all free, no Plex, no unlock check:

| Change | File | For |
|---|---|---|
| Table `multiview_layouts` | `app/db.py` | 4.3 |
| `GET/POST /api/tv/multiview/layouts`, `.../{id}/rename`, `.../{id}/delete` | `app/routes/tv.py` | 4.3 |
| `POST /api/tv/live/{rec_id}/record` | `app/routes/tv.py` | 4.5 |
| Version bump `app/version.py` 1.5.59 -> 1.5.60 (patch only) | `app/version.py` | release |

No server change for items 3.1, 3.2, 3.3, 4.1, 4.2, 4.4, 4.6, 4.7, 4.8. No
`multiview` route or flag beyond the layouts table. Apple clients that do
not know the new routes are unaffected (older apps ignore them). The new
Apple code must tolerate an older server that answers 404 to the layouts and
record routes: the menu entries say "Update the CouchElephant server to use
this" instead of failing silently (**builder's call, minor**).

Apple (`clients/apple/`, private repo): `Shared/PlayerView.swift`
(4.1), `Shared/MultiviewScreen.swift` and `Shared/Multiview.swift`
(3.2, 4.4, 4.5, 4.6, 4.7), `Shared/MultiviewRules.swift` (`focusFrames`,
`wantsCaptions`, `chromeIdle`, `SavedLayout.featured`), `Shared/Hub.swift`
(4.2, 4.3), `TV/GuideView.swift` and `Phone/GuideView.swift` (4.2),
`TV/GuideFilterBar.swift` and `Phone/GuideFilterBar.swift` (4.8),
`Shared/SettingsView.swift` (4.7). Two Apple apps share multiview code
(`Shared/`), so tvOS and iPad get 3.2 (tvOS only), 4.1, 4.4 to 4.7 from one
change. The builder adds a thin `MultiviewLayoutsClient` in `Shared/` for the
four routes.

## 6. Per-client scope

| Client | Gets |
|---|---|
| Apple TV (tvOS) | Everything: 3.1, 3.2, 3.3, 4.1 to 4.8 |
| iPad | 4.1 (already on first bar, verify), 4.2, 4.4 to 4.8; 3.2 does not apply (no focus engine, but the profile button and add control still need a visible pressed/pointer state) |
| iPhone | 4.8 only (multiview is not offered) |
| Web | 4.8 already shipped (Airing Filters), regression test only. No multiview, so 4.3 to 4.7 do not apply. **Lead's call.** |
| Windows, Mac, Linux server apps | nothing (the server is unchanged except the new routes; no multiview client there) |

Per the lead's rule, Record, Focus view, Search Filters and the subtitle
setting are on every client that has the matching screen. Today that is the
table above; any future client with a multiview screen gets the same four.

## 7. Test plan

The rule from the owner's workflow applies: Apple items need XCUITest that
**clicks the UI** (never a unit test alone, never `ios-run` log reading), on
tvOS and iPad simulators, run in the funtimes VM like the other suites
(`ios-run`, test server on port 8790, Siri Remote through `XCUIRemote`).
Web items need Playwright (`tests/ui/`).

| Item | Unit / server (pytest) | Apple XCUITest (clicks) | Playwright (web) |
|---|---|---|---|
| 3.1 first overlay | none | tvOS: Multiview item on the first bar | none |
| 3.2 ring on Add | none | tvOS: `hasFocus` and probe ring on Add cell, add row, profile button; ring returns to tile | none |
| 3.3 hold-down | owned by the guide focus diagnosis | tvOS: hold Down from a program cell scrolls monotonically (from the diagnosis) | none |
| 4.1 one button | none | tvOS and iPad: first-bar button, menu entries with and without a saved layout, no `liveActions` row | none |
| 4.2 context option | none | tvOS and iPad: present live, absent future and ended | none |
| 4.3 saved layouts | `tests/test_multiview_server.py`: routes, validation, collisions, 30 limit, backup round trip, device key | tvOS and iPad: save, name collision replace, load (full and partial with no tuner), rename, delete, two devices see the same list (two app launches against one test server) | none |
| 4.4 auto-hide | none | tvOS and iPad: shown, hidden after idle (`-MultiviewChromeIdle 1`), press shows, hidden not focusable, profile hides alone, failed tile buttons stay | none |
| 4.5 record | route tests listed in 4.5, shared tuner | tvOS and iPad: Record in the tile menu, message, the recording appears on the server, other tiles keep playing | none |
| 4.6 Focus view | `MultiviewRulesUnitTests`: `focusFrames` | tvOS and iPad: enter, layout positions, fill order, return, remove featured, add in Focus view | none |
| 4.7 subtitles | `wantsCaptions` truth table | tvOS and iPad: each setting, ring move, normal toggle, via probe `:cc` | none |
| 4.8 Search Filters | none | tvOS, iPad, iPhone sim: type, narrow, no match, clear, applied state kept | `#fq` tests kept, one new live narrowing test |

Regression (must stay green, unchanged): `tests/test_multiview_server.py`,
the existing tvOS and iPad multiview suites (`UITests/TV/MultiviewTVTests.swift`,
`UITests/Phone/MultiviewTests.swift`) with ids updated only where 4.1 removes
the old row, the guide suites, `tests/ui/test_guide_large.py`,
`tests/ui/test_player_guide.py`. Single-channel live TV, including the Down
press opening the guide, behaves as before.

A real-device pass on the owner's Apple TV 4K (`AppleTV14,1`) before release
notes say it is done: the three bugs in the order the owner met them, then a
4-tile Focus view with the remote. Not a substitute for the XCUITests.

Release: patch bump to 1.5.60 only; server in the Release CI; TestFlight for
the Apple apps (standing OK for CouchElephant TestFlight); update the wiki
"Multiview" page and `docs/PENDING.md` (remove the section once shipped).

## 8. Non-goals

- Fixing or diagnosing the guide hold-down loop here (3.3 is a placeholder).
- A multiview screen on iPhone or on web; saved layouts or subtitle
  settings on web.
- Stopping a recording from a tile (Recordings does that).
- Per-person (profile) saved layouts: the server has no people for devices;
  one household list.
- Cross-device sync of the "last layout" (`multiviewLast`): stays per device.
- Changing the owner's chosen fill order, the 9-tile cap logic, or the
  per-count tile qualities beyond what 4.6 says.
- Gating any of this behind the server (it is free and MIT) or implying Plex
  is needed.
- A pixel-perfect match to Channels or YouTube TV for Focus view.

## 9. Open questions (only the owner can answer)

1. **Start new multiview session, from the player overlay.** The owner's
   note says it "opens the guide to pick the first channel". Today the
   playing channel is already tile 1 and the guide picks tile 2. Which
   should it be? (a) The playing channel stays as tile 1 and the guide picks
   the next one (this spec's default; nothing is stopped). (b) The guide's
   pick replaces the playing channel as tile 1, and the playing channel
   stops.

Everything else (idle time of 5 seconds, Focus view grid per count, the 30-layout and 40-character
limits, default layout name, record resolved by the server, the Settings
placement of the subtitle option) is settled above and marked builder's call
or lead's call; tell us if any should change after you try it.
