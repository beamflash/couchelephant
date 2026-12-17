"""Plex words follow the server: a house with no Plex never reads one."""
import re

import pytest

from tests.test_no_plex_start import _guide_source

PAGES = ["/", "/guide", "/recordings", "/schedules", "/passes", "/settings", "/welcome"]

# The Plex words a no-Plex house may see: the optional ways to add it later,
# and the option to also send recordings to one (off until you turn it on).
ALLOWED = ["Add Plex (optional)", "Also send recordings to Plex",
           "it moves into your Plex library and Plex scans it",
           "Sign in with Plex", "Pick your server from your Plex account"]

TAG = re.compile(r"<[^>]+>")
HIDDEN = re.compile(r"<(script|style)\b.*?</\1>|<!--.*?-->", re.S | re.I)
SHOWN_ATTR = re.compile(r'\b(?:title|aria-label|placeholder|alt|value)="([^"]*)"', re.I)


def _words(html: str) -> str:
    """What a person can read: text between tags and the words in attributes.
    Code (script, style, comments, class names, URLs) is left out."""
    html = HIDDEN.sub(" ", html)
    attrs = " ".join(SHOWN_ATTR.findall(html))
    return TAG.sub(" ", html) + " " + attrs


def _strip_allowed(text: str) -> str:
    for ok in ALLOWED:
        text = text.replace(ok, "")
    return text


@pytest.fixture
def house(no_plex, tuner):
    _guide_source()


def test_hello_says_plex_false_with_no_plex(house, client):
    assert client.get("/api/tv/hello").json()["plex"] is False


def test_hello_says_plex_true_with_plex(plex_url, client):
    assert client.get("/api/tv/hello").json()["plex"] is True


def test_recorder_status_carries_plex(house, client):
    assert client.get("/api/recorder/status").json()["plex"] is False


@pytest.mark.parametrize("path", PAGES)
def test_no_page_names_plex_with_no_plex(house, client, path):
    r = client.get(path, follow_redirects=True)
    assert r.status_code < 400
    left = _strip_allowed(_words(r.text))
    hits = [m.group(0) for m in re.finditer(r".{0,40}plex.{0,40}", left, re.I | re.S)]
    assert not hits, (path, hits[:5])


def test_a_bare_no_plex_house_names_no_plex_on_the_banner(no_plex, client):
    left = _strip_allowed(_words(client.get("/settings").text))
    assert "plex" not in left.lower()


def test_settings_offers_adding_plex_once(house, client):
    assert client.get("/settings").text.count("Add Plex (optional)") == 1


def test_the_recorder_choice_has_no_plex_with_no_plex(house, client):
    html = client.get("/settings").text
    assert 'value="plex"' not in html
    assert "dry_run" not in html
    assert 'data-tab-label="Recording"' in html
    assert "Default DVR" not in html
    assert "where it is turned on" not in html


def test_a_plex_house_still_says_plex(plex_url, client):
    left = _words(client.get("/settings").text)
    assert "Plex server" in left
    assert "Add Plex (optional)" not in left
    assert "No Plex" not in _words(client.get("/").text)


def test_a_set_up_no_plex_house_has_no_set_up_banner(house, client):
    assert "Nothing is set up yet" not in client.get("/").text


def test_a_bare_house_says_nothing_is_set_up(no_plex, client):
    assert "Nothing is set up yet" in client.get("/settings").text


def test_the_sync_failed_banner_still_shows_with_no_plex(house, client):
    from app import db
    with db.tx() as c:
        c.execute("INSERT INTO sync_log (started_at, ended_at, ok, detail) "
                  "VALUES (1, 2, 0, 'boom')")
    assert "Last sync failed: boom" in client.get("/").text


def test_saving_the_add_plex_form_leaves_preview_mode_alone(house, client):
    from app import db
    db.set_setting("dry_run", "1")
    client.post("/settings", data={"plex_url": "", "plex_token": "",
                                   "timezone": "UTC", "sync_minutes": "60"},
                follow_redirects=False)
    assert db.get_setting("dry_run") == "1"


def test_a_plex_house_unticking_preview_still_turns_it_off(plex_url, client):
    from app import db
    db.set_setting("dry_run", "1")
    client.post("/settings", data={"plex_url": plex_url_value(), "plex_token": "*" * 12,
                                   "timezone": "UTC", "sync_minutes": "60"},
                follow_redirects=False)
    assert db.get_setting("dry_run") == "0"


def plex_url_value():
    from app import db
    return db.get_setting("plex_url")


def _notice():
    from app import db
    with db.tx() as c:
        c.execute("INSERT INTO notices (code, severity, title, detail, first_seen, last_seen) "
                  "VALUES ('x', 'bad', 'T', 'D', 1, 1)")


def test_a_plex_house_aria_label_has_one_space(plex_url, client):
    _notice()
    html = client.get("/").text
    # The count names no source: most problems are not Plex's.
    assert 'aria-label="1 problem"' in html
    assert 'aria-label="Problems"' in html


def test_a_no_plex_house_notice_badge_names_no_plex(house, client):
    _notice()
    left = _words(client.get("/").text)
    assert "plex" not in left.lower()
