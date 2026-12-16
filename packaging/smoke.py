"""Start a frozen build and check it works.

    python packaging/smoke.py <path-to-executable>

Exits 0 and prints "smoke ok" on success.
"""
import os
import random
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


def _free_port() -> int:
    """A free port below the range the OS hands to outgoing connections
    (macOS 49152 and up, Linux 32768 and up). A port picked from that range
    was once taken by an outgoing connection before the server bound it."""
    for port in random.sample(range(20000, 32000), 200):
        with socket.socket() as s:
            try:
                s.bind(("0.0.0.0", port))
            except OSError:
                continue
            return port
    raise SystemExit("no free port between 20000 and 32000")


def _get(url: str) -> int:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status


def _wait_for(url: str, proc: subprocess.Popen, seconds: int = 60) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"server exited early with {proc.returncode}")
        try:
            if _get(url) == 200:
                return
        except OSError:
            time.sleep(0.5)
    raise SystemExit(f"no answer from {url} in {seconds}s")


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise SystemExit("server did not stop on terminate") from None


def _check_comskip(path: Path) -> None:
    """comskip only has to start. Its usage exit status is normal; a missing
    library, a missing file, a hang or silence is not."""
    try:
        done = subprocess.run([str(path), "--help"], capture_output=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired) as err:
        raise SystemExit(f"comskip did not start: {err!r}") from None
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    # 127 is Unix "not found"; 0xC0000135 is Windows "a DLL is missing".
    if done.returncode in (127, 0xC0000135, -1073741515) or "error while loading shared libraries" in text \
            or "Library not loaded" in text:
        raise SystemExit(f"comskip cannot load its libraries (exit {done.returncode}): {text.strip()[:300]}")
    if not text.strip():
        raise SystemExit("comskip printed nothing, so it did not really run")


def _check_fpcalc(path: Path) -> None:
    """fpcalc must start and print its version without missing libraries."""
    try:
        done = subprocess.run([str(path), "-version"], capture_output=True, timeout=60)
    except (FileNotFoundError, subprocess.TimeoutExpired) as err:
        raise SystemExit(f"fpcalc did not start: {err!r}") from None
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    if done.returncode != 0 or not text.strip():
        raise SystemExit(f"fpcalc -version failed (exit {done.returncode}): {text.strip()[:300]}")


def main(exe_arg: str) -> int:
    exe = Path(exe_arg).resolve()
    if not exe.is_file():
        raise SystemExit(f"no such file: {exe}")
    suffix = ".exe" if os.name == "nt" else ""
    bin_dir = exe.parent / "bin"
    with tempfile.TemporaryDirectory() as data:
        env = dict(os.environ, COUCHELEPHANT_DATA=data)
        for key in ("COUCHELEPHANT_DB", "COUCHELEPHANT_FFMPEG",
                    "COUCHELEPHANT_FFPROBE", "COUCHELEPHANT_COMSKIP",
                    "COUCHELEPHANT_FPCALC"):
            env.pop(key, None)       # the build must use what is inside it
        # A port can still be taken between the check and the bind; that is
        # the runner's luck, not the build's, so it gets a new port.
        for attempt in range(3):
            port = _free_port()
            proc = subprocess.Popen([str(exe), "--port", str(port), "--no-open"], env=env)
            try:
                # app.web imports zeroconf at module level, so a build that
                # lost it never answers here.
                _wait_for(f"http://127.0.0.1:{port}/api/tv/hello", proc)
                break
            except SystemExit as err:
                if "exited early" not in str(err) or attempt == 2:
                    if proc.poll() is None:
                        _stop(proc)
                    raise
                print(f"port {port} was taken, trying another", flush=True)
        try:
            base = f"http://127.0.0.1:{port}"
            if _get(f"{base}/static/css/app.css") != 200:
                raise SystemExit("static files are missing from the build")
            # Renders a time, so a build with no time zone data fails here.
            if _get(f"{base}/welcome") != 200:
                raise SystemExit("/welcome did not render (time zone data or templates missing)")
        finally:
            _stop(proc)
        if not (Path(data) / "couchelephant.db").is_file():
            raise SystemExit("couchelephant.db was not made in the data folder")
    for name in ("ffmpeg", "ffprobe"):
        done = subprocess.run([str(bin_dir / (name + suffix)), "-version"],
                              capture_output=True, timeout=60)
        if done.returncode != 0:
            raise SystemExit(f"{name} -version failed")
    _check_comskip(bin_dir / ("comskip" + suffix))
    _check_fpcalc(bin_dir / ("fpcalc" + suffix))
    print("smoke ok")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    raise SystemExit(main(sys.argv[1]))
