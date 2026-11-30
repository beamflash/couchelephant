#!/usr/bin/env python3
"""The real ffmpeg, except that a plain `-c copy` fails, as a stream whose
sound cannot go into MPEG-TS does. Its words carry the whole command, address
included, so a test can prove they never reach a log or a recording."""
import os
import shutil
import sys

args = sys.argv[1:]
# One line per start, so a test can see the copy and then the retry.
if os.environ.get("FAKE_FFMPEG_CALLS"):
    with open(os.environ["FAKE_FFMPEG_CALLS"], "a") as f:
        f.write(("aac" if "aac" in args else "copy") + "\n")
if os.environ.get("FAKE_FFMPEG_NO_OPEN"):
    # The input never opened: what a 403 or a refused connection looks like.
    sys.stderr.write("Server returned 403 Forbidden: " + " ".join(args) + "\n")
    sys.exit(1)
if os.environ.get("FAKE_FFMPEG_ALWAYS_FAIL"):
    sys.stderr.write("Input #0, mpegts, from 'x':\ncould not open: " + " ".join(args) + "\n")
    sys.exit(1)
if any(a == "-c" and b == "copy" for a, b in zip(args, args[1:])):
    sys.stderr.write("Input #0, matroska,webm, from 'x':\n")
    sys.stderr.write("could not write header: " + " ".join(args) + "\n")
    sys.exit(1)
real = os.environ.get("REAL_FFMPEG") or shutil.which("ffmpeg")
os.execv(real, [real, *args])
