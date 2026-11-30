"""The server is free and complete. Nothing in app/ may read an unlock state
or a purchase state; that belongs to the paid apps, never to the server."""
import os
import re

APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
WORDS = ("unlock", "entitle", "paywall", "purchase", "storekit", "subscribed")
WORD_RE = re.compile("|".join(WORDS), re.I)
SOURCE = (".py", ".html", ".js", ".css", ".json", ".sh")


def _code_lines(path):
    """Lines that are not whole-line comments."""
    for n, line in enumerate(open(path, encoding="utf-8", errors="replace"), 1):
        bare = line.strip()
        if bare.startswith(("#", "//", "{#", "/*", "*")):
            continue
        yield n, line.rstrip()


def test_nothing_in_app_reads_an_unlock_state():
    hits = []
    for root, _dirs, files in os.walk(APP):
        if os.path.join("static", "vendor") in root or "__pycache__" in root:
            continue
        for name in files:
            if not name.endswith(SOURCE):
                continue
            path = os.path.join(root, name)
            for n, line in _code_lines(path):
                if WORD_RE.search(line):
                    hits.append(f"{os.path.relpath(path, APP)}:{n}: {line[:100]}")
    assert not hits, "an unlock or purchase state in the server:\n" + "\n".join(hits)
