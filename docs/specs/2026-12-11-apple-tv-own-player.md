# Apple TV: our own player controls (1.5.75)

Owner approved 2026-12-11. On Apple TV, every playback (live TV, a recording
still being made, a finished recording) stops using Apple's stock player
screen (AVPlayerViewController) and uses AVPlayer on a plain picture layer
with controls we draw, the way YouTube TV and Sling do, and the way the
iPhone and iPad app already plays live TV.

## Why

Apple's stock player will not pause a live stream with less than about 75 s
behind it (measured in the simulator 12-11: refused at 8, 30 and 60 s,
allowed at 90, 120 and 150 s), and while the live item carries the program's
dates it keeps the Siri Remote's Play/Pause away from the app entirely (owner
reports e6189aa4 and dcc56b2a: no press, focus or command ever reached the
app while live TV played). Every fix since 1.5.64 fought that player. With
our own controls the app decides when pause is allowed, and no Apple update
to the stock player can change it.

## The end state

- One bar, ours. Apple's transport bar never appears in the player. Multiview
  tiles are not part of this change.
- The bar shows the program's start and end times 100% of the time it is up,
  from the first second of a tune.
- Play/Pause on the Siri Remote pauses and plays in every state: bar up, bar
  hidden, after Menu, at any time after tune-in. Select pauses and plays when
  the bar is up and no scrub is pending.
- Every job the stock player did is done by ours (table below). Nothing a
  person used before is lost.

## The look (owner's pick: "like Apple's, with times")

Close to the tvOS system bar people know:

```
  6:00 PM                                          7:00 PM
  [=====================|----------]...............   LIVE
                        6:41 PM
   [Skip ad] [Go to live] [Info] [Subtitles] [Guide] [Multiview]
```

- A thin bar along the bottom, inside the safe area.
- Live TV and a recording still being made: the program's start time at the
  left end, its end time at the right end. The recorded part is filled, the
  rest of the program is empty, the playhead is a teal mark with the time
  under it. A LIVE mark at the right of the bar, teal when at the live edge,
  dim when behind. With no guide data, the bar spans what can be played
  (the iPad's SeekSpan), the ends show those times.
- A finished recording: 0:00 at the left, the length at the right, the time
  under the playhead, the time left in small type after the right end
  (Apple's style).
- A row of buttons above the bar, focus moves into it with Up from the bar.
  Skip ad first when in a break. Go to live only on live and growing.
  Start from beginning only on recordings. Subtitles opens the captions and
  audio choices (the iPad's MediaMenu). Labels and accessibility identifiers
  keep today's names (`playerMultiview`, "Go to live", "Info", "Guide",
  "Multiview", "Start from beginning", `barSkipAd`).
- The channel header (logo, program) comes and goes with the bar, as now.
- Teal for the playhead, filled part and LIVE mark. Text in the app's text
  color on a dark scrim behind the bar.

## The remote

| Press | Bar hidden | Bar up, scrubber focused | Bar up, a button focused |
|---|---|---|---|
| Play/Pause | pause or play, bar up | pause or play (a pending scrub is committed first) | pause or play |
| Select | bar up (as today) | pending scrub: commit it. None: pause or play | that button |
| Left / Right click | back / ahead 10 s, bar up | move the pending scrub 10 s (held: faster) | move focus |
| Swipe left/right on the touch surface | bar up | move the pending scrub with the finger | move focus |
| Up | bar up | focus to the button row | nothing |
| Down | open the guide (live and growing) | hide the bar | focus back to the scrubber |
| Menu | close the player | pending scrub: cancel it. None: hide the bar | focus back to the scrubber, then as left |
| Hold Select or Play/Pause 0.6 s | Multiview (live and growing), as today | same | same |

- The bar hides 5 s after the last press while playing. While paused it stays
  up (as Apple's does).
- A scrub is pending until committed: the playhead and the time under it move,
  the picture does not. Commit seeks, clamped to what is held (the existing
  `seekProgram`). A commit made while paused stays paused.
- Never a pause the person did not ask for, never a play they did not ask for.

## Every job the stock player did, and what does it now

| Job | Ours |
|---|---|
| Hosts the picture, starts the controller | A tvOS picture host (`LivePictureView` / `AVPlayerLayer`), focusable, calls `controller.begin()` once |
| Bar spans the program, recorded part, live edge | Our bar from `ScrubModel` / `LiveScrub` / `ProgramBarText` (shared), SeekSpan fallback on tvOS too |
| Scrubbing (click, swipe, Select, Menu) | Pending-scrub state; `onMoveCommand`, a touch-surface pan recognizer, `seekProgram` |
| Play/Pause, Select pause | `togglePlay`, from `onPlayPauseCommand`, the focus host's presses and the now-playing session's commands, deduplicated |
| Bar menu items | Our button row, same actions and identifiers |
| Skip ad (beside the picture and on the bar) | A focusable Skip ad button, first in the row, and on the picture while the bar is hidden |
| Subtitles and audio panel, choice kept | `MediaMenu`, `chooseLegible` / `chooseAudible` (shared) |
| Info panel | `InfoPanel` sheet, as now |
| Captions drawn | `CaptionLines` above the bar (the iPad's), or the layer's own when that is not possible on tvOS |
| Menu hides the bar or leaves | `onExitCommand` as in the remote table |
| Down opens the guide | `onMoveCommand(.down)` with the bar hidden |
| Held Select / Play/Pause opens Multiview | Press handling on the focus host, `heldAt` guard kept |
| Header with the bar | As now, on `barVisible` |
| Nothing of the player while the guide is up | Player controls disabled and not focusable while the guide or second-channel pick is up |
| Now Playing and remote commands (Control Center, iPhone Remote) | `MPNowPlayingSession` with the player, our handlers on its command center |
| Screensaver held off while playing | AVPlayer's own `preventsDisplaySleepDuringVideoPlayback` (check it) |
| Frame rate and dynamic range matching | `avDisplayManager.preferredDisplayCriteria` from the asset when ready, cleared at the end |
| Pause when the app is put away | The iPad's background observer, on tvOS too |
| Loading and failed states | `LiveLoading`, `LiveNote`, `liveItemFailed` (shared) |
| VoiceOver | The bar's label, value and adjustable action (the iPad's) |

## What goes away on Apple TV

Everything that existed only to fight the stock player: `SystemPlayer` on
tvOS, program dates on the item (`applyProgramDates`, `programMetadata`,
`barProgram`, `datesAfter`), `pressSeen`, `keepPressPause`,
`resumeIfScrubStranded`, `pauseByPress`, `lastScrubMove`/`lastTick`/`ownSeek`,
`AppPlayPause` and its `sendEvent` swap, `lastBarAction`, the `lastRateChange`
guard and the 0.4 s "did the player act" re-check, `offerSkip`/`lay(on:)` on
the transport bar. Removed, not left beside the new code.

## Old fixes that must still hold (the regression list)

Each has a test that must pass on the new player (rewritten to read our bar
where it read Apple's):

- The first bar at tune-in shows the program's times.
- The bar spans the program; scrubbing back past the program start; scrubbing
  back stops at what is recorded.
- Play/Pause with the bar hidden pauses and plays; with the bar up pauses; two
  toggles 500 ms apart pause once; a pause right after Go to live is not undone.
- Menu after a pause leaves it paused.
- Skip ad moves past the break; Skip ad while paused plays; Skip ad pressed at
  the start still moves past; Skip ad is on the bar while it is up.
- Go to live, Info and Guide work; Multiview works from the bar.
- New: Play/Pause pauses 8 s after tune-in; Select pauses 8 s after tune-in;
  a scrub commits with Select and cancels with Menu; Menu with the bar hidden
  closes the player; a finished recording plays, resumes at its place, and
  Start from beginning works; Subtitles opens the choices.

## Not in this change

- iPhone and iPad (they already have their own live controls; finished
  recordings there keep Apple's player).
- Multiview tiles.
- The server: no server change is needed.
