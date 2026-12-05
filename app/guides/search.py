"""FTS5 split search (Channels | Programs) and legacy /api/tv/search implementation."""
from __future__ import annotations

import re
import time

from starlette.requests import Request

from .. import db, smartfilter
from . import HIDDEN_OFF, no_guide
from . import query as guide_query

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_VCN_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_MOVED_PLEX_C = (
    "NOT (a.program_guid LIKE 'plex://%' AND c.guide_link_by = 'user' "
    "AND c.guide_channel_id IS NOT NULL)"
)
_COUNT_CAP = 1000


def sanitize_fts_query(q: str, *, prefix: bool = True) -> str:
    """Extract Unicode alphanumeric tokens and build a safe FTS5 MATCH string."""
    tokens = _TOKEN_RE.findall(q or "")
    if not tokens:
        return ""
    suffix = "*" if prefix else ""
    return " AND ".join(f'"{tok}"{suffix}' for tok in tokens)


def _programs_fts_query(q_clean: str) -> str:
    """Build an FTS5 query for programs_fts without 1-2 char prefix fan-out."""
    tokens = _TOKEN_RE.findall(q_clean or "")
    if not tokens:
        return ""
    if len(q_clean) < 3:
        return " AND ".join(f'"{tok}"' for tok in tokens)
    return " AND ".join(
        f'"{tok}"*' if len(tok) >= 3 else f'"{tok}"' for tok in tokens
    )


def _base_url(request: Request | None) -> str:
    if request is None:
        return ""
    from ..routes.tv import public_base_url

    return public_base_url(request)


def _dummy_request() -> Request:
    return Request(
        {
            "type": "http",
            "headers": [],
            "scheme": "http",
            "server": ("localhost", 80),
            "path": "/",
            "query_string": b"",
        }
    )


def _channel_filter_clauses(resolved: dict | None) -> tuple[list[str], list]:
    """Build c.* WHERE predicates without scanning channels or unindexed subqueries."""
    where = ["c.shown = 1"]
    args: list = []
    if not resolved:
        return where, args

    src = resolved["source"]
    if src == "antenna":
        where.append("c.source_kind = 'antenna' AND c.playlist_id IS NULL")
    elif resolved["playlist_id"] is not None:
        where.append("c.source_kind = 'm3u' AND c.playlist_id = ?")
        args.append(resolved["playlist_id"])

    if resolved["category_kind"] == "group":
        if src == "all":
            where.append("c.source_kind = 'm3u'")
        if resolved["category"] == "__ungrouped__":
            where.append("(c.group_title IS NULL OR c.group_title = '')")
        else:
            where.append("c.group_title = ?")
            args.append(resolved["category"])

    if resolved["favorites"]:
        where.append("c.is_favorite = 1")

    if resolved["genre_bit"]:
        where.append(
            "EXISTS (SELECT 1 FROM channel_genres cg "
            "WHERE cg.genre_bit = ? AND cg.vcn_major = c.vcn_major "
            "AND cg.vcn_minor = c.vcn_minor AND cg.channel_vcn = c.vcn)"
        )
        args.append(resolved["genre_bit"])

    return where, args


def _channel_rank(row, q_low: str) -> tuple:
    vcn = (row["vcn"] or "").lower()
    call_sign = (row["call_sign"] or "").lower()
    title = (row["title"] or "").lower()
    title_no_vcn = title[len(vcn) + 1 :] if vcn and title.startswith(vcn + " ") else title

    if vcn == q_low:
        tier = 0
    elif vcn.startswith(q_low):
        tier = 1
    elif call_sign == q_low:
        tier = 2
    elif (
        call_sign.startswith(q_low)
        or title.startswith(q_low)
        or title_no_vcn.startswith(q_low)
    ):
        tier = 3
    else:
        tier = 4
    return (tier, int(row["vcn_major"]), int(row["vcn_minor"]), row["vcn"])


def _channel_meta_fields(row, pl_names: dict[int, str], base: str) -> tuple[str, str, str, str | None]:
    has_logo = bool((row["logo_path"] or "").strip() or (row["custom_logo"] or "").strip())
    logo = f"{base}/logo/{row['vcn']}" if has_logo else ""
    if row["source_kind"] == "m3u" and row["playlist_id"] is not None:
        pid = int(row["playlist_id"])
        return logo, f"m3u:{pid}", pl_names.get(pid, ""), row["group_title"] or None
    return logo, "antenna", "Antenna", None


def _match_channels(
    q_clean: str,
    where: list[str],
    args: list,
    *,
    fetch_limit: int,
    exact_vcn_only_for_numeric: bool = False,
) -> list:
    tokens = _TOKEN_RE.findall(q_clean)
    if not tokens:
        return []

    q_low = q_clean.lower()
    where_sql = " AND ".join(where)
    by_vcn: dict[str, object] = {}

    def _add(rows):
        for r in rows:
            by_vcn.setdefault(r["vcn"], r)

    # 1. Exact VCN lookup via PK.
    _add(
        db.query(
            f"SELECT {guide_query._CH_COLS}, c.network FROM channels c "
            f"WHERE c.vcn = ? AND {where_sql} LIMIT 1",
            (q_clean, *args),
        )
    )

    is_num = bool(_VCN_NUM_RE.fullmatch(q_clean))
    if exact_vcn_only_for_numeric and is_num:
        return list(by_vcn.values())

    # 2. Numeric integer VCN major lookup via idx_channels_shown_order.
    if q_clean.isascii() and q_clean.isdigit():
        _add(
            db.query(
                f"SELECT {guide_query._CH_COLS}, c.network FROM channels c "
                f"WHERE c.vcn_major = ? AND {where_sql} LIMIT ?",
                (int(q_clean), *args, fetch_limit),
            )
        )

    # 3. Call-sign B-tree prefix range lookup via idx_channels_callsign_lower.
    prefix_hi = q_low[:-1] + chr(ord(q_low[-1]) + 1)
    _add(
        db.query(
            f"SELECT {guide_query._CH_COLS}, c.network FROM channels c "
            f"WHERE lower(c.call_sign) >= ? AND lower(c.call_sign) < ? "
            f"AND {where_sql} LIMIT ?",
            (q_low, prefix_hi, *args, fetch_limit),
        )
    )

    # 4. FTS5 trigram lookup when len(q_clean) >= 3 (skipped for dotted/numeric VCNs).
    if len(q_clean) >= 3 and not is_num:
        long_tokens = [t for t in tokens if len(t) >= 3]
        short_tokens = [t.lower() for t in tokens if len(t) < 3]
        if long_tokens:
            fts_q = sanitize_fts_query(" ".join(long_tokens), prefix=False)
            rows = db.query(
                f"SELECT {guide_query._CH_COLS}, c.network "
                f"FROM channels_fts "
                f"CROSS JOIN channels c ON c.rowid = channels_fts.rowid "
                f"WHERE channels_fts MATCH ? AND {where_sql} LIMIT ?",
                (fts_q, *args, fetch_limit),
            )
            if short_tokens:
                rows = [
                    r
                    for r in rows
                    if all(
                        st
                        in (
                            f"{r['vcn']} {r['call_sign'] or ''} {r['title'] or ''} "
                            f"{r['network'] or ''} {r['group_title'] or ''}"
                        ).lower()
                        for st in short_tokens
                    )
                ]
            _add(rows)
        else:
            # Handle 3+ char symbols like "A&E" or "C++" as a literal trigram phrase.
            lit = '"' + q_clean.replace('"', '""') + '"'
            rows = db.query(
                f"SELECT {guide_query._CH_COLS}, c.network "
                f"FROM channels_fts "
                f"CROSS JOIN channels c ON c.rowid = channels_fts.rowid "
                f"WHERE channels_fts MATCH ? AND {where_sql} LIMIT ?",
                (lit, *args, fetch_limit),
            )
            _add(rows)

    ranked = list(by_vcn.values())
    ranked.sort(key=lambda r: _channel_rank(r, q_low))
    return ranked


def _hydrate_channels(
    crows: list,
    *,
    base: str,
    now: int,
    pl_names: dict[int, str],
    booked: dict[tuple[str, int], str],
    unwatchable: set[str],
) -> list[dict]:
    if not crows:
        return []
    vcns = [r["vcn"] for r in crows]
    on_now_map: dict[str, dict] = {}
    for i in range(0, len(vcns), 500):
        chunk = vcns[i : i + 500]
        marks = ",".join("?" for _ in chunk)
        rows = db.query(
            f"SELECT a.id, a.channel_vcn, a.begins_at, a.ends_at, a.premiere, "
            f"COALESCE(a.drm, 0) AS drm, p.title, p.grandparent_title, p.section "
            f"FROM airings a "
            f"JOIN programs p ON p.guid = a.program_guid "
            f"JOIN channels c ON c.vcn = a.channel_vcn "
            f"WHERE a.channel_vcn IN ({marks}) "
            f"AND a.begins_at <= ? AND a.ends_at > ? "
            f"AND {HIDDEN_OFF} AND {_MOVED_PLEX_C} "
            f"ORDER BY a.channel_vcn, a.begins_at, a.id",
            (*chunk, now, now),
        )
        for r in rows:
            vcn = r["channel_vcn"]
            if vcn in on_now_map:
                continue
            sport = r["section"] == "sports"
            big, small = guide_query._names(r["grandparent_title"], r["title"], sport)
            on_now_map[vcn] = {
                "id": r["id"],
                "title": big,
                "subtitle": small,
                "begins_at": r["begins_at"],
                "ends_at": r["ends_at"],
                "live": bool(r["premiere"]),
                "sport": sport,
                "recording": booked.get((vcn, r["begins_at"])),
                "recordable": not r["drm"] and vcn not in unwatchable,
            }

    out = []
    for c in crows:
        vcn = c["vcn"]
        logo, source_id, source_name, group_title = _channel_meta_fields(c, pl_names, base)
        out.append(
            {
                "channel": {
                    "number": vcn,
                    "name": c["title"] or c["call_sign"] or f"Channel {vcn}",
                    "logo": logo,
                    "source_id": source_id,
                    "source_name": source_name,
                    "group_title": group_title,
                },
                "watchable": vcn not in unwatchable,
                "favorite": bool(c["is_favorite"]),
                "no_guide": no_guide(c),
                "on_now": on_now_map.get(vcn),
            }
        )
    return out


_AIRING_COLS = (
    "a.id, a.channel_vcn, a.channel_title, a.begins_at, a.ends_at, a.premiere, "
    "COALESCE(a.drm, 0) AS drm, "
    "p.title, p.grandparent_title, p.section, "
    "c.vcn, c.title AS c_title, c.call_sign AS c_call_sign, "
    "c.logo_path, c.custom_logo, c.source_kind, c.playlist_id, c.group_title, "
    "c.vcn_major, c.vcn_minor"
)


def _search_airings_fts(
    fts_q: str,
    where: list[str],
    args: list,
    *,
    now: int,
    offset: int,
    limit: int,
) -> tuple[list, int, bool]:
    if not fts_q:
        return [], 0, False
    where_sql = " AND ".join(where)
    rows = db.query(
        f"SELECT {_AIRING_COLS} "
        f"FROM programs_fts "
        f"CROSS JOIN programs p ON p.rowid = programs_fts.rowid "
        f"JOIN airings a ON a.program_guid = p.guid "
        f"JOIN channels c ON c.vcn = a.channel_vcn "
        f"WHERE programs_fts MATCH ? "
        f"AND a.ends_at > ? "
        f"AND {HIDDEN_OFF} "
        f"AND {_MOVED_PLEX_C} "
        f"AND {where_sql} "
        f"LIMIT ?",
        (fts_q, now, *args, _COUNT_CAP + 1),
    )
    if len(rows) <= _COUNT_CAP:
        sorted_rows = sorted(
            rows,
            key=lambda r: (
                int(r["begins_at"]),
                int(r["vcn_major"]),
                int(r["vcn_minor"]),
                r["channel_vcn"],
                r["id"],
            ),
        )
        return sorted_rows[offset : offset + limit], len(sorted_rows), False

    # Broad query (>1,000 matches): fetch earliest rows cleanly via idx_airings_begins.
    need = offset + limit + 50
    for min_begin in (now - 86400, 0):
        ordered_rows = db.query(
            f"SELECT {_AIRING_COLS} "
            f"FROM airings a INDEXED BY idx_airings_begins "
            f"JOIN programs p ON p.guid = a.program_guid "
            f"JOIN channels c ON c.vcn = a.channel_vcn "
            f"WHERE a.begins_at >= ? AND a.ends_at > ? "
            f"AND p.rowid IN (SELECT rowid FROM programs_fts WHERE programs_fts MATCH ?) "
            f"AND {HIDDEN_OFF} "
            f"AND {_MOVED_PLEX_C} "
            f"AND {where_sql} "
            f"ORDER BY a.begins_at LIMIT ?",
            (min_begin, now, fts_q, *args, need),
        )
        if len(ordered_rows) >= offset + limit or min_begin == 0:
            sorted_rows = sorted(
                ordered_rows,
                key=lambda r: (
                    int(r["begins_at"]),
                    int(r["vcn_major"]),
                    int(r["vcn_minor"]),
                    r["channel_vcn"],
                    r["id"],
                ),
            )
            return sorted_rows[offset : offset + limit], _COUNT_CAP, True
    return [], _COUNT_CAP, True


def _hydrate_airings(
    rows: list,
    *,
    base: str,
    pl_names: dict[int, str],
    booked: dict[tuple[str, int], str],
    unwatchable: set[str],
    include_source_fields: bool = True,
) -> list[dict]:
    out = []
    for r in rows:
        sport = r["section"] == "sports"
        big, small = guide_query._names(r["grandparent_title"], r["title"], sport)
        logo, source_id, source_name, group_title = _channel_meta_fields(r, pl_names, base)
        ch_dict = {
            "number": r["channel_vcn"],
            "name": r["c_title"] or r["c_call_sign"] or r["channel_title"] or f"Channel {r['channel_vcn']}",
            "logo": logo,
        }
        if include_source_fields:
            ch_dict["source_id"] = source_id
            ch_dict["source_name"] = source_name
            ch_dict["group_title"] = group_title
        out.append(
            {
                "id": r["id"],
                "title": big,
                "subtitle": small,
                "begins_at": r["begins_at"],
                "ends_at": r["ends_at"],
                "live": bool(r["premiere"]),
                "sport": sport,
                "channel": ch_dict,
                "recording": booked.get((r["channel_vcn"], r["begins_at"])),
                "recordable": not r["drm"] and r["channel_vcn"] not in unwatchable,
            }
        )
    return out


def _search_recordings_unscoped(q_clean: str, *, limit: int) -> tuple[list, int]:
    if not _TOKEN_RE.findall(q_clean):
        return [], 0
    like = f"%{smartfilter.like(q_clean).lower()}%"
    cnt_row = db.one(
        "SELECT COUNT(*) AS cnt FROM recordings "
        "WHERE kind = 'recording' AND state IN ('recording', 'finished', 'moving', 'in_plex') "
        "AND (ulower(title) LIKE ? ESCAPE '\\' OR ulower(show_title) LIKE ? ESCAPE '\\')",
        (like, like),
    )
    total = int(cnt_row["cnt"]) if cnt_row else 0
    if total == 0:
        return [], 0
    rows = db.query(
        "SELECT * FROM recordings "
        "WHERE kind = 'recording' AND state IN ('recording', 'finished', 'moving', 'in_plex') "
        "AND (ulower(title) LIKE ? ESCAPE '\\' OR ulower(show_title) LIKE ? ESCAPE '\\') "
        "ORDER BY COALESCE(begins_at, 0) DESC, id DESC LIMIT ?",
        (like, like, limit),
    )
    return rows, total


def search_guide(
    request: Request | None,
    q: str,
    *,
    source: str = "all",
    category: str = "all",
    category_kind: str = "",
    favorites: int | bool = False,
    scope: str = "filtered",
    ch_limit: int = 50,
    ch_offset: int = 0,
    prog_limit: int = 50,
    prog_offset: int = 0,
    now: int | None = None,
    unwatchable: set[str] | None = None,
) -> dict:
    """Split search across Channels and Programs (upcoming airings + unscoped recordings)."""
    q_clean = (q or "").strip()
    scope_norm = "all" if (scope or "").strip().lower() == "all" else "filtered"
    ch_lim = max(1, min(100, int(ch_limit)))
    ch_off = max(0, int(ch_offset))
    pr_lim = max(1, min(100, int(prog_limit)))
    pr_off = max(0, int(prog_offset))
    ts = int(time.time()) if now is None else int(now)

    if not q_clean:
        return {
            "ok": True,
            "q": "",
            "scope": scope_norm,
            "default_tab": "programs",
            "channels_count": 0,
            "programs_count": 0,
            "recordings_count": 0,
            "programs_total": 0,
            "channels_has_more": False,
            "programs_has_more": False,
            "channels": [],
            "airings": [],
            "recordings": [],
        }

    if scope_norm == "filtered":
        fav_bool = (
            bool(int(favorites))
            if isinstance(favorites, (int, str)) and str(favorites).isdigit()
            else bool(favorites)
        )
        resolved = guide_query._resolve_filter(
            source=source,
            category=category,
            category_kind=category_kind,
            favorites=fav_bool,
        )
    else:
        resolved = None

    where, args = _channel_filter_clauses(resolved)
    ch_fetch = max(_COUNT_CAP + 1, ch_off + ch_lim + 1)
    matched_channels = _match_channels(q_clean, where, args, fetch_limit=ch_fetch)
    channels_has_more = len(matched_channels) > _COUNT_CAP
    channels_count = _COUNT_CAP if channels_has_more else len(matched_channels)
    page_channels = matched_channels[ch_off : ch_off + ch_lim]

    fts_prog_q = _programs_fts_query(q_clean)
    page_airings, programs_count, programs_has_more = _search_airings_fts(
        fts_prog_q,
        where,
        args,
        now=ts,
        offset=pr_off,
        limit=pr_lim,
    )

    rec_rows, recordings_count = _search_recordings_unscoped(q_clean, limit=pr_lim)

    req_for_format = request if request is not None else _dummy_request()
    base = _base_url(req_for_format)
    pl_names = {int(r["id"]): r["name"] for r in db.query("SELECT id, name FROM playlists")}
    booked = guide_query._booked_slots(ts)
    skip = unwatchable if unwatchable is not None else set()

    from ..routes.tv import recording_json

    channels_out = _hydrate_channels(
        page_channels,
        base=base,
        now=ts,
        pl_names=pl_names,
        booked=booked,
        unwatchable=skip,
    )
    airings_out = _hydrate_airings(
        page_airings,
        base=base,
        pl_names=pl_names,
        booked=booked,
        unwatchable=skip,
        include_source_fields=True,
    )
    recordings_out = [recording_json(req_for_format, r) for r in rec_rows]

    programs_total = programs_count + recordings_count
    default_tab = "channels" if channels_count > 0 else "programs"

    return {
        "ok": True,
        "q": q_clean,
        "scope": scope_norm,
        "default_tab": default_tab,
        "channels_count": channels_count,
        "programs_count": programs_count,
        "recordings_count": recordings_count,
        "programs_total": programs_total,
        "channels_has_more": channels_has_more,
        "programs_has_more": programs_has_more,
        "channels": channels_out,
        "airings": airings_out,
        "recordings": recordings_out,
    }


def search_legacy(
    request: Request,
    q: str,
    *,
    limit: int = 60,
    tab: str = "",
    unwatchable: set[str] | None = None,
) -> dict:
    """Legacy /api/tv/search implementation backed by FTS5 for 3+ char queries."""
    q_clean = (q or "").strip()
    if not q_clean:
        return {"ok": True, "q": "", "airings": [], "recordings": []}

    from ..routes import guide as guide_routes
    from ..routes.tv import _channel, recording_json

    lim = max(1, min(200, int(limit)))
    ts = int(time.time())
    skip = unwatchable if unwatchable is not None else set()
    booked = guide_query._booked_slots(ts)

    if len(q_clean) < 3:
        rows = guide_routes._airings_query("", "", 0, q_clean, 0, lim, tab=tab)
        airings = []
        for r in rows:
            sport = r["section"] == "sports"
            big, small = guide_query._names(r["grandparent_title"], r["title"], sport)
            airings.append(
                {
                    "id": r["id"],
                    "title": big,
                    "subtitle": small,
                    "begins_at": r["begins_at"],
                    "ends_at": r["ends_at"],
                    "live": bool(r["premiere"]),
                    "sport": sport,
                    "channel": _channel(request, r["channel_vcn"], r["channel_title"]),
                    "recording": booked.get((r["channel_vcn"], r["begins_at"])),
                    "recordable": not r["drm"] and r["channel_vcn"] not in skip,
                }
            )
        recs = [recording_json(request, r) for r in guide_routes.search_recordings(q_clean, tab=tab)]
        return {"ok": True, "q": q_clean, "airings": airings, "recordings": recs}

    where = ["c.shown = 1"]
    args: list = []
    tab_low = (tab or "").strip().lower()
    if tab_low == "favorites":
        where.append("c.is_favorite = 1")
    elif tab_low == "sports":
        where.append("p.section = 'sports'")
    elif tab_low == "news":
        where.append("p.genres LIKE '%\"News\"%'")

    by_id: dict[str, object] = {}
    fts_prog_q = _programs_fts_query(q_clean)
    if fts_prog_q:
        prog_rows, _, _ = _search_airings_fts(
            fts_prog_q,
            where,
            args,
            now=ts,
            offset=0,
            limit=lim,
        )
        for r in prog_rows:
            by_id[r["id"]] = r

    # Channel-matched airings (channel filter only on c.*, tab filter applied with p.*).
    ch_where = ["c.shown = 1"]
    if tab_low == "favorites":
        ch_where.append("c.is_favorite = 1")
    matched_ch = _match_channels(
        q_clean,
        ch_where,
        [],
        fetch_limit=200,
        exact_vcn_only_for_numeric=True,
    )
    if matched_ch:
        vcns = [c["vcn"] for c in matched_ch]
        tab_extra = ""
        if tab_low == "sports":
            tab_extra = "AND p.section = 'sports'"
        elif tab_low == "news":
            tab_extra = "AND p.genres LIKE '%\"News\"%'"
        for i in range(0, len(vcns), 500):
            chunk = vcns[i : i + 500]
            marks = ",".join("?" for _ in chunk)
            ch_airings = db.query(
                f"SELECT {_AIRING_COLS} "
                f"FROM airings a "
                f"JOIN programs p ON p.guid = a.program_guid "
                f"JOIN channels c ON c.vcn = a.channel_vcn "
                f"WHERE a.channel_vcn IN ({marks}) "
                f"AND a.ends_at > ? "
                f"AND {HIDDEN_OFF} AND {_MOVED_PLEX_C} {tab_extra} "
                f"ORDER BY a.begins_at, a.id LIMIT ?",
                (*chunk, ts, lim),
            )
            for r in ch_airings:
                by_id.setdefault(r["id"], r)

    merged = sorted(
        by_id.values(),
        key=lambda r: (
            int(r["begins_at"]),
            int(r["vcn_major"]),
            int(r["vcn_minor"]),
            r["channel_vcn"],
            r["id"],
        ),
    )[:lim]

    base = _base_url(request)
    pl_names = {int(r["id"]): r["name"] for r in db.query("SELECT id, name FROM playlists")}
    airings = _hydrate_airings(
        merged,
        base=base,
        pl_names=pl_names,
        booked=booked,
        unwatchable=skip,
        include_source_fields=False,
    )
    recs = [recording_json(request, r) for r in guide_routes.search_recordings(q_clean, tab=tab)]
    return {"ok": True, "q": q_clean, "airings": airings, "recordings": recs}
