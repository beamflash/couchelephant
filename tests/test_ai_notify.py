"""Tests for once-only AI commercial detection health notices and anti-flood alerts."""
import asyncio

import pytest

from app import aiservices, db, health, notify
from tests import fake_chat

HOUR = 3600


@pytest.fixture
def chat(monkeypatch):
    url = fake_chat.start()
    monkeypatch.setattr(notify, "TELEGRAM_BASE", url)
    monkeypatch.setattr(notify, "DISCORD_HOSTS", frozenset({"127.0.0.1", "localhost"}))
    monkeypatch.setattr(notify, "DISCORD_SCHEMES", frozenset({"http"}))
    monkeypatch.setattr(notify, "NOTIFIARR_BASE", url)
    monkeypatch.setattr(notify, "DISCORD_API_BASE", url)
    yield url
    fake_chat.stop()


def _webhook(chat, events, *, name="Hook", remind_hours=1):
    return notify.save_destination(
        name=name,
        kind="webhook",
        events=events,
        remind_hours=remind_hours,
        webhook=f"{chat}/notify",
        token="hook-token",
    )


def test_ai_fault_notifies_strictly_once_never_reminds_and_clears_silently(chat):
    dest = _webhook(chat, [health.AI_ADSKIP_ERROR], remind_hours=1)
    notice = health.ai_adskip_notice("error", "anthropic", detail="Model failed", now=1000)

    health.record_ai_adskip([notice], 1000)
    assert notify.dispatch(now=1000) == 1
    sent = fake_chat.webhook_sent()
    assert len(sent) == 1
    assert "Anthropic API" in sent[0]["title"] or "Anthropic API" in sent[0]["body"]
    assert "standard way" in sent[0]["body"].lower()
    assert "comskip" not in sent[0]["body"].lower()
    assert "harness" not in (sent[0]["title"] + sent[0]["body"]).lower()

    # Re-record the same error 10 times well past remind_hours=1 -> still 1 delivery total.
    for i in range(1, 11):
        t = 1000 + i * 20000
        health.record_ai_adskip([health.ai_adskip_notice("error", "anthropic", now=t)], t)
        assert notify.dispatch(now=t) == 0
    assert len(fake_chat.webhook_sent()) == 1

    # Resolve silently: no "Cleared" delivery, state forgotten so a future incident alerts once.
    health.record_ai_adskip([], 210000)
    assert notify.dispatch(now=210000) == 0
    assert len(fake_chat.webhook_sent()) == 1
    assert db.one("SELECT COUNT(*) c FROM notify_state WHERE destination_id = ?", (dest,))["c"] == 0

    # Genuinely new incident later alerts once.
    health.record_ai_adskip([health.ai_adskip_notice("error", "anthropic", now=220000)], 220000)
    assert notify.dispatch(now=220000) == 1
    assert len(fake_chat.webhook_sent()) == 2


@pytest.mark.parametrize(
    "kind,catalog_code,provider_id",
    [
        ("auth_expiring", "AI_ADSKIP_AUTH_EXPIRING", "cli_codex"),
        ("auth_expired", "AI_ADSKIP_AUTH_EXPIRED", "anthropic"),
        ("update", "AI_ADSKIP_UPDATE", "cli_agy"),
        ("limit", "AI_ADSKIP_LIMIT", "openai"),
        ("error", "AI_ADSKIP_ERROR", "cli_claude"),
    ],
)
def test_all_five_ai_prefixes_once_only_and_friendly_wording(chat, kind, catalog_code, provider_id):
    code_const = getattr(health, catalog_code)
    _webhook(chat, [code_const], remind_hours=1)

    notice = health.ai_adskip_notice(kind, provider_id, expires_at=1000 + 6 * HOUR, now=1000)
    assert notice["code"] == f"{code_const}_{provider_id}"
    assert notice["code"].startswith(notify.ONCE_ONLY_FAULT_PREFIXES)
    label = aiservices.PROVIDER_LABELS[provider_id]
    text = f"{notice['title']} {notice['detail']} {notice.get('hint') or ''}"
    assert label in text
    assert "standard way" in notice["detail"].lower()
    assert "comskip" not in text.lower()
    assert "harness" not in text.lower()
    assert "plex" not in text.lower()

    health.record_ai_adskip([notice], 1000)
    assert notify.dispatch(now=1000) == 1
    assert notify.dispatch(now=1000 + 48 * HOUR) == 0
    assert len(fake_chat.webhook_sent()) == 1

    health.record_ai_adskip([], 1000 + 49 * HOUR)
    assert notify.dispatch(now=1000 + 49 * HOUR) == 0
    assert len(fake_chat.webhook_sent()) == 1


def test_faults_for_no_plex_includes_all_five_ai_faults_with_clean_labels():
    faults = notify.faults_for(plex=False)
    by_code = dict(faults)
    expected = {
        health.AI_ADSKIP_AUTH_EXPIRING,
        health.AI_ADSKIP_AUTH_EXPIRED,
        health.AI_ADSKIP_UPDATE,
        health.AI_ADSKIP_LIMIT,
        health.AI_ADSKIP_ERROR,
    }
    assert expected <= set(by_code)
    for code in expected:
        assert "plex" not in by_code[code].lower()
        assert "harness" not in by_code[code].lower()


def test_unassigned_providers_and_disabling_ai_clear_only_ai_notices():
    # Unrelated notices remain untouched by AI sweeps.
    health.record(
        [
            {"code": health.EPG_STALE, "severity": "bad", "title": "Stale", "detail": "d", "hint": "h"},
            {"code": f"{health.SOURCE_SHORT_PREFIX}1", "severity": "warn", "title": "Short", "detail": "d", "hint": "h"},
        ],
        now=900,
        owns={health.EPG_STALE, f"{health.SOURCE_SHORT_PREFIX}1"},
    )

    db.set_setting("adskip_ai_enabled", "1")
    db.set_setting("adskip_ai_recorded_provider", "anthropic")
    db.set_setting("adskip_ai_live", "0")
    db.set_setting("adskip_ai_live_provider", "cli_agy")

    with db.tx() as c:
        c.execute("INSERT INTO ai_providers (id, auth_state) VALUES ('anthropic', 'ready')")
        c.execute("INSERT INTO ai_providers (id, auth_state) VALUES ('openai', 'expired')")
        c.execute("INSERT INTO ai_providers (id, auth_state) VALUES ('cli_agy', 'update_needed')")

    # Unassigned openai and disabled-live cli_agy do not raise notices.
    assert health.refresh_ai_adskip(now=1000) == []
    open_codes = {n["code"] for n in health.open_notices()}
    assert open_codes == {health.EPG_STALE, f"{health.SOURCE_SHORT_PREFIX}1"}

    # Enable live on cli_agy and break anthropic -> both raise notices.
    db.set_setting("adskip_ai_live", "1")
    with db.tx() as c:
        c.execute("UPDATE ai_providers SET auth_state = 'expired' WHERE id = 'anthropic'")
    raised = health.refresh_ai_adskip(now=1100)
    assert {n["code"] for n in raised} == {
        f"{health.AI_ADSKIP_AUTH_EXPIRED}_anthropic",
        f"{health.AI_ADSKIP_UPDATE}_cli_agy",
    }

    # Turn AI off -> clears all AI notices, leaves Plex/guide notices open.
    db.set_setting("adskip_ai_enabled", "0")
    assert health.refresh_ai_adskip(now=1200) == []
    open_codes = {n["code"] for n in health.open_notices()}
    assert open_codes == {health.EPG_STALE, f"{health.SOURCE_SHORT_PREFIX}1"}


def test_new_destination_does_not_blast_preexisting_open_ai_notices(chat):
    health.record_ai_adskip(
        [
            health.ai_adskip_notice("error", "anthropic", now=1000),
            health.ai_adskip_notice("update", "cli_agy", now=1000),
        ],
        1000,
    )
    _webhook(chat, [health.AI_ADSKIP_ERROR, health.AI_ADSKIP_UPDATE], remind_hours=1)
    assert notify.dispatch(now=1100) == 0
    assert fake_chat.webhook_sent() == []

    # After recovery, a fresh incident notifies once.
    health.record_ai_adskip([], 1200)
    assert notify.dispatch(now=1200) == 0
    health.record_ai_adskip([health.ai_adskip_notice("error", "anthropic", now=1300)], 1300)
    assert notify.dispatch(now=1300) == 1
    assert len(fake_chat.webhook_sent()) == 1


def test_add_ai_adskip_events_adds_to_full_destinations_and_skips_narrow():
    ai_codes = {
        health.AI_ADSKIP_AUTH_EXPIRING,
        health.AI_ADSKIP_AUTH_EXPIRED,
        health.AI_ADSKIP_UPDATE,
        health.AI_ADSKIP_LIMIT,
        health.AI_ADSKIP_ERROR,
    }
    noplex_full = [c for c, _ in notify.faults_for(False) if c not in ai_codes]
    plex_full = [c for c, _ in notify.FAULTS if c not in ai_codes]
    narrow = [c for c in plex_full if c != health.EPG_STALE]

    with db.tx() as c:
        c.execute("DELETE FROM destinations")
        for name, events in (("noplex", noplex_full), ("plex", plex_full), ("narrow", narrow)):
            c.execute(
                "INSERT INTO destinations (name, kind, events) VALUES (?, 'webhook', ?)",
                (name, ",".join(events)),
            )
    db.set_setting("mig_ai_adskip_events", "")
    notify.add_ai_adskip_events()
    notify.add_ai_adskip_events()  # idempotent

    got = {
        r["name"]: set(notify.split_events(r["events"]))
        for r in db.query("SELECT name, events FROM destinations")
    }
    assert ai_codes <= got["noplex"]
    assert ai_codes <= got["plex"]
    assert not (ai_codes & got["narrow"])


def test_web_startup_runs_add_ai_adskip_events(monkeypatch):
    from app import web

    called = []
    monkeypatch.setenv("COUCHELEPHANT_NO_SYNC_LOOP", "1")
    monkeypatch.setattr(notify, "add_ai_adskip_events", lambda: called.append(True))
    asyncio.run(web.startup())
    assert called == [True]
