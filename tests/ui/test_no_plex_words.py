"""A house with no Plex never reads a Plex word on Recordings or Settings."""
import json
import re
import time

from app import db

# The Plex words a no-Plex house may see: the optional ways to add it later,
# and the option to also send recordings to one (off until you turn it on).
ALLOWED = ["Add Plex (optional)", "Also send recordings to Plex",
           "it moves into your Plex library and Plex scans it",
           "Sign in with Plex", "Pick your server from your Plex account"]


def _no_plex_house():
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    db.set_setting("recorder_default", "couchelephant")
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources WHERE kind = 'plex'")
        c.execute("INSERT INTO guide_sources (kind, name, settings, enabled, added_at) "
                  "VALUES ('xmltv', 'Guide', ?, 1, ?)", (json.dumps({}), int(time.time())))


def _visible(page) -> str:
    """The text on screen plus the words in titles and labels, after the page's
    own scripts have drawn it."""
    text = page.evaluate("""() => {
      const out = [document.body.innerText];
      document.querySelectorAll('[title],[aria-label],[placeholder]').forEach(e => {
        out.push(e.getAttribute('title') || '', e.getAttribute('aria-label') || '',
                 e.getAttribute('placeholder') || '');
      });
      return out.join(' ');
    }""")
    for ok in ALLOWED:
        text = text.replace(ok, "")
    return text


def _plex_hits(page):
    return re.findall(r".{0,40}plex.{0,40}", _visible(page), re.I | re.S)


def test_recordings_has_no_plex_word(page, tuner):
    _no_plex_house()
    page.goto("/recordings")
    page.wait_for_selector("#addrule")
    page.wait_for_timeout(800)
    assert not _plex_hits(page)


def test_every_settings_tab_has_no_plex_word(page, tuner):
    _no_plex_house()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    seen = 0
    for sec in page.locator("#setnav .nav-item:not([hidden])").evaluate_all(
            "els => els.map(e => e.dataset.sec)"):
        page.click(f'#setnav .nav-item[data-sec="{sec}"]')
        for i in range(page.locator("#settabs .tab").count()):
            page.locator("#settabs .tab").nth(i).click()
            page.wait_for_timeout(150)
            seen += 1
            assert not _plex_hits(page), (sec, i)
    assert seen > 10


def test_settings_offers_adding_plex(page, tuner):
    _no_plex_house()
    page.goto("/settings")
    page.wait_for_selector("#setnav .nav-item")
    page.click('#setnav .nav-item[data-sec="sources"]')
    page.click('#settabs .tab[data-tab="server"]')
    assert page.locator("text=Add Plex (optional)").count() == 1


def test_the_record_options_panel_has_no_plex_word(page, tuner):
    _no_plex_house()
    page.goto("/guide")
    page.wait_for_selector(".gprog")
    page.click('.gprog.live[title*="Chiefs"]')
    page.wait_for_selector("#ovlbox .air")
    page.click("#ovlbox .air.best [data-rec]")
    page.wait_for_selector("#optgo")
    page.wait_for_timeout(500)
    assert not _plex_hits(page)
