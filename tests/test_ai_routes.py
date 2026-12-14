"""Tests for AI services & AI ad-detection web routes, security gates, and isolation."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import advision, aiservices, auth, db, demo, exposure, paths, ratelimit
from app.web import app


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setattr(paths, "_in_container", lambda: False)
    exposure.clear_cache()
    ratelimit.reset()
    yield
    advision.shutdown()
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


def _insert_recording(
    *,
    uid: str = "rec-ai-route-1",
    state: str = "finished",
    ads_ai_state: str | None = "skipped",
) -> int:
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, title, show_title, section, "
            "ads_final, ads_ai_state, begins_at, ends_at, starts_at, stops_at, "
            "started_at, ended_at, created_at, updated_at) "
            "VALUES (?, 'recording', ?, 'Sunday Game', 'Sunday Game', 'sports', "
            "1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid,
                state,
                ads_ai_state,
                now - 3600,
                now - 1800,
                now - 3660,
                now - 1740,
                now - 3600,
                now - 1800,
                now,
                now,
            ),
        )
        return c.execute("SELECT last_insert_rowid()").fetchone()[0]


def test_tv_settings_isolation():
    aiservices.save_provider("anthropic", api_key="sk-ant-secret-12345")
    db.set_setting("show_advanced_settings", "1")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "anthropic")
    db.set_setting("adskip_ai_recorded_model", "claude-sonnet-4-5")

    c = _home_client()
    r = c.get("/api/tv/settings")
    assert r.status_code == 200
    body = r.text
    assert "sk-ant-secret-12345" not in body
    values = r.json()["values"]
    assert "show_advanced_settings" not in values
    assert not any(k.startswith("adskip_ai_") for k in values)
    assert "ai_providers" not in r.json()

    r2 = c.post(
        "/api/tv/settings",
        data={
            "adskip_ai_enabled": "0",
            "adskip_ai_recorded_provider": "openai",
            "show_advanced_settings": "0",
            "timezone": "UTC",
        },
    )
    assert r2.status_code == 200
    assert db.get_setting("adskip_ai_enabled") == "1"
    assert db.get_setting("adskip_ai_recorded_provider") == "anthropic"
    assert db.get_setting("show_advanced_settings") == "1"


def test_advanced_toggle_and_status_shape():
    c = _home_client()
    r = c.get("/api/ai/status")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["show_advanced_settings"] is False
    assert isinstance(data["terminal_available"], bool)
    assert len(data["providers"]) == 8
    ids = [p["id"] for p in data["providers"]]
    assert ids == list(aiservices.PROVIDERS)
    for p in data["providers"]:
        assert p["kind"] in ("api", "cli")
        assert p["daily_tokens_in_limit"] == 0
        assert p["daily_tokens_out_limit"] == 0
        assert "api_key" not in p
        assert set(p["today_usage"]) >= {"tokens_in", "tokens_out", "calls"}

    r2 = c.post("/settings/ai-advanced", json={"show_advanced_settings": True})
    assert r2.status_code == 200
    assert r2.json()["show_advanced_settings"] is True
    assert db.get_setting("show_advanced_settings") == "1"

    r3 = c.post("/settings/ai-advanced", data={"show_advanced_settings": "0"})
    assert r3.status_code == 200
    assert r3.json()["show_advanced_settings"] is False
    assert db.get_setting("show_advanced_settings") == "0"


def test_multi_provider_crud_masking_limits_and_disconnect():
    c = _home_client()

    # Save Anthropic API key + caps
    r = c.post(
        "/settings/ai-services/anthropic",
        json={
            "api_key": "sk-ant-real-secret",
            "daily_tokens_in_limit": 250000,
            "daily_tokens_out_limit": -50,
        },
    )
    assert r.status_code == 200
    p = r.json()["provider"]
    assert p["configured"] is True
    assert p["connected"] is True
    assert p["has_api_key"] is True
    assert "sk-ant-real-secret" not in r.text
    assert p["daily_tokens_in_limit"] == 250000
    assert p["daily_tokens_out_limit"] == 0

    # Blank or masked API key preserves stored key
    r_mask = c.post(
        "/settings/ai-services/anthropic",
        json={"api_key": "••••••••••••", "daily_tokens_in_limit": 300000},
    )
    assert r_mask.status_code == 200
    assert db.one("SELECT api_key FROM ai_providers WHERE id = 'anthropic'")["api_key"] == "sk-ant-real-secret"
    assert r_mask.json()["provider"]["daily_tokens_in_limit"] == 300000

    # Save OpenAI-compat and OpenCode side-by-side
    r_compat = c.post(
        "/settings/ai-services/openai_compat",
        json={"base_url": "http://127.0.0.1:11434/v1"},
    )
    assert r_compat.status_code == 200
    assert r_compat.json()["provider"]["configured"] is True

    r_oc = c.post(
        "/settings/ai-services/cli_opencode",
        json={
            "cli_path": "/usr/local/bin/opencode",
            "extra_args": "--agent vision",
            "prompt_prefix": "JSON only.",
        },
    )
    assert r_oc.status_code == 200
    assert r_oc.json()["provider"]["extra_args"] == "--agent vision"
    assert r_oc.json()["provider"]["prompt_prefix"] == "JSON only."

    # Assign anthropic, then disconnect it and verify assignment clears
    c.post(
        "/settings/ai-ads",
        json={
            "adskip_ai_enabled": "1",
            "adskip_ai_recorded_provider": "anthropic",
            "adskip_ai_live": "1",
            "adskip_ai_live_provider": "anthropic",
        },
    )
    r_disc = c.post("/settings/ai-services/anthropic", data={"action": "disconnect"})
    assert r_disc.status_code == 200
    assert r_disc.json()["provider"]["has_api_key"] is False
    assert db.get_setting("adskip_ai_recorded_provider") == ""
    assert db.get_setting("adskip_ai_live_provider") == "same"


def test_test_models_reset_usage_and_recovery_backfill(monkeypatch):
    c = _home_client()
    aiservices.save_provider("anthropic", api_key="sk-ant-secret-999")
    aiservices.save_provider("openai", api_key="sk-oa-test")
    _insert_recording(uid="rec-failed-1", state="finished", ads_ai_state="failed")
    _insert_recording(uid="rec-skipped-1", state="finished", ads_ai_state="skipped")

    aiservices._record_usage("anthropic", 1200, 300)
    assert aiservices.today_usage("anthropic")["tokens_in"] == 1200
    r_reset = c.post("/settings/ai-services/anthropic/reset-usage")
    assert r_reset.status_code == 200
    assert r_reset.json()["today_usage"]["tokens_in"] == 0

    # Unexpected exception in test_provider never 500s and scrubs stored api_key
    def boom(_pid):
        raise RuntimeError("boom with sk-ant-secret-999 leaked")

    monkeypatch.setattr(aiservices, "test_provider", boom)
    r_fail = c.post("/settings/ai-services/anthropic/test")
    assert r_fail.status_code == 200
    assert r_fail.json()["ok"] is False
    assert "sk-ant-secret-999" not in r_fail.json()["error"]
    assert "[removed]" in r_fail.json()["error"]

    # Refresh models safely handles exceptions and scrubs stored api_key
    monkeypatch.setattr(
        aiservices,
        "refresh_models",
        lambda _pid: (_ for _ in ()).throw(RuntimeError("offline sk-ant-secret-999")),
    )
    r_mod_err = c.post("/settings/ai-services/anthropic/models")
    assert r_mod_err.status_code == 200
    assert r_mod_err.json()["ok"] is False
    assert "sk-ant-secret-999" not in r_mod_err.json()["error"]

    # Passing test only backfills for the assigned recorded provider and triggers tick()
    monkeypatch.setattr(
        aiservices,
        "test_provider",
        lambda pid: {
            "ok": True,
            "provider_id": pid,
            "auth_state": "ready",
            "expires_at": None,
            "cli_version": "",
            "model": "claude-haiku-4-5",
            "models_count": 2,
        },
    )
    ticks = []
    monkeypatch.setattr(advision, "tick", lambda: ticks.append(True))
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "anthropic")
    db.set_setting("adskip_ai_auto_backfill_failed", "1")

    # Different provider does NOT trigger recovery backfill or tick
    r_other = c.post("/settings/ai-services/openai/test")
    assert r_other.status_code == 200
    assert r_other.json()["ok"] is True
    assert r_other.json()["backfilled"] == 0
    assert ticks == []
    assert advision.backfill_counts() == {"existing": 1, "failed": 1, "queued": 0}

    # Assigned recorded provider DOES trigger recovery backfill and tick
    r_ok = c.post("/settings/ai-services/anthropic/test")
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True
    assert r_ok.json()["backfilled"] == 1
    assert ticks == [True]
    assert advision.backfill_counts() == {"existing": 1, "failed": 0, "queued": 1}


def test_ai_ads_save_backfill_and_redetect(monkeypatch):
    c = _home_client()
    aiservices.save_provider("gemini", api_key="gem-key")
    aiservices.save_provider("openai", api_key="oa-key")
    rec_skip = _insert_recording(uid="rec-s1", state="finished", ads_ai_state="skipped")
    rec_fail = _insert_recording(uid="rec-f1", state="finished", ads_ai_state="failed")

    ticks = []
    monkeypatch.setattr(advision, "tick", lambda: ticks.append(True))

    # Empty models default to auto:fast (never flagship)
    r_save = c.post(
        "/settings/ai-ads",
        json={
            "adskip_ai_enabled": "1",
            "adskip_ai_recorded_provider": "gemini",
            "adskip_ai_recorded_model": "",
            "adskip_ai_live": "1",
            "adskip_ai_live_provider": "openai",
            "adskip_ai_live_model": "",
            "adskip_ai_auto_backfill_failed": "1",
        },
    )
    assert r_save.status_code == 200
    assert ticks == [True]
    ad = r_save.json()["adskip"]
    assert ad["adskip_ai_enabled"] is True
    assert ad["adskip_ai_recorded_provider"] == "gemini"
    assert ad["adskip_ai_recorded_model"] == "auto:fast"
    assert ad["adskip_ai_live"] is True
    assert ad["adskip_ai_live_provider"] == "openai"
    assert ad["adskip_ai_live_model"] == "auto:fast"

    # dismiss_onboard marks onboarded without queuing
    r_dis = c.post("/settings/ai-ads/backfill", json={"scope": "dismiss_onboard"})
    assert r_dis.status_code == 200
    assert r_dis.json()["queued"] == 0
    assert db.get_setting("adskip_ai_onboarded") == "1"

    # existing & failed backfill
    r_ex = c.post("/settings/ai-ads/backfill", json={"scope": "existing"})
    assert r_ex.status_code == 200
    assert r_ex.json()["queued"] == 1
    assert db.one("SELECT ads_ai_state FROM recordings WHERE id = ?", (rec_skip,))["ads_ai_state"] == "queued"

    r_fa = c.post("/settings/ai-ads/backfill", json={"scope": "failed"})
    assert r_fa.status_code == 200
    assert r_fa.json()["queued"] == 1
    assert db.one("SELECT ads_ai_state FROM recordings WHERE id = ?", (rec_fail,))["ads_ai_state"] == "queued"

    # Redetect single recording
    assert c.post("/api/recordings/99999/redetect-ads").status_code == 404
    r_rd = c.post(f"/api/recordings/{rec_skip}/redetect-ads")
    assert r_rd.status_code == 200
    assert r_rd.json() == {"ok": True, "queued": True}

    # Disabled blocks redetect with 400
    db.set_setting("adskip_ai_enabled", "0")
    assert c.post(f"/api/recordings/{rec_skip}/redetect-ads").status_code == 400


def test_security_gates_auth_demo_and_away(monkeypatch):
    rec_id = _insert_recording(uid="rec-sec-1", state="finished", ads_ai_state="done")

    # 1. Auth gates (unauthenticated 401, non-admin 403, admin 200)
    db.set_setting("auth_mode", "local")
    admin_id = auth.create_user("owner", "a-good-password", role="admin")
    user_id = auth.create_user("member", "a-good-password", role="user")

    endpoints = [
        ("GET", "/api/ai/status"),
        ("POST", "/settings/ai-advanced"),
        ("POST", "/settings/ai-services/anthropic"),
        ("POST", "/settings/ai-services/anthropic/test"),
        ("POST", "/settings/ai-services/anthropic/models"),
        ("POST", "/settings/ai-services/anthropic/reset-usage"),
        ("POST", "/settings/ai-ads"),
        ("POST", "/settings/ai-ads/backfill"),
        ("POST", f"/api/recordings/{rec_id}/redetect-ads"),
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

    assert admin.get("/api/ai/status").status_code == 200

    # 2. Away mode blocks all AI endpoints from outside the LAN
    db.set_setting("away_mode", "1")
    away_admin = _home_client("8.8.8.8")
    away_admin.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))
    for method, url in endpoints:
        r_away = away_admin.request(method, url)
        assert r_away.status_code == 404, (method, url, r_away.status_code)

    # 3. Demo mode blocks reads & writes cleanly
    db.set_setting("away_mode", "0")
    monkeypatch.setenv("COUCHELEPHANT_DEMO", "1")
    assert demo.blocked("GET", "/api/ai/status") is True
    assert demo.blocked("GET", "/ws/settings/ai-terminal") is True
    assert demo.blocked("POST", f"/api/recordings/{rec_id}/redetect-ads") is True
    assert demo.blocked("POST", "/settings/ai-ads") is True
    for method, url in endpoints:
        r_demo = admin.request(method, url)
        assert r_demo.status_code == 403, (method, url, r_demo.status_code)


def test_cross_origin_and_recordings_page_ce_ai_ads_gate(monkeypatch):
    rec_id = _insert_recording(uid="rec-cors-1", state="finished", ads_ai_state="done")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("setup_done", "1")

    evil = _home_client()
    evil.headers["Origin"] = "https://evil.example"
    for url in (
        "/settings/ai-advanced",
        "/settings/ai-services/anthropic",
        "/settings/ai-ads",
        "/settings/ai-ads/backfill",
        f"/api/recordings/{rec_id}/redetect-ads",
    ):
        r = evil.post(url, json={})
        assert r.status_code == 403, (url, r.status_code)

    # CE_AI_ADS flag in /recordings respects admin, demo, and away gates
    db.set_setting("auth_mode", "local")
    admin_id = auth.create_user("owner", "a-good-password", role="admin")
    user_id = auth.create_user("member", "a-good-password", role="user")

    admin = _home_client()
    admin.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))
    assert "window.CE_AI_ADS = true;" in admin.get("/recordings").text

    member = _home_client()
    member.cookies.set(auth.SESSION_COOKIE, auth.create_session(user_id))
    assert "window.CE_AI_ADS = false;" in member.get("/recordings").text

    db.set_setting("away_mode", "1")
    away_admin = _home_client("8.8.8.8")
    away_admin.cookies.set(auth.SESSION_COOKIE, auth.create_session(admin_id))
    assert "window.CE_AI_ADS = false;" in away_admin.get("/recordings").text
    db.set_setting("away_mode", "0")

    monkeypatch.setenv("COUCHELEPHANT_DEMO", "1")
    assert "window.CE_AI_ADS = false;" in admin.get("/recordings").text
