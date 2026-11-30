"""Plex as a guide source: the sync that always ran, now one kind among several."""
from .. import db, sync
from . import Source, plex_set_up, register


class PlexSource(Source):
    kind = "plex"

    def active(self, row) -> bool:
        return plex_set_up()

    def run(self, row):
        return sync.full_sync()

    def interval_seconds(self, row) -> int:
        try:
            return max(5, int(db.get_setting("sync_minutes") or 60)) * 60
        except ValueError:
            return 3600


register("plex", PlexSource)
