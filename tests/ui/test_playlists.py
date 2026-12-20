"""Playlists in Settings, clicked: add, pick a group, see the numbers, remove."""
from app import db
from tests import fake_iptv


def _bare():
    """No Plex, and an antenna channel that holds number 5."""
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    db.set_setting("recorder_default", "couchelephant")
    with db.tx() as c:
        for t in ("guide_sources", "tuner_boxes", "airings", "programs", "channels",
                  "guide_channels"):
            c.execute(f"DELETE FROM {t}")
        c.execute("INSERT INTO channels (vcn, call_sign, title) VALUES ('5', 'KANT', 'KANT')")


def test_add_a_playlist_pick_a_group_see_the_clash_and_remove_it(page, tmp_path):
    base, stop, _state = fake_iptv.start()
    try:
        m3u = tmp_path / "list.m3u"
        m3u.write_text(
            "#EXTM3U\n"
            f'#EXTINF:-1 tvg-chno="5" group-title="News",Daily News\n{base}/live.ts\n'
            f'#EXTINF:-1 group-title="News",Night News\n{base}/live.ts\n'
            f'#EXTINF:-1 group-title="Movies",Old Movie\n{base}/live.ts\n')
        _bare()
        page.goto("/settings")
        page.wait_for_selector("#setnav .nav-item")
        page.click('.nav-item[data-sec="sources"]')
        page.click('#settabs .tab[data-tab="playlists"]')
        page.fill("#plstname", "Cable box")
        page.fill("#plstloc", str(m3u))
        page.select_option("#plstbuf", "15")
        page.click("#plstadd")
        row = page.locator("#plstlist .tbox")
        row.wait_for()
        assert "3 of 3 channels on" in row.inner_text()
        assert "15s buffer" in row.inner_text()
        row.locator("details.gsedit summary").click()
        row.locator("select.pbuf").select_option("6")
        row.locator('button[data-act="pl-save"]').click()
        page.wait_for_function(
            "() => document.querySelector('#plstlist .tbox').innerText.includes('6s buffer')")
        assert db.one("SELECT live_buffer_seconds FROM tuner_boxes WHERE kind = 'm3u'")[0] == 6
        # The address is never drawn.
        assert str(m3u) not in page.content()
        # Turn the Movies group off.
        row.locator("summary:has-text('Groups and channels')").click()
        movies = row.locator('.plgrow[data-group="Movies"] .plgon')
        movies.wait_for()
        movies.uncheck()
        page.wait_for_function(
            "() => document.querySelector('#plstlist .tbhead .dim').textContent"
            ".indexOf('2 of 3') === 0")
        assert db.one("SELECT enabled FROM playlist_channels WHERE name = 'Old Movie'")["enabled"] == 0
        # The Channels page shows the taken number.
        page.click('.nav-item[data-sec="guide"]')
        page.click('#settabs .tab[data-tab="numbers"]')
        page.wait_for_selector("#cnlist .cnrow")
        text = page.locator("#cnlist").inner_text()
        assert "Daily News" in text or "1000" in text
        assert page.locator("#cnlist .pill.bad").count() == 1
        assert "Old Movie" not in text
        # Remove it through the red dialog.
        page.click('.nav-item[data-sec="sources"]')
        page.click('#settabs .tab[data-tab="playlists"]')
        page.locator('#plstlist button[data-act="pl-remove"]').click()
        page.locator("#confirmremove").wait_for()
        assert page.locator("#crtext").inner_text() == "Removes 3 channels."
        page.click("#crgo")
        page.wait_for_selector("#plstlist .tbox", state="detached")
        assert db.one("SELECT COUNT(*) FROM playlists")[0] == 0
        assert db.one("SELECT COUNT(*) FROM tuner_boxes WHERE kind = 'm3u'")[0] == 0
        assert page.csp_violations == []
    finally:
        stop()


def test_ignore_playlist_numbers_is_set_when_adding_and_edited_after(page, tmp_path):
    m3u = tmp_path / "list.m3u"
    m3u.write_text(
        "#EXTM3U\n"
        '#EXTINF:-1 tvg-chno="9" group-title="A",One\nhttp://s.example/1.ts\n'
        '#EXTINF:-1 tvg-chno="8" group-title="A",Two\nhttp://s.example/2.ts\n')
    _bare()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab[data-tab="playlists"]')
    page.fill("#plstname", "Numbered")
    page.fill("#plstloc", str(m3u))
    page.check("#plstignore")
    page.fill("#plstfirst", "400")
    page.click("#plstadd")
    row = page.locator("#plstlist .tbox")
    row.wait_for()
    nums = lambda: {r["name"]: r["vcn"] for r in db.query(  # noqa: E731
        "SELECT name, vcn FROM playlist_channels")}
    assert nums() == {"One": "400", "Two": "401"}
    # Edit: untick it and the playlist's own numbers come back.
    row.locator("details.gsedit summary").click()
    assert row.locator("input.pignore").is_checked()
    row.locator("input.pignore").uncheck()
    row.locator('button[data-act="pl-save"]').click()
    # The list is drawn again once the save is through, with the card closed.
    page.wait_for_selector("#plstlist details.gsedit[open]", state="detached")
    assert nums() == {"One": "9", "Two": "8"}
    assert page.csp_violations == []


def test_changing_the_first_number_warns_before_saving(page, tmp_path):
    m3u = tmp_path / "list.m3u"
    m3u.write_text("#EXTM3U\n"
                   '#EXTINF:-1 tvg-chno="9" group-title="A",One\nhttp://s.example/1.ts\n')
    _bare()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab[data-tab="playlists"]')
    page.fill("#plstname", "Numbered")
    page.fill("#plstloc", str(m3u))
    page.check("#plstignore")
    page.fill("#plstfirst", "400")
    page.click("#plstadd")
    row = page.locator("#plstlist .tbox")
    row.wait_for()
    row.locator("details.gsedit summary").click()
    note = row.locator(".plrenum")
    assert not note.is_visible(), "nothing changed yet"
    row.locator("input.pstart").fill("500")
    assert note.is_visible()
    assert note.inner_text() == "Saving gives this playlist's channels new numbers."
    # Back to the saved number: nothing to warn about.
    row.locator("input.pstart").fill("400")
    assert not note.is_visible()
    row.locator("input.pignore").uncheck()
    assert note.is_visible()
    assert page.csp_violations == []
