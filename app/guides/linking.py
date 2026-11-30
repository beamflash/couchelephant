"""Link each tuner channel to one guide channel. Each rule is small and has a
short name that is stored as guide_link_by. A link the user set is never
touched, and a doubtful match is left unlinked rather than guessed."""
import logging
import re
import time

from .. import db
from . import plex_guided

log = logging.getLogger("couchelephant.guides")

# How far apart a Plex booking and the new guide's listing of it may start
# and still be the same broadcast.
SLOT_SLACK = 300


def normal(name) -> str:
    """Lowercase, no spaces or punctuation."""
    return re.sub(r"[\W_]+", "", (name or "").lower())


def set_link(vcn: str, guide_channel_id: int | None) -> dict:
    """The user's choice, including 'no guide'. It sticks. A Plex-guided
    channel linked to another guide moves off Plex: its future Plex bookings
    are rebooked with CouchElephant (decision 2). Answers the counts."""
    with db.tx() as c:
        ch = c.execute("SELECT * FROM channels WHERE vcn = ?", (vcn,)).fetchone()
        was_plex = bool(ch) and plex_guided(ch) and not ch["guide_channel_id"]
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'user' "
                  "WHERE vcn = ?", (guide_channel_id, vcn))
        src = c.execute("SELECT s.id, s.kind FROM guide_channels g JOIN guide_sources s "
                        "ON s.id = g.source_id WHERE g.id = ?",
                        (guide_channel_id,)).fetchone() if guide_channel_id else None
    if not (was_plex and src and src["kind"] != "plex"):
        return {"rebooked": 0, "kept": 0}
    # The new guide's airings for this channel are only written when its
    # source runs, so run it now. Busy or failing, nothing is cancelled that
    # cannot be matched below.
    from . import Busy, refresh
    try:
        refresh(src["id"])
    except Busy:
        pass
    except Exception as e:  # noqa: BLE001
        log.warning("guide source %s could not be run for a link (%s)", src["id"],
                    type(e).__name__)
    return rebook_off_plex(vcn)


def rebook_off_plex(vcn: str) -> dict:
    """Move this channel's future Plex bookings to CouchElephant. A booking is
    cancelled in Plex only once the new guide lists the same broadcast and
    ours is booked; one with no match stays with Plex, and `kept` counts it."""
    from .. import passes, recorder
    from ..plex import Plex
    now = int(time.time())
    grabs = db.query("SELECT * FROM our_grabs WHERE channel_vcn = ? AND begins_at > ? "
                     "AND subscription IS NOT NULL AND subscription != ''",
                     (vcn, now + passes.LEAD_SECONDS))
    done = kept = 0
    plex = None
    try:
        for g in grabs:
            row = db.one(
                "SELECT a.*, p.title, p.grandparent_title, p.rating_key, p.teams "
                "FROM airings a JOIN programs p ON p.guid = a.program_guid "
                "WHERE a.channel_vcn = ? AND p.guid NOT LIKE 'plex://%' "
                "AND ABS(a.begins_at - ?) <= ? AND COALESCE(a.drm, 0) = 0 "
                "ORDER BY ABS(a.begins_at - ?) LIMIT 1",
                (vcn, g["begins_at"], SLOT_SLACK, g["begins_at"]))
            if not row or recorder.why_unavailable():
                kept += 1
                continue
            if plex is None:
                plex = Plex(db.get_setting("plex_url"), db.get_setting("plex_token"))
            try:
                plex.delete_subscription(g["subscription"])
            except Exception as e:  # noqa: BLE001
                # Already gone from Plex is as good as cancelled.
                if getattr(e, "status", None) != 404:
                    log.warning("a Plex booking could not be cancelled for a move (%s)",
                                type(e).__name__)
                    kept += 1
                    continue
            passes.forget(g["airing_id"])
            recorder.book(row, g["source"] or "manual", pass_id=g["pass_id"],
                          pass_uid=g["pass_uid"])
            done += 1
    finally:
        if plex is not None:
            plex.close()
    _notice(vcn, done, kept, now)
    return {"rebooked": done, "kept": kept}


def _notice(vcn, done, kept, now) -> None:
    """Tell the person what the move did. Stays until they dismiss it."""
    from .. import health
    if not (done or kept):
        return
    name = (db.one("SELECT COALESCE(title, call_sign, vcn) n FROM channels WHERE vcn = ?",
                   (vcn,)) or {"n": vcn})["n"]
    bits = []
    if done:
        bits.append(f"{done} upcoming recording{'s' if done != 1 else ''} moved from "
                    "Plex to CouchElephant")
    if kept:
        bits.append(f"{kept} could not be matched in the new guide and "
                    f"{'stay' if kept != 1 else 'stays'} with Plex")
    health.record([{
        "code": "rebooked_off_plex", "severity": health.TIP,
        "title": f"{name} now takes its guide from another source",
        "detail": "; ".join(bits).capitalize() + ".",
        "hint": "CouchElephant records this channel from now on.",
    }], now, owns=frozenset(("rebooked_off_plex",)))


def _by_tvg_id(ch, gcs):
    """Rule 1: the playlist's tvg-id is an XMLTV channel id. Exact compare
    (case counts) after stripping stray spaces. Two matches is a guess, so no."""
    want = (ch["tvg_id"] or "").strip()
    if not want:
        return None
    hits = {g["id"] for g in gcs if g["kind"] == "xmltv" and g["ext_id"] == want}
    return hits.pop() if len(hits) == 1 else None


def _by_number(ch, gcs):
    """Rule 2: an SD lineup number is the box's GuideNumber."""
    hits = [g["id"] for g in gcs if g["kind"] == "sd" and g["number_hint"] == ch["vcn"]]
    return hits[0] if len(hits) == 1 else None


def _by_name(ch, gcs):
    """Rule 3: name or call sign agree. Two candidates is a guess, so no."""
    mine = {normal(ch["title"]), normal(ch["call_sign"])} - {""}
    hits = {g["id"] for g in gcs
            if mine & ({normal(g["name"]), normal(g["callsign"])} - {""})}
    return hits.pop() if len(hits) == 1 else None


RULES = [("tvg-id", _by_tvg_id), ("number", _by_number), ("name", _by_name)]


def link_all(source_id: int | None = None) -> dict:
    """Derive links for channels that have none. A working automatic link is
    kept while its guide channel and enabled source still exist. Every guide
    channel is a candidate, so a scoped run agrees with a full one; the scope
    only picks which matches get written. Returns the counts over every
    channel afterwards."""
    with db.tx() as c:
        gcs = c.execute(
            "SELECT g.*, s.kind FROM guide_channels g JOIN guide_sources s "
            "ON s.id = g.source_id WHERE s.enabled = 1 ORDER BY g.id").fetchall()
        by_id = {g["id"]: g for g in gcs}
        # A link to a guide channel that is gone is cleared, a user's too: it
        # goes back to automatic, not to "no guide". An automatic link is also
        # cleared when its source is off. A user link into a source that is
        # only off stays, so turning the source back on finds it.
        exists = {r[0] for r in c.execute("SELECT id FROM guide_channels")}
        for ch in c.execute("SELECT vcn, guide_channel_id, guide_link_by FROM "
                            "channels WHERE guide_channel_id IS NOT NULL").fetchall():
            gid = ch["guide_channel_id"]
            if gid not in exists or (gid not in by_id and ch["guide_link_by"] != "user"):
                c.execute("UPDATE channels SET guide_channel_id = NULL, "
                          "guide_link_by = NULL WHERE vcn = ?", (ch["vcn"],))
        todo = c.execute("SELECT * FROM channels WHERE guide_channel_id IS NULL "
                         "AND guide_link_by IS NULL").fetchall()
        for ch in todo:
            # A channel Plex guides is never linked by a rule: a name match
            # would stop Plex recording it and book its shows twice.
            if plex_guided(ch):
                continue
            for rule, fn in RULES:
                gid = fn(ch, gcs)
                if gid:
                    if source_id is None or by_id[gid]["source_id"] == source_id:
                        c.execute("UPDATE channels SET guide_channel_id = ?, "
                                  "guide_link_by = ? WHERE vcn = ?",
                                  (gid, rule, ch["vcn"]))
                    break
        n = c.execute("SELECT COUNT(*) FROM channels WHERE guide_channel_id IS NOT NULL"
                      ).fetchone()[0]
        total = c.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
    return {"linked": n, "unlinked": total - n}
