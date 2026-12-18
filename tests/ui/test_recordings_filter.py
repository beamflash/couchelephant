"""Recordings use the Guide's filter control: Filters, Source, Category, Favorites."""
import json

from tests.ui.test_recordings import NOW, _names, _open, _pick

# (title, vcn, genres, section, ptype)
ROWS = [
    ("Cake", "4.1", ["Comedy"], "shows", "episode"),
    ("Casablanca", "9.2", None, "movies", "movie"),
    ("Chiefs", "5.1", None, "sports", "episode"),
    ("Goal Show", "m1", ["Sports"], "shows", "episode"),
    ("Daily News", "m2", ["News"], "shows", "episode"),
    ("Loose", "m3", [], "shows", "episode"),
]


def _seed_filter_rows():
    from app import db
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (7, 'IPTV One', 'x', 1)")
        for vcn, kind, pid, grp, fav in (("4.1", "antenna", None, None, 1), ("9.2", "antenna", None, None, 0),
                                         ("5.1", "antenna", None, None, 0), ("m1", "m3u", 7, "US | Sports", 0),
                                         ("m2", "m3u", 7, "US | News", 1), ("m3", "m3u", 7, None, 0)):
            c.execute("INSERT OR REPLACE INTO channels (vcn, title, source_kind, playlist_id, group_title, "
                      "is_favorite) VALUES (?, ?, ?, ?, ?, ?)", (vcn, vcn, kind, pid, grp, fav))
        for i, (title, vcn, genres, section, ptype) in enumerate(ROWS):
            c.execute(
                "INSERT INTO recordings (uid, kind, state, title, show_title, section, ptype, channel_vcn, "
                "channel_title, genres, begins_at, ends_at, bytes) "
                "VALUES (?, 'recording', 'finished', ?, ?, ?, ?, ?, ?, ?, ?, ?, 5)",
                (f"rf-{i}", title, title, section, ptype, vcn, vcn,
                 json.dumps(genres) if genres is not None else None, NOW - i * 3600, NOW - i * 3600 + 1800))


def _open_menu(page):
    if not page.is_visible("#rf-cat"):
        page.click("#rf-btn")
    page.click("#rf-cat")


def test_the_old_kind_row_is_gone_and_the_guide_parts_are_there(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    assert page.locator("#recfilter").count() == 0
    assert page.inner_text("#rf-btn").strip() == "Filters"
    assert page.is_visible("#rf-fav")
    assert page.is_visible("#recunwatched") and page.is_visible("#recview")


def test_pick_a_genre_keeps_what_has_it_and_the_count_shows(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _pick(page, "Sports")
    # Chiefs by its section, Goal Show by its genre.
    assert sorted(_names(page)) == ["Chiefs", "Goal Show"]
    assert page.inner_text("#rf-btn").strip() == "Filters (1)"
    assert page.inner_text("#rf-cat") == "Category: Sports"


def test_only_genres_that_a_recording_has_are_offered(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _open_menu(page)
    offered = page.locator("#rf-catlist .g-catopt").evaluate_all("els => els.map(e => e.dataset.cat)")
    assert offered == ["all", "Sports", "News", "Movies", "Comedy", "US | News", "US | Sports", "__ungrouped__"]


def test_pick_a_group(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _pick(page, "US | News")
    assert _names(page) == ["Daily News"]
    _pick(page, "__ungrouped__")
    assert _names(page) == ["Loose"]


def test_source_narrows_and_resets_the_category(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _pick(page, "Sports")
    page.select_option("#rf-source", "antenna")
    assert page.inner_text("#rf-cat") == "Category: All"
    assert sorted(_names(page)) == ["Cake", "Casablanca", "Chiefs"]
    page.select_option("#rf-source", "m3u:7")
    assert sorted(_names(page)) == ["Daily News", "Goal Show", "Loose"]
    assert page.inner_text("#rf-btn").strip() == "Filters (1)"


def test_source_is_hidden_when_there_is_only_one(page):
    from app import db
    _seed_filter_rows()
    with db.tx() as c:
        c.execute("DELETE FROM recordings WHERE channel_vcn LIKE 'm%'")
    _open(page, "?view=airtime")
    page.click("#rf-btn")
    assert not page.is_visible("#rf-source")


def test_favorites_toggle(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    page.click("#rf-fav")
    assert sorted(_names(page)) == ["Cake", "Daily News"]
    assert page.get_attribute("#rf-fav", "aria-pressed") == "true"
    # Favorites alone does not count in the Filters number, like the Guide.
    assert page.inner_text("#rf-btn").strip() == "Filters"
    page.click("#rf-fav")
    assert len(_names(page)) == 6


def test_empty_list_says_why_and_clear_filters_brings_it_back(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _pick(page, "Movies")
    page.click("#rf-fav")
    assert "No recordings match Movies / Favorites." in page.inner_text("#reclist")
    page.click("#reclist [data-clearfilters]")
    assert len(_names(page)) == 6
    assert page.inner_text("#rf-cat") == "Category: All"
    assert page.get_attribute("#rf-fav", "aria-pressed") == "false"


def test_clear_in_the_menu(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _pick(page, "News")
    page.select_option("#rf-source", "m3u:7")
    page.click("#rf-clear")
    assert len(_names(page)) == 6
    assert page.inner_text("#rf-btn").strip() == "Filters"


def test_the_filter_is_remembered(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _pick(page, "US | News")
    page.click("#rf-fav")
    _open(page, "?view=airtime")
    assert page.inner_text("#rf-cat") == "Category: US | News"
    assert page.get_attribute("#rf-fav", "aria-pressed") == "true"
    assert _names(page) == ["Daily News"]


def _old(page, value):
    page.goto("/home")
    page.evaluate("v => { localStorage.removeItem('ce-rec-filter'); localStorage.setItem('ce-rec-cat', v); }", value)


def test_old_saved_choice_carries_over(page):
    _seed_filter_rows()
    for old, shown in (("sports", "Sports"), ("movies", "Movies")):
        _old(page, old)
        _open(page, "?view=airtime")
        assert page.inner_text("#rf-cat") == f"Category: {shown}"
    for old in ("tv", "all"):
        _old(page, old)
        _open(page, "?view=airtime")
        assert page.inner_text("#rf-cat") == "Category: All"
        assert len(_names(page)) == 6


def test_see_all_reset_clears_the_filter(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    _pick(page, "Sports")
    page.click("#rf-fav")
    _open(page, "?view=airtime&reset=1")
    assert page.inner_text("#rf-cat") == "Category: All"
    assert page.get_attribute("#rf-fav", "aria-pressed") == "false"
    assert len(_names(page)) == 6
    _open(page, "?view=airtime")
    assert page.inner_text("#rf-cat") == "Category: All"


def test_clear_in_the_menu_keeps_favorites_like_the_guide(page):
    _seed_filter_rows()
    _open(page, "?view=airtime")
    page.click("#rf-fav")
    _pick(page, "Comedy")
    page.click("#rf-clear")
    assert page.get_attribute("#rf-fav", "aria-pressed") == "true"
    assert sorted(_names(page)) == ["Cake", "Daily News"]


def test_a_saved_source_that_is_gone_goes_back_to_all(page):
    _seed_filter_rows()
    page.goto("/home")
    page.evaluate("() => localStorage.setItem('ce-rec-filter', JSON.stringify("
                  "{source: 'm3u:99', category: 'US | News', kind: 'group', favorites: false}))")
    _open(page, "?view=airtime")
    assert len(_names(page)) == 6
    assert page.inner_text("#rf-btn").strip() == "Filters"
    assert "m3u:99" not in page.inner_text("#reclist")
