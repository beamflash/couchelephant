# Plex recordings in CouchElephant

This page is only for houses where Plex's DVR makes the recordings (**Mode 1**).
CouchElephant is a free, open source DVR server that works without Plex. See
[[Install]] and [[Connect to Plex|Connect-to-Plex]].

When **Who makes a new recording** is set to **Plex** under **Settings,
Recording, CouchElephant DVR** (and CouchElephant has a recordings folder),
CouchElephant lists and plays Plex DVR recordings in the same **Home** and
**Recordings** lists as everything else, on the web and in the iPhone, iPad and
Apple TV apps.

## What shows

- **While Plex is recording.** Every in-progress Plex DVR grab appears in the
  recordings list and on **Home**. When copying is on, you can play it from the
  start, scrub, and skip ads while Plex is still recording.
- **Finished Plex recordings.** Finished recordings move seamlessly to Plex's
  saved file, and an hourly scan finds already-finished Plex DVR recordings in
  your TV and Movies libraries.
- **No separate mark.** Plex recordings appear alongside CouchElephant's own
  recordings without an extra badge.
- **Folder access.** CouchElephant must be able to read your Plex TV and Movies
  library folders on disk (mounted read-only is enough). If it cannot read a
  folder, the recording stays locked and shows **Can't play here: this
  recording's file is not in a folder CouchElephant can read.**

## Why CouchElephant makes a copy while Plex records

Plex writes an in-progress recording inside a hidden `.grab` folder and moves
it into the library when the broadcast ends. Afterward, Plex may also remove
commercials or re-encode the file.

CouchElephant keeps Plex's folders strictly read-only, never locks a file in
Plex, and **never streams video from Plex**. Instead, while Plex is recording:

1. CouchElephant finds the growing `.grab` file read-only and appends bytes into
   its own recordings folder (`broadcast.ts`).
2. Viewing segments and live ad-break markers are built from that copy, so
   playback starts from the beginning and **Skip ad** works while the show is
   still on the air.
3. When Plex finishes and saves the final file, CouchElephant waits 120 seconds
   for the file size and timestamp to settle.
4. If the final file matches the copy byte-for-byte (the common case when
   commercial removal is off), CouchElephant switches straight to Plex's saved
   file.
5. If Plex modified or cut commercials from the file, CouchElephant aligns its
   copy to Plex's file by sound (`fpcalc` audio fingerprints and PCM matching),
   remaps your resume position and ad breaks, and moves any active viewer onto
   Plex's saved copy at the same scene (or right after a removed break). The
   player briefly shows: `"Plex finished recording. You are now watching Plex's
   saved copy."` (plus `"Plex removed the ad break you were in."` when
   applicable).
6. If the sound match is not confident, CouchElephant does not guess. It keeps
   playing its own copy, raises a notice, and offers Plex's file separately in
   the recording menu as **Plex's cut version** (playing from 0 without
   changing your resume position).

## Disk use, positions, and deleting

- **Disk use.** An active copy takes about the same space as Plex's `.grab`
  file, only while needed.
- **Plex's recording comes first.** Before and during every copy, CouchElephant
  checks free space for the rest of Plex's recording (counted twice when both
  folders share a volume) and for CouchElephant's own running recordings. If
  space runs short, the copy stops first so Plex's recording is unaffected.
- **Automatic cleanup.** Once the recording is on Plex's final file and nobody
  has watched for the configured idle time (default 10 minutes), CouchElephant
  deletes its copy (keeping it through a 24-hour re-check window if Plex
  commercial removal is enabled). Held copies are removed after you play
  **Plex's cut version** or after 14 days.
- **Two-way watch positions.** While on the copy, your resume point stays in
  CouchElephant. Once switched to Plex's saved file, positions sync both ways:
  where you stop in CouchElephant goes to Plex, and a newer watch position or
  watched mark in Plex comes back to CouchElephant.
- **Deletes.** Deleting in CouchElephant follows the setting below. If a
  recording is deleted in Plex (by you or by a Plex keep rule), CouchElephant
  removes it from the list (waiting if someone is actively watching it, then
  showing `"This recording was deleted in Plex."`). If Plex cancels an
  in-progress recording, the copy stays playable for the configured keep hours
  marked `"Plex canceled this"` (`"Plex canceled this recording."` in the
  player).

## Settings

These settings appear under **Settings, Recording, Plex recordings** only in
Mode 1 (when **Who makes a new recording** is **Plex**):

| Setting | Default | What it does |
| --- | --- | --- |
| **Show Plex recordings in the list** | On | Shows finished and in-progress Plex DVR recordings in CouchElephant's lists. |
| **Copy Plex recordings while they record** | On | Copies Plex's `.grab` file read-only while recording so you can play from the start and skip ads live. When off, in-progress Plex recordings stay unplayable until Plex finishes. |
| **Most copies at once** | `2` | Maximum number of active copies at once (1 to 8). Extra recordings wait, prioritized by most recently watched then earliest start. |
| **Deleting a Plex recording also deletes it in Plex** | On | When on, deleting a Plex recording in CouchElephant also asks Plex to delete it (and stops an in-progress recording in Plex). When off, only CouchElephant's copy and row are removed and hidden here while Plex keeps the recording (finished rows also offer **Delete in Plex too**). |
| **Remove a copy this many minutes after the last watch** | `10` | Minutes after the last viewer stops watching before a switched copy is deleted (0 to 1440). |
| **Keep a copy that was canceled in Plex for N hours** | `24` | Hours to keep a copy playable after Plex cancels an in-progress recording (0 to 720). |
| **Look for already-finished Plex recordings** | On | Checked once an hour. Scans your Plex TV and Movies libraries for finished DVR recordings not yet listed. |

## Notices

Normal copies, switches, and deletes stay silent. A notice appears on the sync
badge only when something needs attention:

| Notice | Exact message | What it means and what to do |
| --- | --- | --- |
| **Can't read a Plex folder** | `CouchElephant can't read Plex's folder {name}. Plex recordings won't play here until it can.` | CouchElephant cannot list or read a Plex library folder. Mount the folder read-only where CouchElephant can reach it or fix read permissions as shown in the notice hint. |
| **Can't see a Plex recording file yet** | `Plex is recording {title} but CouchElephant can't see the file yet. It will keep looking.` | Plex started recording, but no growing `.ts` file appeared under `.grab` within 2 minutes. Clears automatically when the file appears. |
| **Not enough room to copy a Plex recording** | `Not enough room to copy {title} so it can play while recording. Plex's own recording is not affected.` | The disk guard stopped or skipped the copy to protect Plex's recording. Free space on the recordings volume or lower **Most copies at once**. |
| **Part of a Plex recording could not be copied** | `Part of {title} could not be copied. It plays up to {time}.` | The `.grab` file shrank or stopped growing early. The partial copy plays up to `{time}`; clears once Plex's final file takes over. |
| **Can't find Plex's final recording file** | `Plex finished {title} but CouchElephant can't find the final file. The copy is still here.` | 2 hours after the recording ended, CouchElephant still could not match Plex's final library file on disk. CouchElephant keeps playing its copy. |
| **Playing a Plex recording from its copy** | `Plex changed {title} after recording and CouchElephant could not line the two up. It plays from its own copy.` | Plex altered or re-encoded the file after recording and the sound match was not confident. CouchElephant keeps playing its copy, retries at 1 hour and 24 hours, and offers **Plex's cut version** in the menu. |

In **Mode 2** (when CouchElephant makes new recordings instead of Plex), one
notice watches for leftover Plex rules:

| Notice | Detail and hint | What it means |
| --- | --- | --- |
| **Plex DVR still has recording rules. CouchElephant records for you, so you can remove them in Plex.** | `Rules in Plex's own DVR can record the same games a second time.` Hint: `Open Plex, then Live TV and DVR, then Manage Recordings, and remove the rules CouchElephant did not make.` | Plex still holds recording rules of its own while CouchElephant is set as the recorder. Remove those rules in Plex so games are not recorded twice. |
