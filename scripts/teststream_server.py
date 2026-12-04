#!/usr/bin/env python3
"""Nine endless test channels on the LAN, for measuring multiview.

Makes (once, into a cache folder) a 1080i/60 and a 720p/60 MPEG-2 program
with a moving test picture and a tone, then serves a playlist of 9 channels,
900.1 to 900.9: odd ones the 1080i program, even ones the 720p one. Each
stream is the program looped for ever at its own speed. Add the playlist to
a staging CouchElephant as its only playlist box. Never a real channel.

    scripts/teststream_server.py --port 8799 [--seconds 60]
"""
import argparse
import os
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
CHANNELS = [f"900.{n}" for n in range(1, 10)]
# What each kind of program is made from: size, frame rate and the flags
# that make it interlaced.
KINDS = {
    "1080i": ("1920x1080", "30000/1001", ["-flags", "+ilme+ildct", "-top", "1"]),
    "720p": ("1280x720", "60000/1001", []),
}


def cache_dir() -> str:
    root = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(root, "couchelephant-teststreams")


def kind_of(vcn: str) -> str:
    """Odd channels are 1080i, even ones 720p."""
    return "1080i" if int(vcn.split(".")[1]) % 2 else "720p"


def program(kind: str, seconds: int, folder: str) -> str:
    """The program file for a kind, made once. Returns its path."""
    path = os.path.join(folder, f"{kind}-{seconds}s.ts")
    if os.path.exists(path):
        return path
    os.makedirs(folder, exist_ok=True)
    size, rate, laced = KINDS[kind]
    tmp = path + ".part"
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
         "-c:v", "mpeg2video", "-b:v", "12M", "-maxrate", "16M", "-bufsize", "8M",
         "-g", "15", *laced, "-c:a", "ac3", "-b:a", "192k",
         "-f", "mpegts", tmp], check=True)
    os.replace(tmp, path)
    return path


def playlist(host: str) -> str:
    lines = ["#EXTM3U"]
    for vcn in CHANNELS:
        name = f"Test {kind_of(vcn)} {vcn.split('.')[1]}"
        lines.append(f'#EXTINF:-1 tvg-id="test-{vcn}" tvg-chno="{vcn}" tvg-name="{name}",{name}')
        lines.append(f"http://{host}/stream/{vcn}")
    return "\n".join(lines) + "\n"


def make_handler(files: dict):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/playlist.m3u":
                body = playlist(self.headers.get("Host") or "localhost").encode()
                self.send_response(200)
                self.send_header("Content-Type", "audio/x-mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            vcn = self.path.rsplit("/", 1)[-1]
            if not self.path.startswith("/stream/") or vcn not in CHANNELS:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            # The program at its own speed, looped for as long as the reader stays.
            proc = subprocess.Popen(
                [FFMPEG, "-hide_banner", "-loglevel", "error", "-re", "-stream_loop", "-1",
                 "-i", files[kind_of(vcn)], "-c", "copy", "-f", "mpegts", "pipe:1"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                while True:
                    chunk = proc.stdout.read(188 * 64)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except OSError:
                pass            # the reader hung up
            finally:
                proc.kill()
                proc.wait()
    return Handler


def serve(port: int, seconds: int, folder: str | None = None, host: str = "0.0.0.0"):
    """Make the programs, then serve. Returns the server (not yet serving)."""
    folder = folder or cache_dir()
    files = {k: program(k, seconds, folder) for k in KINDS}
    srv = ThreadingHTTPServer((host, port), make_handler(files))
    srv.daemon_threads = True
    return srv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--seconds", type=int, default=60, help="length of each program")
    ap.add_argument("--cache", default=None, help="where the programs are kept")
    a = ap.parse_args(argv)
    srv = serve(a.port, a.seconds, a.cache)
    print(f"Serving 9 test channels: http://<this machine>:{a.port}/playlist.m3u", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
