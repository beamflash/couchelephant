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
        was_plex = bool(ch) and plex_guided(ch)
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'user' "
                  "WHERE vcn = ?", (guide_channel_id, vcn))
        src = c.execute("SELECT s.id, s.kind FROM guide_channels g JOIN guide_sources s "
                        "ON s.id = g.source_id WHERE g.id = ?",
                        (guide_channel_id,)).fetchone() if guide_channel_id else None
    if not (was_plex and src and src["kind"] != "plex"):
        return {"rebooked": 0, "waiting": 0}
    # The new guide's airings for this channel are only written when its
    # source runs, so run it now. If a run is already going, the move waits
    # for the next guide run; nothing is called unmatched meanwhile.
    from . import Busy, refresh
    _pending(vcn, add=True)
    try:
        refresh(src["id"])          # a finished run retries every pending move
    except Busy:
        return {"rebooked": 0, "waiting": 1}
    except Exception as e:  # noqa: BLE001
        log.warning("guide source %s could not be run for a link (%s)", src["id"],
                    type(e).__name__)
        retry_moves()
    return {"rebooked": 1, "waiting": 0}


# Channels the person moved off Plex whose Plex bookings are not all settled.
_PENDING = "moves_off_plex_pending"
_LOG = "moves_off_plex_log"


def _pending(vcn, add=False) -> list:
    now = [v for v in (db.unjs(db.get_setting(_PENDING), []) or [])]
    if add and vcn not in now:
        now.append(vcn)
    elif not add and vcn in now:
        now.remove(vcn)
    else:
        return now
    db.set_setting(_PENDING, db.js(now))
    return now


def retry_moves() -> None:
    """After a guide run: settle every moved channel's remaining Plex
    bookings. A channel leaves the list once nothing is left waiting."""
    for vcn in list(db.unjs(db.get_setting(_PENDING), []) or []):
        try:
            rebook_off_plex(vcn)
        except Exception as e:  # noqa: BLE001
            log.warning("a move off Plex could not be settled (%s)", type(e).__name__)


def rebook_off_plex(vcn: str) -> dict:
    """Move this channel's future Plex bookings to CouchElephant. Ours is
    booked first and Plex's is dropped second, so a failure part way never
    leaves the broadcast unrecorded. A booking with no match in the new guide
    yet stays with Plex (`unmatched`); one Plex would not answer for stays
    too (`held`). Both are tried again on the next guide run."""
    from .. import passes, recorder
    from ..plex import Plex
    now = int(time.time())
    here = db.one("SELECT guide_channel_id g, guide_link_by b FROM channels WHERE vcn = ?",
                  (vcn,))
    if not (here and here["g"] and here["b"] == "user"):
        _pending(vcn)           # moved back or gone: nothing to settle
        return {"moved": 0, "unmatched": 0, "held": 0}
    grabs = db.query("SELECT * FROM our_grabs WHERE channel_vcn = ? AND begins_at > ? "
                     "AND subscription IS NOT NULL AND subscription != ''",
                     (vcn, now + passes.LEAD_SECONDS))
    moved = unmatched = held = 0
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
            if not row:
                unmatched += 1
                continue
            if recorder.why_unavailable():
                held += 1
                continue
            had = recorder.booked(row)
            try:
                rec_id = recorder.book(row, g["source"] or "manual", pass_id=g["pass_id"],
                                       pass_uid=g["pass_uid"])
            except Exception as e:  # noqa: BLE001
                log.warning("a move off Plex could not book (%s)", type(e).__name__)
                held += 1
                continue
            try:
                if plex is None:
                    plex = Plex(db.get_setting("plex_url"), db.get_setting("plex_token"))
                plex.delete_subscription(g["subscription"])
            except Exception as e:  # noqa: BLE001
                # Already gone is as good as canceled. Anything else: ask
                # Plex whether it still holds the booking before choosing.
                if getattr(e, "status", None) != 404:
                    still = None
                    try:
                        if plex is None:
                            plex = Plex(db.get_setting("plex_url"),
                                        db.get_setting("plex_token"))
                        still = plex.subscription_exists(g["subscription"])
                    except Exception:  # noqa: BLE001
                        still = None
                    if still is True:
                        # Plex kept it: ours would be a second one.
                        if not had:
                            recorder.cancel(rec_id)
                        held += 1
                        continue
                    if still is None:
                        # Cannot tell. A duplicate is better than none; the
                        # next sync settles it. Tried again at the next run.
                        held += 1
                        continue
            passes.forget(g["airing_id"])
            moved += 1
    finally:
        if plex is not None:
            plex.close()
    if unmatched or held:
        _pending(vcn, add=True)
    else:
        _pending(vcn)
    _notice(vcn, moved, unmatched, held, now)
    return {"moved": moved, "unmatched": unmatched, "held": held}


def _waiting(e) -> bool:
    return bool(e["unmatched"] or e["held"])


def _notice(vcn, moved, unmatched, held, now) -> None:
    """Tell the person what the moves did, every channel in one notice. The
    counts follow the real state: a waiting one that passes drops out, and a
    notice with nothing left to say closes. A dismissed notice comes back only
    when its counts change."""
    from .. import health
    row = db.one("SELECT dismissed_at, resolved_at FROM notices WHERE code = ?",
                 ("rebooked_off_plex",))
    shut = bool(row and (row["dismissed_at"] or row["resolved_at"]))
    before = db.unjs(db.get_setting(_LOG), {}) or {}
    log_ = {v: dict(e) for v, e in before.items()}
    prev = log_.get(vcn, {})
    log_[vcn] = {"moved": prev.get("moved", 0) + moved, "unmatched": unmatched, "held": held}
    if not (log_[vcn]["moved"] or unmatched or held):
        log_.pop(vcn)
    if log_ == before:
        if not log_ and not shut and row is not None:
            health.record([], now, owns=frozenset(("rebooked_off_plex",)))
        return
    if shut or row is None:
        # Back after a dismissal: what was already told stays told, except
        # what is still waiting.
        log_ = {v: e for v, e in log_.items() if v == vcn or _waiting(e)}
    db.set_setting(_LOG, db.js(log_))
    if not log_:
        health.record([], now, owns=frozenset(("rebooked_off_plex",)))
        return
    lines = []
    for v, e in log_.items():
        r = db.one("SELECT COALESCE(title, call_sign, vcn) n FROM channels WHERE vcn = ?", (v,))
        name = (r["n"] if r else "") or ""
        label = name if name.startswith(v) else f"{v} {name}".strip()
        bits = []
        if e["moved"]:
            bits.append(f"{e['moved']} upcoming recording{'s' if e['moved'] != 1 else ''} "
                        "moved from Plex to CouchElephant")
        if e["unmatched"]:
            bits.append(f"{e['unmatched']} not in the new guide yet, left with Plex "
                        "and tried again at each guide refresh")
        if e["held"]:
            bits.append(f"{e['held']} left with Plex because Plex could not be reached "
                        "or CouchElephant could not book it, tried again at each guide refresh")
        lines.append(f"{label}: " + ", ".join(bits))
    with db.tx() as c:
        c.execute("UPDATE notices SET dismissed_at = NULL WHERE code = 'rebooked_off_plex'")
    health.record([{
        "code": "rebooked_off_plex", "severity": health.TIP,
        "title": "Channels moved off the Plex guide",
        "detail": "; ".join(lines) + ".",
        "hint": "CouchElephant records a moved channel from now on.",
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
    """Rule 2: an SD lineup number is the box's GuideNumber. SiliconDust's own
    guide is made for this house's boxes, so a playlist channel that happens to
    have the number is not in it."""
    kinds = ("sd",) if ch["made_by"] == "m3u" else ("sd", "hdhomerun")
    hits = [g["id"] for g in gcs if g["kind"] in kinds and g["number_hint"] == ch["vcn"]]
    return hits[0] if len(hits) == 1 else None


def _by_name(ch, gcs):
    """Rule 3: name or call sign agree. Two candidates is a guess, so no."""
    mine = {normal(ch["title"]), normal(ch["call_sign"])} - {""}
    hits = {g["id"] for g in gcs
            if mine & ({normal(g["name"]), normal(g["callsign"])} - {""})}
    return hits.pop() if len(hits) == 1 else None


RULES = [("tvg-id", _by_tvg_id), ("number", _by_number), ("name", _by_name)]


def drop_guide_row(c, gid: int) -> None:
    """A guide channel its source no longer lists. Every source kind prunes
    through here, so they all agree: automatic links to it are cleared (the
    next link pass looks for a live match), and the row goes. A link the
    person set stays, and so does its row, marked stale so no rule picks it
    again and the picker can say it left the guide."""
    c.execute("UPDATE channels SET guide_channel_id = NULL, guide_link_by = NULL "
              "WHERE guide_channel_id = ? AND COALESCE(guide_link_by, '') != 'user'",
              (gid,))
    c.execute("DELETE FROM guide_channels WHERE id = ? AND NOT EXISTS "
              "(SELECT 1 FROM channels WHERE guide_channel_id = ?)", (gid, gid))
    c.execute("UPDATE guide_channels SET stale = 1 WHERE id = ?", (gid,))


def link_all(source_id: int | None = None) -> dict:
    """Derive links for channels that have none. A working automatic link is
    kept while its guide channel and enabled source still exist. Every guide
    channel is a candidate, so a scoped run agrees with a full one; the scope
    only picks which matches get written. Returns the counts over every
    channel afterwards."""
    with db.tx() as c:
        gcs = c.execute(
            "SELECT g.*, s.kind FROM guide_channels g JOIN guide_sources s "
            "ON s.id = g.source_id WHERE s.enabled = 1 AND NOT ce_kind_off(s.kind) "
            "AND g.stale = 0 "
            "ORDER BY g.id").fetchall()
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
