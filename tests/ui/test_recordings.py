"""The Schedules page (what is set to record): sub-tabs, the two views, passes, and adding one."""
import os

import pytest

from tests.ui.helpers import open_plex_settings


@pytest.fixture
def recordings(page):
    page.goto("/schedules")
    page.wait_for_selector(".subtab")
    return page


def _follow_the_chiefs(page):
    """Make the pass through the app, not through the guide.

    The server runs in this process, so calling it directly is the same code
    path the panel takes. Driving the guide as well would make every test on
    this page depend on the other one, which is how a suite ends up telling
    you the wrong thing when it breaks. The panel's own version of this is
    tested once, in test_record.py.
    """
    from app import db, passes, sync
    from app import plex as plexmod
    from app.routes import record as record_routes
    team = db.one("SELECT * FROM teams WHERE name LIKE 'Kansas City%'")
    record_routes._make_pass("team", team=dict(team))
    passes.run_passes()
    # The schedule is what Plex reports back, not what we asked for. Without
    # this the page is honestly empty, which is the behaviour, not a bug.
    p = plexmod.Plex(db.get_setting("plex_url"), db.get_setting("plex_token"))
    sync.sync_recordings(p)
    p.close()


def test_the_sub_tabs_are_the_same_lists_as_the_apps(recordings):
    labels = [recordings.locator(".subtab").nth(i).inner_text().strip()
              for i in range(recordings.locator(".subtab").count())]
    assert [x.split("(")[0].strip() for x in labels] == \
        ["Scheduled", "Sports pass", "Season pass"]
    assert "Next games" not in recordings.content()


def test_the_sub_tabs_switch_panes(recordings):
    assert recordings.locator('[data-pane="schedule"]').is_visible()
    for sub_tab in ("sports", "season"):
        recordings.click(f'.subtab[data-sub="{sub_tab}"]')
        assert recordings.locator('[data-pane="passes"]').is_visible()
        assert not recordings.locator('[data-pane="schedule"]').is_visible()


def test_the_schedule_starts_empty_and_says_so(recordings):
    recordings.wait_for_selector("#agenda .agend, #agenda .agrow", timeout=15000)
    assert "Nothing is scheduled yet" in recordings.locator("#agenda").inner_text()


def test_a_booked_recording_appears_with_who_and_why(page):
    _follow_the_chiefs(page)
    page.goto("/schedules")
    page.wait_for_selector(".agrow", timeout=15000)
    row = page.locator(".agrow").first
    assert "Chiefs" in row.inner_text()
    assert "pass" in row.inner_text().lower(), "it says why it is recording"
    assert row.locator("i.own.ce").count() == 1


def test_the_calendar_is_the_same_data_seen_differently(page):
    _follow_the_chiefs(page)
    page.goto("/schedules")
    page.wait_for_selector(".agrow", timeout=15000)
    page.click('[data-view="calendar"]')
    page.wait_for_selector("#calgrid .calday", timeout=15000)
    assert page.locator('[data-view-pane="calendar"]').is_visible()
    assert not page.locator('[data-view-pane="agenda"]').is_visible()
    assert "Chiefs" in page.locator("#calgrid").inner_text()


def test_the_calendar_moves_month_by_month_and_comes_back(page):
    page.goto("/schedules")
    page.click('[data-view="calendar"]')
    page.wait_for_selector("#calgrid .calday")
    first = page.locator("#calmonth").inner_text()
    page.click("#calnext")
    assert page.locator("#calmonth").inner_text() != first
    page.click("#caltoday")
    assert page.locator("#calmonth").inner_text() == first


def test_a_pass_is_listed_with_its_controls(page):
    _follow_the_chiefs(page)
    page.goto("/schedules")
    page.click('.subtab[data-sub="sports"]')
    page.wait_for_selector(".passrow", timeout=15000)
    row = page.locator(".passrow").first
    assert "Kansas City Chiefs" in row.inner_text()
    assert row.locator('[data-act="edit"]').count() == 1
    assert row.locator('[data-act="toggle"]').count() == 1
    assert row.locator('[data-act="remove"]').count() == 1
    assert row.locator("i.own.ce").count() == 1
    assert "1" in page.locator("#pcount-sports").inner_text()


def test_opening_a_pass_shows_what_it_will_record_and_why(page):
    _follow_the_chiefs(page)
    page.goto("/schedules")
    page.click('.subtab[data-sub="sports"]')
    page.wait_for_selector(".passrow", timeout=15000)
    page.click(".passrow .pmeta")
    page.wait_for_selector(".passdetail table", timeout=15000)
    detail = page.locator(".passdetail").first.inner_text()
    assert "Chiefs at Buccaneers" in detail
    assert "premiere" in detail.lower()
    assert "41.1" in detail


def test_pausing_a_pass_marks_it_paused(page):
    _follow_the_chiefs(page)
    page.goto("/schedules")
    page.click('.subtab[data-sub="sports"]')
    page.wait_for_selector(".passrow", timeout=15000)
    page.click('.passrow [data-act="toggle"]')
    # Not just any pill: every row already has its "Recorded by" one, so
    # waiting for a pill ended before the click had redrawn the row.
    page.wait_for_selector('.passrow .pill:text-is("paused")', timeout=15000)
    assert "paused" in page.locator(".passrow").first.inner_text()
    assert "Resume" in page.locator(".passrow").first.inner_text()


def test_removing_a_pass_empties_the_list(page):
    _follow_the_chiefs(page)
    page.goto("/schedules")
    page.click('.subtab[data-sub="sports"]')
    page.wait_for_selector(".passrow", timeout=15000)
    page.click('.passrow [data-act="remove"]')
    # Once the game it books is ahead, deleting asks about it. The booking can
    # still be on its way, and then there is no question.
    page.wait_for_selector('#passdel [data-ans="yes"], #passlist .empty', timeout=15000)
    if page.locator('#passdel [data-ans="yes"]').is_visible():
        page.click('#passdel [data-ans="yes"]')
    page.wait_for_selector("#passlist .empty", timeout=15000)


# ---- the add panel ----

def test_the_plus_button_opens_the_add_panel(recordings):
    recordings.click("#addrule")
    recordings.wait_for_selector("#rgo")
    assert "A recording schedule" in recordings.locator("#ovlbox").inner_text()
    assert recordings.locator("#rgo").is_disabled(), "nothing is chosen yet"


def test_the_team_list_has_a_search_box_that_filters(recordings):
    recordings.click("#addrule")
    recordings.wait_for_selector("#rlist button, #rlist .rrow", timeout=15000)
    before = recordings.locator("#rlist > *").count()
    recordings.fill("#rq", "Chiefs")
    recordings.wait_for_function(
        "n => document.querySelectorAll('#rlist > *').length < n",
        arg=before, timeout=15000)
    assert "Kansas City Chiefs" in recordings.locator("#rlist").inner_text()
    assert "Tampa" not in recordings.locator("#rlist").inner_text()


def test_the_add_panel_offers_plexs_own_settings(recordings):
    recordings.click("#addrule")
    recordings.wait_for_selector("#rlist > *", timeout=15000)
    # There before anything is chosen, and still there after.
    open_plex_settings(recordings)
    recordings.wait_for_selector('[data-set="minVideoQuality"]', timeout=15000)
    recordings.click("#rlist >> text=Kansas City Chiefs")
    recordings.wait_for_function(
        "() => /Kansas City Chiefs/.test("
        "document.getElementById('rpick').textContent)", timeout=15000)
    assert "Kansas City Chiefs" in recordings.locator("#rpick").inner_text()
    assert not recordings.locator("#rgo").is_disabled()


def test_the_add_panel_bar_names_who_will_own_the_rule(recordings):
    recordings.click("#addrule")
    recordings.wait_for_selector("#rlist > *", timeout=15000)
    recordings.click("#rlist >> text=Kansas City Chiefs")
    # Wait for the panel to settle on the chosen team. The settings are on
    # screen from the start now, so waiting on them proves nothing and the
    # source picker opened while the options were still being repainted.
    recordings.wait_for_function(
        "() => /Kansas City Chiefs/.test("
        "document.getElementById('rpick').textContent)", timeout=15000)
    assert "Plex schedule" in recordings.locator("#optbar").inner_text()
    recordings.click("#sec-nets > summary")
    recordings.wait_for_selector("#netbody .multirow")
    recordings.check('#netbody input[data-net="ABC"]')
    assert "CouchElephant schedule" in recordings.locator("#optbar").inner_text()


def test_a_plain_plex_recording_can_be_booked_from_the_add_panel(recordings):
    from tests import fake_plex
    recordings.click("#addrule")
    recordings.wait_for_selector("#rlist > *", timeout=15000)
    recordings.click("#rlist >> text=Kansas City Chiefs")
    open_plex_settings(recordings)
    recordings.wait_for_selector('[data-set="minVideoQuality"]', timeout=15000)
    recordings.click("#rgo")
    recordings.wait_for_function(
        "() => !document.getElementById('rgo')", timeout=30000)
    assert fake_plex.STATE.created, "Plex was actually asked for it"
    # No source limit, so Plex holds the rule and it is listed in Plex's colour.
    recordings.click('.subtab[data-sub="sports"]')
    recordings.wait_for_selector('.passrow[data-who="plex"]', timeout=15000)


def test_switching_to_a_programme_changes_what_is_searched(recordings):
    recordings.click("#addrule")
    recordings.wait_for_selector("#rlist > *", timeout=15000)
    recordings.check('input[name=rmode][value="series"]')
    recordings.wait_for_selector("#rq")
    assert "Search programs" in recordings.get_attribute("#rq", "placeholder")
    recordings.wait_for_function(
        "() => /Quiz Show/.test(document.getElementById('rlist').textContent)",
        timeout=15000)


@pytest.mark.parametrize("locale,first", [("en-US", "Sun"), ("en-GB", "Mon"),
                                          ("de-DE", "Mo"), ("fr-FR", "lun.")])
def test_the_calendar_week_starts_where_the_viewer_says(browser, base_url, synced,
                                                        locale, first):
    """The month grid always began on Sunday with English day names. Most of
    the world starts a week on Monday."""
    from tests.ui.conftest import _page
    ctx, page = _page(browser, base_url, viewport={"width": 1440, "height": 900},
                      locale=locale)
    try:
        page.goto("/schedules")
        page.click('[data-view="calendar"]')
        page.wait_for_selector("#calgrid .caldow", timeout=20000)
        names = page.locator("#calgrid .caldow").all_inner_texts()
        assert len(names) == 7, names
        assert names[0].strip().lower().startswith(first.lower()[:2]), \
            f"{locale} started the week on {names[0]!r}"
    finally:
        ctx.close()


def test_the_panel_shows_the_settings_in_force_on_a_recording(recordings):
    """Clicking a scheduled recording says what Plex is actually holding.

    The point is confidence: somebody who set an hour of padding should be able
    to see that the hour is there, rather than take it on trust.
    """
    from app import db, passes, sync
    from app import plex as plexmod
    from app.routes import record as record_routes

    team = db.one("SELECT * FROM teams WHERE name LIKE 'Kansas City%'")
    record_routes._make_pass("team", team=dict(team),
                             prefs={"endOffsetMinutes": "60",
                                    "startOffsetMinutes": "1"})
    passes.run_passes()
    p = plexmod.Plex(db.get_setting("plex_url"), db.get_setting("plex_token"))
    sync.sync_recordings(p)
    p.close()

    recordings.reload()
    recordings.wait_for_selector(".agrow")
    recordings.locator(".agrow").first.click()
    recordings.wait_for_selector(".setlist")

    said = recordings.locator(".setlist").inner_text()
    assert "Ends" in said and "60 minutes late" in said, said
    assert "Starts" in said and "1 minute early" in said, said
    # The pin is the airing above it, not a setting.
    assert "startTimeslot" not in said and "lineupChannel" not in said, said



def test_a_team_pass_is_a_sports_pass_and_not_a_season_pass(page):
    _follow_the_chiefs(page)
    page.goto("/schedules")
    page.click('.subtab[data-sub="season"]')
    page.wait_for_selector("#passlist .empty", timeout=15000)
    assert "No season pass yet" in page.locator("#passlist").inner_text()
    assert "1" in page.locator("#pcount-sports").inner_text()
    assert page.locator("#pcount-season").inner_text() == ""


# ---- the Recordings tab: search, views, filter, Unwatched ----

NOW = 1_800_000_000


def _seed(rows):
    """Finished recordings straight into the database.

    Each row is (title, show, section, ptype, channel number, channel name,
    begins_at, watched, bytes). A show name makes the title its episode name.
    """
    from app import db
    with db.tx() as c:
        for i, (title, show, section, ptype, vcn, chan, begins, watched, size) in enumerate(rows):
            c.execute(
                "INSERT INTO recordings (uid, kind, state, title, show_title, section, ptype, "
                "channel_vcn, channel_title, begins_at, ends_at, watched_through_at, bytes) "
                "VALUES (?, 'recording', 'finished', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"ui-rec-{i}-{begins}", title, show, section, ptype, vcn, chan, begins,
                 begins + 1800 if begins else None, NOW if watched else None, size))


def _four():
    _seed([
        ("The One With the Cake", "Friends", "shows", "episode", "41.1", "KCTV", NOW - 7200, False, 5),
        ("The One With the Pilot", "Friends", "shows", "episode", "41.1", "KCTV", NOW - 3600, False, 5),
        ("Casablanca", "Casablanca", "movies", "movie", "9.2", "MoviesPlus", NOW - 5400, False, 5),
        ("Chiefs at Bills", "NFL Football", "sports", "episode", "5.1", "GameNet", NOW - 1800, True, 5),
    ])


def _names(page):
    """The bold line of each drawn row or group, in order."""
    return [t.strip() for t in page.locator("#reclist .recrow > .pmeta > b, #reclist .recgroup > b")
            .all_inner_texts()]


def _pick(page, genre):
    """Choose a category through the Filters menu, the way a person does."""
    if not page.is_visible("#rf-cat"):
        page.click("#rf-btn")
    page.click("#rf-cat")
    page.click(f'#rf-catlist .g-catopt[data-cat="{genre}"]')


def _open(page, query=""):
    page.goto("/recordings" + query)
    page.wait_for_selector("#recsearch")
    page.wait_for_selector("#reclist .recrow, #reclist .recgroup, #reclist .empty", timeout=15000)


def _search(page, text):
    page.fill("#recsearch", text)
    page.wait_for_timeout(400)


def test_search_filters_by_title_episode_and_channel(page):
    _four()
    _open(page, "?view=airtime")
    assert len(_names(page)) == 4
    _search(page, "casa")
    assert _names(page) == ["Casablanca"]
    _search(page, "the one with the cake")
    assert _names(page) == ["Friends"]
    _search(page, "gamenet")
    assert _names(page) == ["NFL Football"]
    _search(page, "9.2")
    assert _names(page) == ["Casablanca"]
    _search(page, "FRIENDS")
    assert len(_names(page)) == 2


def test_search_with_no_match_says_so_and_clear_restores(page):
    _four()
    _open(page, "?view=airtime")
    _search(page, "zzzz")
    assert "No recordings match" in page.locator("#reclist").inner_text()
    # The switch still works while nothing matches.
    page.click('#recview [data-v="program"]')
    assert page.locator('#recview [data-v="program"]').get_attribute("class") == "on"
    assert "No recordings match" in page.locator("#reclist").inner_text()
    page.click('#recview [data-v="airtime"]')
    page.click("#recclear")
    assert page.locator("#recsearch").input_value() == ""
    assert len(_names(page)) == 4
    assert not page.locator("#recclear").is_visible()


def test_program_view_groups_shows_newest_first_inside(page):
    _four()
    _open(page, "?view=program")
    assert _names(page) == ["Casablanca", "Friends", "NFL Football"]
    page.click('.recgroup[data-group="Friends"]')
    inside = page.locator("#reclist .recin .recrow > .pmeta > b").all_inner_texts()
    assert inside == ["The One With the Pilot", "The One With the Cake"]


def test_air_time_view_is_newest_first_flat(page):
    _four()
    _open(page, "?view=airtime")
    assert page.locator("#reclist .recgroup").count() == 0
    assert _names(page) == ["NFL Football", "Friends", "Casablanca", "Friends"]


def test_filter_works_in_both_views(page):
    _four()
    _open(page, "?view=airtime")
    _pick(page, "Movies")
    assert _names(page) == ["Casablanca"]
    page.click('#recview [data-v="program"]')
    assert _names(page) == ["Casablanca"]
    _pick(page, "Sports")
    assert _names(page) == ["NFL Football"]


def test_unwatched_hides_watched(page):
    _four()
    _open(page, "?view=airtime")
    page.check("#recunwatched")
    assert "NFL Football" not in _names(page)
    assert len(_names(page)) == 3
    page.click('#recview [data-v="program"]')
    assert "NFL Football" not in _names(page)


def test_unwatched_all_watched_shows_empty_line(page):
    _seed([("Chiefs at Bills", "NFL Football", "sports", "episode", "5.1", "GameNet",
            NOW - 1800, True, 5)])
    _open(page)
    page.check("#recunwatched")
    assert ("Everything here has been watched. Turn off Unwatched to see it."
            in page.locator("#reclist").inner_text())
    # A search that matches nothing at all is still the plain line.
    page.fill("#recsearch", "zzzz")
    page.wait_for_function("document.querySelector('#reclist').innerText.includes('No recordings match')")
    page.uncheck("#recunwatched")
    assert "No recordings match" in page.locator("#reclist").inner_text()


def test_choices_survive_reload(page):
    _four()
    _open(page, "?view=program")
    page.click('#recview [data-v="airtime"]')
    _pick(page, "Movies")
    page.check("#recunwatched")
    _open(page)
    assert page.locator('#recview [data-v="airtime"]').get_attribute("class") == "on"
    assert page.inner_text("#rf-cat") == "Category: Movies"
    assert page.locator("#recunwatched").is_checked()
    assert _names(page) == ["Casablanca"]


def test_view_param_wins(page):
    _four()
    _open(page, "?view=program")
    page.click('#recview [data-v="airtime"]')
    _open(page, "?view=program")
    assert page.locator('#recview [data-v="program"]').get_attribute("class") == "on"
    assert page.locator("#reclist .recgroup").count() == 1
    _open(page, "?view=airtime")
    assert page.locator("#reclist .recgroup").count() == 0


def test_search_ignores_accents(page):
    _seed([("Cafe Society", "Café Society", "movies", "movie", "9.2", "Télé Un", NOW - 100, False, 5),
           ("Other", "Other", "shows", "episode", "1.1", "X", NOW - 200, False, 5)])
    _open(page, "?view=airtime")
    _search(page, "cafe")
    assert _names(page) == ["Café Society"]
    _search(page, "CAFÉ")
    assert _names(page) == ["Café Society"]
    _search(page, "tele")
    assert _names(page) == ["Café Society"]


# A redraw after a keystroke: 100 ms here; a shared CI runner is slower and
# noisy, so there it may take 250 ms before the test calls it slow.
DRAW_MS = 250 if os.environ.get("CI") else 100


def _many(n, show=None):
    """n recordings, one minute apart, the newest numbered highest."""
    _seed([(f"Show {i:04d}" if show is None else f"Episode {i:04d}", show or f"Show {i:04d}",
            "shows", "episode", "7.1", "Seven", NOW - (n - i) * 60, False, 5)
           for i in range(n)])


def test_show_more_adds_100(page):
    _many(250)
    _open(page, "?view=airtime")
    assert len(_names(page)) == 100
    page.click("[data-more]")
    assert len(_names(page)) == 200
    page.click("[data-more]")
    assert len(_names(page)) == 250
    assert page.locator("[data-more]").count() == 0
    # Program view pages the same way, by show.
    page.click('#recview [data-v="program"]')
    assert len(_names(page)) == 100
    page.click("[data-more]")
    assert len(_names(page)) == 200


def test_search_finds_a_row_beyond_the_first_100(page):
    _many(250)
    _open(page, "?view=airtime")
    assert "Show 0000" not in _names(page)
    _search(page, "show 0000")
    assert _names(page) == ["Show 0000"]
    _search(page, "")
    assert len(_names(page)) == 100
    # Unwatched and the filter reach past the drawn rows too.
    _seed([("Casablanca", "Casablanca", "movies", "movie", "9.2", "MoviesPlus", NOW, False, 5)])
    _open(page, "?view=airtime")
    _pick(page, "Movies")
    assert _names(page) == ["Casablanca"]
    _search(page, "show 0000")
    assert "No recordings match" in page.locator("#reclist").inner_text()


def test_odd_rows_do_not_break_the_list(page):
    big = [(f"Episode {i:03d}", "Long Runner", "shows", "episode", "7.1", "Seven",
            NOW - 100000 + i * 60, False, 5) for i in range(500)]
    _seed(big + [
        (None, None, None, None, None, None, NOW - 50, False, 5),          # nothing known
        ("No channel", "No channel", "shows", "episode", None, None, NOW - 60, False, 5),
        ("Empty", "Empty", "shows", "episode", "3.1", "Three", NOW - 70, False, 0),
        ("Still going", "Still going", "shows", "episode", "3.1", "Three", NOW - 80, False, None),
        ("Party \U0001F389 Night", "Party \U0001F389 Night", "shows", "episode", "3.1", "Three", NOW - 90, False, 5),
        ("__proto__", "__proto__", "shows", "episode", "3.1", "Three", NOW - 95, False, 5),
        ("Late", "Late", "shows", "episode", "3.1", "Three", None, False, 5),  # no air time
    ])
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    _open(page, "?view=airtime")
    assert page.locator("#reclist .recrow").count() == 100
    assert "Untitled recording" in page.locator("#reclist").inner_text()
    assert "NaN" not in page.locator("#reclist").inner_text()
    _search(page, "party \U0001F389")
    assert _names(page) == ["Party \U0001F389 Night"]
    _search(page, "__proto__")
    assert _names(page) == ["__proto__"]
    _search(page, "")
    page.click('#recview [data-v="program"]')
    page.click('.recgroup[data-group="Long Runner"]')
    assert page.locator("#reclist .recin .recrow").count() == 500
    page.fill("#recsearch", "")
    assert errors == []


def test_search_opens_matching_groups(page):
    _four()
    _open(page, "?view=program")
    assert page.locator("#reclist .recin .recrow").count() == 0
    _search(page, "the one with")
    assert page.locator("#reclist .recgroup.open").count() == 1
    assert page.locator("#reclist .recin .recrow > .pmeta > b").all_inner_texts() == \
        ["The One With the Pilot", "The One With the Cake"]
    _search(page, "cake")   # one match: shown as a plain row, as before
    assert _names(page) == ["Friends"]
    _search(page, "")
    assert page.locator("#reclist .recgroup.open").count() == 0
    assert page.locator("#reclist .recin .recrow").count() == 0


def test_a_group_folds_while_searching_and_comes_back_after(page):
    _four()
    _open(page, "?view=program")
    _search(page, "the one with")
    page.click("#reclist .recgroup.open")
    assert page.locator("#reclist .recgroup.open").count() == 0
    assert page.locator("#reclist .recin .recrow").count() == 0
    _search(page, "the one")            # a new search opens it again
    assert page.locator("#reclist .recgroup.open").count() == 1
    _search(page, "")
    assert page.locator("#reclist .recgroup.open").count() == 0


def test_search_keystroke_under_100ms_with_5000(page):
    _many(5000)
    _open(page, "?view=airtime")
    for text in ("s", "sh", "show", "show 4", "show 49"):
        page.fill("#recsearch", text)
        page.wait_for_timeout(350)
        took = page.evaluate("window.recDrawMs")
        print(f"{text!r}: {took:.1f} ms")
        assert took < DRAW_MS, f"{text!r} took {took:.1f} ms to redraw"
    assert _names(page)[0].startswith("Show 49")


def test_a_search_page_never_ends_on_an_empty_open_group(page):
    """98 matches in the first show fill the page but one row: the next show
    does not draw a header with nothing under it, it waits for Show more."""
    _seed([(f"Episode {i:03d}", show, "shows", "episode", "7.1", "Seven",
            NOW - (200 - i) * 60, False, 5)
           for show, count in (("Alpha", 98), ("Beta", 5)) for i in range(count)])
    _open(page, "?view=program")
    _search(page, "episode")
    assert page.locator('#reclist .recgroup[data-group="Alpha"]').count() == 1
    assert page.locator('#reclist .recgroup[data-group="Beta"]').count() == 0
    page.click("[data-more]")
    assert page.locator('#reclist .recgroup[data-group="Beta"]').count() == 1
    assert page.locator("#reclist .recin .recrow").count() == 103


def test_program_view_search_draws_a_page_even_for_a_huge_show(page):
    """One show with 5,000 episodes, searched: only 100 rows are drawn, the
    redraw is quick, and Show more still reaches the rest."""
    _many(5000, show="Long Runner")
    _open(page, "?view=program")
    page.fill("#recsearch", "episode")
    page.wait_for_timeout(350)
    took = page.evaluate("window.recDrawMs")
    print(f"huge show search: {took:.1f} ms")
    assert took < DRAW_MS
    assert page.locator("#reclist .recin .recrow").count() == 99
    page.click("[data-more]")
    assert page.locator("#reclist .recin .recrow").count() == 199
    _search(page, "")
    assert page.locator("#reclist .recin .recrow").count() == 0
