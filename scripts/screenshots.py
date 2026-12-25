#!/usr/bin/env python3
"""Remake every screenshot in the README.

    scripts/test.sh --shots

Runs the app against the invented guide in `tests/demo_guide.py`, drives it in
a browser, and writes `docs/images/*.png`. Nothing here touches a real Plex
server, so the pictures can be remade whenever the interface changes and they
never show one person's television.

The alternative was photographing a live install, which is what produced the
first set. Those went stale within a day, and nobody could remake them.
"""
import datetime
import os
import shutil
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "images")

# Everything the app writes goes to scratch, checked by the same guard the
# test suite uses. A screenshot run must not be able to reach real data.
SCRATCH = tempfile.mkdtemp(prefix="ce-test-shots-")
os.environ["COUCHELEPHANT_DB"] = os.path.join(SCRATCH, "couchelephant.db")
os.environ["COUCHELEPHANT_AUTH_DB"] = os.path.join(SCRATCH, "auth.db")
os.environ["COUCHELEPHANT_LOGOS"] = os.path.join(SCRATCH, "logos")
# The recorder's folders. Present, so the CouchElephant DVR settings page
# draws as it does on an install that has them mounted.
os.environ["COUCHELEPHANT_RECORDINGS"] = os.path.join(SCRATCH, "recordings")
os.environ["COUCHELEPHANT_LIBRARY"] = os.path.join(SCRATCH, "library")
os.makedirs(os.environ["COUCHELEPHANT_RECORDINGS"], exist_ok=True)
os.makedirs(os.environ["COUCHELEPHANT_LIBRARY"], exist_ok=True)
# Not a real ffmpeg: the recorder only has to find one to count as available,
# which is what turns Home on. Nothing here records anything.
os.environ["COUCHELEPHANT_FFMPEG"] = os.path.join(ROOT, "tests", "fake_ffmpeg.py")
os.environ["COUCHELEPHANT_NO_SYNC_LOOP"] = "1"
os.environ["COUCHELEPHANT_DEMO_GUIDE"] = "1"
# Two hours from now, so the grid opens on a full afternoon rather than on
# whatever happens to be left of today.
os.environ.setdefault("COUCHELEPHANT_FAKE_ANCHOR",
                      str((int(time.time()) // 3600) * 3600 + 7200))

sys.path.insert(0, ROOT)
from tests import fake_plex, isolation  # noqa: E402

isolation.assert_isolated()

from app import db, passes, sync, web  # noqa: E402
from app.routes import record as record_routes


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_app(plex_url):
    import uvicorn
    db.init()
    db.set_setting("plex_url", plex_url)
    db.set_setting("plex_token", "demo")
    db.set_setting("dry_run", "0")
    db.set_setting("auth_mode", "none")
    db.set_setting("timezone", "UTC")

    ok, detail = sync.full_sync()
    if not ok:
        raise SystemExit(f"the demo guide would not sync: {detail}")
    print(f"  guide: {detail}")

    # A pass, so the schedule and the pass list have something in them.
    team = db.one("SELECT * FROM teams WHERE name = 'Kansas City Chiefs'")
    record_routes._make_pass("team", team=dict(team),
                   prefs={"startOffsetMinutes": "1", "endOffsetMinutes": "30"})
    record_routes._make_pass("smart", name="Sunday football",
                   smart={"op": "all", "nodes": [
                       {"field": "genre", "cmp": "is", "value": "Football"},
                       {"field": "hd", "cmp": "yes"}]},
                   prefs={"endOffsetMinutes": "30"})
    passes.run_passes()
    plex = __import__("app.plex", fromlist=["Plex"]).Plex(plex_url, "demo")
    sync.sync_recordings(plex)
    plex.close()
    _seed_expectations()

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(
        web.app, host="127.0.0.1", port=port, log_level="warning",
        proxy_headers=False))
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 20
    while not server.started:
        if time.time() > deadline:
            raise SystemExit("the app never came up")
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server


def _seed_expectations():
    """A season the demo guide has not reached yet.

    Enough rows that the plan card actually folds, because it does in the
    product: a followed team fills it with a whole published schedule. Seeding
    two would photograph a card that never folds and document a behavior the
    app does not have.

    Every part of the feature is represented, because they are drawn in
    different places on purpose. A dated fixture goes in its own calendar cell;
    the month-only one goes in the band under the grid, since a cell IS a day
    and putting a month in one states a broadcast date nobody published.

    All of them are more than two weeks from today, past where any guide
    reaches, which is exactly why an expectation exists at all.
    """
    now = datetime.datetime.now(datetime.UTC)

    def ahead(days, hour):
        """`hour` o'clock on the day that many days from now."""
        d = (now + datetime.timedelta(days=days)).replace(
            hour=hour, minute=0, second=0, microsecond=0)
        return int(d.timestamp())

    pid = db.one("SELECT id FROM passes WHERE kind = 'team'")["id"]
    # A SEASON, not two rows. Following a team fills this with its whole
    # published schedule, and the card folds to the next three because of it.
    # Two rows would photograph a card that never folds, so the docs would show
    # a behavior the product does not have.
    #
    # Invented call signs, same rule as the rest of the demo guide: Q is the
    # second letter, so nothing here is a real station.
    rows = [
        ("demo-exp-1", "Chiefs at Chargers", "KQAADT",
         ahead(15, 19), "day"),
        ("demo-exp-2", "Chiefs at Broncos", "WQBBDT",
         ahead(22, 12), "day"),
        ("demo-exp-3", "Chiefs at Raiders", "KQCCDT",
         ahead(29, 20), "day"),
        ("demo-exp-4", "Chiefs at Chargers", "WQDDDT",
         ahead(36, 12), "day"),
        ("demo-exp-5", "Chiefs at Broncos", "KQEEDT",
         ahead(43, 19), "day"),
        ("demo-exp-6", "Chiefs at Raiders", "WQFFDT",
         ahead(50, 12), "day"),
        # The one nobody has dated to a day. It cannot go in a calendar cell
        # without inventing a broadcast date, so it proves the band instead.
        ("demo-exp-7", "Chiefs at Bills", "KQGGDT",
         ahead(22, 12), "month"),
    ]
    with db.tx() as c:
        for sid, title, network, when, precision in rows:
            c.execute(
                "INSERT INTO expectations (pass_id, source, source_id, title, "
                "network, expected_at, precision, updated_at) "
                "VALUES (?, 'demo', ?, ?, ?, ?, ?, ?)",
                (pid, sid, title, network, when, precision, int(time.time())))


def seed_recordings():
    """What CouchElephant DVR has made, so Home has cards to show.

    Rows only. No file exists and nothing records; the page just lists what
    the table says. Invented programs, on the demo guide's invented channels.
    """
    now = int(time.time())
    hour = 3600
    rows = [
        ("demo-rec-live", "recording", "Chiefs at Buccaneers", "Chiefs at Buccaneers",
         "NFL Football", "41.1", "WQGGDT", now - hour, now + 2 * hour),
        ("demo-rec-1", "in_plex", "Broncos at Chiefs", "Broncos at Chiefs",
         "NFL Football", "4.1", "WQBBDT", now - 26 * hour, now - 23 * hour),
        ("demo-rec-2", "in_plex", "Kansas at Kansas State", "Kansas at Kansas State",
         "College Football", "5.1", "KQCCDT", now - 50 * hour, now - 47 * hour),
        ("demo-rec-3", "moving", "Royals at Tigers", "Royals at Tigers",
         "MLB Baseball", "9.1", "WQDDDT", now - 5 * hour, now - 2 * hour),
        ("demo-rec-4", "in_plex", "Chiefs at Raiders", "Chiefs at Raiders",
         "NFL Football", "41.1", "WQGGDT", now - 76 * hour, now - 73 * hour),
    ]
    with db.tx() as c:
        for uid, state, title, show, section, vcn, call, b, e in rows:
            c.execute(
                "INSERT INTO recordings (uid, kind, state, title, show_title, "
                "ptype, section, channel_vcn, channel_title, begins_at, ends_at, "
                "starts_at, stops_at, started_at, ended_at, source) "
                "VALUES (?, 'recording', ?, ?, ?, 'episode', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'demo')",
                (uid, state, title, show, section, vcn, call, b, e, b, e, b,
                 None if state == "recording" else e))


def seed_destinations():
    """Three alert destinations, so the Notifications shot is not an empty page.

    The credentials are invented and nothing is ever sent: the screenshot run
    only renders the page. The webhook still has to be a real Discord host,
    because `notify.save_destination` refuses anything else.

    One of each shape that behaves differently: a webhook, a bot token with a
    chat, and a relay that picks its own channel from the severity.
    """
    from app import health, notify
    notify.save_destination(
        name="DVR alerts", kind="discord", remind_hours=24,
        webhook="https://discord.com/api/webhooks/000000000000000000/example",
        events=[health.EPG_STALE, health.GUIDE_SHORT, health.PLEX_UNREACHABLE,
                health.BOOKING_REPAIR_FAILED, health.EXPECTATION_MISSED,
                notify.SYNC_FAILED])
    notify.save_destination(
        name="Phone", kind="telegram", remind_hours=72,
        token="0000000:example", chat_id="000000000",
        events=[health.EPG_STALE, notify.PASS_BOOKED])
    notify.save_destination(
        name="Home script", kind="webhook", remind_hours=24,
        webhook="http://192.168.1.10:8791/notify", token="example-token",
        events=sorted(notify.CATALOG_CODES))


def shot(page, name):
    path = os.path.join(OUT, f"{name}.png")
    page.screenshot(path=path)
    print(f"  {name}.png")


def main():
    from playwright.sync_api import sync_playwright

    plex_url, stop_plex = fake_plex.start()
    os.environ["COUCHELEPHANT_TEST_PLEX"] = plex_url
    isolation.assert_isolated()
    base, server = start_app(plex_url)
    os.makedirs(OUT, exist_ok=True)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"])
        desk = browser.new_context(base_url=base, viewport={"width": 1440, "height": 900},
                                   timezone_id="UTC", color_scheme="dark")
        page = desk.new_page()

        # ---- home ----
        seed_recordings()
        page.goto("/home")
        page.wait_for_selector(".tvhead", timeout=20000)
        page.wait_for_timeout(1200)
        shot(page, "home")

        # ---- the guide ----
        page.goto("/guide")
        page.wait_for_selector(".gprog", timeout=20000)
        page.wait_for_timeout(700)
        shot(page, "guide-dark")

        light = browser.new_context(base_url=base, viewport={"width": 1440, "height": 900},
                                    timezone_id="UTC", color_scheme="light")
        lp = light.new_page()
        lp.goto("/guide")
        lp.wait_for_selector(".gprog", timeout=20000)
        lp.wait_for_timeout(700)
        shot(lp, "guide-light")
        light.close()

        # ---- a program, and the record options ----
        # A game, because it has a live airing and a repeat, which is what the
        # panel is for.
        page.click('.gprog.live[title*="Chiefs at Buccaneers"]')
        page.wait_for_selector("#ovlbox .air", timeout=20000)
        shot(page, "program-panel")
        page.click("#ovlx")

        # A program nothing has booked yet, or the button says Cancel.
        page.click('.gprog[title*="The Long Way Home"]')
        page.wait_for_selector("#ovlbox .air [data-rec]", timeout=20000)
        page.click("#ovlbox .air [data-rec]")
        page.wait_for_selector("#optgo", timeout=20000)
        page.wait_for_timeout(400)
        shot(page, "record-options")
        page.click("#ovlx")

        # ---- the schedule ----
        page.goto("/schedules")
        page.wait_for_selector(".agrow", timeout=20000)
        page.wait_for_timeout(1000)
        shot(page, "schedule-agenda")
        page.click('[data-view="calendar"]')
        page.wait_for_selector("#calgrid .calday", timeout=20000)
        # The month the sample season is in, which is often the next one.
        now = datetime.datetime.now(datetime.UTC)
        if (now + datetime.timedelta(days=22)).month != now.month:
            page.click("#calnext")
            page.wait_for_timeout(600)
        # The one shot that needs a taller frame. It has to show three things at
        # once: the legend that names the third color, the grid cell holding a
        # dated expectation, and the band under the grid holding a month-only
        # one. At 900 the grid was cut off around the third week, which is above
        # every date an expectation can plausibly carry, so the shot cropped out
        # its own subject. Scrolling alone cannot fix it either, because legend
        # to band is taller than 900 and something always falls off an end.
        #
        # The sticky header offset is read from the DOM rather than guessed, so
        # changing the header cannot silently hide the legend behind it again.
        page.set_viewport_size({"width": 1440, "height": 1120})
        page.wait_for_timeout(200)
        page.evaluate("""() => {
            const nav = document.querySelector('.pt-nav');
            const legend = document.querySelector('.legend');
            const pad = nav ? nav.getBoundingClientRect().bottom + 14 : 130;
            const top = legend.getBoundingClientRect().top + window.scrollY;
            window.scrollTo(0, Math.max(0, top - pad));
        }""")
        page.wait_for_timeout(300)
        shot(page, "schedule-calendar")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(200)

        # ---- passes, with one open ----
        page.click('.subtab[data-sub="sports"]')
        page.wait_for_selector(".passrow", timeout=20000)
        page.click(".passrow .pmeta")
        page.wait_for_selector(".passdetail table", timeout=20000)
        shot(page, "passes")

        # ---- adding one ----
        page.click("#addrule")
        page.wait_for_selector("#rlist > *", timeout=20000)
        page.wait_for_timeout(400)
        shot(page, "add-schedule")

        # ---- the smart filter ----
        page.check('input[name=rsub][value="filter"]')
        page.wait_for_selector("#sfroot .sfrow", timeout=20000)
        page.select_option("#sfroot .sffield", "genre")
        page.wait_for_selector("select.sfval", timeout=20000)
        page.select_option("select.sfval", "Football")
        # Polled from here: the page's CSP forbids the eval wait_for_function uses.
        for _ in range(100):
            if page.evaluate("() => /program/.test(document.getElementById('sfcount').textContent)"):
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(600)
        shot(page, "smart-filter")

        # ---- settings ----
        page.goto("/settings")
        page.wait_for_selector("#setnav .nav-item", timeout=20000)
        # The tab underline sparkles for 700ms after a change of tab. A shot
        # inside that window shows dots over "Guide".
        page.wait_for_timeout(900)
        page.click('.nav-item[data-sec="sources"]')
        page.click('#settabs .tab[data-tab="server"]')
        page.wait_for_timeout(400)
        shot(page, "settings-plex")
        page.click('.nav-item[data-sec="recording"]')
        page.click('#settabs .tab[data-tab="recorder"]')
        page.wait_for_selector("#recform", state="visible", timeout=20000)
        page.wait_for_timeout(1200)
        # The demo Plex cannot name a tuner, and its refusal prints here. That is
        # the demo's gap, not the product's, so the sentence is blanked.
        page.evaluate("document.getElementById('tunersay').textContent = ''")
        shot(page, "settings-recorder")
        page.click('.nav-item[data-sec="accounts"]')
        page.wait_for_timeout(300)
        shot(page, "settings-accounts")
        page.click('.nav-item[data-sec="guide"]')
        page.click('#settabs .tab[data-tab="numbers"]')
        page.wait_for_selector("#cnlist .chrow", timeout=20000)
        shot(page, "settings-artwork")
        page.click('.nav-item[data-sec="data"]')
        page.wait_for_timeout(400)
        shot(page, "settings-data")
        page.click('#settabs .tab[data-tab="database"]')
        page.wait_for_selector("#bsbackend option[value='sqlite']", state="attached",
                               timeout=20000)
        page.wait_for_timeout(400)
        shot(page, "settings-backingstore")
        seed_destinations()
        page.goto("/settings")
        page.wait_for_selector("#setnav .nav-item", timeout=20000)
        page.click('.nav-item[data-sec="notify"]')
        page.wait_for_timeout(400)
        shot(page, "settings-notifications")

        # ---- first run ----
        db.set_setting("plex_url", "")
        db.set_setting("plex_token", "")
        # Welcome only opens on a house with nothing set up; the demo has a
        # guide source, so say it is new for this one picture.
        from app.routes import account as account_routes
        real_configured, real_done = account_routes._configured, account_routes.setup_done
        account_routes._configured = account_routes.setup_done = lambda: False
        page.goto("/welcome")
        page.wait_for_selector("#wsignin .psi-go", timeout=20000)
        page.wait_for_timeout(500)
        shot(page, "first-run")
        account_routes._configured, account_routes.setup_done = real_configured, real_done
        db.set_setting("plex_url", plex_url)
        db.set_setting("plex_token", "demo")

        # ---- on a phone ----
        phone = browser.new_context(base_url=base, viewport={"width": 390, "height": 844},
                                    is_mobile=True, has_touch=True,
                                    device_scale_factor=2, timezone_id="UTC",
                                    color_scheme="dark")
        pp = phone.new_page()
        pp.goto("/guide")
        pp.wait_for_selector(".gprog", timeout=20000)
        pp.wait_for_timeout(700)
        shot(pp, "mobile-guide")
        pp.goto("/schedules")
        pp.wait_for_selector(".agrow", timeout=20000)
        # Past the tab underline's sparkle, as in the settings shot.
        pp.wait_for_timeout(900)
        shot(pp, "mobile-schedules")
        phone.close()

        desk.close()
        browser.close()

    server.should_exit = True
    stop_plex()
    shutil.rmtree(SCRATCH, ignore_errors=True)
    print("done")


if __name__ == "__main__":
    main()
