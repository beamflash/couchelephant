# January 2027 launch: what ships, in what order, and the three modes

Status: agreed with the owner 2026-11-27. Each piece below gets its own spec in
`docs/specs/` before it is built, and the owner approves each one.

## Why

The launch target is the NFL playoffs (Wild Card weekend, about 2027-01-09).
The owner wants everything below working and tested by then. Pricing is a free
Apple app plus a one-time $19.99 unlock. Which features sit behind the unlock
is still open, so every feature is built so it CAN be gated, with one check in
one place, and the gate itself is not decided here.

## The three modes

| Mode | Who records | Guide from | Plex needed |
|---|---|---|---|
| 1. Plex add-on | Plex | Plex | yes, with Plex Pass and a tuner in Plex |
| 2. Full DVR with Plex | CouchElephant (or Plex, per booking) | Plex | yes |
| 3. No Plex | CouchElephant | Schedules Direct or XMLTV | no; handing recordings to a Plex library is an option the user turns on |

Facts the owner confirmed on 2026-11-27, so later specs build on them:

- CouchElephant never streams video from Plex. Live TV always comes straight
  from the tuner through CouchElephant's recorder.
- A recording CouchElephant made keeps `recorded_by = couchelephant` after the
  handover; only its state becomes `in_plex`. It still plays in CouchElephant,
  from the file in the Plex folder.
- A recording Plex made does not play in CouchElephant today. Fixing that is
  piece 4 below.

## The pieces, in build order

1. **Signed installers for the server.** Windows through Azure signing (about
   $10 a month, asked with the exact amount before any charge), macOS through
   Apple Developer ID and notarization. Started first because Azure checks the
   publisher's identity, which can take days.
   **Done:** Windows in 1.5.47 (`2026-11-28-windows-signing.md`), macOS in
   1.5.48 (`2026-11-28-macos-signing.md`).
2. **Several HDHomeRun boxes** (Feature 1). Spec: `2026-11-27-several-tuners.md`.
3. **Mode 3, no Plex.** A guide source that is not Plex (Schedules Direct, then
   XMLTV), CouchElephant's own tuner discovery, its own library. IPTV
   (Feature 2) lands here: an M3U playlist is a tuner, XMLTV is a guide
   source. The emulator test (Threadfin as an HDHomeRun) runs first, and its
   results go to the owner before the IPTV design is fixed.
4. **Plex recordings that play without a stop.** Modes 1 and 2. Plays Plex DVR
   recordings, finished or in progress, from a CouchElephant copy, and moves
   the player to Plex's final file at the same place, with commercial removal
   mapped by matching sound. Quiet unless something goes wrong.
   **Done:** 1.5.55 (`2026-11-29-plex-recordings.md`).
5. **Multiview** (Feature 3) on Apple TV and iPad.
   **Done:** 1.5.56 (`2026-11-29-multiview.md`).
6. **Windows and Mac client apps**, signed, full screen, used like the Apple TV
   app.

If time runs short, pieces 5 and 6 move after the launch. Testing is not cut.

## Later

Jellyfin integration (in `docs/PENDING.md`).

## Before reviewer codes go out

- Check that the viewing copy keeps 5.1 sound.
- Time a channel change against Channels.

## Work queue after the 2026-11-30 weekly reset

Set 2026-11-29. Start at the top.

1. **Mode 3 build** (piece 3). Plan `docs/plans/2026-11-29-mode-3-no-plex.md`,
   27 tasks, 5 releases (1.5.49 to 1.5.53). Subagent-driven, Opus review per
   release. Check robby@beamflash.com for the Schedules Direct reply before
   the phase 4 release.
2. **Apple TV guide cursor bug** (owner report 2026-11-29, after Mode 3 per
   the owner). Symptoms: where programs start at different times in
   neighboring rows, up/down jumps about an hour ahead, the cursor leaves the
   screen and the view jumps to the top, and the grid slides left under the
   channel column. Code read 2026-11-29 (`clients/apple/TV/GuideView.swift`):
   - Up/down is left to the tvOS focus engine, which picks the nearest cell by
     frame. A long cell (a 3-hour block) pulls focus to its far end, and the
     scroll view then scrolls to show that cell: the hour jump.
   - Two things scroll the grid at once: the system's focus scrolling and
     `FocusClear`'s `position.scrollTo(x:)` on a two-way ScrollView (line
     ~657). Setting only x on a 2D `ScrollPosition` likely resets y: the jump
     to the top. Confirm first.
   - The channel column is pinned by offsetting it by `scrolled` inside the
     scrolled content, so the focus engine sees it at moved positions; with the
     fights above, rows end up under the column.
   - `scrolled` changes every scroll frame and rebuilds `programLeft` for every
     program: slow, and it adds to the lag.
   Fix direction: own the movement. Keep one "cursor time"; up/down picks the
   cell in the next row that covers that time (as Channels and YouTube TV do);
   left/right moves one cell and sets the cursor time to that cell's start
   (clamped to the visible start). One scroll driver for both x and y. The
   channel column outside the horizontal scroll, synced only vertically.
   XCUITest with rows whose start times differ, on the Apple TV simulator, then
   the real Apple TV. Owner's photos are in the 2026-11-29 session uploads (not
   in the repo: they show the family's room).
3. **Apple TV Top Shelf shows no pictures** (owner report 2026-11-29, still
   blank after the 1.5.34+ TestFlight builds). Code read 2026-11-29: the Top
   Shelf extension downloads each picture with the key into its own Caches
   folder (`TopShelf/ContentProvider.swift`, `imageFolder`) and hands the
   system a file URL there. Likely cause: the Home Screen process that draws
   the shelf cannot read files inside the extension's private sandbox. This is
   the fallback already named on 2026-11-26: put the pictures in an App Group
   container both share (add `com.apple.security.application-groups` to
   TV.entitlements and TopShelf.entitlements, and to the App ID), or serve
   them from a URL the system can fetch. Also check the extension gets rows at
   all (address and key in the shared keychain group). Verify on the REAL
   Apple TV: a simulator pass proves nothing here.
4. **Plan piece 4** from `2026-11-29-plex-recordings.md` once the owner has
   checked its choices; build after Mode 3 phase 2 (can run beside phases 3-5,
   different files).
5. **Plan piece 5** from `2026-11-29-multiview.md` once the owner has checked
   its choices; start with the Apple TV decode-limit test on his device.
6. Small fix: "database is locked" lines in the startup burst after a cold
   boot (seen 2026-11-29, 12 lines, none after).
