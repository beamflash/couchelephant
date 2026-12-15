"""Shipped text is written in US spelling.

The owner chose US spelling (2026-12-01). Pages, scripts, stylesheets, the
messages the server sends, the README, the docs and the wiki all follow it.
Code identifiers, JSON keys, URL paths and settings keys keep whatever name
they already have, because renaming one breaks a stored row or a client. Those
few are listed in ALLOWED, each with the reason.
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIKI = ROOT.parent / "ce-wiki-pages"

# One explicit list. Word boundaries on both sides, so "otherwise" and
# "promise" never match the -ise verbs.
_WORDS = [
    r"behaviour\w*", r"programmes?", r"colour\w*", r"licences?", r"catalogues?", r"favourit\w*",
    r"cancell(?:ed|ing)", r"centres?", r"centred", r"grey\w*", r"honour\w*", r"neighbour\w*",
    r"labelled", r"modelled", r"travell(?:ed|ing|er|ers)", r"analyse[sd]?",
    r"analysing", r"judgement", r"theatre", r"whilst", r"amongst",
    r"normalis\w+", r"recognis\w+", r"organis\w+", r"prioritis\w+", r"summaris\w+",
    r"initialis\w+", r"serialis\w+", r"optimis\w+", r"customis\w+", r"minimis\w+",
    r"authoris\w+", r"realis\w+", r"apologis\w+", r"sanitis\w+", r"notaris\w+",
    r"synchronis\w+", r"categoris\w+", r"standardis\w+", r"finalis\w+",
    r"visualis\w+", r"parametris\w+", r"canonicalis\w+", r"rasteris\w+",
]
UK = re.compile(r"\b(?:" + "|".join(_WORDS) + r")\b", re.I)

# (path suffix, line text that must contain this) -> why it stays.
ALLOWED = [
    ("app/templates/_settings.html", 'data-tab="behaviour"',
     "the settings tab key; only its label is US spelling"),
    ("app/guides/xmltv.py", "programme",
     "the XMLTV element name, defined by the XMLTV format"),
    ("app/static/js/app.js", "colours()",
     "a local function name, not text anyone reads"),
    ("docs/specs/2026-09-03-outbound-alerts.md", '"cancelled"',
     "a status value the code compares against"),
]

SCAN_DIRS = ["app/templates", "app/static"]
SCAN_FILES = ["README.md", "CHANGELOG.md", "THIRD_PARTY.md", "site/index.html",
              "site/site.css"]
TEXT_SUFFIXES = {".html", ".js", ".css", ".md", ".txt", ".svg"}


def _allowed(rel, line):
    return any(rel.endswith(p) and needle in line for p, needle, _ in ALLOWED)


def _strip_md(text):
    """Blank fenced blocks, inline code and quoted lines: identifiers and
    other people's words live there."""
    out, fenced = [], False
    for ln in text.split("\n"):
        if ln.lstrip().startswith("```"):
            fenced = not fenced
            out.append("")
        elif fenced or ln.lstrip().startswith(">"):
            out.append("")
        else:
            out.append(re.sub(r"`[^`]*`", "", ln))
    return out


def _hits_in_text(rel, text):
    lines = _strip_md(text) if rel.endswith(".md") else text.split("\n")
    found = []
    for n, ln in enumerate(lines, 1):
        for m in UK.finditer(ln):
            if not _allowed(rel, ln):
                found.append(f"{rel}:{n}: {m.group(0)}")
    return found


def _text_files():
    for d in SCAN_DIRS:
        for p in sorted((ROOT / d).rglob("*")):
            if p.is_file() and p.suffix in TEXT_SUFFIXES and "vendor" not in p.parts \
                    and ".min." not in p.name:
                yield p
    for f in SCAN_FILES:
        if (ROOT / f).is_file():
            yield ROOT / f
    for p in sorted((ROOT / "docs").rglob("*.md")):
        yield p


def _docstring_nodes(tree):
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                skip.add(id(first.value))
    return skip


def _python_string_hits():
    """Messages the server sends. A string with no space in it is a key, a
    status or a tag name (`"cancelled"`, `"programme"`), not a sentence."""
    found = []
    for p in sorted((ROOT / "app").rglob("*.py")):
        rel = p.relative_to(ROOT).as_posix()
        tree = ast.parse(p.read_text(encoding="utf-8"))
        skip = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in skip and re.search(r"\s", node.value.strip())):
                for m in UK.finditer(node.value):
                    line = node.value.split("\n")[0]
                    if not _allowed(rel, line):
                        found.append(f"{rel}:{node.lineno}: {m.group(0)}")
    return found


def test_the_word_list_catches_what_it_should():
    for w in ("Behaviour", "programmes", "colour", "licence", "catalogue",
              "favourite", "cancelled", "cancelling", "centre", "grey",
              "normalise", "recognised", "organise", "analyse", "travelling"):
        assert UK.search(f"a {w} here"), w
    for w in ("otherwise", "promise", "raise", "behavior", "program", "color",
              "license", "canceled", "gray", "exercise", "surprise", "noise"):
        assert not UK.search(f"a {w} here"), w


def test_no_uk_spelling_in_shipped_text():
    found = []
    for p in _text_files():
        rel = p.relative_to(ROOT).as_posix()
        found += _hits_in_text(rel, p.read_text(encoding="utf-8"))
    found += _python_string_hits()
    assert not found, "UK spelling in shipped text:\n" + "\n".join(found)


def test_no_uk_spelling_in_the_wiki():
    if not WIKI.is_dir():
        return  # CI and the container have no wiki clone
    found = []
    for p in sorted(WIKI.glob("*.md")):
        found += _hits_in_text(p.name, p.read_text(encoding="utf-8"))
    assert not found, "UK spelling in the wiki:\n" + "\n".join(found)


def test_the_behavior_tab_keeps_its_key_and_says_behavior():
    """The key is stable (a saved link or a script may name it); the label
    is what people read."""
    html = (ROOT / "app/templates/_settings.html").read_text(encoding="utf-8")
    assert 'data-tab="plex" data-tab-label="Plex"' in html
    assert "Behaviour" not in html
