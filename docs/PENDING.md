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
  page `Schedules-Direct`. The owner has a paid Schedules Direct account (`datbird`, through 2027-12) with lineups DirecTV Kansas City, Optimum Brooklyn and antenna 66112; Dispatcharr already uses it, so CE can share those lineups for the test.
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

## Apple TV test notes (owner, 2026-12-05)

Bugs:

- **Multiview options missing from the first player overlay.** On the first
  channel, the overlay shows no multiview options. They show only after the
  overlay times out and the owner presses up.
- **Cursor does not show on "Add a channel".** In a layout where "Add a
  channel" fills a tile (4 tiles: 3 streams + Add), moving right or down onto
  it plays the click sound, but the focus ring stays on the old tile. Select
  still works there, so focus moves but the ring does not draw.
- **Guide hold-down loops from a program cell.** Holding down with focus on a
  program loops over a few rows and stops near the start. Holding down from
  the channel column scrolls far down as expected. Owner video IMG_6695.mov
  (2026-12-05): this is the guide over the player (HBO Signature playing).
  Focus starts on 4.1 (Arizona vs St. John's). The hold runs down to about
  21.x, jumps back up to 9.x and 10.x, runs down again, and repeats for about
  12 seconds. It stops on 21.1 (The Expendables).

Features:

- **One Multiview button in the player overlay**, shown from the start. It
  offers "Resume previous multiview session" (when one exists) and "Start new
  multiview session" (opens the guide to pick the first channel).
- **Guide context option "Add to a new multiview session"**, live airings
  only, never future programs.
- **Auto-hiding buttons in multiview.** A small multiview session (profile)
  button next to "Add a channel". Both hide after the cursor is idle, like the
  player overlay. With no "Add a channel" tile, the profile button hides alone.
- **Saved multiview configurations.** The profile button saves the channels
  and their tiles under a name the user gives, and loads them again.
- **Record from the hold-select menu** on a multiview tile.
- **Focus view** from the hold-select menu, for 2 to 9 tiles. The focused tile
  is large, anchored top left. Small tiles start at the top right, run down
  the right side to the bottom right corner, then wrap left along the bottom
  to the bottom left corner (9 tiles = 1 large + 8 small). Hold-select on the
  focused tile offers "Return to regular view" (equal tiles).
- **Subtitles on non-focused tiles**, a setting in every client:
  "Always", "Never", "Only when the user has subtitles on". The focused tile
  follows the user's normal subtitle choice.
- **Search Filters**: a search box in the Filters panel that narrows the
  filter list as the user types.

## Live start waits for the buffer (owner, 2026-12-05)

Today `recorder.live_ready` starts playback once the source's live buffer is
saved, OR after a fixed `min(buf, 8)` seconds, whichever comes first. With a
bursty IPTV source (Lux sends 7 to 12 s gaps) the 8 s shortcut can start the
player with far less cushion than the buffer setting, and a gap then stalls it.

- New server-wide setting in Settings: **"Start playback before the buffer is
  full"**, on/off, default **on**.
- When on, **"Longest wait before starting anyway"** in seconds, default **10**
  (replaces the fixed 8), adjustable.
- When off, the spinner waits until the full live buffer is saved, with no time
  limit; only a failed stream ends the wait.
- The spinner shows on every client (web, iPhone/iPad, Apple TV) for the whole
  wait.
- Owner's own server: on, **15** s. Lux playlist live buffer is already **20** s
  (set 2026-12-05 on `playlists.live_buffer_seconds`; note the tuner row copies
  the playlist value on every refresh, so set it on the playlist).

