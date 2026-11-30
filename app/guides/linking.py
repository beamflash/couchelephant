"""Link each tuner channel to one guide channel. Each rule is small and has a
short name that is stored as guide_link_by. A link the user set is never
touched, and a doubtful match is left unlinked rather than guessed."""
import re

from .. import db


def normal(name) -> str:
    """Lowercase, no spaces or punctuation."""
    return re.sub(r"[\W_]+", "", (name or "").lower())


def set_link(vcn: str, guide_channel_id: int | None) -> None:
    """The user's choice, including 'no guide'. It sticks."""
    with db.tx() as c:
        c.execute("UPDATE channels SET guide_channel_id = ?, guide_link_by = 'user' "
                  "WHERE vcn = ?", (guide_channel_id, vcn))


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
