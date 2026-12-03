"""Plex recordings: following what Plex records, so it can be played here.

This is Mode 1, the house where Plex makes the recordings. A row made for a
Plex recording has `recorded_by = 'plex'`; every row CouchElephant's own
recorder makes keeps the default, 'couchelephant'. The two never mix: the
recorder, the handover, the library filing, the keep rules and live TV all
filter on `recorded_by = 'couchelephant'` in their queries.
"""
import logging

from .. import db, recorder

log = logging.getLogger(__name__)

CE = "couchelephant"
PLEX = "plex"


def mode() -> int:
    """1 when Plex records, 2 when CouchElephant records, 3 with no Plex."""
    if not recorder.plex_set_up():
        return 3
    return 1 if recorder.default_choice() == "plex" else 2


def flag(key: str) -> bool:
    return (db.get_setting(key) or "0").strip() not in ("", "0")


def number(key: str) -> int:
    try:
        return int(db.get_setting(key) or 0)
    except ValueError:
        return int(db.DEFAULTS.get(key) or 0)


def on() -> bool:
    """Plex recordings are followed: Mode 1, a recordings folder, list on."""
    return mode() == 1 and recorder.available() and flag("plexrec_list")


def copying() -> bool:
    return on() and flag("plexrec_copy")


def shown(rec) -> bool:
    """Whether a row belongs in the lists. Ours always; Plex's only while on
    and not gone past its keep (later tasks set plex_gone)."""
    if (rec["recorded_by"] or CE) != PLEX:
        return True
    return on()


def tick(now: int | None = None) -> None:
    """Every 5 seconds from the recorder loop. Later tasks add their steps,
    each in its own try."""
    if not on():
        return


def slow_tick(now: int | None = None) -> None:
    """Every minute from the outside loop."""
    if not on():
        return
