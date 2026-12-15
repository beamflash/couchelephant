"""Tests for admin-only ad recon API routes, security gates, and /api/tv/settings isolation."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import adrecon, auth, db, demo, exposure, paths, ratelimit
from app.web import app


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setattr(paths, "_in_container", lambda: False)
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "http://127.0.0.1:9")
    exposure.clear_cache()
    ratelimit.reset()
    adrecon.shutdown()
    yield
    adrecon.shutdown()
    exposure.clear_cache()
    ratelimit.reset()


def _home_client(addr: str = "192.168.1.25") -> TestClient:
    async def shim(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "client": (addr, 4321)}
        await app(scope, receive, send)

    c = TestClient(shim, base_url="http://testserver", follow_redirects=False)
    c.headers.update({"Host": "testserver", "Origin": "http://testserver"})
    return c


def _sample_sig(seed: int = 7) -> dict:
    rng = np.random.default_rng(seed)
    win = rng.integers(0, 2**32, size=adrecon.FP_WINDOW, dtype=np.uint32)
    raw = np.ascontiguousarray(win, dtype="<u4").tobytes()
    return {
        "sig_id": hashlib.sha256(raw + b"ad").hexdigest()[:16],
        "fp_b64": base64.b64encode(raw).decode("ascii"),
        "duration_s": 30,
        "kind": "ad",
        "votes_pos": 3,
        "votes_neg": 0,
    }


def _seed_local_recon() -> str:
    sig = _sample_sig()
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_recon_signatures "
            "(sig_id, fp_b64, band0, band1, band2, band3, duration_s, kind, source, "
            "votes_pos, votes_neg, created_at, updated_at, last_matched_at) "
            "VALUES (?, ?, 1, 2, 3, 4, ?, ?, 'ai', ?, ?, 100, 100, 0)",
            (sig["sig_id"], sig["fp_b64"], sig["duration_s"], sig["kind"], sig["votes_pos"], sig["votes_neg"]),
        )
        c.execute(
            "INSERT INTO ad_recon_outbox "
            "(sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg, queued_at) "
            "VALUES (?, ?, ?, ?, 1, 0, 100)",
            (sig["sig_id"], sig["fp_b64"], sig["duration_s"], sig["kind"]),
        )
        c.execute(
            "INSERT INTO ad_recon_feedback "
            "(recording_id, break_start_s, break_end_s, outcome, implied_s, created_at) "
            "VALUES (1, 60.0, 180.0, 'clean_skip', NULL, 100)"
        )
    return sig["sig_id"]


def test_tv_settings_isolation():
    db.set_setting("adrecon_enabled", "0")
    db.set_setting("adrecon_share", "1")
    db.set_setting("adrecon_etag", '"secret-etag"')

    c = _home_client()
    r = c.get("/api/tv/settings")
    assert r.status_code == 200
    assert "adrecon_" not in r.text
    values = r.json()["values"]
    assert not any(k.startswith("adrecon_") for k in values)

    r2 = c.post(
        "/api/tv/settings",
        data={
            "adrecon_enabled": "1",
            "adrecon_share": "0",
            "timezone": "UTC",
        },
    )
    assert r2.status_code == 200
    assert db.get_setting("adrecon_enabled") == "0"
    assert db.get_setting("adrecon_share") == "1"


def test_adrecon_security_gates_auth_away_demo_and_cors(monkeypatch):
    db.set_setting("auth_mode", "local")
    admin_id = auth.create_user("owner", "a-good-password", role="admin")
    user_id = auth.create_user("member", "a-good-password", role="user")

    endpoints = [
        ("GET", "/api/adrecon/status"),
        ("POST", "/settings/adrecon"),
        ("POST", "/settings/adrecon/sync"),
        ("POST", "/settings/adrecon/clear"),
    ]

    anon = _home_client()
    member = _home_client()
    member.cookies.set(auth.SESSION_COOKIE, auth.create_session(user_id))
    admin = _home_client()
    admin.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))

    for method, url in endpoints:
        r_anon = anon.request(method, url)
        assert r_anon.status_code == 401, (method, url, r_anon.status_code)
        r_mem = member.request(method, url)
        assert r_mem.status_code == 403, (method, url, r_mem.status_code)

    assert admin.get("/api/adrecon/status").status_code == 200

    # Away mode blocks every recon route from outside LAN.
    db.set_setting("away_mode", "1")
    away_admin = _home_client("8.8.8.8")
    away_admin.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))
    for method, url in endpoints:
        r_away = away_admin.request(method, url)
        assert r_away.status_code == 404, (method, url, r_away.status_code)
    db.set_setting("away_mode", "0")

    # Demo mode blocks reads and writes.
    monkeypatch.setenv("COUCHELEPHANT_DEMO", "1")
    assert demo.blocked("GET", "/api/adrecon/status") is True
    assert demo.blocked("POST", "/settings/adrecon") is True
    assert demo.blocked("POST", "/settings/adrecon/sync") is True
    assert demo.blocked("POST", "/settings/adrecon/clear") is True
    for method, url in endpoints:
        r_demo = admin.request(method, url)
        assert r_demo.status_code == 403, (method, url, r_demo.status_code)
    monkeypatch.delenv("COUCHELEPHANT_DEMO")

    # Cross-origin POSTs are refused.
    evil = _home_client()
    evil.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))
    evil.headers["Origin"] = "https://evil.example"
    for url in ("/settings/adrecon", "/settings/adrecon/sync", "/settings/adrecon/clear"):
        r_evil = evil.post(url, json={})
        assert r_evil.status_code == 403, (url, r_evil.status_code)


def test_adrecon_status_save_and_partial_omission():
    c = _home_client()

    r0 = c.get("/api/adrecon/status")
    assert r0.status_code == 200
    d0 = r0.json()
    assert d0["ok"] is True
    assert d0["adrecon_enabled"] is True
    assert d0["adrecon_share"] is False
    assert d0["stats"]["signatures"] == 0

    # JSON save enables sharing and keeps enabled true.
    r1 = c.post("/settings/adrecon", json={"adrecon_enabled": "1", "adrecon_share": "1"})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["ok"] is True
    assert d1["adrecon_enabled"] is True
    assert d1["adrecon_share"] is True
    assert db.get_setting("adrecon_share") == "1"

    # Omitting adrecon_share must NOT wipe it.
    r2 = c.post("/settings/adrecon", json={"adrecon_enabled": False})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["adrecon_enabled"] is False
    assert d2["adrecon_share"] is True
    assert db.get_setting("adrecon_enabled") == "0"
    assert db.get_setting("adrecon_share") == "1"

    # Hidden-0 + checkbox-1 form lists parse to the checked value.
    r3 = c.post(
        "/settings/adrecon",
        data={
            "adrecon_enabled": ["0", "1"],
            "adrecon_share": ["0"],
        },
    )
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["adrecon_enabled"] is True
    assert d3["adrecon_share"] is False


def test_adrecon_sync_offline_exception_mocked_and_clear(monkeypatch):
    c = _home_client()

    # 1. Offline / closed port returns ok=False cleanly, never 500.
    r_off = c.post("/settings/adrecon/sync")
    assert r_off.status_code == 200
    d_off = r_off.json()
    assert d_off["ok"] is False
    assert d_off["pulled"] == 0
    assert d_off["pushed"] == 0
    assert "pull failed" in d_off["note"]
    assert "stats" in d_off

    # 2. Unexpected exception in sync_once never 500s.
    monkeypatch.setattr(adrecon, "sync_once", lambda **_kw: (_ for _ in ()).throw(RuntimeError("boom")))
    r_err = c.post("/settings/adrecon/sync")
    assert r_err.status_code == 200
    d_err = r_err.json()
    assert d_err["ok"] is False
    assert "RuntimeError" in d_err["note"]
    assert "stats" in d_err
    monkeypatch.undo()
    monkeypatch.setattr(paths, "_in_container", lambda: False)
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "http://127.0.0.1:9")

    # 3. Mocked pull + push updates local signatures and drains outbox when share=1.
    out_sig_id = _seed_local_recon()
    pull_sig = _sample_sig(seed=99)
    bundle_gz = gzip.compress(
        json.dumps({"version": 1, "signatures": [pull_sig]}).encode("utf-8")
    )
    pushed_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/bundle.json.gz":
            return httpx.Response(200, content=bundle_gz, headers={"ETag": '"v1-test"'})
        if request.url.path == "/v1/contribute":
            pushed_bodies.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "accepted": 1})
        return httpx.Response(404)

    monkeypatch.setattr(adrecon, "_http_transport", lambda: httpx.MockTransport(handler))
    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "https://recon.example.test")
    db.set_setting("adrecon_share", "1")

    r_sync = c.post("/settings/adrecon/sync")
    assert r_sync.status_code == 200
    d_sync = r_sync.json()
    assert d_sync["ok"] is True
    assert d_sync["pulled"] == 1
    assert d_sync["pushed"] == 1
    assert d_sync["stats"]["signatures"] == 2
    assert d_sync["stats"]["outbox"] == 0
    assert len(pushed_bodies) == 1
    assert pushed_bodies[0]["signatures"][0]["sig_id"] == out_sig_id

    # 4. Clear wipes local signatures, feedback, and outbox.
    r_clr = c.post("/settings/adrecon/clear")
    assert r_clr.status_code == 200
    d_clr = r_clr.json()
    assert d_clr["ok"] is True
    assert d_clr["cleared"] == 2
    assert d_clr["stats"]["signatures"] == 0
    assert d_clr["stats"]["feedback"] == 0
    assert d_clr["stats"]["outbox"] == 0
