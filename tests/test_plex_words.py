"""Plex words follow the server: a house with no Plex never reads one."""
import re

import pytest

from tests.test_no_plex_start import _guide_source

PAGES = ["/", "/guide", "/recordings", "/passes", "/settings", "/welcome"]

# The one Plex word a no-Plex house may see: the optional way to add it later.
ALLOWED = ["Add Plex (optional)"]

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


def test_a_plex_house_still_says_plex(plex_url, client):
    left = _words(client.get("/settings").text)
    assert "Plex server" in left
    assert "Add Plex (optional)" not in left
    assert "No Plex" not in _words(client.get("/").text)
