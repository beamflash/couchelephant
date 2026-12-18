# Recordings use the Guide's filter control

Owner request 2026-12-18. Owner-approved calls are marked (owner). Calls I
made are marked (mine).

## Why

Recordings has its own All / Sports / TV / Movies row. The Guide has a
different filter control. The owner wants one control that looks and works
the same in both places, with the Guide's richer choices.

## What changes

1. **Replace the All / Sports / TV / Movies row** on Recordings with the same
   filter control the Guide uses on that platform (owner):
   - Web: the Guide's filter bar parts (Source select, "Category: X" button
     and its genre/group picker, Favorites toggle), same look and words.
   - iPhone and iPad: the Guide's "Filters" / "Filters (N)" button and sheet.
   - Apple TV: the Guide's "Filters" / "Filters (N)" button and sheet
     (`GuideFilterBar` style), plus "Clear filters" like the Guide.
2. **Unwatched switch and the Program / Air time switch stay** as their own
   controls, outside the filter control (owner).
3. **Choices offered** (mine): the Guide's curated genres, the sources and
   channel groups, and Favorites. Show only the genres, sources and groups
   that at least one loaded recording has. Hide Source when there is only
   one. One category at a time (a genre or a group), like the Guide.
4. **Genres of a recording** (mine). The server sends
   `genres: [curated names]` for every recording, in `CURATED_GENRES` order:
   - map the recording's stored raw genres with the Guide's own patterns
     (`app/guides/index.py`, the same function the Guide uses, no copy);
   - add "Movies" when today's category rule says movie, and "Sports" when
     it says sports, so recordings with no genre data still match those two
     (9 of 23 recordings on the owner's server have no genre);
   - a recording with no genre at all shows only when no genre is chosen.
5. **Channel facts per recording** (mine): `source` ("antenna" or
   "m3u:<playlist id>", null if the channel is gone), `channel_group` (M3U
   group title or null; `group` is already the show title the apps use), `favorite` (channel `is_favorite`). A top-level `sources: [{id, name}]` names the playlists. Keep `category` and
   every old field so Apple builds 54, 55, 65 and 66 keep working.
6. **Remembered per device** like the old filter. Old saved values carry
   over: sports = Sports genre, movies = Movies genre, tv and all = no
   filter. Home "See all" resets the filter to none (as it resets the rest).
7. **Empty list**: when the filter hides everything, show the Guide's words
   for that case and a "Clear filters" button.

## Constraints

- iPhone, iPad, Apple TV and web match (owner rule).
- Still quick at 5,000 recordings: `/api/tv/recordings` under 2 s, the new
  fields come from the stored per-row summary or one joined query, never one
  query per recording. Filtering stays on the loaded list.
- US spelling, no em dashes, no new Plex words.
- Tests: server unit tests for the genre mapping and fallbacks, web
  Playwright for the control, Apple UITests for the touched classes only.
- Apple TV build 65 in App Review is not touched. TestFlight after.
