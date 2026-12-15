"""The settings window: sections, sub-tabs, search, and the things it does."""
import pytest


def _settled(page, timeout=20000):
    """Wait for the verdict to stop saying "Checking..."."""
    page.wait_for_function(
        "() => { var v = document.getElementById('plexverdict');"
        "  return v && !v.hidden && !v.className.includes('busy'); }",
        timeout=timeout)


@pytest.fixture
def settings(page):
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    return page


def test_the_gear_opens_settings_over_the_page_it_was_pressed_on(page):
    """It opens in place rather than navigating, so the guide is still behind
    it and closing puts you back where you were."""
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    page.click("#gearbtn")
    page.wait_for_selector("#setwin", timeout=15000)
    assert page.locator("#setwin").is_visible()
    assert page.url.endswith("/guide")
    page.click("#setclose")
    assert not page.locator("#setwin").is_visible()
    assert page.locator(".gprog").count() > 0


def test_there_is_no_settings_tab_left_in_the_tab_bar(page):
    page.goto("/guide")
    labels = page.eval_on_selector_all(".pt-tab", "els => els.map(e => e.textContent.trim())")
    assert "Settings" not in labels


def test_the_sections_run_down_the_left(settings):
    names = settings.eval_on_selector_all(
        "#setnav .nav-item:not([hidden])", "els => els.map(e => e.textContent.trim())")
    # The spec's ten sections, minus "This device" (Apple only) and "Multiview"
    # (no web setting belongs there).
    assert names == ["Live TV", "Guide", "Channel sources", "Recording", "Alerts",
                     "Devices and remote access", "Backup", "Help and about"]


def test_the_pause_limit_sits_in_live_tv_under_its_plain_label(settings):
    settings.click('.nav-item[data-sec="live"]')
    sec = settings.locator('section[data-sec="live"]')
    assert sec.is_visible()
    label = sec.locator('label[for="recpause"]')
    assert label.text_content().strip() == "How long live TV can stay paused"
    assert settings.locator('section[data-sec="recording"] #recpause').count() == 0
    assert "tuner is free" in sec.inner_text()


def test_each_section_has_its_own_sub_tabs(settings):
    settings.click('.nav-item[data-sec="sources"]')
    tabs = settings.eval_on_selector_all(
        "#settabs .tab", "els => els.map(e => e.textContent.trim())")
    assert tabs == ["Tuners", "Playlists and guides", "Plex server",
                    "Keys for extra program details"]

    settings.click('.nav-item[data-sec="accounts"]')
    tabs = settings.eval_on_selector_all(
        "#settabs .tab", "els => els.map(e => e.textContent.trim())")
    assert tabs == ["Devices", "Remote access", "People"]


def test_switching_sub_tab_switches_the_pane(settings):
    settings.click('.nav-item[data-sec="sources"]')
    settings.click('#settabs .tab[data-tab="server"]')
    assert settings.locator('section[data-tab="server"]').is_visible()
    settings.click('#settabs .tab[data-tab="sources"]')
    assert settings.locator('section[data-tab="sources"]').is_visible()
    assert not settings.locator('section[data-tab="server"]').is_visible()


def test_the_search_reaches_across_every_section(settings):
    settings.fill("#setq", "team domain")
    visible = settings.eval_on_selector_all(
        "#setnav .nav-item:not([hidden])", "els => els.map(e => e.dataset.sec)")
    assert visible == ["accounts"]
    # A word that lives in two sections lights both.
    settings.fill("#setq", "cloudflare")
    visible = settings.eval_on_selector_all(
        "#setnav .nav-item:not([hidden])", "els => els.map(e => e.dataset.sec)")
    assert visible == ["accounts", "data"]

    settings.fill("#setq", "zzzznothing")
    assert settings.locator("#setnone").is_visible()


def test_a_good_connection_gets_a_green_tick(settings):
    settings.click('.nav-item[data-sec="sources"]')
    settings.click('#settabs .tab[data-tab="server"]')
    settings.click("text=Test connection")
    _settled(settings)
    v = settings.locator("#plexverdict")
    assert "fakeplex" in v.inner_text()
    assert "ok" in (settings.get_attribute("#plexverdict", "class") or "")
    assert "bad" not in (settings.get_attribute("#plexverdict", "class") or "")
    tick = settings.eval_on_selector(
        "#plexverdict .vmark",
        "e => getComputedStyle(e, '::before').content")
    assert "\u2713" in tick, "a green tick, not just a green box"


def test_a_bad_connection_gets_a_red_cross_and_says_why(settings):
    from app import db
    db.set_setting("plex_url", "http://127.0.0.1:1")
    settings.reload()
    settings.click('.nav-item[data-sec="sources"]')
    settings.click('#settabs .tab[data-tab="server"]')
    settings.click("text=Test connection")
    _settled(settings, timeout=30000)
    v = settings.locator("#plexverdict")
    assert "bad" in (settings.get_attribute("#plexverdict", "class") or "")
    assert "Could not reach" in v.inner_text()


def test_the_verdict_box_is_not_drawn_before_there_is_a_verdict(settings):
    """It used to render as an empty bordered strip under the button."""
    settings.click('.nav-item[data-sec="sources"]')
    settings.click('#settabs .tab[data-tab="server"]')
    assert not settings.locator("#plexverdict").is_visible()


def test_the_channel_list_offers_an_override_and_a_reset(settings):
    settings.click('.nav-item[data-sec="guide"]')
    settings.click('#settabs .tab[data-tab="art"]')
    settings.wait_for_selector("#chlist .chrow", timeout=15000)
    row = settings.locator("#chlist .chrow").first
    assert row.locator('input[type="file"]').count() == 1
    assert row.locator(".chreset").count() == 1


def test_the_channel_list_is_searchable(settings):
    settings.click('.nav-item[data-sec="guide"]')
    settings.click('#settabs .tab[data-tab="art"]')
    settings.wait_for_selector("#chlist .chrow", timeout=15000)
    before = settings.locator("#chlist .chrow").count()
    settings.fill("#chq", "41.1")
    settings.wait_for_function(
        "n => document.querySelectorAll('#chlist .chrow:not([hidden])').length < n",
        arg=before, timeout=15000)


def test_the_about_tab_carries_the_version_and_plain_words(settings):
    # Read the version rather than spelling it out. A release bumps it, and a
    # test that hardcodes it fails the release build it is meant to protect.
    from app.routes._shared import VERSION
    settings.click('.nav-item[data-sec="about"]')
    text = settings.locator('section[data-sec="about"]').inner_text()
    assert VERSION in text
    assert "records every one that comes up" in text
    import re
    for jargon in ("API", "subscription", "one-shot", "guid", "premiere",
                   "endpoint"):
        assert not re.search(rf"\b{jargon}\b", text, re.I), \
            f"{jargon} is jargon; say what it does instead"


def test_the_version_is_on_the_logo_tooltip_too(page):
    from app.routes._shared import VERSION
    page.goto("/guide")
    tip = page.get_attribute(".brand .mark", "title") or ""
    assert VERSION in tip


def test_the_close_button_leaves_settings(settings):
    settings.click("#setclose")
    settings.wait_for_url(lambda url: not url.endswith("/settings"))


def test_the_dvr_section_has_a_pause_switch_that_holds_and_resumes_recordings(settings):
    from app import db
    db.set_setting("recorder_paused", "0")
    settings.goto("/settings")
    settings.click('.nav-item[data-sec="recording"]')
    settings.click('#settabs .tab:has-text("Who records")')
    btn = settings.locator("#recpausebtn")
    assert btn.inner_text() == "Pause recordings"
    assert not settings.locator("#recpausesay").is_visible()
    btn.click()
    settings.wait_for_selector("#recpausebtn:has-text('Resume recordings')")
    assert settings.locator("#recpausesay").inner_text() == \
        "Recordings are paused. Nothing new records until you resume."
    assert db.get_setting("recorder_paused") == "1"
    # It is the same switch the tray uses: it survives a reload.
    settings.goto("/settings")
    settings.click('.nav-item[data-sec="recording"]')
    settings.click('#settabs .tab:has-text("Who records")')
    settings.wait_for_selector("#recpausebtn:has-text('Resume recordings')")
    settings.click("#recpausebtn")
    settings.wait_for_selector("#recpausebtn:has-text('Pause recordings')")
    assert db.get_setting("recorder_paused") == "0"


def test_who_records_shows_two_clear_options_with_plex(settings):
    from app import db
    db.set_setting("recorder_default", "auto")
    settings.goto("/settings")
    settings.click('.nav-item[data-sec="recording"]')
    settings.click('#settabs .tab:has-text("Who records")')
    sec = settings.locator('section[data-tab="recorder"]')
    assert sec.locator("h2").inner_text().strip() == "Who records"
    assert sec.locator('label[for="recdef"]').text_content().strip() == "Record new shows with"
    opts = sec.locator("#recdef option").all_inner_texts()
    assert opts == ["CouchElephant", "Plex"]
    assert sec.locator("#recdef").input_value() == "couchelephant"
    assert "CouchElephant can play a show from the start while it records. Plex cannot." in sec.inner_text()
    sec.locator("#recdef").select_option("plex")
    with settings.expect_response(lambda r: r.url.endswith("/settings/recorder")
                                  and r.request.method == "POST"):
        sec.locator('#recform button.primary:has-text("Save")').click()
    assert db.get_setting("recorder_default") == "plex"
    sec.locator("#recdef").select_option("couchelephant")
    with settings.expect_response(lambda r: r.url.endswith("/settings/recorder")
                                  and r.request.method == "POST"):
        sec.locator('#recform button.primary:has-text("Save")').click()
    assert db.get_setting("recorder_default") == "couchelephant"


def test_who_records_has_no_picker_without_plex(page, tuner):
    from app import db, guides
    from tests.test_no_plex_start import _guide_source
    guides.forget_plex()
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources WHERE kind = 'plex'")
    _guide_source()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="recording"]')
    sec = page.locator('section[data-tab="recorder"]')
    assert sec.locator("h2").inner_text().strip() == "Who records"
    assert sec.locator("#recdef").count() == 0
    assert "CouchElephant makes every recording." in sec.inner_text()
    assert "Record new shows with" not in sec.inner_text()


def test_who_records_shows_why_when_recorder_cannot_run(settings, monkeypatch):
    from app import recorder
    monkeypatch.setattr(recorder, "REC_DIR", "/nonexistent-ce-test")
    settings.goto("/settings")
    settings.click('.nav-item[data-sec="recording"]')
    settings.click('#settabs .tab:has-text("Who records")')
    settings.wait_for_selector("#recverdict.bad:not([hidden])")
    text = settings.locator("#recverdict").inner_text()
    assert "There is no /nonexistent-ce-test folder." in text
    assert ("Mount one on the container" in text or "Create it" in text)


def _add_webhook(page, name, url):
    page.click('.nav-item[data-sec="notify"]')
    form = page.locator('.setblock:has(h3:has-text("Add a destination")) form')
    form.locator('select[name="kind"]').select_option(label="Webhook (JSON)")
    form.locator('input[name="name"]').fill(name)
    form.locator('input[name="webhook"]').fill(url)
    form.locator('input[name="events"][value="epg_stale"]').check()
    # The alerts section redraws itself from the answer; reload anyway to see
    # what the server kept.
    with page.expect_response(lambda r: "/settings/notify/save" in r.url):
        form.locator("button.primary").click()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('.nav-item[data-sec="notify"]')


def test_a_webhook_destination_can_be_added_and_is_listed(settings):
    _add_webhook(settings, "Home script", "http://192.168.1.50:8791/notify")
    settings.wait_for_selector('table.stack td:has-text("Home script")')
    row = settings.locator('table.stack td:has-text("Home script")').first.locator("xpath=..")
    assert "Webhook (JSON)" in row.inner_text()


def test_a_webhook_with_a_bad_address_is_not_saved(settings):
    _add_webhook(settings, "Broken", "not a url")
    assert settings.locator('table.stack td:has-text("Broken")').count() == 0


def test_the_advanced_toggle_sits_above_the_tabs_and_clear_of_them(settings):
    """The toggle is for the whole window, so it has its own row over the tab
    strip. It used to share the row and covered the last tab."""
    settings.click('.nav-item[data-sec="guide"]')
    toggle = settings.locator(".settings-adv-toggle").bounding_box()
    close = settings.locator("#setclose").bounding_box()
    for tab in settings.locator("#settabs .tab").all():
        box = tab.bounding_box()
        assert box["y"] >= toggle["y"] + toggle["height"] - 1
    assert toggle["x"] + toggle["width"] <= close["x"]


def test_tabs_that_do_not_fit_scroll_with_a_fade_on_the_cut_edge(settings):
    settings.set_viewport_size({"width": 390, "height": 800})
    settings.click('.nav-item[data-sec="guide"]')
    bar = settings.locator("#settabbar")
    strip = settings.locator("#settabs")
    assert strip.evaluate("e => e.scrollWidth > e.clientWidth")
    assert "fade-r" in bar.get_attribute("class")
    assert "fade-l" not in bar.get_attribute("class")
    last = settings.locator("#settabs .tab").last
    last.click()
    # The chosen tab is scrolled fully into view, and the fade follows.
    inside = strip.evaluate(
        "e => { var t = e.querySelector('.tab.sel');"
        "  return t.offsetLeft >= e.scrollLeft &&"
        "    t.offsetLeft + t.offsetWidth <= e.scrollLeft + e.clientWidth + 1; }")
    assert inside
    settings.wait_for_function(
        "() => document.getElementById('settabbar').classList.contains('fade-l')")


def test_on_a_phone_the_section_buttons_fit_their_names(settings):
    """width:100% from the desktop list made every button 800 px wide in the
    phone row, so the chosen one showed as a bare teal bar."""
    settings.set_viewport_size({"width": 390, "height": 800})
    settings.click('.nav-item[data-sec="guide"]')
    sel = settings.locator(".nav-item.sel").bounding_box()
    assert sel["width"] < 200
    assert 0 <= sel["x"] and sel["x"] + sel["width"] <= 390


def _people(page):
    page.click('.nav-item[data-sec="accounts"]')
    page.click('#settabs .tab[data-tab="people"]')
    page.wait_for_selector("#adduser")


def test_an_admin_adds_a_person_from_people(settings):
    _people(settings)
    settings.fill("#newuser", "grandma")
    settings.fill("#newpw", "longenough1")
    settings.select_option("#newrole", "user")
    settings.click('#adduser button.primary')
    settings.wait_for_selector("text=Added grandma.")
    assert settings.locator('section[data-tab="people"]').is_visible()
    row = settings.locator('section[data-tab="people"] tr', has_text="grandma")
    assert "user" in row.inner_text()


def test_adding_a_taken_name_says_so_in_people(settings):
    for _ in range(2):
        _people(settings)
        settings.fill("#newuser", "twice")
        settings.fill("#newpw", "longenough1")
        settings.click('#adduser button.primary')
    settings.wait_for_selector("text=That username is taken.")
    assert settings.locator('section[data-tab="people"]').is_visible()


def test_storage_shows_the_folder_and_free_space_and_browses(settings):
    settings.click('.nav-item[data-sec="recording"]')
    settings.click('#settabs .tab[data-tab="storage"]')
    settings.wait_for_function("() => document.getElementById('recfolder').value !== ''")
    assert "free of" in settings.inner_text("#recspace")
    settings.click("#recbrowse")
    settings.wait_for_selector("#recpicker [data-use]")
    settings.click("#recpicker [data-use]")
    assert settings.locator("#recpicker").is_hidden()


def test_the_devices_tab_has_the_address_override(settings):
    settings.click('.nav-item[data-sec="accounts"]')
    assert settings.locator("#appaddr").is_visible()
    settings.fill("#appaddr", "192.168.1.20")
    settings.click("#appaddrsave")
    settings.wait_for_selector("#appaddrmsg:has-text('Saved.')")
