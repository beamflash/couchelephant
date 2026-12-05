# Pending changes

Things agreed for a future build, not yet started. Newest at the bottom.
When one is built, move it into `CHANGELOG.md` and delete it here.

## Jellyfin integration (owner, 2026-11-27)

Later, after the January launch. CouchElephant hands finished recordings to a
Jellyfin library, as it does to Plex today, and maybe reads Jellyfin's live TV
setup. Not designed yet; brainstorm with the owner first.

## Mode 3 leftovers (2026-12-01)

- **Turn on Schedules Direct** when Schedules Direct approves CouchElephant:
  set `SD_ENABLED = True` in `app/guides/sd.py`, release, and update the wiki
  page `Schedules-Direct`. A real test needs the owner's own trial account.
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
