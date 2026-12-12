#!/usr/bin/env python3
"""Stands in for ffmpeg, so the suite needs no codecs and takes no time.

It keeps the one promise the recorder relies on: read the broadcast from
stdin as it arrives, grow an event playlist while it does, and close the
playlist when stdin closes.
"""
import os
import sys
import time

args = sys.argv[1:]
if "lavfi" in args:                 # the hardware encoder probe
    sys.exit(1)
if "image2" in args:                # one picture (thumbs.py): a tiny JPEG
    if os.environ.get("FAKE_FFMPEG_PICTURE_SLOW"):
        time.sleep(float(os.environ["FAKE_FFMPEG_PICTURE_SLOW"]))
    with open(args[-1], "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + b"\0" * 60 + b"\xff\xd9")
    sys.exit(0)
playlist = args[-1]
out = os.path.dirname(playlist)
if os.environ.get("FAKE_FFMPEG_FAIL"):
    # What a real ffmpeg would say on its way out, for code that reads it.
    sys.stderr.write(os.environ.get("FAKE_FFMPEG_SAY", "") + "\n")
    sys.exit(3)

with open(playlist, "w") as pl:
    pl.write("#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-TARGETDURATION:4\n"
             "#EXT-X-PLAYLIST-TYPE:EVENT\n")
    pl.flush()
    n = 0
    while True:
        chunk = sys.stdin.buffer.read1(64 * 1024)
        if not chunk:
            break
        name = f"seg{n:05d}.ts"
        # Real time on request: a one-second segment per second, so a test can
        # tell where the copy lies on the clock. Like the real encoder, the
        # segment is closed (written) at its END.
        pace = float(os.environ.get("FAKE_FFMPEG_REALTIME", "0") or 0)
        if pace:
            time.sleep(pace)
        with open(os.path.join(out, name), "wb") as seg:
            seg.write(chunk)
        pl.write(f"#EXTINF:{pace or 4:.6f},\n{name}\n")
        pl.flush()
        n += 1
    pl.write("#EXT-X-ENDLIST\n")
