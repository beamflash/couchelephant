#!/usr/bin/env python3
"""How many live channels a CouchElephant server can make at once.

Starts 1, then 2, up to --most live sessions on distinct channels at one
size, and for each count measures, per session, how many seconds of video
the server made per second of wall clock over the last 4 minutes of the run.
A count passes when every session keeps up (0.98 of real time or better).
Also notes the host's load (/proc/loadavg, and `intel_gpu_top -J` when it
is there), which only means something when this runs on the server itself.

Prints the largest passing count and writes one JSON line per count.

    scripts/live_soak.py --server http://server:8080 --key-env CE_KEY \\
        --channels 900.1,900.2,... --height 360 --most 9 --minutes 5

--key-env names an environment variable holding a paired device's key, so
the key is never on the command line. Never run it against real channels.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

PASS_RATE = 0.98
MEASURE_SECONDS = 240       # the last 4 minutes of each run are measured


class Server:
    def __init__(self, url: str, key: str | None):
        self.url, self.key = url.rstrip("/"), key

    def call(self, path: str, form: dict | None = None, raw: bool = False):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        req = urllib.request.Request(self.url + path if path.startswith("/") else path,
                                     data=data, method="POST" if data is not None else "GET")
        if self.key:
            req.add_header("Authorization", f"Bearer {self.key}")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            body = e.read()
        return body.decode("utf-8", "replace") if raw else json.loads(body or b"{}")


def media_seconds(playlist: str) -> float:
    return sum(float(m) for m in re.findall(r"^#EXTINF:([0-9.]+)", playlist, re.M))


def host_load() -> dict:
    out = {}
    try:
        with open("/proc/loadavg") as f:
            out["loadavg"] = f.read().split()[:3]
    except OSError:
        pass
    if shutil.which("intel_gpu_top"):
        try:
            r = subprocess.run(["intel_gpu_top", "-J", "-s", "1000", "-o", "-"],
                               capture_output=True, text=True, timeout=3)
            out["gpu"] = r.stdout[-4000:]
        except subprocess.TimeoutExpired as e:
            got = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            out["gpu"] = got[-4000:]
        except OSError:
            pass
    return out


def run_count(srv: Server, channels: list[str], height: int | None, minutes: float) -> dict:
    """k sessions for `minutes`; the per-session rate over the last 4 minutes."""
    sessions, refused = [], []
    for vcn in channels:
        form = {"height": str(height)} if height else {}
        d = srv.call(f"/api/tv/live/{urllib.parse.quote(vcn)}", form)
        if d.get("ok"):
            rec = d["recording"]
            index = rec["playlist"].rsplit("/", 1)[0] + "/index.m3u8"
            sessions.append({"id": rec["id"], "vcn": vcn, "index": index})
        else:
            refused.append({"vcn": vcn, "error": d.get("error")})
    stop = threading.Event()

    def keepalive():
        while not stop.wait(15):
            for s in sessions:
                srv.call(f"/api/tv/live/{s['id']}/keepalive", {"paused": "0"})
    threading.Thread(target=keepalive, daemon=True).start()
    total = minutes * 60
    window = min(MEASURE_SECONDS, total)
    try:
        time.sleep(max(0.0, total - window))
        start = {s["id"]: media_seconds(srv.call(s["index"], raw=True)) for s in sessions}
        t0 = time.time()
        load_start = host_load()
        time.sleep(window)
        wall = time.time() - t0
        rates = {}
        for s in sessions:
            made = media_seconds(srv.call(s["index"], raw=True)) - start[s["id"]]
            rates[s["vcn"]] = round(made / wall, 3) if wall else 0.0
        load_end = host_load()
    finally:
        stop.set()
        for s in sessions:
            srv.call(f"/api/tv/live/{s['id']}/stop", {})
    ok = bool(sessions) and not refused and all(r >= PASS_RATE for r in rates.values())
    return {"count": len(channels), "height": height, "rates": rates, "refused": refused,
            "pass": ok, "load_start": load_start, "load_end": load_end,
            "at": int(time.time())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--server", required=True)
    ap.add_argument("--key-env", default="", help="env variable holding a device key")
    ap.add_argument("--channels", required=True, help="comma separated, distinct")
    ap.add_argument("--height", type=int, default=0, help="0 for full size")
    ap.add_argument("--most", type=int, default=9)
    ap.add_argument("--minutes", type=float, default=5)
    ap.add_argument("--out", default="live_soak.jsonl")
    a = ap.parse_args(argv)
    channels = [c.strip() for c in a.channels.split(",") if c.strip()]
    if len(channels) < a.most:
        ap.error("--channels needs at least --most distinct channels")
    srv = Server(a.server, os.environ.get(a.key_env) if a.key_env else None)
    best = 0
    with open(a.out, "a") as out:
        for k in range(1, a.most + 1):
            got = run_count(srv, channels[:k], a.height or None, a.minutes)
            out.write(json.dumps(got) + "\n")
            out.flush()
            print(f"{k} at {a.height or 'full'}: {'pass' if got['pass'] else 'fail'} "
                  f"{got['rates']}", flush=True)
            if not got["pass"]:
                break
            best = k
            time.sleep(10)          # the tuners go back before the next count
    print(f"Largest passing count at {a.height or 'full size'}: {best}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
