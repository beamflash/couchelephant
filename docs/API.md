# HTTP API

Everything the browser does, it does through these. There is no separate
public API and no versioning: this is one app talking to itself, written down
so you can drive it from a script if you want to.

With sign-in on, every path needs a session except the sign-in and first-run
screens, `/healthz`, static files, `/api/tv/hello` and the two pairing calls. A
paired device's key, or an `/hlsk/` pass for one recording, also gets in. An unauthenticated call to anything under `/api/` gets `401` with a
JSON body rather than a redirect. A signed-in account without the `admin`
role gets `403` on settings, accounts, backups, the database copy, and
export/import. See [AUTH.md](AUTH.md).

## Guide

| | |
| --- | --- |
| `GET /api/grid` | A window of the guide. `start`, `end`, `choffset`, `chlimit`, and `tab` (`favorites`, `news` or `sports`; left out means all), `since` (where the guide on screen begins: a tab picks its channels once, from there on, so paging stays steady) `vcns` (more time for rows already drawn: only those channels come back), `channel`, `sports`, and `f` and `x` (filters to include and exclude). Returns channels (each with `favorite`) and airings for that window |
| `GET /api/program?airing_id=` | One program: every airing of it, which is live, the teams, and **why** it is being recorded if it is |
| `GET /api/facets` | Counts for the secondary filter panel: kinds, genres and teams (omits the unbounded channels section). Lazy-loaded on the web guide when clicking **Filters** |
| `GET /api/notices` | What is wrong with Plex right now, and how long it has been wrong |
| `GET /partial/airings` | Search result rows, for infinite scroll |
| `GET /logo/{vcn}` | A channel logo. Yours if you supplied one, otherwise the guide's, otherwise a blank |

## Recording

| | |
| --- | --- |
| `GET /api/record/options?airing_id=` | What Plex offers for this program, read from its own template, plus the networks and channels a rule could be limited to |
| `POST /api/record` | Schedule a broadcast. `airing_id`, `template`, `settings` (JSON), `networks` (JSON), `channels` (JSON), and `recorder`: `plex` or `couchelephant`. Left out, `recorder` is the default setting |
| `POST /api/record/cancel` | Cancel something we booked, with either recorder. `airing_id` |
| `POST /api/pass` | Follow a team straight from the program panel. `team_id`. Runs the passes at once, so the next game is booked now rather than at the next sync |

`POST /api/record` refuses while preview mode is on, and says so.

`POST /api/record/manual` records a channel from one time to another, for a
channel with no guide. Form fields `vcn`, `starts_at`, `stops_at` (moments) and
`title`. It refuses while preview mode is on, for a start more than 30 days
ahead, for a span over 12 hours, for a time already gone, and for a channel
Plex guides. `409` when the same booking exists. `POST /api/tv/record/manual`
takes the same fields for a paired app.


When CouchElephant records one broadcast itself (`POST /api/record` with
`recorder=couchelephant` on a one-shot choice, and `POST /api/tv/record` with
`scope=one`), the answer can carry `warning`: a sentence saying the Plex folder
the recording goes into cannot be written by CouchElephant, which folder, and
the command to run on the machine that holds the library. The booking is made
either way. The check waits at most a few seconds for the disk and leaves
`warning` out if it does not answer.

`GET /api/record/options` also answers `recorder`: whether CouchElephant's own
recorder can run here, and which recorder a new booking starts with.
`POST /api/rules` and `POST /api/rules/{id}` take the same `recorder` field,
and each pass in `GET /api/rules` carries it.

### Channels per game

A pass (`team` or `smart`, never `series`) says how many airings of one game it
books with `channels_per_game`: `one` (the default, and what every pass made
before 1.5.35 has), `preferred` (every channel carrying the game in the
`preferred_language` setting, or one airing when none does) or `any` (every
channel carrying it). Sent on `POST /api/rules`, `POST /api/rules/{id}` and
`POST /api/tv/passes/create`, and on `POST /api/tv/passes/{id}`; left out on an
edit it means unchanged. Every pass in `GET /api/rules` and in
`GET /api/tv/recordings` (`passes`) carries it. Any other value, or a value
other than `one` on a series pass, answers `400`.

| | |
| --- | --- |
| `POST /api/channels-preview` | What the choice would cost, before it is saved. `channels_per_game` (`preferred` or `any`), then either `rule_id` (a pass that exists) or `kind` with `team_id` or `team`, or `kind` `smart` with `filter`; optional `networks` and `channels` (JSON lists). Answers `recordings` and `recordings_one` over the next `days` (30), `peak` and `peak_one` (the most at once), `tuners` (the tuner count, or null when it cannot be asked), `over_tuners`, and `message`, a sentence to show |

## Guide sources, playlists and channels

All of these need an administrator, except the two pictures (`/api/tv/art/...`),
which any signed-in person or paired device may read. A failure is `{ok: false, error}`.

| | |
| --- | --- |
| `GET /api/guide-sources` | Every guide source |
| `POST /api/guide-sources` | Add one. `kind` is `xmltv` (the default; with `name`, `location`, `hours` 1 to 168, `offset_hours` -24 to 24). The guide is read first, and a guide that cannot be read is not saved. `kind=hdhomerun` takes nothing else and adds SiliconDust's guide, once, when a tuner gives its key. `kind=sd` (with `username`, `password`) adds a Schedules Direct source (unavailable in public demo mode or when `SD_ENABLED` is false) |
| `POST /api/guide-sources/{id}` | Change `name`, `enabled`, and for XMLTV `hours`, `offset_hours`, `location` (blank keeps the one held). Plex cannot be turned off here |
| `POST /api/guide-sources/{id}/refresh` | Read it now. `409` while another read runs |
| `GET /api/guide-sources/{id}/remove-preview` | What removing it would take with it |
| `DELETE /api/guide-sources/{id}` | Remove it. Needs `confirm=1`. A recording on the air is not stopped, and finished ones stay |
| `GET /api/guide-channels` | Guide channels a tuner channel can link to. `q`, `limit` |
| `GET /api/channels` | Channels with their number, hidden, preferred kind, clash and guide link. `q`, `limit` (up to 500), `offset` |
| `POST /api/channels/{vcn}` | `number` (like 7 or 7.1), `hidden`, `favorite`, `prefer` (`hdhr`, `iptv` or empty), `guide_channel_id` (an id, `none` for No guide, blank for automatic) |
| `POST /api/prefer-kind` | `kind`: which tuner kind goes first when two carry a channel |
| `GET /api/playlists` | Every playlist. Never a stream link |
| `POST /api/playlists` | Add one: `name`, `location`, `hours` (1 to 168, 24), `max_streams` (1 to 16, 1), `user_agent`, `headers`, `live_buffer_seconds` (0 to 30, 10), `number_start`, `number_from_name`, `ignore_tvg_chno` (`1` ignores the playlist's own numbers and counts up from `number_start`, which is then required). It is read first; answers `entries` and `big` (more than 500 entries: every channel starts off) |
| `POST /api/playlists/{id}` | Change any of those, and `enabled`. A new `location` is tried first, and nothing is saved if it fails. `clear_headers` drops the headers. With `ignore_tvg_chno` on, `tvg-chno`, `channel-number` and numbers in names are ignored: the enabled channels count up from `number_start` in playlist order, skipping numbers other sources hold. A channel keeps its number on later refreshes; a new one goes after the highest number this run handed out, so a removed channel's number is never handed on; your own number for a channel always wins. Turning it on or off, or changing `number_start` while on, renumbers once |
| `POST /api/playlists/{id}/refresh` | Read it now |
| `GET /api/playlists/{id}/groups` | The groups with their counts. With `group` (blank for none) and `q`, the channels in one, up to 200 |
| `POST /api/playlists/{id}/groups` | Turn a `group`, or one `entry`, on or off with `enabled`. Numbers are given again |
| `GET /api/playlists/{id}/remove-preview` and `DELETE /api/playlists/{id}` | As for a guide source. Needs `confirm=1` |
| `GET /api/tv/art/sd/{program_id}` | A Schedules Direct picture kept on this server. `404` when there is none |
| `GET /api/tv/art/{key}` | Art for a recording (`key` is its uid): the picture kept with it, else one from the library, else a drawn title card |
| `GET /api/guide-progress` | Where each guide source is in a pull, in words and never a location. Administrators only |

### Schedules Direct

Disabled in public demo mode (or if `SD_ENABLED` in `app/guides/sd.py` is false), where each of these answers
`{ok: false, error: "Schedules Direct is not available in this version. Use XMLTV."}`.

| | |
| --- | --- |
| `POST /api/sd/signin` | `username`, `password`. Replace a stopped login. The old stop lifts only after the new login works |
| `GET /api/sd/lineups` | The lineups on the account and their slots |
| `POST /api/sd/headends` | `country` (three letters), `postal`. Lineups found there. Cached ten minutes |
| `PUT /api/sd/lineups/{lineup_id}` | Add a lineup. Up to 4 lineups, 6 adds a day |
| `DELETE /api/sd/lineups/{lineup_id}` | Remove a lineup |

## Television clients and live viewing

What the Apple TV and iPhone apps read, and the web app's **Home** tab and
Recorded list.

| | |
| --- | --- |
| `GET /api/tv/hello` | Open. Who this server is (`id` is the install id, the same as in its Bonjour record), and whether a client must pair first |
| `GET /api/connect.svg` | Administrators only once sign-in is on. A QR code of `couchelephant://connect?url=<address>`, the address a phone on the home network can reach. With Allow access from outside your home network on, the address is `https://` and the link ends `&fp=<fingerprint>`, the server's key (SHA-256 of the public key, base64url). 409 with `detail` when there is none |
| `POST /api/tv/pair` | Open. A client asks to be let in. `name`. Answers a six-letter `code` to show and a `secret` to poll with |
| `POST /api/tv/pair/poll` | Open. `secret`. Answers `approved`, and the client's `key` exactly once |
| `GET /api/tv/schedule` | Paired device. `offset`, `limit`, `start`, `end`. The schedule the web Agenda and Calendar draw: bookings and failed ones, with `more` for paging |
| `GET /api/tv/expectations` | Paired device. What every pass is still waiting for, with `when` worded at the guide's precision |
| `GET /api/tv/recordings/<id>/stream` | Paired device. The playlist address to play from, asked for when play starts. With sign-in on it is `/hlsk/<pass>/<uid>/master.m3u8`, a pass for one recording (24 hours, signed with a server secret kept outside the database, ends when the device is deleted or re-keyed), for a TV that fetches the stream itself over AirPlay; the segments inherit the pass from the path. `cut=1` returns Plex's cut version when one is held |
| `GET /api/tv/devices` | Administrators. Paired televisions, and codes waiting |
| `POST /api/tv/devices/approve` | Administrators. `code`. Lets that television in |
| `POST /api/tv/devices/{id}/delete` | Administrators. Locks that television out |
| `GET /api/tv/home` | Three lists: `live_now` (recording now, by either recorder), `recent`, `on_now` |
| `GET /api/tv/recordings/{id}` | One recording. Asking also has its viewing copy made again if it was tidied away |
| `GET /api/tv/recordings/{id}/breaks` | Where the ads are, for a Skip button. Ask again every half minute while `growing` is true |
| `GET /api/tv/recordings/{id}/previews` | The small pictures along a recording or a live channel, for the preview over a scrub bar: `every` (seconds between pictures, 10), `count` (made so far), `done`, and `url` with `{n}` for picture n, which is at n times `every` seconds of player time. Ask again every 20 seconds or so until `done` |
| `GET /api/tv/recordings/{id}/previews/{n}.jpg` | One picture, 320 pixels wide. 404 while it is not made yet: show the time alone. Never made on the request |
| `GET /api/tv/recordings/{id}/now` | The guide program on screen at `seconds` into a recording or a live channel. For a live session (`kind` `live`), and for a recording a live tune joined when asked with `live=1`, the answer also has `scrub`, what the bottom bar draws: the program's own window, where the player is in it, and which slices the live copy holds. It comes from the copy itself (each segment's write time), not from the session's start, so it stays right after the copy restarts from the broadcast's end or the tuner stalls. Ask again every 10 seconds so `captured` keeps growing, and at once when the position passes `duration` or goes below 0. Every field but the epoch ones is seconds from the program's start. `fallback` (bool): the guide has no program, so the window is the time on the channel (`begins_at` the oldest captured picture, `ends_at` the newest, and it grows). `title`. `begins_at`, `ends_at` (epoch seconds), `duration`. `position`: where `seconds` is. `captured`: `[[start, end], ...]`, the unbroken slices the copy holds, clipped to the program. `player_captured`: the same slices in player time, one to one with `captured`; program position = `captured[i][0] + (t - player_captured[i][0])`, and the player seeks to `player_captured[i][0] + (p - captured[i][0])`. A hole means the tuner sent nothing there; the copy has no hole, so player time is continuous across it. `player_offset`: program seconds at player time 0 by the newest slice, a single-number shortcut when there is one slice. `started_at`: epoch at player time 0 by the newest slice. `live_edge`: the newest captured second. Past a program's end, asking with the new `seconds` returns the next program with its own window. The web, iPad, iPhone and Apple TV players all draw their own bar from `scrub`. Example: `{"fallback": false, "title": "News at Ten", "begins_at": 1800000000, "ends_at": 1800001800, "duration": 1800, "position": 540, "player_offset": 480, "started_at": 1799999520, "captured": [[480.0, 520.0], [540.0, 600.0]], "player_captured": [[0.0, 40.0], [40.0, 100.0]], "live_edge": 600.0}` |
| `POST /api/tv/recordings/{id}/position` | `seconds`. Where the player is. Also the "somebody is watching" signal that holds back the move to Plex. Optional `epoch` form field (defaults to `-1`): for Plex rows, maps `seconds` from that epoch to the current one and returns `{"ok": true, "switch": {"epoch": n, "position": q, "removed_break": bool, "banner": "..."}}` when a newer epoch is active. Sending `cut=1` or `uid=<cut_uid>` marks a held cut version as played without storing a resume position. Optional `event` tells commercial fingerprints about a skip or a rewind |
| `POST /api/tv/live/{vcn}` | Watch a channel now. Joins a recording of that channel if there is one (at the recording's own size), or a live session of it at the same size, so no second tuner is used. `height` (240 to 1080) asks for a smaller copy: it rounds up to 360, 540 or 720, and above 720 is full size, as is no `height`. A second size of a channel already on follows that session's capture and takes no tuner. `409 {"ok": false, "no_tuner": true, "error": "No free tuner for 41.1. Every tuner is in use."}` at once when no tuner is free and nothing can be joined; `409 {"ok": false, "no_tuner": false, "error": "This server is already making N live channels. Remove a tile first."}` past the `live_copies_max` setting (a join never counts); `400` for a bad `height` or a channel that cannot be watched. A recording in the answer carries `height` (lines high, `null` for full size). An optional `token` (any text of the app's own, new for each start) names the start so it can be taken back with `/api/tv/live/cancel`; a start canceled before it answered says `410 {"ok": false, "error": "That start was canceled."}` |
| `POST /api/tv/live/cancel` | The player left before the start it named with `token` played. The session that start made ends at once, or as soon as the start finishes when it is still under way (a cancel is remembered for two minutes). A session another player joined is never ended by it, and a start that only joined something is left alone. Always `{ok: true}`; an older server answers `404` or refuses it, which an app can ignore |
| `POST /api/tv/live/{id}/stop` | The player closed. Gives the tuner back at once. A session other sizes follow keeps its capture for them and ends with the last of them |
| `POST /api/tv/live/{id}/keepalive` | Still watching. Form `paused` (`1` or `0`). A session whose last keepalive said `paused=0` is closed after a minute of silence and its tuner given back. One that said `paused=1`, or never said, is held for the pause limit (`live_pause_minutes`, 30), unless another channel needs the tuner. `404` once it has ended (also for a session stopped while other sizes still follow it: its capture runs on for them, under their sessions in `/api/tv/tuners`), with the server's reason as `error` for ten minutes: "Ended: a recording of {title} needed this tuner.", "Ended: nobody was watching it." or "Ended: live TV stops after 12 hours."; after that, or for a session the player stopped itself, "That session has ended." |
| `POST /api/tv/live/{id}/record` | Record the broadcast currently airing on that live session's channel using CouchElephant's recorder, taking over the active capture on the same tuner without interrupting the viewer. Answers `{ok: true, airing}` on success, or `{ok: false, error}` (`400`, `404`, `409`) if the channel has no guide data, is encrypted, is already recording, or the recorder is off |
| `GET /api/tv/multiview/layouts` | Every saved household multiview layout, newest `updated_at` first: `{ok: true, layouts: [{id, name, channels: [{number, name, missing?}], focus, featured, updated_at}]}` |
| `POST /api/tv/multiview/layouts` | Save a named multiview layout: form `name` (1 to 40 characters, unique case-insensitively), `channels` (JSON array of 2 to 9 channel numbers), `focus`, optional `featured`, and optional `replace=1` to overwrite an existing name. Answers `409 {ok: false, exists: true, error}` on name collision without `replace=1`, and caps the house at 30 layouts |
| `POST /api/tv/multiview/layouts/{id}/rename` | Rename a saved multiview layout (`name` form field). Answers `409` on name collision and `404` when gone |
| `POST /api/tv/multiview/layouts/{id}/delete` | Delete a saved multiview layout. Answers `404` when gone |
| `GET /api/tv/tuners`, `POST /api/tv/tuners`, `POST /api/tv/tuners/{id}`, `DELETE /api/tv/tuners/{id}` | HDHomeRun boxes: list with what each tuner does, add by `address`, turn on or off with `enabled`, set `live_buffer_seconds` (0 to 30, 0), remove. Administrators change them. A playlist is changed under Playlists instead. Each `ours` tuner line names the `session` (the row id, as a string), its `vcn` and its `kind` (`live` or `recording`). `feeds` is the `live_copies_max` setting when it is 1 to 8, else `null`. With `channels=1` it adds `free_by_channel`, `{vcn: free tuners on the boxes that carry it}`, from one status read of every box |
| `GET /api/tv/guide/meta` | Filter bar setup for `source` (`all`, `antenna`, `m3u:<id>`): `version`, `guide_start`, `guide_end`, `favorites_count`, `total_channels`, `sources`, `curated_genres`, `groups` (IPTV groups capped at 250 for `all` or 500 for one playlist), and `groups_truncated` |
| `GET /api/tv/guide/groups` | Search IPTV `group_title` values for large playlists: `source`, `q`, `limit` (1 to 500, default 100). Answers `groups`, `total`, and `truncated` |
| `GET /api/tv/guide` | Keyset-paginated grid when any pagination or filter parameter (`paged`, `limit`, `cursor`, `direction`, `anchor`, `vcns`, `start`, `source`, `category`, `category_kind`, `favorites`) is passed: `limit` (1 to 100, default 60), `cursor` (`vcn_major:vcn_minor:vcn`), `direction` (`after`, `before`, `around`), `anchor`, `vcns` (comma-separated, max 60 VCNs for horizontal time-chunk fetches; `400` above 60), `start`, `hours` (1 to 24, default 6), `source`, `category`, `category_kind` (`genre` or `group`), `favorites` (`0` or `1`), `f`, `x`, `tab`. Answers `applied_filter` (including `fallback_applied`), `prev_cursor`, `next_cursor`, `has_prev`, `has_next`, `guide_start`, `guide_end`, and `channels`. Without those parameters, falls back to the legacy unpaged window capped at 500 channels (favorites and Antenna first) |
| `GET /api/tv/guide/jump` | Jump directly to `vcn` (also checks `<n>.1` when no dot is given; `404` if not shown). Without `vcn`, `position` (`top`, `q1`, `half`, `q3`, `bottom`) or `fraction` (0 to 1) jumps that far down the filtered list. Takes `source`, `category`, `category_kind`, `favorites`, `start`, `hours` (default 6), `limit` (default 60), `f`, `x`. Answers `target_vcn`, `filter_cleared`, `cleared_reason`, and `window` centered around the channel, temporarily clearing active filters if the channel is outside them |
| `GET /api/tv/guide/search` | Split `Channels \| Programs` search: `q`, `source`, `category`, `category_kind`, `favorites`, `scope` (`filtered` or `all`, default `filtered`), `ch_limit`, `ch_offset`, `prog_limit`, `prog_offset` (1 to 100, default 50). Answers `default_tab` (`channels` or `programs`), `channels_count`, `programs_count`, `recordings_count`, `programs_total`, `channels_has_more`, `programs_has_more`, `channels` (with `on_now`), `airings`, and `recordings` (unscoped across all recordings) |
| `GET /api/tv/search?q=` | Legacy guide search: `airings` whose title, show, description or channel match, soonest first, then `recordings` whose title matches. `limit` caps the airings (60), and `tab` narrows airings and recordings. Uses FTS5 for queries of 3 or more characters |
| `GET /api/tv/guide/facets` | The `/api/facets` counts, for paired apps |
| `GET /api/tv/device/can-delete` and `POST` | A paired device reads or sets its own Allow delete (`allow`). With sign-in on, only a signed-in administrator may change it |
| `GET /api/tv/favorites` | The favorite channels, one list for the whole house |
| `POST /api/tv/favorites/add` | `vcn`. Star a channel. Answers the list. `404` for a channel not in the guide |
| `POST /api/tv/favorites/remove` | `vcn`. Take the star off. Answers the list |
| `GET /api/tv/program?airing_id=` | One broadcast: summary, whether it is on now, whether it records, and what "every one of these" can mean for it (its series, or its teams) |
| `POST /api/tv/record` | Record from a television, always with CouchElephant's recorder. `airing_id`, and `scope`: `one` (this broadcast; the answer can carry `warning`, see above), `series`, or `team` with `team_id` |
| `GET /api/tv/record/options` | What "Record every episode" or "Record every <team> game" can be set to before the pass is made. `airing_id`, `scope` (`series` or `team`), `team_id`. The web's `/api/record/options` answer with only Plex's recurring choices left, `pick` (the index of the one asked for), and the recorder default `couchelephant` wherever it can run |
| `POST /api/tv/record/all` | Make that pass with the chosen options, through the web's own `/api/record`. `airing_id`, `template` (an index from the options), `settings` (JSON), `networks` and `channels` (JSON lists), `recorder` |
| `GET /api/tv/passes/options` | The same options for a new pass from the + button, before it is made. `kind` (`series`, `announced` or `team`), `id`, `title`. The answer has the shape of `/api/tv/record/options` |
| `GET /api/tv/passes/find?q=&tab=` | What a new pass could follow. `tab` is `season` (series and films) or `sports` (teams) |
| `POST /api/tv/passes/new` | Start a pass from the + button. `kind`, `title`, `id`. Recorded by CouchElephant where it can run |
| `POST /api/tv/passes/create` | Make that pass. `kind`, `id`, `title`, `template`, `settings`, `networks`, `channels`, `recorder`, `channels_per_game`. A series or a team goes through the web's own `POST /api/rules` |
| `GET /api/tv/schedule/failure?airing_id=` and `POST /api/tv/schedule/retry` | Why a booking failed, and try it again now. The same answers as `/api/schedule/failure` and `/api/schedule/retry` below |
| `POST /api/tv/record/cancel` | Cancel one booking, with either recorder. `airing_id` |
| `GET /api/tv/recordings` | `upcoming`: what is set to record, each with `booked_by` and `recorder`. `recorded`: everything recorded, each with `group` and `category` (`sports`, `tv`, `movies`). `passes`: every pass and Plex rule, each with `tab` (`sports` or `season`) and `upcoming`, how many of its bookings have not started. A pass that was deleted with recordings left booked is one more row with `who` `orphan`, titled "Title (pass deleted)", `lost_id`, `upcoming` and `can_follow` |
| `POST /api/tv/passes/{id}` | Change a pass from a television. Any of `recorder`, `enabled`, `networks` (JSON), `start_minutes`, `end_minutes`, `channels_per_game`. Only what is sent is changed |
| `POST /api/tv/passes/{id}/delete` | Stop following. `who`: `ce` for a pass, `plex` for a Plex rule. `cancel_upcoming` (`1` or `0`, default `0`): `1` also cancels what the pass booked and has not started, with either recorder, and the answer has `cancelled`. Recording, finished and moved recordings are never touched. If Plex cannot cancel, nothing changes and the answer is `502` |
| `GET /api/tv/passes/lost` | Passes that were deleted with recordings left booked, one per lost pass: `lost_id`, `title`, `upcoming`, `can_follow` |
| `POST /api/tv/passes/lost/{lost_id}/cancel` | Cancel every upcoming booking of a lost pass |
| `POST /api/tv/passes/lost/{lost_id}/follow` | Follow the series again with default settings and give it those bookings. `409` for a lost team pass, which cannot be rebuilt from its games |
| `POST /api/tv/record/move` | Hand one booked broadcast to the other recorder. `airing_id`, `recorder` |
| `POST /api/tv/recordings/{id}/retry` | Give a finished recording to Plex again now, instead of waiting for the automatic try. Answers `outcome` and a `message`: `started`, `queued` (another is being copied first), `copying` (already is), `converting` (the viewing copy is still being made) or `watched` (somebody watched it a moment ago). `409` unless it is finished or moving. `GET /api/tv/recordings` gives such a row `handover_error` (the reason, in words) and `retry_in` (seconds to the automatic try) |
| `POST /api/tv/recordings/{id}/delete` | Delete for good, from Plex too. `403` unless this television's Allow delete is on. Optional `in_plex` form field (`"1"` or `"0"`): on a Plex recording, overrides the `plexrec_delete_in_plex` setting; omitted follows the setting |
| `POST /api/tv/devices/{id}/settings` | Administrators. `allow_delete` and `allow_settings` for one television. Only what is sent is changed |
| `GET /hls/{uid}/index.m3u8` | The viewing copy, as an HLS playlist. `?start=0` marks it to open at its first second, which is how a player starts a recording that is still growing from the beginning. `?e=<epoch>` checks `source_epoch` on Plex rows (or rows with `source_epoch > 0`) and returns `404` on mismatch |
| `GET /hls/{uid}/master.m3u8` | The same, as a master playlist (carries `?e=<epoch>` when present) |
| `GET /hls/{uid}/seg00000.ts` ... | Its segments (inherit `?e=<epoch>` from the playlist) |
| `GET /hlsk/{pass}/{uid}/...` | The same playlists and segments with a video pass in the path, for AirPlay |
| `GET /api/recorder/library-suggest` | TV and Movies folders read from the Plex libraries, each with `writable` and `why`. Administrators only. Nothing is saved |
| `GET /api/recorder/status` | What the Recording settings show: can it run, the tuner, the library folders and Plex libraries to choose from |
| `POST /settings/recorder` | Save the Recording settings |
| `POST /settings/plex-recordings` | Save Mode 1 Plex recordings settings (`plexrec_list`, `plexrec_copy`, `plexrec_copies_max`, `plexrec_delete_in_plex`, `plexrec_copy_idle_minutes`, `plexrec_cancel_keep_hours`, `plexrec_scan_finished`) |

With sign-in on, a paired client sends `Authorization: Bearer <key>`. The key
opens `/api/tv/` (not the device list), `/hls/` and `/logo/`, and nothing
else. It is stored hashed.

Each recording object in `/api/tv/home`, `/api/tv/recordings` and
`/api/tv/recordings/{id}` includes, among others:

- `genres`, for filters. In the `/api/tv/recordings` list also the channel's
  `source`, `channel_group` and `favorite`.
- `ads_found_by` and `ads_ai_reason`: which detector found the ad breaks, and
  why an AI check failed.
- `source_wait` and `source_note`: seconds the channel's source has sent
  nothing, and the words to show meanwhile.

- `recorded_by`: `"couchelephant"` or `"plex"`.
- `locked`: `true` when a Plex recording's file is not in a readable local
  folder (`playable` is `false` and `note` explains why).
- `delete_confirm` and `delete_in_plex_too`: confirmation text for the delete
  prompt and, when `plexrec_delete_in_plex` is off on a finished Plex
  recording, the label `"Delete in Plex too"` for the secondary delete action.
- `end_note`: `"This recording was deleted in Plex."` or
  `"Plex canceled this recording."` when Plex removed or canceled a row while a
  viewer was watching, else `null`.
- `cut_playlist`: HLS master URL (`?start=0`) for **Plex's cut version** when a
  sound map is `held`, else `null`.
- `epoch`: integer `source_epoch` (starts at `0`, increments when switching to
  Plex's final file or after a late rewrite). When `recorded_by == "plex"` or
  `epoch > 0`, `playlist` carries `?e=<epoch>`.

## Rules and passes

| | |
| --- | --- |
| `GET /api/rules` | Every rule, ours and Plex's own, with what it follows and where it may record from, and for each of ours `upcoming`, `keep`, `keep_n`, `keep_next` (what the keep rule deletes next) and `keep_all`. Lost passes come last as `who` `orphan` |
| `GET /api/rules/options` | Plex's own choices for a rule. `kind` (`team`/`series`), `team_id` or `series` |
| `POST /api/rules` | Create one. `kind` is `team`, `series` or `smart`. A team or series rule becomes a plain Plex rule only when Plex is the recorder, Plex guides the program, and there is no source limit and no `channels_per_game` (below). Every other one is a CouchElephant pass, and a smart one is always ours |
| `POST /api/rules/{id}` | Change a pass: `networks`, `channels`, `enabled`, `settings`, `channels_per_game`, `keep` (`all`, `last_n` or `days_after_watched`) with `keep_n` (1 to 3650), and for a smart pass `filter` and `name` |
| `GET /api/filter/fields` | What a smart filter can ask about: fields, the comparisons each kind accepts, the values in your guide, and how much of it carries a content rating |
| `POST /api/filter/preview` | Count what a filter would record before creating it. `filter` (JSON tree), `networks`, `channels`. Returns the count, a sample, and a warning when it is loose |
| `GET /api/rules/{id}/upcoming` | What that pass will record next, and why it chose each broadcast |
| `POST /api/plexrule/{key}/delete` | Remove one of Plex's own rules |
| `POST /passes/{id}/toggle` | Pause or resume a pass |
| `POST /passes/{id}/delete` | Remove a pass. `cancel_upcoming` as for `/api/tv/passes/{id}/delete`. Answers JSON |

## Past the end of the guide

Plex's guide reaches about twelve days. These cover the things it has not
reached, which are held as intentions and never booked: only a guide airing
carries a channel.

| | |
| --- | --- |
| `GET /api/announced?q=` | Series and films the outside sources know about, whether or not the guide has them. A separate request from `/api/series` on purpose, so a slow third party can never slow the guide search down. A source that fails is skipped rather than failing the lot |
| `POST /api/announced/follow` | Follow one of them. `source`, `source_id`, `title`. Creates an ordinary pass, so nothing special has to happen when the guide finally carries it. Following the same thing twice reuses the pass |
| `GET /api/expectations` | What every pass is still waiting for, with `when` already rendered. Rendered on the server because `precision` decides the format, and a client left to guess would show a time nobody published |

A team is never followed through here. The team picker makes that pass, and the
sync fills in its games.

## Notices

| | |
| --- | --- |
| `POST /api/notices/{code}/dismiss` | Wave off a suggestion. **Refuses any severity but `tip`.** A health problem is answered by fixing it, not by clicking it away |

## Pages

| | |
| --- | --- |
| `GET /` | The first tab: Home where CouchElephant DVR is on, the guide where it is not. With a search or a day in the address it is the guide, as it used to be |
| `GET /home` | Home: recording now, recent recordings, on now |
| `GET /guide` | The guide |
| `GET /live`, `GET /passes` | Permanent redirects, to `/home` and `/recordings`. Both pages were renamed |
| `GET /recordings` | Recorded and recording now, fetched from the API above |
| `GET /schedules` | Scheduled, Sports pass and Season pass |
| `GET /settings` | The settings window, on its own page |
| `GET /search` | Guide search results |
| `GET /partial/settings` | Just the settings window, for the gear to open in place |

## Schedule

| | |
| --- | --- |
| `GET /api/schedule` | The effective schedule on the Plex server. `offset`, `limit`, `start`, `end`. Every row says who booked it and why |
| `GET /api/schedule/failure?airing_id=` | Everything known about a booking that would not go through, with the error verbatim. `404` when none is recorded |
| `POST /api/schedule/retry` | `airing_id`. Try that booking again now, the way a sync would |
| `GET /api/teams?q=` | Teams appearing in the guide |
| `GET /api/series?q=` | Programs still to air, grouped by show |
| `GET /api/sources` | Networks and channels a rule can be limited to |

## Storage

All but the first need an administrator.

| | |
| --- | --- |
| `GET /api/tv/storage` | For the storage bar, open to anyone signed in: `show`, `used_percent`, `free`, `total`, `low`. `show` is false when the setting is off |
| `GET /api/storage` | The recordings folder, older folders, free space, whether it is writable, and the library folder |
| `GET /api/storage/biggest` | The 20 largest recordings on CouchElephant's own disk, biggest first |
| `GET /api/storage/browse?path=` | The folders inside one folder, for the folder picker |
| `POST /api/storage/recordings` | Form `folder`: where new recordings go. Blank goes back to the standard folder. In Docker a folder that is not on a mounted disk is refused |

## AI ad detection and fingerprints

Administrators only, at home only, and off in the public demo.

| | |
| --- | --- |
| `GET /api/ai/status` | The AI services, the ad-check settings and how checks are going |
| `POST /settings/ai-advanced` | Show or hide advanced settings (`show_advanced_settings`) |
| `POST /settings/ai-services/{provider}` | Save one service. `action=disconnect` removes it |
| `POST /settings/ai-services/{provider}/test`, `/models`, `/reset-usage` | Test it, refresh its model list, or reset today's token count |
| `POST /settings/ai-ads` | Save the ad-check settings (`adskip_ai_*`) |
| `POST /settings/ai-ads/backfill` | `scope`: `existing`, `failed` or `dismiss_onboard` |
| `POST /api/recordings/{id}/redetect-ads` | Check one recording again |
| `WS /ws/settings/ai-terminal` | The terminal for installing and signing in to AI command-line tools |
| `GET /api/adrecon/status` | Commercial fingerprint settings and counts |
| `POST /settings/adrecon` | `adrecon_enabled`, `adrecon_share` |
| `POST /settings/adrecon/sync`, `/clear` | Sync with the hub now, or forget the local fingerprints |

## Away from home

With **Allow access from outside your home network** on, a request from outside the home network
reaches only `/login`, `/favicon.ico`, `/api/tv/hello`, static files, paired
device routes and `/hlsk/` video links that carry a valid pass. Everything
else answers 401 (API paths) or redirects to `/login`. `/setup`, `/welcome`,
`/settings`, `/partial/settings`, `/api/away`, `/docs`, `/openapi.json` and
`/redoc` answer 404 from outside, signed in or not, and so do the admin APIs:
`/api/import`, `/api/export`, `/api/backups`, `/api/backingstore`,
`/api/update/apply`, `/api/tv/devices`, `/api/connect.svg`,
`/api/recorder/library-suggest`, `/api/playlists`, `/api/guide-sources`,
`/api/guide-channels`, `/api/sd`, `/api/library-folder`, `/api/ai`,
`/api/adrecon`, `/api/recordings` and `/ws/settings`. `/api/tv/settings`
from outside is for a paired device with its key only. A request with no `Host`
header from outside answers 400. `/api/tv/pair` and
`/api/tv/pair/poll` answer 403 "Pair this device at home first." from outside,
unless the request is HTTPS to the domain that holds a real certificate.

From outside, `POST /login` and `POST /api/tv/pair` answer **429** with a
`Retry-After` header (seconds) after repeated failures or asks, per address and,
for `/login`, per account.

A request that carries `X-Forwarded-For` or `Forwarded` from a peer that is not
under Trusted proxies is never treated as home.

The Bonjour record carries `tls=1` and `fp=<fingerprint>` while away is on,
and `tls=0` otherwise. `GET /api/tv/hello` has no new fields.

## Settings

| | |
| --- | --- |
| `POST /settings` | Server address, token, timezone, sync interval, preview mode, `preferred_language` (`en`, `es`, `fr`, `pt`, `de` or `it`; empty leaves it). `POST /welcome` and `POST /settings/plex/signin/{pin}/use` take it too, at setup |
| `POST /settings/plex/signin` | Start Sign in with Plex. `{ok, pin, code, link}`: show `code` and send the person to `link` |
| `GET /settings/plex/signin/{pin}` | Poll it. `{ok, state}` where `state` is `waiting`, `servers` (with `servers: [{name, id}]`, owned servers only, and a `detail` when the list is empty), `expired` (also for a pin this install did not start) or `error` (with `detail`: plex.tv did not answer or refused; the pin is still good, so keep polling) |
| `POST /settings/plex/signin/{pin}/use` | Form `server` (an id from the poll), optional `timezone`. Tests each address (for a local server, the `plex.direct` name then the plain `http://host:port`) and saves the first direct one that works; a relay is never saved: `{ok, detail, address}`, or `{ok: false, detail, tried}` |
| `POST /settings/test` | Check the Plex connection. Send `Accept: application/json` for `{ok, detail}` |
| `POST /settings/auth` | Sign-in mode and the Cloudflare fields. Turning sign-in off is refused while away is on |
| `POST /settings/away` | `on` is `1` or `0`. Allow access from outside your home network. Refused with the reason while any way in has no password |
| `POST /settings/away/domain` | `domain`. Saves the name and starts a Let's Encrypt order in the background. Empty drops back to the own certificate. `{ok, domain}` or `{ok: false, error}`. Needs away on |
| `GET /api/away/domain` | How the order is going: `{domain, state, say, until}`, `state` being `none`, `working`, `ok`, `error` or `waiting` |
| `GET /api/away/check` | The self-check in plain words: a list of `{name, ok, say}`, with an Encryption item |
| `POST /settings/away/account` | `username`, `password`. Turns on Local accounts and makes the first administrator, the fix for a switch with no sign-in |
| `POST /settings/away/password` | `uid`, `password`. Sets a password for an account that has none |
| `POST /settings/users` | Add an account: `username`, `password`, `role` (`user` or `admin`) |
| `POST /settings/users/{id}` | Change an account's `password` or `role` |
| `POST /settings/plex-library` | "Also send recordings to Plex": `on`, `plex_url`, `plex_token` |
| `POST /settings/app-address` | `address`: what the apps and the QR code use. Blank finds it |
| `GET /api/server-log` | The recent server log. `lines`, `download=1`. Administrators |
| `POST /settings/logos` | Re-fetch every channel logo |
| `POST /settings/channels/{vcn}/logo` | Upload your own logo for a channel. Multipart, field `logo` |
| `POST /settings/channels/{vcn}/logo/reset` | Go back to the guide's logo |
| `GET /api/channels/languages` | Every channel with its language: `language` (what it counts as: your choice, else the detected one, else the preferred language), `language_detected` and `language_override` (empty when none). Also `preferred_language` and `languages`, the list to choose from (`code`, `name` in its own language, `english`) |
| `POST /settings/channels/{vcn}/language` | Set a channel's language by hand. `language_override` is a code from `languages`, or empty to go back to the detected one. `400` for a code not on the list or a channel that does not exist |
| `GET /api/tv/settings` and `POST /api/tv/settings` | The settings the apps read and change. `values` carries `preferred_language`, and `languages` lists the choices |
| `GET /api/tv/settings/channels` | The same channel list, for the apps |
| `POST /api/tv/settings/test`, `/sync`, `/logos` | The Plex test, a guide sync and a logo refresh, for the apps |
| `POST /api/tv/settings/notify/{id}/enabled` and `/test` | Turn a notification on or off, or send it a test, for the apps |
| `POST /api/tv/settings/channels/{vcn}/language` | The same override, for the apps. Needs the right to change settings, like `POST /api/tv/settings` |
| `POST /settings/users/{id}/delete` | Remove an account |
| `POST /settings/notify/save` | Create or update a notification. `events` repeats, once per ticked event. A masked secret posted back is dropped rather than saved over the real one |
| `POST /settings/notify/{id}/test` | Send a real test message. Redirects with the verdict in `?notified=` |
| `POST /settings/notify/{id}/enabled` | Turn one destination on or off. `on` is `1` or `0` |
| `POST /settings/notify/{id}/delete` | Remove a destination, and everything it had been told |
| `POST /settings/notify/chatid` | Ask Telegram for the chat id of whoever messaged the bot |
| `POST /api/theme` | Remember the theme against the account. `theme` is `light` or `dark` |
| `POST /sync` | Run a guide sync now, and every pass with it |
| `POST /settings/announce` | `announce_on` is `1` or `0`. Announce this server on the network (Bonjour) |
| `POST /settings/sources` | `sportsdb_key`, `tmdb_key`. The two optional free keys, on a route of their own |
| `POST /settings/recorder/pause` | `on` is `1` or `0`. Stop CouchElephant's recorder starting anything new. A running recording finishes |
| `POST /settings/away/proxies` | `proxies`. Trusted proxies, the addresses of a reverse proxy or tunnel in front of the server |
| `GET /api/update` and `POST /api/update/apply` | Whether a newer version exists, and (administrators) apply it |
| `POST /api/update/check` | Look for a new version now. Administrators |

## Sign-in

| | |
| --- | --- |
| `GET`/`POST` `/welcome` | First run with Plex. Tests the Plex connection before saving anything |
| `POST /welcome/no-plex` | First run with no Plex. `timezone`, `preferred_language`. Then `POST /welcome/no-plex/find` looks for tuner boxes, `POST /api/library-folder` (`folder`) checks and keeps the library folder, and `POST /welcome/no-plex/pull` pulls the guide now |
| `GET`/`POST` `/setup` | Create the first account, when sign-in has just been turned on |
| `GET`/`POST` `/login` | Sign in |
| `POST /logout` | Sign out |

The public demo adds `GET /demo`, `POST /demo/pair` and `POST /api/tv/pair/code`
(see [demo.md](demo.md)). All three answer 404 on a normal server.

## Issue reports

A report is sealed to the owner's public key before it leaves the server, and
only the owner can open it. See "Issue reports" in [ARCHITECTURE.md](ARCHITECTURE.md).

| | |
| --- | --- |
| `GET /api/report/server` | The server's part of a report, scrubbed. Administrators and paired devices only, and from outside only with a device key. `{"ok": true, "server": {...}}`, or `"server": null` with a `note` when it timed out or failed |
| `GET /api/report/email` | The Plex account's email, to fill in the contact line. Same access as above. `{"ok": true, "email": ""}` when there is none |
| `GET /api/report/consent` | `consented` (whether reports may be sent at all) and `queued` (how many wait to be sent) |
| `POST /api/report/consent` | Agree to sending reports. Form field `agree=1` |
| `POST /api/report/send` | Build, seal and send a report. JSON: `message`, `email`, `trigger` (`kind` is `error`, `support` or `crash`, plus optional `error` and `screen`), `client` (`ua`, `screen_size`), `app_log` (up to 500 lines). Answers `sent` or `queued`, the `reportId`, and a `message` to show. `403` before consent |

`consent` and `send` are open to any signed-in person. A send that cannot
reach the owner is kept sealed and tried again every 15 minutes. At most 10
reports a day leave one install.

The document written to Firestore has exactly these fields, and the rules
refuse anything else: `reportId` (32 hex, also the document id), `sealed`
(bytes, at most 900,000), `size`, `created` (a timestamp up to 30 days old),
`source` (`web`, `ios`, `ipados`, `tvos`, `android`, `androidtv` or `server`), `appVersion`, `keyId`
and `installId` (random, made once). Nothing in it is readable without the
owner's private key.

## Health

`GET /healthz` needs no sign-in and returns whether it is configured, whether
preview mode is on, the last sync, how many airings and passes it holds, and how many channels have a
logo. The public demo answers only `ok`.
Useful as a container health check.

## Shapes

Calls under `/api/` answer JSON, except pictures, the QR code and downloads.
Success is mostly `{"ok": true, ...}`. Failure
is `{"ok": false, "error": "..."}` with a matching status code, and the error
is a sentence meant for a person, not a code.

## Backup and restore

See [Your data](DATA.md).

| | |
| --- | --- |
| `GET /api/export` | Download everything you decided, as a zip. `secrets=1` includes the Plex token and the other keys |
| `POST /api/import/inspect` | What is in an uploaded export, without writing anything. Multipart, field `file` |
| `POST /api/import` | Read an export back in. `file`, `replace`, `secrets` |
| `GET /api/backups/jobs` | Every scheduled backup job. A stored passphrase is reported as `encrypted`, never returned |
| `POST /api/backups/jobs` | Create or change one. `job_id` to change, `name`, `dest_path`, `every_hours`, `retention`, `passphrase`, `enabled`, `raw_db`, `with_secrets` |
| `POST /api/backups/jobs/{id}/run` | Run it now |
| `POST /api/backups/jobs/{id}/delete` | Remove it |
| `GET /api/backups/archives?dest=` | Archives in a folder, newest first |
| `POST /api/backups/restore` | Put one back. `dest`, `name`, `passphrase`, `replace`. Copies the current state to `before-restore/` first. When the archive holds the database files, the tuners, playlists, guide sources, AI services and channel choices come back too. `missing_links` names the playlists and guides whose link or sign-in the backup was made without. `400` while a guide refresh runs |
| `GET /api/backingstore/config` | Backends, their fields, the current settings and the last run. Passwords are masked |
| `POST /api/backingstore/config` | Save it. A masked password means "leave it alone" |
| `POST /api/backingstore/test` | Connect and touch a store |
| `POST /api/backingstore/run` | Reconcile both ways. `dry_run=1` counts without writing |
| `POST /api/backingstore/restore` | Pull everything down and write nothing back |
| `GET /api/backingstore/status` | What the last run did |
