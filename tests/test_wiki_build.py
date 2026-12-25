"""The wiki converter: names, links, the sidebar, and the files it writes."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "scripts"))
import wiki_build as wb  # noqa: E402


def make_wiki(tmp_path, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


BASE = {
    "Home.md": "# Home\n",
    "Connect-to-Plex.md": "# Connect to Plex\n",
    "Install.md": "# Install\n",
}


def pages_of(tmp_path, files=None):
    return wb.read_pages(make_wiki(tmp_path, files or BASE))


def test_key_ignores_case_spaces_and_hyphens():
    assert wb.key("Connect-to-Plex") == wb.key("connect to plex") == wb.key("Connect  to_Plex")


def test_slug():
    assert wb.slug("Connect-to-Plex") == "connect-to-plex"
    assert wb.slug("What's new?") == "what-s-new"


def test_home_becomes_index(tmp_path):
    outs = {p.name: p.out for p in pages_of(tmp_path)}
    assert outs["Home"] == "index.md"
    assert outs["Connect-to-Plex"] == "connect-to-plex.md"


def test_no_home_is_an_error(tmp_path):
    with pytest.raises(wb.BuildError):
        wb.read_pages(make_wiki(tmp_path, {"Install.md": "x"}))


def test_special_files_are_not_pages(tmp_path):
    files = {**BASE, "_Sidebar.md": "- [[Home]]", "_Footer.md": "f"}
    assert {p.name for p in pages_of(tmp_path, files)} == {"Home", "Connect-to-Plex", "Install"}


def test_two_names_one_file_is_an_error(tmp_path):
    files = {**BASE, "install.md": "x", "Install-.md": "y"}
    with pytest.raises(wb.BuildError):
        pages_of(tmp_path, files)


def test_plain_wikilink(tmp_path):
    pages = pages_of(tmp_path)
    assert wb.convert_links("See [[Install]].", pages) == "See [Install](install.md)."


def test_wikilink_with_text(tmp_path):
    pages = pages_of(tmp_path)
    out = wb.convert_links("[[Set up Plex|Connect-to-Plex]]", pages)
    assert out == "[Set up Plex](connect-to-plex.md)"


def test_wikilink_spelled_with_spaces_and_case(tmp_path):
    pages = pages_of(tmp_path)
    assert wb.convert_links("[[connect to plex]]", pages) == "[connect to plex](connect-to-plex.md)"


def test_wikilink_to_home_and_anchor(tmp_path):
    pages = pages_of(tmp_path)
    assert wb.convert_links("[[Home]]", pages) == "[Home](index.md)"
    assert wb.convert_links("[[Folders|Install#first-run]]", pages) == "[Folders](install.md#first-run)"


def test_unknown_page_keeps_its_text_and_warns(tmp_path):
    pages = pages_of(tmp_path)
    warns = []
    assert wb.convert_links("[[Nope]] and [[Say|Nope]]", pages, warns, "Home.md") == "Nope and Say"
    assert len(warns) == 2 and "Nope" in warns[0]


def test_markdown_link_to_page_name(tmp_path):
    pages = pages_of(tmp_path)
    assert wb.convert_links("[go](Connect-to-Plex)", pages) == "[go](connect-to-plex.md)"
    assert wb.convert_links("[go](Install.md#x)", pages) == "[go](install.md#x)"


def test_other_markdown_links_are_left_alone(tmp_path):
    pages = pages_of(tmp_path)
    text = ("[a](https://example.org/Install) [b](#top) [c](/Install) "
            "[d](pic.png) [e](mailto:x@y.z) ![i](Install)")
    assert wb.convert_links(text, pages) == text


def test_code_is_left_alone(tmp_path):
    pages = pages_of(tmp_path)
    text = "Type `[[Install]]` now.\n\n```\n[[Install]]\n[x](Install)\n```\n\n[[Install]]\n"
    out = wb.convert_links(text, pages)
    assert "`[[Install]]`" in out
    assert "```\n[[Install]]\n[x](Install)\n```" in out
    assert out.rstrip().endswith("[Install](install.md)")


def test_edit_url_points_at_the_wiki_page(tmp_path):
    page = next(p for p in pages_of(tmp_path) if p.name == "Connect-to-Plex")
    assert page.edit_url == "https://github.com/beamflash/couchelephant/wiki/Connect-to-Plex/_edit"


def test_sidebar_nav_flat():
    pages = [wb.Page(wb.Path(n)) for n in ("Home.md", "Install.md", "Connect-to-Plex.md")]
    nav = wb.build_nav("- [[Home]]\n- [[Install]]\n- [[Plex|Connect-to-Plex]]\n", pages)
    assert nav == [{"Home": "index.md"}, {"Install": "install.md"}, {"Plex": "connect-to-plex.md"}]


def test_sidebar_nav_groups_and_home_added():
    pages = [wb.Page(wb.Path(n)) for n in ("Home.md", "Install.md", "Connect-to-Plex.md")]
    nav = wb.build_nav("- Setup\n  - [[Install]]\n  - [[Connect-to-Plex]]\n", pages)
    assert nav == [{"Home": "index.md"},
                   {"Setup": [{"Install": "install.md"}, {"Connect-to-Plex": "connect-to-plex.md"}]}]


def test_sidebar_unknown_page_is_dropped_with_a_warning():
    pages = [wb.Page(wb.Path("Home.md"))]
    warns = []
    nav = wb.build_nav("- [[Home]]\n- [[Ghost]]\n", pages, warns)
    assert nav == [{"Home": "index.md"}]
    assert warns and "Ghost" in warns[0]


def test_prepare_writes_docs_config_and_assets(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    make_wiki(wiki, {
        **BASE,
        "Home.md": "# Home\n\n[[Install]]\n![shot](shot.png)\n",
        "Orphan.md": "# Orphan\n",
        "_Sidebar.md": "- [[Home]]\n- [[Install]]\n",
        "_Footer.md": "Footer [[Install]]\n",
    })
    (wiki / "shot.png").write_bytes(b"png")
    (wiki / ".git").mkdir()
    (wiki / ".git" / "config").write_text("x")
    work = tmp_path / "work"
    warns = wb.prepare(wiki, work)
    assert warns == []
    home = (work / "docs" / "index.md").read_text()
    assert home.startswith('---\nedit_url: "https://github.com/beamflash/couchelephant/wiki/Home/_edit"')
    assert "[Install](install.md)" in home
    assert home.rstrip().endswith("Footer [Install](install.md)")
    assert (work / "docs" / "shot.png").read_bytes() == b"png"
    assert not (work / "docs" / ".git").exists()
    assert not (work / "docs" / "_Sidebar.md").exists()
    cfg = (work / "mkdocs.yml").read_text()
    assert '- "Install": install.md' in cfg
    # A page the sidebar forgot is still reachable.
    assert '- "Orphan": orphan.md' in cfg
    assert "name: material" in cfg and "- search" in cfg
    assert (work / "hooks.py").exists()


def test_front_matter_in_a_page_is_replaced(tmp_path):
    wiki = tmp_path / "w"
    wiki.mkdir()
    make_wiki(wiki, {**BASE, "Home.md": "---\ntitle: x\n---\n# Home\n"})
    wb.prepare(wiki, tmp_path / "work")
    text = (tmp_path / "work" / "docs" / "index.md").read_text()
    assert text.count("---\n") == 2 and "title: x" not in text


def test_symlinks_are_skipped(tmp_path):
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\n")
    (tmp_path / "secret.png").write_bytes(b"x")
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    make_wiki(wiki, BASE)
    (wiki / "Leak.md").symlink_to(outside)
    (wiki / "leak.png").symlink_to(tmp_path / "secret.png")
    (wiki / "_Sidebar.md").symlink_to(outside)
    wb.prepare(wiki, tmp_path / "work")
    docs = tmp_path / "work" / "docs"
    assert not (docs / "leak.md").exists()
    assert not (docs / "leak.png").exists()
    assert "secret" not in (tmp_path / "work" / "mkdocs.yml").read_text().lower()


def test_is_plain_file_refuses_a_path_outside(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (tmp_path / "x.md").write_text("x")
    assert not wb.is_plain_file(tmp_path / "x.md", wiki)
    (wiki / "y.md").write_text("y")
    assert wb.is_plain_file(wiki / "y.md", wiki)


@pytest.mark.parametrize("name", ['Say "hi"', "What#1", "Why?", "back\\slash", "a b"])
def test_odd_names_stay_safe(tmp_path, name):
    import json
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    make_wiki(wiki, {**BASE, f"{name}.md": "# T\n", "_Sidebar.md": f"- [[Home]]\n- [[{name}]]\n"})
    wb.prepare(wiki, tmp_path / "work")
    page = next(p for p in wb.read_pages(wiki) if p.name == name)
    url = page.edit_url
    assert url.endswith("/_edit") and not any(c in url[len(wb.WIKI_URL):-6] for c in '"#?\\ ')
    text = (tmp_path / "work" / "docs" / page.out).read_text()
    assert text.split("\n")[1] == "edit_url: " + json.dumps(url)
    assert f"{json.dumps(name)}: {page.out}" in (tmp_path / "work" / "mkdocs.yml").read_text()


# GitHub nests a list at 2 spaces; MkDocs (Python-Markdown) needs 4, or the
# items come out flat. The builder must turn one into the other.
def test_two_space_nested_list_becomes_four():
    src = "- **A tuner.** One of these:\n  - HDHomeRun.\n  - M3U.\n- **A guide.**\n"
    assert wb.nest_lists(src) == ("- **A tuner.** One of these:\n    - HDHomeRun.\n"
                                  "    - M3U.\n- **A guide.**\n")


def test_three_levels_and_numbered_parents():
    src = "1. One\n   - a\n     - deep\n2. Two\n"
    assert wb.nest_lists(src) == "1. One\n    - a\n        - deep\n2. Two\n"


def test_four_space_nesting_is_left_as_it_is():
    src = "- top\n    - nested\n- top\n"
    assert wb.nest_lists(src) == src


def test_continuation_and_code_inside_a_nested_item_move_with_it():
    src = "- top\n  - item\n\n    more about item\n\n    ```bash\n    x\n    ```\n"
    assert wb.nest_lists(src) == ("- top\n    - item\n\n      more about item\n\n"
                                  "      ```bash\n      x\n      ```\n")


def test_lists_end_at_ordinary_text_and_code_is_untouched():
    src = "- a\n  - b\n\nText.\n\n```\n  - not a list\n```\n"
    assert wb.nest_lists(src) == "- a\n    - b\n\nText.\n\n```\n  - not a list\n```\n"


def test_prepare_nests_lists(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    make_wiki(wiki, {"Home.md": "- a\n  - b\n"})
    wb.prepare(wiki, tmp_path / "work")
    assert "\n    - b\n" in (tmp_path / "work" / "docs" / "index.md").read_text()


def test_prepare_gives_the_wiki_the_site_top_bar(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    make_wiki(wiki, {"Home.md": "# Home\n"})
    wb.prepare(wiki, tmp_path / "work")
    cfg = (tmp_path / "work" / "mkdocs.yml").read_text()
    assert "custom_dir: overrides" in cfg and "assets/ce.css" in cfg
    main = (tmp_path / "work" / "overrides" / "main.html").read_text()
    for part in ('href="/site.css"', "/brand/wordmark.png", 'href="/wiki/"', "partials/search.html"):
        assert part in main
    assert (tmp_path / "work" / "docs" / "assets" / "ce.css").is_file()


# ---- The real wiki: the Mode 3 pages ----
import re  # noqa: E402
from pathlib import Path  # noqa: E402

WIKI_DIR = Path(os.environ.get("CE_WIKI_DIR") or
                Path(__file__).resolve().parents[2] / "ce-wiki-pages")
STATEMENT = ("The server is free and complete. Every feature works from its own web pages "
             "with no app. The apps are optional viewers.")
MODE3_PAGES = ["Set-up-without-Plex", "Schedules-Direct", "XMLTV-guides",
               "IPTV-playlists", "Threadfin-and-Dispatcharr"]
real_wiki = pytest.mark.skipif(not (WIKI_DIR / "Home.md").is_file(),
                               reason="the wiki clone is not beside this repo")
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")
# An address that could be real: an IPv4 that is not an example range, or a
# link whose host is not example.*, localhost, or a name this project owns.
IPV4 = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
URL = re.compile(r"https?://([A-Za-z0-9.-]+)")
OK_HOSTS = ("example.com", "example.org", "example.net", "your-computer", "localhost",
            "couchelephant.app", "github.com", "ghcr.io", "hub.docker.com", "schedulesdirect.org",
            "www.schedulesdirect.org", "json.schedulesdirect.org", "plex.tv", "app.plex.tv",
            "www.plex.tv", "claude.ai", "antigravity.google", "discord.com", "docs.docker.com", "apps.apple.com")


def wiki_text(name):
    return (WIKI_DIR / f"{name}.md").read_text(encoding="utf-8")


@real_wiki
@pytest.mark.parametrize("name", MODE3_PAGES)
def test_mode3_page_is_in_the_sidebar_and_builds(tmp_path, name):
    assert (WIKI_DIR / f"{name}.md").is_file()
    assert f"|{name}]]" in wiki_text("_Sidebar") or f"[[{name}]]" in wiki_text("_Sidebar")
    warns = wb.prepare(WIKI_DIR, tmp_path / "work")
    assert warns == []
    page = next(p for p in wb.read_pages(WIKI_DIR) if p.name == name)
    assert (tmp_path / "work" / "docs" / page.out).is_file()
    assert f": {page.out}" in (tmp_path / "work" / "mkdocs.yml").read_text()


@real_wiki
def test_wiki_pages_have_no_em_dash_and_no_emoji():
    for f in WIKI_DIR.glob("*.md"):
        text = f.read_text(encoding="utf-8")
        assert "—" not in text, f.name
        assert not EMOJI.search(text), f.name


@real_wiki
def test_wiki_examples_are_not_real_addresses():
    for f in WIKI_DIR.glob("*.md"):
        text = f.read_text(encoding="utf-8")
        for m in IPV4.finditer(text):
            parts = [int(x) for x in m.groups()]
            # 192.168.1.20 style is how the install page already writes a LAN
            # address; a public-looking one is not allowed.
            assert parts[0] in (10, 127, 192) or parts[:2] == [172, 16], (f.name, m.group(0))
        for m in URL.finditer(text):
            host = m.group(1).rstrip(".")
            if IPV4.fullmatch(host):
                continue            # checked above
            assert host.endswith(OK_HOSTS) or host.endswith(".example.com"), (f.name, host)


@real_wiki
def test_home_says_the_plain_statement():
    assert STATEMENT in " ".join(wiki_text("Home").split())


def test_site_says_the_plain_statement_once():
    site = (Path(__file__).resolve().parents[1] / "site" / "index.html").read_text(encoding="utf-8")
    assert " ".join(site.split()).count(STATEMENT) == 1


# ---- The real wiki: Multiview ----
#
# The page is written in docs/wiki-pending/ on the branch that builds the
# feature and goes into the wiki with its release. Until then the test builds
# the wiki with it added.

PENDING = Path(__file__).resolve().parents[1] / "docs" / "wiki-pending"
MULTIVIEW_WORDS = [
    "Adding to multiview: 2 of 4 tuners in use",
    "No free tuner for 41.1. All 4 are in use: 3 by multiview, 1 by a recording of "
    "Chiefs at Bills. Remove a tile or wait for the recording to end.",
    "1 by another app (Plex or something else)",
    "Stop all 3 channels?", "**Stop**", "**Keep watching**",
    "Remove this tile first, then add.",
    "Most this device plays: 4",
    "Resume previous multiview session",
    "Start new multiview session",
    "Add to a new multiview session",
    "Multiview sessions",
    "Save this multiview...",
    "**Record**", "**Focus view**", "**Return to regular view**",
    "Captions on the smaller tiles", "**Always**", "**Never**",
    "**Only when I have subtitles on**",
    "Ended: a recording of Chiefs at Bills needed this tuner.",
    "The server ended this channel.",
    "**Tuning**", "**Buffering**", "**Paused**", "**Try again**", "**Remove**",
    "**Full screen**", "**Swap with...**", "**Change channel**", "**Closed captions**",
    "**On screen**", "**Recording, no extra tuner**", "**No free tuner**",
    "Maximum live streams at once",
]


def _multiview_wiki(tmp_path):
    """The real wiki, with the Multiview page and its sidebar line when the
    wiki does not have them yet."""
    import shutil
    wiki = tmp_path / "wiki"
    shutil.copytree(WIKI_DIR, wiki, ignore=shutil.ignore_patterns(".git"))
    if not (wiki / "Multiview.md").is_file():
        shutil.copy(PENDING / "Multiview.md", wiki / "Multiview.md")
    side = (wiki / "_Sidebar.md").read_text(encoding="utf-8")
    if "Multiview" not in side:
        side = side.replace("- [[The apps|The-apps]]\n", "- [[The apps|The-apps]]\n- [[Multiview]]\n")
        (wiki / "_Sidebar.md").write_text(side, encoding="utf-8")
    return wiki


@real_wiki
def test_multiview_page_is_in_the_sidebar_and_builds(tmp_path):
    wiki = _multiview_wiki(tmp_path)
    assert "[[Multiview]]" in (wiki / "_Sidebar.md").read_text(encoding="utf-8")
    warns = wb.prepare(wiki, tmp_path / "work")
    assert warns == []
    page = next(p for p in wb.read_pages(wiki) if p.name == "Multiview")
    assert (tmp_path / "work" / "docs" / page.out).is_file()


@pytest.mark.skipif(
    not (WIKI_DIR / "Multiview.md").is_file() and not (PENDING / "Multiview.md").is_file(),
    reason="the wiki clone is not beside this repo",
)
def test_multiview_page_says_every_message_word_for_word():
    page = WIKI_DIR / "Multiview.md"
    text = (page if page.is_file() else PENDING / "Multiview.md").read_text(encoding="utf-8")
    for words in MULTIVIEW_WORDS:
        assert words in text, words
    assert "—" not in text and not EMOJI.search(text)


# ---- The real wiki: Plex recordings in CouchElephant ----
ROOT = Path(__file__).resolve().parents[1]


def _plexrec_setting_labels() -> list[str]:
    html = (ROOT / "app" / "templates" / "_settings.html").read_text(encoding="utf-8")
    m = re.search(r'<div class="setblock" id="plexrecbox">(.*?)</form>', html, re.S)
    assert m, "Plex DVR recordings block missing from _settings.html"
    return re.findall(r'(?:<span>|<label for="[^"]+">)([^<]+)</(?:span|label)>', m.group(1))


def _dict_titles(path: Path) -> list[str]:
    import ast
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "title":
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        out.append(v.value)
    return out


def _plexrec_notice_phrases() -> list[str]:
    titles = _dict_titles(ROOT / "app" / "plexrec" / "notices.py")
    assert len(titles) == 6
    mode2_titles = _dict_titles(ROOT / "app" / "plexrec" / "__init__.py")
    assert len(mode2_titles) == 1
    # Key static sentences from app/plexrec/notices.py details (around placeholders).
    detail_parts = [
        "Plex recordings won't play here until it can.",
        "but CouchElephant can't see the file yet. It will keep looking.",
        "so it can play while recording. Plex's own recording is not affected.",
        "could not be copied. It plays up to",
        "but CouchElephant can't find the final file. The copy is still here.",
        "after recording and CouchElephant could not line the two up. It plays from its own copy.",
    ]
    return titles + mode2_titles + detail_parts


@real_wiki
def test_plex_recordings_wiki_page_builds_and_covers_settings_and_notices(tmp_path):
    name = "Plex-recordings-in-CouchElephant"
    page_path = WIKI_DIR / f"{name}.md"
    assert page_path.is_file(), f"Missing {page_path}"
    assert f"|{name}]]" in wiki_text("_Sidebar") or f"[[{name}]]" in wiki_text("_Sidebar")

    warns = wb.prepare(WIKI_DIR, tmp_path / "work")
    assert warns == []
    page = next(p for p in wb.read_pages(WIKI_DIR) if p.name == name)
    assert (tmp_path / "work" / "docs" / page.out).is_file()
    assert f": {page.out}" in (tmp_path / "work" / "mkdocs.yml").read_text(encoding="utf-8")

    # Every setting label from _settings.html appears word for word.
    text = page_path.read_text(encoding="utf-8")
    labels = _plexrec_setting_labels()
    assert len(labels) == 7
    norm_text = " ".join(text.split())
    for label in labels:
        assert label in norm_text, f"Missing setting label: {label!r}"

    # Every notice title and detail sentence from app/plexrec/notices.py + Mode 2 notice appears.
    for phrase in _plexrec_notice_phrases():
        assert phrase in norm_text, f"Missing notice phrase: {phrase!r}"
