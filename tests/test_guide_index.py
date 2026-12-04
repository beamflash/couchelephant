"""Tests for materialized channel metadata, genre bitmasks, FTS5, and browse indexes."""
import sqlite3
import time

from app import db
from app.guides.index import (
    CURATED_GENRES,
    GENRE_BIT_BY_NAME,
    bump_meta_version,
    meta_version,
    normalize_genre_mask,
    parse_vcn,
    rebuild_channel_genres,
    rebuild_channels_fts,
    rebuild_programs_fts,
    sync_channel_metadata,
)


def test_parse_vcn_orders_subchannels_and_non_numeric():
    assert parse_vcn("4.1") == (4, 1)
    assert parse_vcn("4.10") == (4, 10)
    assert parse_vcn("4.2") < parse_vcn("4.10")
    assert parse_vcn("1001") == (1001, 0)
    assert parse_vcn(" 12.3 ") == (12, 3)
    assert parse_vcn("ABC") == (999999999, 0)
    assert parse_vcn("") == (999999999, 0)
    assert parse_vcn(None) == (999999999, 0)


def test_normalize_genre_mask_maps_all_11_curated_genres():
    assert len(CURATED_GENRES) == 11
    assert [bit for bit, _ in CURATED_GENRES] == [1 << i for i in range(11)]
    assert GENRE_BIT_BY_NAME["Sports"] == 1
    assert GENRE_BIT_BY_NAME["sports"] == 1
    assert GENRE_BIT_BY_NAME["Sci-Fi"] == 256
    assert GENRE_BIT_BY_NAME["sci-fi"] == 256

    assert normalize_genre_mask(["NFL Football"], section="sports") == 1
    assert normalize_genre_mask(["Weather", "Newsmagazine"]) == 2
    assert normalize_genre_mask([], ptype="movie") == 4
    assert normalize_genre_mask([], section="movies") == 4
    assert normalize_genre_mask(["Feature Film"]) == 4
    assert normalize_genre_mask(["Animation", "Family"]) == 8
    assert normalize_genre_mask(["Sitcom", "Stand-Up"]) == 16
    assert normalize_genre_mask(["Crime", "Mystery"]) == 32
    assert normalize_genre_mask(["Documentary", "History"]) == 64
    assert normalize_genre_mask(["Cooking", "Game Show"]) == 128
    assert normalize_genre_mask(["Science Fiction", "Comedy"]) == (256 | 16)
    assert normalize_genre_mask(["Concert", "Arts"]) == 512
    assert normalize_genre_mask(["Late Night", "Interview"]) == 1024

    # JSON string, None, and false-positive boundaries.
    assert normalize_genre_mask('["Sports", "Talk"]') == (1 | 1024)
    assert normalize_genre_mask(None) == 0
    assert normalize_genre_mask("not-json-drama") == 32
    assert normalize_genre_mask(["Cartoon"]) == 8
    assert normalize_genre_mask(["Stalker"]) == 0


def test_sync_channel_metadata_populates_source_group_shown_and_favorites():
    special_group = 'US | Sports & News "HD" / Caf\u00e9'
    with db.tx() as c:
        c.execute(
            "INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'Main', 'http://x/1.m3u', 1)"
        )
        c.execute(
            "INSERT INTO playlists (id, name, location, enabled) VALUES (2, 'Off', 'http://x/2.m3u', 0)"
        )
        # Antenna channels
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, made_by, hidden) VALUES "
            "('4.1', 'WDAF', 'Fox 4', 'tuner', 0),"
            "('4.10', 'WDAF10', 'Fox 4.10', NULL, 1)"
        )
        # M3U channels
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, made_by, hidden) VALUES "
            "('1001', 'ESPN', 'ESPN HD', 'm3u', 0),"
            "('1002', 'OFFENTRY', 'Disabled Entry', 'm3u', 0),"
            "('1003', 'OFFPL', 'Disabled Playlist', 'm3u', 0),"
            "('1004', 'HIDDEN', 'Hidden M3U', 'm3u', 1),"
            "('ABC', 'NONNUM', 'Non Numeric', 'm3u', 0)"
        )
        c.execute(
            "INSERT INTO playlist_channels "
            "(playlist_id, ext_key, name, group_title, url, vcn, enabled) VALUES "
            "(1, 'k1', 'ESPN', ?, 'http://s/1', '1001', 1),"
            "(1, 'k2', 'OffEntry', 'GroupX', 'http://s/2', '1002', 0),"
            "(2, 'k3', 'OffPl', 'GroupY', 'http://s/3', '1003', 1),"
            "(1, 'k4', 'HiddenM3U', '', 'http://s/4', '1004', 1),"
            "(1, 'k5', 'NonNum', NULL, 'http://s/5', 'ABC', 1)",
            (special_group,),
        )
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES ('4.1', 1), ('1001', 1)")

        sync_channel_metadata(c)

    rows = {r["vcn"]: dict(r) for r in db.query("SELECT * FROM channels")}

    assert rows["4.1"]["source_kind"] == "antenna"
    assert rows["4.1"]["playlist_id"] is None
    assert rows["4.1"]["group_title"] is None
    assert rows["4.1"]["active"] == 1
    assert rows["4.1"]["shown"] == 1
    assert rows["4.1"]["is_favorite"] == 1
    assert (rows["4.1"]["vcn_major"], rows["4.1"]["vcn_minor"]) == (4, 1)

    assert rows["4.10"]["source_kind"] == "antenna"
    assert rows["4.10"]["active"] == 1
    assert rows["4.10"]["shown"] == 0
    assert (rows["4.10"]["vcn_major"], rows["4.10"]["vcn_minor"]) == (4, 10)

    assert rows["1001"]["source_kind"] == "m3u"
    assert rows["1001"]["playlist_id"] == 1
    assert rows["1001"]["group_title"] == special_group
    assert rows["1001"]["active"] == 1
    assert rows["1001"]["shown"] == 1
    assert rows["1001"]["is_favorite"] == 1
    assert (rows["1001"]["vcn_major"], rows["1001"]["vcn_minor"]) == (1001, 0)

    assert rows["1002"]["active"] == 0
    assert rows["1002"]["shown"] == 0
    assert rows["1002"]["playlist_id"] is None

    assert rows["1003"]["active"] == 0
    assert rows["1003"]["shown"] == 0
    assert rows["1003"]["playlist_id"] is None

    assert rows["1004"]["active"] == 1
    assert rows["1004"]["shown"] == 0
    assert rows["1004"]["group_title"] == ""

    assert rows["ABC"]["shown"] == 1
    assert (rows["ABC"]["vcn_major"], rows["ABC"]["vcn_minor"]) == (999999999, 0)

    # Partial sync for a single VCN after removing favorite.
    with db.tx() as c:
        c.execute("DELETE FROM favorite_channels WHERE vcn = '1001'")
        sync_channel_metadata(c, vcns=["1001"])
    assert db.one("SELECT is_favorite FROM channels WHERE vcn = '1001'")["is_favorite"] == 0
    assert db.one("SELECT is_favorite FROM channels WHERE vcn = '4.1'")["is_favorite"] == 1


def test_rebuild_channel_genres_and_fts_populate_indexes():
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO guide_sources (id, kind, name, enabled) VALUES "
            "(1, 'xmltv', 'EnabledXMLTV', 1), (2, 'xmltv', 'DisabledXMLTV', 0)"
        )
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'IPTV', 'http://x', 1)")
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, network, made_by, hidden, guide_link_by, guide_channel_id) VALUES "
            "('4.1', 'WDAF', 'Fox 4', 'FOX', 'tuner', 0, NULL, NULL),"
            "('5.1', 'KCTV', 'CBS 5', 'CBS', 'tuner', 1, NULL, NULL),"
            "('1401', 'HBOE', 'US|HBO-East', 'HBO', 'm3u', 0, NULL, NULL),"
            "('1402', 'WNBC', 'NBC 4', 'NBC', 'tuner', 0, 'user', 99)"
        )
        c.execute(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (1, 'hbo', 'HBO', 'US | Movies', 'http://x/hbo', '1401', 1)"
        )
        sync_channel_metadata(c)

        sports_mask = normalize_genre_mask(["NFL Football"], section="sports")
        scifi_mask = normalize_genre_mask(["Science Fiction", "Comedy"])
        news_mask = normalize_genre_mask(["News"])

        c.execute(
            "INSERT INTO programs (guid, title, grandparent_title, summary, section, genres, genre_mask, source_id) VALUES "
            "('p_live', 'Chiefs vs Bills', 'NFL Football', 'Live game', 'sports', '[\"NFL Football\"]', ?, 1),"
            "('p_24h', 'M\u00dcLLER Show', 'Sci-Fi Series', 'Space comedy', 'shows', '[\"Science Fiction\", \"Comedy\"]', ?, 1),"
            "('p_late', 'Future News', 'Daily', 'Beyond 24h', 'shows', '[\"News\"]', ?, 1),"
            "('p_past', 'Old News', 'Daily', 'Ended', 'shows', '[\"News\"]', ?, 1),"
            "('p_off', 'Disabled Source Show', 'Daily', 'Off', 'shows', '[\"News\"]', ?, 2),"
            "('plex://ep/1', 'Moved Plex', 'Daily', 'Hidden by move', 'shows', '[\"News\"]', ?, NULL)",
            (sports_mask, scifi_mask, news_mask, news_mask, news_mask, news_mask),
        )
        c.execute(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) VALUES "
            "('a1', 'p_live', '4.1', ?, ?, ?),"
            "('a2', 'p_24h', '1401', ?, ?, ?),"
            "('a3', 'p_late', '4.1', ?, ?, ?),"
            "('a4', 'p_past', '4.1', ?, ?, ?),"
            "('a5', 'p_off', '4.1', ?, ?, ?),"
            "('a6', 'p_24h', '5.1', ?, ?, ?),"
            "('a7', 'plex://ep/1', '1402', ?, ?, ?)",
            (
                now - 600, now + 3000, sports_mask,
                now + 3600, now + 7200, scifi_mask,
                now + 86400, now + 90000, news_mask,
                now - 7200, now - 3600, news_mask,
                now + 1000, now + 4600, news_mask,
                now + 1000, now + 4600, scifi_mask,
                now + 1000, now + 4600, news_mask,
            ),
        )
        rebuild_channel_genres(c, now=now)
        rebuild_channels_fts(c)
        rebuild_programs_fts(c)

    cg = {(r["genre_bit"], r["channel_vcn"]) for r in db.query("SELECT * FROM channel_genres")}
    assert cg == {(1, "4.1"), (256, "1401"), (16, "1401")}

    # Trigram search on channels_fts matches "HBO" inside "US|HBO-East" and "NBC" inside "WNBC".
    hbo_hits = db.query(
        "SELECT c.vcn FROM channels_fts f JOIN channels c ON c.rowid = f.rowid "
        "WHERE channels_fts MATCH '\"HBO\"'"
    )
    assert [r["vcn"] for r in hbo_hits] == ["1401"]

    nbc_hits = db.query(
        "SELECT c.vcn FROM channels_fts f JOIN channels c ON c.rowid = f.rowid "
        "WHERE channels_fts MATCH '\"NBC\"'"
    )
    assert [r["vcn"] for r in nbc_hits] == ["1402"]

    # Diacritic folding on programs_fts matches "muller" -> "MÜLLER".
    prog_hits = db.query(
        "SELECT p.guid FROM programs_fts f JOIN programs p ON p.rowid = f.rowid "
        "WHERE programs_fts MATCH 'muller'"
    )
    assert [r["guid"] for r in prog_hits] == ["p_24h"]


def test_indexes_explain_query_plan_and_startup_backfill(tmp_path, monkeypatch):
    conn = db.connect()
    names = {
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('index', 'table')"
        ).fetchall()
    }
    expected_indexes = {
        "idx_channels_shown_order",
        "idx_channels_source_order",
        "idx_channels_group_order",
        "idx_channels_all_group_order",
        "idx_channels_fav_order",
        "idx_channels_meta_counts",
        "idx_channels_callsign_lower",
        "idx_airings_ch_window",
        "idx_airings_ends_at",
    }
    assert expected_indexes.issubset(names)
    assert {"channel_genres", "channels_fts", "programs_fts"}.issubset(names)

    # Seed representative rows and run ANALYZE so SQLite's planner uses real selectivity stats.
    conn.executemany(
        "INSERT INTO channels (vcn, call_sign, title, made_by, shown, vcn_major, vcn_minor) "
        "VALUES (?, ?, ?, 'tuner', 1, ?, 0)",
        [(str(i), f"CH{i}", f"Channel {i}", i) for i in range(1, 101)],
    )
    conn.execute(
        "INSERT INTO programs (guid, title, section, genre_mask) VALUES ('p_ref', 'Ref', 'shows', 256)"
    )
    conn.executemany(
        "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) "
        "VALUES (?, 'p_ref', ?, ?, ?, 256)",
        [
            (f"a_ref_{i}", "4.1" if i < 10 else str((i % 50) + 1), 1000 + i * 100, 1050 + i * 100)
            for i in range(200)
        ],
    )
    conn.executemany(
        "INSERT INTO channel_genres (genre_bit, vcn_major, vcn_minor, channel_vcn) VALUES (?, ?, 0, ?)",
        [(bit, i, str(i)) for bit in (1, 2, 256) for i in range(1, 51)],
    )
    conn.execute("ANALYZE")

    def plan(sql, params=()):
        return " | ".join(
            r["detail"] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
        )

    assert "idx_channels_shown_order" in plan(
        "SELECT vcn FROM channels WHERE shown = 1 ORDER BY vcn_major, vcn_minor, vcn LIMIT 60"
    )
    assert "idx_channels_source_order" in plan(
        "SELECT vcn FROM channels WHERE shown = 1 AND source_kind = 'm3u' AND playlist_id = 1 "
        "ORDER BY vcn_major, vcn_minor, vcn LIMIT 60"
    )
    assert "idx_channels_group_order" in plan(
        "SELECT vcn FROM channels WHERE shown = 1 AND playlist_id = 1 AND group_title = 'Sports' "
        "ORDER BY vcn_major, vcn_minor, vcn LIMIT 60"
    )
    assert "idx_channels_all_group_order" in plan(
        "SELECT vcn FROM channels WHERE shown = 1 AND source_kind = 'm3u' AND group_title = 'Sports' "
        "ORDER BY vcn_major, vcn_minor, vcn LIMIT 60"
    )
    assert "idx_channels_fav_order" in plan(
        "SELECT vcn FROM channels WHERE shown = 1 AND is_favorite = 1 "
        "ORDER BY vcn_major, vcn_minor, vcn LIMIT 60"
    )
    assert "idx_channels_meta_counts" in plan(
        "SELECT source_kind, playlist_id, group_title, COUNT(*) FROM channels "
        "WHERE shown = 1 GROUP BY source_kind, playlist_id, group_title"
    )
    assert "idx_channels_callsign_lower" in plan(
        "SELECT vcn FROM channels WHERE shown = 1 AND ulower(call_sign) >= 'fx' AND ulower(call_sign) < 'fy'"
    )
    assert "idx_airings_ch_window" in plan(
        "SELECT id FROM airings WHERE channel_vcn = '4.1' AND begins_at < ? AND ends_at > ?",
        (2000, 1000),
    )
    assert "idx_airings_ends_at" in plan("SELECT MAX(ends_at) FROM airings")
    cg_plan = plan(
        "SELECT channel_vcn FROM channel_genres WHERE genre_bit = 256 "
        "ORDER BY vcn_major, vcn_minor, channel_vcn LIMIT 60"
    )
    assert "USING PRIMARY KEY (genre_bit=?)" in cg_plan
    assert "TEMP B-TREE" not in cg_plan

    # Startup backfill on an upgraded/unindexed DB.
    db_path = tmp_path / "backfill.db"
    raw = sqlite3.connect(db_path)
    raw.executescript(db.SCHEMA)
    now = int(time.time())
    raw.execute(
        "INSERT INTO channels (vcn, call_sign, title) VALUES ('4.10', 'WDAF', 'Fox 4.10')"
    )
    raw.execute(
        "INSERT INTO programs (guid, title, section, genres) VALUES ('g1', 'Big Game', 'sports', '[\"NFL\"]')"
    )
    raw.execute(
        "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) VALUES ('a1', 'g1', '4.10', ?, ?)",
        (now, now + 3600),
    )
    raw.commit()
    raw.close()

    old_conn = getattr(db._local, "conn", None)
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    if hasattr(db._local, "conn"):
        del db._local.conn
    try:
        db.init()
        ch = db.one("SELECT vcn_major, vcn_minor, source_kind, shown FROM channels WHERE vcn = '4.10'")
        assert (ch["vcn_major"], ch["vcn_minor"], ch["source_kind"], ch["shown"]) == (4, 10, "antenna", 1)
        assert db.one("SELECT genre_mask FROM programs WHERE guid = 'g1'")["genre_mask"] == 1
        assert db.one("SELECT genre_mask FROM airings WHERE id = 'a1'")["genre_mask"] == 1
        assert db.one("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.10'")["genre_bit"] == 1
        assert db.one("SELECT rowid FROM channels_fts WHERE channels_fts MATCH '\"WDAF\"'") is not None
        assert db.one("SELECT rowid FROM programs_fts WHERE programs_fts MATCH 'Big'") is not None
    finally:
        if hasattr(db._local, "conn"):
            db._local.conn.close()
            del db._local.conn
        if old_conn is not None:
            db._local.conn = old_conn


def test_startup_backfill_runs_once_and_skips_restarts(tmp_path, monkeypatch):
    from app.guides import index as guide_index

    db_path = tmp_path / "once.db"
    raw = sqlite3.connect(db_path)
    raw.executescript(db.SCHEMA)
    now = int(time.time())
    # Digit-prefixed non-numeric VCNs and an unmapped genre that stay 999999999 / 0.
    raw.execute(
        "INSERT INTO channels (vcn, call_sign, title) VALUES ('12A', 'K12A', 'Ch 12A'), ('4-1', 'K41', 'Ch 4-1')"
    )
    raw.execute(
        "INSERT INTO programs (guid, title, section, genres) VALUES ('g_act', 'Action Hour', 'shows', '[\"Action\"]')"
    )
    raw.execute(
        "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) VALUES ('a_act', 'g_act', '12A', ?, ?)",
        (now, now + 3600),
    )
    raw.commit()
    raw.close()

    old_conn = getattr(db._local, "conn", None)
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    if hasattr(db._local, "conn"):
        del db._local.conn
    try:
        db.init()
        assert db.get_setting("guide_index_backfill_v1") == "1"

        calls = {"sync": 0, "genres": 0, "c_fts": 0, "p_fts": 0}

        def spy(name, fn):
            def wrapper(*args, **kwargs):
                calls[name] += 1
                return fn(*args, **kwargs)
            return wrapper

        monkeypatch.setattr(guide_index, "sync_channel_metadata", spy("sync", guide_index.sync_channel_metadata))
        monkeypatch.setattr(guide_index, "rebuild_channel_genres", spy("genres", guide_index.rebuild_channel_genres))
        monkeypatch.setattr(guide_index, "rebuild_channels_fts", spy("c_fts", guide_index.rebuild_channels_fts))
        monkeypatch.setattr(guide_index, "rebuild_programs_fts", spy("p_fts", guide_index.rebuild_programs_fts))

        db.init()
        assert calls == {"sync": 0, "genres": 0, "c_fts": 0, "p_fts": 0}
    finally:
        if hasattr(db._local, "conn"):
            db._local.conn.close()
            del db._local.conn
        if old_conn is not None:
            db._local.conn = old_conn


def test_meta_version_is_monotonic():
    v1 = meta_version()
    v2 = bump_meta_version()
    assert v2 > v1
    assert meta_version() == v2
