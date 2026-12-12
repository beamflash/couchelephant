"""The launch intro: once per browser session, any click skips it, and the
automated browsers every other test uses never see it."""
from tests.ui.conftest import _page


def _with_intro(browser, base_url):
    ctx, p = _page(browser, base_url, viewport={"width": 1280, "height": 800},
                   color_scheme="dark")
    # The flag that lets the intro show to an automated browser.
    p.add_init_script("localStorage.setItem('ce-intro-test', '1')")
    return ctx, p


def test_other_tests_never_see_it(page):
    page.goto("/guide")
    assert page.locator("#ce-intro").count() == 1
    assert not page.locator("#ce-intro").is_visible()


def test_it_shows_once_and_a_click_skips_it(browser, base_url, synced):
    ctx, p = _with_intro(browser, base_url)
    try:
        p.goto("/guide")
        p.wait_for_selector("#ce-intro", state="visible", timeout=3000)
        p.wait_for_selector("#ce-intro.go", timeout=3000)
        p.mouse.click(200, 200)
        p.wait_for_selector("#ce-intro", state="detached", timeout=3000)
        # The next page in the same session does not play it again.
        p.goto("/recordings")
        assert p.locator("#ce-intro").count() == 1
        assert not p.locator("#ce-intro").is_visible()
    finally:
        ctx.close()


def test_a_key_skips_it_and_the_setting_turns_it_off(browser, base_url, synced):
    ctx, p = _with_intro(browser, base_url)
    try:
        p.goto("/guide")
        p.wait_for_selector("#ce-intro", state="visible", timeout=3000)
        p.keyboard.press("Escape")
        p.wait_for_selector("#ce-intro", state="detached", timeout=3000)
        p.evaluate("localStorage.setItem('ce-intro', 'off'); sessionStorage.clear()")
        p.goto("/guide")
        assert not p.locator("#ce-intro").is_visible()
    finally:
        ctx.close()
