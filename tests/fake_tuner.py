"""An HDHomeRun that answers like the real one.

Served over real HTTP on localhost, so `tuner.py` and the capture are run
through httpx and not mocked away. Reproduced from the real box:
  - `/lineup.json` lists each channel with the URL it streams from
  - `/status.json` has one row per tuner, and a busy one carries `VctNumber`
  - a stream is an endless body, and ends only when the reader hangs up
  - with every tuner busy, the stream answers 503
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CHUNK = b"\x47" + b"\x00" * 187          # one MPEG-TS packet, more or less


class State:
    def __init__(self):
        self.url = ""
        self.reset()

    def reset(self):
        self.total = 4
        self.plex_holds = []        # channel numbers Plex has a tuner on
        self.streams = []           # every channel number ever streamed, in order
        self.live = []              # channel numbers streaming right now
        self.silent = False         # connect, then send nothing
        self.empty = False          # answer 200 with no body at all, like Threadfin
        self.extra = []             # lineup rows a test adds: DRM, ATSC 3.0
        self.device_id = "FAKE0001"
        self.name = "Fake HDHomeRun"
        self.lineup = None          # (number, name) pairs; None means the module's LINEUP
        self.discover = True        # False: /discover.json answers 404, like some emulators
        self.status = True          # False: /status.json answers 404
        self.status_delay = 0       # seconds /status.json sleeps before it answers
        self.status_hits = 0        # how many times /status.json was asked
        self.stall_until = 0        # epoch seconds: streams send nothing until then
        self.trickle = 0            # bytes a second the empty stream sends; 0 is as fast as it goes


STATE = State()

LINEUP = [("5.1", "KCTV"), ("9.1", "KMBC"), ("41.1", "KSHB")]

# Real pictures, for the Apple apps' clicking tests: each stream is a test
# pattern made by ffmpeg as it is sent, a different colour per channel, at
# the speed of a broadcast. The unit tests keep the cheap empty packets.
VIDEO = os.environ.get("FAKE_TUNER_VIDEO") == "1"
# How big a picture it is. The defaults are a broadcast's own; the public demo
# turns them down (FAKE_TUNER_SIZE=640x360, FAKE_TUNER_RATE=24,
# FAKE_TUNER_BITRATE=1M) so a small server can make a few at once.
SIZE = os.environ.get("FAKE_TUNER_SIZE", "1280x720")
RATE = os.environ.get("FAKE_TUNER_RATE", "30000/1001")
BITRATE = os.environ.get("FAKE_TUNER_BITRATE", "4M")


def _parity(b):
    """A caption byte with the odd parity bit CEA-608 asks for."""
    return b | (0x80 if bin(b).count("1") % 2 == 0 else 0)


def _pair(a, b):
    return bytes((_parity(a), _parity(b)))


def _caption_cycle():
    """One field-1 byte pair for each picture of a 10 second cycle: a roll-up
    caption that says a line of text, holds it, then clears it."""
    text = "THIS IS A TEST CAPTION ON TV"
    text += " " * (len(text) % 2)
    null = _pair(0, 0)
    frames = [null] * 300
    frames[20] = frames[21] = _pair(0x14, 0x25)            # RU2: roll up, 2 rows
    for k in range(0, len(text), 2):
        frames[30 + k // 2 * 2] = _pair(ord(text[k]), ord(text[k + 1]))
    frames[240] = frames[241] = _pair(0x14, 0x2C)          # EDM: erase the display
    return frames


_CAPTIONS = _caption_cycle()
_UNIT = re.compile(rb"\x00\x00\x01[\x00\xb3\xb8]")
_SLICE = re.compile(rb"\x00\x00\x01[\x01-\xaf]")


def _with_captions(src, dst):
    """Copies an MPEG-2 video stream, giving every picture its ATSC caption
    bytes (field 1 is the cycle above, field 2 is empty), where a broadcast
    carries them: user data between the picture's header and its first slice."""
    buf = b""
    n = 0
    try:
        while True:
            chunk = src.read(65536)
            if not chunk:
                break
            buf += chunk
            starts = [m.start() for m in _UNIT.finditer(buf)]
            if len(starts) < 2:
                continue
            out = [buf[:starts[0]]]
            for i in range(len(starts) - 1):
                unit = buf[starts[i]:starts[i + 1]]
                if unit[3] == 0:
                    m = _SLICE.search(unit)
                    if m:
                        f1 = _CAPTIONS[n % len(_CAPTIONS)]
                        data = (b"\x00\x00\x01\xb2GA94\x03\xc2\xff"
                                + b"\xfc" + f1 + b"\xfd" + _pair(0, 0) + b"\xff")
                        unit = unit[:m.start()] + data + unit[m.start():]
                    n += 1
                out.append(unit)
            dst.write(b"".join(out))
            dst.flush()
            buf = buf[starts[-1]:]
        dst.write(buf)
    except OSError:
        pass
    finally:
        try:
            dst.close()
        except OSError:
            pass


class _Pattern:
    """A picture maker: ffmpeg's test pattern with broadcast captions put in,
    then paced at the speed of a broadcast. Quacks like the one process it
    used to be (stdout, kill, wait)."""

    def __init__(self, vcn):
        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        hue = (sum(map(ord, vcn)) * 47) % 360
        self.first = subprocess.Popen(
            [ffmpeg, "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", f"testsrc2=size={SIZE}:rate={RATE}",
             "-vf", f"hue=h={hue}", "-c:v", "mpeg2video", "-b:v", BITRATE, "-g", "15",
             "-bf", "0", "-f", "mpeg2video", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.second = subprocess.Popen(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-re",
             "-fflags", "+genpts", "-framerate", RATE, "-f", "mpegvideo", "-i", "pipe:0",
             "-re", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
             "-map", "0:v", "-map", "1:a", "-c:v", "copy",
             "-c:a", "ac3", "-b:a", "192k", "-f", "mpegts", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.stdout = self.second.stdout
        self.feeder = threading.Thread(
            target=_with_captions, args=(self.first.stdout, self.second.stdin), daemon=True)
        self.feeder.start()

    def kill(self):
        self.second.kill()
        self.first.kill()

    def wait(self):
        self.second.wait()
        self.first.wait()
        self.feeder.join(2)


def _pattern(vcn):
    return _Pattern(vcn)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/lineup.json":
            st = self.state
            rows = [{"GuideNumber": n, "GuideName": name, "VideoCodec": "MPEG2",
                     "AudioCodec": "AC3", "URL": f"{st.url}/auto/v{n}"}
                    for n, name in (LINEUP if st.lineup is None else st.lineup)]
            return self._json(rows + st.extra)
        if self.path == "/discover.json" and self.state.discover:
            st = self.state
            return self._json({"DeviceID": st.device_id, "FriendlyName": st.name,
                               "ModelNumber": "HDFX-4K", "FirmwareVersion": "20240101",
                               "TunerCount": st.total, "BaseURL": st.url,
                               "LineupURL": f"{st.url}/lineup.json"})
        if self.path == "/status.json" and self.state.status:
            st = self.state
            st.status_hits += 1
            if st.status_delay:
                time.sleep(st.status_delay)
            busy = list(st.plex_holds) + list(st.live)
            rows = [{"Resource": f"tuner{i}", "VctNumber": v}
                    for i, v in enumerate(busy)]
            rows += [{"Resource": f"tuner{i}"} for i in range(len(busy), st.total)]
            return self._json(rows[:max(st.total, len(busy))])
        if self.path.startswith("/auto/v"):
            st = self.state
            if len(st.plex_holds) + len(st.live) >= st.total:
                self.send_response(503)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            vcn = self.path[len("/auto/v"):]
            if st.empty:
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            st.streams.append(vcn)
            # This test's list: a stream the last test left ends later, and
            # must not take an entry off the next test's list.
            live = st.live
            live.append(vcn)
            maker = _pattern(vcn) if VIDEO else None
            try:
                self.send_response(200)
                self.send_header("Content-Type", "video/mpeg")
                self.end_headers()
                while True:
                    if maker:
                        chunk = maker.stdout.read(188 * 64)
                        if not chunk:
                            break
                        # A stall drops what the picture made, like a signal
                        # that went away, so the hole is real on resume.
                        if time.time() >= st.stall_until:
                            self.wfile.write(chunk)
                        continue
                    if not st.silent and time.time() >= st.stall_until:
                        self.wfile.write(CHUNK * 40)
                        self.wfile.flush()
                    # A slow feed leaves no backlog for a stall to hide in.
                    time.sleep(len(CHUNK) * 40 / st.trickle if st.trickle else 0.02)
            except OSError:
                pass                # the reader hung up, which is how it ends
            finally:
                if maker:
                    maker.kill()
                    maker.wait()
                live.remove(vcn)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


def start_box(host="127.0.0.1", state=None, device_id="FAKE0001", lineup=None,
              discover=True, status=True, total=None, name=None):
    """Run one fake box on a free port. Returns (url, stop, state). Start it
    twice for a house with two boxes; each has its own state."""
    state = state or State()
    state.device_id = device_id
    if name:
        state.name = name
    state.discover = discover
    state.status = status
    if lineup is not None:
        state.lineup = lineup
    if total is not None:
        state.total = total
    handler = type("BoxHandler", (Handler,), {"state": state})
    srv = ThreadingHTTPServer((host, 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state.url = f"http://{host}:{srv.server_address[1]}"

    def stop():
        srv.shutdown()
        srv.server_close()          # the port refuses at once, like a box that died
    return state.url, stop, state


def start(host="127.0.0.1"):
    """The default box, on the module's STATE. Returns (url, stop)."""
    url, stop, _ = start_box(host, state=STATE)
    return url, stop
