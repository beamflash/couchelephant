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
    _fill_recordings(25)
    page.goto("/home")
    page.evaluate("""() => {
        localStorage.setItem('ce-rec-view', 'program');
        localStorage.setItem('ce-rec-cat', 'sports');
        localStorage.setItem('ce-rec-unwatched', '1');
    }""")
    page.reload()
    page.wait_for_selector("#tvrecent .tvall", timeout=15000)
    page.click("#tvrecent .tvall")
    page.wait_for_selector("#recsearch")
    page.wait_for_selector("#reclist .recrow, #reclist [data-rec]", timeout=15000)
    assert page.locator('#recview [data-v="airtime"]').get_attribute("class") == "on"
    assert page.locator('#recfilter [data-cat="all"]').get_attribute("class") == "on"
    assert not page.locator("#recunwatched").is_checked()
    assert page.input_value("#recsearch") == ""
    assert page.locator("#reclist [data-rec]").count() == 25
    assert page.evaluate("[localStorage.getItem('ce-rec-view'), localStorage.getItem('ce-rec-cat'), "
                         "localStorage.getItem('ce-rec-unwatched')]") == ["airtime", "all", "0"]
    # A reload keeps what was saved and does not reset again on its own.
    page.click('#recfilter [data-cat="tv"]')
    page.reload()
    page.wait_for_selector("#recsearch")
    assert page.locator('#recfilter [data-cat="tv"]').get_attribute("class") == "on"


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
        localStorage.setItem('ce-rec-cat', 'sports');
        localStorage.setItem('ce-rec-unwatched', '1');
    }""")
    page.reload()
    page.wait_for_selector("#tvlive .tvall", timeout=15000)
    page.click("#tvlive .tvall")
    page.wait_for_selector("#recsearch")
    page.wait_for_selector("#reclist [data-rec]", timeout=15000)
    assert page.locator('#recview [data-v="airtime"]').get_attribute("class") == "on"
    assert page.locator('#recfilter [data-cat="all"]').get_attribute("class") == "on"
    assert not page.locator("#recunwatched").is_checked()
    assert page.evaluate("[localStorage.getItem('ce-rec-view'), localStorage.getItem('ce-rec-cat'), "
                         "localStorage.getItem('ce-rec-unwatched')]") == ["airtime", "all", "0"]
