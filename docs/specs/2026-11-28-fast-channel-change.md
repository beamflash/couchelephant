# Fast, reliable channel changes

Status: built 2026-11-28. The owner asked for the channel change "to be
optimized to be the most correct, efficient, stable and FAST", on the server
side ("not the UI, the actual channel change going on in the background"),
and for the work to go on with my own calls. Every decision below is mine.

## Why

The second check under "Before reviewer codes go out" in
`2026-11-27-january-launch.md` is "time a channel change against Channels".
Measured on production (FLEX 4K, 1.5.45, hardware encoder), from the request
to the first segment a player can load:

| Stage (s from request) | 4.1 | 5.1 | 9.1 | 19.1 |
|---|---|---|---|---|
| box picked | 0.09 | 0.01 | 0.01 | 0.01 |
| tuner's first bytes | 0.50 | 0.75 | 0.74 | 0.50 |
| ffmpeg started | 1.56 | 2.41 | 1.86 | 2.01 |
| first segment | 5.24 (broken) | 6.86 | 5.71 | 6.55 |

Channels shows a picture in about 1 to 2 seconds. The tuner is not the
problem (0.5 s). Ours was: about a second of ffprobe runs before ffmpeg
starts, ffmpeg's own five-second look at its input, and a first segment four
seconds long.

The measurement also found a bug. Every channel change to 4.1 (720p) failed
on the hardware encoder: "Access unit too large: 8192 < 11344". A tuner's
stream starts mid group of pictures, before any sequence header; the MPEG-2
decoder drops the pictures it cannot show and piles their captions onto the
first picture it can, 11 KB of them, which the VAAPI encoder refuses. The
recorder then switched EVERY later conversion to software until a restart
(production had done so earlier today).

## What changes

1. **Start on a sequence.** `app/tsstart.py` reads the stream as it arrives:
   the PAT, the PMT, and the first video packet that opens a sequence (MPEG-2
   sequence header, H.264 SPS, HEVC VPS), then the first sound packet after
   it. The converter feeds ffmpeg the PAT and PMT, then the stream from that
   packet. No dropped pictures, no piled captions, and the first picture
   decodes at once. The broadcast file is not changed (Plex gets every byte).
2. **The stream says what it is.** The sequence header gives the height and
   progressive flag (the interlace rule is the one `interlaced()` applies to
   ffprobe's answer: 1080/1088/576/480 interlaced, 720 progressive, else the
   progressive flag). The PMT names the first sound track's codec (ATSC
   stream types, DVB AC-3/E-AC-3 descriptors). ffprobe runs only when they do
   not say (H.264 interlace, an unknown private stream before the sound).
3. **A quick look.** With that start, ffmpeg reads at most 1 s and at least
   1 MB, and always past the first sound frame (`quick_probe`), instead of
   its default five seconds. Shorter looks (0.1 s, 0.2 s with 300 KB) failed
   on real stations with "sample rate not set", so they are not used.
4. **One-second first segments.** Live and recording copies open with four
   one-second segments, then four-second ones (`QUICK_SEGMENTS`,
   `-hls_init_time 1`, keyframes forced at 0, 1, 2, 3, then every 4 s). The
   on-demand path keeps its fixed four-second grid: its segment numbers are
   times. The playlist route serves `#EXT-X-TARGETDURATION` as at least 4,
   because ffmpeg starts it at 1 and a player keeps the first value it read.
5. **Failures stay small.** A hardware failure now moves only that recording
   to software, and only when ffmpeg's words name the chip and not the input
   ("Access unit too large", "sample rate not set" and the like are the
   broadcast's doing). A conversion that fails after a quick start starts
   again with ffmpeg's full look. No start found within 3 s or 8 MB: fed from
   the first byte with the old probes, exactly as before.

## Measured after (production hardware, same method)

First segment 2.2 to 3.2 s after the request on 4.1, 5.1, 19.1 and 41.1;
4.1 converts on the hardware encoder. 9.1 sends a sequence header only every
1 to 2 seconds, so its first segment is 2.7 to 4.4 s: no decoder can show a
picture before one, so that wait stays. The soak over the whole lineup is in
the release notes.

## Left as it is

- The tuner's own tune time (about 0.5 s).
- The player's start (the owner asked for the server side). A player that
  opens the live playlist now finds one-second segments a second apart.
- A pile of captions mid-recording (a signal dropout) can still fail the
  hardware encoder; that recording then goes on in software, and the next one
  uses the chip again.
