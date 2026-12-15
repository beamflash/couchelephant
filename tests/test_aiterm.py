"""Tests for the admin-only xterm.js AI tools web terminal and Docker AI env."""

from __future__ import annotations

import json
import os
import subprocess
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import aiservices, auth, db, exposure, ratelimit
from app.web import app


@pytest.fixture(autouse=True)
def _isolated_network(monkeypatch, tmp_path):
    from app import announce, paths

    monkeypatch.setattr(paths, "_in_container", lambda: False)
    monkeypatch.setattr(announce, "_host_network", lambda: False)
    monkeypatch.setattr(exposure, "_adapters", lambda: [])
    monkeypatch.setattr(exposure, "_route_files", lambda: [])
    exposure.clear_cache()
    ratelimit.reset()

    ai_dir = tmp_path / "ai_home"
    ai_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("COUCHELEPHANT_AI_HOME", str(ai_dir))
    yield
    from app.routes import aiterm

    aiterm.shutdown()
    exposure.clear_cache()
    ratelimit.reset()


def _client_at(
    addr: str = "192.168.1.5",
    origin: str | None = "http://testserver",
    host: str = "testserver",
) -> TestClient:
    async def shim(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": (addr, 4321)}
        await app(scope, receive, send)

    c = TestClient(shim, base_url=f"http://{host}")
    c.headers["Host"] = host
    if origin is not None:
        c.headers["Origin"] = origin
    return c


def _recv_until(ws, needle: bytes, max_chunks: int = 80) -> bytes:
    buf = bytearray()
    for _ in range(max_chunks):
        msg = ws.receive()
        if msg.get("type") == "websocket.close":
            break
        chunk = msg.get("bytes")
        if chunk is None and msg.get("text") is not None:
            chunk = msg["text"].encode("utf-8")
        if chunk:
            buf.extend(chunk)
            if needle in buf:
                return bytes(buf)
    raise AssertionError(f"Did not receive {needle!r}; got {bytes(buf)!r}")


def _assert_rejected(client: TestClient, path: str = "/ws/settings/ai-terminal") -> None:
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(path) as ws:
            ws.receive()
    assert exc.value.code == 1008


def test_demo_mode_rejects_websocket(monkeypatch):
    monkeypatch.setenv("COUCHELEPHANT_DEMO", "1")
    c = _client_at("192.168.1.5")
    _assert_rejected(c)


def test_away_remote_request_rejects_websocket():
    db.set_setting("away_mode", "1")
    remote = _client_at("8.8.8.8")
    _assert_rejected(remote)


def test_auth_gates_require_admin_when_enabled():
    db.set_setting("auth_mode", "local")
    admin_id = auth.create_user("owner", "a-good-password", role="admin")
    viewer_id = auth.create_user("kid", "a-good-password", role="viewer")
    user_id = auth.create_user("member", "a-good-password", role="user")

    # Unauthenticated rejected
    _assert_rejected(_client_at())

    # Viewer and regular user rejected
    for uid in (viewer_id, user_id):
        c = _client_at()
        c.cookies.set(auth.SESSION_COOKIE, auth.create_session(uid))
        _assert_rejected(c)

    # Admin accepted
    admin_client = _client_at()
    admin_client.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))
    with admin_client.websocket_connect("/ws/settings/ai-terminal") as ws:
        ws.send_text("echo ADMIN_OK\n")
        out = _recv_until(ws, b"ADMIN_OK")
        assert b"ADMIN_OK" in out
        ws.send_text("exit\n")


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "http://evil.example",
        "https://testserver:9999",
        "http://testserver/extra",
        "http://testserver?x=1",
        "http://user@testserver",
    ],
)
def test_bad_or_missing_origin_rejected(origin):
    c = _client_at(origin=origin)
    _assert_rejected(c)


def test_wss_rejects_http_origin():
    async def shim(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": ("192.168.1.5", 4321), "scheme": "wss"}
        await app(scope, receive, send)

    c = TestClient(shim, base_url="https://testserver")
    c.headers["Host"] = "testserver"
    c.headers["Origin"] = "http://testserver"
    _assert_rejected(c)


def test_single_session_lock_and_clean_reap():
    from app.routes import aiterm

    c1 = _client_at()
    c2 = _client_at()
    child_pid = None

    with c1.websocket_connect("/ws/settings/ai-terminal") as ws1:
        ws1.send_text("echo PID=$$\n")
        out = _recv_until(ws1, b"PID=")
        # Also confirm a second concurrent connection is rejected
        _assert_rejected(c2)

        # Grab active pid tracked by aiterm
        proc = aiterm._active_proc
        assert proc is not None
        child_pid = proc.pid
        assert b"PID=" in out

    # After disconnecting, child must be terminated and reaped quickly
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if aiterm._active_proc is None:
            break
        time.sleep(0.05)
    assert aiterm._active_proc is None
    with pytest.raises(ChildProcessError):
        os.waitpid(child_pid, os.WNOHANG)

    # And a new connection is accepted right away
    with c2.websocket_connect("/ws/settings/ai-terminal") as ws2:
        ws2.send_text("echo REOPEN_OK\n")
        assert b"REOPEN_OK" in _recv_until(ws2, b"REOPEN_OK")
        ws2.send_text("exit\n")


def test_pty_env_isolation_resize_and_echo(monkeypatch):
    monkeypatch.setenv("PLEX_TOKEN", "super-secret-plex-token")
    monkeypatch.setenv("COUCHELEPHANT_SECRET_TEST", "super-secret-ce")

    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal") as ws:
        ws.send_text(json.dumps({"type": "resize", "cols": 100, "rows": 30}))
        ws.send_text(
            "printf 'OUT_'\"HOME=%s|PLEX=%s|CE=%s|DONE\\n\" "
            '"$HOME" "$PLEX_TOKEN" "$COUCHELEPHANT_SECRET_TEST"\n'
        )
        out = _recv_until(ws, b"OUT_HOME=")
        if b"|DONE" not in out:
            out += _recv_until(ws, b"|DONE")
        expected_home = aiservices.ai_home().encode("utf-8")
        assert expected_home in out
        assert b"OUT_HOME=" in out
        assert b"|PLEX=|CE=|DONE" in out
        assert b"super-secret-plex-token" not in out
        assert b"super-secret-ce" not in out

        ws.send_text("stty size\n")
        size_out = _recv_until(ws, b"30 100")
        assert b"30 100" in size_out
        ws.send_text("exit\n")


def test_away_mode_allows_home_request():
    db.set_setting("away_mode", "1")
    home = _client_at("192.168.1.5")
    with home.websocket_connect("/ws/settings/ai-terminal") as ws:
        ws.send_text("echo AT_HOME_OK\n")
        assert b"AT_HOME_OK" in _recv_until(ws, b"AT_HOME_OK")
        ws.send_text("exit\n")


def test_present_cli_preset_runs_command(monkeypatch, tmp_path):
    from app.routes import aiterm

    fake_cli = tmp_path / "claude"
    fake_cli.write_text("#!/bin/sh\necho CLI_RAN:$*\n")
    fake_cli.chmod(0o755)
    monkeypatch.setattr(aiservices, "find_cli_binary", lambda *_args, **_kw: str(fake_cli))

    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal?preset=status_claude") as ws:
        out = _recv_until(ws, b"CLI_RAN:auth status")
        assert b"CLI_RAN:auth status" in out
        ws.send_text("exit\n")

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and aiterm._active_proc is not None:
        time.sleep(0.05)

    with c.websocket_connect("/ws/settings/ai-terminal?preset=status_agy") as ws:
        ws.send_text("exit\n")
        out = _recv_until(ws, b"CLI_RAN:")
        assert b"CLI_RAN:models" in out


def test_unknown_preset_falls_back_safely():
    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal?preset=bad;echo%20PWNED") as ws:
        ws.send_text("echo SAFE_'SHELL'\n")
        out = _recv_until(ws, b"SAFE_SHELL")
        assert b"PWNED" not in out
        ws.send_text("exit\n")


def test_idle_timeout_closes_session_and_reaps(monkeypatch):
    from app.routes import aiterm

    monkeypatch.setattr(aiterm, "IDLE_TIMEOUT_SECONDS", 0.25)
    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal") as ws:
        proc = aiterm._active_proc
        assert proc is not None
        pid = proc.pid
        deadline = time.monotonic() + 3.0
        closed = False
        while time.monotonic() < deadline:
            msg = ws.receive()
            if msg.get("type") == "websocket.close":
                closed = True
                break
        assert closed
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and aiterm._active_proc is not None:
        time.sleep(0.05)
    assert aiterm._active_proc is None
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


def test_missing_cli_preset_prints_install_hint_without_crashing(monkeypatch):
    monkeypatch.setattr(aiservices, "find_cli_binary", lambda *_args, **_kw: "")
    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal?preset=login_claude") as ws:
        out = _recv_until(ws, b"not installed")
        assert b"claude" in out.lower()
        ws.send_text("echo STILL_ALIVE\n")
        assert b"STILL_ALIVE" in _recv_until(ws, b"STILL_ALIVE")
        ws.send_text("exit\n")


def test_unavailable_pty_rejected_cleanly(monkeypatch):
    from app.routes import aiterm

    monkeypatch.setattr(aiterm, "pty", None)
    assert aiterm.available() is False
    _assert_rejected(_client_at())


def _pw(tmp_path):
    p = tmp_path / "passwd"
    p.write_text("root:x:0:0:root:/root:/bin/bash\n")
    return p


def _gr(tmp_path):
    g = tmp_path / "group"
    g.write_text("root:x:0:\n")
    return g


def test_docker_entrypoint_creates_and_chowns_ai_dirs(tmp_path):
    entry = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "docker-entrypoint.sh",
    )
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "id").write_text("#!/bin/sh\necho 0\n")
    (bin_ / "setpriv").write_text('#!/bin/sh\necho "setpriv $*"\n')
    (bin_ / "chown").write_text('#!/bin/sh\necho "chown $*"\n')
    for f in bin_.iterdir():
        f.chmod(0o755)

    data = tmp_path / "data"
    data.mkdir()
    res = subprocess.run(
        ["sh", entry, "echo", "started"],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_}:/usr/bin:/bin",
            "CE_OWNED_DIRS": str(data),
            "CE_HOME": str(data),
            "CE_DRI_DIR": str(tmp_path / "none"),
            "PUID": "99",
            "PGID": "100",
            "CE_PASSWD_FILE": str(_pw(tmp_path)),
            "CE_GROUP_FILE": str(_gr(tmp_path)),
        },
    )
    assert res.returncode == 0
    for rel in (
        "ai",
        "ai/.local/bin",
        "ai/npm-global/bin",
        "ai/.config",
        "ai/.local/share",
        "ai/.cache",
    ):
        assert (data / rel).is_dir()
    assert "chown -h 99:100" in res.stdout


def test_large_paste_over_8kb_does_not_crash():
    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal") as ws:
        # Send >10 KB multi-line payload in a single frame (exceeds 4 KB PTY buffer).
        lines = "".join(["A" * 59 + "\n"] * 170)  # 170 * 60 = 10,200 bytes
        payload = f"wc -c << 'EOF_BIG'\n{lines}EOF_BIG\n"
        assert len(payload) > 8192
        ws.send_text(payload)
        out = _recv_until(ws, b"10200", max_chunks=2000)
        assert b"10200" in out

        # Oversized frame (> 64 KB) is safely ignored/dropped without crashing.
        ws.send_text("B" * 70000)
        ws.send_text("echo AFTER_'OVERSIZED'\n")
        assert b"AFTER_OVERSIZED" in _recv_until(ws, b"AFTER_OVERSIZED")
        ws.send_text("exit\n")


def test_malformed_resize_frames_do_not_crash():
    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal") as ws:
        for frame in (
            '{"type":"resize"}',
            '{"type":"resize","cols":null,"rows":24}',
            '{"type":"resize","cols":true,"rows":24}',
            '{"type":"resize","cols":"abc","rows":24}',
            '{"type":"resize","cols":1e309,"rows":24}',
        ):
            ws.send_text(frame)
        ws.send_text("echo RESIZE_'SURVIVED'\n")
        assert b"RESIZE_SURVIVED" in _recv_until(ws, b"RESIZE_SURVIVED")
        ws.send_text("exit\n")


def test_shutdown_reaps_active_session_cleanly():
    from app.routes import aiterm

    c = _client_at()
    with c.websocket_connect("/ws/settings/ai-terminal") as ws:
        proc = aiterm._active_proc
        assert proc is not None
        pid = proc.pid
        aiterm.shutdown()
        deadline = time.monotonic() + 3.0
        closed = False
        while time.monotonic() < deadline:
            msg = ws.receive()
            if msg.get("type") == "websocket.close":
                closed = True
                break
        assert closed
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and aiterm._active_proc is not None:
        time.sleep(0.05)
    assert aiterm._active_proc is None
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)

    # Single-session lock must be released so a subsequent connection works.
    with c.websocket_connect("/ws/settings/ai-terminal") as ws2:
        ws2.send_text("echo AFTER_'SHUTDOWN'\n")
        assert b"AFTER_SHUTDOWN" in _recv_until(ws2, b"AFTER_SHUTDOWN")
        ws2.send_text("exit\n")


def test_docker_entrypoint_skips_readonly_data_gracefully(tmp_path):
    entry = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "docker-entrypoint.sh",
    )
    readonly_dir = tmp_path / "ro_data"
    readonly_dir.mkdir()
    readonly_dir.chmod(0o555)
    try:
        res = subprocess.run(
            ["sh", entry, "echo", "started"],
            capture_output=True,
            text=True,
            env={
                "PATH": "/usr/bin:/bin",
                "CE_HOME": str(readonly_dir),
            },
        )
        assert res.returncode == 0
        assert "started" in res.stdout
    finally:
        readonly_dir.chmod(0o755)


def test_docker_entrypoint_honors_couchelephant_ai_home(tmp_path):
    entry = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "docker-entrypoint.sh",
    )
    custom_ai = tmp_path / "custom_ai"
    res = subprocess.run(
        ["sh", entry, "echo", "started"],
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "COUCHELEPHANT_AI_HOME": str(custom_ai),
        },
    )
    assert res.returncode == 0
    assert (custom_ai / ".local" / "bin").is_dir()
    assert (custom_ai / "npm-global" / "bin").is_dir()
