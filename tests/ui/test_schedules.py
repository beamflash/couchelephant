"""The Schedules tab holds what is set to record. Recordings holds what is recorded."""
import time

from app import recorder
from tests.test_recorder import _airing


def test_schedules_has_the_set_to_record_sub_tabs(page):
    page.goto("/schedules")
    page.wait_for_selector(".subtab")
    labels = [page.locator(".subtab").nth(i).inner_text().strip().split("(")[0].strip()
              for i in range(page.locator(".subtab").count())]
    assert labels == ["Scheduled", "Sports pass", "Season pass"]
    assert page.locator('.subtab[data-sub="schedule"]').get_attribute("class").split().count("on") == 1
    assert page.locator('[data-pane="schedule"]').is_visible()
    assert page.locator("#addrule").is_visible()


def test_old_links_land_on_schedules(page):
    page.goto("/passes")
    page.wait_for_url("**/schedules")
    page.goto("/recordings?sub=season")
    page.wait_for_url("**/schedules?sub=season")
    page.wait_for_selector('.subtab[data-sub="season"].on')
    assert page.locator('[data-pane="passes"]').is_visible()
    assert not page.locator('[data-pane="schedule"]').is_visible()


def test_recordings_has_no_set_to_record(page):
    page.goto("/recordings")
    page.wait_for_selector("#reclist")
    assert page.locator(".subtab").count() == 0
    assert page.locator("#addrule").count() == 0
    assert page.locator("#plancard").count() == 0
    assert page.locator('[data-pane="recorded"]').is_visible()


def test_rec_link_still_opens_a_recording(page):
    now = int(time.time())
    rec_id = recorder.book(_airing("ui-sched-rec", "g-ui-sched-rec", "5.1", now - 7200))
    recorder._set(rec_id, state="finished", ended_at=now - 3600)
    page.goto(f"/recordings?rec={rec_id}")
    page.wait_for_selector(f'[data-rec="{rec_id}"].hit', timeout=15000)
