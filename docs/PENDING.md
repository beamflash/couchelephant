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

## Next release, ride along (owner, 2026-12-01)

Ship with the next real change, not on their own:

- **US spelling everywhere.** The owner agreed: "Behaviour", "programme",
  "colour", "licence", "catalogue" and the like become US spelling in the web
  pages (`app/templates`, `app/static`), the README, `docs/`, the wiki and the
  site. Keep the settings tab key `behaviour` in URLs working, change only
  the label. Add a test that fails on UK spellings in shipped text.
- **Notice fix 8fe88a4** is on main but not released: a house with no Plex is
  not told that Plex could not find a recording's title.
