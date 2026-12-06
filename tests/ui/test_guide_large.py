"""Playwright tests for large guide filter bar, 2D sliding window, Jump, and split search."""
import json
import time

from app import db
from app.guides import index as guide_index


def _clear_guide():
    with db.tx() as c:
        for tbl in (
            "channel_genres",
            "airings",
            "programs",
            "playlist_channels",
            "playlists",
            "favorite_channels",
            "channels",
            "guide_sources",
        ):
            c.execute(f"DELETE FROM {tbl}")
        c.execute("INSERT INTO channels_fts(channels_fts) VALUES('delete-all')")
        c.execute("INSERT INTO programs_fts(programs_fts) VALUES('delete-all')")
    guide_index.bump_meta_version()


def _seed_multi_source():
    _clear_guide()
    now = int(time.time()) // 1800 * 1800
    sports_mask = guide_index.normalize_genre_mask(["NFL Football"], section="sports")
    news_mask = guide_index.normalize_genre_mask(["News"])
    movie_mask = guide_index.normalize_genre_mask(["Movie"], section="movies", ptype="movie")
    show_mask = guide_index.normalize_genre_mask(["Game Show"])

    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, enabled) VALUES ('xmltv', 'XMLTV', 1)"
        ).lastrowid
        c.execute(
            "INSERT INTO playlists (id, name, location, enabled) VALUES "
            "(1, 'Main IPTV', 'http://x/1.m3u', 1),"
            "(2, 'Empty IPTV', 'http://x/2.m3u', 1)"
        )
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, guide_channel_id) VALUES (?,?,?,?,?)",
            [
                ("4.1", "KDAF", "4.1 KDAF", "tuner", 1),
                ("5.1", "KCTV", "5.1 KCTV", "tuner", 1),
                ("1001", "HBO", "HBO East", "m3u", 1),
                ("1002", "ESPN", "ESPN East", "m3u", 1),
                ("1003", "BARE", "Bare M3U", "m3u", None),
            ],
        )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            [
                (1, "k1", "HBO East", "US | Movies", "http://s/1001", "1001"),
                (1, "k2", "ESPN East", "US | Sports", "http://s/1002", "1002"),
                (1, "k3", "Bare M3U", "", "http://s/1003", "1003"),
            ],
        )
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES ('4.1', 1), ('1002', 1)")
        c.executemany(
            "INSERT INTO programs (guid, title, grandparent_title, section, genres, genre_mask, source_id) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                ("p_spt", "Chiefs at Bills", "NFL Football", "sports", '["NFL Football"]', sports_mask, sid),
                ("p_nws", "Evening News", "", "shows", '["News"]', news_mask, sid),
                ("p_mov", "Feature Film", "", "movies", '["Movie"]', movie_mask, sid),
                ("p_jep", "Jeopardy", "", "shows", '["Game Show"]', show_mask, sid),
            ],
        )
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign, channel_title, "
            "begins_at, ends_at, premiere, drm, genre_mask) VALUES (?,?,?,?,?,?,?,?,0,?)",
            [
                ("a_41", "p_spt", "4.1", "KDAF", "4.1 KDAF", now - 600, now + 3600, 1, sports_mask),
                ("a_51", "p_nws", "5.1", "KCTV", "5.1 KCTV", now - 600, now + 3600, 0, news_mask),
                ("a_1001", "p_mov", "1001", "HBO", "HBO East", now - 600, now + 3600, 0, movie_mask),
                ("a_1002", "p_spt", "1002", "ESPN", "ESPN East", now - 600, now + 3600, 1, sports_mask),
                ("a_1002_j", "p_jep", "1002", "ESPN", "ESPN East", now + 3600, now + 7200, 0, show_mask),
            ],
        )
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channel_genres(c, now=now)
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()
    return now


def _open_filters(page):
    if not page.locator("#fmenu.open").count():
        page.click("#fbtn")
        page.wait_for_selector("#fmenu.open")


def test_source_category_favorites_composition_and_adaptive_dropdown(page):
    _seed_multi_source()
    page.goto("/guide")
    page.wait_for_selector(".gprog")

    _open_filters(page)
    opts = page.locator("#g-source option").all_inner_texts()
    assert opts == ["All (5)", "Antenna (2)", "Main IPTV (3)", "Empty IPTV (0)"]

    # Source = All shows both Genres and IPTV Groups sections
    page.click("#g-category")
    secs = page.locator("#g-catlist .g-catsec").all_text_contents()
    assert secs == ["Genres", "IPTV Groups"]
    page.click("#g-category")  # close

    # Source = Main IPTV swaps Category to that playlist's groups
    page.select_option("#g-source", "m3u:1")
    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('.growr')).map(e => e.dataset.vcn).join(',') === '1001,1002,1003'"
    )
    page.click("#g-category")
    assert page.locator("#g-catlist .g-catsec").count() == 0
    cat_texts = page.locator("#g-catlist .g-catopt").all_inner_texts()
    assert any("US | Sports" in t for t in cat_texts)
    assert any("Ungrouped" in t for t in cat_texts)

    # Pick US | Sports + Favorites -> composes cleanly to 1002
    page.click('.g-catopt[data-cat="US | Sports"]')
    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('.growr')).map(e => e.dataset.vcn).join(',') === '1002'"
    )
    page.click("#g-favorites")
    page.wait_for_selector("#g-favorites.on")
    assert page.eval_on_selector_all(".growr", "els => els.map(e => e.dataset.vcn)") == ["1002"]

    # Switch to Empty IPTV (0 groups) -> Category falls back to curated genres and resets to All
    page.click("#g-favorites")  # turn off
    _open_filters(page)
    page.select_option("#g-source", "m3u:2")
    page.wait_for_function("() => document.querySelector('#g-category').textContent === 'Category: All'")
    page.click("#g-category")
    assert page.locator('.g-catopt[data-cat="Sports"][data-kind="genre"]').count() == 1
    page.click("#g-category")

    # Switch to Antenna -> Category shows curated genres, only 4.1 & 5.1 shown
    _open_filters(page)
    page.select_option("#g-source", "antenna")
    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('.growr')).map(e => e.dataset.vcn).join(',') === '4.1,5.1'"
    )


def test_long_group_list_inline_search_and_truncated_server_lookup(page):
    _clear_guide()
    now = int(time.time()) // 1800 * 1800
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'Big IPTV', 'http://x/1', 1)")
        c.execute("INSERT INTO programs (guid, title, section) VALUES ('p1', 'Show', 'shows')")
        ch_rows = []
        pc_rows = []
        air_rows = []
        for i in range(1, 21):
            vcn = str(1000 + i)
            grp = f"Group {i:02d}"
            ch_rows.append((vcn, f"C{i}", f"Chan {i}", "m3u", "m3u", 1, grp, 1, 1, 0, 1000 + i, 0))
            pc_rows.append((1, f"k{i}", f"Chan {i}", grp, f"http://s/{i}", vcn))
            air_rows.append((f"a{i}", "p1", vcn, f"C{i}", f"Chan {i}", now - 300, now + 3600))
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
            "group_title, active, shown, is_favorite, vcn_major, vcn_minor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ch_rows,
        )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            pc_rows,
        )
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign, channel_title, "
            "begins_at, ends_at) VALUES (?,?,?,?,?,?,?)",
            air_rows,
        )
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()

    page.goto("/guide")
    page.wait_for_selector(".gprog")
    _open_filters(page)
    page.select_option("#g-source", "m3u:1")
    page.click("#g-category")
    page.wait_for_selector("#g-category-search")
    page.fill("#g-category-search", "Group 18")
    opts = page.locator("#g-catlist .g-catopt").all_inner_texts()
    assert len(opts) == 1 and "Group 18" in opts[0]
    page.click('.g-catopt[data-cat="Group 18"]')
    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('.growr')).map(e => e.dataset.vcn).join(',') === '1018'"
    )

    # Now add 245 more groups so Source = All has >250 groups (groups_truncated=true)
    with db.tx() as c:
        ch_rows = []
        pc_rows = []
        for i in range(21, 266):
            vcn = str(1000 + i)
            grp = f"Group {i:03d}"
            ch_rows.append((vcn, f"C{i}", f"Chan {i}", "m3u", "m3u", 1, grp, 1, 1, 0, 1000 + i, 0))
            pc_rows.append((1, f"k{i}", f"Chan {i}", grp, f"http://s/{i}", vcn))
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
            "group_title, active, shown, is_favorite, vcn_major, vcn_minor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ch_rows,
        )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            pc_rows,
        )
    guide_index.bump_meta_version()

    group_calls = []
    page.on("request", lambda req: group_calls.append(req.url) if "/api/tv/guide/groups" in req.url else None)
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    _open_filters(page)
    page.select_option("#g-source", "all")
    page.click("#g-category")
    page.fill("#g-category-search", "Group 255")
    page.wait_for_selector('.g-catopt[data-cat="Group 255"]')
    assert group_calls, "truncated group list queries /api/tv/guide/groups"


def test_filter_persists_in_localstorage_and_falls_back_on_deleted_playlist(page):
    _seed_multi_source()
    page.goto("/guide")
    page.wait_for_selector(".gprog")

    _open_filters(page)
    page.select_option("#g-source", "m3u:1")
    page.click("#g-category")
    page.click('.g-catopt[data-cat="US | Sports"]')
    page.click("#g-favorites")
    page.wait_for_selector("#g-favorites.on")

    stored = json.loads(page.evaluate("localStorage.getItem('ce.guide.filter.v1')"))
    assert stored == {
        "source": "m3u:1",
        "category": "US | Sports",
        "categoryKind": "group",
        "favorites": True,
    }

    page.reload()
    page.wait_for_selector(".gprog")
    _open_filters(page)
    assert page.locator("#g-source").input_value() == "m3u:1"
    assert page.locator("#g-category").inner_text() == "Category: US | Sports"
    assert page.locator("#g-favorites.on").count() == 1
    assert page.eval_on_selector_all(".growr", "els => els.map(e => e.dataset.vcn)") == ["1002"]

    # Delete playlist 1; reload falls back cleanly to All and updates localStorage
    with db.tx() as c:
        c.execute("DELETE FROM playlist_channels WHERE playlist_id = 1")
        c.execute("DELETE FROM playlists WHERE id = 1")
        c.execute("DELETE FROM channels WHERE playlist_id = 1")
        guide_index.sync_channel_metadata(c)
        guide_index.rebuild_channels_fts(c)
    guide_index.bump_meta_version()

    page.reload()
    page.wait_for_selector(".gprog")
    _open_filters(page)
    assert page.locator("#g-source").input_value() == "all"
    assert page.locator("#g-category").inner_text() == "Category: All"
    stored_after = json.loads(page.evaluate("localStorage.getItem('ce.guide.filter.v1')"))
    assert stored_after["source"] == "all" and stored_after["category"] == "all"


def test_jump_popover_404_200_highlight_no_tune_and_restore_pill(page):
    _seed_multi_source()
    page.goto("/guide")
    page.wait_for_selector(".gprog")

    page.evaluate("window.__watched = null; if (window.CE && CE.Player) CE.Player.watch = function (c) { window.__watched = c; };")
    _open_filters(page)
    page.select_option("#g-source", "m3u:1")
    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('.growr')).map(e => e.dataset.vcn).join(',') === '1001,1002,1003'"
    )
    saved_before = page.evaluate("localStorage.getItem('ce.guide.filter.v1')")

    # Keyboard shortcut 'g' opens Jump popover and focuses input
    page.keyboard.press("g")
    page.wait_for_selector("#g-jump-pop.open")
    assert page.evaluate("document.activeElement.id === 'g-jump-input'")

    # 404 keeps popover open with inline error and preserves active filter
    page.fill("#g-jump-input", "99999")
    page.keyboard.press("Enter")
    page.wait_for_selector("#g-jump-err:not([hidden])")
    assert "99999" in page.locator("#g-jump-err").inner_text()
    assert page.locator("#g-jump-pop.open").is_visible()
    assert "Filters (1)" in page.locator("#fbtn").inner_text()

    # Shorthand "4" -> "4.1": clears filter temporarily without touching localStorage, never calls watch()
    page.fill("#g-jump-input", "4")
    page.keyboard.press("Enter")
    page.wait_for_selector('[id="channel-4.1"].ghit')
    assert not page.locator("#g-jump-pop").is_visible()
    assert page.evaluate("window.__watched") is None
    assert page.locator("#g-restore-pill").is_visible()
    assert "Showing all channels to reach 4.1" in page.locator("#g-restore-text").inner_text()
    assert page.evaluate("localStorage.getItem('ce.guide.filter.v1')") == saved_before

    # One-click restore brings back Main IPTV
    page.click("#g-restore-btn")
    page.wait_for_function(
        "() => document.getElementById('g-restore-pill').hidden && "
        "Array.from(document.querySelectorAll('.growr')).map(e => e.dataset.vcn).join(',') === '1001,1002,1003'"
    )
    _open_filters(page)
    assert page.locator("#g-source").input_value() == "m3u:1"


def test_rapid_filter_switching_discards_stale_responses(page):
    _seed_multi_source()
    page.goto("/guide")
    page.wait_for_selector(".gprog")

    def intercept(route):
        if "category=Sports" in route.request.url:
            time.sleep(0.45)
        route.continue_()

    page.route("**/api/tv/guide?*", intercept)

    # Trigger Sports (delayed), then immediately switch to News (fast)
    _open_filters(page)
    page.click("#g-category")
    page.click('.g-catopt[data-cat="Sports"][data-kind="genre"]')
    page.click("#g-category")
    page.click('.g-catopt[data-cat="News"][data-kind="genre"]')

    page.wait_for_function(
        "() => Array.from(document.querySelectorAll('.growr')).map(e => e.dataset.vcn).join(',') === '5.1'"
    )
    page.wait_for_timeout(650)
    assert page.eval_on_selector_all(".growr", "els => els.map(e => e.dataset.vcn)") == ["5.1"]


def test_split_search_tabs_auto_select_show_in_guide_and_search_all(page):
    _seed_multi_source()
    page.goto("/guide")
    page.wait_for_selector(".gprog")

    # Filter to Antenna, then search for "HBO" (only on Main IPTV)
    _open_filters(page)
    page.select_option("#g-source", "antenna")
    page.wait_for_function("() => document.querySelectorAll('.growr').length === 2")
    page.click("#fbtn")

    page.click("#sbtoggle")
    page.fill("#sbinput", "HBO")
    page.keyboard.press("Enter")
    page.wait_for_selector("#search-all-btn")
    assert "Channels (0)" in page.locator("#search-tab-channels").inner_text()

    # Click "Search all channels" -> auto-selects Channels (1)
    page.click("#search-all-btn")
    page.wait_for_selector("#search-tab-channels.on")
    assert "Channels (1)" in page.locator("#search-tab-channels").inner_text()
    assert page.locator('#g-search-channels [data-watch-vcn="1001"]').is_visible()
    assert page.locator('#g-search-channels [data-guide-vcn="1001"]').is_visible()

    # "Show in guide" closes search and jumps to 1001
    page.click('#g-search-channels [data-guide-vcn="1001"]')
    page.wait_for_selector('[id="channel-1001"].ghit')
    assert not page.locator("#g-search-panel").is_visible()

    # Search for a program that matches 0 channels -> auto-selects Programs tab
    page.click("#sbtoggle")
    page.fill("#sbinput", "Jeopardy")
    page.keyboard.press("Enter")
    page.wait_for_selector("#search-tab-programs.on")
    assert "Channels (0)" in page.locator("#search-tab-channels").inner_text()
    assert "Programs (1)" in page.locator("#search-tab-programs").inner_text()


def test_secondary_filters_lazy_load_facets_only_on_click(page):
    _seed_multi_source()
    facet_calls = []
    page.on("request", lambda req: facet_calls.append(req.url) if "/api/facets" in req.url else None)

    page.goto("/guide")
    page.wait_for_selector(".gprog")
    assert facet_calls == []

    page.click("#fbtn")
    page.wait_for_selector("#fgrid .fsec")
    assert len(facet_calls) == 1


def test_sliding_window_bounds_dom_to_180_channels_and_2_time_chunks(page):
    _clear_guide()
    now = int(time.time()) // 1800 * 1800
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title, section) VALUES ('p1', 'Marathon', 'shows')")
        ch_rows = []
        air_rows = []
        for i in range(100, 340):
            vcn = str(i)
            ch_rows.append((vcn, f"C{i}", f"Chan {i}", "tuner", "antenna", None, 1, 1, 0, i, 0))
            for h in range(0, 20, 2):
                air_rows.append((f"a_{i}_{h}", "p1", vcn, f"C{i}", f"Chan {i}",
                                 now + h * 3600, now + (h + 2) * 3600))
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
            "active, shown, is_favorite, vcn_major, vcn_minor) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ch_rows,
        )
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign, channel_title, "
            "begins_at, ends_at) VALUES (?,?,?,?,?,?,?)",
            air_rows,
        )
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()

    page.goto("/guide")
    page.wait_for_selector(".gprog")

    # Scroll down to load pages 2, 3, and 4 -> DOM rows stay capped at 180
    for _ in range(30):
        page.evaluate("var w = document.getElementById('gw'); w.scrollTop = w.scrollHeight;")
        page.wait_for_timeout(200)
        if page.locator('.growr[data-vcn="339"]').count():
            break
    assert page.locator('.growr[data-vcn="339"]').count() == 1
    assert page.locator(".growr").count() <= 180

    # Scroll back up -> loads earlier channels cleanly and keeps DOM capped at 180
    for _ in range(30):
        page.evaluate("var w = document.getElementById('gw'); w.scrollTop = 0;")
        page.wait_for_timeout(200)
        if page.locator('.growr[data-vcn="100"]').count():
            break
    assert page.locator('.growr[data-vcn="100"]').count() == 1
    assert page.locator(".growr").count() <= 180

    # Scroll right past 12h -> advances tick timestamps while keeping <= 2 chunks (<= 25 ticks)
    initial_max_t = page.eval_on_selector_all(
        ".gtick", "els => Math.max.apply(null, els.map(e => +e.dataset.t))")
    for _ in range(2):
        page.evaluate("var w = document.getElementById('gw'); w.scrollLeft = w.scrollWidth;")
        page.wait_for_timeout(500)
    later_max_t = page.eval_on_selector_all(
        ".gtick", "els => Math.max.apply(null, els.map(e => +e.dataset.t))")
    assert later_max_t > initial_max_t
    assert page.locator(".gtick").count() <= 25


def test_unified_filters_menu_badge_count_and_clear_keeps_favorites(page):
    _seed_multi_source()
    page.goto("/guide")
    page.wait_for_selector(".gprog")

    assert page.locator("#g-controls #fbtn").is_visible()
    assert page.locator("#g-controls #g-favorites").is_visible()
    assert page.locator("#g-controls #g-jump").is_visible()
    assert not page.locator("#g-source").is_visible()
    assert not page.locator("#g-category").is_visible()

    _open_filters(page)
    assert page.locator("#fmenu #g-source").is_visible()
    assert page.locator("#fmenu #g-category").is_visible()
    assert page.locator("#fmenu #fq").is_visible()
    assert page.locator("#fmenu #fgrid .fsec").count() >= 1

    # Source -> Filters (1)
    page.select_option("#g-source", "m3u:1")
    page.wait_for_function("() => document.getElementById('fbtn').textContent.includes('Filters (1)')")

    # Category -> Filters (2)
    page.click("#g-category")
    page.click('.g-catopt[data-cat="US | Sports"]')
    page.wait_for_function("() => document.getElementById('fbtn').textContent.includes('Filters (2)')")

    # Airing facet -> Filters (3)
    page.locator('#fgrid .fbox[data-k="inc"]').first.click()
    page.wait_for_function("() => document.getElementById('fbtn').textContent.includes('Filters (3)')")

    # Favorites stays dedicated and separate from the Filters count
    page.click("#g-favorites")
    page.wait_for_selector("#g-favorites.on")
    assert "Filters (3)" in page.locator("#fbtn").inner_text()

    # Clear inside Filters resets Source, Category, and facets while keeping Favorites active
    _open_filters(page)
    page.click("#fclear")
    page.wait_for_function(
        "() => document.getElementById('fbtn').textContent.trim() === 'Filters' && "
        "!document.getElementById('fbtn').classList.contains('on')"
    )
    assert page.locator("#g-source").input_value() == "all"
    assert page.locator("#g-category").inner_text() == "Category: All"
    assert page.locator("#g-favorites.on").count() == 1


def test_quick_jump_positions_and_left_edge_triggers(page):
    _clear_guide()
    now = int(time.time()) // 1800 * 1800
    with db.tx() as c:
        c.execute("INSERT INTO programs (guid, title, section) VALUES ('p1', 'Show', 'shows')")
        ch_rows = []
        air_rows = []
        for i in range(1, 102):
            vcn = str(i)
            ch_rows.append((vcn, f"C{i}", f"Chan {i}", "tuner", "antenna", None, 1, 1, 0, i, 0))
            air_rows.append((f"a_{i}", "p1", vcn, f"C{i}", f"Chan {i}", now - 300, now + 3600))
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
            "active, shown, is_favorite, vcn_major, vcn_minor) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ch_rows,
        )
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign, channel_title, "
            "begins_at, ends_at) VALUES (?,?,?,?,?,?,?)",
            air_rows,
        )
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()

    page.goto("/guide")
    page.wait_for_selector(".gprog")

    # Click Channel corner -> opens Quick Jump focused on Top
    page.click("#g-corner")
    page.wait_for_selector("#g-jump-pop.open")
    assert page.evaluate("document.activeElement.id === 'g-jump-top'")
    page.click("#g-jump-bottom")
    page.wait_for_selector("#channel-101.ghit")
    assert not page.locator("#g-jump-pop").is_visible()

    # Click left-edge quick-jump button on a channel row -> jump Halfway (channel 51)
    page.locator(".gjumpedge").last.click()
    page.wait_for_selector("#g-jump-pop.open")
    page.click("#g-jump-half")
    page.wait_for_selector("#channel-51.ghit")

    # Pressing ArrowLeft while focused on a channel opens Quick Jump focused on Top
    page.locator('#channel-51 .gch.watch').focus()
    page.keyboard.press("ArrowLeft")
    page.wait_for_selector("#g-jump-pop.open")
    assert page.evaluate("document.activeElement.id === 'g-jump-top'")
    page.click("#g-jump-q1")
    page.wait_for_selector("#channel-26.ghit")

    page.click("#g-jump")
    page.wait_for_selector("#g-jump-pop.open")
    page.click("#g-jump-q3")
    page.wait_for_selector("#channel-76.ghit")

    page.click("#g-jump")
    page.wait_for_selector("#g-jump-pop.open")
    page.click("#g-jump-top")
    page.wait_for_selector("#channel-1.ghit")


def test_fq_narrows_on_every_keystroke(page):
    _seed_multi_source()
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    _open_filters(page)
    page.wait_for_selector("#fgrid .frow-name")

    all_facets = page.evaluate("() => fetch('/api/facets').then(r => r.json())")
    all_rows = [row for sec in all_facets for row in sec["rows"]]
    assert all_rows, "test guide has facets"

    fq = page.locator("#fq")
    fq.click()
    typed = ""
    for ch in "sp":
        fq.press(ch)
        typed += ch
        expected = [r["name"] for r in all_rows if typed in r["name"].lower()]
        assert expected, f"fixture must have facets matching {typed!r}"
        page.wait_for_function(
            "(n) => document.querySelectorAll('#fgrid .frow-name').length === n",
            arg=len(expected),
        )
        shown = page.locator("#fgrid .frow-name .t").all_inner_texts()
        assert len(shown) == len(expected)
        assert all(typed in name.lower() for name in shown)

