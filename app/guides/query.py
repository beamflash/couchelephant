"""Indexed guide metadata, group search, keyset pagination, and channel jump queries."""
from __future__ import annotations

import threading
import time

from .. import db, filters
from . import HIDDEN_OFF, MOVED_PLEX, no_guide
from . import index as guide_index

_META_CACHE_LOCK = threading.Lock()
_META_CACHE: dict[tuple[str, int, str], dict] = {}


def clear_meta_cache() -> None:
    """Clear the cached guide metadata responses."""
    with _META_CACHE_LOCK:
        _META_CACHE.clear()


def _names(show: str | None, title: str | None, sport: bool = False) -> tuple[str, str]:
    if show and title and show != title:
        return (title, show) if sport else (show, title)
    return title or show or "", ""


def _booked_slots(now: int) -> dict[tuple[str, int], str]:
    out: dict[tuple[str, int], str] = {}
    for r in db.query(
        "SELECT channel_vcn, begins_at FROM plex_grabs "
        "WHERE status IN ('scheduled', 'inprogress') AND ends_at > ?",
        (now,),
    ):
        out[(r["channel_vcn"], r["begins_at"])] = "plex"
    for r in db.query(
        "SELECT channel_vcn, begins_at FROM recordings WHERE kind = 'recording' "
        "AND recorded_by = 'couchelephant' AND state IN ('scheduled', 'recording')"
    ):
        out[(r["channel_vcn"], r["begins_at"])] = "couchelephant"
    return out


def _guide_horizon() -> tuple[int | None, int | None]:
    span = db.one(
        "SELECT (SELECT MIN(begins_at) FROM airings) AS lo, "
        "(SELECT MAX(ends_at) FROM airings) AS hi"
    )
    if not span:
        return None, None
    lo = int(span["lo"]) if span["lo"] is not None else None
    hi = int(span["hi"]) if span["hi"] is not None else None
    return lo, hi


def _parse_m3u_source(source: str) -> int | None:
    if not source.startswith("m3u:"):
        return None
    pid_s = source.split(":", 1)[1].strip()
    if pid_s.isascii() and pid_s.isdigit():
        return int(pid_s)
    return None


def _build_groups_from_counts(
    rows: list,
    *,
    cap: int | None = None,
) -> tuple[list[dict], bool]:
    named: dict[str, int] = {}
    ungrouped = 0
    for grp, cnt in rows:
        if grp is None or grp == "":
            ungrouped += cnt
        else:
            named[grp] = named.get(grp, 0) + cnt
    out = [
        {"id": name, "name": name, "count": cnt}
        for name, cnt in sorted(named.items(), key=lambda kv: (kv[0].lower(), kv[0]))
    ]
    if ungrouped > 0:
        out.append({"id": "__ungrouped__", "name": "Ungrouped", "count": ungrouped})
    if cap is not None and len(out) > cap:
        return out[:cap], True
    return out, False


def guide_meta(source: str = "all") -> dict:
    """Return filter options, channel counts, and guide time bounds."""
    norm_source = (source or "").strip() or "all"
    if norm_source.lower() == "all":
        norm_source = "all"
    elif norm_source.lower() == "antenna":
        norm_source = "antenna"

    version = guide_index.meta_version()
    cache_key = (db.DB_PATH, version, norm_source)
    with _META_CACHE_LOCK:
        cached = _META_CACHE.get(cache_key)
        if cached is not None:
            return dict(cached)

    lo, hi = _guide_horizon()
    count_rows = db.query(
        "SELECT source_kind, playlist_id, group_title, COUNT(*) AS cnt "
        "FROM channels WHERE shown = 1 "
        "GROUP BY source_kind, playlist_id, group_title"
    )
    fav_row = db.one("SELECT COUNT(*) AS cnt FROM channels WHERE shown = 1 AND is_favorite = 1")
    fav_count = int(fav_row["cnt"]) if fav_row else 0
    playlists = db.query("SELECT id, name FROM playlists WHERE enabled = 1 ORDER BY id")
    hdhr_row = db.one(
        "SELECT COUNT(*) AS cnt FROM tuner_boxes "
        "WHERE enabled = 1 AND COALESCE(kind, 'hdhr') = 'hdhr'"
    )
    hdhr_count = int(hdhr_row["cnt"]) if hdhr_row else 0

    total_channels = 0
    antenna_count = 0
    m3u_counts: dict[int, int] = {}
    m3u_group_rows: list[tuple[str | None, int]] = []
    scoped_pid = _parse_m3u_source(norm_source)

    for r in count_rows:
        cnt = int(r["cnt"])
        total_channels += cnt
        if r["source_kind"] == "m3u":
            pid = r["playlist_id"]
            if pid is not None:
                m3u_counts[pid] = m3u_counts.get(pid, 0) + cnt
            if norm_source == "all" or (scoped_pid is not None and pid == scoped_pid):
                m3u_group_rows.append((r["group_title"], cnt))
        else:
            antenna_count += cnt

    sources = [{"id": "all", "kind": "all", "name": "All", "count": total_channels}]
    if antenna_count > 0 or hdhr_count > 0:
        sources.append(
            {"id": "antenna", "kind": "antenna", "name": "Antenna", "count": antenna_count}
        )
    for pl in playlists:
        pid = int(pl["id"])
        sources.append(
            {
                "id": f"m3u:{pid}",
                "kind": "m3u",
                "playlist_id": pid,
                "name": pl["name"],
                "count": m3u_counts.get(pid, 0),
            }
        )

    curated_genres = [{"id": "all", "name": "All"}] + [
        {"id": name, "name": name} for _, name in guide_index.CURATED_GENRES
    ]

    if norm_source == "antenna":
        groups, groups_truncated = [], False
    elif scoped_pid is not None:
        groups, groups_truncated = _build_groups_from_counts(m3u_group_rows, cap=500)
    elif norm_source == "all":
        groups, groups_truncated = _build_groups_from_counts(m3u_group_rows, cap=250)
    else:
        groups, groups_truncated = [], False

    result = {
        "ok": True,
        "version": version,
        "guide_start": lo if lo is not None else 0,
        "guide_end": hi if hi is not None else 0,
        "favorites_count": fav_count,
        "total_channels": total_channels,
        "sources": sources,
        "curated_genres": curated_genres,
        "groups": groups,
        "groups_truncated": groups_truncated,
    }
    if norm_source in ("all", "antenna") or scoped_pid is not None:
        with _META_CACHE_LOCK:
            stale = [k for k in _META_CACHE if k[0] == db.DB_PATH and k[1] != version]
            for k in stale:
                _META_CACHE.pop(k, None)
            _META_CACHE[cache_key] = result
    return dict(result)


def guide_groups(source: str = "all", q: str = "", limit: int = 100) -> dict:
    """Case-insensitive substring search over IPTV group_title values."""
    norm_source = (source or "").strip() or "all"
    if norm_source.lower() == "all":
        norm_source = "all"
    elif norm_source.lower() == "antenna":
        return {"ok": True, "groups": [], "total": 0, "truncated": False}

    lim = max(1, min(500, int(limit)))
    q_norm = (q or "").strip().lower()
    scoped_pid = _parse_m3u_source(norm_source)

    if norm_source != "all" and scoped_pid is None:
        return {"ok": True, "groups": [], "total": 0, "truncated": False}

    if scoped_pid is not None:
        rows = db.query(
            "SELECT group_title, COUNT(*) AS cnt FROM channels "
            "WHERE shown = 1 AND source_kind = 'm3u' AND playlist_id = ? "
            "GROUP BY group_title",
            (scoped_pid,),
        )
    else:
        rows = db.query(
            "SELECT group_title, COUNT(*) AS cnt FROM channels "
            "WHERE shown = 1 AND source_kind = 'm3u' "
            "GROUP BY group_title"
        )

    all_groups, _ = _build_groups_from_counts([(r["group_title"], int(r["cnt"])) for r in rows])
    if q_norm:
        matched = [g for g in all_groups if q_norm in g["name"].lower()]
    else:
        matched = all_groups
    return {
        "ok": True,
        "groups": matched[:lim],
        "total": len(matched),
        "truncated": len(matched) > lim,
    }


def _parse_cursor(cursor: str | None) -> tuple[int, int, str] | None:
    if not cursor or not cursor.strip():
        return None
    parts = cursor.strip().split(":", 2)
    if len(parts) != 3:
        return None
    try:
        return (int(parts[0]), int(parts[1]), parts[2])
    except ValueError:
        return None


def _format_cursor(row) -> str:
    return f"{row['vcn_major']}:{row['vcn_minor']}:{row['vcn']}"


def _resolve_filter(
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: bool = False,
    tab: str = "",
) -> dict:
    tab_low = (tab or "").strip().lower()
    fav = bool(favorites)
    raw_cat = (category or "").strip()
    raw_kind = (category_kind or "").strip().lower()

    if tab_low == "favorites" and not fav:
        fav = True
    elif tab_low == "news" and (not raw_cat or raw_cat.lower() == "all"):
        raw_cat = "News"
        raw_kind = "genre"
    elif tab_low == "sports" and (not raw_cat or raw_cat.lower() == "all"):
        raw_cat = "Sports"
        raw_kind = "genre"

    raw_source = (source or "").strip()
    fallback_applied = False
    resolved_source = "all"
    playlist_id: int | None = None

    if not raw_source or raw_source.lower() == "all":
        resolved_source = "all"
    elif raw_source.lower() == "antenna":
        has_ant = db.one(
            "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'antenna' LIMIT 1"
        )
        has_hdhr = db.one(
            "SELECT 1 FROM tuner_boxes WHERE enabled = 1 AND COALESCE(kind, 'hdhr') = 'hdhr' LIMIT 1"
        )
        if has_ant or has_hdhr:
            resolved_source = "antenna"
        else:
            resolved_source = "all"
            fallback_applied = True
    else:
        pid = _parse_m3u_source(raw_source)
        exists = False
        if pid is not None:
            exists = bool(
                db.one("SELECT 1 FROM playlists WHERE id = ? AND enabled = 1", (pid,))
                or db.one(
                    "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                    "AND playlist_id = ? LIMIT 1",
                    (pid,),
                )
            )
        if exists and pid is not None:
            resolved_source = f"m3u:{pid}"
            playlist_id = pid
        else:
            resolved_source = "all"
            fallback_applied = True
            # Reset category if the saved playlist disappeared so we don't apply its group elsewhere.
            if raw_cat and raw_cat.lower() != "all" and raw_kind == "group":
                raw_cat = "all"
                raw_kind = ""

    def _group_exists(cat_name: str, pid_scope: int | None) -> bool:
        if cat_name == "__ungrouped__":
            if pid_scope is not None:
                return bool(
                    db.one(
                        "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                        "AND playlist_id = ? AND group_title IS NULL LIMIT 1",
                        (pid_scope,),
                    )
                    or db.one(
                        "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                        "AND playlist_id = ? AND group_title = '' LIMIT 1",
                        (pid_scope,),
                    )
                )
            return bool(
                db.one(
                    "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                    "AND group_title IS NULL LIMIT 1"
                )
                or db.one(
                    "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                    "AND group_title = '' LIMIT 1"
                )
            )
        if pid_scope is not None:
            return bool(
                db.one(
                    "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                    "AND playlist_id = ? AND group_title = ? LIMIT 1",
                    (pid_scope, cat_name),
                )
            )
        return bool(
            db.one(
                "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                "AND group_title = ? LIMIT 1",
                (cat_name,),
            )
        )

    def _playlist_has_any_group(pid_scope: int) -> bool:
        return bool(
            db.one(
                "SELECT 1 FROM channels WHERE shown = 1 AND source_kind = 'm3u' "
                "AND playlist_id = ? AND group_title IS NOT NULL AND group_title != '' LIMIT 1",
                (pid_scope,),
            )
        )

    resolved_cat = "all"
    resolved_kind = ""
    genre_bit = 0
    genre_names = dict(guide_index.CURATED_GENRES)

    if raw_cat and raw_cat.lower() != "all":
        if raw_kind == "genre":
            bit = guide_index.GENRE_BIT_BY_NAME.get(raw_cat)
            if bit:
                genre_bit = bit
                resolved_cat = genre_names[bit]
                resolved_kind = "genre"
            else:
                fallback_applied = True
        elif raw_kind == "group":
            if resolved_source != "antenna" and _group_exists(raw_cat, playlist_id):
                resolved_cat = raw_cat
                resolved_kind = "group"
            else:
                fallback_applied = True
        else:
            if resolved_source == "antenna":
                bit = guide_index.GENRE_BIT_BY_NAME.get(raw_cat)
                if bit:
                    genre_bit = bit
                    resolved_cat = genre_names[bit]
                    resolved_kind = "genre"
                else:
                    fallback_applied = True
            elif playlist_id is not None:
                if _group_exists(raw_cat, playlist_id):
                    resolved_cat = raw_cat
                    resolved_kind = "group"
                elif not _playlist_has_any_group(playlist_id):
                    bit = guide_index.GENRE_BIT_BY_NAME.get(raw_cat)
                    if bit:
                        genre_bit = bit
                        resolved_cat = genre_names[bit]
                        resolved_kind = "genre"
                    else:
                        fallback_applied = True
                else:
                    fallback_applied = True
            else:
                bit = guide_index.GENRE_BIT_BY_NAME.get(raw_cat)
                if bit:
                    genre_bit = bit
                    resolved_cat = genre_names[bit]
                    resolved_kind = "genre"
                elif _group_exists(raw_cat, None):
                    resolved_cat = raw_cat
                    resolved_kind = "group"
                else:
                    fallback_applied = True

    return {
        "source": resolved_source,
        "playlist_id": playlist_id,
        "category": resolved_cat,
        "category_kind": resolved_kind,
        "genre_bit": genre_bit,
        "favorites": fav,
        "fallback_applied": fallback_applied,
    }


_CH_COLS = (
    "c.vcn, c.call_sign, c.title, c.logo_path, c.custom_logo, "
    "c.source_kind, c.playlist_id, c.group_title, c.is_favorite, "
    "c.vcn_major, c.vcn_minor, c.guide_channel_id, c.guide_link_by, c.made_by"
)


def _channel_clauses(
    resolved: dict,
    chosen: list[str],
    dropped: list[str],
    *,
    group_val: tuple[str, str | None] | None = None,
) -> tuple[str, list[str], list]:
    """Build FROM/WHERE predicates aligned with the partial browse indexes."""
    genre_bit = resolved["genre_bit"]
    if genre_bit:
        from_sql = "channel_genres cg JOIN channels c ON c.vcn = cg.channel_vcn"
        where = ["cg.genre_bit = ?", "c.shown = 1"]
        args: list = [genre_bit]
    else:
        from_sql = "channels c"
        where = ["c.shown = 1"]
        args = []

    src = resolved["source"]
    if src == "antenna":
        where.append("c.source_kind = 'antenna' AND c.playlist_id IS NULL")
    elif resolved["playlist_id"] is not None:
        if resolved["category_kind"] == "group" and not genre_bit:
            where.append("c.playlist_id = ?")
            args.append(resolved["playlist_id"])
            if resolved["category"] == "__ungrouped__":
                where.append("c.source_kind = 'm3u'")
        else:
            where.append("c.source_kind = 'm3u' AND c.playlist_id = ?")
            args.append(resolved["playlist_id"])

    if resolved["category_kind"] == "group":
        if src == "all":
            where.append("c.source_kind = 'm3u'")
        if group_val is not None:
            op, val = group_val
            if op == "IS NULL":
                where.append("c.group_title IS NULL")
            else:
                where.append("c.group_title = ?")
                args.append(val)
        elif resolved["category"] != "__ungrouped__":
            where.append("c.group_title = ?")
            args.append(resolved["category"])

    if resolved["favorites"]:
        where.append("c.is_favorite = 1")

    if chosen:
        where.append("c.vcn IN (" + ",".join("?" for _ in chosen) + ")")
        args.extend(chosen)
    if dropped:
        where.append("c.vcn NOT IN (" + ",".join("?" for _ in dropped) + ")")
        args.extend(dropped)

    return from_sql, where, args


def _query_channel_rows(
    resolved: dict,
    chosen: list[str],
    dropped: list[str],
    *,
    cmp_op: str = "",
    cmp_key: tuple[int, int, str] | None = None,
    desc: bool = False,
    limit: int = 61,
) -> list:
    genre_bit = resolved["genre_bit"]
    key_expr = (
        "(cg.vcn_major, cg.vcn_minor, cg.channel_vcn)"
        if genre_bit
        else "(c.vcn_major, c.vcn_minor, c.vcn)"
    )
    order_expr = (
        "cg.vcn_major DESC, cg.vcn_minor DESC, cg.channel_vcn DESC"
        if genre_bit and desc
        else "cg.vcn_major, cg.vcn_minor, cg.channel_vcn"
        if genre_bit
        else "c.vcn_major DESC, c.vcn_minor DESC, c.vcn DESC"
        if desc
        else "c.vcn_major, c.vcn_minor, c.vcn"
    )

    def _run_branch(group_val: tuple[str, str | None] | None) -> list:
        from_sql, where, args = _channel_clauses(
            resolved, chosen, dropped, group_val=group_val
        )
        if cmp_op and cmp_key is not None:
            where.append(f"{key_expr} {cmp_op} (?, ?, ?)")
            args.extend(cmp_key)
        sql = (
            f"SELECT {_CH_COLS} FROM {from_sql} "
            f"WHERE {' AND '.join(where)} "
            f"ORDER BY {order_expr} LIMIT ?"
        )
        args.append(limit)
        return db.query(sql, tuple(args))

    if resolved["category_kind"] == "group" and resolved["category"] == "__ungrouped__":
        null_rows = _run_branch(("IS NULL", None))
        empty_rows = _run_branch(("=", ""))
        merged = list(null_rows) + list(empty_rows)
        merged.sort(
            key=lambda r: (r["vcn_major"], r["vcn_minor"], r["vcn"]),
            reverse=desc,
        )
        return merged[:limit]

    return list(_run_branch(None))


def _has_row_beyond(
    resolved: dict,
    chosen: list[str],
    dropped: list[str],
    *,
    cmp_op: str,
    cmp_key: tuple[int, int, str],
) -> bool:
    return bool(
        _query_channel_rows(
            resolved,
            chosen,
            dropped,
            cmp_op=cmp_op,
            cmp_key=cmp_key,
            desc=(cmp_op in ("<", "<=")),
            limit=1,
        )
    )


def _hydrate_page_channels(
    crows: list,
    *,
    base_url: str,
    start_ts: int,
    end_ts: int,
    now: int,
    genre_bit: int,
    unwatchable: set[str],
    f: str = "",
    x: str = "",
) -> list[dict]:
    if not crows:
        return []

    pl_names = {int(r["id"]): r["name"] for r in db.query("SELECT id, name FROM playlists")}
    booked = _booked_slots(now)
    vcns = [r["vcn"] for r in crows]
    frags, fargs = filters.build(filters.parse(f), filters.parse(x))

    by_vcn: dict[str, list] = {}
    for i in range(0, len(vcns), 500):
        chunk = vcns[i : i + 500]
        marks = ",".join("?" for _ in chunk)
        rows = db.query(
            f"SELECT a.id, a.channel_vcn, a.begins_at, a.ends_at, a.premiere, "
            f"COALESCE(a.drm, 0) AS drm, a.genre_mask AS a_genre_mask, "
            f"p.title, p.grandparent_title, p.section, p.genre_mask AS p_genre_mask "
            f"FROM airings a JOIN programs p ON p.guid = a.program_guid "
            f"WHERE a.channel_vcn IN ({marks}) AND a.ends_at > ? AND a.begins_at < ? "
            f"AND {HIDDEN_OFF} AND {MOVED_PLEX} {' '.join(frags)} "
            f"ORDER BY a.channel_vcn, a.begins_at, a.id",
            (*chunk, start_ts, end_ts, *fargs),
        )
        for r in rows:
            by_vcn.setdefault(r["channel_vcn"], []).append(r)

    base = base_url.rstrip("/")
    out = []
    for c in crows:
        vcn = c["vcn"]
        mine = []
        last_end = 0
        for r in by_vcn.get(vcn, ()):
            if r["begins_at"] < last_end:
                continue
            last_end = r["ends_at"]
            sport = r["section"] == "sports"
            big, small = _names(r["grandparent_title"], r["title"], sport)
            prog = {
                "id": r["id"],
                "title": big,
                "subtitle": small,
                "begins_at": r["begins_at"],
                "ends_at": r["ends_at"],
                "live": bool(r["premiere"]),
                "sport": sport,
                "drm": bool(r["drm"]),
                "recording": booked.get((vcn, r["begins_at"])),
                "recordable": not r["drm"] and vcn not in unwatchable,
            }
            if genre_bit:
                eff_mask = int(r["a_genre_mask"] or 0) | int(r["p_genre_mask"] or 0)
                prog["matches_category"] = bool(eff_mask & genre_bit)
            mine.append(prog)

        has_logo = bool((c["logo_path"] or "").strip() or (c["custom_logo"] or "").strip())
        if c["source_kind"] == "m3u" and c["playlist_id"] is not None:
            pid = int(c["playlist_id"])
            source_id = f"m3u:{pid}"
            source_name = pl_names.get(pid, "")
            group_title = c["group_title"] if c["group_title"] else None
        else:
            source_id = "antenna"
            source_name = "Antenna"
            group_title = None

        out.append(
            {
                "channel": {
                    "number": vcn,
                    "name": c["title"] or c["call_sign"] or f"Channel {vcn}",
                    "logo": f"{base}/logo/{vcn}" if has_logo else "",
                    "source_id": source_id,
                    "source_name": source_name,
                    "group_title": group_title,
                },
                "watchable": vcn not in unwatchable,
                "no_guide": no_guide(c),
                "favorite": bool(c["is_favorite"]),
                "programs": mine,
            }
        )
    return out


def guide_page(
    *,
    base_url: str = "",
    limit: int = 60,
    cursor: str = "",
    direction: str = "after",
    anchor: str = "",
    vcns: str = "",
    start: int | None = None,
    hours: int = 6,
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: int | bool = 0,
    f: str = "",
    x: str = "",
    tab: str = "",
    unwatchable: set[str] | None = None,
) -> dict:
    """Return a paginated, filtered guide window with zero N+1 queries."""
    vcn_list = [v.strip() for v in (vcns or "").split(",") if v.strip()]
    if len(vcn_list) > 60:
        raise ValueError("Too many channels requested (max 60).")

    lim = max(1, min(100, int(limit)))
    span_hours = max(1, min(24, int(hours)))
    now = int(time.time())
    start_ts = int(start) if start is not None else now
    end_ts = start_ts + span_hours * 3600
    lo, hi = _guide_horizon()

    resolved = _resolve_filter(
        source=source,
        category=category,
        category_kind=category_kind,
        favorites=bool(int(favorites)) if isinstance(favorites, (int, str)) and str(favorites).isdigit() else bool(favorites),
        tab=tab,
    )
    inc_tokens = filters.parse(f)
    exc_tokens = filters.parse(x)
    chosen = [t.split(":", 1)[1] for t in inc_tokens if t.startswith("channel:") and t.split(":", 1)[1]]
    dropped = [t.split(":", 1)[1] for t in exc_tokens if t.startswith("channel:") and t.split(":", 1)[1]]

    dir_norm = (direction or "after").strip().lower()
    if dir_norm not in ("after", "before", "around"):
        dir_norm = "after"

    if vcn_list:
        marks = ",".join("?" for _ in vcn_list)
        crows = db.query(
            f"SELECT {_CH_COLS} FROM channels c "
            f"WHERE c.shown = 1 AND c.vcn IN ({marks}) "
            f"ORDER BY c.vcn_major, c.vcn_minor, c.vcn",
            tuple(vcn_list),
        )
        has_prev = False
        has_next = False
        prev_cursor = None
        next_cursor = None
    elif dir_norm == "around" and (anchor or "").strip():
        anc = anchor.strip()
        row = db.one(
            "SELECT vcn_major, vcn_minor, vcn FROM channels WHERE vcn = ? AND shown = 1",
            (anc,),
        )
        if row:
            target_key = (int(row["vcn_major"]), int(row["vcn_minor"]), row["vcn"])
        else:
            maj, mino = guide_index.parse_vcn(anc)
            target_key = (maj, mino, anc)

        before_limit = min(10, lim // 5)
        if before_limit > 0:
            before_fetched = _query_channel_rows(
                resolved,
                chosen,
                dropped,
                cmp_op="<",
                cmp_key=target_key,
                desc=True,
                limit=before_limit + 1,
            )
            has_prev = len(before_fetched) > before_limit
            before_rows = list(reversed(before_fetched[:before_limit]))
        else:
            has_prev = _has_row_beyond(
                resolved, chosen, dropped, cmp_op="<", cmp_key=target_key
            )
            before_rows = []

        after_limit = max(1, lim - len(before_rows))
        after_fetched = _query_channel_rows(
            resolved,
            chosen,
            dropped,
            cmp_op=">=",
            cmp_key=target_key,
            desc=False,
            limit=after_limit + 1,
        )
        has_next = len(after_fetched) > after_limit
        after_rows = after_fetched[:after_limit]
        crows = before_rows + after_rows
        prev_cursor = _format_cursor(crows[0]) if crows else None
        next_cursor = _format_cursor(crows[-1]) if crows else None
    elif dir_norm == "before":
        parsed_cursor = _parse_cursor(cursor)
        if parsed_cursor is None:
            crows = []
            has_prev = False
            has_next = False
            prev_cursor = None
            next_cursor = None
        else:
            fetched = _query_channel_rows(
                resolved,
                chosen,
                dropped,
                cmp_op="<",
                cmp_key=parsed_cursor,
                desc=True,
                limit=lim + 1,
            )
            has_prev = len(fetched) > lim
            crows = list(reversed(fetched[:lim]))
            if crows:
                last = crows[-1]
                has_next = _has_row_beyond(
                    resolved,
                    chosen,
                    dropped,
                    cmp_op=">",
                    cmp_key=(int(last["vcn_major"]), int(last["vcn_minor"]), last["vcn"]),
                )
            else:
                has_next = _has_row_beyond(
                    resolved, chosen, dropped, cmp_op=">=", cmp_key=parsed_cursor
                )
            prev_cursor = _format_cursor(crows[0]) if crows else None
            next_cursor = _format_cursor(crows[-1]) if crows else None
    else:
        parsed_cursor = _parse_cursor(cursor)
        if parsed_cursor is not None:
            fetched = _query_channel_rows(
                resolved,
                chosen,
                dropped,
                cmp_op=">",
                cmp_key=parsed_cursor,
                desc=False,
                limit=lim + 1,
            )
            has_next = len(fetched) > lim
            crows = fetched[:lim]
            if crows:
                first = crows[0]
                has_prev = _has_row_beyond(
                    resolved,
                    chosen,
                    dropped,
                    cmp_op="<",
                    cmp_key=(int(first["vcn_major"]), int(first["vcn_minor"]), first["vcn"]),
                )
            else:
                has_prev = _has_row_beyond(
                    resolved, chosen, dropped, cmp_op="<", cmp_key=parsed_cursor
                )
        else:
            fetched = _query_channel_rows(
                resolved,
                chosen,
                dropped,
                desc=False,
                limit=lim + 1,
            )
            has_next = len(fetched) > lim
            crows = fetched[:lim]
            has_prev = False
        prev_cursor = _format_cursor(crows[0]) if crows else None
        next_cursor = _format_cursor(crows[-1]) if crows else None

    channels = _hydrate_page_channels(
        crows,
        base_url=base_url,
        start_ts=start_ts,
        end_ts=end_ts,
        now=now,
        genre_bit=resolved["genre_bit"],
        unwatchable=unwatchable or set(),
        f=f,
        x=x,
    )

    return {
        "ok": True,
        "now": now,
        "start": start_ts,
        "end": end_ts,
        "guide_start": lo,
        "guide_end": hi,
        "applied_filter": {
            "source": resolved["source"],
            "category": resolved["category"],
            "category_kind": resolved["category_kind"],
            "favorites": resolved["favorites"],
            "fallback_applied": resolved["fallback_applied"],
        },
        "prev_cursor": prev_cursor,
        "next_cursor": next_cursor,
        "has_prev": has_prev,
        "has_next": has_next,
        "channels": channels,
    }


def _channel_matches_filter(target_row, resolved: dict) -> bool:
    if resolved["favorites"] and not target_row["is_favorite"]:
        return False
    src = resolved["source"]
    if src == "antenna" and target_row["source_kind"] != "antenna":
        return False
    if resolved["playlist_id"] is not None:
        if target_row["source_kind"] != "m3u" or target_row["playlist_id"] != resolved["playlist_id"]:
            return False
    if resolved["category_kind"] == "group":
        if target_row["source_kind"] != "m3u":
            return False
        if resolved["category"] == "__ungrouped__":
            if target_row["group_title"] not in (None, ""):
                return False
        elif target_row["group_title"] != resolved["category"]:
            return False
    if resolved["genre_bit"]:
        hit = db.one(
            "SELECT 1 FROM channel_genres "
            "WHERE genre_bit = ? AND vcn_major = ? AND vcn_minor = ? AND channel_vcn = ?",
            (
                resolved["genre_bit"],
                target_row["vcn_major"],
                target_row["vcn_minor"],
                target_row["vcn"],
            ),
        )
        if not hit:
            return False
    return True


_POSITION_FRACTIONS = {
    "top": 0.0,
    "q1": 0.25,
    "quarter": 0.25,
    "half": 0.5,
    "middle": 0.5,
    "q3": 0.75,
    "three_quarters": 0.75,
    "bottom": 1.0,
}


def _count_matching_channels(resolved: dict, chosen: list[str], dropped: list[str]) -> int:
    def _count_branch(group_val: tuple[str, str | None] | None) -> int:
        from_sql, where, args = _channel_clauses(
            resolved, chosen, dropped, group_val=group_val
        )
        row = db.one(
            f"SELECT COUNT(*) AS cnt FROM {from_sql} WHERE {' AND '.join(where)}",
            tuple(args),
        )
        return int(row["cnt"]) if row else 0

    if resolved["category_kind"] == "group" and resolved["category"] == "__ungrouped__":
        return _count_branch(("IS NULL", None)) + _count_branch(("=", ""))
    return _count_branch(None)


def _channel_at_offset(
    resolved: dict,
    chosen: list[str],
    dropped: list[str],
    offset: int,
):
    if resolved["category_kind"] == "group" and resolved["category"] == "__ungrouped__":
        rows = _query_channel_rows(
            resolved, chosen, dropped, desc=False, limit=offset + 1
        )
        return rows[offset] if offset < len(rows) else None

    genre_bit = resolved["genre_bit"]
    order_expr = (
        "cg.vcn_major, cg.vcn_minor, cg.channel_vcn"
        if genre_bit
        else "c.vcn_major, c.vcn_minor, c.vcn"
    )
    from_sql, where, args = _channel_clauses(resolved, chosen, dropped)
    sql = (
        f"SELECT {_CH_COLS} FROM {from_sql} "
        f"WHERE {' AND '.join(where)} "
        f"ORDER BY {order_expr} LIMIT 1 OFFSET ?"
    )
    return db.one(sql, (*args, offset))


def guide_jump_position(
    *,
    position: str = "",
    fraction: float | None = None,
    base_url: str = "",
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: int | bool = 0,
    start: int | None = None,
    hours: int = 6,
    limit: int = 60,
    f: str = "",
    x: str = "",
    unwatchable: set[str] | None = None,
) -> tuple[int, dict]:
    """Jump to a relative position (top, q1, half, q3, bottom) within the active filter."""
    pos_norm = (position or "").strip().lower()
    if pos_norm:
        if pos_norm not in _POSITION_FRACTIONS:
            return 400, {"ok": False, "error": f"Unknown jump position: {position}"}
        frac = _POSITION_FRACTIONS[pos_norm]
    elif fraction is not None:
        frac = max(0.0, min(1.0, float(fraction)))
    else:
        return 400, {"ok": False, "error": "Provide a channel number or jump position."}

    lim = max(1, min(100, int(limit)))
    span_hours = max(1, min(24, int(hours)))
    now = int(time.time())
    start_ts = int(start) if start is not None else now
    end_ts = start_ts + span_hours * 3600
    lo, hi = _guide_horizon()

    fav_bool = (
        bool(int(favorites))
        if isinstance(favorites, (int, str)) and str(favorites).isdigit()
        else bool(favorites)
    )
    resolved = _resolve_filter(
        source=source,
        category=category,
        category_kind=category_kind,
        favorites=fav_bool,
    )
    inc_tokens = filters.parse(f)
    exc_tokens = filters.parse(x)
    chosen = [t.split(":", 1)[1] for t in inc_tokens if t.startswith("channel:") and t.split(":", 1)[1]]
    dropped = [t.split(":", 1)[1] for t in exc_tokens if t.startswith("channel:") and t.split(":", 1)[1]]

    total = _count_matching_channels(resolved, chosen, dropped)
    if total == 0:
        window = guide_page(
            base_url=base_url,
            limit=lim,
            direction="after",
            cursor="",
            start=start_ts,
            hours=span_hours,
            source=resolved["source"],
            category=resolved["category"],
            category_kind=resolved["category_kind"],
            favorites=resolved["favorites"],
            f=f,
            x=x,
            unwatchable=unwatchable,
        )
        window.pop("ok", None)
        return 200, {
            "ok": True,
            "target_vcn": "",
            "filter_cleared": False,
            "cleared_reason": None,
            "window": window,
        }

    if pos_norm == "top" or frac <= 0.0:
        window = guide_page(
            base_url=base_url,
            limit=lim,
            direction="after",
            cursor="",
            start=start_ts,
            hours=span_hours,
            source=resolved["source"],
            category=resolved["category"],
            category_kind=resolved["category_kind"],
            favorites=resolved["favorites"],
            f=f,
            x=x,
            unwatchable=unwatchable,
        )
        window.pop("ok", None)
        target_vcn = window["channels"][0]["channel"]["number"] if window["channels"] else ""
        return 200, {
            "ok": True,
            "target_vcn": target_vcn,
            "filter_cleared": False,
            "cleared_reason": None,
            "window": window,
        }

    if pos_norm == "bottom" or frac >= 1.0:
        fetched = _query_channel_rows(
            resolved,
            chosen,
            dropped,
            desc=True,
            limit=lim + 1,
        )
        has_prev = len(fetched) > lim
        crows = list(reversed(fetched[:lim]))
        has_next = False
        prev_cursor = _format_cursor(crows[0]) if crows else None
        next_cursor = _format_cursor(crows[-1]) if crows else None
        channels = _hydrate_page_channels(
            crows,
            base_url=base_url,
            start_ts=start_ts,
            end_ts=end_ts,
            now=now,
            genre_bit=resolved["genre_bit"],
            unwatchable=unwatchable or set(),
            f=f,
            x=x,
        )
        window = {
            "now": now,
            "start": start_ts,
            "end": end_ts,
            "guide_start": lo,
            "guide_end": hi,
            "applied_filter": {
                "source": resolved["source"],
                "category": resolved["category"],
                "category_kind": resolved["category_kind"],
                "favorites": resolved["favorites"],
                "fallback_applied": resolved["fallback_applied"],
            },
            "prev_cursor": prev_cursor,
            "next_cursor": next_cursor,
            "has_prev": has_prev,
            "has_next": has_next,
            "channels": channels,
        }
        target_vcn = channels[-1]["channel"]["number"] if channels else ""
        return 200, {
            "ok": True,
            "target_vcn": target_vcn,
            "filter_cleared": False,
            "cleared_reason": None,
            "window": window,
        }

    idx = min(total - 1, max(0, round(frac * (total - 1))))
    row = _channel_at_offset(resolved, chosen, dropped, idx)
    target_vcn = row["vcn"] if row else ""
    window = guide_page(
        base_url=base_url,
        limit=lim,
        direction="around",
        anchor=target_vcn,
        start=start_ts,
        hours=span_hours,
        source=resolved["source"],
        category=resolved["category"],
        category_kind=resolved["category_kind"],
        favorites=resolved["favorites"],
        f=f,
        x=x,
        unwatchable=unwatchable,
    )
    window.pop("ok", None)
    return 200, {
        "ok": True,
        "target_vcn": target_vcn,
        "filter_cleared": False,
        "cleared_reason": None,
        "window": window,
    }


def guide_jump(
    vcn: str = "",
    *,
    position: str = "",
    fraction: float | None = None,
    base_url: str = "",
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: int | bool = 0,
    start: int | None = None,
    hours: int = 6,
    limit: int = 60,
    f: str = "",
    x: str = "",
    unwatchable: set[str] | None = None,
) -> tuple[int, dict]:
    """Resolve a channel number or relative position and return a guide window."""
    if (position or "").strip() or fraction is not None:
        return guide_jump_position(
            position=position,
            fraction=fraction,
            base_url=base_url,
            source=source,
            category=category,
            category_kind=category_kind,
            favorites=favorites,
            start=start,
            hours=hours,
            limit=limit,
            f=f,
            x=x,
            unwatchable=unwatchable,
        )

    norm_vcn = (vcn or "").strip()
    if not norm_vcn:
        return 404, {"ok": False, "error": "Channel  is not in the guide."}

    row = db.one(
        "SELECT vcn, source_kind, playlist_id, group_title, is_favorite, vcn_major, vcn_minor "
        "FROM channels WHERE vcn = ? AND shown = 1",
        (norm_vcn,),
    )
    if not row and "." not in norm_vcn:
        row = db.one(
            "SELECT vcn, source_kind, playlist_id, group_title, is_favorite, vcn_major, vcn_minor "
            "FROM channels WHERE vcn = ? AND shown = 1",
            (f"{norm_vcn}.1",),
        )
    if not row:
        return 404, {"ok": False, "error": f"Channel {norm_vcn} is not in the guide."}

    target_vcn = row["vcn"]
    fav_bool = (
        bool(int(favorites))
        if isinstance(favorites, (int, str)) and str(favorites).isdigit()
        else bool(favorites)
    )
    resolved = _resolve_filter(
        source=source,
        category=category,
        category_kind=category_kind,
        favorites=fav_bool,
    )

    inc_tokens = filters.parse(f)
    exc_tokens = filters.parse(x)
    chosen = [t.split(":", 1)[1] for t in inc_tokens if t.startswith("channel:") and t.split(":", 1)[1]]
    dropped = [t.split(":", 1)[1] for t in exc_tokens if t.startswith("channel:") and t.split(":", 1)[1]]
    secondary_ok = (not chosen or target_vcn in chosen) and (target_vcn not in dropped)

    if _channel_matches_filter(row, resolved) and secondary_ok:
        filter_cleared = False
        cleared_reason = None
        window = guide_page(
            base_url=base_url,
            limit=limit,
            direction="around",
            anchor=target_vcn,
            start=start,
            hours=hours,
            source=resolved["source"],
            category=resolved["category"],
            category_kind=resolved["category_kind"],
            favorites=resolved["favorites"],
            f=f,
            x=x,
            unwatchable=unwatchable,
        )
    else:
        filter_cleared = True
        cleared_reason = f"Showing all channels to reach {target_vcn}"
        window = guide_page(
            base_url=base_url,
            limit=limit,
            direction="around",
            anchor=target_vcn,
            start=start,
            hours=hours,
            source="all",
            category="all",
            category_kind="",
            favorites=False,
            f="",
            x="",
            unwatchable=unwatchable,
        )

    window.pop("ok", None)
    return 200, {
        "ok": True,
        "target_vcn": target_vcn,
        "filter_cleared": filter_cleared,
        "cleared_reason": cleared_reason,
        "window": window,
    }
