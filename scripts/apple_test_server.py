#!/usr/bin/env python3
"""A CouchElephant for the Apple apps' clicking tests to talk to.

    scripts/apple_test_server.sh            # in a container, on port 8790

The Apple apps' XCUITest suites (kept in a separate repository) press real buttons in the
simulator: they tune live TV, change channel from the guide over the
picture, record from it, and skip an ad. None of that may reach a real Plex,
a real tuner or real recordings, so this runs the app with everything it
talks to replaced:

  - the invented week of television in `tests/demo_guide.py`, on the fake
    Plex server;
  - the fake HDHomeRun, sending a moving test pattern per channel (real
    MPEG-2 video made by ffmpeg, so the player has something to play);
  - sign-in off, so a simulator is let in without a code;
  - one recording already under way, with an ad break 20 seconds in,
    for the Skip ad test;
  - the fake Firestore on FIRESTORE_PORT (default 8792), so a report sent
    from the apps or the server lands there and never at the owner's.
    GET /test/boxes gives the garage box's and the spare box's addresses;
    POST /test/boxes/reset takes the spare box out again (the Settings test
    adds it by address).
    POST /test/tuners?n=1 says the tuner has one tuner (n=0 undoes it), for the
    over-tuners warning of a channels-per-game preview.
    POST /test/plexemail?v=a@b.c sets the email plex.tv gives for the account
    (empty undoes it), for the report screen's prefill.
    Multiview: POST /test/multiview/reset turns every box off but a 4-tuner
    multiview box and ends every live session (/test/multiview/restore puts
    the house back); GET /test/live lists the live sessions and the free
    count; POST /test/hold?vcn= has another app take a tuner,
    /test/record_now?vcn=&title=&adbreak=a,b records a channel from now
    (with an ad break when asked),
    /test/end?id=&why= ends a session with that reason, /test/feeds?n= sets
    the most live copies at once, /test/slowstart?seconds= answers a live
    start that long after its session is made, and /test/oldserver?on=1
    answers as 1.5.61 did (no layouts, live record or live start cancel),
    /test/noscrub?on=1 answers /now without `scrub`, as a server before
    1.5.64 did (the live bar then spans what the player can seek in),
    and POST /test/tuner_stall?seconds=N (1 to 60) makes the fake tuner send
    nothing for N seconds, so a live copy has a hole in the middle.
    GET /test/reports lists what arrived (with the App Check header each
    carried, and the sealed bytes) and POST /test/reports/reset empties it;
    POST /test/seed-many?n=5000 adds thousands of finished recordings (n=0
    takes them out), /test/seed-list adds recordings from a JSON list, and
    /test/disk?total_gb=&free_gb= sets what the storage bar reads;
  - with AWAY=1, Use away from home on: the same port also answers HTTPS
    with its own certificate, and GET /test/pin says the key's fingerprint,
    so the pinning tests can connect with it. Sign-in stays off, and the
    tests come from the local network, so the gate lets them in.
    GET /test/keyseen says how many requests carried the device key
    (?reset=1 starts the count again). GET /test/requests lists every request
    that carried a key, with the port it came to and a short tag of the key,
    so a test can tell one key from another. The same app also answers
    plain HTTP on ALIAS_PORT (default 8791), a second address for the same
    install, which is what a link to "another address" needs.

With NO_PLEX=1 it is a house with no Plex instead: no Plex settings, the fake
tuner, an XMLTV guide of its own, and one No guide channel (41.1, which the
XMLTV file leaves out). Start it on another port and name (NAME, PORT,
ALIAS_PORT, FIRESTORE_PORT) so both can run at once. The default state is
unchanged.

Everything it writes goes to a scratch folder, checked by the same guard the
test suite uses. Stop it and nothing is left.
"""
import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRATCH = tempfile.mkdtemp(prefix="ce-test-apple-")
os.environ["COUCHELEPHANT_DB"] = os.path.join(SCRATCH, "couchelephant.db")
os.environ["COUCHELEPHANT_AUTH_DB"] = os.path.join(SCRATCH, "auth.db")
os.environ["COUCHELEPHANT_LOGOS"] = os.path.join(SCRATCH, "logos")
os.environ["COUCHELEPHANT_RECORDINGS"] = os.path.join(SCRATCH, "recordings")
os.environ["COUCHELEPHANT_LIBRARY"] = os.path.join(SCRATCH, "library")
os.environ["COUCHELEPHANT_NO_SYNC_LOOP"] = "1"
os.environ["COUCHELEPHANT_DEMO_GUIDE"] = "1"
os.environ["COUCHELEPHANT_COMSKIP"] = os.path.join(SCRATCH, "no-comskip")
os.environ["FAKE_TUNER_VIDEO"] = "1"
AWAY = os.environ.get("AWAY") == "1"
NO_PLEX = os.environ.get("NO_PLEX") == "1"
TEST_MODE1 = os.environ.get("COUCHELEPHANT_TEST_MODE1") == "1"
NO_GUIDE_VCN = "41.1"       # the one channel the XMLTV file does not list
if AWAY:
    os.environ["COUCHELEPHANT_DATA"] = os.path.join(SCRATCH, "data")
os.makedirs(os.environ["COUCHELEPHANT_RECORDINGS"])
os.makedirs(os.environ["COUCHELEPHANT_LIBRARY"])
# The demo week starts at the top of this hour, so something is on now.
os.environ.setdefault("COUCHELEPHANT_FAKE_ANCHOR", str(int(time.time()) // 3600 * 3600))

sys.path.insert(0, ROOT)
from tests import (  # noqa: E402
    demo_guide,
    demo_world,
    fake_firestore,
    fake_plex,
    fake_tuner,
    isolation,
)

isolation.assert_isolated()

from app import db, oneport, recorder, sync, tls, tunerbox, web  # noqa: E402

PORT = int(os.environ.get("PORT", "8790"))
ALIAS_PORT = int(os.environ.get("ALIAS_PORT", "8791"))
FIRESTORE_PORT = int(os.environ.get("FIRESTORE_PORT", "8792"))
AD_BREAK = (20.0, 50.0)
# Whether every device is let delete, which most tests want. One test turns it off.
_auto_delete = [True]


def _xmltv_guide():
    """A guide file for a house with no Plex: hour long shows from just before
    now to a day on, on every demo channel but the No guide one."""
    from tests import fake_xmltv as fx
    now = int(time.time()) // 3600 * 3600
    body = ""
    for vcn, (call, _) in demo_guide.CHANNELS.items():
        if vcn == NO_GUIDE_VCN:
            continue
        body += fx.channel(f"{call}.test", call)
        for h in range(-1, 24):
            # 5.1 carries one series, so a test can follow it ("Record every episode").
            series = vcn == "5.1"
            body += fx.programme(f"{call}.test", now + h * 3600, now + (h + 1) * 3600,
                                 "Test Series" if series else f"Hour {h % 24:02d} on {call}",
                                 sub=f"Episode {h % 24 + 1}" if series else None,
                                 dd=f"EP0000{h % 24 + 10:04d}" if series else None,
                                 desc="A show from the test guide.")
    path = os.path.join(SCRATCH, "noplex-guide.xml")
    fx.write(path, body)
    return path


def _cursor_rows():
    """Test only: four rows added to the full guide (no tab) for the Apple
    TV guide cursor tests, the same wherever the clock is:

      50.1  listings that have all ended, which the app leaves out, so the
            row has only its channel (the server itself drops such a row);
      51.1  something starting an hour from now: the cursor's time;
      52.1  a gap at that time, the next program an hour after it;
      53.1  a program on at that time that ends before 52.1's next starts,
            so it sits left of it, outside the strip the focus engine looks
            along.

    They go between 41.1 and 62.1, so the first and last rows stay as they
    were. Nothing can be watched or opened on them.

    The app fills a row's later hours with a `vcns=` request when the grid
    scrolls in time, and drops what falls out of its window. So that request
    gets these rows too (just the ones it names, cut to its window), timed
    from the same first page as before: without them the rows' listings
    vanish after the first scroll."""
    from starlette.responses import JSONResponse

    def row(vcn, programs, lo=None, hi=None):
        # Ids count from the whole list, so a cut window keeps each one's id.
        programs = [(i, b, e) for i, (b, e) in enumerate(programs)
                    if (lo is None or e > lo) and (hi is None or b < hi)]
        return {"channel": {"number": vcn, "name": f"Cursor test {vcn}", "logo": ""},
                "watchable": False, "no_guide": False, "favorite": False,
                "programs": [{"id": f"cursor-{vcn}-{i}", "title": f"Cursor {vcn}",
                              "subtitle": f"Part {i + 1}", "begins_at": b, "ends_at": e,
                              "live": False, "sport": False, "recording": None,
                              "recordable": False} for i, b, e in programs]}

    # While POST /test/bigguide has the long lineup in (web.app.state.big_guide),
    # the four rows would sit in the middle of it out of order, so they stay off.
    # The flag lives on the app, not the module: a test runs this function alone.
    @web.app.middleware("http")
    async def _add_rows(request, call_next):
        response = await call_next(request)
        qp = request.query_params
        source = (qp.get("source") or "all").strip().lower()
        category = (qp.get("category") or "all").strip().lower()
        vcns = [v.strip() for v in (qp.get("vcns") or "").split(",") if v.strip()]
        if (
            getattr(web.app.state, "big_guide", False)
            or request.url.path != "/api/tv/guide"
            or response.status_code != 200
            or qp.get("tab")
            or qp.get("cursor")
            or qp.get("anchor")
            or (qp.get("vcns") and not set(vcns) & {"50.1", "51.1", "52.1", "53.1"})
            or qp.get("favorites") in ("1", "true", "yes")
            or source != "all"
            or category != "all"
        ):
            return response
        body = b"".join([part async for part in response.body_iterator])
        guide = json.loads(body)
        # Times hang off the first page's start; a later window only cuts them.
        if not vcns or not hasattr(web.app.state, "cursor_now"):
            web.app.state.cursor_now = guide["start"]
        now, m = web.app.state.cursor_now, 60
        lo, hi = (guide["start"], guide["end"]) if vcns else (None, None)
        extra = [row("50.1", [(now - 90 * m, now - 5 * m)], lo, hi),
                 row("51.1", [(now - 30 * m, now + 60 * m), (now + 60 * m, now + 180 * m)], lo, hi),
                 row("52.1", [(now - 30 * m, now + 20 * m), (now + 120 * m, now + 240 * m)], lo, hi),
                 row("53.1", [(now - 30 * m, now + 30 * m), (now + 30 * m, now + 100 * m),
                              (now + 100 * m, now + 200 * m)], lo, hi)]
        if vcns:
            have = {r["channel"]["number"] for r in guide["channels"]}
            extra = [r for r in extra if r["channel"]["number"] in vcns
                     and r["channel"]["number"] not in have]
            guide["channels"] = guide["channels"] + extra
        else:
            rows = guide["channels"]
            at = next((i for i, r in enumerate(rows) if r["channel"]["number"] == "62.1"), len(rows))
            guide["channels"] = rows[:at] + extra + rows[at:]
        headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
        return JSONResponse(guide, status_code=response.status_code, headers=headers)


def _setup_mode1_routes(plex_url: str) -> None:
    """Register Mode 1 test helpers (`/test/plex/*`) using a fake PlexDvr."""
    from fastapi import Request
    from starlette.responses import JSONResponse

    from app import ondemand, plexrec
    from app.plex import Plex
    from app.plexrec import follow, places, rows, switch, tidy
    from tests import teststreams
    from tests.fake_plex_dvr import PlexDvr

    lib = os.environ["COUCHELEPHANT_LIBRARY"]
    stream_dir = os.path.join(SCRATCH, "streams")
    os.makedirs(stream_dir, exist_ok=True)
    dvr = PlexDvr(lib)
    follow.POLL_SECONDS = 0.2
    ondemand.allow()
    with Plex(plex_url, "demo") as p:
        places.learn(p)

    seq = [0]
    mode1_lock = threading.Lock()

    @web.app.middleware("http")
    async def _allow_test_delete(request: Request, call_next):
        if _auto_delete[0] and request.url.path in ("/api/tv/home", "/api/tv/recordings"):
            with db.tx() as c:
                c.execute("UPDATE tv_devices SET allow_delete = 1 WHERE allow_delete = 0")
        return await call_next(request)

    def _next_id(prefix: str) -> str:
        seq[0] += 1
        return f"{prefix}-{seq[0]}"

    def _source_ts(seconds: int, seed: int, clock: bool, breaks: tuple) -> str:
        tag = f"s{seconds}_k{seed}_c{int(clock)}_b{'_'.join(f'{a}-{b}' for a, b in breaks)}.ts"
        path = os.path.join(stream_dir, tag)
        if not os.path.exists(path):
            teststreams.program(path, seconds, seed=seed, clock=clock, breaks=list(breaks))
        return path

    def _parse_ranges(raw: str) -> list[tuple[int, int]]:
        out = []
        for part in (raw or "").split(";"):
            part = part.strip()
            if not part or "," not in part:
                continue
            a, b = part.split(",", 1)
            out.append((int(float(a)), int(float(b))))
        return out

    async def _params(request: Request) -> dict[str, str]:
        data = dict(request.query_params)
        try:
            form = await request.form()
            for k, v in form.items():
                data[k] = str(v)
        except Exception:
            pass
        return data

    def _wait_for(fn, timeout: float = 30.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if fn():
                return True
            time.sleep(0.1)
        return bool(fn())

    @web.app.post("/test/plex/finished")
    def _plex_finished(request: Request, title: str = "Chiefs Game", vcn: str = "9.1",
                       seconds: int = 12, seed: int = 7, section: str = "2",
                       clock: int = 1, position: float = 0.0, grab_id: str = ""):
        with mode1_lock:
            gid = grab_id or _next_id("fin")
            src = _source_ts(seconds, seed, bool(clock), ())
            dvr.start(gid, vcn, title, section=section, seconds=seconds, source=src)
            dvr.grow(gid, seconds)
            dvr.finish(gid, "rename")
            rk = dvr.item_for(gid)
            with Plex(plex_url, "demo") as plex:
                places.learn(plex)
                rows.scan_finished(plex, int(time.time()))
            rec = db.one("SELECT * FROM recordings WHERE plex_rating_key = ?", (rk,))
            if rec and position > 0:
                recorder._set(rec["id"], position=position, watched_at=int(time.time()))
                rec = recorder.get(rec["id"])
        if not rec:
            return JSONResponse({"ok": False, "error": "row not created"}, status_code=500)
        return {"ok": True, "id": rec["id"], "rating_key": rk, "uid": rec["uid"], "title": rec["title"]}

    @web.app.post("/test/plex/start")
    def _plex_start(title: str = "Live Plex Show", vcn: str = "9.1",
                    seconds: int = 90, grow: float = 0.0, seed: int = 21,
                    section: str = "2", clock: int = 1, adbreak: str = "",
                    grab_id: str = ""):
        target_grow = float(seconds) if grow <= 0 else min(float(grow), float(seconds))
        first_grow = max(1.0, target_grow * 0.8)
        breaks = tuple(_parse_ranges(adbreak))
        with mode1_lock:
            gid = grab_id or _next_id("live")
            src = _source_ts(seconds, seed, bool(clock), breaks)
            now = int(time.time())
            dvr.start(gid, vcn, title, section=section, seconds=seconds, source=src)
            dvr.grow(gid, first_grow)
            with Plex(plex_url, "demo") as plex:
                places.learn(plex)
                sync.refresh_grabs(plex)
            rows.from_grabs(now)
            plexrec.tick(now)
            dvr.grow(gid, target_grow)
            plexrec.tick(now + 5)
            rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = ?", (gid,))
            if not rec or not rec["plex_src_path"]:
                return JSONResponse({"ok": False, "error": "grab not located"}, status_code=500)
            dest = recorder.broadcast_path(rec["uid"])
            src_path = rec["plex_src_path"]
            _wait_for(lambda: os.path.exists(dest) and os.path.getsize(dest) >= os.path.getsize(src_path), 30.0)
            _wait_for(lambda: (recorder.tick(int(time.time())) or True)
                      and recorder.view_info(rec["uid"])["segments"] > 0, 30.0)
            if adbreak:
                for a, b in _parse_ranges(adbreak):
                    with db.tx() as c:
                        c.execute("INSERT INTO ad_breaks (recording_id, start_s, end_s, final) VALUES (?, ?, ?, 0)",
                                  (rec["id"], float(a), float(b)))
        return {"ok": True, "id": rec["id"], "grab_id": gid, "uid": rec["uid"], "title": rec["title"]}

    @web.app.post("/test/plex/finish")
    def _plex_finish(how: str = "rename", grab_id: str = "", remove: str = "",
                     hold: int = 0, tidy: int = 0):
        gid = grab_id
        if not gid:
            row = db.one("SELECT plex_grab_id FROM recordings WHERE recorded_by = 'plex' "
                         "AND plex_grab_id IS NOT NULL ORDER BY id DESC LIMIT 1")
            gid = row["plex_grab_id"] if row else ""
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = ?", (gid,))
        if not rec or not gid:
            return JSONResponse({"ok": False, "error": "recording not found"}, status_code=404)
        rec_id = rec["id"]
        with mode1_lock:
            now = int(time.time())
            if how == "cut":
                rem = _parse_ranges(remove or "60,90")
                dvr.finish(gid, "cut", remove=rem)
            elif how == "replace_late":
                rem = _parse_ranges(remove or "60,90")
                dvr.finish(gid, "replace_late", remove=rem)
            else:
                dvr.finish(gid, how)
            with Plex(plex_url, "demo") as plex:
                sync.refresh_grabs(plex)
            plexrec.tick(now)
            _wait_for(lambda: (recorder.tick(now) or True) and not recorder.busy(rec_id), 25.0)
            plexrec.tick(now + 5)
            if how == "cancel":
                pass
            elif how == "delete":
                rows._checked.clear()
                with Plex(plex_url, "demo") as plex:
                    rows.check_gone(plex, now + 10)
            elif hold:
                cur = recorder.get(rec_id)
                if cur and cur["state"] == "finished":
                    switch.hold(cur, "held for test", now + 5)
            else:
                plexrec.tick(now + 140)
                switch.mapper.drain(timeout=60.0)
                if tidy:
                    from app.plexrec import tidy as plex_tidy
                    plex_tidy.tidy(int(time.time()) + 3600)
        cur = recorder.get(rec_id)
        return {
            "ok": True,
            "id": rec_id,
            "rating_key": cur["plex_rating_key"] if cur else None,
            "state": cur["state"] if cur else None,
            "epoch": cur["source_epoch"] if cur else None,
            "position": cur["position"] if cur else None,
            "switch_state": cur["plex_switch_state"] if cur else None,
            "cut_playlist": bool(cur and cur["plex_switch_state"] == "held" and cur["plex_cut_uid"]),
            "plex_gone": cur["plex_gone"] if cur else None,
        }

    @web.app.post("/test/plex/setting")
    async def _plex_setting(request: Request):
        p = await _params(request)
        if "key" in p and "value" in p:
            db.set_setting(p["key"], p["value"])
        for k, v in p.items():
            if k not in ("key", "value"):
                db.set_setting(k, v)
        return {"ok": True}

    @web.app.get("/test/plex/item")
    def _plex_item(rating_key: str):
        return {
            "exists": rating_key in fake_plex.STATE.items,
            "deleted": rating_key in fake_plex.STATE.item_deleted,
        }

    @web.app.post("/test/plex/reset")
    def _plex_reset():
        with mode1_lock:
            switch.mapper.drain(timeout=10.0)
            for r in db.query("SELECT id, uid, plex_cut_uid, plex_copy_state FROM recordings WHERE recorded_by = 'plex'"):
                follow.forget(r["id"])
                if recorder.busy(r["id"]):
                    recorder.stop_follow(r["id"], r["plex_copy_state"] or "off")
                ondemand.forget(r["uid"])
                if r["plex_cut_uid"]:
                    ondemand.forget(r["plex_cut_uid"])
                    shutil.rmtree(recorder.rec_dir(r["plex_cut_uid"]), ignore_errors=True)
                recorder.cancel(r["id"])
            with db.tx() as c:
                c.execute("DELETE FROM ad_breaks")
                c.execute("DELETE FROM recordings WHERE recorded_by = 'plex'")
                c.execute("DELETE FROM plex_grabs")
                c.execute("DELETE FROM plex_hidden")
                c.execute("DELETE FROM notices WHERE code LIKE 'plexrec_%'")
            fake_plex.STATE.grabs.clear()
            fake_plex.STATE.items.clear()
            fake_plex.STATE.positions.clear()
            fake_plex.STATE.item_deleted.clear()
            dvr._src.clear()
            dvr._pos.clear()
            dvr._seconds.clear()
            dvr._truth.clear()
            for sub in ("films", "tv"):
                sub_dir = os.path.join(lib, sub)
                shutil.rmtree(sub_dir, ignore_errors=True)
                os.makedirs(sub_dir, exist_ok=True)
            plexrec._growth._seen.clear()
            follow._growth_seen.clear()
            rows._checked.clear()
            tidy._cut_played.clear()
            ondemand.allow()
            for k, v in {"recorder_default": "plex", "plexrec_list": "1",
                         "plexrec_copy": "1", "plexrec_delete_in_plex": "1",
                         "plexrec_scan_finished": "1", "adskip_live": "1",
                         "adskip_final": "1"}.items():
                db.set_setting(k, v)
            with Plex(plex_url, "demo") as plex:
                places.learn(plex)
        return {"ok": True}


def main():
    import uvicorn
    plex_url, _ = ("", None) if NO_PLEX else fake_plex.start()
    fake_tuner.LINEUP[:] = [(vcn, call) for vcn, (call, _) in demo_guide.CHANNELS.items()]
    fake_tuner.STATE.name = "Living room box"
    tuner_url, _ = fake_tuner.start()
    # A second box, with one tuner held by something else (Plex), and a
    # third that is only started: a test adds it by address.
    _, _, garage = fake_tuner.start_box(device_id="FAKE0002", state=fake_tuner.State(),
                                        total=2, name="Garage box")
    garage.plex_holds = ["5.1"]
    spare_url, _, _ = fake_tuner.start_box(device_id="FAKE0003", state=fake_tuner.State(),
                                           total=2, name="Spare box")
    # Reports go to the fake, reachable from the simulator on its own port.
    fake_firestore.ANY_PROJECT = True
    fs_url, _ = fake_firestore.start("0.0.0.0", FIRESTORE_PORT)
    os.environ["COUCHELEPHANT_REPORT_FIRESTORE_URL"] = fs_url
    print(f"fake Firestore on port {FIRESTORE_PORT}", flush=True)

    db.init()
    if NO_PLEX:
        # No Plex words anywhere: the tuner is a box of its own, the guide a file.
        for k, v in {"dry_run": "0", "auth_mode": "none", "timezone": "America/Chicago",
                     "recorder_encoder": "software", "recorder_default": "couchelephant",
                     "setup_done": "1"}.items():
            db.set_setting(k, v)
        tunerbox.add_typed(tuner_url)
        tunerbox.sync_channels()
        with db.tx() as c:
            c.execute("INSERT INTO guide_sources (kind, name, settings, enabled, added_at) "
                      "VALUES ('xmltv', 'Test guide', ?, 1, ?)",
                      (json.dumps({"location": _xmltv_guide()}), int(time.time())))
        from app import guides
        guides.refresh_all()
        print("no Plex: guide linked,", db.one(
            "SELECT COUNT(*) c FROM channels WHERE guide_channel_id IS NULL")["c"],
            "channel(s) with no guide", flush=True)
    else:
        for k, v in {"plex_url": plex_url, "plex_token": "demo", "dry_run": "0",
                     "auth_mode": "none", "timezone": "America/Chicago",
                     "tuner_url": tuner_url, "recorder_encoder": "software"}.items():
            db.set_setting(k, v)
        tunerbox.add_typed(garage.url)
        if TEST_MODE1:
            lib = os.environ["COUCHELEPHANT_LIBRARY"]
            for sub in ("films", "tv"):
                os.makedirs(os.path.join(lib, sub), exist_ok=True)
            for k, v in {"recorder_default": "plex", "recorder_shows_section": "2",
                         "recorder_movies_section": "1", "plexrec_list": "1",
                         "plexrec_copy": "1", "plexrec_delete_in_plex": "1",
                         "plexrec_scan_finished": "1", "adskip_live": "1",
                         "adskip_final": "1"}.items():
                db.set_setting(k, v)
    if AWAY:
        db.set_setting("away_mode", "1")
        pin = tls.ensure_own().fingerprint

        @web.app.get("/test/pin")
        def _pin():
            return {"fp": pin}
        print("away mode on, key fingerprint", pin, flush=True)

        # Test only: counts the requests that carried the device key, so a
        # test can say the key never reached an address it must not.
        keys_seen = []
        resets = []
        requests_seen = []

        @web.app.middleware("http")
        async def _watch_key(request, call_next):
            auth = request.headers.get("authorization")
            if auth and not request.url.path.startswith("/test/"):
                # The Top Shelf extension asks for the home row by itself, with
                # the key, to the origin it keeps. That is allowed, so the key
                # count skips it. requests_seen keeps it, so a test still sees
                # the key going to an address it must not.
                ua = request.headers.get("user-agent", "")
                if "topshelf" not in ua.lower():
                    keys_seen.append((request.url.scheme, request.url.path, time.time()))
                requests_seen.append({"port": request.url.port, "path": request.url.path,
                                      "key": hashlib.sha256(auth.encode()).hexdigest()[:8]})
            return await call_next(request)

        @web.app.get("/test/requests")
        def _requests(reset: int = 0):
            seen = list(requests_seen)
            if reset:
                requests_seen.clear()
            return {"requests": seen}

        @web.app.get("/test/keyseen")
        def _keyseen(reset: int = 0):
            seen = list(keys_seen)
            now = time.time()
            if reset:
                keys_seen.clear()
                resets.append(now)
            # The last few, each with how long ago it came, so a failure says
            # whether it was late from an earlier test or new.
            return {"count": len(seen),
                    "paths": [f"{s} {p} {now - t:.1f}s ago" for s, p, t in seen[-5:]],
                    "reset": f"{now - resets[-1]:.1f}s ago" if resets else "never"}
    if not NO_PLEX:
        _cursor_rows()
        ok, detail = sync.full_sync()
        if not ok:
            raise SystemExit(f"the demo guide would not sync: {detail}")
        print("guide:", detail, flush=True)
        demo_world.add_news()
        # A team the guide knows and nothing is on for (off-season), for the
        # sports pass with no games.
        with db.tx() as c:
            c.execute("INSERT OR REPLACE INTO teams (id, name, league, in_guide, last_seen, "
                      "updated_at) VALUES (9101, 'Miami Marlins', 'MLB', 1, ?, ?)",
                      (int(time.time()), int(time.time())))

    @web.app.post("/test/delete-permission")
    def _delete_permission(auto: int = 1):
        """Test only: auto=0 turns the test server's habit of letting every
        device delete off, and takes the permission from every device, so a
        test can turn it on from the app. auto=1 puts the habit back."""
        _auto_delete[0] = bool(auto)
        if not auto:
            with db.tx() as c:
                c.execute("UPDATE tv_devices SET allow_delete = 0")
        return {"ok": True, "auto": bool(auto)}

    @web.app.get("/test/reports")
    def _reports():
        """Test only: every report the fake Firestore took, oldest first."""
        st = fake_firestore.STATE
        return {"reports": [{"id": k, "source": v["source"]["stringValue"],
                             "size": int(v["size"]["integerValue"]),
                             "appVersion": v["appVersion"]["stringValue"],
                             "sealed": v["sealed"]["bytesValue"],
                             "appCheck": st.appcheck.get(k)}
                            for k, v in st.docs.items()]}

    @web.app.post("/test/reports/reset")
    def _reports_reset():
        fake_firestore.STATE.reset()
        return {"ok": True}

    @web.app.post("/test/seed-pass")
    def _seed_pass(title: str, n: int = 3, lost: int = 0, section: str = "tv"):
        """Test only: a season pass with n bookings of ours ahead, from airings
        later in the demo week. With lost=1 the pass is deleted straight away,
        which leaves the bookings behind as the owner found them."""
        return demo_world.seed_pass(title, n, lost, section)

    @web.app.post("/test/seed-recording")
    def _seed_recording(title: str, gaps: int = 0):
        """Test only: a finished recording with this title, so a search for a
        recording has one whatever earlier tests deleted. It is two days old, so it is not in
        today's calendar, where the first item is the recording under way.
        With gaps=1 it carries one 12 second hole at 1:04:10, so the card shows its note."""
        now = int(time.time())
        with db.tx() as c:
            # One seeded recording at a time, so tests do not pile them up.
            c.execute("DELETE FROM recordings WHERE uid = ?", ("5eed" * 8,))
            c.execute("""INSERT INTO recordings (uid, kind, state, title, show_title, section,
                             channel_vcn, channel_title, begins_at, ends_at, gaps)
                         VALUES (?, 'recording', 'finished', ?, ?, 'shows', '9.1', ?, ?, ?, ?)""",
                      ("5eed" * 8, title, title, demo_guide.CHANNELS["9.1"][1],
                       now - 172800, now - 169200,
                       '[{"at": 3850, "seconds": 12}]' if gaps else None))
        return {"ok": True}

    @web.app.post("/test/seed-aged-out")
    def _seed_aged_out(title: str, ago: int = 7200):
        """Test only: a finished recording whose broadcast has left the guide,
        as every recording's does a while after it airs. Its airing id names
        nothing, so opening the guide entry for it says "That broadcast is no
        longer in the guide." It began `ago` seconds ago and ran an hour, so
        by default it is the first of what already aired in the Agenda.
        It was left ten minutes in, so opening it asks where to start.
        One per title; returns the recording's id."""
        now = int(time.time())
        uid = hashlib.md5(("aged-" + title).encode()).hexdigest()
        begins = now - ago
        with db.tx() as c:
            c.execute("DELETE FROM recordings WHERE uid = ?", (uid,))
            cur = c.execute("""INSERT INTO recordings (uid, kind, state, title, show_title, section,
                                   channel_vcn, channel_title, begins_at, ends_at, airing_id,
                                   position)
                               VALUES (?, 'recording', 'finished', ?, ?, 'shows', '9.1', ?, ?, ?, ?, 600)""",
                            (uid, title, title, demo_guide.CHANNELS["9.1"][1],
                             begins, begins + 3600, "aged-out-" + uid[:8]))
        return {"ok": True, "id": cur.lastrowid, "begins_at": begins}

    from fastapi import Form

    @web.app.post("/test/seed-many")
    def _seed_many(n: int = 5000):
        """Test only: n finished recordings across 300 shows, three days old
        and older, one minute apart, every third one watched, for the
        Recordings tab at thousands. n=0 takes them all out again."""
        now = int(time.time())
        with db.tx() as c:
            c.execute("DELETE FROM recordings WHERE uid LIKE 'many-%'")
            for i in range(max(0, min(n, 20000))):
                begins = now - 3 * 86400 - i * 60
                c.execute("""INSERT INTO recordings (uid, kind, state, title, show_title, section,
                                 ptype, channel_vcn, channel_title, begins_at, ends_at, bytes,
                                 watched_through_at)
                             VALUES (?, 'recording', 'finished', ?, ?, ?, ?, '9.1', ?, ?, ?, 5, ?)""",
                          (f"many-{i:05d}", f"Bulk Episode {i:04d}", f"Bulk Show {i % 300:03d}",
                           "sports" if i % 10 == 0 else "shows",
                           "movie" if i % 7 == 0 else "episode",
                           demo_guide.CHANNELS["9.1"][1], begins, begins + 1800,
                           begins + 1800 if i % 3 == 0 else None))
        return {"ok": True, "n": n}

    @web.app.post("/test/seed-list")
    def _seed_list(rows: str = Form("[]")):
        """Test only: finished recordings as given, replacing the last list.
        `rows` is JSON: [{show, title, ago, watched, section, ptype, vcn,
        channel, position, genres, iptv, fav}], `ago` in seconds before now.
        `genres` is a list of raw genre words. `vcn` starting "ft-" makes that
        channel: `iptv` (a group title, "" for none) puts it on the test
        playlist, else it is an antenna channel; `fav` stars it. An empty list
        clears them all."""
        now = int(time.time())
        ids = []
        rows_in = json.loads(rows or "[]")
        with db.tx() as c:
            c.execute("DELETE FROM recordings WHERE uid LIKE 'list-%'")
            c.execute("DELETE FROM channels WHERE vcn LIKE 'ft-%'")
            c.execute("DELETE FROM playlists WHERE id = 98")
            if any("iptv" in r for r in rows_in):
                c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES "
                          "(98, 'Test list', 'http://127.0.0.1:9/list.m3u', 1)")
            for r in rows_in:
                v = r.get("vcn", "")
                if not v.startswith("ft-"):
                    continue
                m3u = "iptv" in r
                c.execute("INSERT OR REPLACE INTO channels (vcn, title, source_kind, playlist_id, "
                          "group_title, is_favorite) VALUES (?, ?, ?, ?, ?, ?)",
                          (v, r.get("channel", v), "m3u" if m3u else "antenna",
                           98 if m3u else None, r.get("iptv") or None, 1 if r.get("fav") else 0))
            for i, r in enumerate(rows_in):
                begins = now - int(r.get("ago", 3600))
                cur = c.execute("""INSERT INTO recordings (uid, kind, state, title, show_title,
                                       section, ptype, channel_vcn, channel_title, begins_at,
                                       ends_at, bytes, watched_through_at, position, genres)
                                   VALUES (?, 'recording', 'finished', ?, ?, ?, ?, ?, ?, ?, ?, 5, ?, ?, ?)""",
                                (f"list-{i:04d}", r.get("title", ""), r.get("show", ""),
                                 r.get("section", "shows"), r.get("ptype", "episode"),
                                 r.get("vcn", "9.1"),
                                 r.get("channel", demo_guide.CHANNELS["9.1"][1]),
                                 begins, begins + 1800, begins + 1800 if r.get("watched") else None,
                                 int(r.get("position", 0)),
                                 json.dumps(r["genres"]) if r.get("genres") else None))
                ids.append(cur.lastrowid)
        return {"ok": True, "ids": ids}

    @web.app.post("/test/disk")
    def _disk(total_gb: int = 0, free_gb: int = 0):
        """Test only: the recordings disk says it has this much, for the
        storage bar (only what the bar and Settings, Storage read; the
        recorder still sees the real disk). total_gb=0 puts the real one back."""
        from app.routes import settings as settings_routes
        if not hasattr(settings_routes, "_real_space"):
            settings_routes._real_space = settings_routes._space
        if total_gb <= 0:
            settings_routes._space = settings_routes._real_space
        else:
            gb = 1024 ** 3
            free = free_gb * gb
            settings_routes._space = lambda path: {
                "free": free, "total": total_gb * gb,
                "low": free < settings_routes.LOW_SPACE_BYTES}
        return {"ok": True}

    _long_seed = [0]

    @web.app.post("/test/seed-long")
    def _seed_long(title: str = "Long Game", seconds: int = 240, position: int = 200,
                   delay: int = 30, adbreak: str = "",
                   ondemand: int = 0):
        """Test only: a finished recording of `seconds` that has been left at
        `position`, whose viewing copy is being made again, as a tidied-away
        one is on demand: for `delay` seconds the copy holds only its first 30
        seconds and no end tag, then the rest appears. `adbreak` "a,b" adds a break. `ondemand=1` makes it a recording in Plex with no
        viewing copy at all: its stream lists every segment and makes each when asked. A jump to a later place
        before then has nowhere to land. Returns the recording's id."""
        import subprocess
        uid = "10ad" * 8
        vdir = recorder.view_dir(uid)
        if ondemand:
            # One file per length: a later seed may ask for a longer one.
            plex_file = os.path.join(SCRATCH, f"long-{seconds}.ts")
            from app import ondemand
            if not os.path.exists(plex_file):
                subprocess.run([recorder.FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                                "testsrc=size=320x180:rate=15", "-f", "lavfi", "-i",
                                "sine=frequency=440", "-t", str(seconds), "-c:v", "mpeg2video",
                                "-c:a", "mp2", "-f", "mpegts", plex_file], check=True)
            now = int(time.time())
            with db.tx() as c:
                c.execute("DELETE FROM recordings WHERE uid = ?", (uid,))
            # After the file is made, which can take a minute: until the row is
            # gone the server still works on the last seed's copy.
            ondemand.forget(uid)
            shutil.rmtree(recorder.rec_dir(uid), ignore_errors=True)
            with db.tx() as c:
                cur = c.execute("""INSERT INTO recordings (uid, kind, state, title, show_title,
                                       section, channel_vcn, channel_title, begins_at, ends_at,
                                       position, plex_path, moved_at)
                                   VALUES (?, 'recording', 'in_plex', ?, ?, 'shows', '9.1', ?, ?, ?, ?, ?, ?)""",
                                (uid, title, title, demo_guide.CHANNELS["9.1"][1],
                                 now - 172800, now - 172800 + seconds, position, plex_file, now - 86400))
                if adbreak:
                    a, b = (float(x) for x in adbreak.split(","))
                    c.execute("INSERT INTO ad_breaks (recording_id, start_s, end_s, final) "
                              "VALUES (?, ?, ?, 1)", (cur.lastrowid, a, b))
                    c.execute("UPDATE recordings SET ads_final = 1 WHERE id = ?", (cur.lastrowid,))
            return {"ok": True, "id": cur.lastrowid}
        src = os.path.join(vdir, "full.m3u8")
        # Made once (it takes a few seconds), then reused by every seed.
        if not os.path.exists(src) or f"seg{seconds // 6 - 1:05d}.ts" not in open(src).read():
            shutil.rmtree(vdir, ignore_errors=True)
            os.makedirs(vdir)
            subprocess.run([recorder.FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                            "testsrc=size=160x90:rate=10", "-f", "lavfi", "-i",
                            "sine=frequency=440", "-t", str(seconds), "-c:v", "libx264",
                            "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "30",
                            "-c:a", "aac", "-f", "hls", "-hls_time", "6",
                            "-hls_playlist_type", "event",
                            "-hls_segment_filename", os.path.join(vdir, "seg%05d.ts"),
                            src], check=True)
        full = open(src, encoding="utf-8").read()
        # The first five segments (30 s), without the end tag.
        short, kept = [], 0
        for line in full.splitlines():
            if line.startswith("#EXTINF:"):
                kept += 1
            if kept > 5 or line.startswith("#EXT-X-ENDLIST"):
                break
            short.append(line)
        index = os.path.join(vdir, "index.m3u8")
        open(index, "w", encoding="utf-8").write("\n".join(short) + "\n")

        _long_seed[0] += 1
        mine = _long_seed[0]

        def _grow():
            time.sleep(delay)
            # An earlier seed's timer must not grow a later seed's copy.
            if _long_seed[0] == mine:
                shutil.copyfile(src, index)
        threading.Thread(target=_grow, daemon=True).start()
        now = int(time.time())
        with db.tx() as c:
            c.execute("DELETE FROM recordings WHERE uid = ?", (uid,))
            cur = c.execute("""INSERT INTO recordings (uid, kind, state, title, show_title, section,
                                   channel_vcn, channel_title, begins_at, ends_at, position)
                               VALUES (?, 'recording', 'finished', ?, ?, 'shows', '9.1', ?, ?, ?, ?)""",
                            (uid, title, title, demo_guide.CHANNELS["9.1"][1],
                             now - 172800, now - 172800 + seconds, position))
            if adbreak:
                a, b = (float(x) for x in adbreak.split(","))
                c.execute("INSERT INTO ad_breaks (recording_id, start_s, end_s, final) "
                          "VALUES (?, ?, ?, 1)", (cur.lastrowid, a, b))
                c.execute("UPDATE recordings SET ads_final = 1 WHERE id = ?", (cur.lastrowid,))
        return {"ok": True, "id": cur.lastrowid}

    from app.routes import passes as _pass_routes
    @web.app.get("/test/boxes")
    def _boxes():
        """Test only: the garage box's address (to add as a typed one) and
        the spare box's, which a test adds by hand."""
        return {"garage": garage.url, "spare": spare_url}

    @web.app.post("/test/boxes/reset")
    def _boxes_reset():
        """Test only: take the spare box out again."""
        for b in tunerbox.rows():
            if b["address"] == spare_url:
                tunerbox.remove(b["id"])
        return {"ok": True}

    _real_tuner_total = _pass_routes._tuner_total

    @web.app.post("/test/tuners")
    def _tuners(n: int = 0):
        """Test only: say the tuner has n tuners, so a pass that books two
        channels at once is over them. 0 puts the real count back."""
        _pass_routes._tuner_total = (lambda: n) if n else _real_tuner_total
        return {"ok": True, "tuners": n or _real_tuner_total()}

    @web.app.post("/test/tuner_stall")
    def _tuner_stall(seconds: int = 12):
        """Test only: the fake tuner sends nothing for this many seconds
        (1 to 60), then carries on."""
        n = max(1, min(60, seconds))
        fake_tuner.STATE.stall_until = time.time() + n
        return {"ok": True, "seconds": n}

    from app import plextv as _plextv
    plex_email = {"v": ""}

    @web.app.post("/test/plexemail")
    def _plexemail(v: str = ""):
        """Test only: the email plex.tv would give for the account, for the
        report screen's prefill. Empty means plex.tv gives none."""
        plex_email["v"] = v
        return {"ok": True}

    _plextv.account_email = lambda token: plex_email["v"] or None

    @web.app.get("/test/pass-state")
    def _pass_state(title: str):
        """Test only: is there a pass for this title, and how many of its
        bookings are still set."""
        return {"pass": bool(db.one("SELECT 1 FROM passes WHERE series_title = ?", (title,))),
                "scheduled": db.one("SELECT COUNT(*) c FROM recordings WHERE show_title = ? "
                                    "AND state = 'scheduled'", (title,))["c"]}

    # Multiview: a box of its own with 4 tuners, so a test counts from 4 free
    # whatever the rest of the house is doing. Reset turns the other boxes
    # off and this one on; restore puts the house back for the other suites.
    mv_url, _, multi = fake_tuner.start_box(device_id="FAKE0004", state=fake_tuner.State(),
                                            total=4, name="Multiview box")
    made_now: list[int] = []
    startup_rec_ids: set[int] = set()

    def _mv_box():
        return next((b for b in tunerbox.rows() if b["address"] == mv_url), None)

    def _end_every_live():
        with recorder._lock:
            for rec in db.query("SELECT * FROM recordings WHERE kind = 'live' "
                                "AND live_source IS NULL"):
                if recorder.get(rec["id"]):
                    recorder._end_live(recorder.get(rec["id"]), force=True)
            for rec in db.query("SELECT * FROM recordings WHERE kind = 'live'"):
                recorder._end_live(rec, force=True)
        for rec_id in made_now:
            recorder.cancel(rec_id)
        made_now.clear()
        for rec in db.query("SELECT id FROM recordings WHERE kind = 'recording' "
                            "AND state IN ('scheduled', 'recording')"):
            if rec["id"] not in startup_rec_ids:
                recorder.cancel(rec["id"])

    @web.app.post("/test/multiview/reset")
    def _mv_reset():
        """Test only: every live session ended, the multiview box (4 tuners,
        the demo lineup) the only one on, nothing held, no limit on copies."""
        _end_every_live()
        multi.total = 4
        multi.plex_holds = []
        if not _mv_box():
            tunerbox.add_typed(mv_url)
        for b in tunerbox.rows():
            tunerbox.set_enabled(b["id"], b["address"] == mv_url)
        for b in tunerbox.rows():
            if b["address"] == spare_url:
                tunerbox.remove(b["id"])
        db.set_setting("live_copies_max", "0")
        with db.tx() as c:
            c.execute("DELETE FROM multiview_layouts")
        web.app.state.old_server = False
        web.app.state.no_scrub = False
        _iptv_groups_off()
        _ending_soon_off()
        _no_guide_off()
        # The box frees a tuner when its reader hangs up; wait for all 4.
        for _ in range(50):
            if len(multi.live) == 0 and _free() == 4:
                break
            time.sleep(0.1)
        return {"ok": True, "free": _free(), "total": _total()}

    def _forget_lineups():
        # The app keeps a box's lineup ten minutes; the new one must show now.
        with tunerbox._lock:
            tunerbox._lineups.clear()

    def _demo_lineup_saved():
        return [(vcn, call) for vcn, (call, _) in demo_guide.CHANNELS.items()]

    @web.app.post("/test/bigguide")
    def _bigguide_on(n: int = 2000):
        """Test only: a long lineup (n channels, programs of uneven length) in
        place of the demo one, so the guide pages and evicts. Off puts it back."""
        from tests import fake_bigguide
        with db.tx() as c:
            fake_bigguide.install(c, max(1, min(n, 4000)))
            big = fake_bigguide.numbers(c)
        # The living room box can tune them too, so a test can watch one.
        fake_tuner.LINEUP[:] = _demo_lineup_saved() + [(v, "BG" + v.replace(".", "")) for v in big]
        _forget_lineups()
        web.app.state.big_guide = True
        return {"ok": True, "n": n}

    @web.app.get("/test/bigguide")
    def _bigguide_numbers():
        """Test only: the long lineup's channel numbers, in lineup order."""
        from tests import fake_bigguide
        with db.tx() as c:
            return {"numbers": fake_bigguide.numbers(c)}

    @web.app.post("/test/bigguide/off")
    def _bigguide_off():
        """Test only: the demo lineup back."""
        from tests import fake_bigguide
        with db.tx() as c:
            fake_bigguide.uninstall(c)
        fake_tuner.LINEUP[:] = _demo_lineup_saved()
        _forget_lineups()
        web.app.state.big_guide = False
        return {"ok": True}

    def _iptv_groups_off():
        from app.guides import index as guide_index
        with db.tx() as c:
            c.execute("DELETE FROM airings WHERE id LIKE 'tg-%'")
            c.execute("DELETE FROM programs WHERE guid LIKE 'tg-%'")
            c.execute(
                "DELETE FROM channels WHERE playlist_id = 99 "
                "OR vcn IN (SELECT vcn FROM playlist_channels WHERE playlist_id = 99)"
            )
            c.execute("DELETE FROM playlist_channels WHERE playlist_id = 99")
            c.execute("DELETE FROM playlists WHERE id = 99")
            guide_index.rebuild_channels_fts(c)
            guide_index.rebuild_programs_fts(c)
        guide_index.bump_meta_version()

    @web.app.post("/test/iptv_groups")
    def _iptv_groups_on(n: int = 260):
        """Test only: seed n distinct IPTV groups (>250 sets groups_truncated)."""
        from app.guides import index as guide_index
        count = max(1, min(n, 1000))
        now = int(time.time()) // 1800 * 1800
        _iptv_groups_off()
        with db.tx() as c:
            c.execute(
                "INSERT INTO playlists (id, name, location, enabled) VALUES "
                "(99, 'Test IPTV', 'http://127.0.0.1:9/test.m3u', 1)"
            )
            c.execute(
                "INSERT INTO programs (guid, title, type, updated_at) "
                "VALUES ('tg-prog', 'Test IPTV Show', 'episode', ?)",
                (now,),
            )
            ch_rows = []
            pc_rows = []
            air_rows = []
            vcns = []
            for i in range(1, count + 1):
                vcn = str(3000 + i)
                grp = f"IPTV Group {i:03d}"
                call = f"TG{i:03d}"
                title = f"Test IPTV {i:03d}"
                vcns.append(vcn)
                ch_rows.append((vcn, call, title, "m3u", "m3u", 99, grp, 1, 1, 0, 3000 + i, 0, now))
                pc_rows.append((99, f"tg-{i}", title, grp, f"http://127.0.0.1:9/s/{i}", vcn))
                air_rows.append((f"tg-air-{i}", "tg-prog", vcn, call, title, now - 600, now + 7200, now))
            c.executemany(
                "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
                "group_title, active, shown, is_favorite, vcn_major, vcn_minor, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ch_rows,
            )
            c.executemany(
                "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
                "VALUES (?,?,?,?,?,?,1)",
                pc_rows,
            )
            c.executemany(
                "INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign, channel_title, "
                "begins_at, ends_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                air_rows,
            )
            guide_index.sync_channel_metadata(c, vcns)
            guide_index.rebuild_channels_fts(c)
            guide_index.rebuild_programs_fts(c)
        guide_index.bump_meta_version()
        return {"ok": True, "n": count, "truncated": count > 250}

    @web.app.post("/test/iptv_groups/off")
    def _iptv_groups_off_route():
        """Test only: remove seeded IPTV groups."""
        _iptv_groups_off()
        return {"ok": True}

    def _ending_soon_off():
        saved = getattr(web.app.state, "ending_soon_saved", None)
        with db.tx() as c:
            c.execute("DELETE FROM airings WHERE id = 'test-ending-soon'")
            c.execute("DELETE FROM programs WHERE guid = 'test-ending-soon-prog'")
            if saved:
                for row_id, b, e in saved:
                    c.execute(
                        "UPDATE airings SET begins_at = ?, ends_at = ? WHERE id = ?",
                        (b, e, row_id),
                    )
        web.app.state.ending_soon_saved = None

    @web.app.post("/test/ending_soon")
    def _ending_soon(vcn: str = "2.1", seconds: int = 30, minutes: int = 0):
        """Test only: seed a live airing on vcn that ends in `seconds` so tests
        can wait past ends_at while it remains in the loaded guide window."""
        _ending_soon_off()
        now = int(time.time())
        span = max(5, min(int(seconds), 120))
        begins_at = now - 1800
        if minutes > 0:
            # A long airing that began five minutes ago: the live scrub bar's
            # window has room both sides of where a fresh tune starts.
            span = minutes * 60
            begins_at = now - 300
        ends_at = now + span
        with db.tx() as c:
            ch = c.execute(
                "SELECT call_sign, title FROM channels WHERE vcn = ?",
                (vcn,),
            ).fetchone()
            if not ch:
                return JSONResponse({"ok": False, "error": f"Unknown channel {vcn}"}, status_code=404)
            overlap = c.execute(
                "SELECT id, begins_at, ends_at FROM airings "
                "WHERE channel_vcn = ? AND ends_at > ? AND begins_at < ?",
                (vcn, begins_at, ends_at),
            ).fetchall()
            saved = [(r["id"], r["begins_at"], r["ends_at"]) for r in overlap]
            for r in overlap:
                if r["ends_at"] > ends_at:
                    c.execute(
                        "UPDATE airings SET begins_at = ? WHERE id = ?",
                        (ends_at, r["id"]),
                    )
                else:
                    c.execute(
                        "UPDATE airings SET begins_at = ?, ends_at = ? WHERE id = ?",
                        (r["begins_at"] + 30 * 86400, r["ends_at"] + 30 * 86400, r["id"]),
                    )
            c.execute(
                "INSERT OR REPLACE INTO programs (guid, title, type, updated_at) "
                "VALUES ('test-ending-soon-prog', 'Ending Soon Show', 'episode', ?)",
                (now,),
            )
            c.execute(
                "INSERT INTO airings "
                "(id, program_guid, channel_vcn, channel_call_sign, channel_title, "
                "begins_at, ends_at, premiere, drm, genre_mask, updated_at) "
                "VALUES ('test-ending-soon', 'test-ending-soon-prog', ?, ?, ?, ?, ?, 0, 0, 0, ?)",
                (vcn, ch["call_sign"], ch["title"], begins_at, ends_at, now),
            )
        web.app.state.ending_soon_saved = saved
        return {"ok": True, "airing_id": "test-ending-soon", "vcn": vcn,
                "begins_at": begins_at, "ends_at": ends_at}

    @web.app.post("/test/ending_soon/off")
    def _ending_soon_off_route():
        """Test only: remove the ending-soon airing and restore original airings."""
        _ending_soon_off()
        return {"ok": True}

    def _no_guide_off():
        saved = getattr(web.app.state, "no_guide_saved", None)
        if saved:
            with db.tx() as c:
                for row_id, b, e in saved:
                    c.execute(
                        "UPDATE airings SET begins_at = ?, ends_at = ? WHERE id = ?",
                        (b, e, row_id),
                    )
        web.app.state.no_guide_saved = None
        _bare_off()

    BARE_VCN = "77.1"

    # The demo box carries no playlist channel, and a playlist box would take
    # every other channel off the lineup. A booking later only asks that some
    # tuner could carry it, so that one answer is given here.
    from app import tuner as _tuner
    _real_check = _tuner.check

    def _check(vcn, later=False):
        if str(vcn) == BARE_VCN and later:
            return None
        return _real_check(vcn, later)

    _tuner.check = _check

    def _bare_off():
        from app.guides import index as guide_index
        with db.tx() as c:
            c.execute("DELETE FROM channels WHERE vcn = ?", (BARE_VCN,))
            c.execute("DELETE FROM playlist_channels WHERE playlist_id = 98")
            c.execute("DELETE FROM playlists WHERE id = 98")
            c.execute("DELETE FROM recordings WHERE channel_vcn = ?", (BARE_VCN,))
            guide_index.rebuild_channels_fts(c)
        guide_index.bump_meta_version()

    @web.app.post("/test/bare_channel")
    def _bare_on():
        """Test only: a playlist channel with no guide at all, so the server
        really calls it No guide (the channel on the Plex house is Plex's)
        and Record by time is offered. /test/no_guide/off removes it."""
        from app.guides import index as guide_index
        _bare_off()
        now = int(time.time())
        with db.tx() as c:
            c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES "
                      "(98, 'Test bare', 'http://127.0.0.1:9/bare.m3u', 1)")
            c.execute("INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
                      "group_title, active, shown, is_favorite, vcn_major, vcn_minor, updated_at) "
                      "VALUES (?, 'BARE', 'No guide test', 'm3u', 'm3u', 98, 'Bare', 1, 1, 0, 77, 1, ?)",
                      (BARE_VCN, now))
            c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
                      "VALUES (98, 'bare-1', 'No guide test', 'Bare', 'http://127.0.0.1:9/s/bare', ?, 1)",
                      (BARE_VCN,))
            guide_index.sync_channel_metadata(c, [BARE_VCN])
            guide_index.rebuild_channels_fts(c)
        guide_index.bump_meta_version()
        return {"ok": True, "vcn": BARE_VCN}

    @web.app.post("/test/no_guide")
    def _no_guide(vcn: str = NO_GUIDE_VCN):
        """Test only: temporarily move current airings on vcn out of now."""
        _no_guide_off()
        now = int(time.time())
        with db.tx() as c:
            rows = c.execute(
                "SELECT id, begins_at, ends_at FROM airings "
                "WHERE channel_vcn = ? AND begins_at <= ? AND ends_at > ?",
                (vcn, now, now),
            ).fetchall()
            saved = [(r["id"], r["begins_at"], r["ends_at"]) for r in rows]
            for r in rows:
                c.execute(
                    "UPDATE airings SET begins_at = ?, ends_at = ? WHERE id = ?",
                    (r["begins_at"] + 30 * 86400, r["ends_at"] + 30 * 86400, r["id"]),
                )
        web.app.state.no_guide_saved = saved
        return {"ok": True, "vcn": vcn, "moved": len(saved)}

    @web.app.post("/test/no_guide/off")
    def _no_guide_off_route():
        """Test only: restore airings moved by /test/no_guide."""
        _no_guide_off()
        return {"ok": True}

    @web.app.post("/test/multiview/restore")
    def _mv_restore():
        """Test only: the house as it was for the other suites."""
        _end_every_live()
        multi.plex_holds = []
        for b in tunerbox.rows():
            tunerbox.set_enabled(b["id"], b["address"] != mv_url)
        db.set_setting("live_copies_max", "0")
        web.app.state.old_server = False
        web.app.state.no_scrub = False
        _iptv_groups_off()
        _ending_soon_off()
        _no_guide_off()
        return {"ok": True}

    def _free():
        tunerbox.forget_statuses()
        try:
            return recorder.tuner.free()
        except Exception:
            return 0

    def _total():
        return recorder.tuner.total()

    @web.app.get("/test/live")
    def _live():
        """Test only: every live session, and the free and total count."""
        rows = db.query("SELECT * FROM recordings WHERE kind = 'live' ORDER BY id")
        recs = db.query("SELECT * FROM recordings WHERE kind = 'recording' "
                        "AND state = 'recording' ORDER BY id")
        return {"sessions": [{"id": str(r["id"]), "vcn": r["channel_vcn"],
                              "height": r["live_height"],
                              "source": str(r["live_source"]) if r["live_source"] else None,
                              "kind": r["kind"], "kept": r["id"] in recorder._kept,
                              "paused": recorder._live_paused.get(r["id"])}
                             for r in rows],
                "recordings": [{"id": str(r["id"]), "vcn": r["channel_vcn"],
                                "state": r["state"], "title": r["title"]} for r in recs],
                "free": _free(), "total": _total()}

    @web.app.post("/test/hold")
    def _hold(vcn: str):
        """Test only: another app (Plex) takes a tuner of the multiview box."""
        multi.plex_holds.append(vcn)
        return {"ok": True, "free": _free()}

    @web.app.post("/test/record_now")
    def _record_now(vcn: str, title: str = "Chiefs at Bills", adbreak: str = ""):
        """Test only: a recording of this channel from now for 30 minutes.
        `adbreak` "a,b" gives it an ad break from second a to second b."""
        now = int(time.time())
        rec_id = recorder.book_by_time(vcn, now, now + 1800, title)
        made_now.append(rec_id)
        if adbreak:
            a, b = (float(x) for x in adbreak.split(","))
            with db.tx() as c:
                c.execute("INSERT INTO ad_breaks (recording_id, start_s, end_s, final) "
                          "VALUES (?, ?, ?, 0)", (rec_id, a, b))
        # Recording, not just booked: the row turns "recording" a tick after
        # the tuner's first bytes, and a live tune joins only then.
        end = time.time() + 10
        state = None
        while time.time() < end:
            recorder.tick()
            row = recorder.get(rec_id)
            state = row["state"] if row is not None else None
            if state == "recording":
                return {"ok": True, "id": str(rec_id)}
            time.sleep(0.1)
        # Never got there: fail loudly, not a quiet "ok" the test trips over later.
        from starlette.responses import JSONResponse
        return JSONResponse({"ok": False, "id": str(rec_id),
                             "error": f"recording {rec_id} is {state}, not recording, after 10 s"},
                            status_code=500)

    @web.app.post("/test/end")
    def _end(id: int, why: str = ""):
        """Test only: the server ends a live session, with that reason (empty:
        none kept, as after a restart)."""
        rec = recorder.get(id)
        if rec:
            with recorder._lock:
                recorder._end_live(rec, why or None, force=True)
        return {"ok": bool(rec)}

    @web.app.post("/test/feeds")
    def _feeds(n: int = 0):
        """Test only: the most live copies the server makes at once."""
        db.set_setting("live_copies_max", str(n))
        return {"ok": True}

    from fastapi import Form
    from starlette.responses import JSONResponse, Response

    @web.app.middleware("http")
    async def _old_server_gate(request, call_next):
        path = request.scope.get("path", "")
        if getattr(web.app.state, "old_server", False):
            if (
                path == "/api/tv/multiview/layouts"
                or path.startswith("/api/tv/multiview/layouts/")
                or (path.startswith("/api/tv/live/") and path.endswith("/record"))
            ):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            if path == "/api/tv/live/cancel":
                # 1.5.61 read it as a start of channel "cancel".
                return JSONResponse({"ok": False, "error": "No tuner carries channel cancel."},
                                    status_code=400)
        if (getattr(web.app.state, "no_scrub", False) and path.startswith("/api/tv/recordings/")
                and path.endswith("/now")):
            out = await call_next(request)
            body = b"".join([chunk async for chunk in out.body_iterator])
            try:
                data = json.loads(body)
            except ValueError:
                return Response(body, status_code=out.status_code, media_type="application/json")
            if isinstance(data, dict):
                data.pop("scrub", None)
            return JSONResponse(data, status_code=out.status_code)
        slow = getattr(web.app.state, "slow_start", 0)
        if (slow and request.method == "POST" and path.startswith("/api/tv/live/")
                and path.count("/") == 4 and path != "/api/tv/live/cancel"):
            # The session is made; the answer comes late, as a slow tune's does.
            out = await call_next(request)
            await asyncio.sleep(slow)
            return out
        return await call_next(request)

    @web.app.middleware("http")
    async def _live_log(request, call_next):
        """What was asked about live sessions, when and for how long, in the
        container's log: a test that finds one left over can be explained."""
        path = request.url.path
        if request.method != "POST" or not path.startswith("/api/tv/live/"):
            return await call_next(request)
        t0 = time.time()
        out = await call_next(request)
        print(f"LIVE {time.strftime('%H:%M:%S', time.gmtime(t0))}.{int(t0 % 1 * 1000):03d} "
              f"{path} {out.status_code} {int((time.time() - t0) * 1000)} ms", flush=True)
        return out

    @web.app.post("/test/oldserver")
    def _old_server(on: int = 1):
        """Test only: simulate an older server without layouts, live record
        or live start cancel."""
        web.app.state.old_server = bool(on)
        return {"ok": True, "on": web.app.state.old_server}

    @web.app.post("/test/noscrub")
    def _no_scrub(on: int = 1):
        """Test only: /now answers without `scrub`, as an older server did."""
        web.app.state.no_scrub = bool(on)
        return {"ok": True, "on": web.app.state.no_scrub}

    @web.app.post("/test/slowstart")
    def _slow_start(seconds: float = 0):
        """Test only: a live start answers this many seconds after its
        session is made (0: at once)."""
        web.app.state.slow_start = max(0.0, min(30.0, seconds))
        return {"ok": True, "seconds": web.app.state.slow_start}

    @web.app.post("/test/layouts")
    def _seed_layout(
        name: str = Form(...),
        channels: str = Form(...),
        focus: int = Form(0),
        featured: str = Form(""),
    ):
        """Test only: seed a saved multiview layout directly."""
        now = int(time.time())
        feat = int(featured) if featured.strip() not in ("", "null", "none") else None
        clean = name.strip()
        with db.tx() as c:
            c.execute(
                "INSERT INTO multiview_layouts "
                "(name, channels, focus, featured, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET channels=excluded.channels, "
                "focus=excluded.focus, featured=excluded.featured, "
                "updated_at=excluded.updated_at",
                (clean, channels, focus, feat, now, now),
            )
            row = c.execute(
                "SELECT id FROM multiview_layouts WHERE name = ?", (clean,)
            ).fetchone()
        return {"ok": True, "id": row["id"]}

    # Test only: sign-in on and off, and a person letting the newest waiting
    # device in, for the pairing tests and the Quick Start pictures. Answered
    # before the sign-in gate, which would otherwise refuse them once it is on.
    @web.app.middleware("http")
    async def _pairing_controls(request, call_next):
        from fastapi.responses import JSONResponse
        path = request.url.path
        if path == "/test/signin":
            on = request.query_params.get("on") == "1"
            db.set_setting("auth_mode", "local" if on else "none")
            if not on:
                with db.tx() as c:
                    c.execute("DELETE FROM tv_devices WHERE approved_at IS NULL")
            return JSONResponse({"ok": True, "on": on})
        if path == "/test/approve-newest":
            row = db.one("SELECT id, code FROM tv_devices WHERE approved_at IS NULL "
                         "AND code IS NOT NULL ORDER BY created_at DESC LIMIT 1")
            if not row:
                return JSONResponse({"ok": False, "error": "nobody is waiting"}, status_code=404)
            with db.tx() as c:
                c.execute("UPDATE tv_devices SET approved_at = ? WHERE id = ?",
                          (int(time.time()), row["id"]))
            return JSONResponse({"ok": True, "code": row["code"]})
        return await call_next(request)

    # The preview pictures never wait for a quiet machine here: the host
    # runs other suites beside this one, and the tests wait for pictures.
    from app import thumbs
    thumbs._busy = lambda: False
    threading.Thread(target=demo_world.ticking, daemon=True).start()
    if TEST_MODE1 and not NO_PLEX:
        _setup_mode1_routes(plex_url)
    airing = None if (NO_PLEX or TEST_MODE1) else demo_world.longest_on_now()
    if airing:
        rec_id = recorder.book(airing, trail_minutes=0)
        startup_rec_ids.add(rec_id)
        with db.tx() as c:
            c.execute("INSERT INTO ad_breaks (recording_id, start_s, end_s, final) "
                      "VALUES (?, ?, ?, 0)", (rec_id, *AD_BREAK))
        print(f"recording {rec_id}: {airing['title']} on {airing['channel_vcn']}, "
              f"ad break {AD_BREAK}", flush=True)

    print(f"CouchElephant for the Apple tests on port {PORT}, scratch {SCRATCH}", flush=True)
    config = uvicorn.Config(web.app, host="0.0.0.0", port=PORT, log_level="warning",
                            proxy_headers=False, server_header=False,
                            timeout_keep_alive=oneport.KEEP_ALIVE_SECONDS)
    if AWAY:
        # A second address for the same install: plain HTTP on its own port.
        alias = uvicorn.Server(uvicorn.Config(web.app, host="0.0.0.0", port=ALIAS_PORT, log_level="warning",
                                              proxy_headers=False, server_header=False,
                                              timeout_keep_alive=oneport.KEEP_ALIVE_SECONDS))
        threading.Thread(target=alias.run, daemon=True).start()
        oneport.serve(config)       # HTTP and HTTPS on the one port
    else:
        uvicorn.Server(config).run()


if __name__ == "__main__":
    main()
