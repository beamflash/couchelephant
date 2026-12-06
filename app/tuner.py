"""The tuner side of the app. HDHomeRun boxes and M3U playlists, and everything
that knows that is here and in `tunerbox.py`.

A channel is a plain HTTP stream at `<box>:5004/auto/v<number>` (or the URL the
box's own lineup gives), so there is no driver and nothing to install. Several
boxes may be set; every function here reads them through `allowed_boxes`, the
one place that can limit how many may be used.
"""
import threading
import time

from . import db, tunerbox

NO_ADDRESS = "No tuner address is set. Add one in Settings, Recording, CouchElephant DVR."


class TunerError(RuntimeError):
    """Something a person can read. Never a bare status code."""


class NoTunerFree(TunerError):
    """Every tuner is in use. Worth trying again; nothing is broken."""


# CouchElephant's own streams: job id -> (box id, channel). The recorder says
# when one opens and closes, so a busy tuner can be told ours from Plex's.
_holds: dict[int, tuple[int, str]] = {}
_hold_lock = threading.Lock()

# Set by the recorder: a job id to the words for its tuner ("Recording: ...").
describe_hold = None
# Set by the recorder: a job id to {"session", "vcn", "kind"} for its tuner.
describe_session = None


def allowed_boxes():
    """The boxes that may be used. Every enabled box today; the only place a
    limit on the count belongs."""
    return tunerbox.rows(enabled_only=True)


# Set by the recorder: called with (old box id, new box id) after a merge.
box_merged = None


def _moved(old_id: int, new_id: int) -> None:
    """Two rows became one: our streams on the deleted row are on the kept one."""
    with _hold_lock:
        for j, (b, v) in list(_holds.items()):
            if b == old_id:
                _holds[j] = (new_id, v)
    if box_merged:
        box_merged(old_id, new_id)


tunerbox.merged = _moved


def hold(job_id: int, box_id: int, vcn: str) -> None:
    with _hold_lock:
        _holds[job_id] = (box_id, str(vcn))


def transfer(old_job_id: int, new_job_id: int) -> None:
    """Move a held tuner from one job to another without releasing it."""
    with _hold_lock:
        held = _holds.pop(old_job_id, None)
        if held is not None:
            _holds[new_job_id] = held


def reserve(job_id: int, box, vcn: str) -> bool:
    """Take one of a playlist's streams for a job, in one step, so two jobs
    cannot both see the last one free. False when none is left."""
    with _hold_lock:
        taken = [j for j, (b, _) in _holds.items() if b == box["id"] and j != job_id]
        if len(taken) >= (box["tuner_count"] or 1):
            return False
        _holds[job_id] = (box["id"], str(vcn))
        return True


def release(job_id: int) -> None:
    with _hold_lock:
        _holds.pop(job_id, None)


def is_held(job_id: int) -> bool:
    with _hold_lock:
        return job_id in _holds


def _held_on(box_id: int) -> list[tuple[int, str]]:
    with _hold_lock:
        return [(j, v) for j, (b, v) in _holds.items() if b == box_id]


def refusal(c: dict) -> str | None:
    """Why this channel cannot be recorded here, or None if it can."""
    if c.get("DRM"):
        return "This channel is encrypted and cannot be recorded."
    # ATSC 3.0. The sound is AC-4, which ffmpeg cannot decode, so the viewing
    # copy would be silent. Every such station has an ATSC 1.0 twin.
    if (c.get("AudioCodec") or "").upper() == "AC4":
        return ("This is an ATSC 3.0 channel, which CouchElephant cannot record "
                "yet. Record the same station on its ordinary channel number.")
    return None


def _hand_built(box, vcn: str) -> str:
    """Where a channel streams from when the lineup cannot be asked, so a
    recording does not fail on a lineup request that timed out."""
    hostport = box["address"].split("://", 1)[1]
    host, _, port = hostport.partition(":")
    if port and port != "80":
        # Not a real HDHomeRun (Threadfin, an emulator): it streams on the
        # port it answers on.
        return f"{box['address']}/auto/v{vcn}"
    return f"http://{host}:5004/auto/v{vcn}"


def _carry(boxes, vcn: str):
    """The boxes that carry a channel: ([(box, stale, url)], refusals)."""
    lists = [b for b in boxes if tunerbox.is_m3u(b)]
    if lists:
        carry, refusals = _carry([b for b in boxes if not tunerbox.is_m3u(b)], vcn) \
            if len(lists) < len(boxes) else ([], [])
        for b in lists:
            row = next((r for r in tunerbox.lineup(b)[0]
                        if str(r.get("GuideNumber")) == str(vcn)), None)
            if row:
                carry.append((b, False, row["URL"]))
        return carry, refusals
    lineups = tunerbox.lineups(boxes)
    if not any(rows for rows, _ in lineups.values()):
        # Nobody could say. Every box is tried at the usual address, so a box
        # with no lineup records as it always did.
        return [(b, False, _hand_built(b, vcn)) for b in boxes], []
    carry, refusals, maybe = [], [], []
    for b in boxes:
        rows, stale = lineups[b["id"]]
        if stale and not rows:
            # Never read, or not in the last hour: it may carry the channel,
            # so it stays on the list, last, at the usual address. Only a
            # box that is there: a dead one carries nothing.
            maybe.append(b)
            continue
        row = next((r for r in rows if str(r.get("GuideNumber")) == str(vcn)), None)
        if not row:
            continue
        why = refusal(row)
        if why:
            refusals.append(why)
            continue
        carry.append((b, stale, row.get("URL") or _hand_built(b, vcn)))
    # One status read for them all, shared with the pick that follows.
    tunerbox.statuses(maybe)
    unknown = [(b, True, _hand_built(b, vcn)) for b in maybe if _answered(b, True)]
    return carry + unknown, refusals


def _answered(box, stale_ok: bool = False) -> bool:
    """The box spoke within the hour, its lineup is not stale (unless
    `stale_ok`) and its last status read got an answer."""
    if tunerbox.is_m3u(box):
        return True
    return bool(box["last_seen"] and box["last_seen"] >= time.time() - 3600
                and (stale_ok or not tunerbox.lineup_is_stale(box))
                and not tunerbox.unreachable(box))


def _free_on(box, st) -> int:
    if st is not None:
        return sum(1 for t in st if not t.get("VctNumber") and not t.get("Frequency"))
    # No /status.json. Guess from the count only for a box that is there; one
    # that did not answer at all has nothing free.
    if tunerbox.unreachable(box) or not _answered(box):
        return 0
    return max(0, _count(box, st) - len(_held_on(box["id"])))


def _count(box, st=None) -> int:
    """How many tuners a box has: what it says, else what its status lists."""
    if box["tuner_count"]:
        return box["tuner_count"]
    st = st if st is not None else tunerbox.status(box)
    return len(st or [])


def pick(vcn: str) -> list:
    """The boxes to try for a channel, best first, as (box, stream URL).

    Only boxes that carry it. The most free tuners first; a box that does not
    report its tuners (some emulators) counts what we hold on it and goes after
    the ones that did; a box whose lineup is stale goes last of all.
    """
    boxes = allowed_boxes()
    if not boxes:
        raise TunerError(NO_ADDRESS)
    carry, refusals = _carry(boxes, vcn)
    if not carry:
        raise TunerError(refusals[0] if refusals else f"No tuner carries channel {vcn}.")
    sts = tunerbox.statuses([b for b, _, _ in carry])
    prefer = {"hdhr": "hdhr", "iptv": "m3u"}.get(db.get_setting("prefer_kind") or "")
    keyed = []
    for i, (b, stale, url) in enumerate(carry):
        st = sts[b["id"]]
        full = tunerbox.is_m3u(b) and _free_on(b, st) == 0
        if full:
            continue            # our own limit: no point in trying it
        want = 0 if prefer is None or (b["kind"] or "hdhr") == prefer else 1
        keyed.append(((want, stale, st is None, -_free_on(b, st),
                       len(_held_on(b["id"])), i), b, url))
    if not keyed:
        raise NoTunerFree("Every tuner is in use.")
    keyed.sort(key=lambda k: k[0])
    return [(b, url) for _, b, url in keyed]


def carrying(vcn: str) -> set[int]:
    """The ids of every box that carries a channel, full or not."""
    boxes = allowed_boxes()
    return {b["id"] for b, _, _ in _carry(boxes, vcn)[0]} if boxes else set()


def check(vcn: str, later: bool = False) -> None:
    """Raises if the channel cannot be recorded or watched, in words. A booking
    is about later (later=True): every tuner busy now does not refuse it."""
    try:
        pick(vcn)
    except NoTunerFree:
        if not later:
            raise


def free(vcn: str | None = None, hdhr_only: bool = False) -> int:
    """Free tuners across every box, or across the boxes that carry a channel.
    hdhr_only leaves out playlists: their streams are ours, not Plex's."""
    boxes = allowed_boxes()
    if hdhr_only:
        boxes = [b for b in boxes if not tunerbox.is_m3u(b)]
    if not boxes:
        raise TunerError(NO_ADDRESS)
    if vcn is not None:
        boxes = [b for b, _, _ in _carry(boxes, vcn)[0]]
        if not boxes:
            raise TunerError(f"No tuner carries channel {vcn}.")
    sts = tunerbox.statuses(boxes)
    return sum(_free_on(b, sts[b["id"]]) for b in boxes)


def no_room_for(vcn: str, connecting_ids_fn) -> bool:
    """True when no tuner on any box carrying `vcn` is free after counting
    still-connecting captures returned by `connecting_ids_fn(box_ids)`."""
    boxes = allowed_boxes()
    if not boxes:
        raise TunerError(NO_ADDRESS)
    carry_boxes = [b for b, _, _ in _carry(boxes, vcn)[0]]
    if not carry_boxes:
        raise TunerError(f"No tuner carries channel {vcn}.")
    sts = tunerbox.statuses(carry_boxes)
    free_in_st = sum(_free_on(b, sts[b["id"]]) for b in carry_boxes)
    box_ids = {b["id"] for b in carry_boxes}
    conn = connecting_ids_fn(box_ids)
    if free_in_st - len(conn) <= 0:
        return True
    if all(sts[b["id"]] is not None and not tunerbox.is_m3u(b) for b in carry_boxes):
        total_in_st = sum(len(sts[b["id"]]) for b in carry_boxes)
        with _hold_lock:
            held = {j for j, (bid, _) in _holds.items() if bid in box_ids}
        if total_in_st - len(conn | held) <= 0:
            return True
    return False


def free_by_channel() -> dict[str, int]:
    """Free tuners for every channel in the lineup, from one status read of
    every box: per channel, the free count on the boxes that carry it."""
    boxes = allowed_boxes()
    if not boxes:
        return {}
    sts = tunerbox.statuses(boxes)
    free_on = {b["id"]: _free_on(b, sts[b["id"]]) for b in boxes}
    lineups = tunerbox.lineups([b for b in boxes if not tunerbox.is_m3u(b)])
    out: dict[str, int] = {}
    for b in boxes:
        rows = tunerbox.lineup(b)[0] if tunerbox.is_m3u(b) else lineups.get(b["id"], ([], False))[0]
        for row in rows or []:
            vcn = str(row.get("GuideNumber") or "")
            if not vcn or refusal(row):
                continue
            out[vcn] = out.get(vcn, 0) + free_on[b["id"]]
    return out


def total() -> int:
    """Tuners across every enabled box that answered within the last hour."""
    cutoff = time.time() - 3600
    return sum(_count(b) for b in allowed_boxes()
               if tunerbox.is_m3u(b) or (b["last_seen"] and b["last_seen"] >= cutoff))


def refused_channels() -> set[str]:
    """Channels every box that carries them refuses (encrypted, ATSC 3.0)."""
    carried, refused = set(), set()
    boxes = allowed_boxes()
    got = tunerbox.lineups(boxes)
    for b in boxes:
        for c in got[b["id"]][0]:
            vcn = str(c.get("GuideNumber"))
            if refusal(c):
                refused.add(vcn)
            else:
                carried.add(vcn)
    return refused - carried


def box_tuners(box) -> list[dict]:
    """One line per tuner of a box: free, ours (with what for) or in use by
    another app. Ours is told by what CouchElephant holds on this box."""
    st = tunerbox.status(box)
    mine = _held_on(box["id"])
    out = []

    def line(job, v):
        text = describe_hold(job) if describe_hold else None
        said = (describe_session(job) if describe_session else None) or {}
        return {"state": "ours", "label": text or f"Live: {v}", **said}

    def ours(vcn):
        for i, (job, v) in enumerate(mine):
            if v == str(vcn):
                mine.pop(i)
                return line(job, v)
        return None

    if st is None:
        # No /status.json: all we know is what we hold.
        for job, v in mine:
            out.append(line(job, v))
        out += [{"state": "free", "label": "Free"} for _ in range(max(0, _count(box) - len(mine)))]
        return out
    for t in st:
        vcn = t.get("VctNumber")
        if not vcn and not t.get("Frequency"):
            out.append({"state": "free", "label": "Free"})
        else:
            out.append((vcn and ours(vcn)) or
                       {"state": "other", "label": "In use by another app"})
    return out
