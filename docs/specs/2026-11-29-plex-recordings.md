# Plex DVR recordings play in CouchElephant, with no stop

Status: design, 2026-11-29. Piece 4 of `2026-11-27-january-launch.md`. Plan to
follow in `docs/plans/`. Mode 1 only (Plex DVR + CouchElephant), owner
decision 2026-12-01. Mode 2 gets one notice only (see "Mode 2").

## Why

A recording Plex DVR made does not play in CouchElephant today. The home page
shows it as a locked "Plex is recording" card (`routes/tv.py` builds those
from `plex_grabs`), and once it ends it is nothing at all: CouchElephant only
lists recordings it made itself. A Plex house that uses both recorders has two
lists and one of them cannot be played here.

CouchElephant never streams video from Plex (owner rule, 2026-11-27). So the
playback has to come from files CouchElephant reads directly from the Plex
library folders it already has mounted (`/library` in Docker, see
`paths.library_dir`, `folders.library_roots`).

Success: Plex DVR starts a recording at 8:00. At 8:10 the owner opens
CouchElephant, sees the recording in the one recordings list with a small
"Plex" mark, plays it from the start, scrubs, and uses Skip ad. At 9:00 Plex
finishes, moves the file and removes the commercials. The owner is still
watching. Playback goes on from the same scene, within a quarter second, with
at most one short rebuffer and no screen back to the list. The next day the
recording plays from Plex's final file, resumes where he stopped, and Plex
knows where he stopped.

## Facts, with sources

Researched 2026-11-29. Plex's own support site refused automated fetches
(HTTP 403), so some facts come from forum threads and search summaries. Each
fact says how sure it is. The builder checks every "unconfirmed" line on the
owner's real Plex first (see "Testing", the probe step), and records the
answer in this file.

1. **In-progress recordings live in a hidden `.grab` folder at the root of the
   library folder the recording is going to.** A forum answer: "The .grab
   folder will be in the root of any directory that you store recordings to",
   and "Recordings are stored in the .grab folder while the recording is in
   progress. After a recording finishes, the file is moved to the correct
   library folder." A Linux user found it at `/mnt/usb/Media/DVR TV/.grab/`.
   Sources: forums.plex.tv/t/where-does-grab-folder-go/450770,
   forums.plex.tv/t/where-does-livetv-recording-get-saved/856534,
   forums.plex.tv/t/dvr-recordings-stuck-in-grab-folder/197346.
2. **What is inside `.grab`.** Users describe oddly named folders with a `.ts`
   file inside. **Unconfirmed:** the exact folder and file names. No source
   documents them. The design does not depend on the names (see "Finding the
   file").
3. **The recording is an MPEG transport stream.** A forum post shows
   `container="mpegts"` and `.ts` files, in the source's own codecs (MPEG-2
   for most US antenna channels). Source:
   forums.plex.tv/t/recording-file-size-and-format/903932.
4. **"Convert video while recording"** (Live TV and DVR settings, off by
   default) "will cause the video to be transcoded to H.264 in realtime while
   recording" (same thread). Plex's support page for the setting says video
   becomes H.264 in a TS container with the audio passed through (reported by
   a search summary, not read on the page). **Unconfirmed:** that the output
   is MKV. Nothing found says so. A community post-processing script that
   writes MKV is a third-party workaround, not Plex.
5. **At the end, post-processing runs and the file is moved** to its final
   place in the library ("After the recording completes, post-processing is
   performed and the file is moved to its final destination"). Source:
   forum thread in point 1 and the Plex DVR post-processing blog
   thatvirtualboy.com/plex-dvr-postprocessing-script/.
6. **Commercial removal** is a Plex Media Server feature for DVR recordings.
   The settings are Disabled, "Detect commercials and mark for skip" (leaves
   the file unchanged), and "Detect and delete commercials" (removes them from
   the file). Plex recommends the first. It can take a long time and a lot of
   CPU. Sources: support.plex.tv/articles/115003944134-removing-commercials/
   (from search summaries), techcrunch.com/2017/11/27/plexs-dvr-now-lets-you-skip-the-commercials-by-removing-them-for-you,
   digitaltrends.com/home-theater/plex-dvr-removes-commercials/.
   **Unconfirmed:** whether "delete" re-encodes the file or cuts it, and
   whether the file is replaced in place or written new. The design handles
   both. **Unconfirmed:** whether it runs before or after the move, and
   whether the item shows in the library before it finishes.
7. **Plex's API.** `GET /media/subscriptions/scheduled` returns
   `MediaGrabOperation` items with `mediaSubscriptionID`, `status` and a
   `Metadata` body (developer.plex.tv/pms). The `status` values seen are
   `scheduled` and `inprogress` (a forum script counts `inprogress`:
   forums.plex.tv/t/check-if-a-dvr-recording-is-in-progress-via-the-api/185736).
   `app/sync.py` already stores them, and already treats `complete` as a value
   (`sync.py:604`). **Unconfirmed:** what an item looks like in the library
   while the file is still in `.grab`, and whether `Media/Part/file` is set
   for it. For a finished item the standard library call
   `GET /library/metadata/{ratingKey}` returns `Media` with `Part` and the
   file path (developer.plex.tv/pms), and `viewOffset` in milliseconds.
8. **Already in this repo:** `plex.py` has `scheduled()` and
   `library_sections()` (each with its `Location` paths);
   `folders._learn_plex_roots` stores where Plex says each library folder is;
   `handover.send_positions` pushes positions with `plex.set_position`;
   `adskip.py` runs comskip on a `broadcast.ts`; `ondemand.py` makes HLS
   segments from a source file; `routes/tv.py:572` already lists Plex-recording
   rows as `recorded_by: "plex"`.

## The rule this piece follows

- **Read-only toward Plex's files.** CouchElephant never writes, renames,
  moves or deletes anything inside a Plex library folder or in `.grab`. The
  only Plex calls are the read calls above and the position call that exists
  today. (Design call. Handover of CouchElephant's own recordings still writes
  to the library; that is unchanged.)
- **Quiet.** A normal recording makes no notice. Notices appear only for the
  problems listed under "Notices".
- **No Plex, no work.** In a Mode 3 house nothing here runs, no table is
  filled, and no setting shows.
- **Mode 1 only.** In Mode 1 Plex records and CouchElephant lists, copies and
  plays its recordings. In Mode 2 CouchElephant records and Plex is not meant
  to; this piece lists no Plex DVR recordings there (see "Mode 2").

### Mode 2

In Mode 2 (CouchElephant DVR + Plex integration) Plex's own DVR is still on
inside Plex. When Plex still has recording rules of its own, CouchElephant
raises one notice: "Plex DVR still has recording rules. CouchElephant records
for you, so you can remove them in Plex." It lists no Plex DVR recordings and
copies nothing. The notice clears when Plex has no rules left. The existing
"Plex is recording" card and the overtime tuner give-back stay as they are.
(Owner decision, 2026-12-01: this replaces the earlier "both recorded the
same game" case, which no longer arises.)

## Goals

1. **One list.** Plex DVR recordings show in the same recordings list as
   CouchElephant's own, same cards, same look, a small mark saying who
   recorded it (owner decision, 2026-11-29). Same play, resume, delete and
   Skip ad controls.
2. **In progress and finished.** A Plex recording can be played from its first
   minute while Plex is still recording it, and after it ends.
3. **No stop at the move.** When Plex finishes and commercial removal changes
   the timeline, a viewer is moved to the same scene in Plex's final file.
4. **Positions agree.** Where a viewer stopped reaches Plex, and where Plex
   says it was watched reaches CouchElephant.
5. **Skip ad works** on a Plex recording while it is in progress and on the
   copy.
6. **No unbounded disk use.** The copy is removed once the final file is
   playable and nobody is using it.

## Non-goals

- No change to how Plex records. CouchElephant does not start, stop, edit or
  rebook a Plex recording from this piece.
- No Plex streaming, ever, not even as a fallback. If the file cannot be read,
  the recording shows "can't play here" with the reason.
- Plex recordings that were finished before CouchElephant was installed are
  listed and playable from the final file (no copy needed), but are not
  "followed". They are in scope only as the simple case.
- No change to Mode 3 or to recordings CouchElephant made.
- Plex's commercial markers are not read. CouchElephant finds its own breaks.
- Other people's Plex servers, remote libraries and cloud libraries. The
  library folder must be mounted into CouchElephant.

## Anti-goals (a failure even if it works)

- A Plex recording that stops, restarts from zero, or jumps to the wrong
  scene when the file moves.
- Skipping a commercial that is not one, or cutting the start of a show
  because of a bad map. A bad map must fall back to "do not move the player
  yet", never to a guess.
- Touching a Plex file or folder (write, rename, delete, lock that stops
  Plex's move).
- Filling the disk with copies of recordings nobody is watching.
- A copy of a recording kept after the user deleted it in Plex.
- A notice, banner or "Plex" word for something that went right.
- Streaming video through Plex's API.

## Design

### Where Plex recordings appear

Design call: Plex recordings use the existing `recordings` table, not a new
one, so every list, delete, resume and Skip ad route already works.

- `recorded_by` becomes a stored column (`couchelephant` default, `plex`).
  Today it is a value the list code adds on the fly.
- New columns (names are the builder's): `plex_grab_id`, `plex_section`,
  `plex_copy_state`, `plex_final_path`, `plex_map` (JSON, see "The map"),
  `plex_switch_state`, `plex_seen_at`.
- States. A Plex recording uses the same words the list already understands:
  `recording` while Plex records it (its `broadcast.ts` is the copy),
  `finished` when Plex's file is done but not yet matched to a library item,
  `in_plex` once the final file is known and playable. `in_plex` already means
  "plays from the file in the Plex folder", and `recorder.ensure_view(rec,
  rec["plex_path"])` already handles it.
- No new list mark (owner decision, 2026-12-01). In Mode 1 every listed
  recording is Plex's, so a "Plex" pill would sit on every card and say
  nothing. The existing "In Plex" pill stays as it is: it marks a Mode 2
  recording CouchElephant made and moved into Plex. The locked "Plex is
  recording" card on the home page becomes a normal card with a "Recording"
  badge that plays. The Apple apps ship in the same release, for playback of
  in-progress Plex recordings and the switch banner.

### Finding Plex recordings

Two inputs, both already there or cheap:

1. **`plex_grabs`** (synced from `/media/subscriptions/scheduled`). A grab
   with status `inprogress` that CouchElephant did not book (no `our_grabs`
   row) starts a Plex recording row. A grab CouchElephant booked through Plex
   is the old path (handover) and is left alone.
2. **The library sections**: `plex.library_sections()` gives each section's
   `Location` path. `folders._learn_plex_roots` already maps Plex's path to
   the path inside CouchElephant's container. Each section the DVR can
   record to gets its `<root>/.grab` watched.

The sync loop already runs on a timer. This piece adds a **follower tick**
every 5 seconds while at least one grab is `inprogress` (nothing at all when
none is). (Design call: 5 s is fast enough that the copy is never more than
a few seconds behind; the tick is a stat call when nothing grew.)

Finishing, in order:

- **Finished before CouchElephant knew** (no row, file in the library): a
  slow scan of each DVR target section (once an hour, and at start-up) lists
  library items whose `Media/Part/file` is a recording (Plex marks DVR items
  with an `Guid` of `plex://episode/...` plus a `grandparentTitle`, and an
  `originallyAvailableAt`; the builder confirms the DVR flag in the probe step
  and uses it). A new item becomes a row in state `in_plex`, copy not needed.
  (Design call: scan finds only DVR items, never the rest of the library.)

### Finding the file (grab to `.grab` file)

The folder and file names inside `.grab` are not documented (fact 2), so the
design matches by behavior, not by name.

For each `inprogress` grab:

1. Candidates: files under `<root>/.grab/**` for the grab's target section,
   with extension `.ts` (or any file ffprobe reads as MPEG-TS), whose size grew
   in the last 60 seconds.
2. If one candidate: that is it.
3. If several (Plex can record two channels at once): score each by
   `birth/ctime` within 2 minutes of the grab's `begins_at` (minus its
   padding), then by the MPEG-TS service name or `sdt` provider/service name
   against the channel's call sign, then by program duration. Take the best
   one that wins by a clear margin. If none wins: leave the recording
   "being made by Plex" and retry each tick for 2 minutes, then give a
   notice (see "Notices").
4. The match is stored in `plex_grab_id` and the open file in the follower.
   A later tick that sees the match change does not re-match (the file moves
   under it, see below).

If Plex's API gives `Media/Part/file` for the in-progress item (probe step
decides), that path is used first and the folder scan is the fallback.

### Following a growing `.grab` file: copy, not read in place

Design call: **copy.** CouchElephant makes its own growing copy,
`{recordings}/{uid}/broadcast.ts`, the same name and place the recorder uses,
so `recorder.ensure_view`, `adskip` and `ondemand` need no change.

Why copy and not read in place:

- Plex moves the file at the end. A viewer reading `.grab` in place loses the
  file under it, and it may never reappear under a name we can predict.
- Plex may then rewrite it (commercial removal, conversion). The copy is the
  one file whose timeline never changes under a viewer.
- ffmpeg reading a file another process is writing, and CouchElephant's own
  ad scan, both need a file that only grows. The copy is that.

How the copy follows:

- The follower opens the Plex file **read-only** and keeps the descriptor
  open (POSIX), reading from its offset to the end every tick and appending to
  the copy, then `flush`. It never takes a lock and uses no write flags on the
  Plex file.
- Plex's move at the end:
  - **Same filesystem (a rename).** The open descriptor stays valid after the
    rename. The follower drains it to the end. Nothing is lost. This is the
    expected case, because `.grab` is inside the library folder.
  - **Different filesystem (copy then delete).** The descriptor may stop at the
    old size while the new file is complete. The follower drains, then
    compares the final file's first and last megabyte with the copy, once the
    final file exists (see "The switch"). A difference is handled by the
    map (the copy is simply shorter). No byte of the copy is rewritten.
  - **Windows or a share where the open handle blocks the move.** CouchElephant
    reads with share-delete flags on Windows, and on a network mount re-opens
    by path each tick instead of holding the descriptor. The builder tests
    both.
- End of recording is decided by any of: the grab leaves `inprogress`, the
  `.grab` path disappears, or the file does not grow for 90 seconds after its
  `ends_at` plus Plex's padding. The follower then does one last drain and marks
  the copy complete (`plex_copy_state = complete`).
- If CouchElephant restarts mid-recording, it re-matches the file and **resumes
  the copy from the copy's own length**, reading from that offset in the Plex
  file (the Plex file is append-only, so byte N is the same byte). If the
  Plex file is now shorter than the copy, the copy is kept and flagged
  incomplete. No re-copy from the start.
- CPU cost: reading a file and writing it is I/O only. No transcode.

The copy keeps the source's codecs. With "Convert video while recording" on,
Plex already wrote H.264, so the copy is H.264 and the surround and stereo
rules in `2026-11-28-surround-sound.md` apply as for any recording.

### Playing the copy

The copy is a `broadcast.ts` in the recording's folder, so:

- `recorder.ensure_view` makes the viewing copy; `ondemand.py` makes segments
  with the normal 5.1 AC-3 plus AAC stereo rules.
- A growing copy uses the same "still recording" HLS the recorder uses for its
  own recordings: playable from the first segment, scrub and resume inside what
  exists, "live edge" button as today.
- Resume position is stored in `recordings.position` as today. While the row is
  on the copy it is in the **copy's timeline** and is not sent to Plex (the
  copy and Plex's final file can differ).

### Ad skipping for Plex recordings

Reuse `app/adskip.py` unchanged. It already follows a growing `broadcast.ts`
(live scan) and scans the whole file when it ends (final scan), and it
writes seconds from the start of that file. For a Plex recording that file is
the copy.

- **On the copy:** the live and final scans run exactly as for CouchElephant's
  own recordings. Break times are in the copy's timeline.
- **After the switch:** the breaks must be in the final file's timeline.
  The right answer depends on what Plex did:
  - Plex removed commercials: the final file has none left, so the breaks
    that were inside removed ranges are dropped; the rest are shifted by the
    map (below). Breaks that were not removed (Plex missed them) are kept,
    shifted. Result: Skip ad still works for what Plex left.
  - Plex did not touch the timeline (map says offset 0 throughout): the
    breaks are kept as they are.
  - A final scan of the final file is queued as well, and **replaces** the
    mapped breaks when it finishes (the row's `ads_final` flips to 1 on the
    final file). (Design call: mapping gives the viewer working buttons
    instantly, the final scan gives the true answer a few minutes later.)
- A user who turned `adskip_live` or `adskip_final` off gets what those
  settings say, for Plex recordings too.

### The map between the copy and the final file

The map is a list of **segments** (final start, final end, copy start). It
answers "this second of the final file is that second of the copy" and the
reverse. It is built by matching sound, because the copy and the final file
share the program's audio and nothing else we can trust: Plex may have cut
ranges out, re-encoded the video, changed the container, and shifted every
timestamp.

Design call: **chromaprint fingerprints, then PCM cross-correlation to
refine.** Both are ffmpeg and open-source tools CouchElephant can ship (it
already ships comskip and ffmpeg; chromaprint's `fpcalc` is MIT/LGPL and small).

Step by step:

1. **Decode.** `ffmpeg -i <file> -vn -map 0:a:0 -ac 1 -ar 11025 -f s16le -` for
   each file (about 79 MB per hour mono, streamed and never kept). Use the
   first audio stream in both files. If Plex's file has a different first
   stream than the copy (it can reorder tracks), choose the stream by
   language and codec of the copy's first track, else the first.
2. **Fingerprint.** `fpcalc -raw -length 0 -` on the stream (or chromaprint's
   library). The raw fingerprint is one 32-bit value per about 0.124 s
   (chromaprint's frame step). An hour is about 29,000 values.
3. **Anchors.** Cut the **final** file's fingerprint into windows of 64 values
   (about 8 s), one every 32 values (about 4 s).
4. **Match each window into the copy.** Slide the window across the copy's
   fingerprint and take the offset with the lowest bit error rate (Hamming
   distance over 32 bits per value, divided by 32 and by the window length).
   Accept a window when its best rate is below **0.30** and beats the second
   best by at least **0.10** (random audio sits near 0.50, a true match
   usually below 0.15). Use numpy: 29,000 offsets by 64 values by about 900
   windows is about 1.7 billion XOR-popcounts for an hour, a few seconds in
   numpy. (Design call: the builder may narrow the search around the previous
   anchor's offset, since offsets only grow at a cut, to cut this tenfold.)
5. **Segments.** Walk the anchors in order. Offset = copy position minus final
   position. Consecutive anchors with an offset within **0.25 s** of each
   other join one segment. A step to a larger offset is a cut: Plex removed
   that range of the copy. Offsets must never go down (the final file is the
   copy with ranges removed); an anchor that breaks that rule is dropped as a
   false match.
6. **Refine each cut to the sample.** Around each cut (the 4 s between the last
   anchor of one segment and the first of the next) take the 8 kHz mono PCM of
   both files, and find the exact sample where the two tracks start to differ:
   normalized cross-correlation of 1-second PCM slices, stepping forward from
   the last good anchor and back from the next one. Resolution is one sample
   (0.125 ms); the practical limit is the fingerprint hop (0.124 s) and the
   audio codec's frame (AC-3 frame is 32 ms). Target: cut points within
   **0.10 s** of the true ones.
7. **Offset within a segment** is also refined by one PCM cross-correlation per
   segment (across a 20 s slice) to settle the exact offset. This fixes the
   0.124 s fingerprint step to under **0.05 s**. It also catches a constant
   shift from container start-time differences (Plex's rewrite can change the
   first timestamp).
8. **Quality gates.** The map is `trusted` only when all hold:
   - at least **95 percent** of the final file's duration is covered by
     accepted segments;
   - no covered gap in the final file is longer than **30 s** (a gap is audio
     that did not match, for example music or silence);
   - the final file's duration is no longer than the copy's, minus the sum of
     the cut ranges, within **1 s**;
   - the total removed time is not more than **40 percent** of the copy
     (a sanity bound on a bad map).
   Otherwise the map is `untrusted` (see "When the map is not trusted").

Accuracy targets and measured results in the Docker test rig (`tests/test_audiomap_accuracy.py`):

| What | Target | Measured |
|---|---|---|
| Position error inside a matched segment | under 0.05 s, 99th percentile | 0.005 s (10 min / 1 h), 0.027 s (AAC re-encode) |
| Cut point error | under 0.10 s | 0.050 s max (49.96 ms across 3 cuts) |
| A viewer's landing scene after a switch | under 0.25 s from the same frame of audio | 0.000 s max (burned-in clock check) |
| False map accepted (wrong scene) | 0 in the test set | 0 (across 10 seed pairs) |
| Time to map a 1-hour recording | under 60 s on the test box | 42.17 s |

If the final file's audio was re-encoded (for example "Convert video while
recording" or a conversion at the end), fingerprints survive that, which is
why chromaprint is the first stage and not a raw byte or sample compare. The
PCM refine only runs near already-matched anchors, so a re-encode that adds
a small constant lag is still handled.

When the final file has the same size and the same first and last
megabyte as the copy, the map is one segment with offset 0 and the audio
match is skipped. (Design call: this is the "commercial removal was off" case,
which is the Plex default, and the common one.)

### The switch: moving a viewer to the final file

When does the final file become the source?

1. **Wait for it to be stable.** The recording's `plex_final_path` is found
   (below) and its size and mtime must not change for **120 seconds**.
   Commercial removal can still be running after the file shows in the
   library, so the file is checked again later (step 6).
2. **Find the final file.** In order: `plex.library_sections()` plus a search
   of the target section for an item whose title, `grandparentTitle` and
   `originallyAvailableAt` (or season and episode) match the grab, added
   after the recording began. Then `GET /library/metadata/{ratingKey}`, read
   `Media/Part/file`, and map Plex's path to the container path with the
   folder map already learned. The rating key is stored as `plex_rating_key`
   (the handover already has that column). If the item is not found within
   **2 hours** of the end, give a notice (see below).
3. **Build the map** (previous section). If trusted, store `plex_map`.
4. **Flip the row** to `in_plex` with `plex_path` set to the final file. The
   row keeps a `plex_switch_state` of `ready`, and a counter `source_epoch`
   goes up by 1. Every playlist and segment URL carries the epoch.
5. **Viewers.**
   - Nobody watching: nothing else happens. The next play starts on the final
     file, and the resume position is mapped from the copy's timeline.
   - Someone watching: the server tells that player in its next position
     update that the source changed and the position `q` in the final file
     (reply field `switch`: `{"epoch": n, "position": q}`). The player
     reloads the playlist for epoch n at `q`, with the same audio track and
     subtitle choice, and keeps playing. This costs one rebuffer of a second
     or two and does not leave the player. (Design call: no attempt at a
     gapless HLS discontinuity in this release; the one short rebuffer is the
     accepted cost. The builder may try `EXT-X-DISCONTINUITY` and keep it only
     if it is better on all of web, iPhone, iPad and Apple TV.)
   - If the viewer is paused: the switch is applied on resume.
   - The viewer's position: `q` is `map_forward(p)`. If `p` fell in a range
     Plex removed (a commercial the viewer was inside of), `q` is the start of
     the next kept segment. The viewer lands just after the break. This is
     what Skip ad would have done.
   - **Tell the viewer.** At the switch the player shows a short banner at
     the top or bottom edge, not over the middle of the picture: "Plex
     finished recording. You are now watching Plex's saved copy." It fades
     after about 6 seconds. If the switch skipped a commercial Plex removed,
     the banner says so ("Plex removed the ad break you were in"), so the
     jump is not a surprise. Same banner on web, iPhone, iPad and Apple TV.
     (Owner decision, 2026-12-01.)
6. **Re-check.** For the next 24 hours, on each tick the final file's size and
   mtime are looked at. A change (Plex ran commercial removal late, or
   re-encoded) sets the row back to "mapping", builds a new map on the new
   file, and switches again as above. After 24 hours with no change the map is
   final.
7. **The copy.** See "Disk use and tidy".

### When the map is not trusted

Never guess. The row stays on the copy (`plex_switch_state = held`), the copy
stays, and:

- The recording plays, from the copy, as it did while in progress.
- The final file is still listed for "play from Plex's version", but the list
  does not ask the user to choose; it is hidden behind the recording's menu
  ("Plex's cut version") and played with the start at 0, resume position
  cleared. (Design call.)
- The failure shows once as a notice (see below) and in the issue report.
- Retry the map after 1 hour, then after 24 hours, then stop.

### When Plex removes or the user deletes the file

- **Plex deletes the final file or the item** (the user deleted it in Plex, a
  Plex keep-rule ran, a "keep last N" rule): the library item is gone and
  the folder is present (the existing `_library_present` check). The row is
  removed from the list. Whatever is in `{uid}` is deleted, except while
  someone is watching: then the row stays until they stop (existing
  `watched_recently` and `ondemand.running` rule in `handover.tidy`), and a
  player sees "This recording was deleted in Plex" when it ends. (Design call:
  Plex is the owner of the library; its delete wins. Owner confirmed
  2026-12-01.)
- **While the copy is the only source** (final not found yet) and Plex deletes
  the in-progress recording (a cancel): the grab leaves the list. The row stays
  playable from the copy for **24 hours**, marked "Plex canceled this", then is
  removed. (Design call: a person who was watching should not lose the
  scene mid-playback. 24 hours is a setting; owner confirmed 2026-12-01.)
- **The user deletes it in CouchElephant.** A setting, "Deleting a Plex
  recording also deletes it in Plex", **on by default** (owner decision,
  2026-12-01), decides what Delete does. On: Delete removes the recording in
  Plex too, so it is gone from disk, plus the copy and the row; the red confirm
  says "Deletes it from CouchElephant and from Plex." Off: Delete removes the
  copy and the row only, the confirm says "Removes it from CouchElephant. Plex
  still has it.", and a second red button "Delete in Plex too" is offered.
  - **While Plex is still recording it:** with the setting on (the default),
    Delete stops and deletes the recording in Plex too, to keep it simple.
    With it off, only CouchElephant's copy and row go and Plex keeps
    recording. (Owner decision, 2026-12-01.)
  - Deleting in Plex always goes through Plex: `handover.delete`'s Plex route
    asks Plex to delete its own item (it already exists). CouchElephant still
    never removes or renames a file inside a Plex folder itself.
  - Access follows the same permission as deleting a CouchElephant recording
    from a client. A row removed only from CouchElephant is hidden (not
    recreated by the next scan) by a `hidden_plex_key` list kept in the table.
- **Disk full or copy failed:** see "Notices".

### Positions, both ways

- **CouchElephant to Plex.** `handover.send_positions` already sends
  `plex.set_position(plex_rating_key, position)` for `in_plex` rows after 60
  quiet seconds. Plex recordings use it unchanged once their row is `in_plex`
  **and the position is in the final file's timeline**. During the copy phase
  and while `held`, no position is sent (copy timeline is not Plex's). At the
  switch, the position is converted with the map before it is stored.
- **Plex to CouchElephant.** Today nothing reads Plex's position (verified by
  `grep viewOffset app`: no match). New, small: for `in_plex` Plex-recorded rows,
  the sync pass reads `viewOffset` and `lastViewedAt` from the library item
  (one request per row, at most once an hour per row, and not while someone is
  watching it in CouchElephant). If Plex's `lastViewedAt` is newer than
  `watched_at` here and the position differs by 5 seconds or more, take
  Plex's. This also applies to the final-file recordings found by the
  slow scan. (Newest watch wins, no merge; owner confirmed 2026-12-01. The
  5 second threshold matches `send_positions`.)
- A recording already played to the end in Plex shows as watched here (the
  list's existing "watched" mark), by the same read.

### Disk use and tidy rules for the copy

Design calls, all knobs in Settings under "Plex recordings":

- The copy is as large as the recording (about the same bytes as Plex's `.grab`
  file). It exists only for Plex recordings, only in Mode 1, and only
  while it is useful.
- **Make it only when needed.** The follower copies from the moment a Plex
  recording starts, because a viewer may open it at any time and the file is
  moved at the end. (Design call: copying always costs I/O and disk during
  recordings. A knob "Copy Plex recordings while they record" is on by
  default; with it off, in-progress Plex recordings are listed but not
  playable until Plex finishes, and the switch machinery is skipped.) Owner confirmed 2026-12-01: the switch stays, on by default.
- **Remove it** when all of these are true: the row is `in_plex` and trusted,
  nobody has watched it for **10 minutes** (a setting, default 10, owner
  confirmed 2026-12-01; the existing `watched_recently` idea), no on-demand run uses it, and the final file is stable. Then
  `shutil.rmtree` of `{uid}/broadcast.ts` and the viewing copy, not the row.
  (Design call: delete at once, not after the two-day keep that
  CouchElephant's own handed-over recordings use, because here the final file
  already existed before the copy was made, and the copy is a duplicate with
  no value.)
- **Keep it** while `held` (untrusted map), until a person plays the Plex
  version or 14 days pass.
- **Disk guard: Plex's own recording comes first** (owner decision,
  2026-12-01). The copy must never take the space Plex needs for the real
  recording. Before and during a copy, free space on the recordings volume
  (and on the Plex library volume when it is the same disk) is checked
  against the rest of the recording (`ends_at` minus now times the observed
  byte rate, plus 10 percent), counted twice when both files share a disk.
  If it would not fit, the copy stops first, the recording is marked "Plex is
  recording, can't copy: disk full", and a notice is raised. Plex's recording
  goes on untouched. CouchElephant's own recordings also come before the copy
  (the existing disk-space checks in the recorder apply, with the Plex copy as
  the first thing to give up).
- **Limit.** At most **2** Plex copies run at the same time by default (a knob).
  (Owner confirmed 2026-12-01: a setting, default 2.)
  A third is listed as "Plex is recording" and not copied until one finishes
  (a cold start of CouchElephant during a game day with four Plex recordings
  is the case). Priority: the one a person opened last.
- **Mapping work** (decode and fingerprint) runs at the same low priority
  `adskip` uses, one at a time, and obeys the build-guard rules the host
  already sets for heavy work (it is one ffmpeg decode of audio only, not a
  video job).
- **Orphans.** At start-up and once a day, any `{uid}` folder of a Plex recording
  that has no row, or a row Plex deleted, is removed.

### Notices (shown only on problems)

Each uses the existing `notices` table and wording rules (no jargon, one line,
what happened and what happens next). Everything else stays silent.

| When | Notice |
|---|---|
| The file for an in-progress grab was not found for 2 minutes | "Plex is recording {title} but CouchElephant can't see the file yet. It will keep looking." Clears when found. |
| The Plex library folder is not mounted or not readable | "CouchElephant can't read Plex's folder {name}. Plex recordings won't play here until it can." (uses `folders.describe` text for the fix) |
| Disk full for the copy | "Not enough room to copy {title} so it can play while recording. Plex's own recording is not affected." |
| The copy stopped early (Plex file shrank, read error) | "Part of {title} could not be copied. It plays up to {time}." |
| Final file not found 2 hours after the end | "Plex finished {title} but CouchElephant can't find the final file. The copy is still here." |
| Map not trusted | "Plex changed {title} after recording and CouchElephant could not line the two up. It plays from its own copy." |
| Plex canceled a recording a person was playing | none unless the playback ends: the player shows "Plex canceled this recording." |

No notice for: a normal copy, a normal switch, a retry that worked, a
deletion in Plex, a recording found by the slow scan.

### Settings and the web and app words

Settings page "Plex recordings", only shown in Mode 1:

- Show Plex recordings in the list (default on).
- Copy Plex recordings while they record (default on).
- Most copies at once (default 2).
- Deleting a Plex recording also deletes it in Plex (default on).
- Remove a copy this many minutes after the last watch (default 10).
- Keep a copy that was canceled in Plex for N hours (default 24).
- Look for already-finished Plex recordings (default on, once an hour).

Apple apps and web read `plex: true` from the server info (as Mode 3 adds) and
show the pill only then. No new screens in the apps beyond the pill, the
"Recording" badge on a Plex card, and the switch handling in the player.

### What can go wrong with the Plex set-up, and the answer

| Plex set-up | Result |
|---|---|
| Commercial removal off (default), convert off | Final file bytes equal the copy. One segment, offset 0, no audio match. |
| "Detect and mark for skip" | File unchanged. Same as above. Plex's markers are ignored. |
| "Detect and delete commercials" | Final is shorter. Map has cuts. Viewer lands after the break. |
| "Convert video while recording" on | `.grab` already H.264. Copy is H.264. Final the same, or re-encoded after. Map from audio. |
| A Plex post-processing script | Whatever it did. The map decides; untrusted maps hold the copy. |
| Library on a network share | Descriptor held where possible, else re-opened by path each tick. |
| Plex records two shows at once in one section | Both matched by score, both followed. |
| Recording starts before CouchElephant starts | Follower resumes from the first tick it can see. The part before is read from the file's start (the copy begins at byte 0 of the Plex file). |

## Testing

Testing is never cut (launch spec).

**Rules.** Never run a test suite inside the production container. Tests run
from the repo on the build host against test containers and test ports. The
production Plex is only touched by the one real test below, from outside, and
only reads. (Standing rule for this repo.)

**Unit and service tests**

- **A fake Plex library fixture** (extends the existing fake Plex used by the
  sync tests): a library folder with `Shows/` and `.grab/`, a fake PMS that
  serves `/media/subscriptions/scheduled`, `/library/sections`,
  `/library/metadata/{key}` and `viewOffset`. A test writer grows a `.ts` file
  in `.grab/<odd name>/` by chunks (real MPEG-TS from `teststreams.py`, cut
  into 188-byte-aligned pieces), then renames it into the library, in each
  variant: same-filesystem rename; copy then delete; rewrite with commercials
  removed (cut ranges out with ffmpeg stream copy); rewrite re-encoded (H.264
  and AAC); the file replaced in place late; the file deleted.
- **Follower:** copy equals the source byte for byte through a rename mid-read;
  resumes after a restart from its own length; survives a source that shrinks;
  two grabs at once; the file-name guess matches the right one; disk full.
- **The map:** known cuts, a ground truth built by the fixture (the fixture
  knows which ranges it removed). Checks every row of the accuracy table, on
  programs with speech, music and silence, at several lengths, with a
  re-encoded audio track, with no cut, with a cut at the very start and at the
  very end, with three cuts, and with a deliberately wrong final file (a
  different program, which must be `untrusted`).
- **Switch:** a viewer at a position inside a removed range lands after it; at
  a kept position lands on the same audio within 0.25 s; a paused viewer
  switches on resume; the epoch in URLs; position mapping both ways.
- **Positions:** `send_positions` is not called for a copy-timeline position;
  Plex `viewOffset` newer than ours is taken; ours newer is kept.
- **Ad skip:** breaks mapped by the segments, dropped when inside a cut, kept
  and shifted otherwise, and replaced by the final scan.
- **Tidy:** the copy is removed when all conditions hold and not before; the
  `held` copy kept; orphans removed; the delete rules (Plex deleted, user
  deleted in CouchElephant without and with "also in Plex").
- **Mode 3 guard:** with no Plex set, none of this code runs and no table
  changes (a Plex client that fails the test if built).
- **Mode 2:** no Plex DVR recording is listed or copied; the "Plex DVR still
  has recording rules" notice shows while Plex has rules and clears when it
  has none.
- **Read-only guard:** a test that makes the Plex folder read-only and checks
  the whole flow still works, and that no write to it was attempted (inotify
  or a mount with read-only flag).
- **Regression:** the whole existing suite, unchanged.

**Clicking the UI (never skipped)**

- **Playwright** (web): with the fake library and a growing `.grab` file, open
  the recordings list; a Plex card is there with the mark and the same look;
  click it; it plays; click Skip ad inside a break; scrub; let the fixture
  finish and move the file with commercials removed; the player keeps playing
  and lands on the same scene (the test video has a burned-in running clock
  frame so the page can read it); no notice appears; delete from the list
  asks the red question and by default leaves the file in the fake Plex
  folder; the "untrusted map" case shows its one notice and keeps playing.
- **XCUITest** (Apple, headless on the simulators in the funtimes VM): the same
  walk on iPhone, iPad and Apple TV against the test server: the pill, play,
  Skip ad, the switch while playing (the clock frame is read from the screen
  through the accessibility value the test build exposes), resume after
  leaving, delete.

**Real test on the owner's production Plex.** Before the release that carries
this:

1. **Probe first.** On the production Plex, with a real short recording going
   (a 5 to 10 minute show, booked through Plex DVR), list `.grab` from the
   CouchElephant host's view: record the real folder and file names, the real
   `status` values, whether `/library/metadata` shows the in-progress item and
   whether it gives `Media/Part/file`, and whether Plex's commercial removal
   changed the file in place or wrote a new one, and when. Write the answers
   into this spec as an addendum, replacing every "unconfirmed" above.
2. **Run it for real, twice:** once with Plex's commercial removal off and
   once on ("Detect and delete commercials"), on a show with commercials.
   Play it in CouchElephant from a few minutes in, through the move and the
   removal, on web, an iPhone and the Apple TV. Check the landing scene by
   eye, the Skip ad button, the disk use of the copy and that it is gone
   afterwards, and the position in Plex.
3. **Leave no mess:** the test recording is deleted afterwards in Plex, and no
   copy or row is left. The test runs against a staging CouchElephant
   container pointed at the real library read-only, not the production
   CouchElephant container.

Pass bar: no stop, no wrong scene, no notice on the good runs, the single
expected notice on the bad ones, and the accuracy table met.

## Build order (for the plan)

1. Probe and fixtures: the fake Plex library with growing `.grab`, the real
   probe on the owner's Plex written back into this spec.
2. Rows: `recorded_by` column, the list, the pill, the grab-to-row link, and
   the slow scan for finished items. Finished recordings play from the final
   file, with positions in both directions. (This part ships alone and is
   already useful.)
3. The follower: finding the file, the copy, restarts, the disk guard, the
   settings. Plays in progress, ad skip on the copy.
4. The map: fingerprint, anchors, cuts, refine, gates, with the accuracy tests.
5. The switch: epoch, viewer handling on web and in the apps, held state,
   late changes, ad break mapping.
6. Delete rules, tidy, notices, issue-report counts.
7. Real test, wiki, release.

Each step ships on its own if it is complete and tested.

## Docs

- Wiki: new "Plex recordings in CouchElephant" (what shows, why a copy, disk use,
  settings); update "Recording" and "Using Plex" pages; one paragraph in the
  FAQ on "why can't I stream from Plex" (it never does, by design).
- README feature list. `docs/CHANGELOG`.
- Issue reports carry counts only: Plex recordings followed, copies made, maps
  trusted or not, notices raised. Never titles, paths or file names (path
  names are scrubbed by `reportscrub`).

## Left to the builder

- Column and table names beyond those named here, and the migration.
- Whether the follower is a thread, an asyncio task or a worker with the
  recorder's tools.
- The exact numpy scheme for the anchor search, if it meets the time target.
- Whether `fpcalc` is bundled or the chromaprint library is called directly.
- The score weights for finding the right `.grab` file, if the probe shows the
  names make it simpler.
- The wording of the notices, inside the rules above.
- Whether to try an HLS discontinuity for a gapless switch (keep only if
  better on every client).

## Owner decisions on the plan (2026-12-01)

- The owner's house stays in Mode 2 while this is built. At a time the owner
  picks, it switches to Mode 1 for the real tests and then back.
- The owner books the probe recordings, and is fine with "Detect and delete
  commercials" turned on in Plex for one test recording.

## Addendum: facts checked on the owner's Plex, 2026-11-29

- `.grab` exists at the root of each DVR library folder: `video/tv/.grab` and
  `video/movie/.grab` (empty when nothing records). Names inside are still
  unseen; check during the first real test recording.
- A finished Plex DVR recording on this Plex: container `mpegts`, MPEG-2
  video, AC-3 5.1, file
  `tv/NFL Football (2002)/Season 2026/NFL Football (2002) - 2026-11-15 06 00 00 - Kansas City Chiefs at Atlanta Falcons.ts`.
  `/library/metadata/{ratingKey}` gives `Media/Part/file`.
- The owner's DVR has commercial detection OFF (`comskipEnabled=false`) and
  no post-processing script. So on this Plex the final file keeps the
  recording's timeline, and the sound-matching map is for other houses.
- Plex's support page (read 2026-11-29 with siteread): commercial removal is
  "destructive", alters the recorded file, and "requires a Plex Media Server
  capable of transcoding", so removal re-encodes. A server pref
  `DvrComskipKeepOriginal` (default False) can keep the original file; when it
  is True, CouchElephant can map against the original instead.
- `/media/subscriptions/scheduled` returned `complete` items with no
  `Metadata.title`; titles come from `plex_grabs` as today.

## Addendum: probe results, pending

The probe (`scripts/plex_probe.py`) is written and tested against the fake Plex,
but it has not been run on the owner's Plex yet (the owner books a 5 to 10
minute show through Plex DVR, and the run is on the host that runs the
CouchElephant container). Until it is, the samples in `tests/data/plex_probe/`
are synthetic (see the README there) and the facts below stay unconfirmed. Each
line says what the build uses meanwhile; the probe's `--summary` prints the
answer for each one.

Already known, so not pending: the `.grab` folder is at `video/tv/.grab`; a
finished DVR item is `mpegts`, MPEG-2 video, AC-3 5.1, with `Media/Part/file`;
the owner's DVR has `comskipEnabled=false`; complete grabs carry no
`Metadata.title`; the subscription's padding is the settings
`startOffsetMinutes` and `endOffsetMinutes` in its `Setting` list (read by
`app/sync.py` and `app/passes.py`, and checked against a live Plex on
2026-09-13), so that name is no longer a guess.

Pending, with the default in use:

| Fact | Default until the probe answers | Used by |
|---|---|---|
| File and folder names inside `.grab` | Any `.ts` file under `.grab` at any depth that grew in the last 60 s; no name is assumed | Task 14 |
| The `status` values and when each appears | `scheduled`, `inprogress`, `complete`; a grab that leaves the list or goes to `error` before `ends_at` is a cancel | Tasks 13, 18 |
| Whether `/library/metadata` lists the in-progress item and gives `Media/Part/file` | It may not. Nothing waits for it; the item appearing is only one of the end signals | Tasks 13, 17 |
| When the item appears relative to the file move | At the move or after it. The final file is stable for 120 s before anything switches | Task 17 |
| Move by rename (same inode) or copy | Either. The follower reads by offset, never by inode, and a source shorter than the copy keeps the copy | Task 15 |
| Whether commercial removal rewrites in place or writes a new file, before or after the move, and how long it takes | A late change inside 24 hours is caught by the final-file stat (size, mtime) and maps again | Tasks 17, 26 |
| The field that marks a DVR item (`is_dvr_item`) | First `Media.container` is `mpegts` and the `Part.file` ends in `.ts` | Task 6 |
| The DVR setting that says removal is on (`removal_on`) | The DVR's `comskipEnabled` setting read as true. This also holds the copy for the re-check window when Plex only marks commercials for skip, which costs disk and nothing else | Task 18 |
| Padding field names | `startOffsetMinutes` and `endOffsetMinutes`, as above | Task 13 |
| Whether `Part.file` is set while the item is in progress (`plex_grabs.part_file`) | Not used until seen; `.grab` discovery by growth and score is the path | Task 14 |

When the probe has run, replace each default in the table with the answer and
its evidence, put the scrubbed samples in `tests/data/plex_probe/` in place of
the synthetic ones, and change the plan tasks named in the last column if an
answer differs.
