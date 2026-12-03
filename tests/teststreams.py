"""Real MPEG-TS test programs with a clock in the picture and a tune in the sound.

The clock is the point. The top 16 rows of every frame carry 16 black or white
blocks that spell the tenths of a second since the program began, so a test
can read ANY frame and know exactly where in the program it came from, whatever
was cut out before it. The sound is made from the seed (a new chord every
quarter second), so two programs with different seeds never sound alike and a
cut of one still sounds like itself.

This calls the real ffmpeg on PATH. The suite points COUCHELEPHANT_FFMPEG at a
fake, so that variable is not used here. `available()` says whether the real
one is there; tests skip when it is not.
"""
import os
import shutil
import struct
import subprocess
import tempfile

import numpy as np

W, H = 320, 180
FPS = 25
RATE = 48000
BLOCK = 20          # pixel width of one clock bit
BITS = 16


def available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _bin(name: str) -> str:
    return shutil.which(name) or name


def _clock_row(tenths: int) -> np.ndarray:
    row = np.zeros(W, dtype=np.uint8)
    for bit in range(BITS):
        on = (tenths >> bit) & 1
        row[bit * BLOCK:(bit + 1) * BLOCK] = 235 if on else 16
    return row


def _in_break(t: float, breaks) -> int:
    """The index (1-based) of the break that holds time t, or 0."""
    for i, (a, b) in enumerate(breaks, 1):
        if a <= t < b:
            return i
    return 0


def _chord_audio(seconds: float, seed: int, breaks) -> np.ndarray:
    """Mono 48 kHz float samples. A chord per 0.25 s from the seed."""
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    out = np.zeros(n)
    scale = np.array([0, 2, 4, 7, 9, 12, 14, 16, 19, 21, 24])    # pentatonic
    step = int(RATE * 0.25)
    music_at = seconds * 0.3
    quiet_at = seconds * 0.7

    def chord(k: int, s: int, melodic: bool) -> np.ndarray:
        rng = np.random.default_rng([s, k])
        notes = rng.choice(scale, size=3, replace=False)
        lo = k * step
        hi = min(n, lo + step)
        tt = t[lo:hi] - t[lo]
        wave = np.zeros(hi - lo)
        for j, semi in enumerate(notes):
            f = 220.0 * 2 ** (semi / 12.0)
            wave += np.sin(2 * np.pi * f * tt) / (j + 1.5)
            if melodic:
                wave += 0.4 * np.sin(2 * np.pi * 2 * f * tt) / (j + 2)
        return wave * np.exp(-tt * 3.0) * 0.25

    for k in range((n + step - 1) // step):
        sec = k * 0.25
        which = _in_break(sec, breaks)
        s = seed + 1000 * which
        melodic = music_at <= sec < music_at + 20
        out[k * step:min(n, (k + 1) * step)] = chord(k, s, melodic)
    if seconds >= 40:
        out[int(quiet_at * RATE):int((quiet_at + 10) * RATE)] = 0.0
    return out


def _video_chunks(seconds: float, seed: int, clock: bool, breaks):
    """Raw gray frames, one second at a time."""
    frames = int(seconds * FPS)
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:H, 0:W]
    for sec in range((frames + FPS - 1) // FPS):
        t0 = sec
        which = _in_break(t0 + 0.5, breaks)
        phase = rng.integers(0, 255)
        base = ((xx * (1 + which) + yy * 2 + phase) % 160 + 40).astype(np.uint8)
        if which:
            a, b = breaks[which - 1]
            if t0 < a + 0.5 or t0 + 1 > b - 0.5:
                base[:] = 16                       # black at both ends of a break
        buf = []
        for f in range(sec * FPS, min(frames, (sec + 1) * FPS)):
            fr = base.copy()
            if clock:
                fr[:16] = _clock_row(int(round(f / FPS * 10)))
            buf.append(fr.tobytes())
        yield b"".join(buf)


def program(path: str, seconds: int, seed: int, *, video: str = "mpeg2",
            audio: str = "ac3", clock: bool = True, breaks=()) -> None:
    """Write a real MPEG-TS file of `seconds` seconds."""
    breaks = list(breaks)
    vcodec = {"mpeg2": ["-c:v", "mpeg2video", "-b:v", "1500k", "-bf", "0"],
              "h264": ["-c:v", "libx264", "-preset", "ultrafast",
                       "-keyint_min", str(FPS), "-sc_threshold", "0"]}[video]
    acodec = {"ac3": ["-c:a", "ac3", "-b:a", "128k"],
              "aac": ["-c:a", "aac", "-b:a", "96k"]}[audio]
    pcm = _chord_audio(seconds, seed, breaks)
    with tempfile.TemporaryDirectory() as tmp:
        raw = os.path.join(tmp, "a.s16")
        with open(raw, "wb") as fh:
            fh.write((np.clip(pcm, -1, 1) * 32000).astype("<i2").tobytes())
        cmd = [_bin("ffmpeg"), "-v", "error", "-y",
               "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{W}x{H}",
               "-r", str(FPS), "-i", "pipe:0",
               "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", raw,
               "-pix_fmt", "yuv420p", "-g", str(FPS), *vcodec,
               "-ac", "2", *acodec, "-t", str(seconds),
               "-f", "mpegts", path]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for chunk in _video_chunks(seconds, seed, clock, breaks):
                p.stdin.write(chunk)
            p.stdin.close()
        except BrokenPipeError:
            pass
        err = p.stderr.read().decode(errors="replace")
        if p.wait() != 0:
            raise RuntimeError(f"ffmpeg failed making a test program: {err[:400]}")


def duration(path: str) -> float:
    out = subprocess.run([_bin("ffprobe"), "-v", "error", "-show_entries",
                          "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def _codecs(path: str) -> tuple[str, str]:
    out = subprocess.run([_bin("ffprobe"), "-v", "error", "-show_entries",
                          "stream=codec_name", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True).stdout.replace(",", " ").split()
    return (next((c for c in out if c in ("mpeg2video", "h264")), "mpeg2video"),
            next((c for c in out if c in ("ac3", "aac")), "ac3"))


def cut(src: str, dest: str, remove) -> list[tuple[float, float, float]]:
    """The same program with the ranges removed, at whole seconds.

    Returns the true segments `(final_start, final_end, copy_start)`: where each
    kept stretch sits in the result, and where it began in the source.

    This re-encodes the kept stretches (same codecs as the source) instead of
    copying streams. A stream copy leaves the picture a fraction of a second
    behind the sound after every join, which would put the truth a test checks
    against out by more than the accuracy being measured.
    """
    total = int(round(duration(src)))
    gone = sorted((int(a), int(b)) for a, b in remove)
    keep, at, pos = [], 0, 0
    truth = []
    for a, b in gone:
        if a > at:
            keep.append((at, a))
        at = max(at, b)
    if at < total:
        keep.append((at, total))
    for a, b in keep:
        truth.append((float(pos), float(pos + b - a), float(a)))
        pos += b - a
    expr = "+".join(f"between(t,{a},{b})" for a, b in keep) or "0"
    vc, ac = _codecs(src)
    vopt = (["-c:v", "libx264", "-preset", "ultrafast"] if vc == "h264"
            else ["-c:v", "mpeg2video", "-b:v", "1500k", "-bf", "0"])
    aopt = ["-c:a", "aac", "-b:a", "96k"] if ac == "aac" else ["-c:a", "ac3", "-b:a", "128k"]
    subprocess.run([_bin("ffmpeg"), "-v", "error", "-y", "-i", src,
                    "-vf", f"setpts=PTS-STARTPTS,select='{expr}',setpts=N/({FPS}*TB)",
                    "-af", f"asetpts=PTS-STARTPTS,aselect='{expr}',"
                           f"asetpts=N/({RATE}*TB)",
                    "-r", str(FPS), "-g", str(FPS), *vopt, *aopt,
                    "-f", "mpegts", dest], check=True)
    return truth


def reencode(src: str, dest: str) -> None:
    """H.264 and AAC, the way a transcode would leave it."""
    subprocess.run([_bin("ffmpeg"), "-v", "error", "-y", "-i", src,
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    "-b:a", "96k", "-f", "mpegts", dest], check=True)


def frame_at(path: str, seconds: float) -> bytes:
    """One frame as PNG bytes."""
    return subprocess.run([_bin("ffmpeg"), "-v", "error", "-i", path,
                           "-ss", f"{seconds:.3f}", "-frames:v", "1", "-f", "image2pipe",
                           "-c:v", "png", "pipe:1"],
                          capture_output=True, check=True).stdout


def read_clock(frame_png: bytes) -> float:
    """Seconds since the program start, read from the clock blocks."""
    w, h = struct.unpack(">II", frame_png[16:24])
    raw = subprocess.run([_bin("ffmpeg"), "-v", "error", "-i", "pipe:0",
                          "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"],
                         input=frame_png, capture_output=True, check=True).stdout
    img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w)
    row = img[max(1, h // 22)]               # the middle of the top 16 rows
    tenths = 0
    for bit in range(BITS):
        x = int((bit + 0.5) * BLOCK * w / W)
        if row[x] > 128:
            tenths |= 1 << bit
    return tenths / 10.0
