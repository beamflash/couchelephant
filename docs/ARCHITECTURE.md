# Architecture

A free, open source DVR server. Plex is optional.

One container, one process, SQLite. Python 3.12, FastAPI, Jinja2 and
httpx. No build step, no client framework, no message queue.

The pages are server rendered and the interactive parts are plain JavaScript, in
`app/static/js/` and in some templates. That is a deliberate choice: this is a small app that has to be
readable by whoever inherits it.

## Modules

| File | What it owns |
| --- | --- |
| `app/db.py` | The schema, migrations, settings, and the two query helpers |
| `app/paths.py` | Where data, recordings and the bundled programs are, per system |
| `app/plex.py` | The Plex client. Every request to Plex goes through here |
| `app/sync.py` | Pulling the guide and Plex's recordings into SQLite, and caching logos |
| `app/passes.py` | **Choosing which airing to record.** The heart of the app |
| `app/language.py` | **What language a channel is in**, from its titles and descriptions: a stopword count for six languages, and nothing else |
| `app/smartfilter.py` | The smart filter: a nested condition tree, compiled to SQL |
| `app/health.py` | **Watching Plex do its own job**, and the notices that come of it |
| `app/notify.py` | **Sending those notices somewhere you will see them.** Discord, Telegram, Notifiarr and a JSON webhook, behind one call |
| `app/verify.py` | **Comparing a booking against the pass that made it**, without inventing a difference |
| `app/tunerbox.py` | The tuner boxes CouchElephant knows (HDHomeRun, emulators and one row per playlist): finding them, their lineups and what each tuner is doing |
| `app/tuner.py` | Which tuner a recording uses: picking one, holding it, giving it back |
| `app/playlist.py` | M3U playlists as tuners: read the list, number the channels, keep them |
| `app/streamfeed.py` | Reads a playlist stream and hands the bytes to ffmpeg, so a stream login never shows on a command line |
| `app/guides/` | **Where the guide comes from.** `__init__.py` runs each guide source on its schedule. `plex.py`, `xmltv.py`, `hdhr.py` (SiliconDust's own guide, an XMLTV file with its own key and timing) and `sd.py` (Schedules Direct) are the kinds. `linking.py` links each tuner channel to a guide channel. `keys.py` names a program by its source |
| `app/guides/index.py` | Materializes channel filter and VCN sort columns, maintains the 24-hour `channel_genres` bitmask table, and rebuilds `channels_fts` and `programs_fts` |
| `app/guides/query.py` | Keyset-paginated `GET /api/tv/guide`, filter metadata (`guide_meta`), IPTV group search (`guide_groups`), and channel `guide_jump` queries |
| `app/guides/search.py` | FTS5 split `Channels \| Programs` search (`search_guide`) and FTS5-backed legacy `search_legacy` |
| `app/static/js/guide.js` | Web guide controller: persistent Source/Category/Favorites filter bar, 2D sliding window, `# Jump` popover with restore pill, split search, and lazy secondary facets |
| `app/purge.py` | Removing a guide source or a playlist: what goes, and what it would cost |
| `app/library.py` | CouchElephant's own library folder, for a house with no Plex |
| `app/overtime.py` | Sports overtime: keep recording a game that runs long |
| `app/adskip.py` | Finding the ad breaks in a recording (comskip), so a player can offer to skip them |
| `app/advision.py`, `app/aiservices.py`, `app/aimodels.py` | The optional AI ad check: its queue, the AI services (HTTP APIs and command-line tools), and model choice |
| `app/adrecon.py` | Commercial fingerprints: learning from skips, and optional anonymous sharing |
| `app/recart.py` | The picture a recording keeps, so it stays after the show has aired |
| `app/thumbs.py` | The preview pictures over a player's scrub bar |
| `app/ondemand.py`, `app/tsstart.py` | The viewing copy: segments made when a player asks, and where a stream can start |
| `app/expectations.py`, `app/sources/` | Looking past the end of the guide, see below |
| `app/exposure.py`, `app/tls.py`, `app/acme_tls.py`, `app/oneport.py`, `app/ratelimit.py` | Allow access from outside your home network: who is at home, the server's certificate, a Let's Encrypt certificate, one port for HTTP and HTTPS, sign-in limits |
| `app/announce.py` | Telling the home network the server is here (Bonjour), so the apps find it |
| `app/plextv.py` | plex.tv: the PIN sign-in and the account's server list |
| `app/updates.py`, `app/tray.py`, `app/menubar.py` | Noticing a new release, and the Windows tray and macOS menu bar icons |
| `app/reportbuild.py`, `reportscrub.py`, `reportsend.py`, `reportconfig.py`, `sealing.py`, `logring.py` | Issue reports, see below |
| `app/demo.py` | Demo mode: the public copy an App Store reviewer signs in to |
| `app/recorder.py` | **CouchElephant DVR**, the recorder of our own: the capture, the copy you watch, the state of each recording, and the loop that starts and stops them |
| `app/handover.py` | Giving a finished recording to Plex: the name, the copy, the scan, the resume point |
| `app/plexrec/` | **Following Plex DVR recordings** when Plex makes the recordings (Mode 1), strictly read-only toward Plex folders: `places.py` (local folder map), `rows.py` (sync finished, positions, delete), `find.py` (`.grab` discovery), `follow.py` (read-only copy and disk guard), `audiomap.py` (`fpcalc` and PCM alignment), `switch.py` (120 s settle, live switch, 24 h re-check), `tidy.py` (copy cleanup), `notices.py` (notices and report counts) |
| `app/folders.py` | Whether the Plex folders can be written: the daily scan, the check at booking and at the start, the one notice and the fix to copy |
| `app/teamcat.py` | The shipped team catalog, and matching a Plex team to it |
| `app/filters.py` | The guide's filter tokens |
| `app/auth.py` | Accounts, sessions and per-user preferences |
| `app/cf_access.py` | Verifying Cloudflare Access tokens |
| `app/dbstore.py` | What counts as durable data, and the three-way merge |
| `app/portable.py` | Export and import, as one zip |
| `app/backups.py` | Snapshot jobs: schedule, retention, encryption, restore |
| `app/backingstore.py` | The two-way replica, and its database backends |
| `app/web.py` | The FastAPI app: middleware, the background loops, and mounting the routes |
| `app/routes/_shared.py` | What every route needs: the template engine, `page()`, who is asking, the Plex client |
| `app/routes/guide.py` | The grid, a program, search, channel logos |
| `app/routes/record.py` | Recording one broadcast, Plex's templates and settings, making a pass |
| `app/routes/passes.py` | The schedule, passes, rules, smart filters |
| `app/routes/account.py` | First run (with or without Plex), sign in, sign out, theme |
| `app/routes/data.py` | Export, import, backups, the backing store |
| `app/routes/settings.py` | The Plex connection, accounts, artwork, sync, alert destinations, the recorder, guide sources, playlists and channels |
| `app/routes/tv_settings.py` | The settings the apps read and change |
| `app/routes/art.py` | Pictures for recordings and programs |
| `app/routes/notices.py`, `report.py`, `update.py` | Notices, issue reports, and update checks |
| `app/routes/ai.py`, `aiterm.py`, `adrecon.py` | AI services and ad-check settings, the admin terminal, and fingerprint settings |
| `app/routes/tv.py` | What a television client reads, pairing one, live viewing, the video itself, and the Home page |

`dbstore.py`, `portable.py`, `backups.py` and `backingstore.py` are explained
in [Your data](DATA.md), including why the guide is never copied.

`passes.py` is where the value is. If you read one file, read that one.

### CouchElephant DVR

The product name for CouchElephant's own recorder, set up under **Settings,
Recording**. The code calls it the recorder.

Off unless a recordings folder exists (`/recordings` in Docker). Nothing in it
runs otherwise, and no page offers it. With no Plex it is the only recorder,
and finished recordings are filed in `library/` inside that folder
(`app/library.py`) with the folder layout and names the Plex move uses.

It records from an HDHomeRun or emulator by HTTP, and from a playlist stream
through `app/streamfeed.py`, which reads the stream itself and hands ffmpeg the
bytes. A dead stream is retried with growing waits.

A recording is two files made by two workers, on purpose. A thread copies the
tuner's HTTP stream to `broadcast.ts` untouched. A separate ffmpeg process is
fed that file as it grows and writes an HLS **event** playlist: one that only
grows and never drops a segment, which is the property that lets a player
start at the beginning of something still being recorded. Nothing decodes the
broadcast file, so a converter that falls behind or dies cannot damage the
recording; it is started again from the first byte.

`recorder.tick()` runs every five seconds from `web.py` and is the whole state
machine: start what is due, stop what is over, restart a dead converter,
close live viewing nobody is watching. A row left `recording` by a process
that died is settled on the next tick from what is on disk. `handover.tick()`
moves one finished recording at a time in its own thread, because a copy to a
network disk takes minutes. It deletes nothing until Plex lists the file.

Live sessions are rows of `kind 'live'`. A `Job` with a `source` is a second
size of a channel already on: no capture of its own, its `Converter` reads the
source's broadcast file from its current end. `_end_live` keeps a source that
still has followers (`_kept`, hidden from the idle close) and ends it with the
last of them; `_make_room` and the 12-hour limit end a source and its
followers together, and `_ended_why` keeps the reason for ten minutes so a
player's keepalive can say it. `start_live` refuses at once (`NoTunerForLive`)
when the boxes, read fresh, have no free tuner left after our own captures
still connecting. The apps' multiview (`clients/apple`, `Shared/Multiview*.swift`)
is built from these generic pieces. The server has no multiview stream route;
it only stores saved layouts (`/api/tv/multiview/layouts`).

`folders.py` warns before that copy can fail. Plex makes a show's folder as
its own user, and CouchElephant, another user (or root squashed over NFS),
may not be able to write it. Setup and then once a day it reads the owner, group and mode of every show
and season folder under the library roots (root over NFS counts as squashed to
nobody unless a real write has shown otherwise). It writes nothing there: a
file in every folder would change each folder's time and make Plex rescan. Only
the folder one recording goes into gets the real test, a file made and removed:
when it is booked, when it starts, and when its copy fails. All of it runs on
worker threads with a time budget, never on the recorder loop or a request. All of it is one notice, `folder_blocked`, kept
up to date and cleared when the folders are fixed: a warning until a recording
is stuck behind it, red and pushed once one is. It never changes permissions.

`passes.already_handled` asks the recorder first, so a broadcast it holds is
not also booked in Plex. `recorder.book` is keyed by slot as well as by
airing, so a generic "NFL Football" slot the guide later names stays one
recording and takes the name.

The suite runs all of it against `tests/fake_tuner.py`, an HDHomeRun over real
HTTP, and `tests/fake_ffmpeg.py`, which keeps the one promise the recorder
relies on: grow a playlist while stdin is open, close it when stdin closes.

### Plex recordings (`app/plexrec/`)

When Plex is connected and **Default DVR** is **Plex DVR** (Mode 1,
`plexrec.mode() == 1`), `app/plexrec/` lets CouchElephant list and play Plex
DVR recordings alongside its own, without ever writing to Plex's folders. In
Mode 2 (CouchElephant records), it stays off and raises only `plex_dvr_rules`
if Plex still holds its own recording subscriptions. In Mode 3 (no Plex), none
of it runs.

The core design constraint is **strictly read-only access to Plex folders**:
nothing in `app/plexrec/` creates, renames, moves, deletes, or locks any file
inside a Plex library or `.grab` folder. Plex API calls are reads plus
`set_position` (after switching to the final file) and `delete_item` (only when
a user explicitly deletes a recording through Plex). CouchElephant never streams
video from Plex.

- **Isolation via `recorded_by`.** Plex recordings are rows in `recordings`
  with `recorded_by = 'plex'` (CouchElephant's own rows use `'couchelephant'`).
  Every CouchElephant DVR path (`recorder`, `handover`, `library`, `overtime`,
  `tv` live join, booking overlap queries) filters on
  `recorded_by = 'couchelephant'` so a Plex row never acquires a tuner, never
  hands over to Plex, and never has `os.remove` called on `plex_path`.
- **Folder map (`places.py`).** Maps each Plex library `Location` to a local
  directory by the longest matching path tail under the library mount (never
  guessing when two tails match), and verifies read access (`os.listdir`).
- **Grab discovery and read-only copy (`rows.py`, `find.py`, `follow.py`).**
  `plexrec.tick()` (5 s) and `plexrec.slow_tick()` (60 s) turn `inprogress`
  grabs into `recordings` rows, discover growing `.ts` / MPEG-TS files under
  `.grab` by `part_file`, start time, MPEG-TS metadata and byte rate, and tail
  them read-only (`O_RDONLY`, share-delete on Windows, re-open per tick on
  network mounts) into `{recordings}/{uid}/broadcast.ts`. `follow.room_ok`
  checks free disk space before and during copies so Plex's recording and
  CouchElephant's recordings always come first.
- **Sound alignment and live switch (`audiomap.py`, `switch.py`).** Once
  Plex's final library file stays unchanged for 120 seconds, `switch.settle`
  switches directly if the first and last megabytes match the copy, or queues
  `switch.Mapper` to align the copy and final file using chromaprint `fpcalc`
  fingerprints, numpy Hamming matching, and 8 kHz PCM cross-correlation. Trusted
  maps shift ad breaks, bump `source_epoch`, flip `state` to `'in_plex'`, and
  deliver a `switch` payload to active viewers on their next `/position` post;
  untrusted maps hold the copy (`plex_switch_state = 'held'`) and expose
  `cut_playlist` for **Plex's cut version**. Switched rows are re-checked for
  24 hours for late Plex rewrites or commercial removal.
- **Cleanup and notices (`tidy.py`, `notices.py`).** `tidy` removes copies
  after `plexrec_copy_idle_minutes` (or after the 24-hour re-check window when
  Plex commercial removal is enabled), cleans held rows after 14 days or when
  **Plex's cut version** is played, keeps canceled grabs for
  `plexrec_cancel_keep_hours`, removes orphan folders daily, and stops copies
  cleanly if the server leaves Mode 1. `notices.sweep` manages the six
  `plexrec_*` notices and lifetime `plexrec_counts` for issue reports.

## The database

Two files, on purpose. The guide cache can be rebuilt from its sources at any time;
accounts cannot. Keeping them apart means a destructive fix to one can never
take the other with it.

### `couchelephant.db`

| Table | What it is |
| --- | --- |
| `settings` | Key and value. Everything configurable |
| `channels` | One row per channel, with its logo and network, the language read from its programs (`language`) and the one you chose (`language_override`) |
| `programs` | One row per program, with genres and team tags |
| `airings` | **One row per broadcast.** The same game appears several times |
| `teams` | Every team seen in the guide, kept after it stops playing. `in_guide` says which are on this week. **The id is not stable, see below** |
| `passes` | Our rules: a team, a program or a smart filter, with an optional source limit and a `channels_per_game` choice. `uid` names one on any machine; `id` does not |
| `pass_actions` | Every decision a pass made, including the ones it declined. Trimmed to 60 days |
| `our_grabs` | Broadcasts we booked, and what booked them. Trimmed to 60 days |
| `favorite_channels` | The channels starred for the whole house |
| `recordings` | Every recording CouchElephant's recorder made or is making, plus followed Plex DVR recordings (`recorded_by = 'plex'`) |
| `plex_hidden` | Plex grabs or library items removed only from CouchElephant so scans do not recreate them |
| `ad_breaks` | Where the ads are in a recording |
| `tv_devices` | Paired phones and televisions, with their hashed keys |
| `tuner_boxes` | HDHomeRun boxes and emulators, and one row for each playlist |
| `guide_sources` | Each place a guide comes from: Plex, SiliconDust's HDHomeRun guide, an XMLTV file or link, or Schedules Direct |
| `guide_channels` | The channels of a non-Plex guide, which tuner channels link to |
| `playlists`, `playlist_channels` | M3U playlists and their entries |
| `channel_genres`, `channels_fts`, `programs_fts` | Indexes for browsing and searching the guide, rebuilt from it |
| `sd_days`, `sd_programs`, `sd_images` | What was read from Schedules Direct |
| `expectations` | What a pass is still waiting for, see below |
| `multiview_layouts` | Saved household multiview layouts |
| `ai_providers`, `ai_usage_daily` | Configured AI services and their daily token use |
| `ad_recon_signatures`, `ad_recon_feedback`, `ad_recon_outbox` | Commercial fingerprints, what skips and rewinds said about breaks, and what waits to be shared |
| `report_queue`, `report_sent` | Issue reports waiting to send, and how many went today |
| `plex_subscriptions` | Mirror of Plex's own rules |
| `plex_grabs` | Mirror of Plex's own scheduled recordings |
| `sync_log` | One row per sync, with what Plex's guide looked like at the time |
| `notices` | Something wrong that you need to know about. One row per condition |
| `destinations` | Where alerts go. One row per channel, each with its own list of events. `uid` names one on any machine; `id` does not |
| `notify_state` | What each destination has already been told. **A row existing is the whole repeat-suppression mechanism** |
| `sync_shadow` | What the backing store and this database agreed on last time |
| `backup_jobs` | Snapshot jobs, and how each one last went |

The distinction between `programs` and `airings` is the whole project. A
program is a thing; an airing is one broadcast of it, on one channel, at one
time. Plex conflates the two when it schedules, and that is the bug.

### `auth.db`

`users`, `sessions`, `email_map` and `prefs`. Passwords are scrypt hashed with
a per-user salt. Session tokens are stored hashed, so a copy of the file grants
no logins.

## Migrations

`db.py` holds a `MIGRATIONS` list of `(table, column, declaration)`. On start,
any column not already present is added.

`CREATE TABLE IF NOT EXISTS` does nothing to a table that already exists, so a
new column in the schema string alone would never appear on an existing
install. The list is the mechanism, not a convenience.

## The sync loop

A background task started at boot. Each guide source (Plex, the HDHomeRun
guide, an XMLTV file or link, or Schedules Direct) is a row in `guide_sources` with its own interval, and `guides.run_due`
runs the ones that are due, one at a time, and refreshes playlists that are
due. An XMLTV source reads its file, writes guide channels, programs and
airings, and the linker then ties each tuner channel to a guide channel. With
no Plex, the Plex steps below are skipped. In a Plex house they are:

1. Discover the EPG provider and its Shows, Sports and Movies sections. These
   are per DVR and per server, so they are discovered rather than configured.
2. Pull channels, then each section's programs and airings.
3. Enrich sports programs one at a time to get their team tags. A bulk
   listing returns genres but **not** teams; only the per-program metadata
   has them. Most sport in a guide is not a game, and Plex has no teams for a
   phone-in or a highlights show, so every attempt is dated in
   `programs.teams_tried_at`. A row that came back empty is asked again a day
   later, not an hour later, and never written off: a game can reach the guide
   before Plex tags it.
4. Cache any channel logo that is missing, changed, or older than 30 days.
5. Mirror Plex's own subscriptions and scheduled recordings.
6. Trim pass history older than 60 days.
7. Check that Plex is keeping its own guide up to date, and raise or clear the
   notices that follow. See [Health notices](#health-notices).
8. Check that every recording a pass booked still matches what the pass says,
   and put right the ones that do not. See [Bookings drift](#bookings-drift).
9. Run every enabled pass.

Between 2 and 3 (right after the guide is pulled) the language of each channel
is read from its programs. See [Channels per game](#channels-per-game).

Then sleep for the configured interval. The sync icon in the header runs one
immediately.

## Channels per game

`passes.group_by_game` is the one definition of a game: one program guid, or
two guids with the same two teams kicking off within 90 minutes (`SAME_GAME_WINDOW`),
because two networks list one game under two guids. In modes `one` and `preferred` only (never `any`, and never in dedupe), a later guid of the same teams up to 6 hours (`LANGUAGE_WINDOW`) after is also the same game when ALL of these hold: its airings are not flagged premiere, every language involved is known, and it airs in a language the game lacks (languages counted from airings within 6 hours of the guid's first). So a delayed English broadcast joins the live Spanish one, while a doubleheader, in any mix of languages, keeps both games. The priority is never lose a real game, then never book other-language in `one`, then tidy grouping. Stand-ins and repairs read the game through `passes.game_containing`, the same grouping the pass run uses. A pass's `channels_per_game`
decides how many airings of each such group it books (`passes.choose_airings`):

| Value | Books |
| --- | --- |
| `one` (default) | One airing, chosen as `choose_airing` always did: the live broadcast, else the earliest. |
| `preferred` | One airing per channel whose language is the `preferred_language` setting (a channel with no known language is not one). If the game is on no such channel, one airing as in `one`, so the game is never lost. |
| `any` | One airing per channel. |

DRM airings and the pass's network and channel limits are applied first, in every
mode. The extra channels are the ones airing within `SAME_GAME_WINDOW` of the
first choice, so a replay on another channel the next day is not booked.

What follows from the mode:

- **Already booked** (`passes.already_handled`) is asked per game in `one`, and
  per channel in the other two, so a booked NBC airing does not stop the
  Telemundo one. The fallback in `preferred` is asked per game.
- **Cleanup** (`passes.dedupe_games`) runs first on every pass run, and what it
  cancels depends on the mode: `one` keeps one booking per game, `preferred`
  cancels bookings on channels outside the preferred language (and always keeps
  one), `any` cancels nothing across channels. In every mode two bookings of one
  game on one channel collapse to one. Switching a pass back to `one` is how its extra
  bookings go. The cancel path and the log line are the same ones `one` always used.
- **Repair** (`sync._would_choose`, `sync._covered_elsewhere`) keeps each booking
  on its own channel in the modes that book several, so a moved broadcast is
  never repaired onto the other channel's booking.
- **A game under way.** The pass run also reads airings that began up to 6 hours
  ago, so a game whose first airing has started is still one game with the
  later airing, and `already_handled` sees what is being recorded (ours or
  Plex's `inprogress`). Only airings that have not started are chosen from. In
  `one`, the later airing is booked only when nothing of the game is being
  recorded (a pass made mid-game, say). Cleanup lists started bookings too, keeps
  one that is in progress, and never cancels it.
- A pass that books more than one channel cannot be a Plex rule, so creating
  one always makes a CouchElephant pass.
- `POST /api/channels-preview` runs the same choosing over the guide horizon
  (`passes.plan`, `passes.peak_overlap`) and reports recordings and the most
  at once, against the tuner count when the tuner can be asked.

### Channel language

Plex's guide has no language field (not on the list items, not on the full
metadata). `app/language.py` counts common function words of en, es, fr, pt, de
and it in the program DESCRIPTIONS a channel carries, folding accents. Titles
are left out because they are mostly names ("Los Angeles Kings at Las Vegas
Golden Knights"), and words that turn up in names (los, la, de, del, le, di, da,
do) are not in the lists. It answers `None` unless there are at least 40 words,
the winner has at least 10 hits and 8% of all words, and it beats the runner-up
by 2 to 1. `sync.detect_languages` runs it after each guide pull on a sample in a
fixed order (air time, then guide id) and writes `channels.language`. A channel
it cannot call keeps what it had, and a language already found is only replaced
by a verdict that beats the runner-up 4 to 1, so a borderline channel cannot flip
between syncs and have its bookings made and canceled with it.
`channels.language_override` is the person's choice and is never written by a
sync. In `preferred` mode a channel with neither (unknown) is not an extra
channel; it only counts for the one-airing fallback and for `one`.

## Nothing here is regional

Networks, genres, content ratings and channel lists all come from your own
guide with `SELECT DISTINCT`, never from a list shipped in this repository. The
network of a channel is whatever Plex puts in parentheses, so `(NBC)` and
`(BBC One)` parse alike.

A recording template is identified by Plex's `type` (4 is one broadcast; 2 is a
series or league; 15 is a team), never by the words in its title. Plex
localizes those titles, and reading the English out of them broke the app's one
job for anyone whose server is not in English.

Times, dates, day names and the first day of the week are formatted by the
browser from the viewer's own locale. Where the server has to render a time it
writes a 24-hour form and marks it with `<time data-ts>` for the page to
correct.

Text matching folds case through `ulower()`, a Unicode-aware `lower()`
registered on every connection, because SQLite's own folding stops at Z.

## Rendering

`base.html` holds the header, the tab bar, and the shared program panel. The
stylesheet is `static/css/app.css` and the shared page behavior is
`static/js/app.js`; both are versioned by `asset_v`. Every color in the app
comes from one token block at the top of the stylesheet, so a theme is a swap
of that block and nothing else.

The program panel lives in `base.html` rather than on the guide, because the
guide, the schedule, the calendar and a pass all open the same thing.

`_settings.html` renders the settings window, and is used both by the overlay
the gear opens and by `/settings` as a whole page. One file, so the two cannot
drift.


## Health notices

CouchElephant can only choose from the airings Plex offers it. When Plex stops
refreshing its guide nothing here breaks: passes keep running, syncs keep
succeeding, and the guide gets a day shorter every day until the game you
wanted is past the end of it. Nothing errors. You find out the evening the
recording does not happen.

So `health.py` watches Plex rather than watching us, and it asks Plex what it
intends rather than assuming:

- `GET /butler` gives the real interval of Plex's guide refresh, and whether it
  is switched on at all. **That response is not wrapped in a MediaContainer**,
  unlike everything else Plex serves. Unwrapping it the usual way returns an
  empty dict, which reads as "Plex has no scheduled tasks" and is a lie a check
  would act on. `Plex._get_root` exists for that one endpoint.
- `GET /livetv/dvrs` gives `refreshedAt`, when Plex last actually did it.
- The furthest airing we hold is the consequence: it is what runs out.

Four conditions raise a notice. The refresh task being switched off, the guide
not having refreshed within twice its own interval, the guide reaching less
than three days ahead, and Plex not being reachable at all. A daily task that
slipped one day is late rather than broken, and complaining about it would
train you to ignore the badge.

Both readings are written onto every `sync_log` row, so a guide that has
stopped moving is visible the next day rather than the week after.

A notice is raised by a check and cleared by the same check passing. There is
no dismiss, by design: a health warning you can click away is one you will
click away. `first_seen` survives every re-raise, because the question you ask
on finding a stale guide is "since when", and a problem that comes back after
being fixed starts its age again.

It shows as a badge on the sync button rather than a fourth icon in the header.
A guide that has stopped moving is a sync problem, and it belongs on the
control you would reach for anyway. The badge is its own button: reading what
is wrong must not start a sync.


## Bookings drift

A pass books a game once and then stops looking at it. `passes.already_handled`
asks "is this game covered right now" and never "is that booking still right",
which is correct for booking and wrong for everything after it.

That cost a real recording here. A team pass booked a game, the pass's settings
were changed two hours later, and the booking kept the settings it was made
with. Nothing errored. The pass ran, the recording existed, and the game was cut
off at the scheduled end.

So every sync re-reads each future booking from Plex and compares it against the
pass as it stands now. Four things have to be true, and the last two are the
ones a settings check would miss:

1. Plex still holds the subscription.
2. Plex has actually scheduled a recording against it. A subscription whose
   settings all read correctly, with no grab behind it, looks healthy from every
   angle except the one that matters.
3. Every setting the pass carries matches Plex's copy.
4. The pin still names the airing the pass chose. The guide can move a game
   after it was booked, and a stale pin hands the choice back to Plex.

A real difference is repaired, and there are two ways to do that.

**A settings difference is changed on the booking Plex already holds.**
`PUT /media/subscriptions/<key>?prefs[...]` is a partial update: the settings
change, settings not sent keep their values, the pin is untouched, and whatever
was scheduled stays scheduled. Only the settings that actually differ are sent,
which matters because `compare` answers `unchecked` for anything Plex did not
report, so the changed set can only hold settings the server already knows.
There is no cancel, so there is no gap, so none of the timing below applies: a
padding change made minutes before kickoff lands.

**A pin difference is booked again**: cancel, then create from what the pass
says now. Delete before create, because creating first would leave two
subscriptions if the delete then failed and Plex would record the game twice.
`lineupChannel` and `startTimeslot` name which broadcast this is rather than
describe the recording, and nothing has established that Plex will move a
booking onto a different broadcast in place. A subscription Plex has lost, or
one it has scheduled nothing against, is booked again for the same reason:
there is nothing there to edit.

An edit that succeeds and leaves nothing scheduled would be worse than no edit,
so the recording is checked afterwards, and anything less than success falls
through to booking again.

### Refusing to invent a difference

This is the hard half, and `verify.same` is where it lives. Plex answers
`oneShot` as the string `true` to the `1` we sent. It returns numbers as strings
on one payload and ints on another. It omits a setting rather than reporting it
empty.

A comparison that read any of those as drift would cancel and re-book the same
recording on every sync, for ever, against a live DVR. So values are compared as
numbers first, then as booleans, then as text, and a setting Plex did not report
is `unchecked` rather than different. Not knowing is not the same as
disagreeing, and only the second is grounds for canceling a recording.

The same rule covers Plex being unreachable. `Plex.subscription_state` answers
`gone` only for a definite 404; a timeout or a 500 is `unknown`, and nothing is
touched. Reading a network blip as "the recording is gone" would cancel and
re-book every booking on the server at once.

### The booking is read by its broadcast, not only by its id

A guide refresh mints new airing ids for broadcasts that have not changed at
all: same channel, same time, new id. One game here collected nine ids over
three weeks. A booking read only by the id it stored drops out of this check
the first time that happens, quietly, and every later change to its pass misses
it. So the airing is looked up by id first and by the broadcast second, and a
repair re-books from whichever id the guide holds now.

### When the guide moves the broadcast

A guide refresh re-times a game and renumbers its airings, so the airing a
booking names can simply stop existing. Doing nothing was the old answer, and
it left a subscription pinned to a slot nothing airs in, for ever, while the
game itself went unrecorded. A live DVR was found holding exactly that on
2026-09-13, after one NFL game shifted from 7:00 PM to 7:15 PM.

Four things can be true and only one of them is leave it alone:

1. **Plex still has a recording against the booking.** Plex knows more about
   its own schedule than we do, and a guide that has merely shrunk must never
   read as permission to cancel. Nothing is touched.
2. **Another booking of ours already covers the game.** This one is a duplicate
   rather than a gap, so it is canceled and nothing replaces it.
3. **The guide still carries the game, at a new time or on a new channel.** The
   booking is moved onto the broadcast the pass would choose today, by the
   pass's own rules, so a pass limited to one network is not re-pointed onto a
   channel it was told to stay off. The old `our_grabs` row goes with it,
   because the new booking carries a new airing id and a row naming the old one
   would be checked for ever against an airing that is never coming back.
4. **The guide has dropped the program and Plex has nothing scheduled.** The
   subscription can never match anything again, so it is canceled.

Every one of those is written into the pass history, and a re-point obeys the
same timing guard as any other repair.

### When it runs

Every sync, and **also the moment a pass is saved**. Saving used to book new
games and nothing else, so a recording already on the DVR kept the settings it
was made with until the next sync. A padding change made an hour before kickoff
would reach Plex after the game had started, or never, because by then it is
too close to re-book safely. The save refreshes the copy of Plex's schedule
first, so a recording booked minutes ago is not read as one Plex has scheduled
nothing for.

The pass itself is saved whatever Plex is doing. A server that cannot be
reached for a moment must not fail the save, and the next sync carries the
change to the DVR.

### When it will not repair

Repair has a moment in the middle with nothing scheduled, so it needs room. It
runs only when the broadcast is more than two sync intervals away, and never
inside half an hour whatever the interval, so a re-book that fails still has a
later sync to put it right. Drift found closer than that raises a notice instead
of being fixed: wrong padding on a game you are recording beats no recording of
it.

A repair that worked is not a notice. It is written to `pass_actions` as a
`repaired` row carrying what changed, and counted in the sync line. Only what is
still wrong belongs on the badge.


## Team ids are not stable

Plex renumbers its team ids every time it refreshes the guide. Measured on a
live server: one refresh moved the Kansas City Chiefs from 236 to 245 and the
Seattle Seahawks from 132 to 244, on the same game, with the same program
guid.

**The name is the identity. The id is a handle into whatever guide Plex is
holding right now.** The original design had this backwards, and a pass that
followed the old number silently matched nothing from then on. Matching nothing
is not an error. It looks exactly like a team with no games this week.

Two things follow, and both are needed:

- `resolve_team_passes` runs on every sync, not only when the id is NULL, and
  repoints a pass at whatever id Plex uses today. Only teams currently
  `in_guide` may win it: after a renumber the old row and the new one both sit
  in `teams` under the same name, and picking whichever came back last would be
  a coin toss.
- `candidate_airings` matches on the id **or** the name. This is not belt and
  braces. `programs.teams` is enriched once and then preserved, so a cached
  program keeps the old ids long after Plex has moved on. Repointing the pass
  to the new id while the cache still holds the old one finds *nothing*:
  verified live, a pass repointed to 245 matched 0 airings against a cache
  still saying 236. Each half covers the other's gap.

### Two folds, and only one of them may pick a recording

`teamcat.norm` drops club words, so "Real Madrid" and "Atletico Madrid" both
fold to "madrid". Five pairs in the shipped catalog do the same, among them
Cincinnati and FC Cincinnati. That is right for *finding* a team and wrong for
deciding what to record.

So there are two:

- `teamcat.norm` folds identity. Used once, to find a team in the catalog and
  to recognize it when Plex first carries it.
- `teamcat.ident` folds only spelling: case, accents, punctuation. Every word
  is kept. This is the one `candidate_airings` uses, and `db.connect` registers
  it as the SQLite function `tident`.

Both share `_fold`, and two details in it are the difference between working
outside Latin script and not:

- The separator pass keeps anything **Unicode** calls alphanumeric, not
  `a-z0-9`. An `[^a-z0-9]` filter does not narrow a Cyrillic, Greek, Japanese,
  Hebrew or Arabic name, it deletes it. Every such team then arrived at the
  same empty key, and an empty key is not a miss.
- A combining mark comes off **only when the letter it sits on is ASCII**.
  Beyond Latin a mark carries meaning: the Japanese dakuten is the difference
  between KA and GA, so stripping it turns the Hanshin Tigers into a word that
  is not "tigers". Hebrew niqqud and Arabic harakat are the same mistake. What
  survives is recomposed with NFC, because a bare combining mark is not
  alphanumeric and the separator pass would drop it straight back out.

Every lookup keyed on a fold refuses an empty key rather than looking it up.
`teamcat.find` used to answer VfB Stuttgart for any name written in Cyrillic or
Japanese, because the alias "VFB" folds to nothing once club words are stripped
and so claimed that key. That is the fail-open shape: a miss that comes back
looking like a hit.

The gap between the two spellings is closed at the source rather than papered
over at the match. When `resolve_team_passes` repoints a pass it also adopts
Plex's own spelling of the team, so a pass made from the catalog stops
carrying a name the guide has never used. After that the pass and the guide
agree word for word.

Because the failure is silent by nature, `check_team_passes` raises a notice
when an enabled team pass can find no game anywhere in the guide. A team out of
season trips it too, which is the right trade: being told a pass is idle is
cheap, and finding out in October that it has been idle since August is not.

## Looking past the end of the guide

`app/sources/` holds the outside providers: `tvmaze.py` (announced series, no
key), `thesportsdb.py` (published league schedules) and `tmdb.py` (films,
optional key). They return `Announcement` records and never book anything.

`app/expectations.py` is what a pass is still waiting for. `store` writes them,
`promote` binds one to a real guide airing once it appears, `sweep_misses`
reports a date the guide reached past without a match, and `render_when` shows
a date at exactly the precision the source gave it.

`stand_in_candidates` covers the one case `promote` cannot: a game the guide
carries under a generic name, like a regional "NFL Football" with no teams.
When a kickoff has a time and a generic slot of the same league sits within 15
minutes of it, `passes.choose_stand_in` books that slot, marking the booking
with `our_grabs.expectation_id`. Two such slots at one kickoff are two games,
so neither is booked. `sync._settle_stand_in` moves the booking onto the named
listing once `promote` binds the game, so Plex gets the real title. The one
exception is a slot Plex is already recording too close to kickoff to book
again: only our record is re-pointed there.

The `expectations` table is deliberately separate from `programs` and
`airings`. Those are read by every query in the app, and invented rows in them
would mean auditing all of those queries, forever, for a flag they could forget.

## Issue reports

A person can send the owner a report from the web app, the Apple apps or the
Android apps. Only
the owner can read it.

- **Sealed.** `app/reportbuild.py` builds the report as JSON, gzips it and
  seals it (`app/sealing.py`, a libsodium sealed box: X25519 and
  XSalsa20-Poly1305, a fresh ephemeral key each time) to the public key in
  `app/reportconfig.py`. The private key is not in this repository or any
  app. Over 900,000 sealed bytes, the oldest log lines go first.
- **Scrubbed first.** `app/reportscrub.py` runs on every string before
  sealing. Settings go in only when named in `SETTINGS_ALLOW`, never as
  "all settings". The stored values of secret settings are removed wherever
  they appear, then patterns catch anything shaped like a token, key,
  cookie, bearer header or JWT. Addresses on private ranges are masked to
  their shape (range, port, scheme), and host names are hashed.
- **The server's part.** `app/logring.py` keeps the last 5,000 log records
  in memory, so there is a log to send even with no log file. The server
  part adds the version, uptime, tuner and recorder state, passes, recent
  failures and disk space.
- **Where it goes.** `app/reportsend.py` writes one document to Firestore
  over its REST API, in the owner's project. The web app, the server and
  the Android apps write to `beamflash-ce-reports-open`. The Apple apps write to
  `beamflash-ce-reports`, which enforces App Check. The document fields are
  in [API.md](API.md).
- **Rules.** `firestore.rules` allows create only, with exactly the
  document's fields and types. Nobody can read, list, change or delete. The
  owner reads with an admin key, which skips the rules.
  `tests/firestore_rules/` tests them in the emulator.
- **Queue and limits.** A send that fails is stored sealed in
  `report_queue` (20 at most, oldest out) and tried every 15 minutes. At
  most 10 reports a day leave one install. `keyId` says which public key
  sealed a report, so the owner can change keys later.
- **Consent.** Nothing is sent until someone agrees once
  (`report_consent`). The web dialog shows what a report holds before the
  first send.

## Large guide indexing and sliding window

Large IPTV playlists can carry tens of thousands of channels, so the guide avoids
full-table scans, `OFFSET` paging, and loading the whole guide into client memory.

- **Materialized indexes.** `app/guides/index.py` maintains precomputed `channels`
  columns (`source_kind`, `playlist_id`, `group_title`, `active`, `shown`,
  `is_favorite`, `vcn_major`, `vcn_minor`), curated 11-bit genre masks on
  `programs` and `airings`, the 24-hour `channel_genres` lookup table, partial
  browse indexes aligned with each filter path, `channels_fts` (`trigram`), and
  `programs_fts` (`unicode61 remove_diacritics 2`).
- **2D bounded sliding window.** Both the web guide (`app/static/js/guide.js`) and
  the Apple TV and iOS client (`PagedGuideModel`) fetch 60-channel keyset pages
  in 6-hour time chunks and keep at most 180 channels by 12 hours (two chunks) in
  memory, evicting the opposite edge as the user scrolls so low-RAM TV hardware
  stays bounded. Horizontal fetches pass at most 60 `vcns` per request.
- **Jump and split search.** Jumping to a channel outside the active filter
  temporarily switches to `All` without overwriting the saved filter and shows a
  restore pill. Search splits into `Channels` and `Programs` tabs (`scope=filtered`
  or `all`) while keeping recordings unscoped.
