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

## Next release (owner, 2026-12-09)
- **Multiview button on the player overlay: start a saved session.** The
  Multiview button in the live player's overlay (Apple TV, iPad, and the web
  player if it has one) must offer the saved multiview sessions, so a viewer
  can start one straight from the player. Today the guide's top bar Multiview
  button offers "Saved multiview session"; the player's button does not.
  Match the guide button's menu wording and behavior.

## Release after next (owner, 2026-12-09)
- **Settings reworked into sections.** Settings is one long list today. Split
  it into clear sub-tabs or sections grouped by what they affect, for example
  Live TV and player, Guide, Multiview, Recordings, Tuners and playlists,
  Guide sources, Alerts, This device, Server and account (pick the most
  logical grouping after listing every setting). Every setting gets a
  user-friendly name and a one-line explanation that makes sense on its own.
  Example of today's problem: under "This Device", "Subtitles on other tiles"
  only makes sense to someone who already knows it is a multiview setting; it
  belongs in a Multiview section with a plain explanation. Applies to the
  Apple apps (Apple TV, iPad, iPhone) and the web Settings page, with the same
  groups and names on each where the setting exists. Brainstorm and agree the
  section list with the owner before building.
