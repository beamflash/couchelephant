"""The Home page: rows stop at ten and end with a See all card."""
from tests.test_tv_api import _fill_recordings


def test_see_all_opens_recordings_in_air_time(page, tuner):
    _fill_recordings(25)
    page.goto("/home")
    page.wait_for_selector("#tvrecent .tvall", timeout=15000)
    assert page.locator("#tvrecent .tvcard:not(.tvall)").count() == 10
    page.click("#tvrecent .tvall")
    page.wait_for_selector("#recsearch")
    assert "view=airtime" in page.url
    assert page.locator('#recview [data-v="airtime"]').get_attribute("class") == "on"


def test_recording_now_has_see_all_past_10(page, tuner):
    from app import db
    _fill_recordings(12)
    with db.tx() as c:
        c.execute("UPDATE recordings SET state = 'recording'")
    page.goto("/home")
    page.wait_for_selector("#tvlive .tvall", timeout=15000)
    assert page.locator("#tvlive .tvcard:not(.tvall)").count() == 10
    assert page.get_attribute("#tvlive .tvall", "href") == "/recordings?view=airtime"
