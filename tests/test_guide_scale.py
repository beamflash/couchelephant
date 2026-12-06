"""100,000-channel scale benchmark and EXPLAIN QUERY PLAN verification."""
import re
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import db, teamcat, web
from app.guides import index as guide_index
from app.guides import query as guide_query

_NOW = 1733328000  # Fixed base timestamp for deterministic 24h airings.


def _open_scale_conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.create_function("ulower", 1, db._ulower, deterministic=True)
    conn.create_function("tident", 1, teamcat.ident, deterministic=True)
    conn.create_function("ce_kind_off", 1, db._kind_off)
    return conn


@pytest.fixture(scope="module")
def scale_db_path(tmp_path_factory):
    """Build a synthetic 100k-channel / 300k-program / 1.6M-airing SQLite DB once."""
    root = tmp_path_factory.mktemp("scale_db")
    path = str(root / "scale.db")

    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=OFF")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-131072")
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.create_function("ulower", 1, db._ulower, deterministic=True)
    conn.create_function("tident", 1, teamcat.ident, deterministic=True)
    conn.create_function("ce_kind_off", 1, db._kind_off)

    conn.executescript(db.SCHEMA)
    db._migrate(conn)
    for k, v in db.DEFAULTS.items():
        conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('auth_mode', 'none')")
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('guide_index_backfill_v1', '1')")
    db._ensure_guide_indexes(conn)
    conn.commit()

    conn.execute("BEGIN")
    conn.execute(
        "INSERT INTO guide_sources (id, kind, name, enabled) VALUES (1, 'xmltv', 'XMLTV', 1)"
    )
    conn.executemany(
        "INSERT INTO playlists (id, name, location, enabled) VALUES (?, ?, ?, ?)",
        [
            (1, "IPTV Alpha", "http://x/1.m3u", 1),
            (2, "IPTV Beta", "http://x/2.m3u", 1),
            (3, "IPTV Gamma", "http://x/3.m3u", 1),
            (4, "IPTV Disabled", "http://x/4.m3u", 0),
        ],
    )

    # 50 Antenna channels (2.1 .. 51.1)
    ch_rows = []
    for i in range(2, 52):
        vcn = f"{i}.1"
        call = "FX" if i == 10 else f"ANT{i}"
        title = f"{vcn} {call}"
        fav = 1 if i in (4, 10, 15) else 0
        ch_rows.append(
            (vcn, call, title, "ANT", "tuner", "antenna", None, None, 1, 1, fav, i, 1)
        )

    # 100,000 active IPTV channels across 3 playlists & 400 groups
    groups = [f"Group {g:03d}" for g in range(400)]
    for i in range(100000):
        vcn_num = 1000 + i
        vcn = str(vcn_num)
        pid = (i % 3) + 1
        grp = groups[i % 400]
        if i % 5000 == 0:
            call = f"HBO{i // 5000}"
            title = f"US|HBO-East {i}"
            net = "HBO"
        else:
            call = f"CH{vcn_num}"
            title = f"Channel {vcn_num}"
            net = "NET"
        fav = 1 if (i % 1000 == 0 or vcn_num == 95000) else 0
        ch_rows.append(
            (vcn, call, title, net, "m3u", "m3u", pid, grp, 1, 1, fav, vcn_num, 0)
        )

    # 20,000 disabled channels (playlist 4, active=0, shown=0)
    for i in range(20000):
        vcn_num = 200000 + i
        ch_rows.append(
            (
                str(vcn_num),
                f"DIS{i}",
                f"Disabled {i}",
                "DIS",
                "m3u",
                "m3u",
                4,
                "DisabledGroup",
                0,
                0,
                0,
                vcn_num,
                0,
            )
        )

    conn.executemany(
        "INSERT INTO channels (vcn, call_sign, title, network, made_by, source_kind, "
        "playlist_id, group_title, active, shown, is_favorite, vcn_major, vcn_minor) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ch_rows,
    )
    conn.executemany(
        "INSERT INTO favorite_channels (vcn, added_at) VALUES (?, 1)",
        [(r[0],) for r in ch_rows if r[10] == 1],
    )

    # 300,000 programs (0 matches for Sci-Fi bit 256 so we verify 0-match genre path)
    prog_rows = []
    for i in range(300000):
        if i % 20000 == 0:
            title = f"Jeopardy! Episode {i}"
            gp = "Jeopardy!"
            sec = "shows"
            genres = '["Game Show"]'
            mask = 128
        elif i % 20 == 0:
            title = f"Live Match {i}"
            gp = "League Sports"
            sec = "sports"
            genres = '["Sports"]'
            mask = 1
        elif i % 20 == 1:
            title = f"World Report {i}"
            gp = ""
            sec = "shows"
            genres = '["News"]'
            mask = 2
        else:
            title = f"Program {i}"
            gp = "Series"
            sec = "shows"
            genres = '["Comedy"]'
            mask = 16
        prog_rows.append((f"p{i}", title, gp, "Episode overview", sec, genres, mask, 1))

    conn.executemany(
        "INSERT INTO programs (guid, title, grandparent_title, summary, section, genres, "
        "genre_mask, source_id) VALUES (?,?,?,?,?,?,?,?)",
        prog_rows,
    )

    # 1,600,000 airings (16 slots per active IPTV channel across 24h)
    air_rows = []
    for slot in range(16):
        b = _NOW + slot * 5400
        e = b + 5400
        for i in range(100000):
            p_idx = (slot * 100000 + i) % 300000
            if p_idx % 20000 == 0:
                mask = 128
            elif p_idx % 20 == 0:
                mask = 1
            elif p_idx % 20 == 1:
                mask = 2
            else:
                mask = 16
            air_rows.append((f"a{slot}_{i}", f"p{p_idx}", str(1000 + i), b, e, mask))

    conn.executemany(
        "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) "
        "VALUES (?,?,?,?,?,?)",
        air_rows,
    )

    guide_index.rebuild_channel_genres(conn, now=_NOW)
    guide_index.rebuild_channels_fts(conn)
    guide_index.rebuild_programs_fts(conn)
    conn.execute("ANALYZE")
    conn.commit()
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.close()
    return path


@pytest.fixture
def scale_client(scale_db_path, monkeypatch):
    """Connect FastAPI TestClient to the module-scoped 100k DB via thread-local conns."""
    conns: list[sqlite3.Connection] = []
    local = threading.local()

    def _connect():
        if not hasattr(local, "conn"):
            c = _open_scale_conn(scale_db_path)
            local.conn = c
            conns.append(c)
        return local.conn

    monkeypatch.setattr(db, "DB_PATH", scale_db_path)
    monkeypatch.setattr(db, "connect", _connect)
    monkeypatch.setattr(time, "time", lambda: float(_NOW + 300))
    guide_query.clear_meta_cache()
    guide_index.bump_meta_version()

    with TestClient(web.app) as client:
        yield client, _connect

    for c in conns:
        c.close()


def _assert_clean_plan(conn: sqlite3.Connection, label: str, sql: str, params=()):
    plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    plan = " | ".join(r["detail"] for r in plan_rows)
    assert not re.search(r"\bSCAN (?:TABLE )?channels\b", plan), f"{label}: {plan}"
    assert not re.search(r"\bSCAN (?:TABLE )?airings\b", plan), f"{label}: {plan}"
    assert "USE TEMP B-TREE FOR ORDER BY" not in plan, f"{label}: {plan}"
    return plan


def test_scale_explain_query_plans_have_zero_scans_or_temp_sorts(scale_client):
    client, get_conn = scale_client
    conn = get_conn()

    # 1. Meta queries
    _assert_clean_plan(
        conn,
        "meta_counts",
        "SELECT source_kind, playlist_id, group_title, COUNT(*) AS cnt "
        "FROM channels WHERE shown = 1 GROUP BY source_kind, playlist_id, group_title",
    )
    _assert_clean_plan(
        conn,
        "meta_fav",
        "SELECT COUNT(*) AS cnt FROM channels WHERE shown = 1 AND is_favorite = 1",
    )

    # 2. Guide queries: page 1, cursor at 95000, Source, Group, Genre (incl 0-match), Favorites
    guide_cases = [
        ("guide_page1", guide_query._resolve_filter(), "", None),
        ("guide_cursor_95000", guide_query._resolve_filter(), ">", (94999, 0, "94999")),
        ("guide_source_m3u1", guide_query._resolve_filter(source="m3u:1"), "", None),
        ("guide_source_antenna", guide_query._resolve_filter(source="antenna"), "", None),
        (
            "guide_group_m3u1",
            guide_query._resolve_filter(source="m3u:1", category="Group 042", category_kind="group"),
            "",
            None,
        ),
        (
            "guide_group_all",
            guide_query._resolve_filter(source="all", category="Group 042", category_kind="group"),
            "",
            None,
        ),
        (
            "guide_genre_sports",
            guide_query._resolve_filter(category="Sports", category_kind="genre"),
            "",
            None,
        ),
        (
            "guide_genre_scifi_empty",
            guide_query._resolve_filter(category="Sci-Fi", category_kind="genre"),
            "",
            None,
        ),
        ("guide_favorites", guide_query._resolve_filter(favorites=True), "", None),
    ]
    for label, resolved, cmp_op, cmp_key in guide_cases:
        from_sql, where, args = guide_query._channel_clauses(resolved, [], [])
        if cmp_op and cmp_key is not None:
            key_expr = (
                "(cg.vcn_major, cg.vcn_minor, cg.channel_vcn)"
                if resolved["genre_bit"]
                else "(c.vcn_major, c.vcn_minor, c.vcn)"
            )
            where.append(f"{key_expr} {cmp_op} (?, ?, ?)")
            args.extend(cmp_key)
        order_expr = (
            "cg.vcn_major, cg.vcn_minor, cg.channel_vcn"
            if resolved["genre_bit"]
            else "c.vcn_major, c.vcn_minor, c.vcn"
        )
        sql = (
            f"SELECT {guide_query._CH_COLS} FROM {from_sql} "
            f"WHERE {' AND '.join(where)} ORDER BY {order_expr} LIMIT 61"
        )
        _assert_clean_plan(conn, label, sql, tuple(args))

    # 3. Jump target lookup + before/after window
    _assert_clean_plan(
        conn,
        "jump_target",
        "SELECT vcn, source_kind, playlist_id, group_title, is_favorite, vcn_major, vcn_minor "
        "FROM channels WHERE vcn = ? AND shown = 1",
        ("95000",),
    )
    _assert_clean_plan(
        conn,
        "jump_before",
        f"SELECT {guide_query._CH_COLS} FROM channels c WHERE c.shown = 1 "
        "AND (c.vcn_major, c.vcn_minor, c.vcn) < (?, ?, ?) "
        "ORDER BY c.vcn_major DESC, c.vcn_minor DESC, c.vcn DESC LIMIT 11",
        (95000, 0, "95000"),
    )

    # 4. Split search (Channels FTS5, short alpha, short numeric, Programs FTS5)
    _assert_clean_plan(
        conn,
        "search_channels_fts",
        f"SELECT {guide_query._CH_COLS}, c.network FROM channels_fts "
        "CROSS JOIN channels c ON c.rowid = channels_fts.rowid "
        "WHERE channels_fts MATCH ? AND c.shown = 1 LIMIT 1001",
        ('"hbo"',),
    )
    _assert_clean_plan(
        conn,
        "search_channels_short_alpha",
        f"SELECT {guide_query._CH_COLS}, c.network FROM channels c "
        "WHERE lower(c.call_sign) >= ? AND lower(c.call_sign) < ? AND c.shown = 1 LIMIT 1001",
        ("fx", "fy"),
    )
    _assert_clean_plan(
        conn,
        "search_channels_short_num",
        f"SELECT {guide_query._CH_COLS}, c.network FROM channels c "
        "WHERE c.vcn_major = ? AND c.shown = 1 LIMIT 1001",
        (4,),
    )
    _assert_clean_plan(
        conn,
        "search_programs_fts",
        "SELECT a.id FROM programs_fts "
        "CROSS JOIN programs p ON p.rowid = programs_fts.rowid "
        "JOIN airings a ON a.program_guid = p.guid "
        "JOIN channels c ON c.vcn = a.channel_vcn "
        "WHERE programs_fts MATCH ? AND a.ends_at > ? AND c.shown = 1 LIMIT 1001",
        ('"jeopardy"*', _NOW),
    )

    # Sanity check endpoint access works
    assert client.get("/api/tv/guide/meta").json()["total_channels"] == 100050


def test_scale_latencies_payload_size_and_legacy_cap(scale_client):
    client, _ = scale_client

    # Warm up SQLite page cache and meta cache once, then measure warm latencies.
    endpoints = [
        ("meta", "/api/tv/guide/meta", {}),
        ("guide_page1", "/api/tv/guide", {"paged": 1, "limit": 60, "start": _NOW, "hours": 6}),
        (
            "guide_cursor_95000",
            "/api/tv/guide",
            {"limit": 60, "cursor": "94999:0:94999", "start": _NOW, "hours": 6},
        ),
        (
            "guide_source_m3u1",
            "/api/tv/guide",
            {"source": "m3u:1", "limit": 60, "start": _NOW, "hours": 6},
        ),
        (
            "guide_group_042",
            "/api/tv/guide",
            {
                "source": "m3u:1",
                "category": "Group 042",
                "category_kind": "group",
                "limit": 60,
                "start": _NOW,
                "hours": 6,
            },
        ),
        (
            "guide_genre_sports",
            "/api/tv/guide",
            {
                "category": "Sports",
                "category_kind": "genre",
                "limit": 60,
                "start": _NOW,
                "hours": 6,
            },
        ),
        (
            "guide_genre_scifi_empty",
            "/api/tv/guide",
            {
                "category": "Sci-Fi",
                "category_kind": "genre",
                "limit": 60,
                "start": _NOW,
                "hours": 6,
            },
        ),
        (
            "guide_favorites",
            "/api/tv/guide",
            {"favorites": 1, "limit": 60, "start": _NOW, "hours": 6},
        ),
        (
            "jump_95000",
            "/api/tv/guide/jump",
            {"vcn": "95000", "start": _NOW, "hours": 6, "limit": 60},
        ),
        ("search_channels_hbo", "/api/tv/guide/search", {"q": "hbo"}),
        ("search_programs_jeopardy", "/api/tv/guide/search", {"q": "jeopardy"}),
        ("search_short_fx", "/api/tv/guide/search", {"q": "FX"}),
        ("search_short_4", "/api/tv/guide/search", {"q": "4"}),
    ]

    # Warm-up pass
    for _, url, params in endpoints:
        r = client.get(url, params=params)
        assert r.status_code == 200, f"{url} {params}: {r.text}"

    # One sample can be slow for a reason that is not the endpoint (a garbage
    # collection, a neighbor on a shared runner, a cache rebuilt once). Each
    # is measured several times and the median is held to the bar.
    timings: dict[str, float] = {}
    payload_bytes = 0
    for name, url, params in endpoints:
        samples = []
        for _ in range(5):
            t0 = time.perf_counter()
            resp = client.get(url, params=params)
            samples.append((time.perf_counter() - t0) * 1000.0)
            assert resp.status_code == 200
        dt_ms = sorted(samples)[len(samples) // 2]
        timings[name] = dt_ms
        if name == "guide_page1":
            payload_bytes = len(resp.content)
            data = resp.json()
            assert len(data["channels"]) == 60
        elif name == "guide_genre_scifi_empty":
            assert resp.json()["channels"] == []
        elif name == "jump_95000":
            assert resp.json()["target_vcn"] == "95000"
        elif name == "search_channels_hbo":
            d = resp.json()
            assert d["default_tab"] == "channels"
            assert d["channels_count"] == 20
        elif name == "search_programs_jeopardy":
            d = resp.json()
            assert d["default_tab"] == "programs"
            assert d["programs_count"] > 0

    for name, dt_ms in timings.items():
        assert dt_ms < 50.0, f"{name} took {dt_ms:.2f} ms (>= 50 ms): {timings}"

    print(
        "SCALE_BENCHMARK:",
        f"payload_bytes={payload_bytes}",
        ", ".join(f"{k}={v:.2f}ms" for k, v in timings.items()),
    )

    assert payload_bytes < 250 * 1024, f"60-ch 6h payload was {payload_bytes} bytes (>= 250 KB)"

    # Legacy unpaged /api/tv/guide caps safely at <= 500 channels
    leg = client.get("/api/tv/guide", params={"hours": 6})
    assert leg.status_code == 200
    assert len(leg.json()["channels"]) <= 500
