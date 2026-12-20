"""An IPTV provider that answers like a real one, over real HTTP on localhost.

  /live.ts          a short MPEG-TS test pattern (video and sound)
  /hls/index.m3u8   the same picture as an HLS playlist with one segment
  /odd.mkv          Matroska with PCM sound, the kind of stream a copy can choke on
  /slow.ts          the pattern after `STATE.slow_start` seconds of nothing
  /stall.ts         the pattern again and again; nothing while `STATE.stall` is set
  /fail             always 403
Every request's path and headers are kept in `STATE.requests`.
"""
import os
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
_cache: dict[str, bytes] = {}
_hls_dir: list[str] = []


class State:
    def __init__(self):
        self.requests: list[tuple[str, dict]] = []
        self.times: list[float] = []
        self.slow_start = 3.0
        self.stall = False


def _make(kind: str) -> bytes:
    """The test pattern, made once with the real ffmpeg: two seconds, tiny."""
    if kind not in _cache:
        src = ["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15",
               "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2",
               "-c:v", "libx264", "-preset", "ultrafast"]
        if kind == "ts":
            cmd = src + ["-c:a", "aac", "-f", "mpegts", "pipe:1"]
        else:
            cmd = src + ["-c:a", "pcm_s16le", "-f", "matroska", "pipe:1"]
        _cache[kind] = subprocess.run([FFMPEG, "-v", "error", *cmd], capture_output=True,
                                      check=True).stdout
    return _cache[kind]


def _hls() -> str:
    if not _hls_dir:
        d = tempfile.mkdtemp(prefix="fake-iptv-")
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=15",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "aac", "-f", "hls", "-hls_time", "4",
                        "-hls_playlist_type", "vod", os.path.join(d, "index.m3u8")], check=True)
        _hls_dir.append(d)
    return _hls_dir[0]


class Handler(BaseHTTPRequestHandler):
    state: State

    def log_message(self, *a):
        pass

    def _send(self, body: bytes, ctype: str, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _drip(self, path):
        """A live stream that never ends, like a real provider's."""
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.end_headers()
        try:
            if path == "/slow.ts":
                time.sleep(self.state.slow_start)
            for _ in range(600):
                if self.state.stall:
                    time.sleep(0.1)
                    continue
                self.wfile.write(_make("ts"))
                self.wfile.flush()
                time.sleep(0.3)
        except OSError:
            pass

    def do_GET(self):
        path = self.path.split("?")[0]
        self.state.times.append(time.monotonic())
        self.state.requests.append((path, {k: v for k, v in self.headers.items()}))
        if path == "/live.ts":
            return self._send(_make("ts"), "video/mp2t")
        if path in ("/slow.ts", "/stall.ts"):
            return self._drip(path)
        if path == "/odd.mkv":
            return self._send(_make("mkv"), "video/x-matroska")
        if path.startswith("/hls/"):
            f = os.path.join(_hls(), os.path.basename(path))
            if os.path.isfile(f):
                with open(f, "rb") as fh:
                    kind = "application/vnd.apple.mpegurl" if f.endswith(".m3u8") else "video/mp2t"
                    return self._send(fh.read(), kind)
        self._send(b"no", "text/plain", 403 if path == "/fail" else 404)


def start(host="127.0.0.1"):
    """Run one provider on a free port. Returns (base url, stop, state)."""
    state = State()
    handler = type("IptvHandler", (Handler,), {"state": state})
    srv = ThreadingHTTPServer((host, 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def stop():
        srv.shutdown()
        srv.server_close()
        if _hls_dir:
            shutil.rmtree(_hls_dir.pop(), ignore_errors=True)
    return f"http://{host}:{srv.server_address[1]}", stop, state
