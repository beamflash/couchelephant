"""The guide filter bar, the star on a channel, and search from the page."""
from app import db
from app.guides import index as guide_index


def _channels(page):
    return page.locator(".gch").count()


def test_the_filter_bar_renders_and_all_is_chosen(guide):
    assert guide.locator("#g-filterbar").is_visible()
    assert guide.locator("#fbtn").is_visible()
    assert guide.locator("#g-favorites").get_attribute("aria-pressed") == "false"
    assert guide.locator("#g-jump").is_visible()
    assert guide.locator("#sbtoggle").is_visible()
    guide.click("#fbtn")
    guide.wait_for_selector("#fmenu.open")
    assert guide.locator("#g-source").input_value() == "all"
    assert guide.locator("#g-category").inner_text() == "Category: All"


def test_an_empty_favorites_filter_says_how_to_add_one(page):
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    page.click("#g-favorites")
    page.wait_for_selector("#nofavorites")
    assert "Star a channel" in page.locator("#nofavorites").inner_text()
    assert page.locator(".gch").count() == 0


def test_starring_a_channel_puts_it_on_favorites_and_unstarring_removes_it(guide):
    all_channels = _channels(guide)
    star = guide.locator(".gchcol .gstar").first
    star.click()
    guide.wait_for_selector(".gchcol .gstar.on")
    assert db.one("SELECT COUNT(*) n FROM favorite_channels")["n"] == 1

    guide.click("#g-favorites")
    guide.wait_for_selector(".gprog")
    assert _channels(guide) == 1 < all_channels

    guide.locator(".gchcol .gstar.on").click()
    guide.wait_for_selector("#nofavorites")
    assert db.one("SELECT COUNT(*) n FROM favorite_channels")["n"] == 0


def test_the_sports_category_keeps_only_channels_with_sport(guide):
    guide.click("#fbtn")
    guide.wait_for_selector("#fmenu.open")
    guide.click("#g-category")
    guide.click('.g-catopt[data-cat="Sports"][data-kind="genre"]')
    guide.wait_for_selector(".gprog")
    assert guide.locator("#g-category").inner_text() == "Category: Sports"
    assert "Filters (1)" in guide.locator("#fbtn").inner_text()
    titles = [guide.locator(".gprog").nth(i).get_attribute("title") or ""
              for i in range(guide.locator(".gprog").count())]
    assert titles and all("Chiefs" in t or "Bills" in t or "\n" in t for t in titles)


def test_searching_for_a_channel_finds_what_is_on_it(page):
    row = db.one("SELECT call_sign FROM channels WHERE call_sign != '' LIMIT 1")
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    page.click("#sbtoggle")
    page.fill("#sbinput", row["call_sign"])
    page.keyboard.press("Enter")
    page.wait_for_selector("#g-search-panel #grid")
    assert page.locator("#g-filterbar").is_visible(), "the filter bar stays on a search"


def test_the_star_is_not_inside_the_channel_button(guide):
    assert guide.locator(".gch .gstar").count() == 0
    box = guide.locator(".gchcol .gstar").first.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24


def test_a_set_star_is_fully_visible(guide):
    guide.locator(".gchcol .gstar").first.click()
    guide.wait_for_selector(".gstar.on")
    assert guide.eval_on_selector(".gstar.on", "e => getComputedStyle(e).opacity") == "1"


def test_enter_on_the_star_toggles_it_and_does_not_start_playback(browser, base_url, synced):
    from tests.ui.conftest import _page
    ctx, page = _page(browser, base_url, viewport={"width": 1440, "height": 900})
    try:
        page.goto("/guide")
        page.wait_for_selector(".gprog")
        assert page.locator(".gch.watch").count() >= 1, "the label is a watch button here"
        # Replace tuning with a note of what was asked, so a test never tunes.
        page.evaluate("window.__watched = null; CE.Player.watch = function (c) { window.__watched = c; }")
        star = page.locator(".gchcol .gstar").first
        star.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector(".gstar.on")
        assert page.evaluate("window.__watched") is None
        # Enter on the label itself still watches.
        page.locator(".gch.watch").first.focus()
        page.keyboard.press("Enter")
        assert page.evaluate("window.__watched") is not None
    finally:
        ctx.close()


def test_the_filter_controls_carry_accessible_state(guide):
    assert guide.locator("#g-filterbar [role=tab]").count() == 0
    assert guide.locator("#fbtn").get_attribute("aria-expanded") == "false"
    assert guide.locator("#g-favorites").get_attribute("aria-pressed") == "false"
    assert guide.locator("#g-jump").get_attribute("aria-expanded") == "false"
    guide.click("#fbtn")
    guide.wait_for_selector("#fmenu.open")
    assert guide.locator("#fbtn").get_attribute("aria-expanded") == "true"
    assert guide.locator("#g-category").get_attribute("aria-expanded") == "false"


def test_a_search_result_recording_opens_on_the_recordings_page(page):
    with db.tx() as c:
        c.execute("""INSERT INTO recordings (uid, kind, state, title, show_title, section,
                                             channel_vcn, begins_at, ends_at)
                     VALUES ('uzz','recording','finished','Zebra Hour','Zebra Hour','shows',
                             '41.1',1000,2000)""")
        rid = c.execute("SELECT id FROM recordings WHERE uid = 'uzz'").fetchone()[0]
    page.goto("/guide?q=zebra")
    page.click('#recresults + .card a')
    page.wait_for_selector(f'[data-rec="{rid}"].hit')


def test_scrolling_favorites_for_more_time_keeps_every_row_once(page):
    with db.tx() as c:
        for r in db.query("SELECT vcn FROM channels"):
            c.execute("INSERT OR IGNORE INTO favorite_channels (vcn, added_at) VALUES (?, 1)",
                      (r["vcn"],))
        guide_index.sync_channel_metadata(c)
    guide_index.bump_meta_version()
    page.goto("/guide?tab=favorites")
    page.wait_for_selector(".gprog")
    rows = page.locator(".growr").count()
    initial_max_t = page.eval_on_selector_all(
        ".gtick", "els => Math.max.apply(null, els.map(e => +e.dataset.t))")
    assert rows >= 2
    page.evaluate("var w = document.getElementById('gw'); w.scrollLeft = w.scrollWidth")
    page.wait_for_timeout(600)
    later_max_t = page.eval_on_selector_all(
        ".gtick", "els => Math.max.apply(null, els.map(e => +e.dataset.t))")
    assert later_max_t > initial_max_t, "more time was loaded"
    vcns = page.eval_on_selector_all(".growr", "els => els.map(e => e.dataset.vcn)")
    assert len(vcns) == rows == len(set(vcns)), "no row repeated, none lost"
    assert page.locator(".growr .glane:empty").count() < rows


def test_scrolling_a_category_for_more_channels_keeps_every_row_once(page):
    import time

    now = int(time.time())
    news_mask = guide_index.normalize_genre_mask(["News"])
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title, section, genres, teams, genre_mask) "
                  "VALUES ('nz','Zed News','shows','[\"News\"]','[]',?)", (news_mask,))
        for i in range(75):
            vcn = f"{70 + i}.1"
            c.execute("INSERT INTO channels (vcn, call_sign, title) VALUES (?,?,?)",
                      (vcn, f"Z{i}", f"{vcn} Z{i}"))
            c.execute("""INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign,
                                              channel_title, begins_at, ends_at, genre_mask)
                         VALUES (?,?,?,?,?,?,?,?)""",
                      (f"nz{i}", "nz", vcn, f"Z{i}", vcn, now - 600, now + 7200, news_mask))
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channel_genres(c, now=now)
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()

    page.goto("/guide?tab=news")
    page.wait_for_selector(".gprog")
    for _ in range(10):
        page.evaluate("var w = document.getElementById('gw'); w.scrollTop = w.scrollHeight")
        page.wait_for_timeout(400)
        if page.locator('.growr[data-vcn="144.1"]').count():
            break
    vcns = page.eval_on_selector_all(".growr", "els => els.map(e => e.dataset.vcn)")
    assert len(vcns) == 75 == len(set(vcns))
    assert vcns == sorted(vcns, key=float), "in channel order"


def test_a_genre_channel_whose_match_is_past_the_first_chunk_shows_once(page, synced):
    """Page down through more channels than one page holds, then right past the
    first eight hours: the channel with its only match late must appear once,
    with its program, and none repeated or empty."""
    import time
    now = int(time.time()) // 1800 * 1800
    news_mask = guide_index.normalize_genre_mask(["News"])
    with db.tx() as c:
        c.execute("INSERT OR REPLACE INTO programs (guid, title, section, genres, teams, genre_mask) "
                  "VALUES ('nt','Tab News','shows','[\"News\"]','[]',?)", (news_mask,))
        for i in range(65):
            vcn = f"80.{i}"
            c.execute("INSERT INTO channels (vcn, call_sign, title) VALUES (?,?,?)",
                      (vcn, f"T{i}", vcn))
            c.execute("""INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign,
                         channel_title, begins_at, ends_at, genre_mask) VALUES (?,?,?,?,?,?,?,?)""",
                      (f"tn{i}", "nt", vcn, f"T{i}", vcn, now, now + 1800, news_mask))
        c.execute("INSERT INTO channels (vcn, call_sign, title) VALUES ('99.9','LATE','99.9')")
        c.execute("""INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign,
                     channel_title, begins_at, ends_at, genre_mask) VALUES ('tlate','nt','99.9','LATE','99.9',?,?,?)""",
                  (now + 9 * 3600, now + 10 * 3600, news_mask))
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channel_genres(c, now=now)
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()

    page.goto("/guide?tab=news")
    page.wait_for_selector(".gprog")
    for _ in range(30):
        page.evaluate("var w = document.getElementById('gw'); w.scrollTop = w.scrollHeight;")
        page.wait_for_timeout(250)
        if page.locator('.growr[data-vcn="99.9"]').count():
            break
    assert page.locator('.growr[data-vcn="99.9"]').count() == 1
    for _ in range(30):
        page.evaluate("var w = document.getElementById('gw'); w.scrollLeft = w.scrollWidth;")
        page.wait_for_timeout(250)
        if page.locator('.gprog[data-vcn="99.9"]').count():
            break
    assert page.locator('.gprog[data-vcn="99.9"]').count() == 1
    assert page.locator('.growr[data-vcn="99.9"]').count() == 1
    seen = page.eval_on_selector_all(".growr", "els => els.map(e => e.dataset.vcn)")
    assert len(seen) == len(set(seen)), "no channel row is drawn twice"
