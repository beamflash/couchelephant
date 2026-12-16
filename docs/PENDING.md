# Pending changes

Things agreed for a future build, not yet started. Newest at the bottom.
When one is built, move it into `CHANGELOG.md` and delete it here.

## Jellyfin integration (owner, 2026-11-27)

Later, after the January launch. CouchElephant hands finished recordings to a
Jellyfin library, as it does to Plex today, and maybe reads Jellyfin's live TV
setup. Not designed yet; brainstorm with the owner first.

## Mode 3 leftovers (2026-12-01)

- **Real Threadfin test.** The 2026-11-30 LAN test's Threadfin container
  streamed to no client at all (curl too). Try again with a known-good
  Threadfin setup before launch; the emulator test covers the code path.

## Found during 1.5.60 (2026-12-06)

- **Owner to check on the TV:** the multiview add-row strip makes 2x2 and 3x3
  tiles a little smaller; swipe speed on the real Siri Remote.

## Left over from 1.5.62 (2026-12-08)

Owner to decide:

- **12 h short-guide threshold.** A 24 h XMLTV feed refreshed once a day can
  sit under 12 hours ahead late in the day and warn daily. Raise the constant
  or make it a setting if that is noisy.

Known gaps, small:

- **Schedules Direct and XMLTV prune differently.** Dropping a station clears
  hand-set guide links under Schedules Direct, while XMLTV keeps a dead row for
  a hand-set link.
- **Stale rows in the Settings guide-link picker** (`/api/guide-channels`).
- **`/stop` ends a row another device joined** at the same size.
- **Canceled live-start tokens** are kept server-wide, not per device key; a
  pending cancel lingers 120 s if the start fails after making a row.
- **One bar on live TV (1.5.64), accepted limits:** Apple TV's system bar
  does not draw a mid-program tuner hole. Scrubbing back past the program start
  on Apple TV either goes on into the earlier program (the bar re-windows) or
  stops at the start, depending on timing; the picture keeps playing either
  way. A scrub that ends outside the window leaves Apple TV paused until the
  bar hides (about 5 s). Needs a real-device check: captions over our bar in
  landscape on iPad and iPhone, the AirPlay picker opening, the Picture in
  Picture restore button. iPad and iPhone show the Picture in Picture button
  only with Background play on.
- **Not run in the 1.5.64 gate:** tvOS Plex and NoPlex classes, iPhone Plex,
  and the iPad and iPhone Multiview and PhoneTests suites. The iPad Plex test
  `testResumeAfterLeavingLandsOnTheMappedPoint` already failed before 1.5.64.
- **1.5.64 parked minors (final re-review):** the "Loading" sign lifts a fixed
  100 pt and can touch the top row on a short iPhone landscape screen; the
  AirPlay note can say "another screen" if the route has no AirPlay port yet;
  `isWaiting` and `reloads` are not behind `#if os(iOS)`, so tvOS redraws a
  little more on waits; the joined-recording background-pause test and the
  caption "gone, back, gone" test depend on timing (watch for flakes); caption
  size is 5% of picture height times the system's relative size (38 pt on a
  13 inch iPad in landscape), look at it on the device.
- **Owner real-device checks for 1.5.64:** silent switch with Background play
  off, real background pause, the AirPlay note, caption style from Settings,
  VoiceOver order and escape.
- **Multiview tile Record on a No guide channel** says there is nothing to
  record; the by-time form is in the channel sheet.
- **Playlist numbering:** the settings position fill skips its refresh quietly
  when the run lock is busy, and changing "start at N" renumbers with no
  warning in the edit card.
- **Short-guide check:** the `MAX(ends_at)` scan is unbounded (fine hourly) and
  the notice code lookup does not escape `_` in its `LIKE`.
- **Live scrub:** the segment time cache is first in, first out with a 64-copy
  cap and no explicit drop of deleted copies; fuzzy-logic commercial detection
  is not benchmarked on a growing live file.
- **Apple UI tests:** a few tests dismiss a menu with a blind coordinate tap,
  assert only `>=` on a brush-off, or may wait out 170 s if the controls hide.
- **Apple TV search:** the open-search wait is loose (focus or keyboard).
- **iPad Jump sheet: Go after a not-found number.** After a 404 ("Channel
  99999 is not in the guide."), the next touch anywhere in the sheet only puts
  the keyboard away (the sheet drops from large to medium) and Go does nothing;
  a second tap jumps. A first Go with no earlier error works. Seen in the
  iPad simulator in 1.5.61 and 1.5.62 alike (`PhoneTests.testJumpSheetHandles404ThenLandsWithoutTuningAndRestoresFilter`
  fails at the sheet-closes check). Ruled out: a second tap on the field, the
  error line changing the layout, Go turning disabled while it sends, and the
  spinner swapping Go's label. Not checked on a real iPad yet.


## Android apps: Google TV, tablets, phones, foldables (owner, 2026-12-12)

Future, after the first Apple App Store release; nothing built until the owner
says go. One native Android app with the same experience as the Apple apps,
own player controls on Media3. Plan, test approach and risks:
`docs/specs/2026-12-12-android-apps-plan.md`.


## Optional hosted AI add-on ($2.99/mo or $29.99/yr) and AI features (owner, 2026-12-14)

Future, not scheduled yet; upfront, cancel-anytime subscription with no lock-in.
Every feature below works identically with BYO AI (API keys, Ollama, and local
CLIs) with zero gating; the optional hosted relay is strictly a zero-setup
convenience provider plugged into the same AI Services layer. Backed by a small
Beamflash relay over Gemini Flash / Flash-Lite with fair-use throttling past
~300 hrs/mo to protect margin.

Planned features (for both BYO AI Services and the optional hosted relay):
- **AI-assisted ad detection** (building now in the server AI Services layer).
- **Tonight's picks (recommendations):** matches the 14-day guide against watch
  history and passes (text-only, fractions of a cent).
- **Natural-language recording passes:** turns plain requests like "record any
  80s sci-fi movies after 8 PM" into pass rules.
- **Guide title and metadata cleanup:** fixes messy OTA/IPTV descriptions and
  missing episode details.
- **Skip intro / recap / credits:** tags opening credits and "Previously on..."
  segments during the same contact-sheet pass used for ads.
- **Smart IPTV / M3U auto-cleanup:** matches messy playlist names to guide
  stations, strips junk prefixes, groups channels, and flags dead/duplicate
  streams.
- **Sports chapter markers (spoiler-free):** tags quarter starts, halftime, and
  kickoff from scorebug changes so viewers can jump straight to a quarter
  without seeing the final score.
- **Tuner conflict solver:** when all tuners are full at 8 PM, scans the 14-day
  guide and recommends or books a clean late-night rerun so nothing gets missed.
- **Plain-English health diagnosis:** explains why a recording, tuner, or guide
  failed in one clear sentence with the exact fix step.

## Captions (owner, 2026-12-16)

Look first at which apps draw captions (web player, Apple TV, iPhone and
iPad) and whether the server is involved; it may be all of them.

- **Caption size.** Today's size becomes the default (the middle step). A
  setting gives two smaller and two larger steps, five sizes in all. Same
  steps and names on every app.
- **Clear stuck captions.** Some sources leave a line of caption text on
  screen that never goes away. In the player's subtitles menu, add a
  "Clear captions" action that wipes what is on screen and starts captions
  fresh from the current point. Find out first if it is possible on each app.

## For 1.5.90 (owner, 2026-12-16)

Already on main (CI green): CLI sign-in check allows 45 s; installer smoke
test picks a safe port and retries.

- **Web player buttons as icons.** Play/Pause, Mute and Full screen in the
  player's control row become icons (the words stay as tooltips and screen
  reader labels). CC gets a captions icon too. Started on branch
  `pending/player-icons` (inline SVG, swaps play/pause, sound/muted,
  full/leave full); still to do: run tests/ui/test_player_guide.py and
  test_player_one_bar.py, look at it in a browser, and run the old player
  checks (keys Space/K/M/F/C, first bar).
- **Web player: skip buttons (owner, 2026-12-16).** Add "back 5 seconds"
  and "forward 10 seconds" buttons (icons) to the control row; each click
  steps once. Decide whether Left/Right keys (both 10 s today) follow: back 5,
  forward 10.
- **Web player: controls on the picture.** While the pointer is over the
  picture, show large Back 5, Play/Pause and Forward 10 in the middle of the
  picture, and they work on click.
- **Web player: hide everything when idle.** After 3 seconds with no pointer
  movement over the player, fade out the middle controls, the top bar and the
  bottom row, so the picture fills the whole browser window. Any movement or
  key brings them back. Never hide while a menu is open or the pointer is on
  a control.
- **AI checks say when they work (owner, 2026-12-16).** Today the server
  logs an AI commercial check only when it fails. Add a quiet summary to the
  server log (and `docker logs`): one line per finished recording, plus one
  summary line every 6 hours while AI ad detection is on, never more. The
  summary gives checks run, failed, breaks found, breaks the AI moved or
  removed or added versus the standard detector, average time, and tokens
  used, with a verdict:
  - **OK**: checks run and finish, and the AI changes some breaks.
  - **Check settings**: checks run, but the AI almost never changes
    anything (it may add cost for no gain), or it changes almost everything
    (it may be wrong).
  - **Failing**: most checks fail or none ran while there was work.
  "Failing" also raises the normal AI notice. Show the same verdict on the
  AI ad detection settings.
- **Server log in `docker logs`.** The app's own log lines (warnings
  included) go only to the in-memory log in Settings, Help and about; Docker
  shows only web requests. Send them to stdout too.
- **Live TV: offer Skip ad only for a whole break (owner, 2026-12-16).**
  Live AI ad detection works well, but Skip ad showed after the first ad was
  found, before the rest of the ads in that break. Skipping then lands in the
  next ad. Until all three are true, show nothing and wait:
  1. it believes it has found every ad in the break,
  2. the program has really started again,
  3. it has found the end of the whole break.
  Then show Skip ad, and skip to the end of the whole chain of ads.
  Same rule on web, Apple TV, iPhone and iPad. Check first whether the early
  break came from the standard detector or the AI check.
- **Small web player (like Plex's mini player).** A button shrinks the
  player into a small window in a corner that keeps playing while the owner
  uses the rest of the site (guide, recordings, settings). Click it to make
  it full size again; close it to stop.
- **Skip ads automatically.** A setting that skips every detected ad break
  with no button press, as many DVRs do. It should follow the same "whole
  break" rule as Skip ad (all ads found, program back, end of the break
  known). Today CouchElephant only offers a Skip ad button.
  Not hard on top of the whole-break rule: the player presses Skip ad by
  itself. A Settings switch, off by default. Web first; the Apple apps get it
  in their next build.
- **AI checks on live TV (found 2026-12-16).** The live AI check only looks
  at recordings in progress (`kind = 'recording'` in
  `advision._next_live_candidate`); a live TV session (`kind = 'live'`) is
  never checked, so the owner's live test ran on the standard detector alone
  (Claude call count stayed at 1). Include live sessions that are being
  watched, every 12 minutes of settled video as for recordings, and make the
  Settings line say it covers live TV.
  Proof it is worth it (2026-12-16, live session 427, 42 minutes): the
  standard detector found 1 break (0:21 to 2:43); the AI found 3 (0:00 to
  2:43, 9:10 to 13:46, 31:44 to 36:14) in 89 s, 9 calls, Claude Haiku.
- **Show what the AI check did.** Nothing on screen says whether AI ad
  detection worked: no page shows a recording's AI state, and only the
  "Today" call count moves. Add, in Settings, Recording, Commercials, a line
  such as "Last AI check: Chiefs at Bills, 6 breaks, 2 moved, 4 min ago", and
  on each recording which detector found its breaks (standard or AI) and
  whether the AI check failed and why.

## Future features (owner, 2026-12-16)

Not for 1.5.90. Brainstorm with the owner before building.

- **Ad break cover on live TV.** When playback reaches a detected ad break
  (in the buffer while watching behind live, or as a break is detected while
  watching live), fade the picture and sound out and play a cover until the
  show is back, then fade back in. Choices for the cover:
  - a default video and a default audio track that CouchElephant ships,
  - the owner's own video or playlist and/or audio or playlist,
  - the owner's own image or playlist of images (a slideshow), with or
    without an audio track,
  - nothing: a black screen with no sound.
  A separate "no sound" switch silences the cover even when the chosen
  video or audio has sound.
  Same on web, Apple TV, iPhone and iPad.
- **Multiview in the browser.** The web app gets multiview, as the Apple TV
  and iPad have it (several live channels on screen at once, one with
  sound). See the Multiview wiki page for how the apps do it today.
