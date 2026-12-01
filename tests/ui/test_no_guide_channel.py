"""A channel with no guide, in the guide grid: it says so, plays live from its
number and records for a stretch of time."""
import time

from app import db


def _bare(tuner):
    """No Plex, and one antenna channel nothing is linked to."""
    db.set_setting("setup_done", "1")
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    db.set_setting("recorder_default", "couchelephant")
    with db.tx() as c:
        for t in ("guide_sources", "airings", "programs", "channels", "guide_channels"):
            c.execute(f"DELETE FROM {t}")
        c.execute("INSERT INTO channels (vcn, call_sign, title, made_by) "
                  "VALUES ('5.1', 'KCTV', 'KCTV', 'tuner')")


def test_watch_a_no_guide_channel_from_the_guide(page, tuner):
    _bare(tuner)
    calls = []
    page.route("**/api/tv/live/**", lambda route: (
        calls.append(route.request.url.split("/api/tv/live/", 1)[1]),
        route.fulfill(json={"ok": False, "error": "stubbed"}, status=400)))
    page.goto("/guide")
    page.wait_for_selector(".growr .gnoguide")
    assert "No guide" in page.locator(".growr .gnoguide").inner_text()
    page.locator(".gch.watch", has_text="5.1").click()
    page.wait_for_function("true")
    deadline = time.time() + 5
    while not calls and time.time() < deadline:
        page.wait_for_timeout(100)
    assert calls == ["5.1"]
    assert page.csp_violations == []


def test_record_a_no_guide_channel_by_time(page, tuner):
    _bare(tuner)
    page.goto("/guide")
    page.wait_for_selector(".growr .gnoguide")
    page.click(".gng-rec")
    page.fill(".gng-form input[name=title]", "Late show")
    page.click(".gng-form button[type=submit]")
    page.wait_for_function(
        "() => document.querySelector('.gng-msg').textContent === 'Booked.'")
    rec = db.one("SELECT * FROM recordings WHERE kind = 'recording'")
    assert (rec["channel_vcn"], rec["title"], rec["state"]) == ("5.1", "Late show", "scheduled")
    assert page.csp_violations == []


def test_a_double_click_on_record_books_once(page, tuner):
    _bare(tuner)
    page.goto("/guide")
    page.wait_for_selector(".growr .gnoguide")
    page.click(".gng-rec")
    page.eval_on_selector(".gng-form button[type=submit]", "b => { b.click(); b.click(); }")
    page.wait_for_function(
        "() => document.querySelector('.gng-msg').textContent !== ''")
    assert db.one("SELECT COUNT(*) c FROM recordings WHERE kind = 'recording'")["c"] == 1
    assert page.csp_violations == []
