"""A guide with thousands of channels and programs of uneven length.

The Apple TV guide pages 60 rows at a time and evicts the ones far behind the
cursor, so a test that holds Down needs a lineup long enough to page and evict.
The demo lineup is a dozen rows. This one is as long as you ask, with channel
numbers that look real (majors 2 to 999, some with minors .1 to .4) and a day
of programs per channel whose lengths differ, so rows do not line up.

Everything is seeded: the same n and seed give the same lineup.
"""
import random
import time

from app.guides import index as guide_index

MADE_BY = "bigguide"
LENGTHS = (15, 30, 45, 60, 90, 120, 180)       # program lengths, minutes
_PREFIX = "bg-"
_WORDS = ("Morning", "Evening", "Late", "Classic", "Live", "Weekend", "Nightly",
          "Daily", "Great", "Local", "Prime", "Open", "Sunday", "City")
_THINGS = ("News", "Movie", "Sports", "Kitchen", "Mystery", "Garden", "Cartoons",
           "Weather", "Court", "Music", "Review", "Trails", "Docket", "Hour")
_CALLS = ("KA", "KB", "KC", "KD", "WA", "WB", "WC", "WD", "WE", "KF", "WG", "KH")


def _numbers(n: int, rng: random.Random, avoid: set[str]) -> list[str]:
    """n unique channel numbers, sorted as the guide sorts them."""
    majors = list(range(2, 1000))
    rng.shuffle(majors)
    plain = [str(m) for m in majors if str(m) not in avoid]
    minors = [f"{m}.{k}" for m in majors for k in (1, 2, 3, 4) if f"{m}.{k}" not in avoid]
    rng.shuffle(minors)
    want_plain = min(len(plain), -(-n * 6 // 10))
    chosen = plain[:want_plain] + minors[: n - want_plain]
    if len(chosen) < n:
        chosen += plain[want_plain: want_plain + (n - len(chosen))]
    if len(chosen) < n:
        raise ValueError(f"only {len(chosen)} channel numbers are free, {n} asked")
    chosen = chosen[:n]
    chosen.sort(key=guide_index.parse_vcn)
    return chosen


def big_lineup(n: int, seed: int = 7, avoid: set[str] | None = None,
               now: int | None = None) -> list[dict]:
    """n channels in lineup order. Each is {"number", "call", "name",
    "programs": [{"id", "title", "begins_at", "ends_at"}, ...]} with programs
    that start before now and run past a day on. Times are seconds since epoch."""
    now = int(now if now is not None else time.time())
    rng = random.Random(seed)
    out = []
    for number in _numbers(n, rng, set(avoid or ())):
        call = f"{rng.choice(_CALLS)}{rng.choice(_CALLS)[1]}{number.replace('.', '')}"
        name = f"{rng.choice(_WORDS)} {rng.choice(_THINGS)} {number}"
        # The first program began a while ago and is still on.
        first = rng.choice(LENGTHS)
        begins = now - rng.randint(60, first * 60 - 60)
        programs = []
        while begins < now + 24 * 3600:
            length = first if not programs else rng.choice(LENGTHS)
            ends = begins + length * 60
            programs.append({"id": f"{_PREFIX}{number}-{len(programs)}",
                             "title": f"{rng.choice(_WORDS)} {rng.choice(_THINGS)}",
                             "begins_at": begins, "ends_at": ends})
            begins = ends
        out.append({"number": number, "call": call, "name": name, "programs": programs})
    return out


def _refresh(conn, vcns: list[str] | None) -> None:
    guide_index.sync_channel_metadata(conn, vcns)
    guide_index.rebuild_channel_genres(conn)
    guide_index.rebuild_channels_fts(conn)
    guide_index.rebuild_programs_fts(conn)
    guide_index.bump_meta_version()


def install(conn, n: int) -> None:
    """Write n channels and their airings as the paged /api/tv/guide serves
    them, and hide every other channel so the lineup is exactly these."""
    uninstall(conn, restore=False)
    taken = {r[0] for r in conn.execute("SELECT vcn FROM channels")}
    lineup = big_lineup(n, avoid=taken)
    now = int(time.time())
    conn.executemany(
        "INSERT INTO channels (vcn, call_sign, title, made_by, updated_at) VALUES (?,?,?,?,?)",
        [(c["number"], c["call"], c["name"], MADE_BY, now) for c in lineup])
    programs, airings = [], []
    for c in lineup:
        for p in c["programs"]:
            programs.append((p["id"], p["title"], "episode", now))
            airings.append((p["id"], p["id"], c["number"], c["call"], c["name"],
                            p["begins_at"], p["ends_at"], now))
    conn.executemany("INSERT INTO programs (guid, title, type, updated_at) VALUES (?,?,?,?)",
                     programs)
    conn.executemany(
        "INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign, channel_title,"
        " begins_at, ends_at, updated_at) VALUES (?,?,?,?,?,?,?,?)", airings)
    conn.execute("UPDATE channels SET shown = 0 WHERE COALESCE(made_by, '') != ?", (MADE_BY,))
    _refresh(conn, [c["number"] for c in lineup])


def uninstall(conn, restore: bool = True) -> None:
    """Remove the big lineup. The channels it hid show again."""
    conn.execute("DELETE FROM airings WHERE id LIKE ?", (_PREFIX + "%",))
    conn.execute("DELETE FROM programs WHERE guid LIKE ?", (_PREFIX + "%",))
    conn.execute("DELETE FROM channels WHERE made_by = ?", (MADE_BY,))
    if restore:
        _refresh(conn, None)


def numbers(conn) -> list[str]:
    """The installed lineup's numbers, in lineup order."""
    rows = conn.execute("SELECT vcn FROM channels WHERE made_by = ? "
                        "ORDER BY vcn_major, vcn_minor, vcn", (MADE_BY,)).fetchall()
    return [r[0] for r in rows]
