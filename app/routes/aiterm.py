"""Admin-only xterm.js WebSocket terminal backed by a scoped local PTY."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shlex
import shutil
import signal
import struct
import subprocess
import threading
import urllib.parse
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import aiservices, auth, demo, exposure
from ._shared import current_user

try:
    import fcntl
    import pty
    import termios
except ImportError:  # Windows native server
    fcntl = None  # type: ignore[assignment]
    pty = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

log = logging.getLogger("couchelephant.aiterm")

router = APIRouter()

IDLE_TIMEOUT_SECONDS = 600
_MAX_INPUT_BYTES = 65536
_OUT_QUEUE_MAX = 256
_OUT_RESUME_WATERMARK = 128

_PRESETS: dict[str, dict[str, Any]] = {
    "shell": {"provider": None, "args": (), "hint": ""},
    "login_claude": {
        "provider": "cli_claude",
        "args": ("auth", "login"),
        "hint": "Claude CLI (claude) is not installed yet. Install it here, then run: claude auth login",
    },
    "login_codex": {
        "provider": "cli_codex",
        "args": ("login", "--device-auth"),
        "hint": "Codex CLI (codex) is not installed yet. Install with: npm install -g @openai/codex && codex login --device-auth",
    },
    "login_agy": {
        "provider": "cli_agy",
        # The link is printed, never opened: a browser would open on the
        # server's own screen, not the owner's.
        "args": ("login", "--no-browser"),
        "hint": "AGY CLI (agy) is not installed yet. Install it here, then run: agy login --no-browser",
    },
    "login_opencode": {
        "provider": "cli_opencode",
        "args": ("auth", "login"),
        "hint": "OpenCode (opencode) is not installed yet. Install with: npm install -g opencode-ai && opencode auth login",
    },
    "status_claude": {
        "provider": "cli_claude",
        "args": ("auth", "status"),
        "hint": "Claude CLI (claude) is not installed yet.",
    },
    "status_codex": {
        "provider": "cli_codex",
        "args": ("login", "status"),
        "hint": "Codex CLI (codex) is not installed yet. Install with: npm install -g @openai/codex",
    },
    "status_agy": {
        "provider": "cli_agy",
        "args": ("models",),
        "hint": "AGY CLI (agy) is not installed yet.",
    },
    "status_opencode": {
        "provider": "cli_opencode",
        "args": ("auth", "list"),
        "hint": "OpenCode (opencode) is not installed yet. Install with: npm install -g opencode-ai",
    },
}

_session_lock = threading.Lock()
_state_lock = threading.Lock()
_active_proc: subprocess.Popen[bytes] | None = None
_active_master_fd: int | None = None
_active_loop: asyncio.AbstractEventLoop | None = None
_active_stop: asyncio.Event | None = None


def available() -> bool:
    """Return True when local PTY support is available on this platform."""
    return os.name != "nt" and pty is not None and termios is not None and fcntl is not None


def _same_origin_ok(websocket: WebSocket) -> bool:
    origin = (websocket.headers.get("origin") or "").strip()
    host = (websocket.headers.get("host") or "").strip().lower()
    if not origin or not host or origin.lower() == "null":
        return False
    try:
        parsed = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    origin_scheme = parsed.scheme.lower()
    if origin_scheme not in ("http", "https"):
        return False
    if (
        parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        return False
    ws_scheme = (websocket.url.scheme or "").lower()
    if ws_scheme == "wss" and origin_scheme != "https":
        return False
    return parsed.netloc.lower() == host


def _authorized(websocket: WebSocket) -> tuple[bool, str]:
    if not available():
        return False, "Terminal unavailable on this platform"
    if demo.enabled():
        return False, "Disabled in demo mode"
    if exposure.away_on() and not exposure.is_home(websocket):
        return False, "Not available away from home"
    if not _same_origin_ok(websocket):
        return False, "Invalid origin"
    if auth.mode() != "none":
        user = current_user(websocket)
        if not user or user.get("role") != "admin":
            return False, "Administrators only"
    return True, ""


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    if fcntl is None or termios is None:
        return
    cols = max(10, min(500, int(cols)))
    rows = max(4, min(200, int(rows)))
    winsize = struct.pack("HHHH", rows, cols, 0, 0)
    with contextlib.suppress(OSError):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)


async def _write_pty(loop: asyncio.AbstractEventLoop, fd: int, data: bytes) -> bool:
    """Write all bytes to non-blocking PTY master fd; return False on closed/broken fd."""
    view = memoryview(data)
    while view:
        try:
            written = os.write(fd, view)
            if written <= 0:
                return False
            view = view[written:]
        except BlockingIOError:
            ready = asyncio.Event()
            try:
                loop.add_writer(fd, ready.set)
            except Exception:
                return False
            try:
                await ready.wait()
            finally:
                with contextlib.suppress(Exception):
                    loop.remove_writer(fd)
        except OSError:
            return False
    return True


def _attach_ctty() -> None:
    if fcntl is not None and termios is not None:
        try:
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        except OSError:
            pass


def _build_command(preset: str, env: dict[str, str]) -> list[str]:
    shell_bin = shutil.which("bash") or shutil.which("sh") or "/bin/sh"
    spec = _PRESETS.get(preset, _PRESETS["shell"])
    provider_id = spec["provider"]
    if not provider_id:
        return [shell_bin]

    cli_path = ""
    with contextlib.suppress(Exception):
        cli_path = aiservices.get_provider(provider_id).get("cli_path", "")
    bin_path = aiservices.find_cli_binary(provider_id, cli_path, env)
    if bin_path:
        cmd_str = " ".join(shlex.quote(part) for part in (bin_path, *spec["args"]))
        script = f"{cmd_str}; exec {shlex.quote(shell_bin)}"
    else:
        script = f"printf '%s\\n\\n' {shlex.quote(spec['hint'])}; exec {shlex.quote(shell_bin)}"
    return [shell_bin, "-c", script]


def _close_fd(fd: int | None) -> None:
    if fd is not None:
        with contextlib.suppress(OSError):
            os.close(fd)


def _pop_active_fd(expected_fd: int | None = None) -> int | None:
    global _active_master_fd
    with _state_lock:
        fd = _active_master_fd
        if fd is None or (expected_fd is not None and fd != expected_fd):
            return None
        _active_master_fd = None
        return fd


def _terminate_process(proc: subprocess.Popen[bytes] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    pid = proc.pid
    # Interactive shells ignore SIGTERM; SIGHUP ends them cleanly before SIGKILL.
    for sig, wait_s in ((signal.SIGHUP, 0.4), (signal.SIGTERM, 0.4), (signal.SIGKILL, 1.0)):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            break
        except OSError:
            with contextlib.suppress(OSError):
                proc.terminate() if sig != signal.SIGKILL else proc.kill()
        try:
            proc.wait(timeout=wait_s)
            return
        except subprocess.TimeoutExpired:
            continue
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=0.5)


def shutdown() -> None:
    """Terminate and reap any live AI terminal PTY session on server shutdown."""
    global _active_proc
    with _state_lock:
        proc = _active_proc
        loop = _active_loop
        stop = _active_stop
    # Kill the child first so slave EOF unwinds the active handler without stealing its FD.
    _terminate_process(proc)
    if loop is not None and not loop.is_closed():
        if stop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(stop.set)
    else:
        with _state_lock:
            if _active_proc is proc:
                _active_proc = None
        _close_fd(_pop_active_fd())


@router.websocket("/ws/settings/ai-terminal")
async def ai_terminal(websocket: WebSocket, preset: str = "shell") -> None:
    """Admin-only WebSocket bridging xterm.js to a scoped local PTY."""
    global _active_proc, _active_master_fd, _active_loop, _active_stop

    ok, reason = _authorized(websocket)
    if not ok:
        await websocket.close(code=1008, reason=reason)
        return

    if not _session_lock.acquire(blocking=False):
        await websocket.close(code=1008, reason="Terminal session already active")
        return

    master_fd: int | None = None
    slave_fd: int | None = None
    proc: subprocess.Popen[bytes] | None = None
    registered = False
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    reader_active = False

    def _pause_reader() -> None:
        nonlocal reader_active
        if reader_active and master_fd is not None:
            with contextlib.suppress(Exception):
                loop.remove_reader(master_fd)
            reader_active = False

    try:
        env = aiservices.cli_env()
        env.setdefault("TERM", "xterm-256color")
        env.setdefault("COLORTERM", "truecolor")
        cwd = aiservices.ai_home()
        cmd = _build_command(preset, env)

        master_fd, slave_fd = pty.openpty()
        _set_winsize(master_fd, 80, 24)
        proc = subprocess.Popen(
            cmd,
            cwd=cwd if os.path.isdir(cwd) else None,
            env=env,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            start_new_session=True,
            preexec_fn=_attach_ctty,
            close_fds=True,
        )
        _close_fd(slave_fd)
        slave_fd = None

        with _state_lock:
            _active_proc = proc
            _active_master_fd = master_fd
            _active_loop = loop
            _active_stop = stop_event
        registered = True

        os.set_blocking(master_fd, False)
        out_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=_OUT_QUEUE_MAX + 1)
        in_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=64)
        pty_eof = False

        def _on_pty_readable() -> None:
            nonlocal pty_eof
            if out_q.qsize() >= _OUT_QUEUE_MAX:
                _pause_reader()
                return
            try:
                data = os.read(master_fd, 4096)
            except BlockingIOError:
                return
            except OSError:
                data = b""
            if not data:
                pty_eof = True
                _pause_reader()
                out_q.put_nowait(None)
                return
            out_q.put_nowait(data)
            if out_q.qsize() >= _OUT_QUEUE_MAX:
                _pause_reader()

        def _resume_reader() -> None:
            nonlocal reader_active
            if not reader_active and not pty_eof and master_fd is not None:
                with contextlib.suppress(Exception):
                    loop.add_reader(master_fd, _on_pty_readable)
                    reader_active = True

        _resume_reader()
        await websocket.accept()
        last_activity = loop.time()

        async def _pty_to_ws() -> None:
            nonlocal last_activity
            while True:
                chunk = await out_q.get()
                if chunk is None:
                    break
                if not pty_eof and out_q.qsize() <= _OUT_RESUME_WATERMARK:
                    _resume_reader()
                last_activity = loop.time()
                try:
                    await websocket.send_bytes(chunk)
                except (WebSocketDisconnect, RuntimeError):
                    break

        async def _pty_writer() -> None:
            while True:
                data = await in_q.get()
                if not await _write_pty(loop, master_fd, data):
                    break

        async def _ws_to_pty() -> None:
            nonlocal last_activity
            while True:
                try:
                    msg = await websocket.receive()
                except (WebSocketDisconnect, RuntimeError):
                    break
                if msg.get("type") == "websocket.disconnect":
                    break
                raw_bytes = msg.get("bytes")
                if raw_bytes is not None:
                    if not raw_bytes or len(raw_bytes) > _MAX_INPUT_BYTES:
                        continue
                    last_activity = loop.time()
                    await in_q.put(raw_bytes)
                    continue
                text = msg.get("text")
                if not text:
                    continue
                encoded = text.encode("utf-8", errors="replace")
                if len(encoded) > _MAX_INPUT_BYTES:
                    continue
                if text.startswith("{"):
                    try:
                        payload = json.loads(text)
                    except json.JSONDecodeError:
                        payload = None
                    if isinstance(payload, dict):
                        kind = payload.get("type")
                        if kind == "resize":
                            cols = payload.get("cols")
                            rows = payload.get("rows")
                            if not isinstance(cols, bool) and not isinstance(rows, bool):
                                with contextlib.suppress(TypeError, ValueError, OverflowError):
                                    _set_winsize(master_fd, int(cols), int(rows))
                            continue
                        if kind == "input" and isinstance(payload.get("data"), str):
                            data_bytes = payload["data"].encode("utf-8")
                            if not data_bytes or len(data_bytes) > _MAX_INPUT_BYTES:
                                continue
                            last_activity = loop.time()
                            await in_q.put(data_bytes)
                            continue
                last_activity = loop.time()
                await in_q.put(encoded)

        async def _idle_watch() -> None:
            poll = min(15.0, max(0.02, IDLE_TIMEOUT_SECONDS / 4))
            while True:
                await asyncio.sleep(poll)
                if loop.time() - last_activity >= IDLE_TIMEOUT_SECONDS:
                    break

        tasks = [
            asyncio.create_task(_pty_to_ws()),
            asyncio.create_task(_pty_writer()),
            asyncio.create_task(_ws_to_pty()),
            asyncio.create_task(_idle_watch()),
            asyncio.create_task(stop_event.wait()),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in (*done, *pending):
            with contextlib.suppress(BaseException):
                await task
        with contextlib.suppress(Exception):
            await websocket.close(code=1000)
    finally:
        try:
            _pause_reader()
            with contextlib.suppress(Exception):
                if master_fd is not None:
                    loop.remove_writer(master_fd)
            _close_fd(slave_fd)
            if registered:
                _close_fd(_pop_active_fd(master_fd))
            elif master_fd is not None:
                _close_fd(master_fd)
            try:
                await asyncio.to_thread(_terminate_process, proc)
            except asyncio.CancelledError:
                _terminate_process(proc)
                raise
            finally:
                with _state_lock:
                    if _active_proc is proc:
                        _active_proc = None
                    if _active_loop is loop:
                        _active_loop = None
                    if _active_stop is stop_event:
                        _active_stop = None
        finally:
            _session_lock.release()
