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
