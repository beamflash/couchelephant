# Recordings and Schedules tabs, storage bar

Owner request 2026-12-17. Owner-approved calls are marked (owner). Calls I
made and told the owner about are marked (mine).

## Why

The Recordings tab mixes two jobs: what is set to record, and what is
already recorded. Finding one recording in a long list is slow. The owner
wants the two jobs on their own tabs, and a quick way to find a recording.

## What changes

### 1. Tabs (owner)

Home, Guide, Recordings, Schedules, Settings, in that order, on the web,
iPhone, iPad and Apple TV.

- **Schedules** holds everything that is "Set to record" today: Scheduled
  (Agenda and Calendar), Sports pass, Season pass, the "Waiting for the guide
  data" card and the add (+) button. Behavior does not change, only the place.
- **Recordings** holds only finished and in-progress recordings.
- Web routes: `/recordings` (recordings) and `/schedules` (new). Old links keep
  working: `/passes` and `/recordings?sub=schedule|sports|season` go to
  `/schedules` with the same sub-tab. `?rec=<id>` still opens a recording.
- The web hides Home when there is no recorder today. Schedules follows the
  same rule as the old "Set to record" part.

### 2. Recordings tab

Top to bottom:

1. **Search box, always shown** (owner). Same look as the Guide search on each
   platform (web `.searchbox` style but open, Phone `GuideSearchField` style,
   TV `.searchable`). It searches only recordings: title, episode name,
   channel name and number. It filters the list as you type. Empty search
   shows everything. No server call needed; filter the loaded list.
2. **View switch** (owner): **Program** and **Air time**.
   - Program: one group per show, A to Z, episodes inside newest first. A show
     with one recording is a single row (as today).
   - Air time: every recording in one list by when it recorded (`begins_at`),
     newest at the top (mine: "air time" = when this channel aired it, not the
     original air date; the server has no original air date).
3. **Filter** (owner): All, Sports, TV, Movies, as today. Works with both
   views.
4. **Unwatched switch** (owner, as a switch not a view). On shows only
   recordings nobody has watched to the end. Watched is per household, not
   per person (mine): the server already sets `watched_through_at` when a
   player reaches the end (`recorder.py` ~2121, the same flag season passes
   use to keep N episodes). Server adds `watched: bool(watched_through_at)`
   to each recording in `/api/tv/recordings`.
5. **Recording now** (mine): a recording still in progress sorts by its
   `begins_at` like the rest (so it is at the top of Air time), counts as
   unwatched, and keeps its category. No size is shown for it.

The view, filter and Unwatched choices are remembered per device
(web localStorage, Apple `@AppStorage`) (mine).

### 3. Storage bar (owner)

- Settings, Recording, Storage gets a switch **Show how full storage is**.
  Server-wide setting `storage_bar`, off by default (mine).
- When on, a thin bar with the percent full shows:
  - Web: in the header, right side, before the icon buttons.
  - iPhone and iPad: right-justified on the same line as the logo
    (`TabBrand`) on every tab.
  - Not on Apple TV (mine; owner named web and the iOS apps).
- Everyone who can open the app sees it when it is on, kids included (mine).
- It measures the current recordings folder (`recorder.rec_root()`), where new
  recordings go; older folders are not added in (mine).
- The bar turns amber below 50 GB free (the existing `LOW_SPACE_BYTES`).
- New endpoint `GET /api/tv/storage` that any signed-in app or browser may
  call: `{show, used_percent, free, total, low}`. No folder paths (the admin
  `/api/storage` stays admin-only).
- Tapping the bar on the web opens Settings, Storage for an admin, else
  nothing. On iPhone and iPad it does nothing (mine).

### 4. Biggest recordings (owner: "add under a storage section of the settings")

Settings, Recording, Storage gets a list **Biggest recordings**: the 20
largest, size and title, biggest first, with a Delete button on each row that
asks once and deletes in place (same delete as the Recordings tab, same
permission rules). Web Settings only (mine; the Apple apps have no Storage
section). It calls the existing delete route, so a recording still being
written or one that is playing is handled the same way it is today; recordings
still recording are left out of the list (mine). The server adds `bytes` to each recording and a
`GET /api/storage/biggest` (admin).

### 5. Compatibility (mine)

- `/api/tv/recordings` keeps every field and list it has (`upcoming`,
  `passes`, `recorded`), so Apple builds 54 and 65 keep working. New fields
  only: `watched`, `bytes`.
- The Apple apps do not open web links to `/recordings?sub=`; the redirects
  are for bookmarks and the guide's own links.
- Who sees Schedules: anyone who sees "Set to record" today, with the same
  permission checks on its buttons. Nothing new is gated.
- Apple TV: five top tabs is fine for tvOS (the system tab bar takes up to
  seven); focus moves left and right as today.

### 6. Thousands of recordings (owner, added 2026-12-17)

- **Home, web and Apple apps:** every row shows at most 10 items, then a
  last "See all" card. Recent recordings "See all" opens the Recordings tab
  in Air time view; On now "See all" opens the Guide. The server sends at
  most 10 per row in `/api/tv/home` (today it sends 40 recent).
- **Recordings tab** must stay quick with 5,000 recordings: the list draws
  the first 100 rows (Air time) or groups (Program), then a "Show more"
  button adds 100 more. Search, filter and Unwatched still work over all of
  them. `/api/tv/recordings` must answer in under 2 seconds with 5,000
  recordings (test with a seeded database).
- Rock solid (owner): with 5,000 recordings, each search keystroke updates
  the web list in under 100 ms (debounced 150 ms), the Apple apps decode and
  show the list in under 2 seconds on the simulator, and search, views,
  filter, Unwatched, Show more, open and delete all work. Odd data must not
  break it: missing title, missing channel, zero length, a recording still
  recording, the same show with 500 episodes, emoji and accents in titles
  (search ignores case and accents).

## Non-goals

- No channel view (owner agreed).
- No change to how recording, passes or the schedule work.
- No Android work (no Android app exists).

## Constraints

- Owner rule: iPhone and Apple TV (and web) must match: same tab order, same
  names, same views.
- Plex is optional: no new Plex words.
- US spelling, no em dashes in app text (`tests/test_plex_words.py`, spelling
  tests).
- Apple build after the tvOS review ends; the server can ship first because
  the old Apple apps keep working with the new API (fields are only added).
- Tests: update the web UI tests that assert the tab list and the sub-tabs
  (`tests/ui/test_chrome.py`, `tests/ui/test_recordings.py` and the others
  that open sub-tabs), and the Apple UITests that look for "Set to record".
  New tests: Schedules tab, both views, search filters, Unwatched, storage bar
  shows and hides with the setting, biggest list order and delete.

## Left to the builder

File layout (split `recordings.html` into `schedules.html` and
`recordings.html`, or one template with two modes), exact CSS, icon for the
Schedules tab on iPhone (suggest `calendar`).
