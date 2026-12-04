# Multiview: several live channels on one screen

Status: design, 2026-11-29. Part 5 of `2026-11-27-january-launch.md`. Plan to
follow in `docs/plans/`. Where a decision is the owner's it says so; every
other decision is the designer's and the owner checks it with the spec.

## Why

Playoff Sunday has four games at once. Channels and YouTube TV both let a
viewer watch several channels on one screen, and the owner wants the same in
CouchElephant. Part 2 (`2026-11-27-several-tuners.md`) was written for this:
it counts free tuners across every box, so each tile can have its own tuner.

Today the Apple apps play one live channel. `Hub.watch` (`Shared/Hub.swift`)
asks `POST /api/tv/live/{vcn}`, waits until the recording is playable, and
opens `PlayerScreen` (`Shared/PlayerView.swift`) with one `PlayerController`
and one `AVPlayer`. The server makes one HLS viewing copy per live session
(`recorder.start_live`, `Converter`, `convert_args`).

Success: on the owner's Apple TV, a viewer on live TV opens Multiview, adds
three more channels from the guide, hears one of them, moves the sound with
the remote, makes one tile full screen, and leaves. All four tuners come back
within seconds. Nothing stutters for ten minutes.

## Owner decisions (2026-11-29)

- **Platforms:** Apple TV and iPad, in the launch spec. iPhone is not
  required.
- **Tiles hold live channels only.** No recordings.
- **Sound:** only the focused tile plays sound. Moving the focus moves the
  sound.
- **Up to 9 tiles.** The layout grows with the count:
  - 1 tile: full screen (ordinary live TV).
  - 2 tiles: the screen splits as Channels and YouTube TV split it.
  - 3 or 4 tiles: a 2x2 grid, using the same screen space Channels and
    YouTube TV give 4 tiles. The owner requires this match.
  - 5 to 9 tiles: a 3x3 grid.
  - The user adds streams as an option. Nothing forces more tiles.
- **The server stays free and complete (MIT).** Multiview is an app feature.
  Any server support must also serve the server's own web pages or be
  generic. No unlock check in `app/`.

## Owner decisions (2026-12-01)

The owner checked the designer's calls below. Each is settled unless marked.

- **Way in on Apple TV:** a long press on Select (or Play/Pause held) opens
  the small menu, AND the player gets an on-screen button: pressing up during
  live TV shows a row with **Add a channel** / **Multiview**. Both ways ship.
- **iPad:** the **Multiview** button in the player's top row. OK.
- **Guide:** **Add to multiview** in the channel menu; no way in from Home. OK,
  may change after use.
- **Layout measures:** the owner has no Channels app and has YouTube TV for a
  short time only. Measure YouTube TV on his Apple TV and iPad while he has
  it; take Channels' numbers from its published screenshots. OK.
- **Empty cells are Add a channel tiles.** OK, may change after use.
- **Menu with 2 or more tiles asks "Stop all N channels?"** OK.
- **Play/Pause pauses the focused tile only, which keeps its tuner.** OK, may
  change after use.
- **Change channel starts the new one before stopping the old.** OK.
- **Smaller tiles get smaller video (720 / 540 / 360), measured first.** OK.
- **Full screen keeps the others playing muted; full quality after 3 s.** OK.
- **Cap of 4 tiles on Apple TV until the device test.** OK.
- **No background play:** the Home screen stops every tile and frees every
  tuner. OK, kept simple for now.
- **Resume your last multiview** offered from the menu, never started by
  itself. OK.
- All designer's calls are now checked. Next: the plan.

## Goals

1. **Enter from live TV and from the guide**, add, remove, swap and focus
   tiles, make one tile full screen and back.
2. **One tuner per channel shown.** The same channel in two tiles shares one
   tuner (one session).
3. **A clear message when no tuner is free.** No tile ever takes a tuner a
   recording needs.
4. **Tuner use shown before adding**, so the viewer knows what the next tile
   costs.
5. **Cheap tiles.** Small tiles ask for less video where the server can give
   it, and the app caps tiles at what the device decodes smoothly.
6. **Captions on the focused tile.**
7. **A failed tile stays a small problem.** The others keep playing.
8. **Leaving frees every tuner promptly.**
9. **The last layout is remembered.**

## Non-goals

- iPhone. It runs the same code if it falls out cheaply, but nothing is tested
  or promised there.
- Recordings, or a recording that is still being made, in a tile. A channel
  that is recording can be a tile: it joins the recording's stream, as live
  viewing already does (`start_live` joins `recording_on`). The tile is live.
- Picture in picture, AirPlay and background play for multiview.
- Windows and Mac clients (part 6).
- Mixing sound from several tiles.
- Saving named layouts or presets.
- A multiview page in the server's web UI. The web player is not changed. The
  server work below is generic so a web page could use it later.

## Anti-goals (a failure even if it works)

- A recording is lost or delayed because a tile held a tuner. A tile always
  gives way, as live viewing does today (`_make_room`).
- A tile takes a tuner Plex holds. The box refuses it already, and we never
  ask for a named tuner.
- Any server code that reads an unlock state.
- A tuner left busy after the viewer left multiview.
- Sound from two tiles at once, even for a moment during a focus move.
- The 4-tile layout using less of the screen than Channels or YouTube TV.
- The app crashes or freezes the Apple TV at the tile cap.

## Design

### Entering multiview

- **From live TV (Apple TV):** the player's down-press opens the guide over
  the picture today (`SystemPlayer.Coordinator.downPressed`). Multiview needs
  a second way in that does not fight that. Design call: a long press on
  Select, or Play/Pause held, opens a small menu: **Add a channel**, **Multiview**.
  The first press of "Add a channel" opens the guide in a pick mode. Choosing
  a channel there starts multiview with the current channel as tile 1 and the
  pick as tile 2.
- **From live TV (iPad):** the player's overlay buttons (`PlayerScreen`'s
  top row) get one button, **Multiview**, with the same effect.
- **From the guide (both):** the channel menu (long press on Apple TV, context
  menu on iPad; `TV/GuideView.swift`, `Phone/GuideView.swift`) gets
  **Add to multiview**. With no multiview open, it opens one with that
  channel. With one open, it adds a tile.
- **From Home:** none. Multiview starts from a channel.

### Screen and state

A new `MultiviewScreen` replaces `PlayerScreen` while multiview is open.
`Hub` gets `multiview: MultiviewModel?` next to `playing`, and opening
multiview closes the single player first (its session moves into tile 1, so
the tuner is not given back and asked for again).

`MultiviewModel` owns the tiles (up to 9, in order), the focused tile, the
layout, and the full-screen tile if any.

`PlayerController` is too heavy for a tile: it sets up Now Playing, remote
commands, the audio session, PiP, keepalive reporting and ad breaks. A new
`TilePlayer` (in a new `Shared/Multiview.swift`) wraps one `AVPlayer` and
shares only the pieces that stay the same: `PlayerController.makeItem` (the
URL, the loopback proxy and the pinned headers), and the live keepalive and
stop calls. The builder extracts what both need rather than copying it.

Each `TilePlayer` shows its video in a bare `AVPlayerLayer` view, with no
`AVPlayerViewController`, so a tile has no transport bar and no system focus
ring. Our own focus ring and name label draw over it.

The layer view starts from tile 1's existing session. The tile list holds
(channel number, name, session id, state).

### Layout

Gaps and margins: the owner requires the 4-tile layout to match Channels and
YouTube TV in screen space. Designer's call on how to make that true: before
the build, take screenshots of both apps with 2 and 4 tiles on the owner's
Apple TV and iPad, and measure outer margin, gap, and tile size as fractions
of the screen. The builder codes those numbers as constants with a comment
naming the source, and the XCUITest checks the tile frames against them. The
spec's working numbers, until measured: no outer margin beyond the TV safe
area the player already respects, a 12 pt gap on Apple TV (8 pt on iPad), and
tiles of equal size filling the rest.

| Tiles | Layout | Note |
|---|---|---|
| 1 | full screen | ordinary live TV, no multiview chrome |
| 2 | two halves side by side | designer's call: side by side, as both apps show it |
| 3 | 2x2, one cell empty | the empty cell is an **Add a channel** tile |
| 4 | 2x2 | |
| 5 to 9 | 3x3, empty cells are **Add a channel** tiles up to 9 | |

Going from 4 to 5 tiles changes the grid for every tile. Moving a tile's
video from one frame to another must not reload it: the `AVPlayerLayer`
resizes with an animation of 0.25 s, and the stream keeps playing. Removing
down to 4 tiles goes back to 2x2.

The empty **Add a channel** cell is not shown at 9 tiles. With 2 tiles there
is no empty cell, and the add action lives in the menu below.

### Focus and sound

- **Apple TV, Siri Remote:** the focus engine moves between tiles with the
  directional swipes and clicks. One tile is focused at all times (a thick
  ring in the app's accent color, and its name label brighter). Moving focus
  sets that tile's player unmuted and every other tile muted, in one step on
  the main actor (mute the old tile first, then unmute the new one, so no
  moment has two). Focus never lands on an empty tile before the tiles.
- **Select** on a tile: make it full screen (below). **Long press** on a tile:
  the tile menu (below). **Menu** (back): if a tile is full screen, back to
  the grid. Otherwise leave multiview (below), after one confirm when more than
  one tile is open ("Stop all N channels?" with **Stop** and **Keep watching**).
- **Play/Pause** on the remote pauses and resumes the focused tile only.
  Pausing a live tile holds its tuner for the pause limit, as a paused live
  session does today (`recorder.pause_limit`); the tile shows a pause mark.
  The keepalive says `paused=1` for that tile only.
- **iPad, touch:** a tap on a tile focuses it (sound moves). A second tap, or
  a double tap, makes it full screen. A long press opens the tile menu.
  Dragging a tile onto another swaps them. A pinch out on a tile makes it full
  screen, a pinch in goes back. A two finger swipe down, or the close button
  top left, leaves multiview. A hardware keyboard: arrow keys move focus,
  Return makes full screen, Escape goes back.

### Tile menu

Long press (Apple TV) or long press (iPad) on a tile shows:
**Full screen**, **Swap with...** (then pick another tile), **Change channel**,
**Closed captions** (focused tile only; see below), **Remove**.

"Change channel" opens the guide in pick mode. The old session stops when the
new one is playing, in that order, so a failed change leaves the old tile
alone. This differs from `Hub.watch`, which gives the tuner back first: a tile
change must not leave a hole in the grid. It does mean a house with every
tuner busy cannot change a tile in place. For that case the menu says "Remove
this tile first, then add." Designer's call: tile changes are rare enough that
this is fine.

**Swap** exchanges two tiles' positions only. Sessions and players do not
change, so nothing reloads.

**Remove** stops that tile's session now (`POST /api/tv/live/{id}/stop`), then
re-lays the grid. Removing the last tile leaves multiview. Removing the
focused tile moves focus to the nearest one.

### Add a channel and tuner use

Adding goes through the guide in pick mode: the guide opens with a banner at
the top, **Adding to multiview: 2 of 4 tuners in use**, that stays while the
guide is open. It reads `GET /api/tv/tuners` (`free`, `total`, and the
per-tuner `state` of `free`, `ours` or `other`) the way Settings does
(`Shared/TunerBoxes.swift`). The banner counts "in use" as total minus free.

It also says what each pick costs: a channel that is already a tile, or is
recording right now, costs no tuner (it shares), and the guide row says
**On screen** or **Recording, no extra tuner**. A channel that no free tuner
can carry is grayed with **No free tuner**. (`tuner.free(vcn)` already counts
only boxes that carry that channel; the app asks per channel only when the
row is on screen, or reads one answer for all, builder's call.)

The number is a hint. The server is the judge: the add can still be refused
(a recording took the last tuner a moment ago), and the app says so as below.

### No free tuner

When `POST /api/tv/live/{vcn}` finds no tuner, the tile never appears, and
a message shows over the grid for 6 seconds, in plain words:

> No free tuner for 41.1. All 4 are in use: 3 by multiview, 1 by a recording
> of Chiefs at Bills. Remove a tile or wait for the recording to end.

The sentence is built from the `/api/tv/tuners` answer: "by multiview" for
`ours` tuners the app itself holds, "by a recording of ..." for the recording
labels, "by another app (Plex or something else)" for `other`.

**Server rule, written down because it matters:** a tile never steals a
tuner from a recording. `_make_room` runs only for a recording that is due,
and only ever ends a live session. Nothing in this part adds a path that ends
a recording for a tile. A tile that a recording takes the tuner from ends
with the message **Ended: a recording of Chiefs at Bills needed this tuner**,
and its cell becomes an **Add a channel** cell. (It must not just go black.)

The server today starts the session, then finds out in `tick()` whether
a tuner is there. The builder checks what `live_start` returns when the box
answers 503: the multiview needs it to be a fast refusal with the reason, not
a session that waits and then times out after the 45 poll loops in
`Hub.whenReady` (about 67 seconds). If it is not, the fix is generic and
belongs in `app/routes/tv.py` and `recorder.start_live`: refuse at once when
`tuner.free(vcn)` is 0 and nothing can be joined, with HTTP 409 and the
message above. The web pages gain the same clear message for free. No unlock
check.

### Full screen and back

Select (or double tap) on a tile makes it full screen. It is the same
`AVPlayerLayer` growing to the whole screen, so the stream does not restart.
The other tiles keep playing, muted, under it, at their small size. Full
screen shows the usual transport overlay for that one tile for 4 seconds, with
the channel name, and the same Down-press opens the guide as live TV does.
Choosing a channel there from full screen changes the tile (add flow above).
Menu (or a pinch in, or Escape) returns to the grid with focus on that tile.

While one tile is full screen, the others keep their sessions: that is what
makes going back instant. Designer's call, with a cost: they still decode.
With more than 4 tiles, the others drop to the lowest-cost state the test
below allows (video off, session kept, see "Decode limits").

### Per-tile quality

What the server makes today (`app/recorder.py`): one HLS copy per live
session, at the broadcast's size, with no scaling. Hardware: VAAPI, constant
quality (`-rc_mode CQP -qp 24`), because the free Intel driver offers no
bitrate mode. Software: `libx264 -preset veryfast -crf 21 -maxrate 8M`. The
audio is AAC 160k stereo (and a copy of 5.1 when surround is on). There is
no smaller variant and the playlist is not a master list with several
renditions. 1080i sport therefore reaches a 1/9th tile as full 1080 at 60
fields a second, which is the worst case for the device and for the server's
upload.

Designer's call, in two steps, measured before decided:

1. **Ask first for a size, generic.** `POST /api/tv/live/{vcn}` takes an
   optional `height` (240 to 1080, rounded to 360, 540, 720 or full; absent
   means full, as today). A live session started with a height scales in the
   encoder (`scale_vaapi=h=N` on the hardware path, `scale=-2:N` before
   `libx264`) with the same quality setting, so small frames cost less to make
   and send. The size is part of the session: one channel at two sizes is two
   sessions, but the same tuner (the broadcast file is shared, as now: the
   second converter reads the same capture). Builder's call whether that is a
   second `Converter` on the same `Job` or a second `Job` that follows the
   first; the tuner count must not change.
2. **A channel that is recording** serves the recording's own copy at full
   size, and a tile joining it gets that. That tile pays the full decode.
   Designer's call: a small variant of a recording is not made. (It would add
   an ffmpeg per recording.)

Tile size asks, as defaults: 2 tiles: 720. 3 to 4 tiles: 540 (Apple TV
1080p: each is 960 by 540 anyway). 5 to 9 tiles: 360. The focused tile may be
moved up one step if the measured test shows the device can do it. A tile made
full screen reconnects to a full-size session only when it stays full screen
for more than 3 seconds, so a quick peek does not cost a restart (builder
finds whether a new session at full size can start before the old one is
dropped, and drops it when the new one plays).

Cost to say plainly: each smaller size is one more ffmpeg on the server's
CPU or GPU. On the owner's hardware (VAAPI) that is cheap. A CPU-only box may
not keep up with nine software encodes; the soak test below finds the limit
and the server's session count is capped by that result and said in Settings
(designer's call: a plain "the server can feed N tiles" line, shown only when
it is lower than 9).

If the measurement says scaling on the server buys little, step 1 is dropped
and tiles take full size. The app-side cap below still holds. The spec is
updated in that case, since it changes what "cheap tile" means.

### Decode limits

What is known:

- No Apple document gives a number for simultaneous `AVPlayer` instances or
  video decoders on Apple TV. An Apple Developer Forums thread
  ([How many instances of AVPlayer are allowed?](https://developer.apple.com/forums/thread/28714))
  reports about 7 players on screen at once on the Apple TV with tvOS 9.1,
  and an Apple reply says that with no documented figure there is no
  promise, and the number depends on OS version and device. It is a 2015
  report on old hardware and OS.
- Apple ships its own multiview on Apple TV 4K, up to four streams in a grid
  ([Engadget](https://www.engadget.com/2192442/apple-tv-4k-multiview-sports-live-events/)).
  That tells us four streams are within what the hardware does when the
  service sends suitable video. It does not tell us nine.
- YouTube TV lists the Apple TV 4K among its multiview devices, up to four
  streams, and has a Device Capabilities screen because not every device
  copes ([YouTube TV Help](https://support.google.com/youtubetv/answer/7129767)).
- Other makers report that cheap streaming sticks choke after 2 to 4 streams
  (a [TiviMate guide](https://tivimateplayer.co.uk/), anecdotal, other
  platform).

The designer's reading: four tiles is safe; nine on one Apple TV is unproven;
iPad depends on the model. The decoder is shared hardware (VideoToolbox) with
a limit on pixels per second, not on player count, so smaller tiles should
raise the number of tiles that fit.

**Measured test (a build step, before the cap is fixed).** A debug screen in
the app (`#if DEBUG`, in the TV and iPad targets) opens N tiles of one
channel's test stream at a set size and codec and reports for five minutes:
dropped frames per tile (`AVPlayerItemAccessLog`'s `numberOfDroppedVideoFrames`),
stalls, `AVPlayerItem.status` errors, seconds to first frame, app memory and
whether the OS ended the app. Grid: N of 2, 4, 6, 9; size of 1080, 540, 360;
for 1080i/60 and 720p/60 sources; with every tile live from the server. A run
passes when every tile shows under 1 percent dropped frames and no stall over
2 seconds and no memory warning, for the whole five minutes. Run on the
owner's Apple TV (model and tvOS recorded) and on his iPad (model recorded),
and on any other Apple TV or iPad he has.

The result sets two constants, `maxTiles` per device class, and the size per
tile count. **Fallback cap, until the test says otherwise:** 4 tiles on Apple
TV and iPad, 540 high for 3 to 4, 720 for 2. If the test passes 9 at 360, 9
ships; if it passes only to 6, the cap is 6 and the third column of the grid
is the "grid for 5 to 6". Anything over the cap disappears from the add
flow: the add button shows **Most this device plays: N**. The cap is chosen
by device model identifier plus a floor, so an old iPad cannot take 9 because
a new one can.

The result is written into this spec (a "Measured" section, as in the
several-tuners spec) when it is known.

### Captions

Only the focused tile shows captions. The broadcast's captions travel inside
the video (`master_playlist` adds the CC1 line), so a tile can turn them on
through its `AVMediaSelectionGroup` the way `PlayerController.applyCaptions`
does. The on or off choice is the app's existing setting (`captionsKey`), and
applies to whichever tile has focus: moving focus turns captions off on the
old tile and on in the new one, together with the sound. A tile with no
caption track shows nothing and says nothing. Captions are drawn over a
tile at its small size: text size follows the tile height, no smaller than
the system minimum, since a 360 tile with captions on a 4K TV is still large.
Designer's call: in 5 or more tiles the captions text on the focused tile may
be hard to read; it is allowed and the viewer can make the tile full screen.

### A tile fails to tune or stops

Each tile has its own state: **tuning**, **playing**, **buffering**, **failed**.

- **Tuning:** the channel name over a dark tile with a small spinner. The poll
  in `Hub.whenReady` becomes a per-tile task, so one slow tile does not block
  the others. The limit stays 45 polls, then the tile fails.
- **Failed** (no tuner, channel refused as encrypted or ATSC 3.0
  (`tuner.check`), no signal, the video did not start, or the player item
  failed): the tile shows the reason in words, **Try again** and **Remove**.
  The others keep playing. The session of a failed tile is stopped
  (`/api/tv/live/{id}/stop`) so no tuner is held by an empty tile. **Try again**
  starts a new session.
- **Stalled mid-play:** `AVPlayerItem` reports a stall: the tile shows
  **Buffering** after 2 seconds. After 15 seconds the app asks the server for
  the session again (as `PlayerController.watchForFailure` does for one
  player) once, then fails the tile.
- **The server ended the session** (a recording took the tuner, the
  12-hour limit, or a restart): `keepalive` returns 404. The tile fails with
  the server's reason when it has one, else "The server ended this channel."

A failed tile never makes the grid reflow by itself. Its cell stays until the
viewer removes it.

### Leaving multiview

Menu from the grid (after the confirm), the iPad close button, or the app
leaving the foreground for more than a short time: every tile's session stops
in one batch of `POST /api/tv/live/{id}/stop` calls, sent together, before
the screen goes away, and the app does not wait on slow replies. A call that
fails is retried once, then left to the server's idle close
(`LIVE_IDLE_SECONDS`, 60 s, with no keepalive). Because each tile keeps
sending a keepalive while it plays, and none while it is gone, the worst case
is about a minute.

If the app is killed, tuners return after that same minute. That is the
existing behavior for one player and is enough.

Designer's call: when an app goes to the background on iPad or the Apple TV
goes to the home screen, multiview stops all tiles (no background play). The
single player's Background play setting does not apply.

A test must show the free count goes back to the starting number within 5
seconds of leaving (server side), not the 60 s idle path.

Each tile sends its keepalive itself, every 15 seconds. A grid of 9 sends 9
small posts, staggered so they do not arrive together. (Builder's call
whether to add one batch route; see "Left to the builder".)

### Remembering the layout

The app stores the last layout: the list of channel numbers in tile order,
the focused tile, and the count. It is per device, in `UserDefaults` (as the
captions setting is), and is not sent to the server.

It is used in one place only: opening Multiview from the menu, with no
channel chosen, offers **Resume your last multiview (4 channels)**. It
fetches each channel's sessions in order, stops adding at the first refusal, and
tells the viewer how many started. Starting multiview from a guide channel
with **Add to multiview** starts with that channel only. A saved channel that
no longer exists in the lineup is dropped quietly.

Nothing starts by itself when the app opens. A viewer who leaves with 4
tiles does not find 4 tuners busy later.

### Server changes

Few, generic, no unlock check:

1. **Fast refusal** from `live_start` when no tuner is free and nothing can
   be joined (see above). Also for the web player.
2. **Optional `height`** on `POST /api/tv/live/{vcn}` (see "Per-tile
   quality"). Absent means today's behavior. The web player can use it too.
3. **Sessions listed:** `GET /api/tv/tuners` already says what holds each
   tuner. It adds, per `ours` tuner, the live session id and the channel, so
   the "3 by multiview" sentence and the stale-session check can use it.
   Builder's call whether this is the same route or a small new one.
4. **Free after stop:** `stop_live` already ends a session at once. Check
   the converter and the capture stop on the same tick, and the box's
   `/status.json` shows the tuner free within 3 seconds. If a stop leaves the
   tuner held (a slow ffmpeg exit), fix it here.

Nothing else on the server changes. In particular no `multiview` route and
no flag.

### Files

- New: `clients/apple/Shared/Multiview.swift` (model, tile player, tile
  view, layout), `clients/apple/Shared/MultiviewScreen.swift` (the screen,
  focus, menus, messages), a pick mode in the two `GuideView.swift` files
  (`TV/`, `Phone/`).
- Changed: `Shared/Hub.swift` (`multiview`, add, remove, stop all, resume),
  `Shared/PlayerView.swift` (extract the item and keepalive pieces;
  the multiview entry in `PlayerScreen` and the long press menu in
  `SystemPlayer.Coordinator`), `TV/RootView.swift` and `Phone/RootView.swift`
  (present `MultiviewScreen` over `hub.multiview`), `Shared/TunerBoxes.swift`
  (read the free count for the banner).
- Server: `app/routes/tv.py` (`live_start`), `app/recorder.py`
  (`start_live`, `convert_args` for the height), `app/tuner.py` (nothing,
  unless the refusal needs a helper).
- Docs: README feature list for the apps, `docs/CHANGELOG`, wiki page
  "Multiview".

## Testing

Testing is never cut (launch spec).

- **Server tests** (several live streams at once, the existing fake HDHomeRun
  started with several tuners and `teststreams.py` as the source):
  - Four live sessions on four tuners at once, each playable, free count 0,
    then all stopped and free count back at 4 within 5 seconds.
  - A fifth session while all four are held: a fast 409 with the reason, and
    no session row left behind.
  - Two sessions for one channel: one tuner, one capture.
  - A live session on a channel that is recording joins it, no extra tuner.
  - A recording that comes due while four tiles are open: one live session
    ends (never the recording), the tile's keepalive returns 404, and the
    recording starts.
  - `height` produces a smaller copy (ffprobe the segments: 360 high at
    `height=360`), on the software path in CI and VAAPI where the box has it,
    and absent `height` is byte for byte today's command.
  - Nine sessions with `height=360`, then all stopped, no process or file
    left (the `rec_dir` is gone, no ffmpeg running).
  - Soak: the concurrency the owner's box can do, found and written down,
    which sets the "server can feed N tiles" line.
- **XCUITest, Apple TV** (against the test server on 8790, which serves fake
  streams, run in the funtimes VM like the other suites; the Siri Remote is
  `XCUIRemote`): open multiview from live TV and from the guide; 2 tiles
  split; 3 and 4 tiles give 2x2 with the tile frames the measured numbers
  say; the 5th tile gives 3x3; focus moves with the remote and the sound
  follows (read from a `TestProbe`: which tile is unmuted, only one at a
  time); Select goes full screen and Menu goes back; swap; remove down to 1
  and the multiview closes into ordinary live TV; no free tuner shows the
  message with the right counts; a failed tile shows its reason and the other
  tiles go on; leave stops every session (the test server's session list is
  empty); the last layout resumes.
- **XCUITest, iPad:** the same, with taps, double tap, long press, drag swap
  and pinch, in portrait and landscape and in Split View at half width
  (designer's call: Split View uses the same layouts at the smaller size, 4
  tiles at most).
- The test server's fake streams are short loops, so a tile can reach its
  end. The test streams must loop for the length of a test, and the
  `TestProbe` reports a tile that ended.
- **Real-device test, the owner's Apple TV and iPad:** with the owner's
  four-tuner setup (the FLEX 4K plus a second box, as in the several-tuners
  real test) and LAN test streams, never a real channel. Run the decode
  limit test above, then ten minutes of 4 tiles with focus moving every 15
  seconds, then 6 and 9 if the limit says so. Record dropped frames, stalls,
  heat (the Apple TV's temperature is not readable, so note whether the box
  stays responsive), the server's CPU or GPU, and whether the free count
  returns after leaving. One run with real over-the-air channels, with the
  owner watching, after the test streams pass.
- Regression: the existing server suite and both existing XCUITest suites,
  unchanged. Single-channel live TV must behave as before, including the
  guide-over-player Down press.

### Measured, 2026-12-03

- **Server VAAPI soak** (Intel Core i5-1135G7 Iris Xe, 9 synthetic 1080i/720p
  channels, 5 min per count): 9 of 9 concurrent channels passed at Full size
  (1.000x, loadavg 6.76), 540p (1.000x, loadavg 5.61), and 360p (1.000x to
  1.017x, loadavg 7.05). `live_copies_max` stays `0` on this hardware.
- **Apple TV 4K (`AppleTV14,1`, tvOS 27.2.1) decode test** on real 1080i
  broadcast streams (5 min each):
  - 4 tiles, Full: 0 dropped of 70,367 frames, 107 MB memory, 0 memory
    warnings, first frame 0.5 s, one startup live-edge stall (7.1 s).
  - 9 tiles, Full: 0 dropped of 157,595 frames, 110 MB memory, 0 memory
    warnings, first frame 2.8 s, one startup live-edge stall (6.5 s), smooth
    and usable by eye.
- **Decision:** `MultiviewRules.cap(model:)` raised to 9 for `AppleTV14,1` and
  newer; older Apple TVs and iPad stay at 4 until tested. Keep
  `720`/`540`/`360` scaling active for lower bandwidth and lighter decode on
  smaller tiles.

## Build order (for the plan)

1. **Server first.** Fast refusal, `height`, session ids in the tuner list,
   stop checks, with their tests. Ships on its own: web pages and the
   current apps are unaffected.
2. **Decode limit test screen** and the measured run. Sets the cap, the sizes
   and, if scaling does not help, drops `height`. Report to the owner.
3. **Model and layouts:** `MultiviewModel`, `TilePlayer`, the grid for 2, 3,
   4 and 5 to 9, against the test server. Entering from the guide only.
4. **Focus, sound, captions, full screen, swap, remove, tile menu.**
5. **Messages:** no free tuner, failed tile, ended by a recording, tuner use
   banner.
6. **Entering from live TV, leaving, remembering the layout.**
7. **XCUITest on both platforms, then the real-device runs.** Wiki and
   release.

Each step ships if it is complete and tested. If time runs short the cap
stays at 4 and nothing else is cut (launch spec: this piece may move after
the launch, and testing does not).

## Left to the builder

- Layout constants once measured, within the 4-tile rule.
- Whether the tile uses `AVPlayerLayer` directly or `AVPlayerViewController`
  with controls off, if the layer cannot take tvOS focus cleanly.
- Whether one batch route for keepalives and stops is worth adding, or the
  per-session calls stay.
- Whether a second `Converter` or a second `Job` carries the sized copy.
- The exact words of the menus and messages, within the house style, and
  within the rule that a message says what happened and what to do.
- Animation timing for the grid change.
- Which tvOS gesture or button opens the first menu from live TV, if the long
  press on Select clashes with the system player. It must not use Down.
