# The player and the recorder never give up on a stream

Owner request 2026-12-18, after MSNBC on an IPTV playlist showed "This
channel stopped playing." Owner-approved calls are marked (owner). Calls I
made are marked (mine).

## What happened

The provider sent nothing for about 55 s. The server hung up after 15 s,
three times, and each hang-up made the proxy in front of the provider
(Dispatcharr) start over. The stream was back after about 60 s, but the
Apple TV player had already given up and showed a dead-end note.

## Rules (owner)

- Show the person when the source is causing trouble.
- Always recover. Live TV and recordings never just stop or give up. A black
  picture with a note is fine. Start again by itself as soon as the source is
  back.

## What changes

1. **Server waits longer for a playlist** (mine): up to 45 s for the first
   data after a connect, 25 s of quiet once it flows (antenna boxes keep
   15 s). Retries between rounds back off to at most 30 s (was 60 s). A
   recording's capture already retries for as long as it is wanted.
2. **Server says when the source stalls** (mine): `source_wait` (seconds of
   no data, 0 while it flows, reported once it passes 6 s) and `source_note`
   in the keepalive answer, in `/api/tv/recordings/{id}/now` and in each
   recording being made.
3. **Players never give up** (owner): web, iPhone, iPad and Apple TV show
   "The channel stopped sending. CouchElephant keeps trying and plays it
   again as soon as it comes back." over a black picture, and load the stream
   again by themselves after 2, 4, 8, 15, then every 30 s, for as long as the
   player is open. A finished recording that fails to load says "This
   recording stopped loading. Trying again." and does the same. When the
   server says the source is back, the player loads at once. A "Try now"
   button loads at once and does not stop the automatic tries.
4. A channel that never sends anything at the start still says it could not
   start (mine): there is nothing yet to recover.

## Audit of the server paths that could still stop (mine)

5. **The viewing copy is never left stopped while a recording is made.**
   After its three quick restarts, a copy that keeps failing is started again
   5, 10, 20, 40, then every 60 s, for as long as the capture runs. A copy
   that worked for 2 minutes gets its quick restarts back (a source that came
   back changed is new trouble). A copy that died with no exit code (a slip
   before ffmpeg ran) counts as stopped too. A finished recording keeps the
   old three tries; a player asking later makes it again.
6. **A capture slip is not the end of the capture.** Anything unexpected in a
   capture round (the database busy, a disk gone for a moment) is said on the
   recording and tried again after 3 s; it used to end the thread silently.
7. **A live start on a playlist gets two first-data waits** (120 s) before it
   is called failed; an antenna box keeps one minute.
8. **One recorder step that trips no longer skips the others**, and one
   recording that trips no longer stops the others being watched.
