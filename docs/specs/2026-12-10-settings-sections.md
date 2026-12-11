# Settings in sections (1.5.70)

Owner approved 2026-12-10. Settings is one long list today, and some names
only make sense to someone who knows the code ("Subtitles on other tiles"
under "This device"). Settings becomes ten sections, the same groups and the
same names on Apple TV, iPad, iPhone and the web page. A section shows only
the settings that exist on that platform, and a section with none is left
out on that platform.

## Rules

- Every setting has a plain label and one line of help under it that makes
  sense on its own, without knowing another screen. Second person, present
  tense, no jargon (no "copy token", "VAAPI", "HLS"). STE style: short
  sentences, active voice.
- The same setting has the same label and the same help text on every
  platform. The label and help strings below are binding. Where this spec
  gives no new label, keep today's label and write help in the same style.
- No setting changes what it does, its stored key, or its server API. This is
  layout and wording only.
- Element ids, accessibility identifiers and form field names stay the same,
  so existing code keeps working. Tests that read visible labels change with
  the labels.

## The sections, in this order

| # | Section | Apple | Web |
|---|---|---|---|
| 1 | This device | yes | no |
| 2 | Live TV | yes | yes |
| 3 | Multiview | yes | if any setting |
| 4 | Guide | yes | yes |
| 5 | Channel sources | yes | yes |
| 6 | Recording | yes | yes |
| 7 | Alerts | yes | yes |
| 8 | Televisions and sign-in | if any setting | yes |
| 9 | Backup | if any setting | yes |
| 10 | Help and about | yes | yes |

Apple: the Settings tab shows the ten section names as a list; each opens
its own page (NavigationLink on iPhone/iPad, a pushed list on Apple TV).
Web: the existing section/tab bar (`data-sec` / `data-tab` in
`app/templates/_settings.html`) is regrouped into these ten sections; a
section with several parts keeps tabs inside it.

## What goes where, with the binding labels

1. **This device** (Apple only)
   - Background play -> **Keep playing after I leave the app**. Help: "Live
     TV and recordings keep playing when you go to the Home screen, as a
     floating picture with sound on the lock screen. Off, leaving the app
     stops playback."
   - Offer a report after a crash -> **Offer to send a report after a
     crash**. Help: "If the app closed on its own, it asks at the next start
     whether to send a report. Off, it never asks."
2. **Live TV**
   - Live TV pause limit -> **How long live TV can stay paused**. Help: "A
     paused channel keeps its tuner this long. After that the tuner is free
     for others."
   - Skip ads while still recording -> **Skip ads in shows still airing**.
     Help: "Offers Skip ad in live TV and in recordings that are still being
     made, once each break has ended."
   - Most live channels at once -> keep. Help: "The most channels this
     server prepares for watching at the same time. 0 means no limit."
   - Live start (early start, longest wait) -> keep labels, add help.
   - Making the copy you watch -> **Picture quality of the copy you
     watch**. Help: "How this server prepares the picture you watch.
     Hardware is faster; software works everywhere."
3. **Multiview**
   - Subtitles on other tiles -> **Captions on the smaller tiles**. Help:
     "In multiview, show captions on the tiles that are not in focus too.
     The tile in focus follows your normal caption choice."
4. **Guide**: Time zone, Preferred language for TV, Sync every / Sync now
   (label **Refresh the guide every** / **Refresh the guide now**), Get
   channel logos again, Channel numbers and guide, When an antenna and a
   playlist both carry a channel, Channel languages, Channel artwork,
   Discovered from the server, Last sync.
5. **Channel sources**: Tuners, Playlists (M3U), Guide sources (XMLTV), Plex
   server (address, token, Test connection), Looking past the guide keys
   (TheSportsDB key, TMDB key; section label **Keys for extra program
   details**).
6. **Recording**: Preview mode, New recordings are made by, Start early /
   End late, Games that run long (+ At most), Skip ads in finished
   recordings, Folders Plex uses, Keep the copy you watch, Recordings no pass
   made, Plex recordings (web tab).
7. **Alerts**: Notifications (destinations, Send a test).
8. **Televisions and sign-in**: Televisions (code, announce), Sign-in, Away
   from home, People.
9. **Backup**: Export and import, Snapshot backups, Backing store.
10. **Help and about**: Report an issue, Decode test (Apple), About /
    version.

The read-only notice ("This device may look but not change...") shows at the
top of the Settings list on Apple when the device may not change settings.

## Tests

Only the tests that open Settings: web `tests/ui/test_settings.py`,
`test_recorder_settings.py`, `test_live_start_settings.py`,
`test_guide_sources.py`, `test_channel_language.py`, `test_away.py`,
`test_plex_signin.py`, `test_plex_recordings.py`, `test_data.py`,
`test_connect_qr.py`, `test_chrome.py`; Apple the Settings-touching tests in
`UITests/TV` and `UITests/Phone` (NoPlex, Report, the Settings parts of
TVTests/PhoneTests, the captions-on-tiles multiview tests, background play).
Each test that reaches a setting goes through its new section.
