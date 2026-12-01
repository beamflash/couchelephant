# Mode 3: CouchElephant with no Plex, plus IPTV

Status: design, 2026-11-29. Part 3 of `2026-11-27-january-launch.md`. Plan to
follow in `docs/plans/`.

## Why

Today CouchElephant cannot start without Plex. The first-run page asks for a
Plex server, the guide comes only from Plex's DVR guide, every booking goes
through `plex.template`, and a finished recording can only go to a Plex
library. People who have an HDHomeRun, or an IPTV playlist, and no Plex (or no
Plex Pass) cannot use it at all.

Mode 3 makes CouchElephant a complete DVR on its own: its own guide, its own
tuners, its own library. Handing recordings to Plex becomes an option the user
turns on.

IPTV lands here because it fits the same shape: an M3U playlist is a tuner, an
XMLTV file is a guide source.

Success: a house with an HDHomeRun and an IPTV playlist, and no Plex, installs
CouchElephant, picks a Schedules Direct lineup for the antenna channels and an
XMLTV file for the IPTV channels, sees one guide with both, records a game from
each at once, and plays the recordings from the web pages and the Apple apps.

## The rule above all others: the server is free and complete

The owner's words, 2026-11-29: the server must be "100% usable" as free, open
source software, and the paid apps are "100% separate products that do not lock
any usability of the server behind any pay walls."

- The server stays MIT licensed and free. Every server feature works for every
  user from the server's own web pages, with no app installed.
- The Apple apps (and later Windows/Mac clients) are closed-source, optional
  viewers of a server the user already runs. Their unlock never turns on,
  turns off, or limits anything on the server.
- **The server has no unlock check.** The launch spec says every feature is
  built "so it CAN be gated". That gate lives only in the paid apps. No code in
  `app/` reads an unlock state.
- The paid apps never contact Schedules Direct or any guide source. They show
  what the user's server sends them.

This rule is also why Schedules Direct can work at all (next section).

## Schedules Direct terms

Schedules Direct (SD) resells Gracenote data for personal, non-commercial use
in software it has approved. Its approved list is free and open source
software. Its API page says pushing SD data through open-source middleware into
a commercial application breaks its terms. Unapproved software may not use SD.

- 2026-11-29: the owner sent SD an approval request through
  schedulesdirect.org/contact, describing the free server and the separate
  paid apps. Replies go to robby@beamflash.com.
- **Build SD support now. Ship it at launch unless SD says no.** If SD refuses,
  the release that would carry it ships with the SD source turned off in code
  (one constant) and the wiki says to use XMLTV. Check the inbox before the
  release that first carries SD.
- Each user owns their SD account (owner ruling). CouchElephant never holds a
  shared account. Setup shows inline steps to make an account (free 7-day
  trial, then US$35 a year as of 2026-11-29) and how to enter it.
- SD data never leaves the user's server: not in issue reports, not in logs
  beyond counts, not on the demo server, not in anything synced to the cloud.
- Removing the SD source purges every SD-sourced program, airing and picture
  from the server (the agreement requires purging on termination).

## Goals

1. **Run with no Plex.** First run offers "I use Plex" (today's flow) or "No
   Plex". With no Plex, every page, route, booking, pass, live view and
   recording works. Nothing returns 4xx/5xx because Plex is missing.
2. **Guide sources.** Three kinds, any number of each, all at once:
   - Plex (today's sync, unchanged; only when Plex is set up)
   - Schedules Direct (user's own account, one or more lineups)
   - XMLTV (a URL or a file path, refreshed on a schedule)
3. **Tuner kinds.** HDHomeRun boxes (today, including emulators such as
   Threadfin and Dispatcharr) and M3U playlists (new). Any number of each.
4. **One guide.** Every channel from every tuner shows in one guide, each
   linked to one guide source's channel, with one channel number.
5. **Its own library.** Finished recordings stay in a CouchElephant library
   folder with the same layout `handover.relative_path` uses today. Handing a
   recording to Plex is an option per house (and the existing per-section
   settings) that moves the file, as today.
6. **Every knob.** Owner ruling: "make sure all the tweaks, knobs and whistles
   are in place to facilitate whatever combination the user wants." See
   "Knobs" below. Every knob is in the web Settings pages.
7. **Wiki.** New and updated pages (see "Docs").

## Non-goals

- CouchElephant ships no channel lists, no stream links, no playlist
  directory, no guide scraper. The user brings their own playlist and guide
  (owner ruling).
- No TV Everywhere or cable-login sources (launch spec).
- No Jellyfin integration (later, in `docs/PENDING.md`).
- No DRM streams. A DRM channel shows as "can't record" as today.
- Mode 3 does not change Modes 1 and 2. A Plex house that adds nothing sees no
  change.
- The Apple apps get no source or playlist setup screens in this part. Setup
  lives in the web pages (builder may add read-only lists if cheap).

## Anti-goals (a failure even if it works)

- Any server feature behind a paywall or an unlock check.
- SD data leaving the user's server, or SD polled more than once an hour.
- A playlist URL or SD password showing in a log, a report, a notice, an API
  reply, or a page. M3U URLs often carry the provider's username and password
  in the URL itself.
- Recording or tuning an extra feed the user did not ask for (existing rule,
  see "Channels per game").
- A no-Plex house seeing Plex words ("In Plex", "Plex records this", "Record
  with Plex instead") anywhere, on the web or in the apps.

## Design

### What already works without Plex

From a code survey on 2026-11-29: the recorder (`app/recorder.py`), box
discovery (`tunerbox.discover` with `found_by='network'` and `'typed'`),
`web._find_tuners`, the on-demand HLS, overtime (ESPN scoreboards) and the team
catalogue (`app/data/teams.json`). `airing_id` is already source-neutral
(`f"{guid}#{vcn}@{beginsAt}"`).

### What is tied to Plex today, and the change

| Area | Today | Change |
|---|---|---|
| First run | `_configured()` = Plex URL + token; `/welcome` needs Plex | `_configured()` = Plex set up OR at least one tuner and one guide source. `/welcome` gains the No Plex path |
| Sync loop | runs nothing without Plex (`web.py:431`) | runs each guide source on its own schedule; Plex steps only when Plex is set |
| Guide | `sync.sync_guide` from Plex EPG sections | a guide-source layer; Plex is one source |
| Program key | `plex://` guid, `rating_key` | `program_guid` gets a source prefix: `plex://…` (unchanged), `sd:<programID>`, `xmltv:<source id>:<key>` |
| Booking | `passes.templates` -> `plex.template`; `record.py` calls `find_subscription` | with no Plex, every booking is `recorder='couchelephant'`; no Plex call is made |
| Passes | `run_passes` builds `Plex(...)` always | builds it only when Plex is set |
| Handover | needs a Plex section | optional; with it off, the recording stays in the CouchElephant library, state `finished` and playable |
| Art | Plex discover, Plex library proxy | source art (SD metadata images, XMLTV `<icon>`, M3U `tvg-logo`), cached on the server; title card as today when none |
| Teams | Plex team ids | SD event teams when present; title parse as overtime already does |
| Words | "Plex" in web and Apple apps | server sends `plex: true/false` in its info; both hide Plex words when false |

### Guide sources

A new table `guide_sources` (id, kind `plex|sd|xmltv`, name, settings JSON,
enabled, last_ok_at, last_error, next_run_at). Each kind is a module with one
job: fill `channels`-side "guide channels", `programs` and `airings` for its
source, and tidy its own old rows. The Plex sync becomes the `plex` kind
without behavior change.

Guide channels: a source lists its channels (SD station id or XMLTV channel
id, name, call sign, number hint, logo). A **channel** the user watches is a
tuner channel (from a box lineup or a playlist entry) linked to at most one
guide channel. Linking is automatic, and the user can change it.

Automatic linking, in order:
1. M3U `tvg-id` equals an XMLTV channel id.
2. SD lineup map channel number equals an HDHomeRun `GuideNumber`.
3. XMLTV `<display-name>` or SD call sign equals the tuner channel's name or
   call sign (case and spaces ignored).
4. Otherwise unlinked: the channel shows in the guide with "No guide", can be
   watched live, and can be recorded by time (manual recording).

**Schedules Direct.** JSON API 20141201
(`https://json.schedulesdirect.org/20141201/`). Facts from SD's docs,
2026-11-29:
- Token: POST `/token` with username and the lowercase SHA1 hex of the
  password. Valid 24 h; at most 100 token requests a day.
- Store only the SHA1 hex, never the password.
- Every request: `User-Agent: CouchElephant/<version>` and
  `Accept-Encoding: gzip, deflate`.
- 4 lineups per account by default; 6 lineup adds per 24 h. Setup finds
  lineups by country and postal code (`/headends`), adds one (`PUT
  /lineups/{id}`), shows the count used.
- At most 5000 ids per request. Sync no more than once an hour. Use
  `/schedules/md5` and fetch only changed station-days, then `/programs` for
  new or changed program ids.
- Images: `/metadata/programs`, then `/image/{uri}`; the redirect lasts 120 s,
  so download straight away and cache the picture file, not the link.
- Handle every error code SD lists, at least: 4001 account expired (notice,
  stop syncing), 4004 locked 15 min (wait), 4006 token expired (new token),
  4009/4010 too many logins or IPs, 4007 app disabled and 4011 upgrade needed
  (notice, stop), 3000 offline (retry in 30 min), 4100/4101 lineup limits
  (show in setup). SD warns that unhandled errors get the user's account
  blocked.
- Default refresh: once a day at a random minute, plus a "Refresh now" button
  that waits at least an hour since the last pull.
- Days kept: what SD sends (about 14 days).

**XMLTV.** A URL (http/https, optional gzip) or a file path inside the
container. Refresh every N hours (knob, default 12). Parse with a streaming
parser (files can be hundreds of MB). Program key: `episode-num
system="dd_progid"` when present, else a hash of title + sub-title +
episode-num + start. Series key for passes: the `dd_progid` series part, else
the title.

### M3U playlists as tuners

A new tuner kind next to HDHomeRun in `tunerbox` (`kind='m3u'`). A playlist
row: name, URL or file path (stored as a secret), refresh interval, max streams
at once (knob, default 1, because most providers limit connections), user agent
and extra HTTP headers (knobs), number rules (below), enabled.

- Parse `#EXTINF` with `tvg-id`, `tvg-name`, `tvg-chno`, `channel-number`,
  `tvg-logo`, `group-title`. Each entry is a channel; the user can turn off a
  whole group or single channels (playlists are often thousands long, so off
  by default when over a size the builder picks, with group picking in setup).
- Capture: ffmpeg reads the stream URL (HLS or MPEG-TS) and copies it
  (`-c copy`) into MPEG-TS, so `broadcast.ts` and everything after it (viewing
  copy, on-demand, ad skip, handover) stays as today. A stream that ffmpeg
  cannot copy into MPEG-TS gets one retry with audio re-encoded to AAC; a
  failure after that is a notice on the recording.
- Tuner count = max streams. Busy state comes from CouchElephant's own streams
  (as for Threadfin today).
- A playlist channel and an HDHomeRun channel linked to the same guide channel
  stay two channel rows, each with its own number (see "Decisions after
  review", 1). The existing "Channels per game" rule treats them as one game.
  Failover between boxes stays as today, within HDHomeRun boxes that carry the
  same `vcn`.

### Channel numbers

Owner ruling: every knob in place. The rules, in order:
1. The user's own number for that channel, if set (edit in Settings, Channels).
2. HDHomeRun `GuideNumber`.
3. M3U `tvg-chno`, else `channel-number`, else a number in `tvg-name` when the
   playlist's "number from name" knob is on (Threadfin habit).
4. Else the next free number in the playlist's number range (knob: start
   number, default 1000 for the first playlist, 2000 for the second, and so
   on).

A clash (two different channels want one number) keeps the first one found by
the order above; the other gets the next free number in its playlist's range
and the Channels page marks it. Numbers keep the existing `vcn` text form
(`4.1`, `1001`).

### Library with no Plex

- Setting `library_folder` (default `library/` inside the recordings folder,
  `/recordings/library` in Docker). Layout as `handover.relative_path` today.
- With Plex handover off (always off with no Plex), a finished recording moves
  from `{uid}/broadcast.ts` into the library layout when its viewing copy and
  ad map are done, and stays state `finished`, playable from there.
  (Builder's call whether "finished, in library" needs its own state.)
- Turning Plex handover on later hands over library recordings like any other.
- `folders.py` permission checks cover the library folder, worded without
  "Plex" when Plex is not set.

### Setup with no Plex (`/welcome`)

One page, three steps, each skippable and doable later in Settings:
1. **Tuners**: shows the boxes found on the network, "Add by address", "Add a
   playlist (M3U)".
2. **Guide**: "Schedules Direct" (inline steps: make an account at
   schedulesdirect.org, free 7-day trial, then enter the username and password
   here; then country + postal code, pick lineup), "XMLTV file or link".
3. **Library folder**, with the permission check.

Then the guide pulls and the user lands on the guide with a progress line.

### Knobs (Settings)

- Guide sources: add, remove (with purge), turn off, rename, refresh interval,
  refresh now, last result. SD: lineups list, add/remove lineup, adds left
  today. XMLTV: URL/path, interval, time-zone fix (hours, for files with wrong
  offsets).
- Playlists: URL/path, refresh interval, max streams, user agent, headers,
  number range start, "number from name", groups and channels on/off.
- Channels (one list for every tuner): number, name, guide link (pick any
  guide channel), hide, favorite (exists), preferred way to get it when two
  tuners carry it.
- Tuner kinds preference: prefer HDHomeRun or IPTV when "Channels per game" is
  "preferred" and both carry the game.
- Library folder, Plex handover on/off (only when Plex is set).
- Keep rules (see "Decisions after review", 3).

### Apple apps

- Read `plex` from the server info; hide every Plex word and the "Plex DVR"
  recorder choice when false. Default recorder in the phone app becomes the
  server's own default, not `"plex"` (`RecordingsView.swift:296`).
- Show "No guide" channels in the guide and allow live viewing.
- No setup screens for sources or playlists in this part.

### Issue reports and privacy

- Reports carry counts and kinds only: number of guide sources by kind,
  playlists, channels, last sync result codes. Never URLs, paths, usernames,
  SHA1s, station ids, or guide text. `reportscrub` treats a playlist URL as a
  secret.
- Logs print a playlist by its name, never its URL.

## Docs

Wiki (source `beamflash/couchelephant.wiki`; after a git push run the Site
workflow by hand):
- New: "Using CouchElephant without Plex", "Schedules Direct" (account steps,
  lineups, limits, cost, link to SD), "XMLTV guides", "IPTV playlists" (M3U
  knobs, connection limits, numbering), "Threadfin and Dispatcharr".
- Update: install/first-run pages, Settings, the Guide, Recording.
- README feature list. `docs/CHANGELOG`.
- A plain statement on the site and wiki: the server is free and complete; the
  apps are optional.

## Testing

Testing is never cut (launch spec).
- Unit: SD client against a fake SD server (fixtures from SD's documented
  shapes; every listed error code; md5 skip; 5000-id batching; token reuse;
  hourly floor). XMLTV parser (gzip, huge file streamed, bad offsets, missing
  ids). M3U parser (attribute forms, numbering rules, clashes). Linking rules.
- No-Plex end to end in the test container: start with no Plex settings, run
  `/welcome` No Plex with a fake SD server and an XMLTV file, book a one-off
  and a pass, record from a LAN test stream (`teststreams.py`) through an M3U
  playlist and through Threadfin, play it, check no Plex call was made (a
  Plex client that fails the test if built).
- Regression: the whole existing suite with Plex set, unchanged.
- Playwright (clicks the UI): No Plex welcome, add playlist, add XMLTV, SD
  lineup pick against the fake server, Channels page edit number and link,
  guide shows both sources, "No guide" channel watch.
- XCUITest: test server in no-Plex state shows no Plex words on iPhone, iPad,
  Apple TV; "No guide" channel plays.
- Real test on the owner's network: a second CouchElephant container with no
  Plex (not production), the Flex 4K, Threadfin and a playlist of LAN test
  streams, XMLTV from a public sample. SD with a real account only if the
  owner makes a trial account (ask then).
- Privacy test: a report built from a house with a playlist URL that holds a
  username and password contains neither.

### Real test results, Phase 3 (2026-11-30, build d184b58)

A throwaway CouchElephant container on sirtoolio (no Plex, port 8793), the
owner's HDHomeRun FLEX 4K at 172.25.1.106 (all 4 tuners idle, nothing due in
Plex or CouchElephant for 3 hours), a Threadfin container
(fyb3roptik/threadfin, 2025-09 build, PMS mode, 2 tuners) and a LAN test-stream
server (three live ffmpeg test patterns, H.264 720p and AAC, as an M3U
playlist, plus an XMLTV file for the three test channels and Flex 4.1). The
XMLTV was made locally in the shape of a public sample, not downloaded.

- Welcome, No Plex, driven in a real browser: the Flex added by address, the
  Threadfin box by address, the playlist, the XMLTV guide, finish. It landed on
  the guide. Discovery found nothing on its own, as expected from a Docker
  bridge network.
- Linking: playlist channels 801 to 803 by tvg-id, Flex 4.1 by number,
  Threadfin's "id-0" to "id-2" by name. Threadfin numbers its channels "id-N"
  when it has no channel map, and CouchElephant kept them as given.
- Two recordings at once: playlist 801 and Flex 4.1 (the Flex showed tuner2 on
  4.1). After 3 minutes, 80 MB and 219 MB.
- Stop one mid-recording: cancelling 801 removed it and its folder, and its
  capture ffmpeg ended. The Flex recording kept writing (4.5 MB in 5 s).
- The Flex recording finished, filed into the library as
  `WDAF-DT Show 0/Season 2026/WDAF-DT Show 0 - 2026-11-30.ts` (1.26 GB,
  MPEG-2 1280x720, AC-3 5.1 and stereo), and played back over HLS (master,
  index and a segment all 200).
- Threadfin: the real container streamed to no client at all, plain curl
  included, with buffer "-", "threadfin" and "ffmpeg", across restarts. Its log
  stops at "Create virtual filesystem". This looks like a Threadfin setup or
  build problem, not CouchElephant. CouchElephant handled the dead box well:
  the recording showed "The tuner stream stopped: it timed out", backed off,
  and cancelled cleanly. The Threadfin path is covered by the Threadfin-shaped
  emulator in `tests/test_e2e_playlist.py` only. Try again with a known-good
  Threadfin setup before launch.

## Build order (for the plan)

1. Guide-source layer, Plex as its first kind (no behavior change, full suite
   green).
2. No-Plex start: `_configured`, sync loop, booking and passes without Plex,
   library folder, words. XMLTV source. Welcome page.
3. M3U tuner kind, capture through ffmpeg, channels page and numbering.
4. Schedules Direct source and its setup.
5. Apple app changes. Wiki. Release.

Each step ships on its own if it is complete and tested.

## Decisions after review

A builder read this spec on 2026-11-29 and asked eight questions. These are
the answers. All are the designer's calls unless marked as the owner's.

1. **Same station on two tuner kinds = two channel rows.** `channels.vcn` stays
   the key for favorites, airings, passes, `our_grabs` and `tuner.pick`. No
   "logical channel" migration. The guide shows both rows, each with its own
   number. "Channels per game" already books a game once across channels.
2. **Mixed Plex house.** A channel linked to a non-Plex guide source, and every
   playlist channel, is recorded by CouchElephant only. Plex DVR is offered
   only for channels whose guide is Plex. Linking a Plex-tuner channel to
   another source moves it off the Plex guide; its future Plex bookings are
   cancelled and rebooked with CouchElephant, with a notice. Plex-guide
   channels behave as today.
3. **Who deletes recordings with no Plex: CouchElephant.** Delete from the web
   pages and the apps works with no Plex (no Plex call). Passes gain keep
   rules: keep all (default), keep the last N, delete N days after watched.
   One-off recordings: keep all, or delete N days after watched (house knob).
   A recording handed to Plex follows Plex, as today. In this piece (designer's
   recommendation; the owner OKs it with the spec). Every manual delete gets the red confirm step from
   point 4. A pass with a keep rule says on its page what it will delete next.
4. **Schedules Direct purge (owner agreed 2026-11-29).** Removing the SD source
   deletes everything that came from it: the stored login and lineups, SD guide
   rows, SD guide channels and channel links, and every cached SD picture,
   including pictures copied onto recordings (they fall back to the drawn
   title card). Future bookings found only through the SD guide are cancelled.
   No hidden or stale SD config stays behind. Recordings, their titles,
   episode text and library file names stay: they are the user's own
   recordings. Passes stay and match again by title once another guide covers
   the channel.
   **Red confirm step** (owner rule: ample warning and a red "are you sure"):
   before anything is deleted, a dialog lists the real counts, for example
   "Removes 3 lineups, 14 days of guide, 2,140 pictures, and cancels 6
   upcoming recordings. Your 41 recordings stay." The user must click a red
   Remove button. The same pattern applies to removing any guide source or
   playlist.
5. **Passes across a source change.** A pass keeps working when its channel
   moves to another guide source: matching falls back to series title plus
   channel when the series key no longer matches. A pass that finds no airing
   for 14 days after a source change gets a notice.
6. **`dry_run` is Plex-only.** With no Plex it is off and hidden. In a Plex
   house it keeps today's meaning.
7. **Library folder default = `library/` inside the recordings mount**
   (`/recordings/library` in Docker), so no new mount, and moving a recording
   into it is a rename. The user can point it anywhere. In a Plex house with
   handover off, recordings also go there.
8. **Viewing copy.** Same as a handed-over recording today: the HLS viewing
   copy stays under `{uid}` until the existing tidy rule removes it, then
   playback uses on-demand HLS from the library file.

## Left to the builder

- Table and column names beyond those named here; migration shape.
- Whether "finished, in library" is a new state.
- The playlist size over which channels start off.
- Streaming XML parser choice (stdlib `iterparse` is fine).
- How the Plex sync is wrapped as a source, so long as Modes 1 and 2 do not
  change.
