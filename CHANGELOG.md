# Changelog

## 1.5.105 - 2026-12-31

### Added

- **The HDHomeRun guide, with one press.** SiliconDust, the maker of HDHomeRun,
  gives its owners a free guide. Press **Use the HDHomeRun guide** on the setup page
  or in Settings, Channel sources, Guide data. There is no account and nothing to
  type. It lists the next 2 days, or 14 with SiliconDust's own DVR guide
  subscription, so passes and bookings see only that far ahead.
- **XMLTV guides that mark a program live or new** now use it: the live game is
  picked over its replay. Only the older "premiere" mark was read before.

### AI ad detection

Measured again on recordings checked by hand. Break edges
within one second of the real cut went from 54 of 116 to about 100 of 116, and
the checks used about 14% fewer tokens.

#### Fixed

- **Skip ad lands where the show comes back.** The pictures the AI looks at were
  taken 7 to 9 seconds after the time printed on them, so breaks often started
  too early and the exact edge was looked for in the wrong place.
- **Breaks start and end on the real cut.** Most channels put a moment of black
  and silence between the program and the ads. CouchElephant now finds it in the
  recording itself, with no AI, and moves the edge there.
- **A commercial heard before no longer moves a break.** Known commercials were
  used to guess where a break starts and ends, which put right edges up to 20
  seconds off.
- **Commercial fingerprints no longer mark the program as ads.** Without AI, one
  known commercial could mark minutes of the show after it. On one football game
  that was 12 minutes. Now only the commercial itself counts.

#### Changed

- When the standard detector and the cuts agree on a break the AI found, the AI
  is not asked about its edges. That is where the tokens are saved.
- Slips the AI makes now and then are put right from the cuts: an end far past
  the show's return, a hole in the middle of a break, and a promo just before it.

## 1.5.104 - 2026-12-31

Backups, exports and restores bring back more, and keep your keys to themselves.

### Fixed

- **Restoring a backup without keys no longer signs the server out of Plex.** A
  restore, or an import with "Replace everything", removed the Plex token and
  other keys held here when the file had been made without them. They now stay.
- **An import or a restore works when you have a notification set up.** It stopped
  with an error partway through.
- **Keys no longer leave in a plain export.** The TMDB and TheSportsDB keys were in
  every export, and the database file in a scheduled backup also held the AI
  services' API keys and the passphrases of other backup jobs, even with
  "Include passwords and keys" off. An export or backup you made earlier still
  holds them, so keep those files private or delete them.
- **A pass keeps its keep rule** ("keep the last 5") through an export, an import
  and a database copy.
- **Single recordings you booked with CouchElephant DVR** are in exports, backups
  and the database copy. One whose time has passed is not booked again.
- **Restoring a scheduled backup brings back your tuners, playlists, guides, AI
  services and channel choices** (guide links, hidden channels, numbers) when it
  holds the database files. It used to ignore them. What you added since stays.
  If the backup was made without keys, the page names the playlists and guides
  whose link or sign-in you have to type again.
- A scheduled backup larger than 64 MB can be restored. A damaged one is refused
  before anything changes.

## 1.5.103 - 2026-12-28

Found while the Android apps were built and reviewed, and fixed in the iPhone,
iPad and Apple TV apps.

### Fixed

- **Live TV comes back when you come back.** Return to the app while the server
  or the network is not there yet, and the player stays open and keeps trying
  until the channel is on. It used to try twice, close and show an alert.
- After a channel's session has ended, Play or the same channel in the guide
  tunes it again. The player had to be closed first. The message no longer
  covers the Play button on an iPhone or iPad.
- A recording resumed while the server is away keeps its place for as long as
  that takes, and a stream that is lost no longer saves 0:00 as your place.
- After headphones are unplugged, or a call or another app takes the sound, live
  TV no longer starts through the speaker by itself, at the pause limit or when
  you come back to the app. The tuner goes back, and Play tunes the channel again.
- A device stays awake while a lost stream is tried again, for up to half an
  hour.
- Multiview: removing a tile while the last other one still tunes keeps that
  channel. The sound of a tile the server refused goes to the nearest one left.
  Unplugged headphones pause the tile with the sound, and the others play on.
  Multiview opened from a channel whose session has ended tunes it again.
- Switching to another server closes the player, gives the tuner back to the
  old server at once and drops the old server's lists. A refund closes the
  player too.
- The app no longer closes by itself when the server answers a player that has
  just been closed.
- A link to another server asks its question over the player too.
- A pairing code that runs out after 10 minutes is replaced by a new one, and a
  code still waiting no longer takes over the access code screen.
- Guide on the Apple TV: Right on a channel whose listings end early keeps the
  hours on the screen, so the highlight stays in view.
- Guide on the iPhone and iPad: channels or hours that did not load at the edge
  are asked for again without another scroll.
- Schedules says why the list did not load, with Try again.
- The server answers "not found", not an error, when a piece of video is
  deleted just as it is asked for.

## 1.5.102 - 2026-12-25

### Fixed

- Messages that send you to a place in Settings now use the names Settings
  has today (for example "Settings, Recording, Plex" and "Settings, Channel
  sources, Program info"). A test keeps them right.
- The iPhone, iPad and Apple TV apps use the same Settings names as the web
  page: Default DVR, Video conversion, Notifications.

## 1.5.101 - 2026-12-20

### Fixed

- A watchable copy that stops at the same place every time now waits longer
  between tries (up to 10 minutes) instead of being made again from the start
  over and over. A copy that gets further each time still restarts at once.
- Schedules Direct is no longer asked for a station that dropped out of the
  lineup and is kept only for a guide link you set.

## 1.5.100 - 2026-12-20

### Fixed

- **A recording never stops for good while its channel can come back.** The
  watchable copy is started again for as long as the recording runs (it used
  to stop after a few reconnects), a capture that trips on a busy database
  tries again instead of going quiet, and one failing step no longer holds up
  every other recording.
- An IPTV live channel gets up to two minutes to start before it is called
  failed (an antenna channel keeps one minute).
- Schedules Direct keeps a guide link you set when its station drops out,
  like XMLTV does, and Settings shows it as no longer in the guide.
- Live TV's scrub bar forgets a copy that was deleted or replaced.

## 1.5.99 - 2026-12-20

### Added

- **Caption size and Clear captions.** The captions menu in the player has
  five sizes (Smallest, Small, Default, Large, Largest) and Clear captions,
  which takes a stuck caption line off the screen. Same on the web, iPhone,
  iPad and Apple TV. Each device keeps its own size.
- **Each recording says which detector found its ad breaks** (AI or the
  standard detector) and, when an AI check failed, why in plain words.

### Fixed

- When the server ends a live session (a recording needed the tuner) or a
  recording is deleted, the player says why and stops, instead of trying the
  stream again forever.
- Live TV no longer refuses a free tuner while another channel is starting.
- Two devices on the same channel: one closing no longer ends it for the
  other, and a canceled start no longer keeps a tuner busy.
- The guide-link picker in Settings lists only guide rows that still exist.
- Playlist numbering waits for a running refresh instead of skipping it, and
  the edit card warns before a new first number renumbers the channels.
- The short-guide check reads less of the database.

## 1.5.98 - 2026-12-20

### Fixed

- **Live TV and recordings never give up when the source stops.** When an
  IPTV channel stops sending, the player says so over a black picture and
  plays again by itself as soon as the channel is back. It no longer stops
  with "The video stopped". A recording keeps trying for as long as it is
  wanted.
- The server waits longer for an IPTV channel's first data after it connects
  again (up to 45 s), so a slow provider or proxy is not hung up on and made
  to start over.

## 1.5.97 - 2026-12-18

### Changed

- **The web Guide starts at the current time**, like the iPhone and Apple TV
  apps. It used to start 30 to 59 minutes back.

## 1.5.96 - 2026-12-18

### Changed

- **Recordings use the Guide's filters.** The All, Sports, TV and Movies row
  is replaced by the Guide's own Filters button: Source, Category (the
  Guide's genres and your channel groups) and Favorites. It lists only what
  your recordings have, hides Source when there is only one, and is
  remembered. A saved Sports or Movies choice carries over. Home's See all
  clears it. When it hides everything, the list says so and offers Clear
  filters.
- Each recording in the recordings list now says its genres, its channel's
  source and group, and whether the channel is a favorite. Nothing that was
  there changed.

## 1.5.95 - 2026-12-17

### Changed

- **Web Recordings matches the apps.** On Home, See all for Recording now
  and Recent recordings opens Recordings in Air time order with the All filter, Unwatched
  off and an empty search, and remembers those choices, as the iPhone, iPad
  and Apple TV apps do. When Unwatched hides everything, the list now says
  "Everything here has been watched. Turn off Unwatched to see it."

## 1.5.94 - 2026-12-17

### Added

- **Schedules tab.** Everything set to record (Scheduled, Sports pass,
  Season pass, and the add button) now has its own tab, between Recordings
  and Settings. Old links and bookmarks still land in the right place.
- **Find a recording fast.** The Recordings tab has a search box that is
  always there. It looks only through your recordings: title, episode name,
  channel name and number. It ignores case and accents, so "cafe" finds
  "Café".
- **Two ways to list recordings.** Program groups every episode under its
  show. Air time lists everything newest first. The All, Sports, TV and
  Movies filter works with both, and an Unwatched switch hides what you
  already watched to the end. Each device remembers your choices.
- **Storage bar.** Turn on Settings, Recording, Storage, Show how full
  storage is, and a small bar in the header shows how full the recordings
  disk is. It turns amber below 50 GB free.
- **Biggest recordings.** Settings, Recording, Storage lists the 20 largest
  recordings kept on its own disk, biggest first, with a Delete button on each.

### Changed

- **Home rows stop at 10.** Each row on Home shows at most 10 items, then a
  See all card. Recent recordings opens the Recordings tab in Air time order.
- **Thousands of recordings stay quick.** The recordings list keeps each
  finished recording's length on file instead of reading the video files on
  every visit. With 5,000 recordings the list loads in under half a second
  (it took up to 8 seconds before), and the page draws 100 at a time with a
  Show more button.
- **Top Shelf shows 10.** The Apple TV Top Shelf shows up to 10 recent
  recordings.

### Fixed

- **A slow network share can no longer hold up a recording.** The check that
  tidies copies already handed over to Plex now looks at a few hundred at a
  time in the background, instead of every one on every pass of the loop
  that starts recordings.

## 1.5.93 - 2026-12-17

### Changed

- **AI ad detection is more accurate and cheaper.** The AI now only says
  which frames are ads, and CouchElephant works out where each break starts
  and ends. Before, the AI read the times off the pictures itself, and it
  often cut breaks short or ran them into the show. In tests on real
  recordings, the fast models (such as Claude Haiku) now match the bigger
  ones, each check uses 30 to 40% fewer tokens, and it finishes
  sooner.
- **Skip ad comes sooner on live TV.** Live TV and a recording you are
  watching while it records are checked every 4 minutes. A check that ends
  in the middle of a break looks again 2.5 minutes later. Before, Skip ad
  could come up to 10 minutes after a break ended.

### Fixed

- **AI checks finish on recordings of any length.** One bad step no longer
  throws away a whole check, so a 4-hour game or an 8-hour block finishes
  like a 20-minute show. A spot that cannot be read is skipped, and the
  standard detector's breaks still cover it. An AI reply that is not JSON is
  asked again once and no longer pauses the service. A check fails only
  when more than half of its steps fail, or when the service is signed out
  or out of quota.
- **A busy disk no longer skips pieces of long recordings.** Reading a
  piece gets more time the longer the piece is, and a piece that still runs
  out of time is read once more. An 8.7-hour test skipped 5 pieces while
  four shows recorded at once.
- **A short last piece no longer fails the check.** When a recording ended
  a few seconds into its last piece, ffmpeg found no picture there and the
  whole check failed.
- **A busy database no longer fails a finished check.** The AI's results are
  saved again after a short wait. The server log names any task that holds
  the database longer than 5 seconds.

## 1.5.92 - 2026-12-16

### Changed

- **Live TV never waits for the AI.** Live TV and recordings in progress have
  their own lane for AI checks, so checking a backlog of old recordings never
  holds up Skip ad on what you are watching. Finished recordings are checked
  1 to 4 at a time (Settings, Recording, Commercials, "Finished recordings
  checked at once", default 1).

## 1.5.91 - 2026-12-16

### Fixed

- **Skip ad waits for the AI.** With AI checks on, a live break is offered
  only after the AI has checked it and seen the show running again. Before,
  the standard detector's break showed first and often ended one ad early.
- **A failed AI check no longer wipes the standard breaks.** Where an AI
  check fails, the standard detector's breaks stay, so Skip ad no longer
  shows and then vanishes.
- **AI checks work on news.** A 6-minute live piece may be mostly ads; only a
  whole show is held to the "mostly ads" limit, which refused a news break.

### Changed

- **Guide:** every channel row shows its number under the logo, and a
  channel with no logo shows its number once. The legend reads "Will
  record" and "Live", one color whoever records the show; the program's
  details say when Plex records it.

## 1.5.90 - 2026-12-16

### Added

- **AI ad detection on live TV.** Live TV is now checked too, every 6
  minutes of video, so breaks are found while you watch. On a 42-minute test
  the standard detector found 1 break and the AI found all 3.
- **Skip ads automatically** (Settings, Recording, Commercials). Off by
  default.
- **How the AI checks are doing.** Each check writes one line to the server
  log, and every 6 hours a summary says OK, Check settings or Failing. The
  same line shows in the AI ad detection settings.
- **Web player:**
  - Play, Pause, Mute, Full screen and Captions are icons.
  - New Back 5 seconds and Forward 10 seconds buttons. The Left and Right
    arrow keys now match them.
  - Large Back 5, Play/Pause and Forward 10 buttons show on the picture
    while the pointer moves over it.
  - After 3 seconds with no movement, the bars and buttons fade out and the
    picture fills the window.
  - A **Small player** button keeps the show playing in a corner while you
    use the rest of the site.

### Changed

- **Skip ad waits for the whole break.** A break is offered only when every
  ad in it is found, the show is back, and the end is known.
- **The server's own log goes to `docker logs`** and the service log, not
  only to the server log page.

### Fixed

- **A restart no longer forgets how far the AI checked a live show**, so it
  neither pays to check the same minutes again nor hides breaks it found.

- **Test on a CLI service no longer fails right after a restart.** The
  sign-in check allowed 10 seconds, and the first one after a restart can
  take longer. It now allows 45.
- **Mac installer builds no longer fail on a busy port.** The build's own
  start-up test picked a port that a Mac can also give to an outgoing
  connection. It now picks a port outside that range and tries another if it
  is taken.

## 1.5.89 - 2026-12-16

### Added

- **OpenRouter in AI Services.** One key reaches hundreds of models. The list
  shows only models that can read a picture and answer in text.

### Changed

- **AI ad detection reads plainly.** The button that read like the brand
  "OpenAI" is now "Set up an AI service". The offer to check older
  recordings shows only once a service is set up, and "Backfill" is gone.

### Fixed

- **AI commercial checks through a CLI work.** Claude's fast model tried to
  run a script to look at the picture, was refused, and stopped with no
  answer. Claude now has only the file reader, and every CLI (Claude, Codex,
  AGY, OpenCode) is told to look and answer, never run commands. Codex failed
  every check, because its strict answer format needs
  `additionalProperties: false`; it now gets it. Tested live with Claude,
  Codex and AGY.
- **The problems panel no longer says "with Plex"** for problems that are
  not Plex's (AI, storage, rules). AI notices no longer say "comskip".
- **A fifth live channel no longer gets a tuner that is busy.** When several
  live channels start at once (multiview), a start in the moment a stream
  connected could find a tuner free that was not. The release build of the
  Mac installers also stops waiting on Apple's notarization after 25 minutes
  and tries once more, instead of waiting for hours.
- **AGY installs like Claude.** In AI Services, Install for the AGY CLI ran a
  placeholder that only printed a note. It now runs Google's own installer,
  and Update runs `agy update`. Sign in prints Google's link and asks for the
  code, like Claude and Codex, so it works on a server with no screen.
- **OpenAI and Gemini API fixes.** OpenAI's newer models (GPT-5, o-series)
  refused the request, because they need `max_completion_tokens`. OpenAI,
  Gemini and OpenRouter replies get more room, so a model that thinks first
  still has room left to answer.

## 1.5.88 - 2026-12-15

### Changed

- **Settings use the names other DVR apps use.** Every label, heading and help
  line was checked against Plex, Channels DVR, Jellyfin and Emby. Made-up
  names, notices that only said things were fine, and long explanations are
  gone. The main moves:
  - **Recording** is now four tabs: Recording, Commercials, Storage and Plex.
    "Who records" and "Behavior" are gone. "Record new shows with" is
    **Default DVR**. Pause is a **Pause the DVR** switch.
  - **Live TV** saves only its own fields. "Picture quality of the copy you
    watch" is **Video conversion**.
  - **Guide** has one **Channels** table: number, language, logo, hide and
    guide listing on each row. The Languages, Artwork and Logos tabs are
    merged into it. The time zone list starts with US zones and offers this
    browser's zone.
  - **Channel sources**: Guide data, IPTV playlists, Plex server and Program
    info. Every box has a label.
  - **Notifications** (was Alerts) shows only the fields for the type you pick.
  - **Remote access** has one switch: Allow access from outside your home
    network. Cloudflare fields show only when Cloudflare Access is picked.
  - **Users** (was People): edit a user's password or access on their row.
  - **Backup**: Scheduled backups and Database copy.
  - **AI Services** is a short list; each service opens when you set it up.
  - **Show advanced settings** now also hides the power-user options:
    trusted proxies, video conversion, commercial fingerprints and Plex
    details.
- **Help and about** shows the server address, web port, data and recordings
  folders, a Check for updates button and the server log (view and download).

### Fixed

- **Settings search goes to the setting.** A result opens the tab that holds
  it and scrolls to it. Each tab shows its match count, and Enter steps to
  the next match.
- **Storage tab showed only in Plex houses.** It now shows on every server.
- **The Plex server tab said CouchElephant "rides on" Plex.** Plex is optional,
  and the page now says so.

## 1.5.87 - 2026-12-15

### Added

- **Settings, Recording, Storage.** Shows the recordings folder and the free
  space on its disk, warns below 50 GB, and picks another folder with a folder
  browser, on every install type. Recordings already made stay where they are
  and still play. In Docker, a folder that is not on a mounted disk is refused,
  because it would be lost on update. The library folder moved here too, so it
  can be changed after setup.
- **People: add a person.** Username, password, and either "Watch and record"
  or administrator. The new person joins the list at once.
- **Address the apps use** under **Settings, Devices**. It replaces
  `COUCHELEPHANT_ADDRESS` when the QR code shows the wrong address, and the QR
  code changes at once.

### Changed

- **Televisions and sign-in is now Devices and remote access**, with the tabs
  **Devices**, **Remote access** and **People**. The iPhone, iPad and Apple TV
  apps get the same names in their next build.
- **"Plex's boxes"** in Channel sources now reads "CouchElephant finds the
  boxes Plex uses and the ones on your network by itself."

### Fixed

- **"I have no name!" in the AI terminal.** With `PUID` set, the container
  now names that user `couchelephant`, so the prompt and tools that need a
  user name work.
- **A taken username locked the accounts database.** The failed save held its
  write open, so later sign-ins and changes failed with "database is locked".
  Every account write now rolls back when it fails.

## 1.5.86 - 2026-12-14

### Fixed

- **Settings tabs no longer hide under the advanced toggle.** The **Show
  advanced power-user settings** checkbox now has its own row above the tabs,
  next to the close button. Tabs that do not fit scroll sideways, with a fade
  on the edge that has more, and the chosen tab always scrolls into view.
- **Settings on a phone.** Each section button in the top row is now as wide
  as its name (it was 800 px wide, so the row showed one empty teal bar), and
  the close button no longer sits on top of a section name.

## 1.5.85 - 2026-12-14

### Added

- **Local and opt-in anonymous ad recon.** Silently grades commercial break
  accuracy from normal playback skips and rewinds with zero prompts, extracts
  non-invertible Chromaprint audio signatures to improve standard `comskip`
  ad detection and skip redundant AI edge-snap calls on known commercials, and
  adds a visible **Ad recon** card in **Settings > Recording** with an
  unchecked-by-default anonymous sharing toggle plus a reference Cloudflare
  Worker + R2 hub template (`deploy/recon-worker/`).

## 1.5.84 - 2026-12-14

### Added

- **AI Services (Beta) and AI-Assisted Ad Detection (Beta).** Available
  behind the upper-right **Show advanced power-user settings** toggle in
  Settings (off by default). Supports 4 HTTP API providers (Anthropic, OpenAI,
  Google Gemini, OpenAI-compatible / Ollama) and 4 local CLI tools (Claude CLI,
  Codex CLI, AGY CLI, OpenCode) with an admin-only web terminal, dynamic
  non-flagship model selection (`auto:fast` default), per-service daily token
  limits (`0` = unlimited), two-pass contact-sheet vision edge snapping,
  automatic failed-recording backfill on recovery, separate optional live AI
  model/service (off by default), per-recording Re-detect ads, and strictly
  once-per-issue notifications with automatic fallback to standard detection on
  any AI error.

### Fixed

- **Baseline commercial detection break splits.** Eliminated overlapping
  duplicate live breaks and merged brief mid-break splits across all installs.

## 1.5.83 - 2026-12-13

### Changed

- **Dismissible off-season team pass notices with seasonal reset.** The "A team
  you follow has no games in the guide" notice now offers a Dismiss button so
  out-of-season teams do not sit on the header badge all winter. Dismissals are
  tracked per team pass: dismissing one team still allows another unmatched team
  to alert, and as soon as a dismissed team has a game in the guide again, its
  dismissal resets so it will warn fresh when the next off-season arrives. The
  hint wording also drops the Plex-specific phrasing in favor of the guide.

### Fixed

- **Crisp web launch intro artwork.** The web launch intro now loads the full
  822x536 master mark (`/static/mark-intro.png`) instead of upscaling the
  196x128 top-bar thumbnail.

## 1.5.82 - 2026-12-13

### Fixed

- **Orphaned stand-in recordings in CouchElephant's own recorder.** Stand-in
  bookings made for a generic sports slot (such as "NFL Football") before the
  guide names the matchup previously tracked `expectation_id` only on Plex
  bookings (`our_grabs`), leaving CouchElephant-recorded stand-ins uncleaned
  when the guide named the real game on a different slot. `recordings` now
  stores `expectation_id` (with an automatic startup backfill for existing
  pass stand-ins), settles or cancels stand-ins in both Plex and standalone
  houses when the guide names, moves, or drops a game, updates full program
  metadata in place when named in the same slot, hides held stand-ins from the
  waiting list, and displays the matchup title and stand-in note on the
  schedule.

## 1.5.81 - 2026-12-13

### Fixed

- **Live TV stopping during hourly guide syncs.** `sync_guide()` previously held
  one SQLite write transaction open across Plex HTTP section fetches, tens of
  thousands of upserts, FTS5 rebuilds, and `ANALYZE`, causing live viewer
  keepalives to time out with `database is locked` so the idle reaper ended
  active channels. Guide syncs now fetch all sections before opening a write
  transaction, commit upserts in 500-program batches, and run search index
  rebuilds and `ANALYZE` in separate short transactions (for Plex, XMLTV, and
  Schedules Direct). `sync_recordings()` and `detect_languages()` also finish
  network and CPU work before opening a write transaction.
- **Live keepalive, cleanup, and device auth resilience.** Live viewer
  heartbeats are now tracked in memory if SQLite is briefly busy so an active
  stream is never reaped as idle, `_end_live()` and `cancel()` delete the
  database row before stopping capture or removing files so a failed delete
  cannot leave an auto-restarting session, and paired device auth tolerates a
  deferred `last_seen` update during transient database locks.

## 1.5.80 - 2026-12-13

### Fixed

- **Cross-OS and network share handovers.** Handing a recording to Plex (or
  filing into CouchElephant's own library) now inherits group and world write
  permissions from the parent folder (defaulting to `775` / `664`) instead of
  stripping them with hardcoded `755` / `644`, and tolerates `chmod` errors on
  SMB/CIFS, SSHFS, NTFS, and exFAT mounts.
- **Windows Plex folder scans and reserved names.** Targeted Plex scans now
  normalize path separators (`\` vs `/`) to match the Plex server's OS, Plex
  file lookups match Windows backslashes, `clean()` escapes Windows reserved
  names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`..`LPT9`), and `.part` replacements
  retry briefly on Windows/SMB sharing locks before cleaning up cleanly.
- **Clearer Windows folder permission guidance.** Unwritable folder notices on
  Windows or for Windows/UNC paths now point to Windows Security and SMB share
  permissions instead of Unix `chmod`.
- **Clearer Plex delete refusal errors.** When Plex returns HTTP 400 or 403 on
  a delete, CouchElephant now explains that Plex refused the delete and points
  to share folder permissions (`PUID`/`PGID`) and Plex's Allow media deletion
  setting, instead of saying Plex did not answer.

## 1.5.79 - 2026-12-12

### Fixed

- **Live preview pictures keep updating.** Preview pictures for live TV and a
  recording still being made no longer stop early when the stream closes for a
  moment, and start over cleanly when a restarted copy gets a new picture run.
- **A padded recording's bar spans the whole recording.** On the Apple apps, a
  recording with start or end padding now draws its bar from the recording's
  real start to its booked end rather than stopping at the guide slot.
- **A sports pass for a team with nothing in the guide can always be added.**
  Adding a pass for an off-season team used to stop with "Nothing from this is
  in the guide yet, so Plex has no options to offer for it." Now it is added
  and says "Added. CouchElephant will record every Kansas City Royals game as
  soon as it shows up in the guide." The pass picks games up the moment they
  appear. The same goes for a series that is not on yet. The message never
  names Plex, and the options screens in the apps and the web page simply have
  no extra options to show while the guide has nothing.
- The "waiting for the guide data" wording on the schedule, the calendar and
  the apps now says "the guide" everywhere, whatever the guide's source is.

### Changed

- **Clearer "Who records" setting.** Settings, Recording now names the section
  **Who records** instead of "CouchElephant DVR" on the web page, Apple TV,
  iPhone and iPad. With Plex, "Record new shows with" offers **CouchElephant**
  and **Plex** (migrating the old automatic choice to CouchElephant) and notes
  that CouchElephant can play a show from the start while it records. Without
  Plex, it shows no picker and says "CouchElephant makes every recording."
  When CouchElephant's recorder cannot run, the page and the apps show why and
  what fixes it in place.

### Added

- **iPhone and iPad recordings use our own player bar.** Finished and
  still-recording shows on iPhone and iPad now play with CouchElephant's own
  controls, preview pictures over the scrub bar, and held scrub cursor,
  matching live TV.
- **Allow deleting from the app itself.** Settings, This device, has "Allow
  deleting recordings on this device" on the Apple TV, iPhone and iPad. Choosing
  Delete on a device that is not allowed offers it right there, then goes on
  to the usual question. With sign-in off, any paired device can switch it. With
  sign-in on, the server only accepts it from a signed-in administrator and the
  app shows why when it refuses. The web page keeps its own control.

## 1.5.78 - 2026-12-12

### Added

- **A picture over the scrub bar.** While you move along the bar, a small
  window over the cursor shows the picture at that moment and its time, on
  the Apple TV, live TV on the iPhone and iPad, and the web page. The server makes one small
  picture every 10 seconds of each recording and live channel as it comes in,
  at the lowest priority, and keeps them beside the recording (about 4 MB an
  hour of TV), so they go when the recording goes.
- **The web player has one bar for everything.** A recording now has the
  same row as live TV (play, the bar with its length, volume, captions,
  audio, full screen), so it gets the preview too.

- **A launch intro.** A short teal power-on, the elephant, the signal and
  the name, with a soft chime, when the app or web page first opens. Any
  press or click skips it, and Settings turns it off (on the web, under
  This browser). It follows reduced motion and the iPhone silent switch.
- **Recordings open from every list.** In the Recordings tab, a finished or
  recording show opens to play, resume or start over, instead of "That
  broadcast is no longer in the guide". A long press on any recording, on
  Home or in Recordings, offers Resume, Start from beginning, Join live,
  Details and Delete.

### Fixed

- **The cursor stays where you put it.** After you moved along the bar and
  pressed Select on the Apple TV (or let go on the iPhone and iPad), the
  cursor flashed back to where the picture had been before it went to the
  new place. It now stays on the place you chose until the picture is there,
  and plays from it. The web player holds it the same way.

## 1.5.77 - 2026-12-12

### Added

- **No Plex, and Plex gets the recordings too.** A server set up without Plex
  can now hand finished recordings to a Plex server: Settings, Recording,
  CouchElephant DVR, **Also send recordings to Plex**. CouchElephant stays the
  guide and the recorder; Plex only receives each finished recording in the
  library folder you pick for TV, movies and sports. Turn it off and new
  recordings go to CouchElephant's own library again.
- **Support by email.** support@beamflash.com is on the website, the help
  pages and the privacy page.

### Changed

- **Finding the server.** Docker now uses host networking by default, so the
  apps find the server by themselves. The Welcome page and Settings,
  Televisions and sign-in show the address to type when they cannot.
- **Alerts say what happened.** Save, Send a test and Find chat now answer in
  place, and a new alert starts with every fault ticked.
- **Quick Start guides** for the server (all three setups), Apple TV, iPhone
  and iPad, alerts, and "Can't find the server?".

### Fixed

- **Schedules Direct lineups** show their name, not their ID, once added.
- Pages that pointed to "Settings, Recording, Televisions" or "Settings,
  Accounts" now name the real place: Settings, Televisions and sign-in.

## 1.5.75 - 2026-12-11

### Changed

- **Apple TV: a player of our own.** Live TV, recordings still being made and
  finished recordings on Apple TV now play with CouchElephant's own controls
  instead of Apple's stock player, the way YouTube TV and Sling do it. The bar
  shows the program's start and end times from the first second of a tune,
  with the recorded part filled in, a LIVE mark and a pause mark. Play/Pause
  and Select pause and play in every state, from the moment a channel starts.
  Above the bar: Skip ad, Go to live, Start from beginning, Info, Subtitles,
  Guide and Multiview. Captions sit above the bar while it is up.

### Fixed

- **Apple TV: Play/Pause on live TV.** Apple's stock player would not pause a
  live channel in its first minute or so, and kept the remote's Play/Pause to
  itself. With our own player that can no longer happen.

## 1.5.74 - 2026-12-11

### Changed

- **A new look of our own.** The logo's TV now shows an antenna with a
  broadcast signal, and CouchElephant's color is teal everywhere: the app
  icons, the web page, the Apple TV, iPad and iPhone apps, and the website.
  Buttons, tabs, the guide's now line and recordings CouchElephant makes are
  teal. Plex's own recordings stay blue-gray. Warnings stay amber.

### Fixed

- **Apple TV: Play/Pause on live TV.** On a real Siri Remote, Play/Pause did
  nothing while live TV played. Apple's player will not pause live TV until
  about a minute and a half of it exists, and while the bar showed program
  times it kept the button to itself. The bar now shows the program's times
  once the player can pause, and until then the app pauses it itself.

## 1.5.71 - 2026-12-10

### Fixed

- **Apple TV: choices in Settings open.** In the new Settings sections, a
  choice such as "New recordings are made by" opened an empty page, and Menu
  left the app. Choices now open as a menu over the page, and Menu comes back.

## 1.5.70 - 2026-12-10

### Changed

- **Settings in sections.** Settings on Apple TV, iPad, iPhone and the web page
  is now a short list of sections: This device, Live TV, Multiview, Guide,
  Channel sources, Recording, Alerts, Televisions and sign-in, Backup, and Help
  and about. Each shows only what exists on that device. Every setting has a
  plain name and one line saying what it does, the same on every device. For
  example, "Subtitles on other tiles" is now "Captions on the smaller tiles"
  under Multiview. No setting changed what it does.

## 1.5.69 - 2026-12-10

### Changed

- **Start a saved multiview session from the player.** On Apple TV and iPad,
  the Multiview button over live TV now offers "Saved multiview session",
  the same list the guide's Multiview button shows. Pick one and it starts.
  The menu also opens when you have saved sessions but no previous session to
  resume.

## 1.5.68 - 2026-12-10

### Fixed

- **Apple TV: a pause stays a pause.** Pausing with Select or Play/Pause and
  then pressing Back puts the bar away and keeps the picture paused. Before,
  the picture played again, and a pause made soon after moving through the
  show could be undone when the bar hid.

### Changed

- **Apple TV: Skip ad is on the bar.** Inside an ad break, Skip ad is the first
  button on the bar while the bar is up (a fast forward into a break shows the
  bar), as well as beside the picture when the bar is down.

## 1.5.67 - 2026-12-10

### Fixed

- **A closed app no longer holds a tuner for half an hour.** A live channel
  that was paused, and whose app then went quiet (closed, updated or put
  away), now gives its tuner to the next channel you start. Before, every
  start said "Every tuner is in use" until the pause limit ran out. A pause on
  a television that is still on keeps its tuner as before.
- **Problem reports send from Apple TV, iPhone and iPad.** The apps could not
  prove themselves to the report store, so every report waited on the device.
  Reports already waiting send on their own after the update.

## 1.5.66 - 2026-12-10

### Fixed

- **Apple TV: the remote's Play/Pause button works on live TV again.** Since
  1.5.64 the button paused live TV and then played it again at once, so it
  looked like it did nothing. Select was not affected.

## 1.5.65 - 2026-12-10

### Fixed

- **Apple TV: the first bar at tune-in shows the program.** The bar that comes
  up when a live channel starts now shows the program's start and end times
  at once. Before, it showed them only after it hid and came back.
- **Skip ad plays.** Pressing Skip ad while paused now moves past the break
  and plays. Before, the picture jumped and stayed paused, which looked like
  a black screen.

## 1.5.64 - 2026-12-09

### Changed

- **One bar on live TV shows the program.** On Apple TV, iPad, iPhone and the
  web, the one bar under a live channel now spans the program on now, from its
  start to its end, with the playhead where you are. The part your server has
  recorded is filled, so you can see how far back you can go. When the program
  ends, the bar moves on to the next one and keeps playing. There is still
  only one bar, and the program title shows once. Recordings are unchanged.
- **Apple TV:** the system bar itself carries the program's start and end
  times. A scrub that goes past the recorded part stops at what is recorded.
- **iPad and iPhone:** on live TV, one set of controls replaces the player's
  own: program bar, play and pause, back and forward 10 seconds, Picture in
  Picture, AirPlay, and a subtitles and audio menu. Lock screen controls keep
  working. Recordings keep the player's own controls.
- **Web:** on live TV, one control row replaces the browser's own: play and
  pause, program bar, mute and volume, captions, audio track and full screen.
  Keys: Left and Right step 10 seconds, Home goes to the first recorded
  second, End to live, Space or K plays and pauses, M mutes, F full screen,
  C captions. Recordings keep the browser's controls.

### Known limits

- Apple TV does not draw a gap where the tuner sent nothing mid-program.
- On Apple TV, a scrub that ends outside the recorded part can leave the
  picture paused for about 5 seconds, until the bar hides.
- iPad and iPhone: Picture in Picture shows only when Background play is on.
  Captions may sit over the bar in landscape while the controls are up.

## 1.5.63 - 2026-12-09

### Changed

- Live TV shows one scrub bar again; the separate program bar from 1.5.62 is
  removed while the player's own bar is reworked.

## 1.5.62 - 2026-12-08

### Added

- **Live TV program bar.** On live TV (antenna and IPTV) the bottom bar now
  spans the program on now, with the playhead where you are in it. Only the
  part your server has really kept is blue. On the web, Apple TV, iPad and
  iPhone.
- **Short guide warning.** A notice (also sent to your alert destinations) when
  a guide source reaches less than 12 hours ahead, so a stalled guide shows up
  before the grid goes blank.
- **Ignore playlist numbers, start at N.** A new switch on each M3U playlist
  drops the numbers the playlist gives its channels and numbers them from the
  one you choose.
- **Record by time on No guide channels** in the Apple apps (Apple TV, iPad and
  iPhone), as the web page already could.

### Changed

- **Better commercial detection.** Fuzzy logic is on, so recordings from
  syndicated and IPTV channels with shorter show segments find their breaks more
  fully.
- **Live start is more reliable.** A channel you leave while it is still tuning
  no longer shows a false failure, and leaving multiview gives its tuners back
  at once.
- **The calendar uses your local day** in the Apple apps.

### Fixed

- **Stale guide links.** A channel linked to a guide channel that was later
  dropped from the guide is relinked on the next refresh.
- **Upgrade numbering.** An upgrade no longer renumbers a live channel that
  shares a number with a switched-off entry from an earlier version.

### Apple apps (TestFlight TV 47, iPhone/iPad 37)

- **Apple TV Guide search** opens the standard tvOS search with the keyboard and
  Siri dictation ready, and Menu returns to the Guide.
- **iPad guide:** a long press anywhere on a channel box opens its menu.

## 1.5.61 - 2026-12-07

### Added

- **Schedules Direct guide support enabled.** Official Schedules Direct support
  is now turned on in setup and **Settings, Guide, Sources** (disabled only in
  public demo mode). Bring your own Schedules Direct account, add up to 4
  lineups, pull 14 days of guide listings, and keep program artwork locally on
  your server.
- **Household-wide saved multiview layouts.** New server table
  `multiview_layouts` and `/api/tv/multiview/layouts` routes store named
  multiview layouts (channel list, focus ring, and Focus view featured tile)
  for the whole house and include them in database backups and restores.
- **Record from a live multiview tile.** New `POST /api/tv/live/{rec_id}/record`
  route records the program currently airing on a live channel by taking over
  its active tuner capture without interrupting playback, and returns capture
  seamlessly when the recording ends or is canceled.

### Apple apps (TestFlight TV 44, iPhone/iPad 34)

- **One Multiview button on the player bar.** Opens a single menu offering
  "Resume previous multiview session" (when one exists) and "Start new
  multiview session", replacing the old second action row.
- **Start multiview from live guide programs.** Long-pressing a live program in
  the guide offers "Add to a new multiview session" (Apple TV and iPad). Both
  "Watch live" and the new option now check the real clock so ended programs no
  longer offer live actions.
- **Multiview sessions button and auto-hiding controls.** A new circular
  sessions button next to "Add a channel" saves, loads, renames, and deletes
  named layouts. Both controls fade out after 5 seconds of idle time and wake
  on any input.
- **Record from the multiview tile menu.** Healthy tiles offer **Record** after
  "Change channel" and show a red recording dot (`tileRec`) and disabled
  "Recording" entry once active.
- **Focus view.** Choose **Focus view** on any tile (2 to 9 tiles) to enlarge
  it top-left with remaining tiles along the right side and bottom, or
  **Return to regular view** on the featured tile. Focus view saves and loads
  with named layouts and the last layout.
- **Subtitles on other tiles.** New **Subtitles on other tiles** setting
  (**Always**, **Never**, or **Only when I have subtitles on**, default
  **Always**) on Apple TV and iPad controls captions on non-focused multiview
  tiles.
- **Search Filters.** One pinned **Search Filters** box at the top of the Apple
  TV, iPad, and iPhone Filters sheet narrows genres, IPTV groups (including
  server-side search for large lineups), and airing filters live as you type.

## 1.5.60 - 2026-12-05

### Apple apps (TestFlight TV 43, iPhone/iPad 33)

- **Apple TV guide hold fixed for good.** The guide now owns one cursor and
  draws focus itself, so holding Down (or Up, Left, Right) from any program
  moves one way only, in the main guide, the guide over live TV and the
  multiview picker, at any guide size. Up from the first row leaves to the
  bar above; jumps, Quick-Jump and the Day bar move the same cursor.
- **Multiview on the first player bar.** The Apple TV player bar offers
  Multiview from the first time it shows, on live TV and on recordings still
  in progress.
- **Multiview focus ring on Add a channel.** The ring now follows the remote
  onto the Add tile and the add row; the add row has its own strip below the
  tiles.
- **Long live waits.** The apps keep waiting while the server fills the live
  buffer and stop at once when the server reports a failed channel.

### Changed

- **Live TV waits for the buffer.** Two new server settings: "Start playback
  before the buffer is full" (on by default) and "Longest wait before starting
  anyway" (10 seconds by default, 1 to 120). With the first off, live TV waits
  for the whole buffer, however long. A source with a buffer under 8 seconds
  used to start after that many seconds and now waits up to the longest wait
  (10 by default). A channel that sends nothing for a minute now reports the
  failure on every app instead of spinning.

## 1.5.59 - 2026-12-04

### Added

- **Unified Filters button with dedicated Favorites toggle across all guides.**
  Web, iPhone, iPad, Apple TV, live TV overlays, and multiview pickers now
  share one consistent filter bar: a single `Filters` button holding Source,
  Category or Group, and airing Include/Exclude filters (with an active filter
  count badge and Clear all button), next to a standalone `Favorites` toggle.
- **Quick-Jump (Top, 1/4, Halfway, 3/4, Bottom) in all guides.** Pressing Left
  from a channel on Apple TV, clicking the left edge of a channel or the
  Channel header on Web and iOS, or opening Jump now offers quick-jump buttons
  to Top, 1/4 down, Halfway, 3/4 down, and Bottom alongside direct channel
  number entry, backed by `GET /api/tv/guide/jump?position=...`.
- **Day bar on Apple TV and iPhone/iPad guides.** The `Today` plus upcoming
  days bar from the Web guide is now available on Apple TV, iPhone, and iPad
  guides so you can jump straight to any day in the guide horizon.

### Fixed

- **Blank recording thumbnails and `manifestLoadError` behind HTTPS reverse
  proxies.** API base URL helpers now honor `X-Forwarded-Proto`, `CF-Visitor`,
  `Forwarded`, and same-host `Origin`/`Referer` HTTPS headers so thumbnails,
  channel logos, and HLS playlists use `https://` behind reverse proxies
  instead of being blocked as mixed content.
- **Apple TV Guide Search Back/Menu button jumping to Home.** Guide Search now
  presents in an isolated full-screen cover with an explicit `Guide` back
  button and exit handler so pressing Back/Menu always returns to the Guide
  even when the search box has text.
- **Playlist refresh wiping enabled IPTV channels on `tvg-id` shifts.**
  `playlist.refresh()` now adopts shifted or renamed entries in place by
  matching their stream URL (and unique `(name, group_title)` fallback if both
  URL and `tvg-id` rotate), using a two-phase key update so channel shifts
  preserve `enabled`, channel numbers, and user customizations without creating
  duplicates or disabling the lineup.
- **New channels in enabled groups staying enabled on big playlists.**
  Playlists over `BIG_PLAYLIST` (500 entries) still start all off when first
  added, but subsequent refreshes now enable genuinely new entries arriving in
  groups that are already turned on while keeping disabled groups off.

## 1.5.58 - 2026-12-04

### Added

- **Per-source live buffer.** Every tuner box and M3U playlist now has a
  configurable `Live buffer` setting (`0s`, `6s`, `10s`, `15s`, `20s`, up to
  `30s` via API). HDHomeRun tuners default to `0s` for instant zapping while
  M3U playlists default to `10s` to absorb bursty IPTV delivery. Live HLS
  playlists tag `#EXT-X-START:TIME-OFFSET=-<seconds>,PRECISE=NO` and wait for
  the cushion (with an 8-second safety cap) before reporting playable.

### Changed

- **Direct HLS remux for progressive H.264 streams.** Full-size live and
  recording viewing copies of progressive `yuv420p` H.264 streams now copy
  video (`-c:v copy`) and mono/stereo AAC audio (`-c:a copy`) straight into
  HLS segments instead of decoding and re-encoding, with automatic fallback to
  hardware/software transcoding if a remux fails.
- **Direct raw MPEG-TS capture for HTTP playlists.** Playlist HTTP(S) streams
  that already deliver valid MPEG-TS (`0x47` sync across 3 packets) now write
  straight to `broadcast.ts` without spawning a redundant capture `ffmpeg`.

### Fixed

- **1080p60 progressive streams misclassified as interlaced.** `probe_stream`
  and `probe_says_interlaced` now honor `field_order=progressive` and high
  frame rates (`>=48 fps`) on non-MPEG-2 streams instead of forcing 1080-line
  progressive H.264/HEVC channels through field-rate deinterlacing (120 fps).

## 1.5.57 - 2026-12-04

### Added

- **Large guide filtering and 2D paging.** The web guide and TV API now scale to
  100,000 channels using materialized channel sort/filter columns, a 24-hour
  `channel_genres` lookup table, partial browse indexes, and keyset pagination
  (`GET /api/tv/guide`, `/api/tv/guide/meta`, `/api/tv/guide/groups`) that keeps
  at most 180 channels by 12 hours in memory on web, iOS, and Apple TV.
- **Adaptive Source, Category, and Favorites bar.** Filter the guide by source
  (`All`, `Antenna`, or a specific M3U playlist), curated genre or searchable
  IPTV group, and Favorites, with per-device filter persistence and lazy-loaded
  secondary facets.
- **Direct channel Jump.** Jump straight to any channel number (`# Jump` or `g`)
  with `GET /api/tv/guide/jump`. Jumping to a channel outside the active filter
  temporarily clears filters without losing your saved filter and shows a
  one-click restore pill.
- **Split Channels and Programs search.** `GET /api/tv/guide/search` and the web
  search view separate channel hits (`channels_fts` trigram) from upcoming
  program airings (`programs_fts` unicode61) and unscoped recordings, with a
  toggle between filtered and all-channel search.
- **Compact live TV and multiview overlay bar.** The live player guide overlay
  uses a compact filter bar with no header chrome or search clutter.

## 1.5.56 - 2026-12-04

### Added

- **Multiview on Apple TV and iPad.** Watch up to 9 live channels at once on
  Apple TV 4K (3rd generation) and newer (up to 4 on older Apple TVs and iPads),
  each on its own tuner (or sharing a tuner with an active recording or
  duplicate tile). Small tiles scale down (720p / 540p / 360p) to save server
  CPU/GPU work, recordings always take priority over live tiles with clear
  messages, and Settings adds an optional server limit (**Most live channels at
  once**).

### Fixed

- Rapid multi-stream starts on an M3U playlist no longer double-count
  connecting streams against the playlist's stream limit.

## 1.5.55 - 2026-12-04

### Added

- **Play Plex DVR recordings in CouchElephant (optional).** In Plex houses
  where Plex makes the recordings, CouchElephant lists and plays finished and
  in-progress Plex recordings through a temporary read-only copy, switches
  smoothly to Plex's saved file (mapping timestamps by sound if Plex removes
  commercials), supports ad skipping and position sync, and never writes or
  deletes files inside a Plex folder. Includes 7 settings under Settings,
  Recording, Plex recordings and clear notices.

### Fixed

- **Recording card posters.** Recording cards on Home and Library now always
  load posters through CouchElephant's same-origin art proxy so browser Content
  Security Policy never blanks external artwork.

## 1.5.54 - 2026-12-02

### Changed

- **US spelling everywhere.** The web pages, messages, README, docs, wiki and
  apps now use US spelling ("Behavior", "program", "color"). A test stops UK
  spelling from coming back. Settings links and saved settings still work.
- **No Plex words in a house without Plex.** When a recording's title cannot
  be found, a house with no Plex is no longer told that Plex could not find it.
- **Apple TV guide.** A doubled press from the remote no longer makes the
  cursor jump back and forth. Holding a direction scrolls steadily, never
  loops back, and never leaves the guide stuck, in the Guide tab and in the
  guide over live TV. Menu from any row leaves focus on the tab bar.

## 1.5.53 - 2026-12-01

The end of Mode 3: CouchElephant is a complete DVR with or without Plex.
1.5.50 to 1.5.53 together add running with no Plex, XMLTV guides, IPTV
playlists as tuners, mixed Plex houses and the CouchElephant library.
Schedules Direct is built and stays switched off until Schedules Direct
approves CouchElephant.

### Changed

- **The apps follow the server.** With no Plex, the Apple TV, iPhone and iPad
  apps show no Plex words, and "No guide" channels show in the guide and play
  live. A Plex house sees no change.
- **No stream login on a command line.** Playlist streams are read by
  CouchElephant and passed to ffmpeg, so a link's login or token never shows
  in a process list.
- **A backup without secrets has none.** With "Include the secrets" off, the
  database copy in a backup no longer holds playlist, guide or account logins.
- Source and guide settings answer only at home, like the other admin pages.
- Each playlist header value is hidden in reports on its own.
- Release notes no longer say the Mac download is unsigned when it is signed.

## 1.5.52 - 2026-11-30

### Added

- **Schedules Direct, built and switched off.** CouchElephant can read the guide from your own Schedules Direct account: sign in, pick up to 4 lineups, and the guide, show details and pictures fill in once a day. It stays off in this version until Schedules Direct approves CouchElephant. Until then, use an XMLTV guide.

### Changed

- Pictures from a guide are kept with a recording once it is made, so the recording keeps its picture after the show has aired.
- Hidden guide sources of a kind this version does not run are left out of the guide, passes and channel linking.

## 1.5.51 - 2026-11-30

### Added

- **Playlists (M3U) as tuners.** Add an IPTV playlist by link or file, with its own user agent, headers and stream limit. Its channels join the guide, can be watched live and recorded, and get numbers from the playlist (tvg-chno, channel-number, or the name when you turn that on), else from 1000 up. A number another channel already uses gets the next free one and a clash mark. A big playlist (over 500 channels) starts with every group off.
- **Playlist recordings through ffmpeg.** A stream that cannot be copied as is gets one retry with its sound re-encoded. A dead stream is retried with growing waits, so a provider is never hammered.
- **Settings, Playlists and Channels.** Add, edit, refresh, turn off and remove playlists, turn groups and channels on or off, set a channel's number, and choose which tuner kind wins when an antenna channel and a playlist channel carry the same show.
- **Mixed houses.** A Plex house can add an XMLTV guide or a playlist. Plex channels stay with Plex. Linking a Plex channel to another guide by hand moves its bookings to CouchElephant, and a notice says how many moved.
- **"No guide" channels.** A channel with no guide shows a "No guide" row, plays live, and can be recorded by time.

### Changed

- A game carried by both an antenna channel and a playlist channel is booked once.
- Playlist addresses, headers and stream links are never shown in replies, logs, notices or reports. A playlist entry can only name a web stream (http, https, rtmp, rtsp, udp), never a file on the server.
- Overtime counts only antenna tuners when it gives one back to Plex.

## 1.5.50 - 2026-11-30

### Added

- **CouchElephant runs without Plex.** A new install can pick "No Plex" on the Welcome page. It finds the tuner, takes the channels from it, and reads the guide from an XMLTV file or link you give it. Booking, passes, the guide and live TV all work with no Plex server.
- **The CouchElephant library.** With no Plex, finished recordings are filed in a library folder, with the same folders and names the move into Plex uses.
- **Keep rules.** A pass can keep all episodes, the newest N, or delete each one some days after it is watched. One-off recordings have their own rule. The default is keep everything, so nothing is deleted unless you choose a rule. Nothing played in the last 6 hours is ever deleted.
- **Guide sources and channels in Settings.** You can add, turn off, refresh and remove guide sources, and link, hide or rename channels. Removing a source deletes everything it brought in, after a red "are you sure" step that lists the counts. Recordings stay, with their titles.

### Changed

- **Retry on a pass that CouchElephant records, in a Plex house, now books with CouchElephant.** It used to try Plex first.
- **Setup locks once it is done.** The Welcome page cannot be opened again on a set-up house, even if its last tuner or guide is removed. Existing installs are marked as set up on upgrade.
- An XMLTV guide cannot be added to a Plex house yet. Mixed houses come in a later version.
- A channel the tuner made, hidden, and later mapped by Plex shows again.
- Hidden channels are left out of the apps' recording options.

## 1.5.49 - 2026-11-29

### Changed

- **Internal: the guide is read through a list of sources.** Plex is the first one. Nothing changes for a Plex house. This is the groundwork for running CouchElephant without Plex.
- **The guide refresh keeps going after an error.** A database hiccup used to be able to stop guide updates until a restart. Now the error is logged and the next refresh runs on time.

## 1.5.48 - 2026-11-28

### Changed

- **The Mac app is signed and notarized.** The dmg and the app carry Apple's Developer ID signature (Robert Brown) and a notarization ticket. macOS opens CouchElephant with no "cannot be checked for malicious software" warning, and nothing needs approving in System Settings.

## 1.5.47 - 2026-11-28

### Changed

- **The Windows installer and server are signed.** The installer, the server, the tray app, the service wrapper, and every program file they load carry a Microsoft-trusted signature (publisher Robert Brown), with a timestamp. Windows no longer shows "unknown publisher", and Smart App Control does not block the server.

## 1.5.46 - 2026-11-28

### Changed

- **Faster channel changes.** The first video is ready about 2.5 to 3 seconds after a channel is asked for, down from 5 to 7. The converter starts on the station's first full picture (it used to start wherever the tuner's stream began and wait for ffprobe), ffmpeg takes a short look at the stream instead of five seconds, and a live or recording copy opens with four one-second segments before its usual four-second ones. A station that sends a full picture only every second or two (9.1 here) takes that much longer; no player can start sooner.

### Fixed

- Live TV and recordings on some 720p channels failed on the graphics chip ("Access unit too large"): the captions of every picture the decoder could not show at the start were piled onto the first one it could. The stream is now fed from its first full picture.
- A failure of the graphics chip moves only that recording to software; it used to move every recording until a restart. A conversion that fails because ffmpeg's quick look at the stream was too short starts again once with a full look.

## 1.5.45 - 2026-11-28

### Fixed

- **5.1 sound is kept.** A broadcast in AC-3 (every ATSC 1.0 station) now keeps its own sound, 5.1 when the station sends 5.1, beside the stereo track. The Apple TV passes 5.1 to a receiver, and Safari plays it too; Chrome and Firefox play the stereo track as before. Live TV, new recordings and recordings played from Plex's file all get it. Recordings converted before this version stay stereo.

## 1.5.44 - 2026-11-28

### Fixed

- Finding HDHomeRun boxes on the network works behind a host firewall (ufw and similar), which drops the answer to a broadcast. When the broadcast finds nothing, CouchElephant also asks each address on its own network directly: at most once an hour while no box is known, and once a day after that.
- A home network on 172.16 to 172.31 is no longer taken for a Docker bridge, so Settings no longer says boxes cannot be found there.

## 1.5.43 - 2026-11-28

### Added

- **Several HDHomeRun boxes.** CouchElephant keeps every box it finds (Plex's device list, the HDHomeRun network broadcast) and every address you add, and records from any box that carries the channel. The box with the most free tuners goes first. A recording whose box stops answering moves to another box that carries the channel, in the same file, and the recording says how much is missing ("12 seconds missing at 1:04:10, the tuner stopped answering").
- Settings, Recording, and the apps' Settings list each box and what each tuner is doing: free, recording, live, or in use by another app (Plex included). Add a box by address, turn one off, or remove one you added. Inside a Docker bridge network, where the broadcast cannot reach the house, Settings says so.
- HDHomeRun emulators such as Threadfin work as a box. A box with no usable `/status.json` is counted from CouchElephant's own streams.

### Changed

- The single "Tuner address" field is replaced by the box list. An install with one box records exactly as before, with nothing to set. The old address becomes the first box.
- A recording ends one of CouchElephant's own live views only when that frees a tuner on a box that carries its channel. Overtime is cut short only when a waiting recording's channel has no free tuner.

## 1.5.42 - 2026-11-26

### Added

- The wiki at couchelephant.app/wiki. It is written in the GitHub wiki and rebuilt by the Site workflow, with search and an "Edit this page" link.
- A public demo for the App Store reviewer (docs/demo.md): the invented guide, tuner and recordings behind Caddy, signed in with an access code typed in the app, reset every night. The apps show an Access code field when a server says `code_signin`, and a bare host name typed in the apps is tried over https first.

### Changed

- The sign-in cookie is marked Secure when the request came over HTTPS (the app's own TLS listener, or a proxy listed under Trusted proxies). Plain-HTTP sign-in on a home network is unchanged.

## 1.5.41 - 2026-11-26

### Changed

- **Old recordings play on demand.** A recording that is in Plex and has no
  whole viewing copy (they are tidied away after two days) is no longer
  converted from the start. Its stream lists every 4 second segment for the
  full length at once, so a player can jump anywhere, and the server makes a
  segment when it is asked for. Each viewer gets an ffmpeg started at the
  place asked for (up to three at once for one recording, so two people at
  different places do not disturb each other), kept just ahead of the player
  by pausing it, started again at a far jump, and stopped when nobody asks
  for a minute. Same encoder as before (graphics chip, with software as the
  fallback). A far place arrives in a second or two instead of after the
  conversion. Complete copies and recordings still being made play as before.

### Fixed

- **Resume and Skip ad did nothing early in playback (Apple apps).** An old
  recording had its viewing copy rebuilt from 0:00 when you played it, so a
  far place (2:47 into a game) did not exist yet and the player dropped the
  jump: the resume went to 0:00 and Skip ad did nothing. On-demand playback
  (see Changed) fixes that at the root. As a safety net every jump (resume,
  Skip ad, the lock screen scrubber, a reload) waits until the player is ready
  and the place exists and says "Jumping to 2:47:25..." meanwhile. A resume
  now opens at its place from the first moment, and until it has landed the
  app does not report its position, so leaving during the wait no longer
  saves 0:00 as the place. Skip ad stays on offer while a jump waits.
- **A game's team intro was offered as an ad.** A sports recording's "break"
  that starts at second 0 (the pregame intro) is no longer sent to players.

## 1.5.40 - 2026-11-26

### Added

- **Guide search finds channels.** Searching the guide for "Fox", a call sign
  or "4.1" now finds what is on that channel, as well as titles, shows and
  descriptions. Matching recordings are listed under the results in a short
  Recordings section, on the web and in the Apple apps.
- **Guide tabs: All, Favorites, News, Sports.** On the web guide and in the
  iPhone, iPad and Apple TV apps. Favorites are channels you star, one list
  for the whole house: a star beside the channel on the web, and a long press
  on a channel in the apps. An empty Favorites tab says how to add one. The
  server has `GET /api/tv/search`, `GET /api/tv/favorites` with `add` and
  `remove`, and a `tab` on `/api/grid` and `/api/tv/guide`.

### Fixed

- **"The network connection was lost" on a tap.** The server closed an idle
  connection after 5 seconds, and an app that reused it at that moment lost
  the request, for example starting live TV. Idle connections now stay open
  75 seconds, and the apps try once more when a reused connection drops.
- A recording keeps its own genres, so the News tab still finds older news
  recordings after the guide has forgotten them.
- The guide grid pages channels in a stable order, refuses oversized requests,
  limits a tab's channels to the day shown, and tab links keep the channel.

## 1.5.39 - 2026-11-26

### Fixed

- **Recordings no longer lose their pictures, and no tile is ever blank.** The
  Top Shelf on Apple TV, the Home page and the Recorded lists read a
  recording's picture from the guide, and the guide forgets a program once
  it has aired, so older recordings showed empty tiles. A recording now keeps
  its own copy of its picture, description, rating and teams, filled when it
  is booked and refreshed while the guide still has the program.
- Recordings made before this are filled in once at start from whatever the
  guide still has. For the rest, CouchElephant asks Plex in the background for
  the public picture address, a couple a minute at most, and remembers a miss
  so it does not ask again every minute. An address is kept and handed out only if it is
  https on a public host name: no IP addresses, localhost or local names.
- When no public picture exists, a recording's picture is asked for at
  `/api/tv/art/{id}`, behind the same sign-in as the rest of the TV API. It
  fetches the kept public picture here (never a redirect, 5 MB cap,
  JPEG, PNG or WebP only), or fetches the Plex library's own picture
  here with the token kept on the server (one fetch per picture however many
  ask, a few at a time, a 64 MB cache), or draws a title card with the name
  on the CouchElephant background. There is no unauthenticated picture address.
- The background work for pictures and titles runs on its own thread with a
  10 second limit on every call to Plex and a time budget per pass, so a slow
  Plex cannot hold up sports overtime or resume points. The first pass after
  an upgrade looks at a few recordings at a time.
- Once a day every finished recording is checked for a title. A missing one
  is repaired from Plex, and a notice (also an alert event) appears only if
  that fails. A missing picture is never a fault: the title card stands in.
- The teams of a recording or a Plex booking, and the show name on a pass's
  history lines, are kept with them, so passes, overtime and the schedule's
  failed bookings no longer depend on the guide still listing the program.
  A pass that was deleted still lists its show and sport, from what its
  bookings kept. A channel the lineup no longer has keeps the name its recordings carry.

## 1.5.38 - 2026-11-25

### Added

- **A Plex folder CouchElephant cannot write is found before it costs a
  recording.** Plex makes a show's folder as its own user, often mode 755, and
  a recording could not be copied into it. Setup, and then once a day, checks
  every show and season folder under the library roots. A booking checks the
  folder it goes into days ahead and warns on the booking. When the recording
  starts the notice turns red and your alert destinations hear about it. Each
  notice names the folder and the command to copy, and points to Tools, New
  Permissions on Unraid. CouchElephant never changes a permission itself.
- **PUID and PGID for the Docker image.** The container runs as that user when
  they are set, so it can write what Plex makes. Without them it stays root.
  Settings, Recording says which user made your library's folders.
- **Retry now.** A recording that could not be given to Plex says which folder
  and why, in words, and has a Retry now button next to the automatic retry.
  The apps can use `POST /api/tv/recordings/{id}/retry`, which says what it
  did: started, queued behind another copy, already copying, still converting,
  or watched a moment ago.
- The notice is named by the library and the folder in it, with a quoted
  command for the machine that holds the library (Plex's own path when Plex
  says it), not the container's `/library` path. It is a new alert event,
  `folder_blocked`: alert destinations that had every other fault ticked get
  it added once; a destination with a narrower list needs it ticked under
  Settings, Notifications to hear about this.

### Notes

- Over NFS, root is read as the user the NAS really squashes it to: one test
  file says who it is made as, and that is remembered across restarts. A folder
  that took a real write is not flagged again the same day, so the notice does
  not flip between passes.
- The library scan only reads owner and mode, and runs on its own thread with
  a time budget. The real write test is only for the folder a recording goes
  into.

## 1.5.37 - 2026-11-23

### Changed

- **The Apple apps learn whether a notification test worked.** The test answer
  now says passed or not, so the apps can offer "Report this problem" when a
  test message fails.

## 1.5.36 - 2026-11-23

### Fixed

- **A booking Plex lost no longer makes a pass book and cancel in a loop.** When
  the first channel of a game had started but Plex had dropped its recording,
  the pass booked the other channel, the next cleanup kept the dead booking and
  canceled the good one, and the pass booked it again, on every run. A started
  booking now counts only while Plex still holds it.
- **The Upcoming list on a pass matches what the pass does.** While one channel
  of a game was recording, Upcoming still showed the other channel as "will
  schedule". It now uses the same choosing as the pass run, including a game
  that is already under way.

## 1.5.35 - 2026-11-23

### Added

- **Channels per game on a sports pass.** A game is often on two channels, such
  as Chiefs at Bills on NBC in English and on Telemundo in Spanish. A team pass
  and a smart pass now have a choice, **Channels per game**:
  - **One airing per game** (the default, and what every existing pass keeps).
  - **All airings in my preferred language.** Every channel carrying the game
    in your language. If no channel has it in your language, the pass books one
    airing as before, so the game is never lost.
  - **All airings, any language.** Every channel carrying the game.
  Each channel gets its own booking, and a game booked on NBC no longer stops
  the Telemundo one when you asked for both. Only channels airing the game
  together are counted, not a replay the next day. Turn it back to one airing
  per game and the next run cancels the extras. A pass that books more than one
  channel is always kept by CouchElephant, because Plex cannot say it.
  When one network shows a game hours later than another (live on Telemundo,
  repeated on NBC under its own listing), "one airing per game" and "preferred
  language" count them as one game, but only when the later one is not a
  premiere and both channels' languages are known, so a doubleheader keeps
  both games.
  Once a game has started, a pass run no longer books the same game on another
  channel: what is already recording counts, and a started airing is never the
  one chosen.
- **The cost is shown before you save.** Picking either of the last two options
  says how many recordings the pass would make over the next 30 days compared
  with one per game, and how many would run at once. If that is more than your
  tuners, it says so.
- **Preferred language.** Setup asks for it, starting from your browser's
  language (English, Español, Français, Português, Deutsch or Italiano), and
  Settings, Guide changes it. An install that never answered stays on English.
- **Channel languages.** Plex's guide does not say what language a channel is
  in, so CouchElephant reads it from the show descriptions after each sync. Settings, Channels, Languages shows what it found for each channel and
  lets you choose the language yourself. Yours always wins, and it is kept in an
  export.

### Fixed

- **Problem reports remove secrets before cutting long lines.** A very long log
  line was cut first and cleaned after, so part of a token at the cut could
  stay in a report. Lines are now cleaned first, and a word cut at the limit is
  dropped. Matching of known names no longer depends on how letters outside
  English change case.

## 1.5.34 - 2026-11-23

### Fixed

- **A pass books one airing per game, across channels.** When two networks
  listed one game under two programs (Chiefs at Bills on NBC and again on
  Telemundo, five minutes apart), a pass booked both and used a second tuner.
  A game is now the same two teams with kickoffs within 90 minutes, whatever
  the title or channel, and the pass books one airing of it, chosen the usual
  way (the live broadcast, else the earliest). A game booked on one channel
  counts as booked on all of them.
- **Existing double bookings are cleaned up.** Every pass run now looks for
  upcoming bookings a pass made itself where one pass holds the same game
  twice, keeps the one the pass would have chosen and cancels the rest, in
  Plex too. The pass log says "another channel already records this game".
  Bookings you made by hand are never touched.

## 1.5.33 - 2026-11-23

### Added

- **Report this problem.** An error in the web app now offers a button that
  sends a report to the developer, and the About page has **Report an
  issue** for anything else. You can add a message and an email address.
  The first time, it shows what a report holds and asks before sending.
- **Reports are sealed.** A report is locked to the developer's key on the
  server before it leaves, so only the developer can read it. Passwords,
  tokens and keys are removed first, and the addresses on your network are
  masked. A report that cannot be sent right away is kept, still sealed,
  and sent later. At most 10 a day leave one install.

## 1.5.32 - 2026-11-21

### Fixed

- **A recording Plex attached to an existing episode no longer loops in
  "moving".** Plex adds our file as another Part of an episode it already has,
  and that episode is old, so it was never among the newest items the handover
  looked at. The handover now also looks through the show's own episodes (and
  the movie's own entry) by exact title.
- **The episode number follows Plex.** The guide can number an episode one off
  Plex's. Before copying, the handover asks Plex for the episode with the same
  title and uses Plex's season and episode in the file name, and the season
  folder the show already has ("Season 1", not a new "Season 01"). A file
  already put under the wrong number is moved to the right place (our own file
  only) and scanned again.

## 1.5.31 - 2026-11-21

### Added

- **Deleting a pass asks about its recordings.** "Delete the Murder, She Wrote
  season pass?" offers "Also cancel the 36 upcoming recordings" (the first
  choice), "Keep them" or "Never mind", on the web, iPhone, iPad and Apple TV. With
  none ahead there is no question. Only recordings that have not started are
  canceled, with the recorder that holds them. A Plex booking with no stored
  key is left alone and the message says to remove it in Plex.
- **A pass deleted earlier can be managed.** Recordings left booked by a pass
  that is gone show in the Season pass or Sports pass tab as one row,
  "Title (pass deleted)", with how many are set. "Cancel all" cancels them.
  "Follow again" makes the series pass again with default settings and gives
  it those recordings. A lost team pass can only be canceled.
- API: `cancel_upcoming` on both delete routes, `upcoming` on every pass, and
  `/api/tv/passes/lost` with its cancel and follow actions.

## 1.5.30 - 2026-11-20

### Added

- **HTTPS on the same port.** With Use away from home on, the one port
  speaks HTTPS as well as HTTP. Nothing else needs forwarding. The server makes
  its own certificate. Browsers warn about it; the apps check its key.
- **A real certificate for a domain.** Under Settings, Accounts, Sign-in, enter
  a domain and CouchElephant gets a free Let's Encrypt certificate with
  TLS-ALPN-01 on port 443, then renews it. A failed try is retried every 15
  minutes. Over HTTPS to that domain a device can pair from outside.
- **The apps pin the server's key.** The phone and TV apps learn the key at
  home (Bonjour record and QR code) and trust only it, or a certificate the
  system trusts, away from home. Video plays through a small proxy inside the
  app that listens on `127.0.0.1` only. A link never replaces a stored pin. If
  the key changes, the app asks you to pair again at home.
- The apps send their key only to the stored address, and play video only
  from it. A video link from behind a TLS proxy is moved onto that address.
- The QR code is an `https://` address and carries `&fp=` while away is on.
- docs/AUTH.md has an "Away from home" section, and docs/INSTALL.md says what
  to forward on the router.

### Security

- **Trusted proxies.** A field under the Use away from home switch (Settings,
  Accounts, Sign-in) takes the address of a reverse proxy or tunnel in front of
  the server (a block no wider than /8, or /32 for IPv6). A request that carries
  `X-Forwarded-For` or `Forwarded` from any other address is never treated as
  home, and the self-check says so.
- Admin APIs (`/api/import`, `/api/export`, `/api/backups`, `/api/backingstore`,
  `/api/update/apply`, `/api/tv/devices`, `/api/connect.svg`) answer 404 from
  outside, and `/api/tv/settings` from outside is for a paired device only.
- A request with no Host header from outside is refused while away is on.
- Headers must be complete within 10 seconds, and open connections are capped
  below the descriptor limit.
- The sign-in limiter has a hard ceiling that also drops the oldest locked keys.
- The first request over HTTPS is told apart from HTTP by its first byte
  alone. A client that says nothing is dropped after five seconds.
- The challenge certificate is served only to a client that offers
  `acme-tls/1`.

### Changed

- The self-check's Encryption line now says whether the connection uses this
  server's own certificate or a real one.

## 1.5.29 - 2026-11-20

### Security

- **Fixed a sign-in bypass.** A request with a crafted Host header could
  reach pages that need sign-in, Settings included, without signing in. It
  affects every earlier version with Local accounts that is reachable from
  outside your home network. Update now. A Host header with a slash, a
  question mark, a hash, an at sign or a space is now refused.
- **Fixed a cross-site form.** A form posted from a sandboxed frame on another
  site (Origin `null`) was taken as coming from CouchElephant itself.
- Sign-in attempts are limited: five wrong passwords in ten minutes, from one
  address or at one account, locks for a minute, doubling up to an hour. Tries
  from your home network never lock an account.
- Every page carries security headers (no framing by other sites, no
  sniffing, a content security policy) and no `Server` header.

### Added

- **Use away from home**, under Settings, Accounts, Sign-in. It lets only
  sign-in, paired apps and video links in from outside your home network, and
  keeps Settings, setup and pairing home only. It will not turn on while any
  way in has no password, and it offers to make the first account. HTTPS on
  the same port comes in the next release; until then the self-check says the
  connection is not encrypted.

## 1.5.28 - 2026-11-20

### Fixed

- A container on host networking whose home network uses 172.16 to 172.31
  addresses did not announce itself, and its QR code found no address.
  CouchElephant now tells Docker's own networks apart by their interfaces,
  not by the address range.

## 1.5.27 - 2026-11-20

### Added

- **The apps find the server.** CouchElephant announces itself on the home
  network, and the iPhone, iPad and Apple TV apps list every CouchElephant
  they find by name; one tap or press connects. Typing the address is still
  there, below the list. If nothing shows after a few seconds, the typed
  address leads, with the last address that worked.
- If the server's address changes, a paired app finds it again by itself and
  keeps its pairing.
- **A QR code to connect a phone**, under Settings, Recording, Televisions and
  on the welcome page once Plex is set. Scan it with the iPhone or iPad camera.
- A switch under Settings, Recording, Televisions turns the announcement off.
- `COUCHELEPHANT_ADDRESS` names the home network address for the QR code, for
  a container on Docker's bridge network.

### Changed

- The relay alert destination is now a general JSON webhook that you can point
  at your own script, relay, Home Assistant or n8n. Existing relay destinations
  move over by themselves.

### Notes

- On Docker's default bridge network the server cannot announce itself, and
  says so once in its log. Use host networking, or type the address in the
  app. On Unraid, set Network Type to Host.

## 1.5.26 - 2026-11-19

### Added

- **Sign in with Plex.** The welcome page and Settings, Plex have one button.
  It shows a four-character code to type at plex.tv/link, lists the Plex
  servers your account owns by name, and saves the first address of the chosen
  server that answers and has a DVR. For a local server it tries the plain
  address (`http://host:port`) after Plex's `plex.direct` name, because many
  home routers will not resolve that name. A relay address is never saved: if
  only the relay answers, it says so. If none answers it lists every address
  it tried. Servers shared with you by a friend are not listed. Typing the
  address and token yourself is still there: a link, "Enter it yourself", on
  the welcome page, and the form itself in Settings, Plex.
- The welcome page's save is locked once CouchElephant is set up, so nobody
  on the network can repoint Plex. Change it under Settings.
- **Recording folders suggested from Plex.** Settings, Recording fills in the
  TV and Movies folders from your Plex libraries and says whether CouchElephant
  can write to each. Nothing is saved until you press "Use these folders".

### Fixed

- On the macOS and Linux installs, a full folder path for TV or Movies
  recordings lost its leading slash when saved, so recordings were not moved
  into Plex. A normal Windows `C:\` path was not affected.

## 1.5.25 - 2026-11-19

### Added

- **One download per system.** Windows (10 and 11), macOS (13 and later,
  Apple silicon and Intel) and Linux (Debian, Ubuntu, Fedora, RHEL and
  Rocky, amd64 and arm64) each have an installer that sets up CouchElephant
  with everything it needs, including ffmpeg and comskip. It listens on port
  8710 and moves up to the next free port, up to 8759, if that one is taken.
  Docker and Unraid installs are unchanged.
- **couchelephant.app** is the download page. On Linux, one command
  installs it: `curl -fsSL https://couchelephant.app/install.sh | sudo sh`.
- **Updates.** CouchElephant checks once a day for a newer release and shows
  a banner. On Windows the icon next to the clock offers Update, on macOS
  the menu bar icon does, each checking the download against its checksum
  first. On Linux the banner shows the one command to run.
- **Pause recordings** is now a switch in Settings, in the CouchElephant DVR
  section, as well as in the Windows icon. It matters when sign-in is on,
  because the icon cannot sign in.

### Changed

- On Linux the data folder is private to the CouchElephant service, the
  service cannot gain new privileges or change system folders, and it joins
  the video and render groups when they exist.
- The macOS app makes its recordings folder itself, remembers the port it
  used last time, and an update replaces the copy that is running. Both
  builds of macOS programs are made for macOS 13, and the build refuses a
  program that needs a newer one or loads a library from Homebrew. The macOS
  app has no PostgreSQL store, because its driver needs macOS 14; SQLite and
  MySQL work as before.
- The Windows uninstaller asks whether to remove your recordings list and
  settings (default No). A silent uninstall still keeps them unless told not
  to.

### Fixed

- The Windows icon next to the clock could fail to start, because it loaded
  the whole web app, which its build does not carry. It now loads only what
  it needs, and the install test checks it is still running after ten
  seconds, on a fresh install and an upgrade.
- A Windows update is checked again right before it runs, in case the
  downloaded file was swapped in between.
- The Docker health check follows `COUCHELEPHANT_PORT`.
- Time zone data is bundled, so times draw correctly in the Windows build.
- A release tag that does not match the version is refused.
- On Linux, recordings handed over to Plex stay readable by a Plex server on
  the same computer, even though the service keeps its own data private.
- Windows setup stops with a message when ports 8710 to 8759 are all in use,
  instead of picking a port outside that range.

## 1.5.24 - 2026-11-19

### Changed

- **The logo and tagline are at the top of every tab** on the Apple TV,
  iPhone and iPad, above the tab's content, and the server version is no
  longer shown on Home. Settings has an About section at the bottom with
  the app version and the server version. On the Guide tab the logo stays
  above the grid, because the grid scrolls both ways with its times held
  still.

### Fixed

- **Watching a channel that is being recorded plays it.** Choosing the
  channel in the Guide on the Apple TV, iPhone or iPad showed the player
  with a spinner that never ended. A recording is ready at once, so it was
  put on screen while the channel's own sheet was still closing, and the
  player was shut down as that happened. Live TV was never affected,
  because tuning takes a few seconds.
- **Play/Pause on the Apple TV remote pauses live TV on a real remote.** A
  real Siri Remote sends the button to the app as a playback command, not as
  a press on the screen, so the 1.5.23 fix only worked in the simulator.
  The app now answers the command too, and still never toggles twice.

## 1.5.23 - 2026-11-18

### Changed

- **The guide keeps its channels and times in view.** On the Apple TV,
  iPhone and iPad, the channel column stays at the left and the row of
  times stays at the top while the guide scrolls either way, in the Guide
  tab and over live TV. The web guide already did this.
- **The guide over live TV is about half see-through**, in the apps and on
  the web, so the program stays easy to follow while you browse.
- **One layout for every season pass prompt.** Recorded by comes first.
  Plex settings, Filter networks and Filter channels follow, each closed
  until opened. This is the same on the web, the Apple TV, the iPhone and
  the iPad.
- **A new season or sports pass from the + button asks how first.** In the
  apps, picking a series, a movie or a team opens those options before the
  pass is made, as Record every episode does.
- **The program with focus in the Apple TV guide is easy to read.** Its
  box stays dark with an amber edge, so white channel logos no longer
  disappear into it.

### Fixed

- **Play/Pause on the Apple TV remote pauses live TV.** The system player
  ignored it on a live channel. The app now pauses and resumes itself when
  the player does not.
- **The Apple TV Top Shelf shows your recordings.** The rows over the home
  screen (Recording now, Recent recordings) never appeared: the extension
  was built as an old kind of tvOS extension that stopped as it started.
  It also no longer needs a sign-in key on a server with sign-in off.
- **A program the remote moves to is never left under the channel
  column** in the Apple TV guide.


## 1.5.22 - 2026-11-18

### Changed

- **Record every episode asks how first, in the apps as on the web.** On the
  Apple TV, iPhone and iPad, Record every episode and Record every <team>
  game no longer make the pass at once with no say. They open the same
  options the web shows before its Schedule button: who records it,
  networks and channels to limit it to, and Plex's own settings for the
  rule (resolution, replacing lower resolution, partial airings, minutes
  before and after, and whatever else Plex offers), read from Plex. Record
  all makes the pass through the web's own code, and the answer shows on
  the same screen with Done to close it.

## 1.5.21 - 2026-11-18

### Fixed

- **The player's buttons no longer cover the volume.** On the iPhone turned
  sideways, the i, Guide and Live buttons sat over the player's volume
  slider. They now sit under the player's top row, upright and turned, on
  the iPhone and iPad. A clicking test checks that none of our buttons
  touches one of the player's own.

## 1.5.20 - 2026-11-17

### Added

- **Background play on the iPhone and iPad.** Leaving the app while
  something plays no longer stops it. Swipe Home or change app and the video
  floats in Picture in Picture; lock the screen and the sound goes on, with
  the title, the program, its picture and play, pause and skip buttons on
  the lock screen and in Control Center. Live TV keeps its tuner while it
  plays this way. A live channel you paused is still held for the pause limit,
  as before. Settings has a new Background play switch, on by default, for
  this device only. Off, leaving the app stops things as it always did, and
  live TV gives its tuner back at once. The Apple TV is unchanged.
- **AirPlay to a TV.** The video, not just the sound, can be sent to an Apple
  TV or an AirPlay TV from the player's AirPlay button, for recordings and for
  live TV. It plays on when the phone is locked or the app is put away. With
  sign-in on, the playlist address a paired device is given now carries its
  own pass, because a TV that fetches the stream itself cannot send the
  device's key. The pass is good for 24 hours for one recording and stops
  working when the device is removed.
- **Swipe down opens the guide** over live TV on the iPhone and iPad, as
  swipe up and the Guide button already did.
- **The logo has its tagline.** The apps draw the elephant with the name and
  "A CouchElephant never forgets." under it, the way the web header does, on
  the iPhone, iPad and Apple TV.
- **Agenda and Calendar in the apps.** Recordings, Scheduled has the web
  page's two views and its switch on the Apple TV, iPhone and iPad. The
  Agenda lists every booking, soonest first, a page at a time, with failed
  bookings shown in place. The Calendar is a month with a day's recordings in
  its cells and its list under the grid (on the iPhone the cells show a
  count and dots), previous and next month, Today, and what is still awaited
  with no day under the month. Press a recording to open its details.

## 1.5.19 - 2026-11-17

### Added

- **The guide over live TV.** While a channel plays (live TV, or a channel
  being recorded), the guide opens over the lower part of the picture and the
  channel plays on above and behind it.
  On the Apple TV press down (up, or a touch, still brings up the player's
  bar, which also has a Guide button). On the iPhone and iPad swipe up or
  press Guide; in the web app press the down arrow or Guide. It is the same
  guide as the Guide tab: a channel, or what is on it now, changes to that
  channel (live TV gives its tuner back first; a recording carries on);
  anything later opens its details, where it can be recorded, and on the
  iPhone and iPad a long press records it too. Menu, Close, Escape or the up
  arrow close it and the channel plays on.
- **The now line in the apps.** The orange line the web guide draws at the
  current time, with its dot at the top, is in the Apple TV, iPhone and iPad
  guides too, and moves on while the guide is open.
- **Clicking tests for the Apple apps.** Two XCUITest suites press real
  buttons in the simulator, against a test server with an invented guide and
  a fake tuner (`scripts/apple_test_server.sh`): the guide and its now line,
  the iPad turned, the guide over live TV changing channel and recording,
  live TV left with the Home button and opened again, a paused channel kept
  while away, Skip ad, a setting saved, and a new season pass; on the Apple
  TV, the same with the remote.

### Fixed

- The web player changing channel left the old channel's tuner held for a
  minute.
- Found by the new clicking tests: changing channel while the player was open
  kept the old player on screen, black, on the Apple TV, iPhone and iPad.

## 1.5.18 - 2026-11-17

### Changed

- **The iPad.** The iPhone app has always installed on an iPad; it now lays
  itself out for one. The guide has a wider channel column, taller rows and
  bigger text on a full iPad screen, and keeps the phone's sizes in a narrow
  Split View or Stage Manager window. Settings keeps to a readable width on a
  wide screen. The pairing screen says "Let this iPad in" on an iPad. Checked
  on the 13-inch iPad Pro and the iPad mini in portrait and landscape, at half
  and one-third Split View widths, and on the iPhone 17e and an iPhone Pro Max
  on its side.

## 1.5.17 - 2026-11-17

### Fixed

- Live TV left while it played (the app put away, closed, or a browser tab
  lost) held its tuner for the whole pause limit, 30 minutes by default. Only
  a pause the person made holds it now; otherwise the tuner goes back within a
  minute, and the Apple TV and iPhone apps give it back at once as they are
  put away. Coming back to the app tunes the channel again.

## 1.5.16 - 2026-11-17

### Fixed

- A program with no ads counted as a failed ad scan and was scanned three
  more times. comskip exits with 1 when it finds no ads; that is now an answer.
- A live ad scan started again (after a tuner dropped, or a restart) hid the
  breaks it had already shown until it caught up. They now stay. It also
  waits three minutes, not 40 seconds, for a tuner that drops.
- Sending a resume point to Plex ran inside the recorder's loop, so a Plex
  slow to answer could delay the start or end of a recording. It now runs
  apart, with sports overtime.
- A resume point Plex refused at the move was never sent again.
- Overtime: one league's scoreboard not answering no longer reads as "no
  game"; an unexpected answer no longer stops overtime for every recording
  that minute; and a recording that is starting is no longer taken for one
  waiting for a tuner.
- The players kept asking for ad breaks twice after a quick close and reopen,
  and stopped asking before a finished recording's breaks were final.

## 1.5.15 - 2026-11-17

### Added

- **Games that run long keep recording.** For a game CouchElephant DVR
  records, a live scoreboard (ESPN's) says whether it is still being played.
  While it is, the recording keeps going, ten minutes at a time; once it is
  final, it stops five minutes later. Never shorter than the padding, and
  never more than 180 minutes past the scheduled end (a setting, 0 to 360).
  A game the scoreboard does not list keeps its padding. Another recording
  that needs the tuner wins. The player's header keeps naming the game while
  it runs over. On by default; **Games that run long** in Settings, Recording,
  on the web page and in both apps. Covers the NFL, NBA, WNBA, MLB, NHL,
  college football and basketball, and the main soccer leagues.

## 1.5.14 - 2026-11-17

### Added

- **Skip ads** in CouchElephant's own players: the web page, the Apple TV and
  the iPhone. comskip, now in the image, finds the ad breaks, and a Skip ad
  button shows during each one. Nothing is skipped unless you press it. Two
  settings, both on: **Skip ads in finished recordings**, worked out from the
  whole recording once it ends, and **Skip ads while still recording**, which
  also covers paused live TV. While still recording, a break shows a minute or
  so after it ends and can be shorter than the real one. The copy Plex gets is
  never changed.

### Fixed

- A recording watched in CouchElephant after it moved into Plex now moves the
  resume point in Plex too, a minute after the player stops. Plex kept the
  point from the day of the move.

### Changed

- TV and movies are called TV and Movies everywhere, as in Plex: no more
  "Shows" and "Films" in Settings, the guide filters, the new pass search and
  the server's messages.

## 1.5.13 - 2026-11-16

### Added

- **Settings in the Apple TV and iPhone apps.** A new Settings tab changes
  what the web page changes: the Plex address and its test, the timezone,
  how often to sync, Sync now, channel logos, preview mode, the CouchElephant
  DVR (who records, tuner, padding, pause limit, encoder), where a finished
  recording goes in Plex, the TheSportsDB key, and notifications on, off and
  test. Each change saves at once. Left to the web page on purpose: sign-in,
  people, televisions, backups, logo uploads, and typing secret keys (the apps
  show whether each is set). With sign-in on, a television needs **Allow
  settings** in Settings, Televisions, the same way it needs Allow delete.
- **New season pass and new sports pass** buttons on the Recordings tab of
  both apps. Search a show, a film or a team and follow it. A show the guide
  has not reached yet is found through TVmaze and TMDB and records once it
  appears.

### Changed

- The web forms and the apps save settings through one set of checks, so
  neither can store a value the other refuses. The sync interval is now kept
  between 5 and 1440 minutes.

## 1.5.12 - 2026-11-16

### Added

- **Captions.** The broadcast's own closed captions come through to every
  player. A captions button turns them on and off, in the web player, on the
  Apple TV (in the player's bar) and on the iPhone. Each device keeps the last
  choice for the next video. The playlist a player opens is now a master
  playlist that names the captions (CC1), which is what Apple's player needs
  before it offers them.
- **What is on, in the player.** The Apple TV player shows the channel's logo,
  its number and the program on screen whenever its bar is up. An **Info**
  button opens the guide's description. A live channel follows the guide into
  the next program while it plays. The web and iPhone players have the same
  "i". A recording keeps its description from the moment it was booked, since
  the guide forgets a program once it has aired.

- **Apple TV Top Shelf.** With CouchElephant in the top row of the Apple TV
  home screen, the area above it shows **Recording now** and **Recent
  recordings**, with artwork and how far each was watched. A click opens the
  app and asks where to start; the Play button plays at once. The app and its
  Top Shelf extension share the server address and key through a keychain
  group. A live channel's card shows the picture of what is on it now.

- **Live TV pause limit** (Settings, Recording, default 30 minutes). A paused
  live channel is held that long, even when the Apple TV puts the app to
  sleep, and a pause that reaches the limit plays on from where it stopped. A
  player that closes gives its tuner back at once. A recording that needs the
  tuner still takes it.

### Changed

- The Apple TV and iPhone players have one captions button, the player's own
  subtitle menu. Its choice is still kept for the next video.
- `deploy.sh` refuses while anything records or plays
  (`COUCHELEPHANT_DEPLOY_ANYWAY=1` to override): recreating the container ends
  them.

### Fixed

- **Formats beyond this market.** Every path keeps the broadcast's own
  timing (a constant rate filled gaps with copies that repeated captions), a
  subchannel with no sound converts, a 1080/576/480-line channel is always
  treated as interlaced (one opening on film came out combed), and the
  captions entry carries no language. `docs/BROADCAST-FORMATS.md` lists what
  can arrive in ATSC and DVB markets, how each is handled, and the 28 format
  checks behind it (`scripts/format_matrix.py`, `scripts/channel_sweep.py`).
- **Captions on 720p channels were nonsense, and the picture ran at 120 a
  second.** The hardware deinterlacer made two pictures from every
  progressive one, captions included. Progressive channels are no longer
  deinterlaced.
- **Apple TV: the tab bar could not be reached again from Home.** With
  nothing in "Live now", scrolling down left nothing above "Recent
  recordings" to move up to. An empty shelf's sentence can now hold focus.
- **Apple TV: pressing up from a card that was not the first in its row did
  nothing.** Each Home shelf is now its own focus section, so up from any card
  moves to the shelf above.
- **Apple TV: the Guide tab jumped back to Home the first time.** Nothing could
  hold focus while the guide loaded, so the television moved focus back to
  the first tab. The guide now starts loading when the app opens, and every
  loading screen holds focus with a spinner and a sentence.
- **The iPhone guide showed no channel logos.** A picture with an empty
  placeholder made no view at all, so it never loaded. The Apple TV channel
  page had the same fault.
- **The iPhone player's buttons stayed on screen the whole time.** They now
  come and go with the player's own controls, and stay while paused. The extra
  close button is gone, since the player's controls have one.
- **Captions came out with every letter twice on hardware encoding.** Field
  rate makes two pictures from every interlaced one and both carried the same
  captions. The second of each pair now has them removed. Recordings made
  before this keep the doubled captions.

### Changed

- The web app ships the full hls.js build instead of the light one, which has
  no caption support.

## 1.5.11 - 2026-11-16

### Changed

- **The web app has the same three tabs as the apps: Home, Guide and
  Recordings.** The Live TV tab is gone. What it showed is **Home**, which is
  now the first tab and where the bare address opens. An install without
  CouchElephant DVR has nothing for Home to show, so it keeps two tabs and
  opens on the guide, as before.
- **"Schedule" is now "Recordings"**, and its lists carry the names the apps
  use: **Scheduled**, **Sports pass**, **Season pass**, and **Recorded**.
  Recorded is everything CouchElephant DVR has, by program from A to Z, with
  All, Sports, TV and Movies, and it plays there.
- The guide has its own address, `/guide`. Old links still work: `/recordings`
  never moved, `/live` goes to Home, and a guide link with a search or a day
  in it still opens the guide.
- A pass row says who records it.

### Added

- **Watch live from the guide.** Where CouchElephant DVR is on, a channel in
  the guide's left column is a button that tunes it.
- **Delete on the web.** A recording in the Recorded list can be deleted by an
  administrator, from Plex too, after a prompt.

### Fixed

- **A Plex rule for a team is listed as sport.** "All Kansas City Chiefs
  Events" follows "NFL Football", and neither is a game's title, so it was
  classed as a series. It is now classed by what it follows.

## 1.5.10 - 2026-11-15

### Changed

- **"Own recorder" is now "CouchElephant DVR".** The settings tab, its heading
  and the messages that send you there use the new name. It sits next to
  "Plex DVR", so the name itself says there are two recorders and which one
  this is. Nothing else about it changed.

## 1.5.9 - 2026-11-15

### Fixed

- **Changing who records a pass now moves the recordings it already booked.**
  Switching a pass from Plex to CouchElephant changed only what it booked
  next. The games already on the schedule stayed with Plex and still said
  "Recorded by Plex", which is not what changing the pass means.

  Seen on 2026-11-15: a team pass switched to CouchElephant from the Apple TV
  kept its three booked games in Plex.

  Each future booking is now canceled with the old recorder and made again
  with the new one, by the pass's own rules. A recording that has started
  stays where it is. The reply says how many moved.

## 1.5.8 - 2026-11-15

### Added

- **An iPhone app**, next to the Apple TV app in `clients/apple`. The same
  three tabs: Home, Guide and Recordings. It plays a recording from its start
  while it is still recording, tunes live channels, records from the guide,
  and edits passes. A long press opens the same menus as on the television.

  It is laid out from the space it is given and has no fixed sizes, so it
  fits a small phone, a large one, a phone on its side and a folding phone
  open or shut. Lists go to two columns where there is room. Everything stays
  inside the safe area, clear of the notch, the island and the home indicator.

### Changed

- The Apple TV app moved from `clients/appletv` to `clients/apple`, and the
  two apps share one Xcode project and the code that talks to the server.
- A phone shows in Settings, Recording, Televisions as "iPhone", with its own
  Allow delete setting.

## 1.5.7 - 2026-11-15

### Changed

- **CouchElephant is the default recorder wherever its recorder is on.** A new
  recording or pass is made by CouchElephant on an install with a
  `/recordings` folder, and by Plex on one without. Settings, Recording, Own
  recorder still lets you pick Plex, and that choice is kept. An install that
  1.5.5 seeded with Plex moves to the new default once. Nothing already booked
  changes, and each recording and pass can still choose the other.

### Added

- **The Apple TV app lists your passes.** "Set to record" on the Recordings tab
  has three lists: Scheduled, Sports pass and Season pass. Plex's own rules are
  listed with them, marked as Plex rules.
- **A pass can be edited from the television.** Who records it, padding before
  and after, the networks it may record from, and pause. Each setting is one
  button that steps to the next value, and nothing is sent until Save. A pass
  can be removed, which leaves what it already booked.
- **One scheduled recording can be handed to the other recorder**, from its
  long-press menu: "Record with CouchElephant instead" or "Record with Plex
  instead". One a pass booked follows its pass.

## 1.5.6 - 2026-11-15

### Added

- **The Apple TV app has three tabs: Home, Guide and Recordings.**
  - **Guide** is a grid of every channel for the next day. The channel is the
    first thing in each row, to the left of what is on now. Press a program
    for its details, and a channel to watch it.
  - **Recordings** lists what is set to record, each with what booked it (one
    recording, or the pass by name) and who records it. Below that is
    everything recorded, by program from A to Z, with All, Sports, TV and
    Movies to narrow it.
  - **A long press opens a menu for the thing under it, everywhere.** A
    program: watch live, record, cancel, details. A channel: watch live,
    details. A recording: start from the beginning, resume, join live, delete.
- **Recording from the television.** One broadcast, every episode of a series,
  or every game a team plays. It is always recorded by CouchElephant, because
  that is the only kind of recording the television can play.
- **Each television has its own settings**, under Settings, Recording,
  Televisions. The first is **Allow delete**, off until you turn it on. A
  television with it can delete a recording for good. One that has moved to
  Plex is deleted from Plex too, file and library entry, after a prompt. If
  Plex cannot be reached nothing is deleted.

### Changed

- Every television now gets a key of its own, with sign-in on or off, because
  its settings hang off it. With sign-in off the key is handed over without a
  code. A television set up before this asks once and carries on.
- A series is listed by its own name with the episode under it. Sport still
  leads with the game.

## 1.5.5 - 2026-11-15

### Added

- **CouchElephant can make a recording itself, so you can watch it from the
  start while it is still recording.** Plex cannot do that: come home an hour
  into a game it is recording and it offers the live channel and nothing else.
  The fault is in the Plex server, so no Plex client fixes it.

  It is optional and off by default. Mount a `/recordings` folder to turn it
  on. Until you do, nothing changes and nothing new appears.

  Every recording and every pass then carries one choice, **Recorded by**:
  Plex, as before, or CouchElephant. A setting picks what a new one starts
  with. A recording CouchElephant makes is given to Plex when it has ended and
  nobody is watching it, as the untouched broadcast under the name Plex would
  have used, with your place in it as Plex's resume point. It stays playable
  in CouchElephant before, during and after the move. See
  [Who makes the recording](docs/RECORDING.md#who-makes-the-recording).

- **A Live TV tab.** What is being recorded right now by either recorder, what
  CouchElephant has recorded, and what is on each channel. It plays in the
  browser. A recording Plex is making is listed as "Cannot play while Plex is
  recording".

- **An Apple TV app**, in `clients/apple` (then `clients/appletv`), built from source. The same three
  lists, "Start from beginning" and "Join live" on a recording in progress,
  and live channels. With sign-in on it pairs by a six-letter code typed under
  Settings, Recording, Televisions.

- **The schedule lists what CouchElephant records itself**, next to what Plex
  will record, and the guide marks those broadcasts as set to record.

### Changed

- The image now carries ffmpeg, which makes the copy of a recording a
  television can play. An install that never turns the recorder on never runs
  it. The image is larger for it.
- The guide sync keeps the season and episode number Plex sends. They name the
  file a recording is given to Plex under.

## 1.5.4 - 2026-10-05

### Fixed

- **A bye week no longer warns that a team pass has stopped working.** The
  "A team you follow has no games in the guide" notice fired whenever nothing
  in the guide matched the team. That is true every week the team does not
  play inside the guide's reach, so it fired in season about a pass that was
  fine.

  Seen on 2026-10-05: the Chiefs played Oct 4, had a bye Oct 11, and the guide
  ended the night before their Oct 18 game.

  A team pass that knows its season now stays quiet while its next game is
  past the end of the guide. A pass with no season known warns as before, and
  so does one whose season puts a game inside the guide that nothing matches.

## 1.5.3 - 2026-09-27

### Fixed

- **A game the guide lists as a bare "NFL Football" is now recorded.** A team
  pass matched games only by the teams a program carries. Gracenote lists a
  regional game with no teams until the broadcaster assigns it, so nothing
  matched and nothing was booked. A game that stayed generic until kickoff
  would never have recorded.

  Seen on 2026-09-27: both CBS slots for Sunday Oct 4 were still generic a
  week out, one of them the Chiefs at the Raiders at 3:25 PM. The Dolphins
  game the week before had carried its teams eleven days out.

  The league's schedule already gives the kickoff. A generic slot of the same
  league within 15 minutes of it is now booked as a stand-in. Only a kickoff
  with a time qualifies, the pass's source limit applies, a network the
  schedule names must match, and two generic slots at one kickoff book
  neither, because nothing says which is the game.

- **Once the guide names the game, the booking moves onto the named
  listing.** Plex then shows the real title, teams and summary. If the game is
  named in the same slot while Plex is recording it and kickoff is too close
  to book again, Plex's recording is kept and only CouchElephant's record
  moves.

### Changed

- **The schedule shows the matchup on a stand-in, with the guide's name under
  it.** An info icon explains why Plex lists it as "NFL Football". Hover
  shows the note, and a tap shows it on a phone. A booked game no longer also
  sits under "Waiting for the Plex guide data".
- **The schedule shows the guide's current name for anything CouchElephant
  booked,** rather than the name Plex stored when the booking was made.

## 1.5.2 - 2026-09-16

### Fixed

- **A game on its way into the guide no longer warns that it is missing.**
  Plex publishes a game before it tags it with its teams, and a team
  expectation matches on teams, so the first look after the guide extends was
  always too early. Every game warned once on its way in.

  Seen on 2026-09-15: "Something you are waiting for did not reach the guide"
  opened at 07:17 over a Chiefs game that was in the guide the whole time, on
  KCTV 5.1, correctly titled. Plex attached the teams at 04:19 the next
  morning and the notice cleared itself, 21 hours later.

  A miss now waits for the guide to have had a fair chance. Three things must
  be true before it says a word: the guide reaches past the date, a full day
  has passed since it FIRST reached past it, and Plex has refreshed its guide
  again since then. A match clears that clock, so a game that slips a week
  starts over rather than inheriting an old one.

- **A booked window with no matchup yet is no longer called a missing game.**
  A bare "NFL Football", or "Teams TBA", is the broadcaster saying a game goes
  out in this window without saying who is playing. Plex tags it when the
  matchup is announced, which can be a week later.

  Telling that apart from a studio show is the whole difficulty, because most
  of a sports section is untagged and always will be: a shop, a phone-in, a
  pre-match, a countdown. A slot now counts as a pending matchup when its title
  says TBA as a word, or when its league has other programs that do carry
  teams.

  The second test calibrates itself off the guide in front of it. A league that
  ever tags anything broadcasts games. A shopping channel never does. There is
  no hardcoded list of leagues, so a sport nobody thought of behaves the same.

  Measured on a 63 channel guide: this keeps the 5 genuine placeholders and
  lets the warning through for the other 108 untagged rows.

## 1.5.1 - 2026-09-14

### Fixed

- **A Plex restart no longer reports itself as an outage.** Plex holds every
  request at 503 "running startup maintenance tasks" for well over a minute
  after it starts, and it is not listening at all for the seconds before that.
  A sync landing in that window sent two alerts, "Plex could not be reached"
  and "A sync failed", about a server that was working normally an hour later
  and had never been broken.

  Seen on 2026-09-14: the host rebooted, CouchElephant and Plex came up
  together, and CouchElephant asked for `/livetv/dvrs` three seconds later.

  A sync now waits up to five minutes for a server that says it is starting,
  and reports nothing if it comes up. A restart is ordinary here: it happens on
  every Plex update and every reboot of the host.

  The wait ends. A server still starting after five minutes raises the same
  fault it always did, and the alert says what it waited for. Anything that is
  not Plex saying it is starting, including a 503 from a proxy in front of it,
  is still reported at once.

## 1.5.0 - 2026-09-13

### Added

- **A scheduled recording now says what settings are in force on it.** Open any
  recording, from the guide, the agenda, the calendar or the recordings list,
  and the panel lists the padding, the quality and the rest in plain words:
  "Ends 60 minutes late", not `endOffsetMinutes 60`.

  Read from Plex's own copy of the recording rather than from what the pass
  asked for, because the point is to confirm the setting took effect. It works
  for recordings Plex scheduled by its own rule too. Opening the panel never
  waits on Plex: the values come from the copy every sync refreshes.

  A setting CouchElephant has no words for is shown with its own name and value
  rather than hidden, so a server offering something new cannot disappear from
  the one screen that exists to say what is in force.

### Changed

- The fake Plex server used by the tests answers a setting by its declared
  type. It used to return "true" for any value of `1`, so a one-minute padding
  read back as `true`, and the panel would have said "Starts true". A fake that
  differs from the real server is as useless as one that is more permissive.

## 1.4.0 - 2026-09-13

The second cleanup review, over the routes, the alerts and the rest of the app.

### Fixed

- **Alert times ignored the timezone setting.** Every "a pass booked a
  recording at ..." line was formatted with the container's clock rather than
  the zone the app is set to. It is the one time the product quotes outside its
  own pages, and it was the one time that did not honor the setting.

- **The useful error message was on the path nobody takes.** Sending and the
  Test button each carried their own list of what a destination needs, worded
  differently, and the better sentence was on the button you press once. The
  settings page renders the error from the hourly send, so the sentence you
  read when something is actually broken was the worse of the two. A bot with
  no channel now says where to find the channel id, wherever you meet it.

- **A smart pass with no name read as blank** in the schedule row, the guide
  panel and the failure panel. Four places spelled the label out instead of
  calling the helper that describes the filter when there is no name.

- **The announced search wrote to the passes table directly**, bypassing the
  one function whose docstring calls itself the only place a pass is written,
  after the previous three had drifted apart. It was the fourth.

- **One route answered a failure with HTTP 200**, leaving the client to work it
  out from the body alone.

- A fault code was raised as a bare string rather than its constant. Correct
  today, silently broken on a rename, and now checked by a test.

### Performance

Measured against the live scale: 16,700 programs, 22,800 airings, and a
60-day history.

- **The schedule is about four times faster.** It ran the most expensive query
  in the app twice, the second time to count rows for a number no page renders.
  One row more than asked for answers the same question. The failure half also
  sorted the whole history to answer a question about broadcasts that have not
  aired yet.
- The filter panel counted genres and teams by parsing every program's JSON
  in Python. SQLite reads it directly, guarded so one malformed row cannot take
  the panel down, which is the behavior the Python version had.
- Guide search folded each title once per broadcast rather than once per
  program.

### Removed

Four pieces of dead code: a route nothing calls, an unused import, a helper
that only its own recursion used, and a function written for a provider that
was rejected and deleted. The sports source also asked its API twice for one
row, against a rate-limited free tier.

## 1.3.1 - 2026-09-13

### Fixed

- **Upgrading to 1.3.0 announced bookings that had already been announced.**
  1.3.0 re-keys existing bookings onto the new airing id. The alert state is
  keyed on that same id, and it was not re-keyed with them, so the next
  dispatch read a booking nobody had heard about and said so again. Seen on a
  live install: two recordings booked days earlier were announced a second time
  at the moment of the upgrade.

  The whole rule `notify_state` runs on is that a row exists means this
  destination has been told, and the migration broke the key that rule depends
  on. Both are now re-keyed together, state first.

  Nothing was booked twice and no recording was affected. Only the messages
  were duplicated.

## 1.3.0 - 2026-09-13

A cleanup review of `sync.py` and `passes.py` found the cause under four fixes
that shipped this week, two silences, and two bugs nobody had reached yet.

### Fixed

- **A broadcast's id is now minted from the broadcast.** It used to prefer
  Plex's own `Media.id`, which is the one value in the payload that moves: a
  guide refresh renumbers airings without changing anything about them, and one
  game here collected nine ids over three weeks. Every lookup keyed on the id
  had to be taught to resolve a retired one, and four of them were taught one at
  a time, each after failing in front of somebody.

  An id is now the program, the channel and the start time. A renumber
  produces the same id. A re-time still changes it, which is correct: that is a
  different broadcast and the app has to notice. Bookings made before this are
  re-keyed when the app starts.

  Two more places had the same fault and nobody had reached them. The guide's
  "Being recorded" filter stopped matching a booked game after a refresh, and
  canceling a recording by hand answered "CouchElephant did not schedule this"
  for a recording CouchElephant had scheduled.

- **A re-point that Plex refused was counted and never mentioned.** It
  incremented the failure count without adding to the list the notices are
  built from, so nothing was raised. That is the silence this whole check
  exists to remove.

- **A booking could be trapped in a permanent failure.** Plex was asked about
  the subscription before our own guide was consulted, so a booking whose
  subscription Plex had lost and whose broadcast had left the guide went to the
  re-book path. There is nothing to re-book from, so it failed and raised a
  notice on every sync, for ever, while the branch that exists to cancel
  exactly that booking was unreachable for it.

- **A repaired booking's history row could name two broadcasts at once**,
  recording the old airing id beside the new channel and start time.

### Changed

- One re-book path instead of two. They had already disagreed about when to
  forget the old booking and whether to write down a failure.
- Guide and schedule pulls share one prune helper rather than two copies.
- The booking check counts in one place, so a new outcome cannot be counted in
  one half and forgotten in the other.

### Performance

Measured against the live install: about 16,700 programs and 22,800 airings
per sync, hourly.

- A channel is written once per sync instead of once per broadcast: about
  22,700 redundant writes and the same number of redundant title parses, gone.
- Two indexes on `plex_grabs`, which holds the whole DVR schedule and was
  scanned in full by three hot questions, one of them once per airing of a
  program.
- Asking whether a team pass matches anything now stops at the first match
  instead of hydrating every match in the window.
- Re-pointing a booking asks for one program in SQL rather than the pass's
  whole thirty-day window, and reads the pass rows once per check rather than
  once per booking.
- A pass run reads the last sync time once rather than once per game.

## 1.2.12 - 2026-09-13

### Fixed

- **Clicking a recording could open a panel reading "not found".** A booking
  stores the airing id it was made against, and the schedule row carried that
  id straight through. A guide refresh mints new ids for broadcasts that have
  not changed at all, so the stored one retires and the row points at nothing.
  The recording was perfectly fine; only the link was stale, and refreshing the
  page did not help because the row was rebuilt from the same stored id.

  A row now names the broadcast the guide holds now. A broadcast that really
  has gone says so in words, rather than "not found", because that reads as a
  broken page and the usual cause is not a broken page.

## 1.2.11 - 2026-09-13

### Changed

- **A settings change is now made on the recording Plex already holds, so it
  has no deadline.** Changing a pass used to cancel each recording it had
  booked and make it again, even to move one number. That has a moment in the
  middle with nothing scheduled, so it was refused within two sync intervals of
  the broadcast. The result was that the padding could not be corrected at the
  one time somebody usually notices it is wrong, which is shortly before the
  game.

  Plex takes a partial update on a subscription that exists:
  `PUT /media/subscriptions/<key>` with the settings to change. The pin is
  untouched and the scheduled recording survives, verified against a live
  server. Only the settings that actually differ are sent, and they can only be
  settings the server itself reported, so nothing here can send a setting the
  booking will not take.

  Booking again is still what happens when the guide has moved the broadcast
  under a booking, when Plex has lost the subscription, or when it has
  scheduled nothing against it. Those keep the timing guard, because they are
  the ones with a gap. An edit that somehow leaves nothing scheduled falls back
  to booking again as well.

## 1.2.10 - 2026-09-13

### Fixed

- **A booking stopped being checked the first time Plex renumbered its guide.**
  A guide refresh mints new airing ids for broadcasts that have not changed at
  all: same channel, same time, new id. One game here collected nine ids over
  three weeks. A booking was read only by the id it had stored, so after a
  renumber it was quietly skipped, and every later change to its pass missed it
  with nothing said. Found on a live DVR with one of two recordings already in
  that state.

  A booking is now looked up by its id first and by the broadcast it was made
  against second, and a repair re-books from whichever id the guide holds now.

## 1.2.9 - 2026-09-13

### Fixed

- **Changing a pass did not change the recordings it had already booked.**
  Saving a pass booked any new games and stopped there, so a recording already
  on the DVR kept the settings it was made with until the next sync, up to an
  hour later. The page said one thing and the DVR did another, and a game
  inside that hour was never corrected at all: by then it is too close to
  kickoff to re-book safely.

  The booking check now runs when a pass is saved as well as on every sync. It
  refreshes the copy of Plex's schedule first, so a recording booked minutes
  ago is not read as one Plex has scheduled nothing for and canceled. The
  reply says how many existing recordings were updated, and how many were left
  alone for being too close to their broadcast.

  The pass is saved whatever Plex is doing. A server unreachable for a moment
  never fails the save, and the next sync carries the change.

## 1.2.8 - 2026-09-13

### Changed

- The Notifications page says what a relay is for, and the documentation
  screenshots show one. A destination nobody can tell apart from the others is
  a destination nobody picks.

## 1.2.7 - 2026-09-13

### Added

- **A relay on your own network as an alert destination**, posting JSON to
  `/notify`. It is the only destination that names no channel. It is handed the
  severity and decides for itself, so a fault lands in the channel you watch
  while a recording that started, a pass that booked something, or a fault that
  cleared lands in the one you read later. Nothing is configured twice and this
  end never learns which channels exist.

  The address is checked as an ordinary http or https address with a host and no
  credentials in it, and deliberately not against a host allowlist: a relay is a
  service you run, usually on the same network as this container, so there is
  nothing to pin it to. Plain http is allowed for the same reason.

  The relay answers 202 once it has queued a message and 503 when its queue is
  full, both with `ok` in the body. Queued is not delivered, and it is the
  strongest thing a relay can honestly say, but a 2xx alone still proves
  nothing, so the body is what is believed and a refusal is never recorded as
  sent.

### Changed

- A destination's address is only masked when the address is itself the
  credential. A Discord webhook URL still is, so it stays masked. A relay's
  address is a machine on your network, and masking it only hid which relay a
  destination pointed at.

### Fixed

- **A subscription this app had just canceled survived in its copy of Plex's
  schedule.** Our copy was pruned by timestamp, so two pulls inside one second
  kept every row the first one wrote. A stale row then read as a live booking,
  and a pass would skip a game nothing was recording. Both the subscription and
  the grab lists are now pruned by what the pull actually saw. Same fault as the
  guide prune in 1.2.6, in the other mirror.

## 1.2.6 - 2026-09-13

### Fixed

- **A game the guide re-timed was shown as NOT RECORDING while it was
  recording.** A failed booking is drawn against a channel and a start time,
  and a guide refresh moves both. One NFL game shifted fifteen minutes on the
  same channel, and the red row went on claiming the game was not being
  recorded, directly above the booking that was recording it, until kickoff.

  A failure row now clears when the **game** is covered, whoever booked it and
  whatever time it moved to. A program names one episode and so one game, so
  this is the honest question to ask. A failure with nothing recording the game
  still shows, with its attempt count, which is what the row exists for.

- **A booking whose broadcast left the guide was left on the server for ever.**
  The check that re-reads every future booking gave up as soon as the airing it
  named was no longer in the guide, and counted it unchecked. The subscription
  stayed on Plex, pinned to a slot nothing airs in, and the game itself went
  unrecorded.

  A booking like that is now handled four ways, and only one of them is leave
  it alone. Plex still holding a recording for it means nothing is touched, so
  a guide that has merely shrunk can never read as permission to cancel.
  Another booking of ours already covering the game makes this one a duplicate,
  so it is canceled and not replaced. The guide still carrying the game moves
  the booking onto the broadcast the pass would choose today, by the pass's own
  rules. The guide having dropped the program, with nothing scheduled against
  the subscription, cancels it. All four are written into the pass history, and
  a move obeys the same timing guard as any other repair.

- **A pass would not book a game it had once booked, even after the recording
  was gone.** The check asked the log rather than the server: any program
  ever written down as scheduled was treated as handled for the life of the
  install. A recording lost afterwards, because Plex dropped the subscription,
  because you canceled it, or because the guide moved the broadcast, was never
  replaced, and nothing said so.

  It now asks the live state. A booking counts when Plex still holds the
  subscription, or when it was made since the last sync, which is the moment
  before Plex has been read back and is what stops two runs in a row booking
  the same game twice.

### Changed

- The fake Plex server used by the tests now drops the recording for a pinned
  one-shot whose slot the guide no longer has, as the real server does. The old
  fake answered with the frozen original listing for ever, which hid every
  consequence above. A fake that is more permissive than the real server is not
  a test double.

- A guide pull now prunes by what it actually saw rather than by timestamp. Two
  pulls inside one second left every airing the first one wrote, because its
  stamp was not lower than the second one's. The result was a ghost airing that
  no longer exists in the guide, which is the same bug shape as everything
  above.

- The booking check re-reads Plex's schedule after it changes anything, so the
  next check is not asking a copy that was read before the change.

## 1.2.5 - 2026-09-12

### Added

- **A Discord bot destination**, so alerts arrive as the bot rather than as a
  webhook.

## 1.2.4 - 2026-09-10

### Fixed

- **A team pass matched teams that were not its own.** A Kansas City Chiefs pass
  was trying to record a Bundesliga match, two college games and a Bears game.

  A pass holds an id from Plex's section-level team list. A program holds its
  own team array, numbered per program. They are different numberings, so
  comparing them is a category error rather than a stale lookup. Measured on a
  live guide: of the 89 ids that appear in both, 71 name a different team in
  each. The section list calls 253 "Nevada" while a program calls it
  "Sporting Kansas City".

  A pass now matches on the team's name, which is what survives a renumbering.
  The id is used only when a pass has no name at all, which is an old pass made
  before the name was stored.

  Nothing was ever recorded wrongly, because the settings fault fixed in 1.2.3
  meant no booking went through at all. Both faults together are why a Chiefs
  pass recorded nothing for three weeks.

## 1.2.3 - 2026-09-10

### Fixed

- **A pass could send Plex a setting the booking cannot take, and every booking
  it made was refused.** A pass always books Plex's one-shot template. That
  template does not offer `onlyNewAirings`, and Plex answers a bare HTML 400 to
  the whole request rather than ignoring one setting it does not know. It logs
  nothing and it answers in no measurable time, so from this side it reads as a
  network fault rather than a bad request.

  A team pass made before the settings panel started hiding that control kept
  it in its stored settings. Every booking it tried then failed: 364 attempts
  over three weeks, two an hour, and no game recorded.

  Three things changed. A booking now drops any setting the chosen template
  does not declare, before it is sent. A pass can no longer store a
  recurring-only setting in the first place, which is what `_pass_prefs`
  already claimed to do. An existing pass is cleaned of one on startup.

  The pinning settings are applied after the filter, so a server that declares
  no settings at all still gets a pinned booking.

### Added

- **A refused booking is now shown, loudly, in both views.** It used to be
  shown nowhere. The program left "Waiting for the Plex guide data" as soon
  as the guide carried it, and no row took its place, so a wall of failures
  looked exactly like a quiet week.

  A failure now sits in the schedule where the recording should have been: a
  red row in the agenda reading NOT RECORDING with the attempt count and the
  error, and a red block in the calendar. Both views read one feed, so neither
  can forget to show it.

  Clicking it opens the broadcast, which pass asked for it, how many times it
  has been tried, Plex's own error verbatim, and a **Try again** button. A
  retry takes the same path a sync takes, so one that works proves the next
  automatic attempt will work. A retry that fails is written down like any
  other attempt, so the count stays honest.

  One broadcast draws one row, however many airing ids it collected. An airing
  id is not stable, and a guide refresh mints new ones: the game behind this
  release had nine of them over three weeks. Failures are grouped by channel
  and start time, which names one broadcast for as long as it is on, and the
  Try again button uses the id that exists in the guide today rather than the
  one in the oldest log line.

## 1.0.9 - 2026-09-02

### Changed

- **"Waiting for the Plex guide data" opens folded to the next three.** A
  followed team hands this card its whole published season, seventeen games for
  an NFL side, and a few passes would fill the top of the page. A "Show all"
  control expands and collapses it.

  Every row is still rendered and hidden, so expanding needs no second request.
  It is a fold, not a limit: nothing is dropped, and the calendar still draws
  all of it month by month.

- **The schedule now reads outward from now.** What is still to come comes
  first, soonest at the top, because that is what a schedule is for. What
  already aired follows, most recent first, because that is what history is for.

  Plain ascending put the oldest finished recording at the top, so a server
  whose season had not started opened on a month of "complete" rows. Plain
  descending would have been just as wrong the other way: book a season and it
  leads with next January while tonight's game sits at the bottom.

### Fixed

- **`hidden` was losing to a stylesheet.** It is a browser rule, and any author
  `display` beats it, so `.plan{display:flex}` kept every folded row on screen
  while the code believed it had hidden them. The fold shipped inert without
  this. Caught by a browser test, which is the only kind that could.

## 1.0.8 - 2026-09-02

### Fixed

- **An upgrade that changes what we ask for now refills at once.** Each team pass
  records when it was last asked and skips for a day. That gate already knew an
  API key changes the answer. It did not know that changing WHICH CALLS we make
  changes it just as much, and 1.0.7 changed exactly that: from one capped
  endpoint to a walk over the rounds.

  So every existing install would have kept showing the old single fixture for up
  to 24 hours after upgrading, and 1.0.7 would have looked like it did nothing.
  The refill fingerprint now carries the fetch shape alongside the key.

  Same failure as a cache keyed only on age: the record of "already asked"
  outlived the meaning of the question.

## 1.0.7 - 2026-09-02

### Fixed

- **A followed team now shows its published season, not one game.** The card and
  the calendar were right; the source call was not. `season()` asked
  `eventsseason.php`, which is capped, so a team pass held a single fixture while
  months of announced season sat invisible.

  `eventsround.php` is not capped the same way. Measured live on 2026-09-02 for
  the 2026 NFL season:

  | call | key `3` | key `123` |
  |---|---:|---:|
  | `eventsnext.php` (team) | 1 | 1 |
  | `eventsseason.php` (league) | 5 | 15 |
  | `eventsround.php` (league, per round) | 5 | **16** |

  Sixteen is a full NFL week. Walking the 18 rounds returns 272 events holding
  all 17 Kansas City Chiefs games, 2026-09-15 to 2027-01-10, on a free key. So
  the season is walked round by round, and `FREE_KEY` moves from `3` to `123`,
  which is equally documented and less capped.

  The walk stops after three consecutive empty rounds rather than at a fixed
  count, because a round count is per sport: 18 for the NFL, 38 for a football
  league. A 45-round backstop keeps a league that answers for ever from spinning.

- **The app was telling you to pay for something you already had.** "The free
  tier gives no season" was written into four places, including the Settings
  page and a health tip shown to everyone following a team. All four now state
  the measured numbers. The test that asserted it records why it was wrong.

  The reasoning error is the part worth keeping: an endpoint answering thinly is
  not the database lacking the data, and one endpoint is not an API.

## 1.0.6 - 2026-09-01

### Fixed

- **The season lookup was fetching 2007.** `season()` asked
  `eventsseason.php?id=<league>` with no `s` parameter, and that does not mean
  "the current season": the API answers with its earliest. Measured live,
  `id=4391` returned NFL games from 2007-09-06.

  The free tier hid it. Free caps that endpoint at five league-wide rows, so
  after filtering to one team the answer was usually nothing either way, and the
  wrong decade looked exactly like the thin free answer. The cost would have
  landed on the first person to buy a subscriber key: a season paid for, and
  2007 delivered.

  `current_season()` now reads the league's own `strCurrentSeason`, which is free
  to read. The season string cannot be composed from a clock, since the NFL calls
  it "2026" and a football league calls it "2025-2026". A league that will not
  say still gets asked without one, which is no worse than before.

### Changed

- "Waiting for the guide" now reads **"Waiting for the Plex guide data"**, in the
  plan card, the calendar band, the legend and the calendar tooltip. Plex is the
  server; the guide data is the thing that has to arrive.

## 1.0.5 - 2026-09-01

### Added

- **A followed show now learns about episodes announced after you followed it.**
  A series pass got its expectations exactly once, at the moment it was made,
  from a search that answers one row per SHOW carrying its premiere date.
  Nothing ever asked again. So a followed show held a single row for ever: it
  never heard about next season, and for a show already on air that row was a
  date in the past whose only future was to be reported missing.

  `fill_series_passes` runs every sync and asks TVmaze for the show's episodes.
  Nothing had to be bought. That endpoint is free and needs no key, exactly like
  the search already in use. Only future episodes are kept, since an episode
  that already aired is not something anyone is waiting for.

  It keeps the same three disciplines as the sports fill: ask at most once a
  day, because TVmaze allows about 20 calls per 10 seconds; date the attempt
  before the call, or a show with no dated episodes is re-asked for ever; and
  refuse an uncertain identity rather than fill a pass with another program's
  episodes. A pass made through the announced search already stored its show id
  and needs no lookup at all.

  The premiere row gives way once real episodes arrive, so an already-aired
  premiere date stops being reported as missing. It survives untouched for a
  show that has no dated episodes yet, where it is the whole signal.

- **An episode keeps the broadcast time the source published.** `airstamp` is an
  ISO instant with a zone, which none of the date formats matched, so every
  episode used to lose its time. A bare `airdate` still reads as a day, and an
  episode with neither is dropped rather than dated by guesswork.

### Changed

- The "Waiting for the guide" card shows the soonest eight and counts the rest.
  A season at a time would otherwise turn the top of the page into a wall. The
  data is not capped anywhere: everything is stored, everything is promoted, and
  the calendar still draws all of it month by month.

## 1.0.4 - 2026-09-01

### Added

- **The calendar draws what you are waiting for, not just what is booked.** A
  month holding three announced games and no bookings used to render as an empty
  month, which is the opposite of what the "Waiting for the guide" card was
  saying one pane up. Expectations now appear on the grid in their own color,
  dashed, with a third legend entry. Dashed is the same "a plan, not a booking"
  language the card already uses, so the difference survives a color-blind
  reader and a grayscale print.

- **Where one goes is decided by its precision, and that is the honest part.** A
  league gives a kickoff and an announcement often gives only a month. A calendar
  cell IS a day, so putting a month-precision entry in one states a broadcast
  date nobody published. So: time and day precision sit in their day; month and
  year precision sit in a band under the grid, for the month they belong to;
  anything with no date at all stays on the card above, where it already was.
  Nothing invents a day it was not given.

## 1.0.3 - 2026-08-31

### Changed

- **The two tab names swapped, because they were the wrong way round.** The
  top-level tab is now **Schedule** and the sub-tab inside it is **Recordings**.
  That section is where you decide what gets recorded, so Schedule is what it
  does; the list of actual bookings is one level down, so Recordings is what it
  holds. Nothing moved, and the `/recordings` address is unchanged, so existing
  links and bookmarks still work.

- The "Waiting for the guide" note now says an entry becomes a real recording
  when **Plex Guide data** carries an airing for it, rather than when "Plex"
  does. Plex is the server; the guide data is the thing that has to arrive.

## 1.0.2 - 2026-08-31

### Added

- **You can now follow a show or a team the guide has never heard of.** You read
  that a series starts next March, or you want a whole season rather than the
  fortnight the guide holds. Until now a pass could only match guide rows, so
  there was nothing to make.

  The thing worth knowing first: **no source of TV guide data goes further out
  than about three weeks.** Not the free ones and not the paid ones. Schedules
  Direct is the licensed Gracenote reseller and it accepts a request for at most
  21 days. Free XMLTV feeds do 7 to 14. This is not a licensing problem to spend
  money on. In August no broadcaster has decided what airs next March, so there
  is nothing to sell.

  What does exist months ahead is two other things, and no single source carries
  both. Announcements: a title, a network, and a date that is often only a month.
  And published league schedules: real dates and kickoffs, known long before any
  broadcaster is named.

  So this is not a better guide. It is holding an intention until the guide
  catches up. Searching now returns guide results at the speed it always did,
  and appends what the outside sources know behind them. Following one makes an
  ordinary pass with a list of what it is waiting for. Every sync looks for each
  one in the guide, and a match promotes it: from that moment it is a normal
  pass and books through the path that already existed.

  **Nothing outside the guide ever books a recording.** An expectation is an
  intention. Only a guide airing carries a channel.

  A date is only ever shown at the precision it was given. A league says a
  kickoff, so you see a kickoff. An announcement often says only a month, so you
  see a month. Rendering that as the first at midnight would put a broadcast
  time on screen that nobody published, and you would plan around it.

  If the guide reaches past the date and nothing matched, you are told, by name.
  A show can slip, so that is a warning and never a deletion. It keeps looking.

- **Three sources, and only one of them is required to do nothing.** TVmaze
  covers announced series and needs no key and no account, so this works the
  moment the container starts. TheSportsDB covers a team's published season, but
  **only with a subscriber key**: on the free tier it answers one upcoming game
  per team. Measured, not assumed.
  TMDB adds films and needs a free key you register. Both keys live in Settings,
  under Sources.

  The ESPN public JSON was tested and rejected. It works, and it is what
  everyone reaches for, but it returns 403 to a browser user agent and 200 to a
  plain script. It answers only when you do not look like a browser, and that is
  bot protection we would be tiptoeing around until it broke without warning.

- **A suggestion can now be waved off. A health problem still cannot.** If a key
  would actually add something to what you already follow, a yellow badge says
  which one and why, and links to Settings. It has a Not now button.

  That button is new, and the rule it sits beside is not. These notices exist
  because a problem you can click away is a problem you forget about. So a
  suggestion is a separate class rather than a loosening of that: only a `tip`
  may ever be dismissed, the server refuses anything else, and a real fault
  always sorts above a suggestion so it can never be hidden behind one.

  Nobody is nagged about a key they cannot use. Follow only broadcast series and
  you will never see it.

- **CouchElephant now checks that the recordings it booked are still the ones
  it asked for.** A pass books a game once and then stops looking at it. Change
  the pass afterwards and the booking keeps the settings it was made with, for
  ever. Nothing errors: the pass ran, the recording exists, and the game is cut
  off at the end. That is how a real game got recorded with no padding here,
  because the booking was made two hours before the padding setting existed.

  Every sync now re-reads each future booking from Plex and compares it against
  the pass as it stands now. Four things have to be true: Plex still holds the
  subscription, Plex has actually scheduled a recording against it, every
  setting matches, and the pin still names the airing the pass chose. A
  subscription whose settings all read correctly with nothing scheduled behind
  it looks healthy from every angle except the one that matters, so that is
  checked on its own.

  A real difference is repaired: canceled and booked again from what the pass
  says now, with a `repaired` line in the pass history saying what changed.

  The hard half is refusing to invent a difference. Plex answers `oneShot` as
  the string `true` to the `1` we sent, and returns numbers as strings on one
  payload and ints on another. Reading either as drift would cancel and re-book
  the same recording on every sync, for ever. So values compare as numbers
  first, then booleans, then text, and a setting Plex does not report is
  recorded as unchecked rather than as different. Plex being unreachable is
  unchecked too: only a definite 404 means a recording is gone.

  Nothing is canceled close to a broadcast. Repair needs more than two sync
  intervals of room, and never less than half an hour, so a re-book that fails
  still has a later sync to put it right. Drift found closer than that raises a
  notice instead. Wrong padding on a game you are recording beats no recording
  of it.

- **CouchElephant now watches whether Plex is keeping its own guide up to
  date.** It can only choose from the airings Plex offers, and when Plex stops
  refreshing, nothing here breaks. Passes keep running, syncs keep succeeding,
  and the guide gets a day shorter every day until the game you wanted is past
  the end of it. Nothing errors. You find out the evening the recording does
  not happen.

  Plex is asked what it intends rather than assumed at. `/butler` gives the
  real interval of its guide refresh and whether it is switched on; the DVR
  gives when it last actually ran. A weekly task five days late is fine and a
  daily one five days late is broken, and now the app can tell the difference
  because Plex told it which this is.

  Four things raise a notice: the refresh task switched off, the guide not
  refreshed within twice its own interval, the guide reaching less than three
  days ahead, and Plex unreachable. A daily task that slipped one day is late
  rather than broken, and saying so would only teach you to ignore the badge.

  It shows as a badge on the sync button, not a fourth icon in the bar. A guide
  that has stopped moving is a sync problem. The badge is its own button, so
  reading what is wrong does not start a sync you did not ask for.

  A notice clears itself when the condition clears, and cannot be dismissed. A
  health warning you can click away is one you will click away. It remembers
  when the problem started, because "since when" is the question you ask on
  finding a stale guide four days late.

  Every sync also writes down when Plex last refreshed and how far its guide
  reached, so a guide that has stopped moving is visible the next day rather
  than the week after.

### Changed

- **With a problem open, the sync button reads the problem instead of
  syncing.** Syncing is the reflex. A badge on the sync button says something
  is wrong, so the hand goes to the sync button, and with a stale guide that
  is a minute of work spent re-reading a guide Plex has not moved. It answers
  nothing and the badge is still there afterwards, so it gets clicked again.

  Clicking the icon now opens the panel that says what is wrong. The badge
  already did that, and the icon under it is the larger target, so both now
  open the same panel. The button says so: its tooltip and its label both name
  the problems rather than promising a sync.

  The sync itself moved into the foot of that panel as **Sync anyway**. None of
  these problems stop a sync from working, and trying one is sometimes the
  right thing to do, so it had to stay reachable rather than be removed.

  With nothing wrong, nothing changes: there is no panel, and the icon syncs
  in one click as it always did.

### Fixed

- **A change to the stylesheet or the scripts never reached a browser that had
  been to the site before.** The version stamped onto every asset URL exists to
  drop the browser's cached copy on a deploy. It was built by walking
  `routes/static`, and `static/` is a sibling of `routes/`, not a child. The
  directory does not exist, every miss was swallowed as `OSError`, and the
  stamp came out `0` for every build ever made. So the URL never changed and
  the cache never dropped. That is the exact fault the code's own comment says
  it exists to prevent, and it had been shipping since the version was added.

  It now walks the right directory, and refuses to start if the walk finds
  nothing to date rather than quietly reporting `0` again.

- **Plex renumbers its team ids, and a team pass did not survive it.** Measured
  on a live server: one guide refresh moved the Kansas City Chiefs from 236 to
  245 and the Seattle Seahawks from 132 to 244, on the same game with the same
  program guid. A pass followed the stored id, so from that moment it matched
  nothing, and said nothing about it, because matching nothing is what a team
  with no games this week looks like. You would find out on a Sunday.

  The name is the identity and the id is a handle into whatever guide Plex
  currently holds. A pass is now repointed at today's id on every sync, and an
  airing is matched on the id **or** the team's name.

  Both halves are needed. `programs.teams` is enriched once and then preserved,
  so a cached program keeps the old ids long after Plex has moved on:
  verified live, a pass correctly repointed to 245 matched zero airings against
  a cache still holding 236. Correcting the id alone would have made it worse.

  Names are compared on spelling only: case, accents and punctuation folded,
  every word kept. Not the catalog's own folding, which also drops club words
  and would make "Real Madrid" match Atletico Madrid, and Cincinnati match FC
  Cincinnati. Where a pass and the guide spell a team differently, that is now
  settled at the source: repointing a pass also adopts Plex's own spelling, so
  a pass made from the shipped catalog stops carrying a name the guide has
  never used.

- **Team names outside Latin script folded to nothing, so they were all one
  team.** Both folds ended with `[^a-z0-9]`, which does not narrow a Cyrillic,
  Greek, Japanese, Hebrew or Arabic name so much as delete it. An empty string
  is not a miss, it is a key. Three things followed. The catalog answered VfB
  Stuttgart for every such name, because the alias "VFB" also folds away and
  claimed that key. Every non-Latin team was tagged Bundesliga. And four
  distinct teams in one guide collapsed into a single entry, so a pass for
  Zenit was repointed at the Hanshin Tigers and had its name overwritten to
  match.

  The fold now keeps anything Unicode calls alphanumeric, and every lookup
  refuses an empty key rather than looking it up.

  Combining marks come off only where the letter is ASCII. Beyond Latin they
  carry meaning: the Japanese dakuten is the difference between KA and GA, so
  stripping it turned the Hanshin Tigers into a word that is not "tigers".

  A name made entirely of club words, like "Athletic Club", keeps them rather
  than folding to nothing.

- **A team pass that can find no game now says so.** That silence is what let
  the renumbering hide. A team out of season trips it too, which is the point:
  being told a pass is idle is cheap, and finding out months late is not.

- **A sports program with no teams was re-fetched from Plex every hour.**
  Enrichment asks Plex for the team tags a bulk listing does not carry, and
  skips any row that already has them. A row Plex has no teams for never gets
  any, so it qualified again on the next sync, and the one after that, for as
  long as it stayed in the guide. Most sport in a guide is not a game: a
  phone-in, a highlights show, a shop. On a 63-channel lineup that was 72
  requests an hour, about 1,700 a day, every one of them answering the same
  nothing. Every attempt is now dated in `programs.teams_tried_at`, whatever
  it found.

  The note expires after a day rather than settling it for good. A game can
  reach the guide before Plex tags it, and a permanent "no teams" would hide
  that game from a team pass for the rest of its run. A call that fails is not
  an answer and is not written down.

  The sync line now reports what it asked as well as what it found. "0 sports
  enriched" used to mean either "nothing to do" or "asked seventy times and
  found nothing".

## 1.0.1 - 2026-08-23

The first public release. Published as `ghcr.io/datbird/couchelephant` for
linux/amd64 and linux/arm64, and listed in Unraid Community Applications.

Nothing in the app is tied to one country. Networks, genres, content ratings
and channels are read from your own guide rather than from a list shipped
here. The team catalog covers 1,310 teams across 18 leagues, European
football included. Times, dates, day names and the first day of the week all
follow the viewer's own locale, so the same install reads correctly in
Seattle, London and Vancouver.

One-shot recordings are identified by Plex's own subscription type rather than
by the English words in its title. A Plex server in German offers "Diese
Sendung", not "This Episode", and the app used to read the English and pick a
series rule instead: it would have recorded every airing rather than the one
game. Verified against a live server, which also answers type 15 for a team
subscription rather than 2.

Searching and filtering fold case across the whole of Unicode. SQLite stops at
Z, so a search for "muller" never found "MULLER" with an umlaut.

Setting up pulls the guide straight away rather than waiting for the sync
loop's next turn, and the empty grid says what it is doing. It used to read
"End of the channel list", which on a minute-old install looks like a broken
app rather than an early one.

The guide's day strip is written in the viewer's language and date order. It
was built on the server in English.

### Fixed

- **Following a team as a plain Plex rule made a rule for the whole league.**
  The panel lists the named team first; Plex lists the league first. The
  position in the shown list was sent where Plex's own index belonged, so
  "All Kansas City Chiefs Events" became "All NFL Football Events". The payload
  already carried the right index; it is now the thing sent. The fake server
  lists templates in Plex's order so the suite covers it.
- Saving a paused pass's settings no longer resumes it. A field that is not
  sent means unchanged.
- Channel artwork now exports and imports by file name. A row used to carry the
  absolute path of the machine it came from, which put `logos//data/logos/...`
  in the zip and a foreign path in the restored row.
- The backing store's own passwords (`pg_password`, `my_password`) are secrets
  like the Plex token, and stay out of an export unless asked for.
- The Plex token travels as a header, never in a URL, so it cannot end up in
  an error message or a log line.
- `%` and `_` in a search or a smart-filter value are literal, not wildcards.
- A search with `&` or `#` in it survives the redirect.
- The first-run timezone picker starts on UTC. UTC was the default but not in
  the list, so the browser showed the first entry, Africa/Abidjan.
- The export checkbox says "Include secrets" and names them; it covered more
  than the Plex token and the label had not kept up.

### Changed

- `web.py` is split into `app/routes/`, one module per screen, with the app,
  middleware and background loops left in `web.py`. `base.html` no longer
  carries a thousand lines each of CSS and JS; they are `static/css/app.css`
  and `static/js/app.js`, versioned like the other scripts.
- `ruff` lints the tree at the start of every test run (`ruff.toml`). Every
  `raise` inside an `except` now chains its cause. Public functions in the
  core modules carry type hints.
- Every Plex client is closed when its request is done. A handful of routes
  used to leak one connection each.
- Pass airings are selected in SQL (`json_each` on the team list) instead of
  loading every future airing and sifting it in Python. A pass list of forty
  no longer reads twenty thousand rows each.
- Pass history (`our_grabs`, `pass_actions`) is trimmed to sixty days after
  each sync. It was never trimmed.
- A signed-in account with the `user` role can use the guide, the schedule and
  the passes, and is refused at settings, accounts, backups, the backing store
  and export/import. Until now the role was recorded and nothing read it.
- The default timezone is UTC, not one person's. A fresh install asks anyway.
- The backing-store test no longer leaves a `couchelephant_probe` table behind,
  and a sync reads the remote once per store rather than twice.

### Added

- **Plex's own settings on every pass, smart filters included.** Padding before
  and after, resolution, partial airings, commercial detection. They are the
  one-shot template's, because that is what a pass books for each airing, so
  the recurring-only choices are no longer offered and then silently dropped.
- **A sports pass now arrives with padding filled in**, one minute before and
  thirty after, shown before you create it. A game that runs long used to be cut
  off at whatever time the guide claimed.
- Padding suggests up to 180 minutes and caps nothing. Plex sends the field as
  a plain integer with no allowed-values list, so any number you type works.
- Every Plex setting now shows Plex's own explanation of it, as a tooltip on a
  small mark beside the label. Inline it ran to twenty lines: "Detect
  commercials" alone pushed one row past six hundred pixels. The options stay
  two columns of single rows. The tooltip is drawn on the body and clamped to
  the window, because every panel it can appear in scrolls, and a scrolling
  box clips its own children.
- The two padding fields are last, in that order. Plex lists them in the
  middle, which split the pair people actually reach for.
- The option row and the setting renderer existed twice and had drifted. They
  are one component now, in `static/js/ce.js`, with a test that keeps it that
  way.
- **Export and import.** One zip with everything you decided: passes, the
  recordings they booked, channel artwork, settings and accounts. Readable JSON
  inside, on purpose. The Plex token is left out unless you ask.
- **Snapshot backups.** Jobs with their own folder, schedule and retention.
  Optional AES-256 that 7-Zip and Keka can open. The database files are copied
  with SQLite's online backup, so a snapshot taken mid-write is consistent.
  Restoring takes a copy of the current state first.
- **A backing store.** A live two-way copy in PostgreSQL, MySQL or another
  SQLite file, reconciled by three-way merge on demand or on a timer. An edit
  beats a delete; a conflict goes to the later timestamp. Restoring pulls down
  and never writes back, so restoring onto an empty machine cannot erase the
  copy it is restoring from.
- Passes now carry a `uid`, and the recordings they book carry `pass_uid`, so a
  pass means the same thing on another machine.
- **1,310 teams to follow, not 76.** Plex lists only the teams playing in the
  next eleven days. CouchElephant now ships its own catalog: every NFL, NBA,
  MLB, NHL, WNBA, MLS and NWSL side, 929 NCAA schools, and the top two tiers of
  six football leagues. The picker filters by league and marks which teams are
  in the guide this week.
- A team can be followed before it plays. The pass says it is waiting, and
  starts the moment the team appears in the guide.
- Teams are no longer deleted when they stop playing, so the list grows over a
  season instead of shrinking to whoever is on this week.
- **Smart passes.** The add panel now offers **Smart Pass** (a sports team, or a
  smart filter) and **Program or Series**.
- A smart filter is a nested tree of conditions. A group matches all, any or
  none of what it holds, and groups nest to any depth. It can ask about title,
  series, description, genre, content rating, year, kind, first shown, length,
  channel, network, high definition and live.
- Content rating and running time are now stored, so a filter can ask about
  them. Both fill in on the next guide sync.
- Every condition carries **or blank**, because the guide rates only part of
  itself and a missing value silently defeats a negative condition otherwise.
- The panel counts what a filter would record, and shows the first matches,
  before anything is created. A loose or large filter has to be confirmed a
  second time, with the number on the button.

### Tests

- A test suite, 195 checks, in `tests/`. It runs against a fake Plex server
  that reproduces the real one's quirks, and a browser suite drives the pages
  themselves.
- `tests/isolation.py` refuses to run unless every path is scratch and Plex is
  on localhost. A suite that can reach production eventually reaches it.
- `scripts/test.sh` runs the whole thing in a throwaway container.

### Fixed

- Scripts are asked for by build version. Without that a deploy never reached
  the browser, so a shipped fix could sit on the server unseen.
- The Schedule legend named a color per side, and the rows it described had
  no marker on them.
- Two colors in the verdict chip were written as hex instead of coming from
  the token block. There is now an `--on-solid` token, and a test that fails if
  another one appears.

## 0.90

The first release worth showing anyone. It records the live broadcast, and it
explains itself.

### Recording

- Chooses the airing itself, preferring the one the guide flags as live, and
  pins the recording to that channel and start time so Plex cannot re-choose.
- Passes follow a team or a program and keep matching new airings.
- A rule can be limited to several networks or channels, which Plex cannot
  express. The limit is applied before the airing is chosen, not after.
- The record panel shows Plex's own options, read from Plex rather than copied,
  beside CouchElephant's, and says which of the two will own the rule.
- With no CouchElephant option set, it books a plain Plex rule instead.
- Anything it booked can be canceled from the same panel.
- Every decision, including the ones it declined, is written down and shown.

### The guide

- Two-axis grid, channels down and time across, both loading as you reach the
  edge.
- Search and a sectioned, searchable filter panel.
- Channel logos, cached and refreshed, with your own artwork allowed to
  override them.

### Recordings

- Schedule reads Plex's own grab list, so it is what will really record.
- Agenda and calendar views over the same data.
- Every entry says who booked it and why. Clicking one opens the program
  panel with that reason.
- Passes can be paused, edited and removed, and opening one shows what it will
  record next.

### The app

- Light and dark themes, per account when signed in.
- Sign-in off, local accounts, or Cloudflare Access.
- A settings window with sections, sub-tabs and a search that reads all of
  them.
- A first-run screen that tests the Plex connection before saving anything.
- Works on a phone.
