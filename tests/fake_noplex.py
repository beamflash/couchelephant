"""A guard for a house with no Plex: building a Plex client is a failure.

Opt in per test with the `no_plex_guard` fixture. Phase 2 onward uses it to
prove the no-Plex paths never reach for a server that is not there.
"""
from app import plex

MESSAGE = "Plex was built in a house with no Plex"


def install(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise AssertionError(MESSAGE)
    monkeypatch.setattr(plex.Plex, "__init__", refuse)
