# Your data, and getting it back

Most of what CouchElephant holds is a cache. The guide, the channels and the
teams come from your guide sources, and in a Plex house Plex's own schedule
comes from your server. They rebuild by themselves. None of it is worth
protecting.

What cannot be rebuilt is what you decided:

| | |
| --- | --- |
| Passes | teams, programs, smart filters, their source limits, keep rules and Plex settings |
| Recordings you booked | with Plex or with CouchElephant DVR, and which pass booked each one |
| Channel artwork | the images you supplied, and the files themselves |
| Channel languages | the language you set by hand on a channel |
| Favorite channels | the channels you starred, one list for the whole house |
| Settings | server address, timezone, sync interval, preview mode |
| Accounts | local users, their preferences, and Cloudflare identities |
| Multiview layouts | the saved household layouts |
| Notifications | where notifications go, and which events each one carries |

Your tuners, guide sources, playlists, AI services and channel links are not in an
export or a database copy. A scheduled backup that includes the database files
holds them too, and restoring it brings them back. Recordings that a pass booked
with CouchElephant DVR are not carried: the pass books them again.

Three ways to protect it, under **Settings, Backup**. They guard
against different accidents, so having more than one is not redundant.

| | Saves you from |
| --- | --- |
| **Export and import** | moving to another machine, or keeping a copy by hand |
| **Scheduled backups** | a change you regret |
| **Database copy** | losing the machine |

A live replica does not save you from a mistake. It faithfully copies the
mistake. That is what scheduled backups are for.

## Export and import

**Settings, Backup, Export & import.** One file, downloaded in
your browser.

It is an ordinary zip, and what is inside is readable JSON on purpose:

```
couchelephant.json      the stores, and what made the file
logos/41.1.png          the channel artwork you supplied
```

A backup only its own program can read is not much of a backup, and being able
to look at what you are about to restore is worth more than a clever format.

**Passwords and keys are left out unless you ask (Include passwords and keys).** The Plex token, the Cloudflare AUD, the
database copy passwords, the TMDB and TheSportsDB keys, and the Discord webhook and Telegram or Notifiarr key on
each notification are all credentials, and an export is a file that ends up
in an email. A Discord webhook URL in particular is a bearer credential: whoever
holds it can post into your channel. Tick the box if you are moving to a new
machine and want them to come too. The hashed account passwords are in the
file either way, so keep it private.

A notification without its password or key still travels, carrying its name, its kind and
its event list, so a restore shows you what to paste back in rather than losing
the fact that you wanted notifications at all. Channel artwork travels by file name; the
other install puts it in its own logo folder.

Importing offers two ways in:

- **Merge**, the default. Everything in the file is written; anything else here
  is left alone.
- **Replace everything (do not merge).** What the file does not carry is removed, so the result is exactly
  what was exported.

Either way it tells you what is in the file before writing anything.

## Scheduled backups

**Settings, Backup, Scheduled backups.** A job says what to keep, where to
put it, how often, and how many to keep.

Each run writes one zip: the export, plus the database files themselves if you
ask. The database copies use SQLite's own online backup, so a scheduled backup taken
while a sync is writing is a database rather than a torn page.

**Retention only ever removes that job's own archives**, matched on its filename
prefix, so two jobs writing to one folder cannot delete each other's work.

**Encryption is optional and off by default.** Set a passphrase and the zip is
AES-256, which 7-Zip, Keka and WinRAR can all open. The passphrase is stored,
because an unattended run needs it, and never handed back by the API. Type
`off` to remove one.

Restoring (**Restore a backup**, after **List backups**) reads the archive list from whichever folder you point at, including
one written by an install you no longer have. Before it writes anything it
takes a copy of what is here now, into `before-restore/`.

## Database copy

**Settings, Backup, Database copy.** Point CouchElephant at another
database and it keeps that database and this one in step, both ways.

| Backend | Needs |
| --- | --- |
| SQLite file | nothing. A path this container can see: a NAS share, a synced folder |
| PostgreSQL | host, database, user, password |
| MySQL or MariaDB | host, database, user, password |

Every backend stores the same shape, one table per store:

```sql
couchelephant_<store>(k TEXT PRIMARY KEY, data TEXT)
```

`data` is the record as JSON. A column per field was tried elsewhere and
collided with reserved column names; a blob dodges that and keeps types.

The local SQLite is always the working store. The external database is a
durable replica, synced on demand (**Sync now**) or on a timer (**Sync every**). The code calls this a reconcile. There is deliberately no
"remote primary" mode: it would be a network hop per query and buy nothing.

### How both directions can be right

A two-way sync that only compares here with there cannot tell a new row from a
deleted one. So each store keeps a **shadow**: what both sides looked like at
the last reconcile, as a hash per record. Comparing against it separates a real
local change from a real remote one.

| Local | Remote | Since the shadow | What happens |
| --- | --- | --- | --- |
| edited | untouched | local only | pushed |
| untouched | edited | remote only | pulled |
| deleted | untouched | local only | deleted there |
| untouched | deleted | remote only | deleted here |
| edited | deleted | both | **the edit wins** |
| edited | edited | both | the later timestamp wins, local on a tie |

An edit beats a delete on purpose. Losing an edit loses work. Losing a delete
costs one more click.

### Restoring is a pull, never a sync

**Settings, Backup, Database copy, Restore from the copy.**

An ordinary reconcile would be wrong here. Restoring onto an empty machine, the
merge reads every missing row as a local delete and erases the very copy you
are restoring from. So a restore writes locally only, then rewrites the shadow
to match what it pulled. The next ordinary reconcile is then a clean no-op,
which is what proves the shadow was rewritten.

### Five rules, each of them a bug somewhere else first

1. **A failed read raises. It never returns a short set.** A merge that reads an
   empty remote against a populated shadow concludes the remote deleted
   everything, and obeys. One transient error is enough to lose the lot.
2. **A key must mean the same row on any machine.** `passes.id` is an
   autoincrement, so passes carry a `uid` and recordings carry `pass_uid`. An
   import relinks them to whatever row numbers this machine happens to use.
3. **Nothing the sync writes is itself synced.** Its own status line used to be
   a durable setting, so every run found one changed record and pushed it,
   for ever.
4. **The guide is never copied.** It is an output. A restore that resurrected a
   stale program would be worse than one that left it empty.
5. **What a notification has already been told is not copied either.** A
   notification travels; `notify_state` does not. It describes one install's
   conversation with one channel, and carrying it would either replay every old
   alert on the new machine or silence the next real one.

## Things a pass is still waiting for

`expectations` holds what a pass wants that the guide has not reached: a series
announced for next spring, a team's published season. Each row carries a
`precision` of `time`, `day`, `month` or `year`, which says how much of its date
is real. A league publishes a kickoff. An announcement often gives only a month,
and showing that as a midnight would be a broadcast time nobody published.

They are deliberately not rows in `programs` and `airings`. Those are read by
every query in the app, and invented rows in them would mean auditing all of
those queries, forever, for a flag they could forget.

A row that a stand-in booking holds (`our_grabs.expectation_id`) is booked,
not waiting. The schedule shows it with the matchup from this row, and
`/api/expectations` leaves it out.

A row is tied to its pass. Delete or disable the pass and its plans stop
showing and stop being reported missing, because they belong to something
nobody follows any more.

Rebuilt rather than exported. The sources are asked again on the next sync, the
same way the guide rebuilds from Plex.

## Guide sources, playlists and channels

Added so a house can run with no Plex. The guide itself rebuilds from your
sources. **The sources and playlists themselves are not in an export or a
two-way database copy** (multiview layouts, listed below, are): after a move,
add them again under Settings, Channel sources. A scheduled backup that includes the
database files does carry them. Without "Include passwords and keys", it blanks a
playlist's address and headers, an XMLTV address, and a Schedules Direct
login in the copy. Channel numbers and keep rules are in the database files
only, too.

| Table | What it holds |
| --- | --- |
| `guide_sources` | Where a guide comes from. `kind` is `plex`, `xmltv`, `sd` or `hdhomerun` (SiliconDust's own guide, no settings); `settings` is that kind's own JSON (an XMLTV `location`, `hours` and `offset_hours`; an SD login and lineups); `enabled`, `last_ok_at`, `last_error`, `next_run_at`. A Plex house has one `plex` row. The location and the SD login are secrets |
| `guide_channels` | The channels a source lists: `source_id`, `ext_id`, `name`, `callsign`, `number_hint`, `logo_url`, and `lineup_id` (SD), and `stale` (XMLTV: the file dropped it, only a hand-set link keeps the row; rules never link to it). A tuner channel links to at most one |
| `playlists` | An M3U playlist, which is a tuner: `location` (a secret), `hours`, `max_streams`, `user_agent`, `headers` (JSON, a secret), `number_start`, `number_from_name`, `ignore_tvg_chno`, `numbers_applied` (the mode the numbers were last handed out in, so a change renumbers once), `enabled`, `last_ok_at`, `last_error` |
| `playlist_channels` | One entry of a playlist: `ext_key`, `name`, `tvg_id`, `tvg_name`, `group_title`, `logo_url`, `url` (a secret), `number`, the given `vcn`, `user_number` (your own), `number_clash`, `position` (its place in the playlist file, which "ignore numbers" counts in), `enabled`. A playlist of more than 500 entries starts with `enabled = 0` |
| `sd_days` | Schedules Direct: the md5 of each station-day held, so an unchanged one is not fetched again |
| `sd_programs` | Schedules Direct: the md5 of each program held, and `picture_due` |
| `sd_images` | Schedules Direct: the picture files kept on this server |
| `multiview_layouts` | Saved household multiview layouts: `name` (unique case-insensitively), `channels` (JSON array of channel numbers), `focus`, optional `featured`, `created_at`, `updated_at` |

New columns on existing tables:

| Column | Meaning |
| --- | --- |
| `programs.source_id` | The guide source a program came from. Null is Plex |
| `channels.guide_source_id` | The same, for a channel |
| `channels.guide_channel_id`, `guide_link_by` | The guide channel it is linked to, and which rule or `user` linked it. `user` also covers a chosen No guide |
| `channels.user_number`, `hidden`, `prefer` | What you set in Settings, Guide, Channels: your number, hidden from the guide, and which tuner kind goes first (`hdhr`, `iptv` or empty) |
| `channels.made_by` | `m3u` when a playlist made the row |
| `playlist_channels.user_number` | Your number for an entry. It lives on the entry so it survives the channel row moving |
| `recordings.library_path`, `filed_at` | Where a finished recording was filed in the library folder, and when |
| `recordings.watched_through_at` | When a recording was watched to the end |
| `recordings.live_height`, `live_source` | A live session's size (lines high; `NULL` is the broadcast's own), and the live row whose capture it reads (`NULL`: its own). A row with a `live_source` holds no tuner |
| `passes.keep`, `keep_n` | The keep rule: `all`, `last_n` or `days_after_watched`, and N |

## Plex recordings (Mode 1)

When Plex makes the recordings (Mode 1), followed Plex rows share the
`recordings` table (`recorded_by = 'plex'`) alongside a small hide table. Like
the guide cache, these rows and `plex_hidden` are local runtime state rather
than exported or replicated by the two-way database copy. The seven Mode 1
settings (`plexrec_*`) are stored in `settings`.

| Table | What it holds |
| --- | --- |
| `plex_hidden` | Plex grabs (`grab:<id>`) and library items (`item:<ratingKey>`) removed from CouchElephant while leaving them in Plex (`key`, `hidden_at`) |

New columns added for Plex recordings:

| Column | Meaning |
| --- | --- |
| `recordings.recorded_by` | `'couchelephant'` (default) or `'plex'` |
| `recordings.plex_grab_id`, `plex_section` | The Plex grab id and library section key |
| `recordings.plex_src_path`, `plex_copy_state` | Path of the growing `.grab` file and copy state (`looking`, `waiting`, `copying`, `complete`, `no_room`, `incomplete`, `off`) |
| `recordings.plex_final_path`, `plex_final_stat` | Local path to Plex's saved library file and its last observed `{size, mtime, since}` JSON |
| `recordings.plex_map`, `plex_switch_state`, `plex_switched_at` | Sound-alignment segment map JSON, switch state (`mapping`, `ready`, `held`), and switch timestamp |
| `recordings.plex_map_tries`, `plex_map_next_at` | Retry count and next retry timestamp when a map is held |
| `recordings.plex_seen_at`, `plex_pos_read_at` | When the grab was first seen, and when Plex's `viewOffset` was last read |
| `recordings.plex_gone`, `plex_gone_at` | `'deleted'` or `'canceled'` and when Plex removed or canceled it |
| `recordings.plex_cut_uid` | Separate uid used to serve **Plex's cut version** on held rows without mixing segments or resume state |
| `recordings.source_epoch` | Increments when a row switches to Plex's final file or updates after a late rewrite; carried in playlist URLs (`?e=`) and `/position` updates |
| `plex_grabs.guid`, `part_file` | Program guid and in-progress `Part.file` reported by Plex, used to match `.grab` files and final items |

## Large guide indexes and lookup tables

Materialized columns, lookup tables, and indexes live in the guide cache and
rebuild automatically on startup or guide sync:

| Column or table | What it holds |
| --- | --- |
| `programs.genre_mask`, `airings.genre_mask` | 11-bit curated genre mask computed from program genres, section, and type |
| `channels.source_kind`, `playlist_id`, `group_title`, `active`, `shown`, `is_favorite`, `vcn_major`, `vcn_minor` | Materialized channel filter and numeric sort fields maintained on sync and channel edits |
| `channel_genres` | `WITHOUT ROWID` lookup table keyed by `(genre_bit, vcn_major, vcn_minor, channel_vcn)` for channels airing a curated genre in the next 24 hours |
| `channels_fts` | FTS5 `trigram` external-content index over `channels` (`vcn`, `call_sign`, `title`, `network`, `group_title`) |
| `programs_fts` | FTS5 `unicode61 remove_diacritics 2` external-content index over `programs` (`title`, `grandparent_title`, `summary`) |

Nine indexes accelerate keyset pagination, metadata counts, call-sign prefix lookup, and airing window fetches: `idx_channels_shown_order`, `idx_channels_source_order`, `idx_channels_group_order`, `idx_channels_all_group_order`, `idx_channels_fav_order`, `idx_channels_meta_counts`, `idx_channels_callsign_lower`, `idx_airings_ch_window`, and `idx_airings_ends_at`.

## What is not covered

AI service keys and commercial fingerprints are not in an export or the
database copy.

Recordings themselves. Those are files in your recordings folder or your Plex
library, and nothing here reads or writes your media. Back up that folder
with your own tools.
