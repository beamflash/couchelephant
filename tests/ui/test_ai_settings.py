"""Playwright UI tests for advanced settings toggle, AI Services (Beta), and AI ad detection."""

from __future__ import annotations

import json
import time

from app import aiservices, db


def _open_cards(page):
    """Each service is one line until its Set up or Edit button is pressed."""
    for b in page.locator("#aisvc-list [data-ai-toggle]").all():
        if b.get_attribute("aria-expanded") != "true":
            b.click()

def _seed_finished_recording(uid: str = "ui-ai-rec-1") -> int:
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, title, show_title, section, "
            "ads_final, ads_ai_state, begins_at, ends_at, starts_at, stops_at, "
            "started_at, ended_at, created_at, updated_at) "
            "VALUES (?, 'recording', 'finished', 'Big Game', 'Big Game', 'sports', "
            "1, 'skipped', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uid,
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


def test_advanced_checkbox_gates_ai_sections_and_search(page):
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")

    # Hidden by default
    ai_nav = page.locator('#setnav .nav-item[data-sec="ai"]')
    assert not ai_nav.is_visible()
    visible_names = page.eval_on_selector_all(
        "#setnav .nav-item:not([hidden])", "els => els.map(e => e.textContent.trim())"
    )
    assert len(visible_names) == 8
    assert "AI Services (Beta)" not in visible_names

    # Recording section hides AI-Assisted Ad Detection (Beta) while unchecked
    page.click('#setnav .nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="commercials"]')
    assert not page.locator("#aiadsbox").is_visible()

    # Search does not match inside hidden advanced items
    page.fill("#setq", "opencode")
    assert page.locator("#setnone").is_visible()
    page.fill("#setq", "")
    assert not ai_nav.is_visible()

    # Checking upper-right checkbox reveals both and persists across reload
    page.check("#showadvsettings")
    page.wait_for_timeout(200)
    assert ai_nav.is_visible()
    page.click('#setnav .nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="commercials"]')
    assert page.locator("#aiadsbox").is_visible()

    page.reload()
    page.wait_for_selector("#setnav .nav-item")
    assert page.is_checked("#showadvsettings")
    assert page.locator('#setnav .nav-item[data-sec="ai"]').is_visible()

    # Unchecking while AI section is open switches back to Live TV
    page.click('#setnav .nav-item[data-sec="ai"]')
    assert page.locator('section[data-sec="ai"]').is_visible()
    page.uncheck("#showadvsettings")
    page.wait_for_timeout(200)
    assert not page.locator('#setnav .nav-item[data-sec="ai"]').is_visible()
    assert page.locator('section[data-sec="live"]').is_visible()


def test_ai_services_cards_limits_and_terminal_modal(browser, base_url, synced):
    from tests.ui.conftest import _page

    db.set_setting("show_advanced_settings", "1")
    ctx, page = _page(
        browser,
        base_url,
        viewport={"width": 1440, "height": 900},
        color_scheme="dark",
        bypass_csp=False,
    )
    try:
        page.goto("/settings")
        page.wait_for_selector('#setnav .nav-item[data-sec="ai"]')
        page.click('#setnav .nav-item[data-sec="ai"]')

        # All 8 service cards render with 0 default token limits
        cards = page.locator("#aisvc-list .aisvc-card")
        assert cards.count() == len(aiservices.PROVIDERS)
        _open_cards(page)
        for pid in aiservices.PROVIDERS:
            card = page.locator(f'#aisvc-list .aisvc-card[data-provider="{pid}"]')
            assert card.is_visible()
            assert card.locator('input[name="daily_tokens_in_limit"]').input_value() == "0"
            assert card.locator('input[name="daily_tokens_out_limit"]').input_value() == "0"

        # OpenCode exposes extra_args and prompt_prefix
        oc = page.locator('#aisvc-list .aisvc-card[data-provider="cli_opencode"]')
        assert oc.locator('input[name="extra_args"]').is_visible()
        assert oc.locator('textarea[name="prompt_prefix"], input[name="prompt_prefix"]').is_visible()

        # Open terminal opens xterm.js modal cleanly on Linux with zero CSP errors
        page.locator('#aisvc-list .aisvc-card[data-provider="cli_claude"] [data-ai-terminal]').click()
        modal = page.locator("#aiterm-modal")
        modal.wait_for(state="visible", timeout=5000)
        assert modal.locator(".xterm").count() == 1
        modal.locator("[data-aiterm-close]").click()
        modal.wait_for(state="hidden", timeout=5000)
        assert page.csp_violations == []
    finally:
        ctx.close()


def test_recording_ai_controls_pickers_disclaimer_and_backfill(page, monkeypatch):
    monkeypatch.setattr(aiservices, "_find_cli_binary", lambda *a, **k: "")
    db.set_setting("show_advanced_settings", "1")
    _seed_finished_recording()

    page.goto("/settings")
    page.wait_for_selector('#aisvc-list .aisvc-card', state="attached")
    page.click('#setnav .nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="commercials"]')

    # Master toggle OFF by default and body collapsed
    assert not page.is_checked("#aiads-enabled")
    assert not page.locator("#aiads-body").is_visible()

    # Expand with no connected service -> inline notice with in-place switch button
    page.check("#aiads-enabled")
    assert page.locator("#aiads-body").is_visible()
    jump = page.locator("#aiads-no-svc [data-open-ai-services]")
    jump.wait_for(state="visible", timeout=5000)
    jump.click()
    assert page.locator('section[data-sec="ai"]').is_visible()

    # Configure Anthropic with balanced, fast, and flagship models
    aiservices.save_provider("anthropic", api_key="sk-ant-ui-test")
    models = [
        {"id": "claude-opus-4-5", "label": "Claude Opus 4.5", "tier": "flagship"},
        {"id": "claude-sonnet-4-5", "label": "Claude Sonnet 4.5", "tier": "balanced"},
        {"id": "claude-haiku-4-5", "label": "Claude Haiku 4.5", "tier": "fast"},
    ]
    with db.tx() as c:
        c.execute(
            "UPDATE ai_providers SET models_json = ?, auth_state = 'ready' WHERE id = 'anthropic'",
            (json.dumps(models),),
        )

    page.reload()
    page.wait_for_selector('#aisvc-list .aisvc-card', state="attached")
    page.click('#setnav .nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="commercials"]')
    page.check("#aiads-enabled")

    # Initial backfill prompt appears when skipped recordings exist
    prompt = page.locator("#aiads-onboard")
    prompt.wait_for(state="visible", timeout=5000)
    assert "1" in prompt.inner_text()

    # Live AI OFF by default with token-churn disclaimer visible
    assert not page.is_checked("#aiads-live")
    assert "Off by default to avoid constant token usage churn." in page.locator("#aiads-body").inner_text()

    # Grouped model picker never auto-selects flagship
    rec_sel = page.locator("#aiads-rec-model")
    assert rec_sel.input_value() == "auto:fast"
    groups = rec_sel.locator("optgroup").all_inner_texts()
    labels = [g.strip() for g in rec_sel.locator("optgroup").evaluate_all("els => els.map(e => e.label)")]
    assert labels == [
        "Auto (tracks updates)",
        "Recommended",
        "Fast / lower cost",
        "Flagship (higher cost)",
    ]
    assert groups  # non-empty options inside groups

    page.check("#aiads-live")
    assert page.locator("#aiads-live-model").input_value() == "auto:fast"
    assert page.csp_violations == []


def test_recordings_page_shows_redetect_button_when_ai_enabled(page, tuner):
    rec_id = _seed_finished_recording("ui-redetect-1")
    aiservices.save_provider("anthropic", api_key="sk-ant-ui-redetect")
    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "anthropic")

    page.goto("/recordings")
    page.click('.subtab[data-sub="recorded"]')
    btn = page.locator(f'[data-rec="{rec_id}"] [data-redetect]')
    btn.wait_for(state="visible", timeout=5000)
    btn.click()
    page.locator(f'[data-rec="{rec_id}"] .redetectsay').wait_for(state="visible", timeout=5000)
    assert db.one("SELECT ads_ai_state FROM recordings WHERE id = ?", (rec_id,))["ads_ai_state"] == "queued"


def test_gear_overlay_wires_advanced_and_ai_settings(page):
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    page.click("#gearbtn")
    page.wait_for_selector("#setwin", timeout=15000)
    assert not page.locator('#setnav .nav-item[data-sec="ai"]').is_visible()
    page.check("#showadvsettings")
    page.click('#setnav .nav-item[data-sec="ai"]')
    page.wait_for_selector("#aisvc-list .aisvc-card", timeout=5000)
    assert page.locator("#aisvc-list .aisvc-card").count() == len(aiservices.PROVIDERS)
    _open_cards(page)
    page.click("#setclose")
    assert page.csp_violations == []


def test_terminal_preset_switch_and_escape_keeps_settings_overlay(page):
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    page.click("#gearbtn")
    page.wait_for_selector("#setwin", timeout=15000)
    page.check("#showadvsettings")
    page.click('#setnav .nav-item[data-sec="ai"]')
    page.wait_for_selector("#aisvc-list .aisvc-card", timeout=5000)
    _open_cards(page)

    page.locator('#aisvc-list .aisvc-card[data-provider="cli_claude"] [data-ai-terminal]').click()
    modal = page.locator("#aiterm-modal")
    modal.wait_for(state="visible", timeout=5000)
    modal.locator(".xterm").wait_for(state="visible", timeout=5000)

    # Clicking Shell preset while open waits for old socket close and avoids single-session lock conflict
    modal.locator('#aiterm-presets button[data-preset="shell"]').click()
    modal.locator(".xterm").wait_for(state="visible", timeout=5000)
    page.wait_for_timeout(300)
    assert "Terminal session already active" not in modal.inner_text()

    # Escape closes ONLY the terminal modal, keeping #setwin open
    page.keyboard.press("Escape")
    modal.wait_for(state="hidden", timeout=5000)
    assert page.locator("#setwin").is_visible()
    assert page.csp_violations == []


def test_failed_card_test_preserves_error_and_escapes_xss(page):
    db.set_setting("show_advanced_settings", "1")
    xss_url = 'http://127.0.0.1:1/<img src=x onerror=alert(1)>'
    xss_args = '"><script>window.__xss=1</script>'
    xss_prefix = 'prefix</textarea><svg onload=alert(1)>'
    aiservices.save_provider("openai_compat", base_url=xss_url)
    aiservices.save_provider("cli_opencode", extra_args=xss_args, prompt_prefix=xss_prefix)

    page.goto("/settings")
    page.wait_for_selector('#setnav .nav-item[data-sec="ai"]')
    page.click('#setnav .nav-item[data-sec="ai"]')
    page.wait_for_selector('#aisvc-list .aisvc-card[data-provider="openai_compat"]', timeout=5000)
    _open_cards(page)

    # HTML metacharacters are safely escaped into input values, not injected as DOM nodes
    assert page.locator("#aisvc-list img").count() == 0
    assert page.evaluate("() => !window.__xss")
    assert page.locator('#aisvc-list .aisvc-card[data-provider="openai_compat"] input[name="base_url"]').input_value() == xss_url
    assert page.locator('#aisvc-list .aisvc-card[data-provider="cli_opencode"] input[name="extra_args"]').input_value() == xss_args
    assert page.locator('#aisvc-list .aisvc-card[data-provider="cli_opencode"] input[name="prompt_prefix"]').input_value() == xss_prefix

    # Failed Test action preserves its error message after loadStatus() re-render
    compat_card = page.locator('#aisvc-list .aisvc-card[data-provider="openai_compat"]')
    compat_card.locator("[data-ai-test]").click()
    msg = compat_card.locator(".aisvc-msg.bad")
    msg.wait_for(state="visible", timeout=10000)
    page.wait_for_timeout(300)
    assert msg.is_visible()
    assert len(msg.inner_text().strip()) > 0


