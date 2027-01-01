"""Guide sources and channel numbers in Settings, clicked through."""
import time

from app import db
from tests import fake_xmltv as fx


def test_add_an_xmltv_source_and_see_its_last_result(page, no_plex, tmp_path):
    now = int(time.time())
    path = fx.write(str(tmp_path / "g.xml"), fx.channel("a.us", "Alpha")
                    + fx.programme("a.us", now + 3600, now + 7200, "Show"))
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab[data-tab="sources"]')
    page.fill("#gsrcname", "Cable")
    page.fill("#gsrcloc", path)
    page.click("#gsrcadd")
    row = page.locator('#gsrclist .tbox:has-text("Cable")')
    row.wait_for()
    assert "Last result: not run yet" in row.inner_text()
    row.locator('button[data-act="gsrc-refresh"]').click()
    page.wait_for_selector('#gsrclist .gsres:has-text("Last result: fine")')
    assert path not in page.content()
    assert page.csp_violations == []


def test_edit_a_channel_number_and_pick_a_guide_link(page):
    with db.tx() as c:
        sid = c.execute("INSERT INTO guide_sources (kind, name) VALUES ('xmltv', 'Cable')"
                        ).lastrowid
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?,?,?)",
                  (sid, "a.us", "Alpha Guide"))
        c.execute("INSERT OR REPLACE INTO channels (vcn, title, call_sign) "
                  "VALUES ('901.1', '901.1 ZZTEST', 'ZZTEST')")
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="guide"]')
    page.click('#settabs .tab[data-tab="numbers"]')
    # Wait for the debounced filter redraw before editing the row.
    with page.expect_response(lambda r: "/api/channels" in r.url and "ZZTEST" in r.url):
        page.fill("#cnq", "ZZTEST")
    row = page.locator('.cnrow[data-vcn="901.1"]')
    row.wait_for()
    row.locator(".cnnum").fill("44")
    row.locator(".cnnum").press("Tab")
    row.locator(".chsay:has-text('Saved')").wait_for()
    assert row.locator(".cnnum").input_value() == "44"
    assert db.one("SELECT user_number FROM channels WHERE vcn = '901.1'")[0] == "44"
    row.locator(".cnpick").click()
    row.locator(".cnsel").select_option(label="Alpha Guide (Cable)")
    page.wait_for_selector('.cnrow[data-vcn="901.1"] .cnlink:has-text("Alpha Guide")')
    row.locator(".chsay:has-text('Saved')").wait_for()
    link = db.one("SELECT guide_link_by FROM channels WHERE vcn = '901.1'")[0]
    assert link == "user"
    assert page.csp_violations == []


def test_a_hand_set_link_to_a_dropped_row_still_shows_in_the_picker(page):
    with db.tx() as c:
        sid = c.execute("INSERT INTO guide_sources (kind, name) VALUES ('xmltv', 'Cable')"
                        ).lastrowid
        gone = c.execute("INSERT INTO guide_channels (source_id, ext_id, name, stale) "
                         "VALUES (?,?,?,1)", (sid, "gone.us", "Gone Guide")).lastrowid
        c.execute("INSERT INTO guide_channels (source_id, ext_id, name) VALUES (?,?,?)",
                  (sid, "b.us", "Beta Guide"))
        c.execute("INSERT OR REPLACE INTO channels (vcn, title, call_sign, guide_channel_id, "
                  "guide_link_by) VALUES ('902.1', '902.1 ZZSTALE', 'ZZSTALE', ?, 'user')",
                  (gone,))
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="guide"]')
    page.click('#settabs .tab[data-tab="numbers"]')
    with page.expect_response(lambda r: "/api/channels" in r.url and "ZZSTALE" in r.url):
        page.fill("#cnq", "ZZSTALE")
    row = page.locator('.cnrow[data-vcn="902.1"]')
    row.wait_for()
    assert row.locator(".cnlink").inner_text() == "Gone Guide (no longer in the guide)"
    row.locator(".cnpick").click()
    sel = row.locator(".cnsel")
    sel.wait_for()
    picked = sel.locator("option:checked")
    assert picked.inner_text() == "Gone Guide (no longer in the guide)"
    assert picked.get_attribute("value") == str(gone)
    # Opening the picker did not change the link.
    assert db.one("SELECT guide_channel_id FROM channels WHERE vcn = '902.1'")[0] == gone
    sel.select_option(label="Beta Guide (Cable)")
    page.wait_for_selector('.cnrow[data-vcn="902.1"] .cnlink:has-text("Beta Guide (Cable)")')
    assert db.one("SELECT guide_link_by FROM channels WHERE vcn = '902.1'")[0] == "user"
    assert page.csp_violations == []


def test_one_press_adds_the_hdhomerun_guide(page, no_plex, monkeypatch):
    from app.guides import hdhr
    monkeypatch.setattr(hdhr, "device_auth", lambda: "KEY")
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab[data-tab="sources"]')
    assert "2 days" in page.locator("#hdhrchoice").inner_text()
    page.click("#hdhradd")
    row = page.locator('#gsrclist .tbox:has-text("HDHomeRun guide")')
    row.wait_for()
    assert "Once a day, at a random time" in row.inner_text()
    page.click("#hdhradd")
    page.wait_for_selector('#hdhrverdict.bad:has-text("already set up")')
    assert page.csp_violations == []


def test_no_hdhomerun_is_said_where_the_button_is(page, no_plex, monkeypatch):
    from app.guides import hdhr
    monkeypatch.setattr(hdhr, "device_auth", lambda: "")
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="sources"]')
    page.click('#settabs .tab[data-tab="sources"]')
    page.click("#hdhradd")
    page.wait_for_selector('#hdhrverdict.bad:has-text("No HDHomeRun answered")')
