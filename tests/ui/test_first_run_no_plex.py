"""First run with no Plex, clicked through: tuner, guide, folder, then a guide."""
import time

from app import db
from tests import fake_xmltv as fx


def _bare():
    """A house that has nothing: no Plex, no tuner, no guide."""
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources")
        c.execute("DELETE FROM tuner_boxes")
        for t in ("airings", "programs", "channels", "guide_channels"):
            c.execute(f"DELETE FROM {t}")


def test_no_plex_welcome_to_guide(page, tuner_url, tmp_path):
    now = int(time.time())
    guide = fx.write(str(tmp_path / "g.xml"), fx.channel("kctv.us", "KCTV")
                     + fx.programme("kctv.us", now - 600, now + 3600, "Evening News")
                     + fx.programme("kctv.us", now + 3600, now + 7200, "Quiz Night"))
    _bare()
    page.goto("/")
    page.wait_for_selector("#wchoose")
    # The Plex way stays the first thing shown.
    assert page.locator("#wsignin").is_visible()
    page.click("#wpick-none")
    assert page.locator("#nstep0").is_visible() and not page.locator("#wsignin").is_visible()
    page.click("#nstart")
    page.wait_for_selector("#nstep1", state="visible")
    # The playlist item is there and cannot be pressed.
    assert page.locator("#nplay").is_disabled()
    assert "Playlists arrive in a later version" in page.locator("#nstep1").inner_text()
    page.fill("#naddr", tuner_url)
    page.click("#nadd")
    page.wait_for_selector("#nboxes .tbox")
    page.click("#nnext1")
    page.fill("#ngloc", guide)
    page.click("#ngadd")
    page.wait_for_selector("#nstep3", state="visible")
    page.click("#nfinish")
    page.wait_for_url(lambda u: "/guide" in u, timeout=30000)
    page.wait_for_selector("#gsetup")
    page.wait_for_selector(".gprog", timeout=30000)
    assert "Evening News" in page.locator("body").inner_text()
    assert "plex" not in page.locator("body").inner_text().lower()
    assert page.csp_violations == []
