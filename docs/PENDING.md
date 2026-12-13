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

## Cross-OS and network share hardening + fleet test matrix (owner, 2026-12-13, for 1.5.80)

Harden CouchElephant's server handover, delete, and live-read paths for mixed
Linux, Windows, and macOS setups over SMB/CIFS, NFS, and SSHFS, test every
combo on the local fleet, and document the verified setups in the wiki.

Code fixes to build:
- `app/handover.py` (`_make_folders`, `_copy`): stop stripping group/world write
  bits with hardcoded `0o755`/`0o644` (inherit parent write bits or use
  `0o775`/`0o664`), and tolerate `OSError` (`EPERM`/`EOPNOTSUPP`) when SMB/CIFS,
  SSHFS, or NTFS/exFAT mounts reject `chmod`.
- `app/handover.py` (`_plex_folder`): normalize `rel_dir` separators to match
  Plex's path (`\` for Windows Plex, `/` for Linux/macOS Plex) so cross-OS
  targeted scans hit the right folder.
- `app/handover.py` (`_copy`): retry `os.replace(part, dest)` briefly on
  Windows/SMB sharing violations (`WinError 5`/`32`) and clean up stray `.part`
  files cleanly; check `clean()` for Windows reserved names (`CON`, `PRN`,
  `AUX`, `NUL`, `COM1`..`LPT9`).
- `app/folders.py`: verify Windows repair messages do not suggest Unix `chmod`.
- `app/plex.py` / `app/routes/tv.py`: distinguish Plex `HTTP 400`/`403` delete
  refusals ("Plex refused to delete it; check folder permissions and Allow media
  deletion in Plex") from "Plex did not answer".

Fleet test matrix (run after weekly quota reset):
- Linux (`sirtoolio` / `mightymouse`) <-> Unraid (`bigboss`): NFS (`PUID`/`PGID`
  vs root-squash), SMB/CIFS mount (`chmod` tolerance, copy + Plex delete),
  SSHFS (handover, live `.grab` read caching, reconnect behavior).
- Windows (`extreme` / `w541`) <-> Unraid/Linux (`bigboss` / `mightymouse`):
  Windows CE server writing to SMB UNC path (`\\bigboss\...`) vs mapped drive,
  Windows CE -> Linux Plex scan/delete, Linux CE -> Windows Plex scan/delete,
  Windows `.part` replace under load.
- macOS (`funtimes` VM): macOS CE app mounting SMB and NFS shares, handover and
  Plex delete.

Documentation:
- Document all tested Linux/Windows/macOS and SMB/NFS/SSHFS combinations,
  required mount options (UID/GID, UNC paths on Windows, `actimeo`/caching
  notes, why SMB/NFS is preferred over SSHFS for live `.grab` reads), and
  permission troubleshooting in the wiki (`Connect-to-Plex`, `Install`,
  `Troubleshooting`).
