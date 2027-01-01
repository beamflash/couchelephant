#!/usr/bin/env python3
"""Remake the web pictures in the wiki's Quick Start guides.

    QS_OUT=../ce-wiki-pages/images scripts/test.sh --quickstart

Starts a brand new install on scratch storage, with a fake tuner box, a fake
Plex serving the invented demo guide, a fake Schedules Direct, and fake
Discord and Telegram. It walks the three setups in a browser (Plex records;
CouchElephant records into Plex; no Plex with Schedules Direct, then also
sending its recordings to Plex), then the QR
code, letting an app in, and alerts. Every address, login and token is
invented and nothing leaves this machine. Where a picture shows what to type,
the field holds an example like 192.168.1.10 for the picture, and the fake's
real address is typed after it.
The Apple app pictures come from the XCUITest OnboardingTests classes; see
docs/DEVELOPING.md.
"""
import os
import shutil
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.environ.get("QS_OUT", os.path.join(ROOT, "docs", "images", "quickstart"))

SCRATCH = tempfile.mkdtemp(prefix="ce-test-qs-")
os.environ["COUCHELEPHANT_DB"] = os.path.join(SCRATCH, "couchelephant.db")
os.environ["COUCHELEPHANT_AUTH_DB"] = os.path.join(SCRATCH, "auth.db")
os.environ["COUCHELEPHANT_LOGOS"] = os.path.join(SCRATCH, "logos")
os.environ["COUCHELEPHANT_RECORDINGS"] = os.path.join(SCRATCH, "recordings")
os.environ["COUCHELEPHANT_LIBRARY"] = os.path.join(SCRATCH, "library")
os.makedirs(os.environ["COUCHELEPHANT_RECORDINGS"], exist_ok=True)
for sub in ("tv", "films"):
    os.makedirs(os.path.join(os.environ["COUCHELEPHANT_LIBRARY"], sub), exist_ok=True)
os.environ["COUCHELEPHANT_FFMPEG"] = os.path.join(ROOT, "tests", "fake_ffmpeg.py")
os.environ["COUCHELEPHANT_NO_SYNC_LOOP"] = "1"
# The fake Plex serves the invented demo guide (tests/demo_guide.py).
os.environ["COUCHELEPHANT_DEMO_GUIDE"] = "1"
# The address a phone would use, as a house on 192.168.1.x has it.
os.environ["COUCHELEPHANT_ADDRESS"] = "192.168.1.20"
os.environ.setdefault("COUCHELEPHANT_FAKE_ANCHOR",
                      str((int(time.time()) // 3600) * 3600 + 3600))

sys.path.insert(0, ROOT)
from tests import fake_chat, fake_plex, fake_sd, fake_tuner, isolation  # noqa: E402

isolation.assert_isolated()

from app import auth, db, notify, sync, tunerbox, web  # noqa: E402
from app.guides import sd, sd_client  # noqa: E402
from app.routes import account as account_routes  # noqa: E402

PASSWORD = "an-invented-password"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_app():
    import uvicorn
    db.init()
    db.set_setting("auth_mode", "none")
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(web.app, host="127.0.0.1", port=port,
                                           log_level="warning", proxy_headers=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while not server.started:
        if time.time() > deadline:
            raise SystemExit("the app never came up")
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server


def shot(target, name, pause=400, height=None):
    """A picture of the page, or of one element on it. `height` keeps only
    the top of a page picture."""
    page = target.page if hasattr(target, "page") else target
    page.wait_for_timeout(pause)
    path = os.path.join(OUT, f"{name}.png")
    if height:
        target.screenshot(path=path, clip={"x": 0, "y": 0, "width": 1280, "height": height})
    else:
        target.screenshot(path=path)
    print(f"  {name}.png")


def welcome_again():
    """Welcome opens only on a house that is not set up. Say it is new."""
    account_routes._configured = account_routes.setup_done = lambda: False


def main():
    from playwright.sync_api import sync_playwright

    os.makedirs(OUT, exist_ok=True)
    plex_url, stop_plex = fake_plex.start()
    os.environ["COUCHELEPHANT_TEST_PLEX"] = plex_url
    # One channel: the one the fake Schedules Direct lineup carries.
    fake_tuner.LINEUP[:] = [("5.1", "KCTV")]
    fake_tuner.STATE.name = "Living room box"
    tuner_url, stop_tuner = fake_tuner.start()
    # The fake box answers the network search, as a real HDHomeRun does.
    tunerbox.broadcast = lambda timeout=1.5, sweep=False: [tuner_url.split("//", 1)[1]]
    # The fake's day has two programs at 1 AM. Fill the whole day, so the
    # guide at the end of setup has something on now.
    def whole_day(date):
        import datetime
        start = int(datetime.datetime.strptime(date, "%Y-%m-%d")
                    .replace(tzinfo=datetime.UTC).timestamp())
        ids = (fake_sd.PROGRAM_ID, "SH000000010000")
        return [fake_sd._program(ids[i % 2], start + i * 1800) for i in range(48)]
    fake_sd._day_programs = whole_day
    sd_base, stop_sd, _ = fake_sd.start()
    sd.SD_BASE = sd_base
    sd_client.reset()
    chat_url = fake_chat.start()
    notify.TELEGRAM_BASE = chat_url
    notify.DISCORD_HOSTS = frozenset({"127.0.0.1", "localhost"})
    notify.DISCORD_SCHEMES = frozenset({"http", "https"})
    isolation.assert_isolated()
    base, server = start_app()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"])
        desk = browser.new_context(base_url=base, viewport={"width": 1280, "height": 1500},
                                   timezone_id="UTC", color_scheme="dark")
        page = desk.new_page()
        card = page.locator(".signin-card")
        real = account_routes._configured, account_routes.setup_done

        # ---- 1. A Plex house, Plex records ----
        page.goto("/")
        page.wait_for_selector("#wsignin .psi-go")
        page.click("#wmanual")
        page.fill('input[name="plex_url"]', "http://192.168.1.10:32400")
        page.fill('input[name="plex_token"]', "invented-token")
        shot(card, "qs-plex-01-address")
        page.fill('input[name="plex_url"]', plex_url)
        page.click("#wform button")
        page.wait_for_selector("#wconnect", state="visible", timeout=30000)
        page.wait_for_function("() => { var i = document.querySelector('#wqr');"
                               " return i && i.complete && i.naturalWidth > 0; }")
        shot(card, "qs-plex-02-done")
        ok, detail = sync.full_sync()
        if not ok:
            raise SystemExit(f"the demo guide would not sync: {detail}")
        db.set_setting("recorder_default", "plex")
        db.set_setting("dry_run", "0")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto("/guide")
        page.wait_for_selector(".gprog", timeout=30000)
        page.click('.gprog.live[title*="Chiefs at Buccaneers"]')
        page.wait_for_selector("#ovlbox .air", timeout=20000)
        shot(page, "qs-plex-03-program", pause=800)
        page.click("#ovlx")

        # ---- 2. A Plex house, CouchElephant records into the Plex library ----
        page.goto("/settings")
        page.wait_for_selector("#setnav .nav-item", timeout=20000)
        page.click('.nav-item[data-sec="recording"]')
        page.click('#settabs .tab[data-tab="recorder"]')
        page.wait_for_selector("#recform", state="visible", timeout=20000)
        page.select_option("#recdef", "couchelephant")
        with page.expect_response(lambda r: "/settings/recorder" in r.url):
            page.click("#recform button.primary")
        page.click('#settabs .tab[data-tab="plex"]')
        page.wait_for_selector("#handoverform", state="visible", timeout=20000)
        page.wait_for_function("() => document.querySelectorAll('#recss option').length > 0"
                               " && document.querySelectorAll('#recsf option').length > 0",
                               timeout=20000)
        for sel, want in (("#recsf", "tv"), ("#recmf", "films"),
                          ("#recss", None), ("#recms", None)):
            opts = page.locator(f"{sel} option")
            values = [opts.nth(i).get_attribute("value") or "" for i in range(opts.count())]
            pick = next((v for v in values if want and v.rstrip("/").endswith(want)), None)
            pick = pick or next((v for v in values if v), None)
            if pick:
                page.select_option(sel, pick)
        with page.expect_response(lambda r: "/settings/recorder" in r.url):
            page.click("#handoverform button.primary:text-is('Save')")
        page.evaluate("document.getElementById('tunersay') &&"
                      " (document.getElementById('tunersay').textContent = '')")
        page.locator("#recsf").scroll_into_view_if_needed()
        shot(page.locator(".settings-window"), "qs-plexdvr-01-folders")
        page.goto("/guide")
        page.wait_for_selector(".gprog", timeout=30000)
        page.click('.gprog[title*="The Long Way Home"]')
        page.wait_for_selector("#ovlbox .air [data-rec]", timeout=20000)
        page.click("#ovlbox .air [data-rec]")
        page.wait_for_selector("#optgo", timeout=20000)
        shot(page, "qs-plexdvr-02-record", pause=600)
        page.click("#ovlx")
        page.set_viewport_size({"width": 1280, "height": 1500})

        # ---- 3. No Plex: tuners on the network, Schedules Direct ----
        for k in ("plex_url", "plex_token", "recorder_default"):
            db.set_setting(k, "")
        with db.tx() as c:
            c.execute("DELETE FROM guide_sources")
            c.execute("DELETE FROM tuner_boxes")
            for t in ("airings", "programs", "channels", "guide_channels"):
                c.execute(f"DELETE FROM {t}")
        welcome_again()
        page.goto("/welcome")
        page.wait_for_selector("#wchoose")
        page.click("#wpick-none")
        shot(card, "qs-noplex-01-start")
        page.click("#nstart")
        page.wait_for_selector("#nboxes .tbox", timeout=30000)
        shot(card, "qs-noplex-02-tuners")
        page.click("#nnext1")
        page.wait_for_selector("#nstep2", state="visible")
        page.click("#sdopen")
        page.fill("#sduser", "your-sd-username")
        page.fill("#sdpass", "invented-password")
        shot(card, "qs-noplex-03-guide-step")
        page.click("#sdsignin")
        page.wait_for_selector("#sdfind", state="visible", timeout=20000)
        page.fill("#sdpostal", "66101")
        page.click("#sdsearch")
        page.wait_for_selector("#sdresults .tbox button", timeout=20000)
        page.locator("#sdresults .tbox button").first.click()
        page.wait_for_selector("#sdmine .tbox", timeout=30000)
        page.wait_for_function("() => (document.querySelector('#sdverdict .vtext') || {})"
                               ".textContent", timeout=30000)
        shot(card, "qs-noplex-04-lineup-added")
        page.click("#sddone")
        page.wait_for_selector("#nstep3", state="visible", timeout=30000)
        shot(card, "qs-noplex-05-folder")
        page.click("#nfinish")
        page.wait_for_url(lambda u: "/guide" in u, timeout=30000)
        page.wait_for_selector(".gprog", timeout=30000)
        shot(page, "qs-noplex-06-guide", pause=1500, height=780)
        account_routes._configured, account_routes.setup_done = real

        # ---- 3b. No Plex, but also send recordings to a Plex server ----
        page.set_viewport_size({"width": 1280, "height": 1100})
        page.goto("/settings")
        page.wait_for_selector("#setnav .nav-item", timeout=20000)
        # With no Plex the switch is on the Recording tab. Once saved, it and the
        # folders are on the Plex tab.
        page.click('.nav-item[data-sec="recording"]')
        page.click("#plexlibon")
        page.fill("#plexliburl", plex_url)
        page.fill("#plexlibtoken", "invented-token")
        page.click("#plexlibsave")
        page.wait_for_selector("#plexlibon-say", timeout=30000)
        page.wait_for_function("() => document.querySelectorAll('#recss option').length > 1"
                               " && document.querySelectorAll('#recsf option').length > 1",
                               timeout=20000)
        for sel, value in (("#recsf", "tv"), ("#recss", "2"), ("#recmf", "films"), ("#recms", "1")):
            page.select_option(sel, value)
        with page.expect_response(lambda r: "/settings/recorder" in r.url):
            page.click("#handoverform button.primary:text-is('Save')")
        # The picture shows an invented address, not the fake's.
        page.evaluate("document.querySelector('#plexlibon-say b').textContent ="
                      " 'http://192.168.1.10:32400'")
        shot(page.locator(".settings-window"), "qs-noplex-07-plex")
        # Off again, so the pictures after this show a house with no Plex.
        desk.request.post("/settings/plex-library", form={"on": "0"})
        page.set_viewport_size({"width": 1280, "height": 1500})

        # ---- the QR code and the address, in Settings ----
        def televisions():
            page.goto("/settings")
            page.wait_for_selector("#setnav .nav-item", timeout=20000)
            page.click('.nav-item[data-sec="accounts"]')
            page.click('#settabs .tab[data-tab="televisions"]')
            return page.locator('section[data-tab="televisions"]')
        televisions()
        page.wait_for_function("() => { var i = document.querySelector('#connectqr');"
                               " return i && i.complete && i.naturalWidth > 0; }")
        shot(page.locator(".settings-window"), "qs-server-10-qr")

        # ---- letting an app in, with sign-in on ----
        db.set_setting("auth_mode", "local")
        auth.create_user("admin", PASSWORD, role="admin")
        page.goto("/login")
        page.fill('input[name="username"]', "admin")
        page.fill('input[name="password"]', PASSWORD)
        page.click(".signin-card form button")
        page.wait_for_selector("#ptnav", timeout=15000)
        code = desk.request.post("/api/tv/pair", form={"name": "Living room Apple TV"}).json()["code"]
        televisions()
        page.fill("#tvcode", code)
        shot(page.locator(".settings-window"), "qs-apps-approve-01-code")
        page.click("#tvapprove")
        page.wait_for_selector("#tvmsg.ok", timeout=15000)

        # ---- alerts: Discord ----
        page.goto("/settings")
        page.wait_for_selector("#setnav .nav-item", timeout=20000)
        page.click('.nav-item[data-sec="notify"]')
        dests = 'section[data-sec="notify"][data-tab="dests"]'
        win = page.locator(".settings-window")

        def add_form():
            return page.locator(f"{dests} .setblock").last

        form = add_form().locator("form")
        form.locator('input[name="name"]').fill("DVR alerts")
        form.locator('select[name="kind"]').select_option("discord")
        form.locator('input[name="webhook"]').fill(
            f"{chat_url}/api/webhooks/000000000000000000/invented")
        form.locator('input[name="webhook"]').scroll_into_view_if_needed()
        shot(win, "qs-alerts-01-discord")
        form.locator("button.primary").click()
        row = page.locator(f'{dests} table.stack tr:has(button:has-text("Send a test"))'
                           ':has-text("DVR alerts")')
        row.wait_for(timeout=15000)
        row.locator("button:has-text('Send a test')").click()
        page.locator(f"{dests} .banner").wait_for(timeout=15000)
        page.locator(dests).evaluate("s => s.closest('#setcontent, .settings-main').scrollTop = 0")
        shot(win, "qs-alerts-02-discord-test")

        # ---- alerts: Telegram ----
        form = add_form().locator("form")
        form.locator('input[name="name"]').fill("Phone")
        form.locator('select[name="kind"]').select_option("telegram")
        form.locator('input[name="token"]').fill("123456:invented")
        form.locator('input[name="token"]').scroll_into_view_if_needed()
        shot(win, "qs-alerts-03-telegram")
        form.locator("button.primary").click()
        edit = page.locator(f'{dests} details:has(summary:has-text("Edit Phone"))')
        edit.wait_for(timeout=15000)
        # Somebody messaged the bot once, as the page asks.
        fake_chat.TELEGRAM_UPDATES = [
            {"update_id": 1, "message": {"chat": {"id": 555000111, "first_name": "Sam"},
                                         "text": "hello"}}]
        edit.locator("summary").click()
        edit.locator("button:has-text('Find chat')").click()
        page.locator(f"{dests} .banner").wait_for(timeout=15000)
        page.locator(dests).evaluate("s => s.closest('#setcontent, .settings-main').scrollTop = 0")
        shot(win, "qs-alerts-04-telegram-found")
        row = page.locator(f'{dests} table.stack tr:has(button:has-text("Send a test"))'
                           ':has-text("Phone")')
        row.locator("button:has-text('Send a test')").click()
        page.locator(f"{dests} .banner", has_text="sent to Phone").wait_for(timeout=15000)
        page.locator(dests).evaluate("s => s.closest('#setcontent, .settings-main').scrollTop = 0")
        shot(win, "qs-alerts-05-telegram-test")

        desk.close()
        browser.close()

    server.should_exit = True
    for stop in (stop_plex, stop_tuner, stop_sd):
        stop()
    fake_chat.stop()
    shutil.rmtree(SCRATCH, ignore_errors=True)
    print("done")


if __name__ == "__main__":
    main()
