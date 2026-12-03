# Pending wiki updates for Plex recordings

Apply these changes to `ce-wiki-pages` at release time and trigger the GitHub
Site workflow (`wiki_build.py`). CouchElephant is a standalone, free, open
source DVR server; keep Plex clearly scoped as optional in every edit.

## 1. New page

Copy `docs/wiki-pending/Plex-recordings-in-CouchElephant.md` to
`ce-wiki-pages/Plex-recordings-in-CouchElephant.md`.

## 2. `_Sidebar.md`

Add `[[Plex recordings in CouchElephant|Plex-recordings-in-CouchElephant]]`
directly under `[[Connect to Plex (optional)|Connect-to-Plex]]`:

```markdown
- [[Connect to Plex (optional)|Connect-to-Plex]]
- [[Plex recordings in CouchElephant|Plex-recordings-in-CouchElephant]]
```

## 3. `Connect-to-Plex.md`

Add a section after **Recording folders** (for optional Mode 1 houses where
Plex makes the recordings):

```markdown
## Read-only access for Plex recordings

If Plex makes your recordings (Mode 1, **Who makes a new recording** set to
**Plex**), CouchElephant can still list and play them in its web pages and apps,
even while Plex is still recording. Mount your Plex TV and Movies library
folders where CouchElephant can read them (read-only is enough). CouchElephant
never writes, renames, moves, deletes or locks files inside a Plex folder. See
[[Plex recordings in CouchElephant|Plex-recordings-in-CouchElephant]].
```

## 4. `Record-your-teams.md`

In **Who makes the recording** / **Where recordings are kept**, update the
Plex-records-it note to point to the new page:

```markdown
When **Who makes a new recording** is set to **Plex** (Mode 1), CouchElephant
still lists and plays finished and in-progress Plex recordings through a
temporary read-only copy, then switches viewers to Plex's saved file. See
[[Plex recordings in CouchElephant|Plex-recordings-in-CouchElephant]].
```

## 5. `Notices-and-alerts.md`

Add the six Mode 1 notices and the Mode 2 rules notice to the notice tables,
linking to `[[Plex recordings in CouchElephant|Plex-recordings-in-CouchElephant]]`:

```markdown
| **Can't read a Plex folder** | CouchElephant cannot read a Plex TV or Movies folder on disk. | Mount the folder read-only where CouchElephant can read it or run the permission hint shown in the notice. |
| **Can't see a Plex recording file yet** | Plex started a recording, but CouchElephant has not found the growing `.grab` file within 2 minutes. | Nothing. Clears automatically when the file appears. |
| **Not enough room to copy a Plex recording** | Free space on the recordings volume is too low for a temporary copy; Plex's own recording is unaffected. | Free space on the recordings volume or lower **Most copies at once** under **Settings, Recording, Plex recordings**. |
| **Part of a Plex recording could not be copied** | The `.grab` file shrank or stopped early; the partial copy plays up to the copied time. | Wait for Plex's final file or check disk/mount stability. |
| **Can't find Plex's final recording file** | 2 hours after the recording ended, CouchElephant still could not locate Plex's saved file. | CouchElephant keeps playing its copy. Check the Plex library mount and logs if it persists. |
| **Playing a Plex recording from its copy** | Plex altered or cut commercials from the final file and the sound match was not confident. | CouchElephant keeps playing its copy and offers **Plex's cut version** in the menu. |
| **Plex DVR still has recording rules. CouchElephant records for you, so you can remove them in Plex.** | Mode 2 only: CouchElephant is set to record, and Plex still has its own recording rules. | Open Plex, then Live TV and DVR, then Manage Recordings, and remove rules CouchElephant did not make. |
```

## 6. `The-apps.md`

Update the **Home** and **Top Shelf (Apple TV)** bullets (for optional Mode 1
Plex houses; houses without Plex are unchanged):

- Under **The four tabs** -> **Home**: replace the sentence saying in-progress
  Plex recordings show a lock and cannot play until finished with:

```markdown
  In a Plex house where Plex makes recordings (Mode 1), Plex recordings appear
  here too and play from the start while recording when copying is on. When Plex
  finishes a recording you are watching, the player moves to Plex's saved copy
  and briefly shows a banner at the edge of the screen: "Plex finished
  recording. You are now watching Plex's saved copy." (and "Plex removed the ad
  break you were in." if Plex cut a commercial you were inside).
```

- Under **Top Shelf (Apple TV)**: replace the final sentence saying Plex
  recordings are not listed with:

```markdown
  In a Mode 1 Plex house, finished and in-progress Plex recordings appear here
  too when **Show Plex recordings in the list** is on.
```

## 7. `Troubleshooting.md`

Add a new section before **Still stuck**:

```markdown
## Why CouchElephant never streams video from Plex

CouchElephant never proxies or streams video from Plex's server, by design. It
reads Plex's library and `.grab` files locally and read-only so playback,
seeking, live start-from-beginning, and ad skipping work reliably without Plex
transcoding or dropping the stream. If a Plex recording cannot play here, mount
your Plex library folders read-only where CouchElephant can read them and
check the **Can't read a Plex folder** notice. See
[[Plex recordings in CouchElephant|Plex-recordings-in-CouchElephant]].
```

## 8. `Changelog.md`

Note the release summary entry for 1.5.59 (linking to
`[[Plex recordings in CouchElephant|Plex-recordings-in-CouchElephant]]` once the
release ships).
