"""Playwright UI tests for Ad recon settings in Settings > Recording."""

from __future__ import annotations

import base64
import hashlib

import numpy as np

from app import db


def _seed_sig_and_feedback() -> None:
    rng = np.random.default_rng(11)
    win = rng.integers(0, 2**32, size=64, dtype=np.uint32)
    raw = np.ascontiguousarray(win, dtype="<u4").tobytes()
    sid = hashlib.sha256(raw + b"ad").hexdigest()[:16]
    fp_b64 = base64.b64encode(raw).decode("ascii")
    with db.tx() as c:
        c.execute(
            "INSERT INTO ad_recon_signatures "
            "(sig_id, fp_b64, band0, band1, band2, band3, duration_s, kind, source, "
            "votes_pos, votes_neg, created_at, updated_at, last_matched_at) "
            "VALUES (?, ?, 1, 2, 3, 4, 30, 'ad', 'ai', 2, 0, 100, 100, 0)",
            (sid, fp_b64),
        )
        c.execute(
            "INSERT INTO ad_recon_feedback "
            "(recording_id, break_start_s, break_end_s, outcome, implied_s, created_at) "
            "VALUES (1, 60.0, 180.0, 'clean_skip', NULL, 100)"
        )
        c.execute(
            "INSERT INTO ad_recon_outbox "
            "(sig_id, fp_b64, duration_s, kind, votes_pos, votes_neg, queued_at) "
            "VALUES (?, ?, 30, 'ad', 1, 0, 100)",
            (sid, fp_b64),
        )


def _open_recording_tab(page) -> None:
    """Commercial fingerprints sit on Recording, Commercials, behind Show
    advanced settings."""
    if not page.is_checked("#showadvsettings"):
        page.check("#showadvsettings")
    page.click('#setnav .nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="commercials"]')


def test_adrecon_card_visible_without_advanced_and_share_opt_in_persists(page):
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")

    # A power-user option: hidden until Show advanced settings is on.
    assert not page.is_checked("#showadvsettings")
    page.click('#setnav .nav-item[data-sec="recording"]')
    page.click('#settabs .tab[data-tab="commercials"]')
    assert not page.locator("#adreconbox").is_visible()
    _open_recording_tab(page)

    box = page.locator("#adreconbox")
    assert box.is_visible()

    assert page.is_checked("#adrecon-enabled")
    assert not page.is_checked("#adrecon-share")
    assert "nothing about you" in box.inner_text()
    page.wait_for_function(
        "() => document.getElementById('adrecon-stats')?.textContent.includes('0 commercials known')"
    )
    assert "0 commercials known, 0 skips checked, 0 waiting to share" in page.locator("#adrecon-stats").inner_text()

    # Check share, save, reload, and verify persistence.
    page.check("#adrecon-share")
    with page.expect_response(lambda r: r.url.endswith("/settings/adrecon") and r.request.method == "POST"):
        page.click("#adrecon-save")
    page.locator("#adrecon-msg.ok").wait_for(state="visible", timeout=5000)

    page.reload()
    page.wait_for_selector("#setnav .nav-item")
    _open_recording_tab(page)
    assert page.is_checked("#adrecon-share")
    assert db.get_setting("adrecon_share") == "1"

    # Uncheck share, save, reload, and verify persistence.
    page.uncheck("#adrecon-share")
    with page.expect_response(lambda r: r.url.endswith("/settings/adrecon") and r.request.method == "POST"):
        page.click("#adrecon-save")
    page.locator("#adrecon-msg.ok").wait_for(state="visible", timeout=5000)

    page.reload()
    page.wait_for_selector("#setnav .nav-item")
    _open_recording_tab(page)
    assert not page.is_checked("#adrecon-share")
    assert db.get_setting("adrecon_share") == "0"
    assert page.csp_violations == []


def test_adrecon_sync_clear_and_gear_overlay_with_csp(browser, base_url, synced, monkeypatch):
    from tests.ui.conftest import _page

    monkeypatch.setenv("COUCHELEPHANT_RECON_URL", "http://127.0.0.1:9")
    _seed_sig_and_feedback()

    ctx, page = _page(
        browser,
        base_url,
        viewport={"width": 1440, "height": 900},
        color_scheme="dark",
        bypass_csp=False,
    )
    try:
        page.goto("/guide")
        page.wait_for_selector(".gprog")
        page.click("#gearbtn")
        page.wait_for_selector("#setwin", timeout=15000)
        _open_recording_tab(page)

        page.locator("#adreconbox").wait_for(state="visible", timeout=5000)
        page.locator("#adrecon-stats").wait_for(state="visible", timeout=5000)
        page.wait_for_timeout(300)
        assert "1 commercials known, 1 skips checked, 1 waiting to share" in page.locator("#adrecon-stats").inner_text()

        # Sync now against closed port degrades cleanly with inline status.
        with page.expect_response(lambda r: r.url.endswith("/settings/adrecon/sync") and r.request.method == "POST"):
            page.click("#adrecon-sync")
        page.locator("#adrecon-msg").wait_for(state="visible", timeout=5000)
        assert len(page.locator("#adrecon-msg").inner_text().strip()) > 0

        # Clear local recon wipes counts and updates inline status.
        with page.expect_response(lambda r: r.url.endswith("/settings/adrecon/clear") and r.request.method == "POST"):
            page.click("#adrecon-clear")
        page.locator("#adrecon-msg.ok").wait_for(state="visible", timeout=5000)
        assert "0 commercials known, 0 skips checked, 0 waiting to share" in page.locator("#adrecon-stats").inner_text()

        page.click("#setclose")
        assert page.csp_violations == []
    finally:
        ctx.close()
