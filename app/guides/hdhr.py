"""SiliconDust's own guide, for anyone with an HDHomeRun.

It is an XMLTV file, so reading it is the XMLTV source's work. What differs is
theirs to ask (github.com/Silicondust/documentation/wiki/XMLTV-Guide-Data):

- No account. The DeviceAuth strings of the tuners are the key. They change
  daily, so they are read from the tuners before every download and never kept.
- The next download comes 20 to 28 hours later, at a random moment, so not
  every house asks at once.

It reaches 2 days for everyone, 14 with their HDHomeRun DVR guide subscription.
"""
import logging
import random
import time
from urllib.parse import quote

from .. import db
from . import register, xmltv

log = logging.getLogger("couchelephant.guides.hdhr")

KIND = "hdhomerun"
NAME = "HDHomeRun guide"
URL = "https://api.hdhomerun.com/api/xmltv"
H = 3600
NEXT = (20 * H, 28 * H)
RETRY = (1 * H, 2 * H)
NO_TUNER = ("No HDHomeRun answered with the key this guide needs. Check that the tuner is on, "
            "and that it is a real HDHomeRun and not an emulator.")


def device_auth() -> str:
    """The keys of every HDHomeRun that answers now, one after the other. A
    secret: it goes into the request and nowhere else."""
    from .. import tunerbox
    out = []
    for box in tunerbox.rows(enabled_only=True):
        if tunerbox.is_m3u(box):
            continue
        info, _why = tunerbox._probe(box["address"])
        key = (info or {}).get("DeviceAuth")
        if isinstance(key, str) and key.strip():
            out.append(key.strip())
    return "".join(out)


class HdhrSource(xmltv.XmltvSource):
    kind = KIND

    def interval_seconds(self, row) -> int:
        return NEXT[1]

    def after_run(self, row, ok, detail, wait) -> int:
        return random.randint(*(NEXT if ok else RETRY))

    def rested(self, row, now: int | None = None) -> bool:
        now = int(time.time()) if now is None else now
        return now - (row["last_ok_at"] or 0) >= NEXT[0]

    def run(self, row):
        key = device_auth()
        if not key:
            return False, NO_TUNER
        try:
            return self._run(row["id"], f"{URL}?DeviceAuth={quote(key, safe='')}", 0)
        except xmltv.Failed as e:
            return False, f"SiliconDust's guide could not be read: {e}"
        except Exception as e:
            # The type only: an exception's text can hold the key.
            log.warning("hdhomerun guide failed (%s)", type(e).__name__)
            return False, f"failed ({type(e).__name__})"


def add() -> int:
    """Add it, or raise ValueError with a sentence for a person. The first
    download is the guide loop's, so the page does not wait for it."""
    if db.one("SELECT 1 FROM guide_sources WHERE kind = ?", (KIND,)):
        raise ValueError("The HDHomeRun guide is already set up.")
    if not device_auth():
        raise ValueError(NO_TUNER)
    with db.tx() as c:
        if c.execute("SELECT 1 FROM guide_sources WHERE kind = ?", (KIND,)).fetchone():
            raise ValueError("The HDHomeRun guide is already set up.")
        return c.execute("INSERT INTO guide_sources (kind, name, settings, added_at) "
                         "VALUES (?, ?, '{}', ?)", (KIND, NAME, int(time.time()))).lastrowid


register(KIND, HdhrSource)
