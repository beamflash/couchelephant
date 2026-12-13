"""A sports pass for a team with nothing in the guide is always added."""
from app import db

TEAM = "Kansas City Royals"


def test_a_team_with_no_games_is_added_with_a_plain_confirmation(page):
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO teams (id, name) VALUES (9001, ?)", (TEAM,))
    page.goto("/recordings")
    page.wait_for_selector(".subtab")
    page.click("#addrule")
    page.wait_for_selector("#rlist > *", timeout=15000)
    page.fill("#rq", "Royals")
    page.click(f"#rlist >> text={TEAM}")
    page.wait_for_function(
        "() => /Royals/.test(document.getElementById('rpick').textContent)",
        timeout=15000)
    # The panel never shows the old "nothing in the guide" error.
    page.wait_for_timeout(800)
    assert "Plex has no options" not in page.locator("#ovlbox").inner_text()
    assert not page.locator("#rgo").is_disabled()
    page.click("#rgo")
    page.wait_for_function(
        "() => /Added\\./.test(document.getElementById('ovlmsg').textContent)",
        timeout=30000)
    msg = page.locator("#ovlmsg").inner_text()
    assert msg == (f"Added. CouchElephant will record every {TEAM} game as soon as "
                   "it shows up in the guide.")
    assert "plex" not in msg.lower()
    assert db.one("SELECT COUNT(*) c FROM passes WHERE team_name = ?", (TEAM,))["c"] == 1
