"""Settings, Alerts, clicked: what a save, a test and Find chat show on screen.

Every send goes to tests/fake_chat.py. No test may reach Discord or Telegram.
"""
import pytest

from app import db, notify
from tests import fake_chat


@pytest.fixture
def chat(monkeypatch):
    url = fake_chat.start()
    monkeypatch.setattr(notify, "TELEGRAM_BASE", url)
    monkeypatch.setattr(notify, "DISCORD_HOSTS", frozenset({"127.0.0.1", "localhost"}))
    monkeypatch.setattr(notify, "DISCORD_SCHEMES", frozenset({"http"}))
    with db.tx() as c:
        c.execute("DELETE FROM destinations")
    yield url
    fake_chat.stop()
    with db.tx() as c:
        c.execute("DELETE FROM destinations")


def _alerts(page):
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="notify"]')
    return page.locator('section[data-sec="notify"][data-tab="dests"]')


def test_a_saved_discord_is_listed_and_its_test_says_it_was_sent(page, chat):
    sec = _alerts(page)
    form = sec.locator(".setblock").last.locator("form")
    form.locator('input[name="name"]').fill("DVR alerts")
    form.locator('select[name="kind"]').select_option("discord")
    form.locator('input[name="webhook"]').fill(f"{chat}/api/webhooks/1/invented")
    form.locator("button.primary").click()
    # Listed at once, with no reload.
    row = page.locator('section[data-tab="dests"] table.stack tr:has(button:has-text("Send a test")):has-text("DVR alerts")')
    row.wait_for(timeout=15000)
    assert page.locator('section[data-tab="dests"]').is_visible()
    row.locator("button:has-text('Send a test')").click()
    banner = page.locator('section[data-tab="dests"] .banner.ok')
    banner.wait_for(timeout=15000)
    assert "OK, sent to DVR alerts." in banner.inner_text()
    assert len(fake_chat.discord_sent()) == 1


def test_find_chat_says_which_chat_it_found(page, chat):
    sec = _alerts(page)
    form = sec.locator(".setblock").last.locator("form")
    form.locator('input[name="name"]').fill("Phone")
    form.locator('select[name="kind"]').select_option("telegram")
    form.locator('input[name="token"]').fill("123456:invented")
    form.locator("button.primary").click()
    edit = page.locator('section[data-tab="dests"] details:has(summary:has-text("Edit Phone"))')
    edit.wait_for(timeout=15000)
    fake_chat.TELEGRAM_UPDATES = [
        {"update_id": 1, "message": {"chat": {"id": 555000111, "first_name": "Sam"},
                                     "text": "hello"}}]
    edit.locator("summary").click()
    edit.locator("button:has-text('Find chat')").click()
    banner = page.locator('section[data-tab="dests"] .banner.ok')
    banner.wait_for(timeout=15000)
    assert "555000111" in banner.inner_text()
