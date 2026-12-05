"""Settings, Recording: every tuner box, and what each tuner is doing."""
import os

import pytest

from app import db, tuner, tunerbox
from tests import fake_tuner


@pytest.fixture
def boxes(page, two_boxes, monkeypatch):
    a, b = two_boxes
    a.live = ["5.1"]
    a.plex_holds = ["9.1"]
    tuner.hold(7, tunerbox.rows()[0]["id"], "5.1")
    monkeypatch.setattr(tuner, "describe_hold", lambda job: "Recording: Chiefs at Bills")
    db.set_setting("tuner_broadcast_ok", "0")
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="recording"]')
    page.click('#settabs .tab:has-text("CouchElephant DVR")')
    page.wait_for_selector("#tunerlist .tbox")
    yield page
    tuner.release(7)


def test_settings_lists_both_boxes_and_each_tuner(boxes):
    page = boxes
    assert page.locator("#tunerlist .tbox").count() == 2
    text = page.locator("#tunerlist").inner_text()
    assert "Recording: Chiefs at Bills" in text
    assert "In use by another app" in text
    assert page.locator("#tunerbridge").is_visible()
    assert "Add them by address." in page.locator("#tunerbridge").inner_text()
    # Set by hand to look at the page.
    if os.environ.get("TUNER_SHOT"):
        page.locator("#tuneradd").scroll_into_view_if_needed()
        page.screenshot(path=os.environ["TUNER_SHOT"])


def test_add_by_address_then_turn_off_then_remove(boxes):
    page = boxes
    url, stop, _ = fake_tuner.start_box(device_id="FAKE000C", total=2)
    try:
        page.fill("#tuneraddr", url)
        page.click("#tuneradd")
        page.wait_for_function("document.querySelectorAll('#tunerlist .tbox').length === 3")
        third = page.locator("#tunerlist .tbox").nth(2)
        third.locator('button[data-act="toggle"]').click()
        page.wait_for_selector("#tunerlist .tbox.off")
        assert page.locator("#tunerlist .tbox.off button[data-act=toggle]").inner_text() == "Turn on"
        page.locator("#tunerlist .tbox.off button[data-act=remove]").click()
        page.wait_for_function("document.querySelectorAll('#tunerlist .tbox').length === 2")
    finally:
        stop()


def test_add_by_address_is_off_while_its_request_is_out(boxes):
    page = boxes
    posts = []

    def slow(route):
        if route.request.method == "POST":
            posts.append(1)
            page.wait_for_timeout(800)
        route.continue_()
    page.route("**/api/tv/tuners", slow)
    page.fill("#tuneraddr", "192.0.2.40")
    page.click("#tuneradd")
    assert page.locator("#tuneradd").is_disabled()
    page.locator("#tuneradd").dispatch_event("click")
    page.wait_for_function("!document.querySelector('#tuneradd').disabled")
    assert len(posts) == 1


def test_the_feeds_line_shows_under_the_tuners(page, two_boxes):
    def open_tuners():
        page.goto("/settings")
        page.wait_for_selector("#setnav .nav-item")
        page.click('.nav-item[data-sec="recording"]')
        page.click('#settabs .tab:has-text("CouchElephant DVR")')
        page.wait_for_selector("#tunerlist .tbox")
    db.set_setting("live_copies_max", "4")
    open_tuners()
    page.wait_for_selector("#tunerfeeds:not([hidden])")
    assert page.locator("#tunerfeeds").inner_text() == \
        "This server can feed 4 live channels at once."
    assert page.locator("#reccopies").input_value() == "4"
    db.set_setting("live_copies_max", "0")
    open_tuners()
    assert not page.locator("#tunerfeeds").is_visible()


def test_tuner_live_buffer_select_persists(boxes):
    page = boxes
    url, stop, _ = fake_tuner.start_box(device_id="FAKE000D", total=2)
    try:
        page.fill("#tuneraddr", url)
        page.select_option("#tunerbuf", "10")
        page.click("#tuneradd")
        page.wait_for_function("document.querySelectorAll('#tunerlist .tbox').length === 3")
        third = page.locator("#tunerlist .tbox").nth(2)
        assert third.locator("select.tbuf").input_value() == "10"
        # Wait for the save itself: the select shows 15 before the request lands.
        with page.expect_response(lambda r: "/api/tv/tuners/" in r.url and r.request.method == "POST"):
            third.locator("select.tbuf").select_option("15")
        row = db.one("SELECT live_buffer_seconds FROM tuner_boxes WHERE address = ?", (url,))
        assert row["live_buffer_seconds"] == 15
    finally:
        stop()
