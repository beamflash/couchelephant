"""Removing a guide source from Settings: the red confirm with real counts."""
import json
import time

from app import db, recorder
from app.guides import keys
from tests.test_recorder import _airing


def _seed():
    now = int(time.time())
    with db.tx() as c:
        sid = c.execute("INSERT INTO guide_sources (kind, name, settings) VALUES "
                        "('xmltv', 'Cable guide', ?)",
                        (json.dumps({"location": "http://u:p@h/g.xml"}),)).lastrowid
    for i in range(2):
        guid = keys.make_xmltv(sid, f"p{i}")
        _airing(f"{guid}#7.1@{now + 3600 + i * 90000}", guid, "7.1", now + 3600 + i * 90000)
        with db.tx() as c:
            c.execute("UPDATE programs SET source_id = ? WHERE guid = ?", (sid, guid))
    guid = keys.make_xmltv(sid, "p0")
    a = db.one("SELECT a.*, p.title, p.grandparent_title, p.rating_key, p.teams FROM airings a "
               "JOIN programs p ON p.guid = a.program_guid WHERE a.program_guid = ?", (guid,))
    recorder.book(a)
    return sid


def test_remove_shows_red_counts_then_deletes(page):
    sid = _seed()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab:has-text("Playlists and guides")')
    row = page.locator(f'#gsrclist .tbox[data-id="{sid}"]')
    row.wait_for()
    row.locator('button[data-act="gsrc-remove"]').click()
    box = page.locator("#confirmremove")
    box.wait_for()
    text = page.locator("#crtext").inner_text()
    assert text == ("Removes 2 days of guide, and cancels 1 upcoming recording.")
    # Tab never leaves the dialog.
    for _ in range(4):
        page.keyboard.press("Tab")
        assert page.evaluate("!!document.activeElement.closest('#confirmremove')")
    go = page.locator("#crgo")
    red = go.evaluate("e => getComputedStyle(e).backgroundColor")
    r, g, b = [int(x) for x in red[red.index("(") + 1:-1].split(",")[:3]]
    assert r > 150 and g < 100 and b < 100, red
    go.click()
    page.wait_for_selector(f'#gsrclist .tbox[data-id="{sid}"]', state="detached")
    assert db.one("SELECT COUNT(*) FROM guide_sources WHERE id = ?", (sid,))[0] == 0
    assert page.csp_violations == []
