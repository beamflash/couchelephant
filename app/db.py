"""SQLite storage. One file, WAL, no ORM.

The guide is a cache: it is re-fetched whole and upserted, so any row can be
rebuilt from Plex at any time. The tables that matter are `passes` and
`pass_actions`, because those are ours and cannot be recovered from Plex.
"""
import contextvars
import json
import logging
import os
import sqlite3
import threading
import time
import traceback
import uuid
from contextlib import contextmanager

from . import paths, teamcat

DB_PATH = paths.db_path()
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS channels (
    vcn        TEXT PRIMARY KEY,
    call_sign  TEXT,
    title      TEXT,
    identifier TEXT,
    thumb_url  TEXT,
    logo_path  TEXT,
    logo_source TEXT,
    logo_fetched_at INTEGER,
    logo_attempts INTEGER DEFAULT 0,
    source_kind TEXT NOT NULL DEFAULT 'antenna',
    playlist_id INTEGER,
    group_title TEXT,
    active      INTEGER NOT NULL DEFAULT 1,
    shown       INTEGER NOT NULL DEFAULT 1,
    is_favorite INTEGER NOT NULL DEFAULT 0,
    vcn_major   INTEGER NOT NULL DEFAULT 999999999,
    vcn_minor   INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER
);

-- The channels the household starred. One list for every device, so a star
-- on the web shows on the Apple TV.
CREATE TABLE IF NOT EXISTS favorite_channels (
    vcn      TEXT PRIMARY KEY,
    added_at INTEGER
);

-- Named multiview layouts shared across the household.
CREATE TABLE IF NOT EXISTS multiview_layouts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    channels    TEXT NOT NULL,
    focus       INTEGER NOT NULL DEFAULT 0,
    featured    INTEGER,
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);

-- One row per program. Sports games are episodes of a parent like
-- "NFL Football", so grandparent_title is the league and title is the matchup.
CREATE TABLE IF NOT EXISTS programs (
    guid                  TEXT PRIMARY KEY,
    rating_key            TEXT,
    title                 TEXT,
    grandparent_title     TEXT,
    summary               TEXT,
    type                  TEXT,
    section               TEXT,
    genres                TEXT,
    teams                 TEXT,
    thumb                 TEXT,
    art                   TEXT,
    originally_available  TEXT,
    year                  INTEGER,
    content_rating        TEXT,
    duration              INTEGER,
    -- When we last asked Plex for this row's teams, whatever the answer. A
    -- sports program that has none is most of them, and without this the
    -- row qualifies for enrichment again on every sync, forever.
    teams_tried_at        INTEGER,
    genre_mask            INTEGER NOT NULL DEFAULT 0,
    updated_at            INTEGER
);

-- One row per BROADCAST. The same game appears here several times, once per
-- channel and time. This distinction is the whole point of the project.
CREATE TABLE IF NOT EXISTS airings (
    id                 TEXT PRIMARY KEY,
    program_guid       TEXT NOT NULL,
    channel_vcn        TEXT,
    channel_call_sign  TEXT,
    channel_identifier TEXT,
    channel_title      TEXT,
    begins_at          INTEGER,
    ends_at            INTEGER,
    premiere           INTEGER DEFAULT 0,
    resolution         TEXT,
    drm                INTEGER DEFAULT 0,
    genre_mask         INTEGER NOT NULL DEFAULT 0,
    updated_at         INTEGER,
    FOREIGN KEY (program_guid) REFERENCES programs(guid)
);
CREATE INDEX IF NOT EXISTS idx_airings_begins ON airings(begins_at);
CREATE INDEX IF NOT EXISTS idx_airings_program ON airings(program_guid);
CREATE INDEX IF NOT EXISTS idx_airings_channel ON airings(channel_vcn, begins_at);
CREATE INDEX IF NOT EXISTS idx_airings_ch_window ON airings(channel_vcn, begins_at, ends_at, id);
CREATE INDEX IF NOT EXISTS idx_airings_ends_at ON airings(ends_at);

CREATE TABLE IF NOT EXISTS teams (
    id         INTEGER PRIMARY KEY,
    name       TEXT,
    -- Which league it plays in, and when it was last seen in the guide.
    -- Teams are kept once seen rather than deleted when they stop playing,
    -- so the list you pick from grows over a season instead of shrinking to
    -- whoever is on this week.
    league     TEXT,
    in_guide   INTEGER DEFAULT 0,
    last_seen  INTEGER,
    updated_at INTEGER
);

-- Mirror of what Plex itself has scheduled, so the UI can show recurring
-- ("All new episodes of X") alongside one-off recordings.
CREATE TABLE IF NOT EXISTS plex_subscriptions (
    key             TEXT PRIMARY KEY,
    title           TEXT,
    type            TEXT,
    target_section  TEXT,
    settings        TEXT,
    created_at      INTEGER,
    updated_at      INTEGER,
    owned_by_us     INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS plex_grabs (
    id            TEXT PRIMARY KEY,
    subscription  TEXT,
    status        TEXT,
    title         TEXT,
    parent_title  TEXT,
    channel_vcn   TEXT,
    begins_at     INTEGER,
    ends_at       INTEGER,
    updated_at    INTEGER
);
-- `plex_grabs` holds the WHOLE DVR schedule, not only ours, and three hot
-- questions read it: has this booking a recording, does another booking cover
-- this game, and is Plex already recording this program. Each was a full
-- scan, the last one once per airing of the program.
CREATE INDEX IF NOT EXISTS idx_grabs_sub ON plex_grabs(subscription);
CREATE INDEX IF NOT EXISTS idx_grabs_slot ON plex_grabs(channel_vcn, begins_at);

-- Ours. A pass says "follow this team"; the scheduler turns it into pinned
-- one-shot recordings on the airing we choose.
CREATE TABLE IF NOT EXISTS passes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL DEFAULT 'team',
    team_id      INTEGER,
    team_name    TEXT,
    -- A series rule follows one program rather than a team.
    series_guid  TEXT,
    series_title TEXT,
    -- Two allowlists, JSON lists. Empty or null on both means anywhere. Set
    -- either and an airing has to match one of them, which is how "only ABC,
    -- CBS and FOX" is said. Plex has no equivalent: its rules take one channel.
    networks     TEXT,
    channels     TEXT,
    -- A smart pass carries a condition tree instead of a team or a series.
    filter       TEXT,
    label        TEXT,
    -- Stable across machines, unlike `id`. This is what an export, a backing
    -- store or a restore uses to say "the same pass".
    uid          TEXT,
    enabled      INTEGER DEFAULT 1,
    -- Resolved once from the team name and kept, because the ids do not
    -- change and the free tier is rate limited.
    sportsdb_team_id   TEXT,
    sportsdb_league_id TEXT,
    -- When this pass was last asked about, whatever came back. Dated here and
    -- not inferred from the rows, because an attempt that found nothing
    -- produces no rows and would otherwise repeat on every single sync.
    sportsdb_asked_at  INTEGER,
    -- The name that was resolved, so a pass renamed under us is looked up
    -- again instead of keeping another team's ids.
    sportsdb_asked_for TEXT,
    -- Whether there was a key at the time. Adding one should show the season
    -- now rather than tomorrow.
    sportsdb_asked_with TEXT,
    -- The same three facts for a SERIES pass at TVmaze. No key column, because
    -- TVmaze needs no key, so nothing about the answer can change with one.
    tvmaze_show_id  TEXT,
    tvmaze_asked_at INTEGER,
    tvmaze_asked_for TEXT,
    created_at   INTEGER
);

-- Audit trail. Every decision is written here, including the ones we skipped
-- and why, so the UI can explain itself instead of being a black box.
CREATE TABLE IF NOT EXISTS pass_actions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    pass_id           INTEGER,
    program_guid      TEXT,
    airing_id         TEXT,
    program_title     TEXT,
    channel_vcn       TEXT,
    begins_at         INTEGER,
    action            TEXT,
    reason            TEXT,
    plex_subscription TEXT,
    dry_run           INTEGER DEFAULT 0,
    created_at        INTEGER
);
CREATE INDEX IF NOT EXISTS idx_actions_pass ON pass_actions(pass_id, created_at DESC);

-- Recordings CouchElephant created. Plex has no field saying who asked, so
-- the distinction has to be kept here.
CREATE TABLE IF NOT EXISTS our_grabs (
    airing_id    TEXT PRIMARY KEY,
    program_guid TEXT,
    title        TEXT,
    channel_vcn  TEXT,
    begins_at    INTEGER,
    source       TEXT,
    subscription TEXT,
    pass_uid     TEXT,
    created_at   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ourgrabs_guid ON our_grabs(program_guid);

CREATE TABLE IF NOT EXISTS sync_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at INTEGER,
    ended_at   INTEGER,
    ok         INTEGER,
    detail     TEXT
);

-- Something wrong that the person running this needs to know about, almost
-- always something Plex is or is not doing. A notice is raised by a check and
-- cleared by the same check passing again. It is never dismissed: a health
-- problem you can click away is a health problem you forget about.
--
-- `code` is the primary key, so a condition that keeps failing stays one row
-- with a growing age rather than a pile of duplicates. `first_seen` is the
-- answer to "how long has this been broken", which is the question you ask
-- when you find out four days late.
-- Something the user has asked for that the guide does not carry yet: a series
-- announced for next spring, a game the league has scheduled but no broadcaster
-- has claimed. It is an intention, never a booking. Only a guide airing can be
-- recorded, because only the guide knows the channel.
--
-- Deliberately not rows in `programs` and `airings`. Those are read by every
-- query in the app, and mixing invented rows into them would mean auditing all
-- of those queries, forever, for a flag they could forget.
--
-- UNIQUE is per pass, not global. Two passes waiting on the same game is two
-- passes, not a duplicate.
CREATE TABLE IF NOT EXISTS expectations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    pass_id       INTEGER NOT NULL,
    source        TEXT NOT NULL,
    source_id     TEXT NOT NULL,
    title         TEXT NOT NULL,
    subtitle      TEXT,
    network       TEXT,
    expected_at   INTEGER,
    -- How much of `expected_at` is real: time, day, month or year. A league
    -- gives a kickoff. An announcement often gives only a month. Rendering
    -- more precision than this says is inventing a fact.
    precision     TEXT NOT NULL,
    matched_guid  TEXT,
    matched_at    INTEGER,
    missed_at     INTEGER,
    -- When a sync FIRST saw the guide reach past this date, and what Plex's
    -- own guide refresh stamp was at that moment. Plex lists a game before it
    -- tags it with its teams, and a team expectation matches on teams, so the
    -- first look is always too early. These two turn "the guide got there"
    -- into "the guide got there, a day passed, and Plex had another go".
    covered_at    INTEGER,
    covered_epg_at INTEGER,
    updated_at    INTEGER,
    UNIQUE (source, source_id, pass_id)
);

-- A broadcast CouchElephant records itself, rather than asking Plex to. One
-- row from the moment it is booked until long after Plex has the file, because
-- the list of what is live and what was recorded is read from here.
--
-- `kind` is 'recording' or 'live'. A live row is somebody watching a channel
-- now: it uses the same capture and the same viewing copy, and is deleted with
-- its files the moment nobody is watching.
--
-- begins_at and ends_at are the broadcast. starts_at and stops_at are when the
-- tuner is opened and closed, which is the broadcast plus its padding.
CREATE TABLE IF NOT EXISTS recordings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    -- Names the folder on disk, and the recording to a client.
    uid           TEXT NOT NULL,
    kind          TEXT NOT NULL DEFAULT 'recording',
    -- scheduled, recording, finished, moving, in_plex, failed
    state         TEXT NOT NULL DEFAULT 'scheduled',
    error         TEXT,
    airing_id     TEXT,
    program_guid  TEXT,
    title         TEXT,
    show_title    TEXT,
    -- Kept here at booking, because the guide forgets a program once it has
    -- aired and the handover names the file after it has.
    ptype         TEXT,
    season        INTEGER,
    episode       INTEGER,
    year          INTEGER,
    -- The guide's section for it, which is how a list tells sport from the rest.
    section       TEXT,
    channel_vcn   TEXT,
    channel_title TEXT,
    begins_at     INTEGER,
    ends_at       INTEGER,
    starts_at     INTEGER,
    stops_at      INTEGER,
    started_at    INTEGER,
    ended_at      INTEGER,
    bytes         INTEGER DEFAULT 0,
    source        TEXT,
    pass_id       INTEGER,
    pass_uid      TEXT,
    expectation_id INTEGER,
    -- Where the player was, in seconds, and when a player last said it was
    -- here. The second one is what "nobody is watching" is measured from.
    position      REAL DEFAULT 0,
    watched_at    INTEGER,
    -- Set by the handover: where the file went, and what Plex calls it.
    plex_path     TEXT,
    plex_rating_key TEXT,
    -- The resume position Plex was last given, so a later change is sent too.
    plex_position REAL,
    -- Ad breaks: 1 once found from the whole file, -1 when there was no file
    -- left to read; failures and the last try, so a bad file is not read forever.
    ads_final     INTEGER DEFAULT 0,
    ads_fails     INTEGER DEFAULT 0,
    ads_tried_at  INTEGER,
    ads_ai_state  TEXT,
    ads_ai_tried_at INTEGER,
    ads_ai_error  TEXT,
    -- Why the last AI ad check failed, in plain words for the apps.
    ads_ai_reason TEXT,
    -- Sports overtime (app/overtime.py): the scoreboard's game, what it last
    -- said, the stop time before any overtime, when it was asked, and a
    -- sentence for people.
    ot_event      TEXT,
    ot_state      TEXT,
    ot_base       INTEGER,
    ot_checked_at INTEGER,
    ot_note       TEXT,
    moved_at      INTEGER,
    -- When the handover was last tried, so a failing one is not tried every
    -- five seconds.
    tried_at      INTEGER,
    created_at    INTEGER,
    updated_at    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_recordings_state ON recordings(state, starts_at);

-- Plex recordings CouchElephant was told to forget (deleted here with Plex
-- left recording). `key` names the grab or the library item.
CREATE TABLE IF NOT EXISTS plex_hidden (
    key       TEXT PRIMARY KEY,
    hidden_at INTEGER
);

-- Where the ads are in a recording, in seconds from the start of its file.
-- `final` rows come from the whole file; the others from a recording still
-- being made, and are replaced as it goes. See app/adskip.py.
CREATE TABLE IF NOT EXISTS ad_breaks (
    recording_id INTEGER NOT NULL,
    start_s      REAL NOT NULL,
    end_s        REAL NOT NULL,
    final        INTEGER DEFAULT 0,
    source       TEXT DEFAULT 'comskip'
);
CREATE INDEX IF NOT EXISTS idx_ad_breaks ON ad_breaks(recording_id, start_s);
CREATE INDEX IF NOT EXISTS idx_recordings_airing ON recordings(airing_id);

-- A television client that has been let in. With sign-in on, the app on the
-- television cannot type a password, so it shows a code and an administrator
-- types the code into Settings. Keys are stored hashed, like a session.
CREATE TABLE IF NOT EXISTS tv_devices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT,
    code        TEXT,
    poll_hash   TEXT,
    key_hash    TEXT,
    approved_at INTEGER,
    created_at  INTEGER,
    last_seen   INTEGER,
    -- What this one television may do, set per television in Settings.
    allow_delete INTEGER DEFAULT 0,
    -- With sign-in on, whether it may change Settings. Off, any one may.
    allow_settings INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS notices (
    code        TEXT PRIMARY KEY,
    severity    TEXT,
    title       TEXT,
    detail      TEXT,
    hint        TEXT,
    first_seen  INTEGER,
    last_seen   INTEGER,
    resolved_at INTEGER,
    -- Only a `tip` may ever set this. A tip is a suggestion, and asking twice
    -- is nagging. A health problem is never dismissible: one you can click
    -- away is one you forget about. `health.dismiss` is where that is kept.
    dismissed_at INTEGER
);

-- Where alerts go. A list rather than a fixed pair of settings keys, because
-- routing is the point: faults to one channel, recordings to another, a phone
-- separately. Each row carries its own event selection, so adding a channel
-- never changes what an existing one receives.
CREATE TABLE IF NOT EXISTS destinations (
    id           INTEGER PRIMARY KEY,
    -- Stable across machines, unlike `id`, and unlike `name` which the user may
    -- reuse. Rule 2 in docs/DATA.md: a key must mean the same row on any
    -- machine, which is why passes carry one too.
    uid          TEXT,
    name         TEXT NOT NULL,
    -- 'discord', 'discord_bot', 'telegram' or 'notifiarr'. The transport is
    -- chosen from this
    -- and nowhere else, so a fourth platform is one new function in notify.py.
    kind         TEXT NOT NULL,
    -- Discord's whole integration is this URL, and it is a bearer credential:
    -- anyone holding it can post to the channel. Masked in the UI, never logged.
    webhook      TEXT,
    -- The secret for the kinds that use one: Telegram's bot token, or the
    -- Notifiarr global API key. Masked, never logged.
    token        TEXT,
    -- Where the message lands, for the kinds that need it named: Telegram's
    -- chat, or the Discord channel id Notifiarr posts into. Not a secret.
    -- Telegram's is found by getUpdates rather than hunted for by hand.
    chat_id      TEXT,
    -- Comma-separated event codes. Empty means this destination is configured
    -- but has been asked to send nothing, which is not the same as disabled.
    events       TEXT NOT NULL DEFAULT '',
    -- How long a fault may stay open before it is mentioned again. 0 silences
    -- reminders without silencing the open and clear messages.
    remind_hours INTEGER NOT NULL DEFAULT 24,
    enabled      INTEGER NOT NULL DEFAULT 1,
    -- What happened last time. This app has no logger, and a webhook that has
    -- been revoked fails silently forever otherwise. The UI shows it, which is
    -- the only place a person would look.
    last_ok_at   INTEGER,
    last_error   TEXT,
    created_at   INTEGER,
    updated_at   INTEGER
);

-- What each destination has already been told. This one table is the whole
-- repeat-suppression mechanism, and it holds one rule: a row exists means this
-- destination has heard about this thing.
--
-- A fault keeps its row for as long as it is open, and the row's last_sent_at
-- is what a reminder is measured from. A one-shot activity event writes its row
-- once and never reminds, and the row existing is what stops the next hourly
-- sync announcing the same booking all over again.
--
-- It is per destination and not global on purpose. Two destinations may hold
-- different reminder intervals, and one added tomorrow must not be handed a
-- backlog of everything that opened last week.
CREATE TABLE IF NOT EXISTS notify_state (
    destination_id INTEGER NOT NULL,
    event          TEXT NOT NULL,
    -- The thing this is about: a notice code, a grab id, an airing id.
    key            TEXT NOT NULL,
    opened_at      INTEGER,
    last_sent_at   INTEGER,
    PRIMARY KEY (destination_id, event, key)
);

-- Issue reports that could not be sent yet. The blob is already sealed to the
-- owner's key, so nothing readable sits here.
CREATE TABLE IF NOT EXISTS report_queue (
    report_id   TEXT PRIMARY KEY,
    blob        BLOB NOT NULL,
    source      TEXT,
    app_version TEXT,
    created     INTEGER
);

-- When each report left, for the per-install daily limit.
CREATE TABLE IF NOT EXISTS report_sent (
    ts INTEGER
);

-- Every HDHomeRun (or emulator) CouchElephant may record from. `found_by` is
-- typed, plex or network. A typed row is only ever changed by the person.
CREATE TABLE IF NOT EXISTS tuner_boxes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id    TEXT,
    address      TEXT NOT NULL,
    name         TEXT,
    model        TEXT,
    firmware     TEXT,
    tuner_count  INTEGER,
    found_by     TEXT NOT NULL,
    enabled      INTEGER DEFAULT 1,
    last_seen    INTEGER,
    error        TEXT,
    added_at     INTEGER,
    live_buffer_seconds INTEGER
);

-- Where the guide comes from. `kind` picks the class that runs it; `settings`
-- is its own JSON. A Plex house has one plex row.
CREATE TABLE IF NOT EXISTS guide_sources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    name         TEXT NOT NULL,
    settings     TEXT DEFAULT '{}',
    enabled      INTEGER DEFAULT 1,
    last_ok_at   INTEGER,
    last_error   TEXT,
    next_run_at  INTEGER DEFAULT 0,
    added_at     INTEGER
);

-- An M3U playlist is a tuner. `location` (a URL or a path) and each entry's
-- `url` are secrets: they can carry a login.
CREATE TABLE IF NOT EXISTS playlists (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    location         TEXT NOT NULL,
    hours            INTEGER DEFAULT 24,
    max_streams      INTEGER DEFAULT 1,
    user_agent       TEXT,
    headers          TEXT DEFAULT '{}',
    number_start     INTEGER,
    number_from_name INTEGER DEFAULT 0,
    enabled          INTEGER DEFAULT 1,
    last_ok_at       INTEGER,
    last_error       TEXT,
    added_at         INTEGER,
    live_buffer_seconds INTEGER
);

CREATE TABLE IF NOT EXISTS playlist_channels (
    id           INTEGER PRIMARY KEY,
    playlist_id  INTEGER NOT NULL,
    ext_key      TEXT NOT NULL,
    name         TEXT,
    tvg_id       TEXT,
    tvg_name     TEXT,
    group_title  TEXT,
    logo_url     TEXT,
    url          TEXT NOT NULL,
    number       TEXT,
    vcn          TEXT,
    number_clash INTEGER DEFAULT 0,
    enabled      INTEGER DEFAULT 1,
    UNIQUE (playlist_id, ext_key)
);

-- The channels a guide source lists. A tuner channel links to at most one.
CREATE INDEX IF NOT EXISTS idx_playlist_channels_vcn ON playlist_channels(vcn);

CREATE TABLE IF NOT EXISTS guide_channels (
    id           INTEGER PRIMARY KEY,
    source_id    INTEGER NOT NULL,
    ext_id       TEXT NOT NULL,
    name         TEXT,
    callsign     TEXT,
    number_hint  TEXT,
    logo_url     TEXT,
    UNIQUE(source_id, ext_id)
);

-- Schedules Direct bookkeeping: the md5 of each station-day and program we
-- hold (so an unchanged one is not fetched again), and the picture files.
CREATE TABLE IF NOT EXISTS sd_days (
    source_id  INTEGER NOT NULL,
    station_id TEXT NOT NULL,
    day        TEXT NOT NULL,
    md5        TEXT,
    vcns       TEXT,
    PRIMARY KEY (source_id, station_id, day)
);
-- One Schedules Direct source per house (the add route refuses a second), so
-- the program and picture rows below carry no source id.
-- picture_due is 1 until the program's picture is kept (or known to be none).
CREATE TABLE IF NOT EXISTS sd_programs (
    program_id  TEXT PRIMARY KEY,
    md5         TEXT,
    picture_due INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sd_images (
    program_key TEXT PRIMARY KEY,
    path        TEXT,
    fetched_at  INTEGER
);

-- Configured AI services shared by commercial detection and future features.
CREATE TABLE IF NOT EXISTS ai_providers (
    id                     TEXT PRIMARY KEY,
    api_key                TEXT NOT NULL DEFAULT '',
    base_url               TEXT NOT NULL DEFAULT '',
    cli_path               TEXT NOT NULL DEFAULT '',
    cli_version            TEXT NOT NULL DEFAULT '',
    extra_json             TEXT NOT NULL DEFAULT '{}',
    daily_tokens_in_limit  INTEGER NOT NULL DEFAULT 0,
    daily_tokens_out_limit INTEGER NOT NULL DEFAULT 0,
    models_json            TEXT NOT NULL DEFAULT '[]',
    models_fetched_at      INTEGER,
    auth_state             TEXT NOT NULL DEFAULT '',
    auth_checked_at        INTEGER,
    auth_expires_at        INTEGER,
    paused_reason          TEXT NOT NULL DEFAULT '',
    paused_until           INTEGER,
    consecutive_fails      INTEGER NOT NULL DEFAULT 0,
    updated_at             INTEGER
);

-- Daily token and call counters per AI provider (day is YYYY-MM-DD in server tz).
CREATE TABLE IF NOT EXISTS ai_usage_daily (
    provider_id TEXT NOT NULL,
    day         TEXT NOT NULL,
    tokens_in   INTEGER NOT NULL DEFAULT 0,
    tokens_out  INTEGER NOT NULL DEFAULT 0,
    calls       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (provider_id, day)
);

CREATE TABLE IF NOT EXISTS channel_genres (
    genre_bit   INTEGER NOT NULL,
    vcn_major   INTEGER NOT NULL,
    vcn_minor   INTEGER NOT NULL,
    channel_vcn TEXT NOT NULL,
    PRIMARY KEY (genre_bit, vcn_major, vcn_minor, channel_vcn)
) WITHOUT ROWID;

-- Anonymous Chromaprint ad-recon store and implicit playback feedback.
CREATE TABLE IF NOT EXISTS ad_recon_signatures (
    sig_id          TEXT PRIMARY KEY,
    fp_b64          TEXT NOT NULL,
    band0           INTEGER NOT NULL,
    band1           INTEGER NOT NULL,
    band2           INTEGER NOT NULL,
    band3           INTEGER NOT NULL,
    duration_s      INTEGER NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'ad',
    source          TEXT NOT NULL DEFAULT 'local',
    votes_pos       INTEGER NOT NULL DEFAULT 1,
    votes_neg       INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL,
    last_matched_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_adrecon_sig_kind ON ad_recon_signatures(kind, votes_pos, votes_neg);
CREATE INDEX IF NOT EXISTS idx_adrecon_sig_bands ON ad_recon_signatures(band0, band1, band2, band3);
CREATE INDEX IF NOT EXISTS idx_adrecon_sig_updated ON ad_recon_signatures(updated_at);

CREATE TABLE IF NOT EXISTS ad_recon_feedback (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL,
    break_start_s REAL NOT NULL,
    break_end_s   REAL NOT NULL,
    outcome      TEXT NOT NULL,
    implied_s    REAL,
    learned      INTEGER NOT NULL DEFAULT 0,
    created_at   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_adrecon_fb_rec ON ad_recon_feedback(recording_id, break_start_s, outcome);

CREATE TABLE IF NOT EXISTS ad_recon_outbox (
    sig_id    TEXT PRIMARY KEY,
    fp_b64    TEXT NOT NULL,
    duration_s INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    votes_pos INTEGER NOT NULL DEFAULT 1,
    votes_neg INTEGER NOT NULL DEFAULT 0,
    queued_at INTEGER NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS channels_fts USING fts5(
    vcn,
    call_sign,
    title,
    network,
    group_title,
    content='channels',
    content_rowid='rowid',
    tokenize='trigram'
);

CREATE VIRTUAL TABLE IF NOT EXISTS programs_fts USING fts5(
    title,
    grandparent_title,
    summary,
    content='programs',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);
"""

DEFAULTS = {
    "report_consent": "",
    "plex_url": "",
    "plex_token": "",
    # What Plex is here: "full" (a Plex house) or "library" (it only takes
    # finished recordings). See guides.plex_role.
    "plex_role": "",
    "timezone": "UTC",
    # The language the person wants TV in. Setup asks; an install that never
    # answered keeps English.
    "preferred_language": "en",
    "sync_minutes": "60",
    # Start in preview. Nothing is written to Plex until this is turned off,
    # so the first run can be inspected before it is trusted.
    "dry_run": "1",
    "epg_provider": "",
    "sports_section": "",
    "shows_section": "",
    "movies_section": "",
    # Both optional. TVmaze needs no key, so following a series works with
    # neither of these set.
    "sportsdb_key": "",
    "tmdb_key": "",
    # The own recorder. Off in effect until a /recordings folder is mounted,
    # and Plex stays the recorder for anything that does not say otherwise.
    "tuner_url": "",
    "tuner_detected": "",
    # Who makes a new recording: 'couchelephant' or 'plex'. Legacy 'auto'
    # migrates to 'couchelephant' on startup.
    "recorder_default": "couchelephant",
    # Plex recordings (Mode 1: Plex makes the recordings). Seen only there.
    "plexrec_list": "1",
    "plexrec_copy": "1",
    "plexrec_copies_max": "2",
    "plexrec_delete_in_plex": "1",
    "plexrec_copy_idle_minutes": "10",
    "plexrec_cancel_keep_hours": "24",
    "plexrec_scan_finished": "1",
    "recorder_encoder": "auto",
    "recorder_lead_minutes": "1",
    # How long live TV may stay paused. The tuner is held that long for a player
    # that has gone quiet, and a player paused that long carries on playing.
    "live_pause_minutes": "30",
    # Live TV starts playing when its buffer is saved, or, with the early start
    # on, after this many seconds, whichever comes first. Off: only the buffer.
    "live_start_early": "1",
    "live_start_max_wait": "10",
    # The most live copies the server makes at once (0: no limit).
    "live_copies_max": "0",
    # Ad breaks found by comskip, for a Skip button in CouchElephant's own
    # players. One while a recording is still being made, one after it ends.
    "adskip_live": "1",
    "adskip_final": "1",
    "adskip_auto": "0",
    # A bar showing how full the recordings disk is, in the apps.
    "storage_bar": "0",
    "show_advanced_settings": "0",
    "adskip_ai_enabled": "0",
    "adskip_ai_onboarded": "0",
    "adskip_ai_recorded_provider": "",
    "adskip_ai_recorded_model": "auto:fast",
    "adskip_ai_live": "0",
    "adskip_ai_live_provider": "same",
    "adskip_ai_live_model": "auto:fast",
    "adskip_ai_auto_backfill_failed": "1",
    # Keep recording a game that runs long, up to this many minutes past the
    # guide's end. Asks a scoreboard; see app/overtime.py.
    "sports_overtime": "1",
    "overtime_cap_minutes": "180",
    "recorder_trail_minutes": "3",
    # The handover. The folder names are inside the /library mount, and the
    # section is the Plex library that folder belongs to. Empty means the
    # recording is held here and not handed over.
    "recorder_shows_folder": "",
    "recorder_shows_section": "",
    "recorder_movies_folder": "",
    "recorder_movies_section": "",
    # Days a viewing copy is kept after Plex has the recording.
    "recorder_keep_days": "2",
    # Where finished recordings Plex does not take are filed. Empty means
    # "library" inside the recordings folder.
    "library_folder": "",
    # What happens to a recording no pass made: keep it, or delete it some days
    # after it was watched.
    "oneoff_keep": "all",
    "oneoff_keep_days": "7",
    # Local non-AI ad recon learning & strict opt-in anonymous sharing.
    "adrecon_enabled": "1",
    "adrecon_share": "0",
    "adrecon_last_sync": "0",
    "adrecon_last_push": "0",
    "adrecon_etag": "",
}


def _ulower(v):
    return v.lower() if isinstance(v, str) else v


def _kind_off(kind) -> int:
    from . import guides
    return 0 if kind in guides.KINDS else 1


def connect() -> sqlite3.Connection:
    if not hasattr(_local, "conn"):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        # SQLite's own lower() and COLLATE NOCASE only fold A-Z, so a search
        # for "muller" never matched "MÜLLER" and "ÉTÉ" never matched "été".
        # Python's str.lower() folds the whole of Unicode.
        conn.create_function("ulower", 1, _ulower, deterministic=True)
        # Team identity, folded the same way in SQL as in Python. Plex renumbers
        # its team ids on every guide refresh, so the name is the stable half
        # and a query has to be able to compare it. `ident` and not `norm`:
        # `norm` drops club words and would fold Real Madrid into Atletico
        # Madrid. See `teamcat.ident`.
        conn.create_function("tident", 1, teamcat.ident, deterministic=True)
        # A guide source whose kind is not registered (SD, switched off) counts
        # as off in the shared guide fragments.
        conn.create_function("ce_kind_off", 1, _kind_off)
        _local.conn = conn
    return _local.conn


log = logging.getLogger("couchelephant.db")
# A transaction open longer than this keeps every other writer waiting, and a
# writer gives up after 30 s with "database is locked". The log names the
# holder, so the next lock has a culprit (2026-12-16 had none).
SLOW_TX_S = 5.0


@contextmanager
def tx():
    conn = connect()
    began = time.monotonic()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        held = time.monotonic() - began
        if held > SLOW_TX_S:
            where = "".join(traceback.format_stack(limit=4)[:-2]).strip().replace("\n", " | ")
            log.warning("A transaction held the database %.1f s: %s", held, where)


# Columns added after the first release. CREATE TABLE IF NOT EXISTS will not
# add them to a database that already exists, so they are applied by hand.
MIGRATIONS = [
    # A live session at a smaller size (NULL: the broadcast's own), and the
    # live row whose capture it reads (NULL: its own). Multiview's tiles.
    ("recordings", "live_height", "INTEGER"),
    ("recordings", "live_source", "INTEGER"),
    # Plex recordings (app/plexrec). Who made the row: 'couchelephant' (every
    # row before this) or 'plex' (a recording Plex made, followed here).
    ("recordings", "recorded_by", "TEXT NOT NULL DEFAULT 'couchelephant'"),
    ("recordings", "plex_grab_id", "TEXT"),
    ("recordings", "plex_section", "TEXT"),
    ("recordings", "plex_src_path", "TEXT"),
    ("recordings", "plex_copy_state", "TEXT"),
    ("recordings", "plex_final_path", "TEXT"),
    ("recordings", "plex_final_stat", "TEXT"),
    ("recordings", "plex_map", "TEXT"),
    ("recordings", "plex_switch_state", "TEXT"),
    ("recordings", "plex_switched_at", "INTEGER"),
    ("recordings", "plex_map_tries", "INTEGER DEFAULT 0"),
    ("recordings", "plex_map_next_at", "INTEGER"),
    ("recordings", "plex_seen_at", "INTEGER"),
    ("recordings", "plex_pos_read_at", "INTEGER"),
    ("recordings", "plex_gone", "TEXT"),
    ("recordings", "plex_gone_at", "INTEGER"),
    ("recordings", "plex_cut_uid", "TEXT"),
    ("recordings", "source_epoch", "INTEGER DEFAULT 0"),
    ("plex_grabs", "guid", "TEXT"),
    ("plex_grabs", "part_file", "TEXT"),
    # hdhr (an HDHomeRun box) or m3u (a playlist kept in step by playlist.py).
    ("tuner_boxes", "kind", "TEXT DEFAULT 'hdhr'"),
    ("tv_devices", "allow_delete", "INTEGER DEFAULT 0"),
    ("tv_devices", "allow_settings", "INTEGER DEFAULT 0"),
    ("recordings", "section", "TEXT"),
    # The season and episode number, which the guide sends and nothing kept.
    # Our own recorder names a file with them, the way Plex names its own.
    ("programs", "season", "INTEGER"),
    ("programs", "episode", "INTEGER"),
    # Who makes the recordings this pass books: 'plex' or 'couchelephant'.
    # Empty on a pass made before the choice existed, which means Plex.
    ("passes", "recorder", "TEXT"),
    ("channels", "thumb_url", "TEXT"),
    # The guide channel a tuner channel shows, and who chose it: 'user' or the
    # name of the rule that matched. Empty means no guide.
    ("channels", "guide_channel_id", "INTEGER"),
    ("channels", "guide_link_by", "TEXT"),
    # The playlist's tvg-id, which rule 1 reads (a playlist fills it later).
    ("channels", "tvg_id", "TEXT"),
    ("channels", "logo_path", "TEXT"),
    # What we actually fetched, so a changed upstream URL triggers a re-fetch.
    ("channels", "logo_source", "TEXT"),
    ("channels", "logo_fetched_at", "INTEGER"),
    ("channels", "logo_attempts", "INTEGER DEFAULT 0"),
    # The Plex subscription a recording of ours created, so it can be canceled
    # again from the same place it was scheduled.
    ("our_grabs", "subscription", "TEXT"),
    # The network a channel carries, pulled out of the guide's channel title.
    ("channels", "network", "TEXT"),
    # A rule can be limited to a set of networks, which Plex cannot express:
    # its own rules take one channel or none.
    ("passes", "networks", "TEXT"),
    ("passes", "channels", "TEXT"),
    # A logo the user supplied, which wins over whatever the guide offers. Kept
    # in its own column so a re-fetch of the guide's own art cannot touch it.
    ("channels", "custom_logo", "TEXT"),
    ("channels", "custom_logo_at", "INTEGER"),
    # Which rule booked this, so the schedule can say why a thing records.
    ("our_grabs", "pass_id", "INTEGER"),
    # Plex's own recording settings, kept on the pass and applied to every
    # broadcast it books, so padding and quality are not lost by using a pass.
    ("passes", "prefs", "TEXT"),
    # What a Plex rule follows. Its own title is the generic template name,
    # "All Episodes", which says nothing about which program.
    ("plex_subscriptions", "target", "TEXT"),
    ("passes", "series_guid", "TEXT"),
    ("passes", "series_title", "TEXT"),
    # The parental rating and the running time, so a smart filter can ask about
    # them. Both come from the guide listing and are empty until the next sync.
    ("programs", "content_rating", "TEXT"),
    ("programs", "duration", "INTEGER"),
    # A smart pass keeps its condition tree here, as JSON. Plex cannot express
    # one, so this kind of pass is always CouchElephant's to run.
    ("passes", "filter", "TEXT"),
    ("passes", "label", "TEXT"),
    # Teams are now remembered rather than dropped when they stop playing.
    ("teams", "league", "TEXT"),
    # A suggestion the user has waved off. Health problems can never set it;
    # `health.dismiss` refuses any severity but `tip`.
    ("notices", "dismissed_at", "INTEGER"),
    # Where this team sits at TheSportsDB. Resolved once from the name.
    ("passes", "sportsdb_team_id", "TEXT"),
    ("passes", "sportsdb_league_id", "TEXT"),
    ("passes", "sportsdb_asked_at", "INTEGER"),
    ("passes", "sportsdb_asked_for", "TEXT"),
    ("passes", "sportsdb_asked_with", "TEXT"),
    # Where this show sits at TVmaze, and when it was last asked about. A
    # series pass used to get its expectations once, at creation, and never
    # again, so it never learned about an episode announced later.
    ("passes", "tvmaze_show_id", "TEXT"),
    ("passes", "tvmaze_asked_at", "INTEGER"),
    ("passes", "tvmaze_asked_for", "TEXT"),
    ("teams", "in_guide", "INTEGER DEFAULT 0"),
    ("teams", "last_seen", "INTEGER"),
    # A pass's `id` is an autoincrement, which means a different number on
    # every install. Anything that leaves this machine, an export, a backing
    # store, a snapshot restored elsewhere, needs a name for a pass that two
    # machines agree on. See [[dbstore]].
    ("passes", "uid", "TEXT"),
    ("our_grabs", "pass_uid", "TEXT"),
    # A "we asked and Plex had none" note, so an untagged sports program is
    # not re-fetched every hour for as long as it stays in the guide.
    ("programs", "teams_tried_at", "INTEGER"),
    # The grace clock on a miss. Without these the notice fires the instant the
    # guide covers a date, which is before Plex has tagged the program, so
    # every game warned once on its way in.
    ("expectations", "covered_at", "INTEGER"),
    ("expectations", "covered_epg_at", "INTEGER"),
    # What Plex's own guide looked like at the moment of this sync: when Plex
    # last refreshed it, and how far ahead it reached. Two numbers per sync is
    # all it takes to see a guide stop moving, which is otherwise invisible
    # until a recording you expected never happens.
    ("sync_log", "epg_refreshed_at", "INTEGER"),
    ("sync_log", "guide_ends_at", "INTEGER"),
    # Destinations gained a uid for the same reason passes have one: an export
    # taken here has to name the same row when it is restored somewhere else.
    ("destinations", "uid", "TEXT"),
    # A STAND-IN booking: a generic "NFL Football" slot booked because the
    # league's schedule puts this game there before the guide names it. The
    # expectation carries the matchup, which is what the schedule shows in
    # place of the guide's generic title. See `expectations.stand_in`.
    ("our_grabs", "expectation_id", "INTEGER"),
    ("recordings", "expectation_id", "INTEGER"),
    # The program's description, kept like its name: the guide forgets it.
    ("recordings", "summary", "TEXT"),
    # The resume position Plex last took. CE keeps playing a recording after
    # the handover, and each change is sent to Plex when the player stops.
    ("recordings", "plex_position", "REAL"),
    # What a recording needs to be shown, kept on the row because the guide
    # forgets a program once it has aired. See app/recart.py.
    ("pass_actions", "parent_title", "TEXT"),
    ("our_grabs", "teams", "TEXT"),
    ("our_grabs", "show_title", "TEXT"),
    ("our_grabs", "section", "TEXT"),
    ("recordings", "art", "TEXT"),
    ("recordings", "thumb", "TEXT"),
    ("recordings", "content_rating", "TEXT"),
    ("recordings", "teams", "TEXT"),
    ("recordings", "genres", "TEXT"),
    ("recordings", "art_tried_at", "INTEGER"),
    ("recordings", "art_fails", "INTEGER DEFAULT 0"),
    ("recordings", "ads_final", "INTEGER DEFAULT 0"),
    ("recordings", "ads_fails", "INTEGER DEFAULT 0"),
    ("recordings", "ads_tried_at", "INTEGER"),
    ("recordings", "ot_event", "TEXT"),
    ("recordings", "ot_state", "TEXT"),
    ("recordings", "ot_base", "INTEGER"),
    ("recordings", "ot_checked_at", "INTEGER"),
    ("recordings", "ot_note", "TEXT"),
    # What language a channel broadcasts in. Plex's guide carries no such field,
    # so `language` is read from the program text after each sync, and
    # `language_override` is the person's own word, which always wins.
    ("channels", "language", "TEXT"),
    ("channels", "language_override", "TEXT"),
    # How many airings of one game a pass books: 'one' (the default), 'preferred'
    # (every channel in the preferred language) or 'any' (every channel).
    ("passes", "channels_per_game", "TEXT NOT NULL DEFAULT 'one'"),
    # Which tuner box a recording is on, and the seconds it lost moving between
    # boxes (a JSON list).
    ("recordings", "tuner_box", "TEXT"),
    ("recordings", "gaps", "TEXT"),
    # Where a finished recording lives in the CouchElephant library folder.
    ("recordings", "library_path", "TEXT"),
    # When it was filed there, so its viewing copy is tidied after keep-days.
    ("recordings", "filed_at", "INTEGER"),
    # Keep rules. Every pass keeps everything until somebody picks a rule.
    # `watched_at` is a player's heartbeat; this is when it reached the end.
    ("passes", "keep", "TEXT NOT NULL DEFAULT 'all'"),
    ("passes", "keep_n", "INTEGER"),
    ("recordings", "watched_through_at", "INTEGER"),
    # Which guide source a program and a channel came from (null = Plex).
    ("programs", "source_id", "INTEGER"),
    ("channels", "guide_source_id", "INTEGER"),
    # What the person set in Settings, Channels: their own number (text, so
    # 4.1 works), hidden from the guide, and which tuner kind to prefer when
    # two carry the channel ('hdhr', 'iptv' or empty).
    ("channels", "user_number", "TEXT"),
    ("channels", "hidden", "INTEGER DEFAULT 0"),
    # Set when a tuner box made the row, not Plex, so a later Plex can tidy it.
    ("channels", "made_by", "TEXT"),
    ("channels", "prefer", "TEXT"),
    # A playlist entry's own number, set by the user. It lives on the entry so
    # it survives the channel row moving.
    ("playlist_channels", "user_number", "TEXT"),
    # The Schedules Direct lineup a guide channel came from.
    ("guide_channels", "lineup_id", "TEXT"),
    # An XMLTV channel its file stopped listing but a hand-set link still uses.
    ("guide_channels", "stale", "INTEGER NOT NULL DEFAULT 0"),
    ("sd_programs", "picture_due", "INTEGER DEFAULT 1"),
    # Materialized guide browse, filter, and genre bitmask columns.
    ("channels", "source_kind", "TEXT NOT NULL DEFAULT 'antenna'"),
    ("channels", "playlist_id", "INTEGER"),
    ("channels", "group_title", "TEXT"),
    ("channels", "active", "INTEGER NOT NULL DEFAULT 1"),
    ("channels", "shown", "INTEGER NOT NULL DEFAULT 1"),
    ("channels", "is_favorite", "INTEGER NOT NULL DEFAULT 0"),
    ("channels", "vcn_major", "INTEGER NOT NULL DEFAULT 999999999"),
    ("channels", "vcn_minor", "INTEGER NOT NULL DEFAULT 0"),
    ("programs", "genre_mask", "INTEGER NOT NULL DEFAULT 0"),
    ("airings", "genre_mask", "INTEGER NOT NULL DEFAULT 0"),
    ("tuner_boxes", "live_buffer_seconds", "INTEGER"),
    ("playlists", "live_buffer_seconds", "INTEGER"),
    # Ignore tvg-chno and number the playlist from number_start. numbers_applied
    # remembers which mode the entries were last numbered in, so a change of
    # mode renumbers once and an ordinary refresh does not.
    ("playlists", "ignore_tvg_chno", "INTEGER DEFAULT 0"),
    ("playlists", "numbers_applied", "TEXT"),
    # Where the entry sits in the playlist file, for numbering in file order.
    ("playlist_channels", "position", "INTEGER"),
    # AI commercial detection state per recording and break origin ('comskip' or 'ai').
    ("recordings", "ads_ai_state", "TEXT"),
    ("recordings", "ads_ai_tried_at", "INTEGER"),
    ("recordings", "ads_ai_error", "TEXT"),
    # Why the last AI ad check failed (whole file or a live piece), in plain
    # words a person can read on the recording.
    ("recordings", "ads_ai_reason", "TEXT"),
    ("ad_breaks", "source", "TEXT DEFAULT 'comskip'"),
    ("ai_providers", "cli_version", "TEXT NOT NULL DEFAULT ''"),
    ("ai_providers", "extra_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("ad_recon_feedback", "learned", "INTEGER NOT NULL DEFAULT 0"),
    # What a settled recording's viewing copy holds (recorder.view_info), kept
    # so a list of thousands opens no playlists. NULL until it is read.
    ("recordings", "view_seconds", "REAL"),
    ("recordings", "view_complete", "INTEGER"),
    ("recordings", "view_segments", "INTEGER"),
    ("recordings", "view_stamp", "TEXT"),
    # The on-demand length (od/duration) of a recording handed to Plex.
    ("recordings", "od_seconds", "REAL"),
    # Whether a recording in Plex still has a file to play from (ondemand
    # check_sources), NULL until looked at.
    ("recordings", "source_found", "INTEGER"),
]


def _migrate(conn):
    added = set()
    for table, column, decl in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            added.add((table, column))
    if ("tuner_boxes", "live_buffer_seconds") in added:
        conn.execute(
            "UPDATE tuner_boxes SET live_buffer_seconds = "
            "CASE WHEN kind = 'm3u' THEN 10 ELSE 0 END "
            "WHERE live_buffer_seconds IS NULL"
        )
    if ("playlists", "live_buffer_seconds") in added:
        conn.execute(
            "UPDATE playlists SET live_buffer_seconds = 10 "
            "WHERE live_buffer_seconds IS NULL"
        )
    if ("recordings", "od_seconds") in added:
        # Summaries kept before the on-demand length was: read them again.
        conn.execute("UPDATE recordings SET view_segments = NULL")
    if ("recordings", "ads_ai_state") in added:
        # Pre-existing finished recordings stay skipped until the user chooses backfill.
        conn.execute(
            "UPDATE recordings SET ads_ai_state = 'skipped' "
            "WHERE ads_ai_state IS NULL AND state IN ('finished', 'moving', 'in_plex')"
        )


def init() -> None:
    conn = connect()
    conn.executescript(SCHEMA)
    _migrate(conn)
    for k, v in DEFAULTS.items():
        conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
    _backfill_uids(conn)
    _backfill_recording_stand_ins(conn)
    from . import recart
    recart.migrate(conn)
    _strip_recurring_only_prefs(conn)
    _recorder_default_to_auto(conn)
    _normalize_recorder_default(conn)
    _reslot_airing_ids(conn)
    _timmyd_to_webhook(conn)
    _heal_tuner_boxes(conn)
    _plex_role_from_keys(conn)
    _seed_guide_sources(conn)
    # After the migration and the backfill, not inside SCHEMA: on an existing
    # install the column does not exist until _migrate has run.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS passes_uid ON passes(uid)")
    # An import upserts on it. Without it, one notification stopped the import.
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS destinations_uid ON destinations(uid)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recordings_grab ON recordings(plex_grab_id)")
    # Whether a recording's file is there (source_found) was looked up for
    # the paths it had then: a new path is looked at afresh, by every writer.
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS recordings_source_path AFTER UPDATE OF "
        "plex_path, library_path ON recordings "
        "WHEN OLD.plex_path IS NOT NEW.plex_path OR OLD.library_path IS NOT NEW.library_path "
        "BEGIN UPDATE recordings SET source_found = NULL WHERE id = NEW.id; END")
    _ensure_guide_indexes(conn)
    _backfill_guide_indexes(conn)
    conn.commit()
    # The old tuner address settings become rows of the box table.
    from . import tunerbox
    tunerbox.migrate_settings()
    # A house that is already set up never sees Welcome, whatever it loses later.
    from . import guides
    if guides.plex_set_up() or (tunerbox.rows(enabled_only=True)
                                and guides.sources(enabled_only=True)):
        set_setting("setup_done", "1")


def _ensure_guide_indexes(conn):
    """Partial browse and call-sign indexes created after column migrations."""
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_shown_order "
        "ON channels(shown, vcn_major, vcn_minor, vcn) WHERE shown = 1"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_source_order "
        "ON channels(shown, source_kind, playlist_id, vcn_major, vcn_minor, vcn) WHERE shown = 1"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_group_order "
        "ON channels(shown, playlist_id, group_title, vcn_major, vcn_minor, vcn) WHERE shown = 1"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_all_group_order "
        "ON channels(shown, group_title, vcn_major, vcn_minor, vcn) "
        "WHERE shown = 1 AND source_kind = 'm3u'"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_fav_order "
        "ON channels(shown, is_favorite, vcn_major, vcn_minor, vcn) "
        "WHERE shown = 1 AND is_favorite = 1"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_meta_counts "
        "ON channels(shown, source_kind, playlist_id, group_title) WHERE shown = 1"
    )
    idx_sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_channels_callsign_lower'"
    ).fetchone()
    if idx_sql and idx_sql[0] and "ulower(" in idx_sql[0]:
        conn.execute("DROP INDEX idx_channels_callsign_lower")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_channels_callsign_lower "
        "ON channels(lower(call_sign)) WHERE shown = 1"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_airings_ch_window "
        "ON airings(channel_vcn, begins_at, ends_at, id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_airings_ends_at "
        "ON airings(ends_at)"
    )


def _backfill_guide_indexes(conn):
    """One-time startup backfill when existing rows predate materialized guide columns or FTS5."""
    if conn.execute(
        "SELECT 1 FROM settings WHERE key = 'guide_index_backfill_v1' AND value = '1'"
    ).fetchone():
        return

    has_channels = conn.execute("SELECT 1 FROM channels LIMIT 1").fetchone() is not None
    has_programs = conn.execute("SELECT 1 FROM programs LIMIT 1").fetchone() is not None
    channels_fts_empty = (
        has_channels
        and conn.execute("SELECT 1 FROM channels_fts_docsize LIMIT 1").fetchone() is None
    )
    programs_fts_empty = (
        has_programs
        and conn.execute("SELECT 1 FROM programs_fts_docsize LIMIT 1").fetchone() is None
    )
    channels_need_sync = bool(
        channels_fts_empty
        or conn.execute(
            "SELECT 1 FROM channels WHERE vcn_major = 999999999 AND vcn GLOB '[0-9]*' LIMIT 1"
        ).fetchone()
    )
    programs_need_mask = conn.execute(
        "SELECT guid, genres, section, type FROM programs "
        "WHERE genre_mask = 0 AND ("
        "(genres IS NOT NULL AND genres != '' AND genres != '[]') "
        "OR section IN ('sports', 'movies') OR type = 'movie')"
    ).fetchall()
    airings_need_mask = (
        conn.execute(
            "SELECT 1 FROM airings a JOIN programs p ON p.guid = a.program_guid "
            "WHERE a.genre_mask = 0 AND p.genre_mask != 0 LIMIT 1"
        ).fetchone()
        is not None
    )

    if (
        channels_need_sync
        or programs_need_mask
        or airings_need_mask
        or channels_fts_empty
        or programs_fts_empty
    ):
        from .guides import index as guide_index

        if channels_need_sync:
            guide_index.sync_channel_metadata(conn)

        if programs_need_mask:
            updates = []
            for r in programs_need_mask:
                mask = guide_index.normalize_genre_mask(
                    r["genres"], r["section"] or "", r["type"] or ""
                )
                if mask:
                    updates.append((mask, r["guid"]))
            if updates:
                conn.executemany("UPDATE programs SET genre_mask = ? WHERE guid = ?", updates)

        if programs_need_mask or airings_need_mask:
            conn.execute(
                "UPDATE airings SET genre_mask = COALESCE("
                "(SELECT p.genre_mask FROM programs p WHERE p.guid = airings.program_guid), 0"
                ") WHERE genre_mask = 0"
            )

        if channels_need_sync or programs_need_mask or airings_need_mask:
            guide_index.rebuild_channel_genres(conn)

        if channels_fts_empty or (channels_need_sync and has_channels):
            guide_index.rebuild_channels_fts(conn)

        if programs_fts_empty:
            guide_index.rebuild_programs_fts(conn)
    elif (
        conn.execute("SELECT 1 FROM channel_genres LIMIT 1").fetchone() is None
        and conn.execute("SELECT 1 FROM airings WHERE genre_mask != 0 LIMIT 1").fetchone()
        is not None
    ):
        from .guides import index as guide_index

        guide_index.rebuild_channel_genres(conn)

    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('guide_index_backfill_v1', '1')"
    )


def _plex_role_from_keys(conn):
    """A server saved before the role existed is a Plex house: say so."""
    have = dict(conn.execute("SELECT key, value FROM settings WHERE key IN "
                             "('plex_url', 'plex_token', 'plex_role')").fetchall())
    if have.get("plex_url") and have.get("plex_token") and not have.get("plex_role"):
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('plex_role', 'full')")
    conn.commit()


def _seed_guide_sources(conn):
    """A Plex house gets its one plex row, and every source is due at start-up,
    as the sync always was."""
    from . import guides
    # An old database with two plex rows keeps the first, then the index
    # makes a second one impossible.
    conn.execute("DELETE FROM guide_sources WHERE kind = 'plex' AND id > "
                 "(SELECT MIN(id) FROM guide_sources WHERE kind = 'plex')")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS guide_sources_one_plex "
                 "ON guide_sources(kind) WHERE kind = 'plex'")
    conn.commit()
    guides.ensure_plex_source()
    # SiliconDust asks for a day between downloads, so a restart is no reason.
    conn.execute("UPDATE guide_sources SET next_run_at = 0 "
                 "WHERE kind != 'hdhomerun' OR last_ok_at IS NULL")


def _heal_tuner_boxes(conn):
    """Only a dev database can hold `tuner_boxes_old`: an earlier build
    renamed the table to rebuild it and could die before copying. The rows
    go back and the leftover goes, in one transaction."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                        "AND name = 'tuner_boxes_old'").fetchone():
        return
    cols = "id, device_id, address, name, model, firmware, tuner_count, found_by, " \
           "enabled, last_seen, error, added_at"
    try:
        conn.execute(f"INSERT OR IGNORE INTO tuner_boxes ({cols}) "
                     f"SELECT {cols} FROM tuner_boxes_old")
        conn.execute("DROP TABLE tuner_boxes_old")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _reslot_airing_ids(conn):
    """Re-key existing bookings onto the slot-minted airing id.

    An airing id used to be minted from Plex's own `Media.id`, which a guide
    refresh changes for a broadcast that has not moved. It is now minted from
    the program, the channel and the start time, so the same broadcast keeps
    the same id.

    Bookings made before that change hold the old form, and everything that
    reads `our_grabs.airing_id` would miss them: the guide's "Being recorded"
    filter, canceling by hand, and the panel a schedule row opens. The row
    already carries the three parts, so the new id is computed rather than
    looked up, and a booking whose broadcast is long gone is re-keyed just as
    correctly as a live one.

    `UPDATE OR REPLACE` because the id is the primary key: two rows for one
    broadcast can only be duplicates of each other, and keeping one is right.

    `notify_state` goes first, and it has to. Its whole rule is that a row
    exists means this destination has been told, and a `pass_booked` row is
    keyed on the airing id. Re-key the booking without re-keying its state and
    the row no longer matches, so the next dispatch reads a booking nobody has
    heard about and announces it again. That happened on a live install: an
    upgrade re-keyed two bookings and both were announced a second time, hours
    after they were made, to a channel that had already been told.

    Only `pass_booked` is keyed on an airing. A recording started or finished is
    keyed on Plex's own grab id, a failed sync on the sync_log id, and a fault
    on its own code, none of which this touches.

    `pass_actions` is deliberately left alone. It is history, and the schedule
    already resolves a failure's airing against the guide as it stands rather
    than trusting the id it recorded.
    """
    slot = "program_guid || '#' || channel_vcn || '@' || begins_at"
    usable = ("program_guid IS NOT NULL AND channel_vcn IS NOT NULL "
              "AND begins_at IS NOT NULL")
    conn.execute(f"""
        UPDATE OR REPLACE notify_state
           SET key = (SELECT {slot} FROM our_grabs o
                       WHERE o.airing_id = notify_state.key AND {usable})
         WHERE event = 'pass_booked'
           AND EXISTS (SELECT 1 FROM our_grabs o
                        WHERE o.airing_id = notify_state.key AND {usable}
                          AND o.airing_id <> {slot})""")
    conn.execute(f"""UPDATE OR REPLACE our_grabs SET airing_id = {slot}
                      WHERE {usable} AND airing_id <> {slot}""")


# Settings only a recurring Plex rule can honor. A pass always books the
# one-shot template, which does not offer them, and Plex refuses the whole
# booking rather than ignoring one it does not know.
RECURRING_ONLY_PREFS = ("onlyNewAirings",
                        "autoDeletionItemPolicyUnwatchedLibrary",
                        "autoDeletionItemPolicyWatchedLibrary")


def _recorder_default_to_auto(conn):
    """Once: an install seeded with 'plex' as the default moves to 'auto'.

    1.5.5 wrote 'plex' into every install as the seed value, so a stored
    'plex' there is not a choice anybody made. From here on the default is
    CouchElephant wherever its recorder is on. Done once and marked, so a
    person who then picks Plex keeps Plex.
    """
    if conn.execute("SELECT 1 FROM settings WHERE key = 'recorder_default_auto'").fetchone():
        return
    conn.execute("UPDATE settings SET value = 'auto' "
                 "WHERE key = 'recorder_default' AND value = 'plex'")
    conn.execute("INSERT OR IGNORE INTO settings (key, value) "
                 "VALUES ('recorder_default_auto', '1')")


def _normalize_recorder_default(conn):
    """Migrate legacy 'auto' or empty/unknown values to 'couchelephant'."""
    conn.execute(
        "UPDATE settings SET value = 'couchelephant' "
        "WHERE key = 'recorder_default' AND value NOT IN ('plex', 'couchelephant')"
    )


def _strip_recurring_only_prefs(conn):
    """Clean settings a pass should never have kept.

    A pass made before the settings panel hid these stored them, and every
    booking it then made was refused by Plex with a bare 400. Bookings survive
    that now, because `passes.offered_prefs` filters at the point of sending,
    but the stored value is still a lie about what the pass does, so it goes.
    """
    for r in conn.execute(
            "SELECT id, prefs FROM passes WHERE prefs IS NOT NULL").fetchall():
        try:
            cfg = json.loads(r["prefs"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(cfg, dict):
            continue
        kept = {k: v for k, v in cfg.items() if k not in RECURRING_ONLY_PREFS}
        if len(kept) != len(cfg):
            conn.execute("UPDATE passes SET prefs = ? WHERE id = ?",
                         (json.dumps(kept), r["id"]))


def _timmyd_to_webhook(conn):
    """Once: the old relay destination becomes a generic webhook.

    The relay kind stored a base address and always posted to `<base>/notify`.
    The webhook kind stores the whole URL, so the old address gets `/notify`
    added and the token stays. Nothing matches `timmyd` afterwards, so a second
    run does nothing.
    """
    for r in conn.execute(
            "SELECT id, webhook FROM destinations WHERE kind = 'timmyd'").fetchall():
        base = (r["webhook"] or "").strip().rstrip("/")
        conn.execute("UPDATE destinations SET kind = 'webhook', webhook = ? "
                     "WHERE id = ?", (base + "/notify" if base else None, r["id"]))


def _backfill_uids(conn):
    """Give every existing pass a uid, and every grab the uid of its pass.

    A pass made before this column existed has none, so anything that names a
    pass across machines would silently skip it.
    """
    rows = conn.execute("SELECT id FROM passes WHERE uid IS NULL OR uid = ''").fetchall()
    for r in rows:
        conn.execute("UPDATE passes SET uid = ? WHERE id = ?",
                     (uuid.uuid4().hex, r["id"]))
    conn.execute(
        "UPDATE our_grabs SET pass_uid = (SELECT uid FROM passes WHERE passes.id = "
        "our_grabs.pass_id) WHERE pass_uid IS NULL AND pass_id IS NOT NULL")
    for r in conn.execute(
            "SELECT id FROM destinations WHERE uid IS NULL OR uid = ''").fetchall():
        conn.execute("UPDATE destinations SET uid = ? WHERE id = ?",
                     (uuid.uuid4().hex, r["id"]))


def _backfill_recording_stand_ins(conn):
    """Link pre-upgrade CouchElephant-recorder stand-ins to their expectations."""
    rows = conn.execute(
        """SELECT id, pass_id, airing_id, channel_vcn, begins_at
             FROM recordings
            WHERE kind = 'recording' AND recorded_by = 'couchelephant'
              AND source = 'pass' AND state IN ('scheduled', 'recording')
              AND expectation_id IS NULL
              AND (teams IS NULL OR teams = '' OR teams = '[]')"""
    ).fetchall()
    for r in rows:
        if r["pass_id"] is None or r["begins_at"] is None:
            continue
        act = conn.execute(
            """SELECT reason FROM pass_actions
                WHERE pass_id = ? AND action = 'scheduled'
                  AND reason LIKE 'stand-in for %'
                  AND (airing_id = ? OR (channel_vcn = ? AND begins_at = ?))
                ORDER BY id DESC LIMIT 1""",
            (r["pass_id"], r["airing_id"], r["channel_vcn"], r["begins_at"]),
        ).fetchone()
        if not act:
            continue
        rest = act["reason"][len("stand-in for "):]
        label = (rest.split(": the guide", 1)[0] if ": the guide" in rest
                 else rest.split(":", 1)[0]).strip().casefold()
        candidates = conn.execute(
            """SELECT id, title, subtitle, expected_at
                 FROM expectations
                WHERE pass_id = ? AND expected_at IS NOT NULL
                  AND ABS(expected_at - ?) <= ?""",
            (r["pass_id"], r["begins_at"], 48 * 3600),
        ).fetchall()
        if not candidates:
            continue
        matched = [
            e for e in candidates
            if (e["subtitle"] or "").strip().casefold() == label
            or (e["title"] or "").strip().casefold() == label
        ]
        chosen = min(matched or candidates,
                     key=lambda e: abs(e["expected_at"] - r["begins_at"]))
        conn.execute("UPDATE recordings SET expectation_id = ? WHERE id = ?",
                     (chosen["id"], r["id"]))


_settings_snapshot: contextvars.ContextVar["dict[str, str] | None"] = \
    contextvars.ContextVar("settings_snapshot", default=None)


@contextmanager
def settings_snapshot():
    """Read every setting once for the work inside, for a request that asks
    the same few settings for each of thousands of rows. It only reads: do not
    change a setting inside it."""
    token = _settings_snapshot.set(
        {r["key"]: r["value"] for r in connect().execute("SELECT key, value FROM settings")})
    try:
        yield
    finally:
        _settings_snapshot.reset(token)


def get_setting(key: str, default: str | None = None) -> str | None:
    snap = _settings_snapshot.get()
    if snap is not None:
        found, value = key in snap, snap.get(key)
    else:
        row = connect().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        found, value = bool(row), row["value"] if row else None
    return value if found else (default if default is not None else DEFAULTS.get(key))


def all_settings() -> dict[str, str]:
    rows = connect().execute("SELECT key, value FROM settings").fetchall()
    out = dict(DEFAULTS)
    out.update({r["key"]: r["value"] for r in rows})
    return out


def set_setting(key: str, value) -> None:
    with tx() as c:
        c.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )


def query(sql: str, params=()) -> list[sqlite3.Row]:
    return connect().execute(sql, params).fetchall()


def one(sql: str, params=()) -> sqlite3.Row | None:
    return connect().execute(sql, params).fetchone()


def js(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def unjs(value, default=None):
    try:
        return json.loads(value) if value else (default if default is not None else [])
    except Exception:
        return default if default is not None else []
