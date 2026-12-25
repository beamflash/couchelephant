"""A message that sends somebody to a place in Settings names a place that is there."""
import re
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
PAGE = (APP / "templates/_settings.html").read_text()

# Two tabs carry a name that depends on the setup.
TABS = {"sources": {"Plex server", "Other server"}}
for sec, label in re.findall(r'data-sec="(\w+)" data-tab="[\w-]+" data-tab-label="([^"{]+)"', PAGE):
    TABS.setdefault(sec, set()).add(label.replace("&amp;", "&"))
SECTIONS = dict((label, sec) for sec, label in re.findall(
    r'class="nav-item[^"]*" data-sec="(\w+)"[^>]*>([^<]+)</button>', PAGE, re.S))

# Not our Settings: Plex's own page of that name.
PLEX_OWN = {"Scheduled Tasks", "Library"}


def _known(names, words):
    """The longest of `names` that `words` starts with, "(Beta)" optional."""
    for n in sorted(names, key=len, reverse=True):
        for form in (n, n.replace(" (Beta)", "")):
            if re.match(re.escape(form) + r"\b", words):
                return n
    return None


def places():
    for f in sorted(APP.rglob("*")):
        if f.suffix not in (".py", ".html", ".js") or "__pycache__" in f.parts:
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if re.match(r'\s*(#|//|/?\*|\{#|""")', line):
                continue
            line = re.sub(r"</?b>", "", line)
            for m in re.finditer(r"Settings, (?:then )?([A-Z].*)", line):
                yield f"{f.relative_to(APP)}:{n}", m.group(1)


def test_the_settings_page_was_read():
    assert SECTIONS["Channel sources"] == "sources"
    assert "Storage" in TABS["recording"]


def test_messages_name_a_settings_place_that_exists():
    bad, seen = [], 0
    for where, words in places():
        if _known(PLEX_OWN, words):
            continue
        seen += 1
        section = _known(SECTIONS, words)
        if not section:
            bad.append(f"{where}: {words[:60]}")
            continue
        rest = words[len(section):] if words.startswith(section) else words[len(section.replace(" (Beta)", "")):]
        tab = re.match(r", ([A-Z].*)", rest)
        if tab and not _known(TABS[SECTIONS[section]], tab.group(1)):
            bad.append(f"{where}: {words[:60]}")
    assert seen > 10
    assert not bad, "\n".join(bad)
