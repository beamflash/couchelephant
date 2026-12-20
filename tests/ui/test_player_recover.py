"""The player never gives up on a stream (owner, 2026-12-18): when the
channel's source stops it says so over a black picture and picks the stream
up again by itself, and a failed load is tried again for as long as the
player is open."""
import json

from tests.ui.test_player_guide import LIVE, _program

NOTE = "The channel stopped sending."


def _open(page, now_body=None, rec=LIVE, keepalive=None, row=None):
    asked = []
    page.route("**/api/tv/live/**", lambda r: r.fulfill(
        **(keepalive or {"json": {"ok": True}})))
    # The "is it still there" check before each try.
    page.route("**/api/tv/recordings/77", lambda r: r.fulfill(
        **(row or {"json": {"ok": True, "recording": dict(rec, state="recording")}})))
    page.route("**/api/tv/recordings/77/now**", lambda r: r.fulfill(
        json=now_body or {"ok": True, "program": _program()}))

    def playlist(route):
        asked.append(route.request.url)
        route.fulfill(status=404, body="gone")
    page.route("**/nowhere/**", playlist)
    page.goto("/home")
    page.wait_for_function("window.CE && CE.Player")
    page.evaluate(f"CE.Player.play({json.dumps(rec)}, 'live')")
    page.wait_for_selector(".tvplayer:not([hidden])")
    return asked


def test_a_failed_live_stream_says_so_and_keeps_trying(page):
    asked = _open(page)
    page.wait_for_function(
        f"document.getElementById('tvpmsg').textContent.startsWith({json.dumps(NOTE)})",
        timeout=15000)
    assert page.locator("#tvpretry").is_visible()
    first = len(asked)
    # Tried again by itself (2 s, then 4 s), never a dead end.
    page.wait_for_timeout(7000)
    assert len(asked) > first, "the player did not load the stream again by itself"
    assert "stopped:" not in page.inner_text("#tvpmsg")


def test_try_now_loads_at_once_and_playing_clears_the_note(page):
    asked = _open(page)
    page.wait_for_function("!document.getElementById('tvpretry').hidden", timeout=15000)
    before = len(asked)
    page.click("#tvpretry")
    page.wait_for_timeout(800)
    assert len(asked) > before, "Try now did not load the stream"
    # The stream plays again: the note and the button go away.
    page.evaluate("document.getElementById('tvvideo').dispatchEvent(new Event('playing'))")
    assert page.locator("#tvpretry").is_hidden()
    assert page.locator("#tvpmsg").is_hidden()


def test_a_recording_that_fails_to_load_tries_again_too(page):
    rec = dict(LIVE, kind="recording", complete=True)
    asked = _open(page, rec=rec)
    page.wait_for_function(
        "document.getElementById('tvpmsg').textContent === "
        "'This recording stopped loading. Trying again.'", timeout=15000)
    first = len(asked)
    page.wait_for_timeout(7000)
    assert len(asked) > first


def test_the_servers_word_that_the_source_stopped_is_shown(page):
    said = "The channel stopped sending. CouchElephant keeps trying and plays it again as soon as it comes back."
    _open(page, now_body={"ok": True, "program": _program(), "source_wait": 12,
                          "source_note": said})
    page.wait_for_function(
        f"document.getElementById('tvpmsg').textContent === {json.dumps(said)}", timeout=15000)


def test_a_session_the_server_ended_says_why_and_stops_trying(page):
    """A recording needed the tuner: the server ended the session. The player
    says the server's words and stops; it never retries a dead stream."""
    why = "Ended: a recording of The Game needed this tuner."
    asked = _open(page, keepalive={"status": 404, "json": {"ok": False, "error": why}},
                  row={"status": 404, "json": {"ok": False, "error": why}})
    page.wait_for_function(
        f"document.getElementById('tvpmsg').textContent === {json.dumps(why)}", timeout=20000)
    assert page.locator("#tvpretry").is_hidden()
    first = len(asked)
    page.wait_for_timeout(7000)
    assert len(asked) == first, "the player kept loading a session the server ended"


def test_a_deleted_recording_says_so_and_stops_trying(page):
    rec = dict(LIVE, kind="recording", complete=True)
    asked = _open(page, rec=rec, row={"status": 404, "json": {
        "ok": False, "error": "That recording is gone."}})
    page.wait_for_function(
        "document.getElementById('tvpmsg').textContent === 'That recording is gone.'",
        timeout=20000)
    first = len(asked)
    page.wait_for_timeout(7000)
    assert len(asked) == first
