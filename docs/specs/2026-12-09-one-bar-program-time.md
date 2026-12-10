# One bar shows program time on live TV (1.5.64)

Status: design approved by the owner on 2026-12-09. This spec records it; it
does not reopen it.

## Goal

On live TV there is exactly ONE scrub bar on every screen. When the viewer
tunes a live channel, that bar shows:

- the current program's full scheduled span, from its start to its end;
- where playback is inside that span;
- which part the server has actually recorded, so the viewer can see how far
  back (and forward, toward live) they can go.

When a program ends the bar moves on to the next program. There is never a
second bar anywhere. Recordings keep today's normal controls.

## Why 1.5.62 was pulled

1.5.62 drew a new program bar over the player and left Apple's own bar (and the
browser's native bar) in place, so live TV showed two bars, and captions sat on
the new one. 1.5.63 removed it. The lesson
(`feedback-change-the-existing-control`): change the control the viewer already
has, or replace it so ours does every job it did. Never sit beside it.

## Background: what the prototype proved

The 2026-12-09 prototype (scratchpad `scrubspike/memo.md`, tvOS and iOS 27.2
simulators, Xcode 27.2) found:

- **tvOS:** `AVPlayerItem.externalMetadata` with
  `AVKitMetadataIdentifierExactStartDate` and
  `AVKitMetadataIdentifierExactEndDate` (values `NSDate`) makes the system
  transport bar span the program: start and end clock labels, the recorded part
  filled from the copy's first segment to the live edge, the unrecorded part
  before the tune and the future part empty, a playhead with the wall-clock
  time, and the LIVE marker. The Siri Remote scrub stops at the first recorded
  second. Replacing the metadata while it plays re-scales the bar and changes
  the title. Our live playlist is already the right shape: an `EVENT` playlist
  with `EXT-X-PROGRAM-DATE-TIME` (`app/recorder.py`, ffmpeg
  `program_date_time`).
- **Playlist tricks do not work** (`EXT-X-GAP` padding, padding to the end, a
  date jump): the bar mislabels or the player stalls. The playlist stays as it
  is, with continuous dates.
- **iPad and iPhone:** the iOS 27.2 SDK has no such keys, and passing the tvOS
  ids does nothing. `AVPlayerViewController`'s slider only ever spans the
  seekable copy. So on live, Apple's controls are hidden and ours replace them.
- **Web:** the native `<video controls>` bar cannot be widened. On live, it is
  replaced by ours.

## Which sessions count as live

"Live" in this spec is the existing `wantsScrub` rule from 1.5.62:

- a live session (`recording.kind == "live"`, `isLiveSession`), or
- a live tune that joined a recording CouchElephant is making
  (`playback.start == .live && recording.isRecording && !recording.byPlex`; on
  the web `at === 'live' && !r.complete && r.recorded_by !== 'plex'`). Those
  ask `/now` with `live=1`.

Everything else (a finished recording, a recording opened from the start or a
resume, a Plex recording in progress, a cut version) is a recording and keeps
today's controls, unchanged.

The live/recording decision is made once, when the player opens, from the
playback. It never flips mid-play, so a viewer never sees one kind of bar
replaced by the other.

## Server

No server change. `GET /api/tv/recordings/{id}/now` already returns `scrub`
for both kinds of live (see `docs/API.md`), unchanged since 1.5.62:
`fallback`, `title`, `begins_at`, `ends_at`, `duration`, `position`,
`captured`, `player_captured`, `player_offset`, `started_at`, `live_edge`.

- iPad, iPhone and web draw from the whole `scrub` object.
- Apple TV reads only `scrub.begins_at`, `scrub.ends_at` and
  `scrub.fallback`. It reads them from `scrub`, not from `program`: with no
  guide data `program.begins_at`/`ends_at` fall back to the session's own
  times, which are not a program, while `scrub.fallback` says so plainly. For a
  game in overtime `scrub.ends_at` is already stretched to the newest captured
  second.

The Swift `NowShowing` model does not decode `begins_at`/`ends_at` and does not
need to.

Test fixtures only (not product): a fake-tuner stall hook so the Apple and
web tests can force a mid-program hole (see the plan).

## Per platform

### Apple TV (tvOS)

- Keep `AVPlayerViewController` and its transport bar. It is the one bar.
- On live, set the live `AVPlayerItem.externalMetadata` to:
  `AVKitMetadataIdentifierExactStartDate` = `scrub.begins_at`,
  `AVKitMetadataIdentifierExactEndDate` = `scrub.ends_at`.
  No `commonIdentifierTitle`: the system title line stays empty, because our
  channel header already names the program and a second title would show it
  twice (ruling, 2026-12-09).
- When `/now` answers with a different `begins_at`, `ends_at` or `title`
  (the next program, a game running long), replace the metadata on the same
  item. Never replace the item, never re-tune, never seek.
- `/now` is asked when the player opens, when the transport bar comes up (as
  today), once a minute (as today), and at once (at most every 3 s) when the
  playhead's program position goes past `duration + 2` or below `-2`
  (`LiveScrub.isOutside`), so the bar moves on at the program boundary within
  a few seconds.
- No `scrub` in the answer (an older server), or `scrub.fallback == true` (no
  guide data): no dates are set, so Apple's normal live bar shows, as in
  1.5.63.
- Recordings: unchanged. `StreamItem.metadata` keeps returning `[]` on tvOS
  for them.
- No overlay bar of any kind on tvOS. `NowHeader` stays (it is a header, not a
  bar). The removed 1.5.62 `timeToSeekAfterUserNavigatedFromTime` snap is not
  brought back: with the dates set, AVKit itself holds the scrub to what is
  recorded.
- The bar's custom menu items and contextual action keep working exactly as
  today: Info, Go to live, Guide, Multiview, Start from beginning (recordings
  and joined recordings that have a beginning), Skip ad. Down still opens the
  guide while the bar is down; held Select or Play/Pause still opens
  Multiview.

### iPad and iPhone (iOS)

- Recordings: unchanged, `AVPlayerViewController` with its own controls.
- Live: Apple's playback controls are hidden and ONE control layer of ours
  replaces them, in the same places Apple's were:
  - Top row: Close (Done), Picture in Picture, AirPlay (`AVRoutePickerView`),
    then the existing overlay buttons (info, Guide, Multiview, From start where
    it applies, Live).
  - Center: play/pause, and back 10 s / forward 10 s, the same as Apple's live
    controls.
  - Bottom: the program bar (recovered `LiveScrubBar`), with the start and end
    clock labels, the recorded slices filled, the playhead, and a "LIVE" mark
    at the live edge; a subtitles and audio menu button beside it.
- The bar: a tap or drag on the track seeks; a place outside what is recorded
  goes to the nearest recorded edge (`LiveScrub.playerTime(forProgram:)`).
  Only a touch that starts and ends on the track seeks.
- Picture in Picture: `AVPictureInPictureController`. The live picture is
  hosted on an `AVPlayerLayer` view on live (as Multiview's tiles already are),
  because `AVPlayerViewController` has no public way to start Picture in
  Picture from a button of ours. The existing rules keep holding: Background
  play on means it starts on its own when the app is put away
  (`canStartPictureInPictureAutomaticallyFromInline`), `pipActive` and
  `pipStopped()` are set the same way, and the restore button returns to the
  player.
- AirPlay: `AVRoutePickerView`; `allowsExternalPlayback` stays on.
- Subtitles and audio: a `UIMenu` built from the item's legible and audible
  `AVMediaSelectionGroup`s, sharing `captionsOn` and the saved caption choice
  with recordings.
- Now Playing and the lock screen keep working (the controller already writes
  them when Background play is on; on live the system's own writer is gone, so
  ours writes them on live always).
- Show and hide: a tap on the picture shows the layer; it hides 3.5 s after
  the last touch while playing and stays while paused (the existing
  `showBar`/`hideLater`/`screenTapped` rules). A tap on any control of ours
  keeps it up. A swipe up or down still opens the guide.
- VoiceOver: with VoiceOver on, the layer does not hide on its own (as Apple's
  controls do). Every control has a label. The bar is one adjustable element
  ("Program bar"), its value said as clock time and how much is recorded, for
  example "10:04 PM, 6 minutes recorded"; swipe up/down steps 10 s. The test
  value stays machine-readable through the existing `ScrubReading` format in
  a DEBUG-only identifier, not in what VoiceOver reads.
- Skip ad: stays bottom trailing, moved up so it sits above our bar, not on
  it.
- No guide data: the bar shows the time on the channel (`fallback`), in
  minutes, as 1.5.62 did. Before the first `/now` answer, or with an older
  server that sends no `scrub`, the bar spans the player's seekable range with
  no clock labels. Either way there is still exactly one bar.

### Web

- Recordings: unchanged, native `<video controls>`.
- Live: the `controls` attribute is removed and one control row of ours
  (recovered from `bf8466b^`, extended) sits under the picture: play/pause,
  the program bar, mute and a volume slider, captions (the existing `#tvpcc`
  button moves into the row), audio track choice where hls.js lists more than
  one, and fullscreen.
- Fullscreen is on the player wrapper (`requestFullscreen` on `.tvplayer`'s
  picture box), so the row stays visible in fullscreen.
- The bar is a real `role="slider"` with `aria-valuemin`/`aria-valuemax` set to
  the program span, `aria-valuenow`, and `aria-valuetext` such as
  "10:04 PM, 6 minutes recorded".
- Keys: Left/Right step 10 s, Home goes to the first recorded second, End to
  live, Space or K plays and pauses, M mutes, F toggles fullscreen, C toggles
  captions. Every control is reachable by Tab and has a visible focus ring.
- The existing header buttons (From the start, Live, info, Guide) stay where
  they are.

## Edge cases (each one has a test that forces it)

| Case | Apple TV | iPad / iPhone | Web |
|---|---|---|---|
| Fresh tune mid-program | dates set; filled from the tune to live, empty before | same, drawn by ours | same, drawn by ours |
| Program ends while watching | metadata replaced within a few s: new start and end (the header shows the new title); same session, still playing | bar re-windows to the next program; same session | same |
| Copy starts before the program (tuned or recorded before it began; a joined recording with padding) | scrub back past the program start: see "Scrubbing before the start" below; never a stall or black picture | the bar follows the playhead: a playhead in the earlier program re-asks `/now` and the bar shows that program | same as iPad |
| No guide data | no dates: Apple's normal live bar | fallback bar: time on the channel, in minutes | same as iPad |
| Older server, no `scrub` | no dates | bar spans the seekable range, no clock labels | same |
| Mid-program tuner hole | not drawn (accepted limit) | drawn as an empty slice; a seek into it goes to the nearest recorded edge | same |
| Joined recording (live tune joined a recording of ours) | dates from `scrub` (`live=1`) | our bar | our bar |
| Joined Plex recording | normal recording bar (no copy of ours) | Apple's controls | native controls |
| Multiview tiles | no bar (unchanged) | no bar (unchanged) | n/a |
| Start from beginning / Join live / Skip ad | menu items and Skip ad work as today | From start, Live, Skip ad work; Live seeks to the live edge | From the start, Live, Skip ad work |
| Guide open over the picture | transport bar hidden as today | our layer hidden while the guide is up | row stays under the picture |
| Paused live past the pause limit | unchanged | unchanged, layer stays up while paused | unchanged |

### Scrubbing before the start (Apple TV)

The SDK header says the dates may "constrain and/or label" the range; the
prototype only tested a copy that began after the program. The plan's tvOS
task forces this case. Either result is accepted, as long as the picture keeps
playing and the bar never shows a playhead outside its window for more than
about 3 s:

- AVKit stops the scrub at the program start: accepted. The earlier part
  belongs to the previous program, which is not "the current program's span".
- AVKit lets the scrub go before the start: the playhead's program changes,
  `/now` is asked (the `isOutside` rule) and the metadata is replaced with the
  previous program's window.

The implementer writes down which one happened, with the screenshot, in the
task's report and in `docs/PENDING.md` if anything is left.

## Accepted limits

- Apple TV does not draw a mid-program tuner hole. With continuous dates the
  part before a hole is drawn shifted by the hole's length. iPad, iPhone and
  web do draw holes.
- Apple TV with no guide data shows Apple's normal live bar (no program span),
  since there is no program.
- iPad and iPhone lose Apple's look and any future system player features on
  live only. Recordings keep Apple's controls.
- Everything was proven in the simulator. One check on a real Apple TV (Siri
  Remote touch surface, swipe scrubbing) and a real iPhone is part of the
  release, by the owner.
- `Approximate*` date keys are not used.

## Done looks like

- Apple TV, iPad, iPhone and web each show exactly one scrub bar on live TV,
  in every player state, and each screenshot that proves it has been looked at
  by a person or agent (not just saved):
  1. live, controls up, mid-program, with the start and end clock labels and
     the recorded part filled;
  2. live, paused;
  3. live, just after the program changed (new title and window);
  4. live, no guide data;
  5. live, a joined recording;
  6. live, with captions on (captions do not sit on the bar);
  7. live, Skip ad showing (iPad/iPhone/web) or the contextual action (TV);
  8. live, the subtitle and audio menu open (iPad/iPhone/web);
  9. live, VoiceOver on (iPad/iPhone): the layer stays up;
  10. live, fullscreen (web);
  11. a recording, which shows the platform's normal controls, unchanged;
  12. Multiview, which shows no bar.
- Each screenshot's check counts bars in the accessibility tree as well
  (exactly one `Media Controls` on tvOS and no `liveScrub`; exactly one
  `liveScrub` and no system scrubber on iPad/iPhone live; exactly one
  `[role=slider]` program bar and `video.controls == false` on web live; on
  recordings, no `liveScrub` and the platform's own controls).
- The Apple suites (tvOS, iPad, iPhone) and the web Playwright suite pass with
  the new tests, which click or press through the UI.
- 1.5.64 is released: server, web, TestFlight TV build 49 and phone build 39.
