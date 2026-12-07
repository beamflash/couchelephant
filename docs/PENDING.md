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
- **Record by time in the apps.** The server records a "No guide" channel by
  time (web page). The Apple apps can only watch such a channel live.

## Live TV scrub bar follows the program (owner, 2026-12-05)

On live TV (antenna and IPTV) in the web page, iPhone/iPad and Apple TV, the
bottom bar spans the current program, `begins_at` to `ends_at`, not
`0:00` to the time since tune-in. The playhead sits at the current playback
time inside that program. Only the part the live buffer really holds is
blue. Owner's screenshot: `shot5.png` (2026-12-05).

## Ignore playlist channel numbers (owner, 2026-12-04)

Per M3U playlist toggle "Ignore playlist numbers, start at N"
(`ignore_tvg_chno`): drop the playlist's `tvg-chno` values and number its
channels from N up.

## Found during 1.5.60 (2026-12-06)

- **Test server cursor rows lose listings.** `scripts/apple_test_server.py`
  `_cursor_rows` adds rows 50.1 to 53.1 only to whole-guide requests, so a
  time-chunk trim drops their listings for good.
- **Live sessions listed after leaving multiview.** Sessions stay in the list
  5 to 10 s after leaving multiview (flaky MultiviewTVTests
  `testLeavingWhileATileIsStillTuningLeavesNoSession`); suspect failed live
  rows kept in the session list. Same on the pre-1.5.60 Apple build.
- **iPad tests failing since 1.5.59:** 3 MultiviewTests long-press tests ("Add
  to multiview" never appears) and `PhoneTests.testASearchThatFailsSaysSoAndTheNextOneWorks`.
- **Calendar test crosses midnight UTC:** `testTheScheduleCalendarOpensARecordingWithTheRemote`.
- **Second restart before reconnect** can fail a live session that had media
  (never lower bytes on a live row that had media).
- **Owner to check on the TV:** the multiview add-row strip makes 2x2 and 3x3
  tiles a little smaller; swipe speed on the real Siri Remote.
- **Short guide notice.** Lux guide data ran out because Dispatcharr's Lux EPG
  source had no refresh job (2026-12-06; job recreated). CouchElephant should
  raise a notice when a guide source's data ends within 12 hours of now, so a
  stalled upstream shows up before the guide goes blank.

## IPTV lineup cleanup in Dispatcharr (owner, 2026-12-06)

Do only after every IPTV channel's Schedules Direct guide data is settled.

1. **Friendly group names:** replace the provider's group names (symbols,
   "US| ENTERTAINMENT ...") with plain names that match the number sections.
2. **Channel numbers from 100 in sections**, following DirecTV/DISH patterns,
   gaps left for growth, related channels together (HBO 600-609, Cinemax
   610-619): under 100 antenna (unchanged); 100-199 Entertainment; 200-249
   News and Business; 250-299 Lifestyle and Shopping; 300-399 Sports (national,
   then Kansas City); 400-449 Kids and Family; 450-499 Music; 500-599 Movies;
   600-699 Premium Movies; 700-799 Spanish; 800-899 Canada; 900-949 UK;
   950-999 Events and Pay-per-view.
3. **Risk checked (owner, 2026-12-06):** no favorites, passes or scheduled
   recordings point at IPTV channels (owner removed IPTV favorites). Still
   re-check right before renumbering, since CouchElephant keys channels by
   number. Old text: Before renumbering,
   find favorites, passes and scheduled recordings on IPTV channels and move
   them to the new numbers in the same step.
4. Show the owner the full new list (name, group, number) and wait for OK;
   then apply in Dispatcharr, refresh CouchElephant, verify the guide.

## Guide link goes stale when a channel is hidden (2026-12-06)

CouchElephant channels linked to a guide channel "by name" kept pointing at
guide entries that belonged to channels later hidden in Dispatcharr; 16 had to
be relinked by hand. Relink by name on every guide refresh, or drop links whose
guide channel no longer exists.
