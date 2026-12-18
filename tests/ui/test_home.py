"""The Home page: rows stop at ten and end with a See all card."""
from tests.test_tv_api import _fill_recordings


def test_see_all_opens_recordings_in_air_time(page, tuner):
    _fill_recordings(25)
    page.goto("/home")
    page.wait_for_selector("#tvrecent .tvall", timeout=15000)
    assert page.locator("#tvrecent .tvcard:not(.tvall)").count() == 10
    page.click("#tvrecent .tvall")
    page.wait_for_selector("#recsearch")
    assert page.locator('#recview [data-v="airtime"]').get_attribute("class") == "on"


def test_see_all_resets_remembered_choices_like_the_apps(page, tuner):
    from app import db
    _fill_recordings(25)
    with db.tx() as c:
        c.execute("UPDATE recordings SET genres = '[\"Sports\"]'")
    page.goto("/home")
    page.evaluate("""() => {
        localStorage.setItem('ce-rec-view', 'program');
        localStorage.setItem('ce-rec-filter', JSON.stringify({source: 'all', category: 'Sports', kind: 'genre', favorites: true}));
        localStorage.setItem('ce-rec-unwatched', '1');
    }""")
    page.reload()
    page.wait_for_selector("#tvrecent .tvall", timeout=15000)
    page.click("#tvrecent .tvall")
    page.wait_for_selector("#recsearch")
    page.wait_for_selector("#reclist .recrow, #reclist [data-rec]", timeout=15000)
    assert page.locator('#recview [data-v="airtime"]').get_attribute("class") == "on"
    assert page.inner_text("#rf-cat") == "Category: All"
    assert page.get_attribute("#rf-fav", "aria-pressed") == "false"
    assert not page.locator("#recunwatched").is_checked()
    assert page.input_value("#recsearch") == ""
    assert page.locator("#reclist [data-rec]").count() == 25
    saved = page.evaluate("[localStorage.getItem('ce-rec-view'), localStorage.getItem('ce-rec-filter'), "
                          "localStorage.getItem('ce-rec-unwatched')]")
    assert saved[0] == "airtime" and saved[2] == "0"
    assert '"category":"all"' in saved[1] and '"favorites":false' in saved[1]
    # A reload keeps what was saved and does not reset again on its own.
    page.click("#rf-btn")
    page.click("#rf-cat")
    page.click('#rf-catlist .g-catopt[data-cat="Sports"]')
    page.reload()
    page.wait_for_selector("#recsearch")
    assert page.inner_text("#rf-cat") == "Category: Sports"


def test_recording_now_has_see_all_past_10(page, tuner):
    from app import db
    _fill_recordings(12)
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'recording'")
    page.goto("/home")
    page.wait_for_selector("#tvlive .tvall", timeout=15000)
    assert page.locator("#tvlive .tvcard:not(.tvall)").count() == 10
    assert page.get_attribute("#tvlive .tvall", "href") == "/recordings?view=airtime&reset=1"


def test_recording_now_see_all_also_resets(page, tuner):
    from app import db
    _fill_recordings(12)
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'recording'")
    page.goto("/home")
    page.evaluate("""() => {
        localStorage.setItem('ce-rec-view', 'program');
        localStorage.setItem('ce-rec-filter', JSON.stringify({source: 'all', category: 'Sports', kind: 'genre', favorites: true}));
        localStorage.setItem('ce-rec-unwatched', '1');
    }""")
    page.reload()
    page.wait_for_selector("#tvlive .tvall", timeout=15000)
    page.click("#tvlive .tvall")
    page.wait_for_selector("#recsearch")
    page.wait_for_selector("#reclist [data-rec]", timeout=15000)
    assert page.locator('#recview [data-v="airtime"]').get_attribute("class") == "on"
    assert page.inner_text("#rf-cat") == "Category: All"
    assert page.get_attribute("#rf-fav", "aria-pressed") == "false"
    assert not page.locator("#recunwatched").is_checked()
    saved = page.evaluate("[localStorage.getItem('ce-rec-view'), localStorage.getItem('ce-rec-filter')]")
    assert saved[0] == "airtime" and '"category":"all"' in saved[1]
