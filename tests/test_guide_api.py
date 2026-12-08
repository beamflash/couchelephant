"""Tests for guide meta, groups, keyset-paginated guide, jump, facets, and demo/test hooks."""
import time

from app import db, filters
from app.guides import index as guide_index
from tests import demo_guide, demo_world


def _seed_large_guide():
    """Seed Antenna + 2 enabled playlists + 1 disabled playlist + special/duplicate groups."""
    now = int(time.time()) // 3600 * 3600
    special_group = 'US | Sports & News "HD" / Caf\u00e9'
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, enabled) VALUES ('xmltv', 'XMLTV', 1)"
        ).lastrowid
        c.execute(
            "INSERT INTO playlists (id, name, location, enabled) VALUES "
            "(1, 'Main IPTV', 'http://x/1.m3u', 1),"
            "(2, 'Backup IPTV', 'http://x/2.m3u', 1),"
            "(3, 'Disabled IPTV', 'http://x/3.m3u', 0)"
        )
        # Antenna channels (including 4.1, 4.2, 4.10, hidden 5.1, non-numeric ABC)
        channels = [
            ("4.1", "KDAF", "Fox 4.1", "tuner", 0, None, None),
            ("4.2", "ANT2", "Antenna 4.2", "tuner", 0, None, None),
            ("4.10", "ANT10", "Antenna 4.10", "tuner", 0, None, None),
            ("5.1", "HIDDEN5", "Hidden 5.1", "tuner", 1, None, None),
            # M3U channels across playlists
            ("1001", "ESPN", "ESPN East", "m3u", 0, "1", "sp1"),
            ("1002", "NEWS1", "News Channel 1", "m3u", 0, "1", "nw1"),
            ("1003", "NOGUIDE", "Bare IPTV", "m3u", 0, None, None),
            ("1004", "DISM3U", "Hidden M3U", "m3u", 1, "1", "hid1"),
            ("2001", "SPORT2", "Sports Two", "m3u", 0, "2", "sp2"),
            ("2002", "UNGRP2", "Ungrouped Two", "m3u", 0, "2", None),
            ("3001", "OFFPL", "Off Playlist", "m3u", 0, "3", "off1"),
            ("ABC", "NONNUM", "Alpha Channel", "m3u", 0, "2", None),
        ]
        for vcn, call, title, made_by, hidden, gcid, _ in channels:
            c.execute(
                "INSERT INTO channels (vcn, call_sign, title, made_by, hidden, guide_channel_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (vcn, call, title, made_by, hidden, 1 if gcid else None),
            )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?, ?, ?, ?, ?, ?, 1)",
            [
                (1, "k1", "ESPN", special_group, "http://s/1001", "1001"),
                (1, "k2", "News", "Sports", "http://s/1002", "1002"),
                (1, "k3", "Bare", "", "http://s/1003", "1003"),
                (1, "k4", "Hidden", special_group, "http://s/1004", "1004"),
                (2, "k5", "Sports2", special_group, "http://s/2001", "2001"),
                (2, "k6", "Ungrp2", None, "http://s/2002", "2002"),
                (3, "k7", "OffPl", "OffGroup", "http://s/3001", "3001"),
                (2, "k8", "Alpha", "Other", "http://s/abc", "ABC"),
            ],
        )
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES ('4.2', 1), ('1001', 1)")
        guide_index.sync_channel_metadata(c)

        sports_mask = guide_index.normalize_genre_mask(["NFL Football"], section="sports")
        comedy_mask = guide_index.normalize_genre_mask(["Comedy"])
        news_mask = guide_index.normalize_genre_mask(["News"])

        c.execute(
            "INSERT INTO programs (guid, title, grandparent_title, section, genres, genre_mask, source_id) VALUES "
            "('p_sport', 'Big Game', 'NFL Football', 'sports', '[\"NFL Football\"]', ?, ?),"
            "('p_comedy', 'Sitcom Hour', '', 'shows', '[\"Comedy\"]', ?, ?),"
            "('p_news', 'Nightly News', '', 'shows', '[\"News\"]', ?, ?)",
            (sports_mask, sid, comedy_mask, sid, news_mask, sid),
        )
        # 4.1 has comedy now and sport later in 24h (so Sports filter must still show comedy now without a gap!)
        # 1001 has sport now; 1002 has news now; 2001 has sport in 10h (outside 6h window, inside 24h).
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, premiere, drm, genre_mask) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
            [
                ("a_41_com", "p_comedy", "4.1", now, now + 3600, 0, comedy_mask),
                ("a_41_spt", "p_sport", "4.1", now + 8 * 3600, now + 10 * 3600, 1, sports_mask),
                ("a_1001_spt", "p_sport", "1001", now, now + 3600, 1, sports_mask),
                ("a_1002_nws", "p_news", "1002", now, now + 3600, 0, news_mask),
                ("a_2001_spt", "p_sport", "2001", now + 10 * 3600, now + 12 * 3600, 0, sports_mask),
            ],
        )
        guide_index.rebuild_channel_genres(c, now=now)
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()
    return now, special_group


def test_guide_meta_counts_dedupes_groups_and_excludes_antenna_from_ungrouped(client):
    now, special_group = _seed_large_guide()

    r = client.get("/api/tv/guide/meta")
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True
    assert d["total_channels"] == 9  # 3 antenna + 6 active shown m3u (5.1, 1004, 3001 excluded)
    assert d["favorites_count"] == 2
    assert d["guide_start"] == now
    assert d["guide_end"] == now + 12 * 3600
    assert len(d["curated_genres"]) == 12
    assert d["curated_genres"][0] == {"id": "all", "name": "All"}

    sources = {s["id"]: s for s in d["sources"]}
    assert set(sources) == {"all", "antenna", "m3u:1", "m3u:2"}
    assert sources["all"]["count"] == 9
    assert sources["antenna"]["count"] == 3
    assert sources["m3u:1"]["count"] == 3
    assert sources["m3u:2"]["count"] == 3

    # Deduplicated across m3u:1 and m3u:2; Ungrouped at the end and excludes Antenna!
    groups = {g["id"]: g for g in d["groups"]}
    assert groups[special_group]["count"] == 2  # 1001 (m3u:1) + 2001 (m3u:2); 1004 hidden excluded
    assert groups["Sports"]["count"] == 1
    assert groups["Other"]["count"] == 1
    assert groups["__ungrouped__"]["count"] == 2  # 1003 ("") + 2002 (NULL); NO antenna rows!
    assert d["groups"][-1]["id"] == "__ungrouped__"
    assert d["groups_truncated"] is False

    # Scoped to m3u:1
    d1 = client.get("/api/tv/guide/meta", params={"source": "m3u:1"}).json()
    g1 = {g["id"]: g for g in d1["groups"]}
    assert g1 == {
        special_group: {"id": special_group, "name": special_group, "count": 1},
        "Sports": {"id": "Sports", "name": "Sports", "count": 1},
        "__ungrouped__": {"id": "__ungrouped__", "name": "Ungrouped", "count": 1},
    }

    # Scoped to antenna -> no IPTV groups
    da = client.get("/api/tv/guide/meta", params={"source": "antenna"}).json()
    assert da["groups"] == []
    assert da["groups_truncated"] is False


def test_guide_meta_omits_antenna_when_no_antenna_channels_or_hdhr_and_caches(client):
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'IPTV', 'http://x', 1)")
        c.execute("INSERT INTO channels (vcn, call_sign, title, made_by) VALUES ('100', 'C1', 'Ch 1', 'm3u')")
        c.execute(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (1, 'k1', 'Ch1', 'News', 'http://s/1', '100', 1)"
        )
        guide_index.sync_channel_metadata(c)
    guide_index.bump_meta_version()

    d1 = client.get("/api/tv/guide/meta").json()
    assert [s["id"] for s in d1["sources"]] == ["all", "m3u:1"]

    # Cache check: direct SQL insert without bumping meta_version returns cached count
    with db.tx() as c:
        c.execute("INSERT INTO channels (vcn, call_sign, title, made_by) VALUES ('101', 'C2', 'Ch 2', 'm3u')")
        c.execute(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (1, 'k2', 'Ch2', 'News', 'http://s/2', '101', 1)"
        )
        guide_index.sync_channel_metadata(c)
    d_cached = client.get("/api/tv/guide/meta").json()
    assert d_cached["total_channels"] == 1

    guide_index.bump_meta_version()
    d_fresh = client.get("/api/tv/guide/meta").json()
    assert d_fresh["total_channels"] == 2


def test_guide_meta_truncates_large_group_lists_and_groups_endpoint_searches(client):
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'Big1', 'http://x/1', 1)")
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (2, 'Big2', 'http://x/2', 1)")
        ch_rows = []
        pc_rows = []
        for i in range(1, 511):
            vcn = str(1000 + i)
            pid = 1 if i <= 505 else 2
            grp = f"Group {i:03d}" if i <= 505 else f"Extra {i:03d}"
            ch_rows.append((vcn, f"C{i}", f"Chan {i}", "m3u", pid, grp, 1000 + i, 0))
            pc_rows.append((pid, f"k{i}", f"Chan {i}", grp, f"http://s/{i}", vcn))
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
            "group_title, active, shown, vcn_major, vcn_minor) VALUES (?,?,?,?,'m3u',?,?,1,1,?,?)",
            ch_rows,
        )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            pc_rows,
        )
    guide_index.bump_meta_version()

    meta_all = client.get("/api/tv/guide/meta").json()
    assert len(meta_all["groups"]) == 250
    assert meta_all["groups_truncated"] is True

    meta_pl1 = client.get("/api/tv/guide/meta", params={"source": "m3u:1"}).json()
    assert len(meta_pl1["groups"]) == 500
    assert meta_pl1["groups_truncated"] is True

    srch = client.get("/api/tv/guide/groups", params={"source": "m3u:1", "q": "group 50", "limit": 10}).json()
    assert srch["ok"] is True
    assert srch["total"] == 6  # 500..505
    assert srch["truncated"] is False
    assert [g["id"] for g in srch["groups"]] == [f"Group {i:03d}" for i in range(500, 506)]


def test_guide_keyset_pagination_after_before_around_and_deleted_cursor(client):
    now, _ = _seed_large_guide()

    p1 = client.get("/api/tv/guide", params={"paged": 1, "limit": 3, "start": now, "hours": 6}).json()
    assert p1["ok"] is True
    assert [c["channel"]["number"] for c in p1["channels"]] == ["4.1", "4.2", "4.10"]
    assert p1["has_prev"] is False
    assert p1["has_next"] is True
    assert p1["prev_cursor"] == "4:1:4.1"
    assert p1["next_cursor"] == "4:10:4.10"

    p2 = client.get(
        "/api/tv/guide",
        params={"limit": 3, "cursor": p1["next_cursor"], "direction": "after", "start": now},
    ).json()
    assert [c["channel"]["number"] for c in p2["channels"]] == ["1001", "1002", "1003"]
    assert p2["has_prev"] is True
    assert p2["has_next"] is True

    p3 = client.get(
        "/api/tv/guide",
        params={"limit": 3, "cursor": p2["next_cursor"], "direction": "after", "start": now},
    ).json()
    assert [c["channel"]["number"] for c in p3["channels"]] == ["2001", "2002", "ABC"]
    assert p3["has_prev"] is True
    assert p3["has_next"] is False

    # Page backward from p3's prev_cursor
    back = client.get(
        "/api/tv/guide",
        params={"limit": 3, "cursor": p3["prev_cursor"], "direction": "before", "start": now},
    ).json()
    assert [c["channel"]["number"] for c in back["channels"]] == ["1001", "1002", "1003"]
    assert back["has_prev"] is True
    assert back["has_next"] is True

    # Delete cursor channel (4.10) mid-browse; advancing from "4:10:4.10" must still land on 1001
    with db.tx() as c:
        c.execute("DELETE FROM channels WHERE vcn = '4.10'")
    after_del = client.get(
        "/api/tv/guide",
        params={"limit": 3, "cursor": p1["next_cursor"], "direction": "after", "start": now},
    ).json()
    assert [c["channel"]["number"] for c in after_del["channels"]] == ["1001", "1002", "1003"]

    # Around anchor
    around = client.get(
        "/api/tv/guide",
        params={"limit": 5, "direction": "around", "anchor": "1002", "start": now},
    ).json()
    nums = [c["channel"]["number"] for c in around["channels"]]
    assert "1002" in nums and len(nums) == 5


def test_guide_curated_genre_uses_24h_channel_genres_and_marks_programs(client):
    now, _ = _seed_large_guide()

    d = client.get(
        "/api/tv/guide",
        params={"source": "all", "category": "Sports", "category_kind": "genre", "start": now, "hours": 6},
    ).json()
    # 4.1 (sport at +8h), 1001 (sport now), 2001 (sport at +10h) are all in 24h channel_genres!
    # 1002 (News only) is excluded.
    assert [c["channel"]["number"] for c in d["channels"]] == ["4.1", "1001", "2001"]
    assert d["applied_filter"] == {
        "source": "all",
        "category": "Sports",
        "category_kind": "genre",
        "favorites": False,
        "fallback_applied": False,
    }
    ch41 = d["channels"][0]
    # 4.1 shows its Comedy airing in [now, now+6h) without a blank gap, with matches_category=False
    assert len(ch41["programs"]) == 1
    assert ch41["programs"][0]["title"] == "Sitcom Hour"
    assert ch41["programs"][0]["matches_category"] is False

    ch1001 = d["channels"][1]
    assert ch1001["programs"][0]["matches_category"] is True
    assert ch1001["channel"]["source_id"] == "m3u:1"
    assert ch1001["channel"]["source_name"] == "Main IPTV"

    # Disambiguate IPTV group named "Sports" vs curated genre "Sports"
    grp = client.get(
        "/api/tv/guide",
        params={"source": "all", "category": "Sports", "category_kind": "group", "start": now, "hours": 6},
    ).json()
    assert [c["channel"]["number"] for c in grp["channels"]] == ["1002"]


def test_guide_non_genre_keeps_no_guide_channels_and_ungrouped_excludes_antenna(client):
    now, special_group = _seed_large_guide()

    # Ungrouped under All returns only M3U ungrouped channels (1003, 2002), NEVER Antenna!
    ungrp = client.get(
        "/api/tv/guide",
        params={"source": "all", "category": "__ungrouped__", "category_kind": "group", "start": now},
    ).json()
    assert [c["channel"]["number"] for c in ungrp["channels"]] == ["1003", "2002"]
    assert ungrp["channels"][0]["no_guide"] is True
    assert ungrp["channels"][0]["programs"] == []

    # Special-char group across playlists + favorites composition
    sp = client.get(
        "/api/tv/guide",
        params={"source": "all", "category": special_group, "category_kind": "group", "favorites": 1, "start": now},
    ).json()
    assert [c["channel"]["number"] for c in sp["channels"]] == ["1001"]


def test_guide_vcns_horizontal_chunk_and_stale_filter_fallback(client):
    now, _ = _seed_large_guide()

    # > 60 VCNs -> 400
    too_many = ",".join(str(i) for i in range(61))
    assert client.get("/api/tv/guide", params={"vcns": too_many, "start": now}).status_code == 400

    # Valid vcns slice for later 6h chunk picks up 4.1's +8h sports airing
    chunk = client.get(
        "/api/tv/guide",
        params={"vcns": "4.1,1003", "start": now + 6 * 3600, "hours": 6},
    ).json()
    assert [c["channel"]["number"] for c in chunk["channels"]] == ["4.1", "1003"]
    assert [p["title"] for p in chunk["channels"][0]["programs"]] == ["Big Game"]
    assert chunk["channels"][1]["programs"] == []

    # Stale playlist source -> fallback_applied=True, HTTP 200, resolves to all
    stale_src = client.get(
        "/api/tv/guide",
        params={"source": "m3u:999", "category": "Missing", "start": now},
    ).json()
    assert stale_src["ok"] is True
    assert stale_src["applied_filter"] == {
        "source": "all",
        "category": "all",
        "category_kind": "",
        "favorites": False,
        "fallback_applied": True,
    }
    assert len(stale_src["channels"]) == 9

    # Stale group on valid playlist -> keeps source, falls back category to all
    stale_grp = client.get(
        "/api/tv/guide",
        params={"source": "m3u:1", "category": "DeletedGroup", "category_kind": "group", "start": now},
    ).json()
    assert stale_grp["applied_filter"] == {
        "source": "m3u:1",
        "category": "all",
        "category_kind": "",
        "favorites": False,
        "fallback_applied": True,
    }
    assert [c["channel"]["number"] for c in stale_grp["channels"]] == ["1001", "1002", "1003"]


def test_guide_jump_exact_shorthand_hidden_404_and_filter_cleared(client):
    now, _ = _seed_large_guide()

    # Exact match inside active filter
    j1 = client.get(
        "/api/tv/guide/jump",
        params={"vcn": "1002", "source": "m3u:1", "start": now, "hours": 6, "limit": 10},
    )
    assert j1.status_code == 200
    d1 = j1.json()
    assert d1["target_vcn"] == "1002"
    assert d1["filter_cleared"] is False
    assert [c["channel"]["number"] for c in d1["window"]["channels"]] == ["1001", "1002", "1003"]

    # Shorthand "4" -> "4.1" when "4" does not exist; clears m3u:1 filter to reach 4.1
    j2 = client.get(
        "/api/tv/guide/jump",
        params={"vcn": "4", "source": "m3u:1", "start": now, "hours": 6, "limit": 5},
    )
    assert j2.status_code == 200
    d2 = j2.json()
    assert d2["target_vcn"] == "4.1"
    assert d2["filter_cleared"] is True
    assert d2["cleared_reason"] == "Showing all channels to reach 4.1"
    assert d2["window"]["channels"][0]["channel"]["number"] == "4.1"

    # Hidden antenna channel (5.1), disabled M3U channel (1004 / 3001), missing (99999) -> 404
    for bad in ("5.1", "5", "1004", "3001", "99999"):
        resp = client.get("/api/tv/guide/jump", params={"vcn": bad, "start": now})
        assert resp.status_code == 404
        assert resp.json() == {"ok": False, "error": f"Channel {bad} is not in the guide."}

    # Secondary channel exclude clears filter so Jump still lands on the target channel
    j3 = client.get(
        "/api/tv/guide/jump",
        params={"vcn": "1002", "source": "all", "x": "channel:1002", "start": now, "limit": 5},
    )
    assert j3.status_code == 200
    d3 = j3.json()
    assert d3["target_vcn"] == "1002"
    assert d3["filter_cleared"] is True
    assert any(c["channel"]["number"] == "1002" for c in d3["window"]["channels"])

    # Invalid source names never grow the metadata cache
    from app.guides import query as guide_query

    guide_query.clear_meta_cache()
    assert client.get("/api/tv/guide/meta", params={"source": "bogus_1"}).status_code == 200
    assert client.get("/api/tv/guide/meta", params={"source": "bogus_2"}).status_code == 200
    assert not guide_query._META_CACHE


def test_guide_jump_window_centers_target_with_before_rows(client):
    now = int(time.time()) // 3600 * 3600
    with db.tx() as c:
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, shown, vcn_major, vcn_minor) "
            "VALUES (?, ?, ?, 'tuner', 'antenna', 1, ?, 0)",
            [(str(i), f"C{i}", f"Ch {i}", i) for i in range(1, 51)],
        )
    resp = client.get("/api/tv/guide/jump", params={"vcn": "25", "start": now, "limit": 25}).json()
    nums = [c["channel"]["number"] for c in resp["window"]["channels"]]
    # before = min(10, 25 // 5) = 5 rows above -> 20..24, then 25..44 (20 rows)
    assert len(nums) == 25
    assert nums[0] == "20"
    assert nums[5] == "25"
    assert nums[-1] == "44"


def test_legacy_unpaged_tv_guide_enforces_500_channel_cap_and_order(client):
    now = int(time.time())
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'Big', 'http://x', 1)")
        rows = []
        pc_rows = []
        for i in range(1, 581):
            vcn = str(1000 + i)
            rows.append((vcn, f"M{i}", f"IPTV {i}", "m3u", "m3u", 1, 1, 1, 0, 1000 + i, 0))
            pc_rows.append((1, f"k{i}", f"IPTV {i}", "Grp", f"http://s/{i}", vcn))
        # Add 10 antenna channels with airings and mark 2 IPTV channels as favorites
        c.execute("INSERT INTO programs (guid, title, section) VALUES ('p_ant', 'Ant Show', 'shows')")
        air_rows = []
        for i in range(1, 11):
            vcn = f"{i}.1"
            rows.append((vcn, f"A{i}", f"Ant {i}", "tuner", "antenna", None, 1, 1, 0, i, 1))
            air_rows.append((f"air_{i}", "p_ant", vcn, now - 300, now + 3600))
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
            "active, shown, is_favorite, vcn_major, vcn_minor) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) VALUES (?,?,?,?,?)",
            air_rows,
        )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            pc_rows,
        )
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES ('1550', 1), ('1560', 1)")
        c.execute("UPDATE channels SET is_favorite = 1 WHERE vcn IN ('1550', '1560')")

    d = client.get("/api/tv/guide", params={"hours": 6}).json()
    assert set(d.keys()) == {"ok", "now", "start", "end", "channels"}
    assert len(d["channels"]) == 500
    nums = [c["channel"]["number"] for c in d["channels"]]
    # Favorites first, then Antenna, then lowest IPTV VCNs
    assert nums[:2] == ["1550", "1560"]
    assert nums[2:12] == [f"{i}.1" for i in range(1, 11)]
    assert nums[12] == "1001"


def test_facets_omits_channels_and_demo_add_news_populates_genre_indexes(client, synced):
    sections = [s["title"] for s in filters.facets()]
    assert sections == ["Kind", "Genres", "Teams"]
    assert "Channels" not in sections

    # demo_world.add_news() populates genre_mask, channel_genres, and programs_fts
    v_before = guide_index.meta_version()
    # Ensure demo_guide channels exist (synced fixture uses fake_plex lineup; seed 9.1/41.1 airings if needed)
    for vcn in ("9.1", "41.1"):
        with db.tx() as c:
            c.execute("INSERT OR IGNORE INTO channels (vcn, call_sign, title) VALUES (?, ?, ?)",
                      (vcn, demo_guide.CHANNELS[vcn][0], demo_guide.CHANNELS[vcn][1]))
            c.execute("INSERT OR IGNORE INTO programs (guid, title, section) VALUES ('p_base', 'Base', 'shows')")
            c.execute(
                "INSERT OR IGNORE INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) "
                "VALUES (?, 'p_base', ?, 1000, 2000)",
                (f"base-{vcn}", vcn),
            )
    demo_world.add_news()
    assert guide_index.meta_version() > v_before
    prog = db.one("SELECT genre_mask FROM programs WHERE guid = 'plex://episode/demo-news-late'")
    assert prog["genre_mask"] & 2
    cg = db.query("SELECT channel_vcn FROM channel_genres WHERE genre_bit = 2")
    assert {"9.1", "41.1"}.issubset({r["channel_vcn"] for r in cg})
    fts = db.one("SELECT rowid FROM programs_fts WHERE programs_fts MATCH 'Late'")
    assert fts is not None


def test_grid_horizon_subqueries_and_query_plans(client):
    now, special_group = _seed_large_guide()
    grid = client.get("/api/grid", params={"start": now, "end": now + 3600}).json()
    assert grid["guide_start"] == now
    assert grid["guide_end"] == now + 12 * 3600

    conn = db.connect()
    conn.execute("ANALYZE")
    from app.guides import query as guide_query

    for label, resolved, cmp_op, cmp_key, desc in [
        ("all", guide_query._resolve_filter(), ">", (4, 1, "4.1"), False),
        ("before", guide_query._resolve_filter(), "<", (1001, 0, "1001"), True),
        ("antenna", guide_query._resolve_filter(source="antenna"), "", None, False),
        ("m3u", guide_query._resolve_filter(source="m3u:1"), "", None, False),
        ("all_group", guide_query._resolve_filter(category=special_group, category_kind="group"), "", None, False),
        ("pl_group", guide_query._resolve_filter(source="m3u:1", category="Sports", category_kind="group"), "", None, False),
        ("fav", guide_query._resolve_filter(favorites=True), "", None, False),
        ("genre", guide_query._resolve_filter(category="Sports", category_kind="genre"), "", None, False),
    ]:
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
            else "c.vcn_major DESC, c.vcn_minor DESC, c.vcn DESC"
            if desc
            else "c.vcn_major, c.vcn_minor, c.vcn"
        )
        sql = f"EXPLAIN QUERY PLAN SELECT c.vcn FROM {from_sql} WHERE {' AND '.join(where)} ORDER BY {order_expr} LIMIT 61"
        plan = " | ".join(r["detail"] for r in conn.execute(sql, tuple(args)).fetchall())
        assert "SCAN channels" not in plan, f"{label}: {plan}"
        assert "SCAN cg" not in plan, f"{label}: {plan}"
        assert "TEMP B-TREE" not in plan, f"{label}: {plan}"


def test_apple_test_server_cursor_rows_skips_paged_and_filtered_requests(client):
    import ast
    import json
    import pathlib

    now, _ = _seed_large_guide()
    src_path = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "apple_test_server.py"
    src_text = src_path.read_text(encoding="utf-8")
    tree = ast.parse(src_text)
    fn_node = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_cursor_rows"
    )
    fn_src = ast.get_source_segment(src_text, fn_node)
    assert fn_src is not None

    from app import web

    ns = {"web": web, "json": json}
    exec(fn_src, ns)

    orig_middleware = list(web.app.user_middleware)
    web.app.middleware_stack = None
    ns["_cursor_rows"]()
    web.app.middleware_stack = web.app.build_middleware_stack()
    try:
        # Unfiltered page 1 injects 50.1..53.1
        unfiltered = client.get("/api/tv/guide", params={"paged": 1, "start": now}).json()
        nums = [c["channel"]["number"] for c in unfiltered["channels"]]
        assert {"50.1", "51.1", "52.1", "53.1"}.issubset(set(nums))

        # Any of tab, cursor, anchor, vcns, favorites=1, non-all source, non-all category skips injection
        skip_cases = [
            {"tab": "sports"},
            {"limit": 10, "cursor": "4:1:4.1", "start": now},
            {"limit": 10, "direction": "around", "anchor": "1001", "start": now},
            {"vcns": "4.1,1001", "start": now},
            {"vcns": "4.1", "start": now + 3600},
            {"favorites": 1, "start": now},
            {"source": "m3u:1", "start": now},
            {"category": "Sports", "category_kind": "genre", "start": now},
        ]
        for params in skip_cases:
            res = client.get("/api/tv/guide", params=params).json()
            got_nums = {c["channel"]["number"] for c in res["channels"]}
            assert not got_nums & {"50.1", "51.1", "52.1", "53.1"}, f"injected on {params}"

        # A time-chunk fetch (vcns + a later start) must carry the named rows,
        # cut to its window, or the app trims their listings and loses them.
        # 51.1 runs to now+180m: a window from now+120m for 2 h holds its tail.
        later = client.get("/api/tv/guide", params={
            "paged": 1, "vcns": "51.1,52.1,4.1", "start": now + 7200, "hours": 2}).json()
        rows = {c["channel"]["number"]: c for c in later["channels"]}
        assert [p["id"] for p in rows["51.1"]["programs"]] == ["cursor-51.1-1"]
        assert [p["id"] for p in rows["52.1"]["programs"]] == ["cursor-52.1-1"]
        assert "53.1" not in rows and "50.1" not in rows
        # Times stay those of the first page, not re-derived from the new start.
        assert rows["51.1"]["programs"][0]["begins_at"] == now + 3600
    finally:
        web.app.user_middleware = orig_middleware
        web.app.middleware_stack = web.app.build_middleware_stack()


def test_guide_jump_position_endpoints_and_filters(client):
    now = int(time.time()) // 3600 * 3600
    sports_mask = guide_index.normalize_genre_mask(["NFL Football"], section="sports")
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'IPTV 1', 'http://x/1', 1)")
        c.execute("INSERT INTO programs (guid, title, section, genres, genre_mask) "
                  "VALUES ('p_spt', 'Sport', 'sports', '[\"NFL Football\"]', ?)", (sports_mask,))
        ch_rows = []
        pc_rows = []
        air_rows = []
        for i in range(1, 51):
            vcn = str(i)
            grp = "SportsGrp" if i <= 20 else "NewsGrp"
            ch_rows.append((vcn, f"C{i}", f"Ch {i}", "m3u", "m3u", 1, grp, 1, 1, 1 if i % 5 == 0 else 0, i, 0))
            pc_rows.append((1, f"k{i}", f"Ch {i}", grp, f"http://s/{i}", vcn))
            if i <= 15:
                air_rows.append((f"a{i}", "p_spt", vcn, now - 300, now + 3600, sports_mask))
        # Also add 2 antenna channels
        ch_rows.append(("101", "A101", "Ant 101", "tuner", "antenna", None, None, 1, 1, 1, 101, 0))
        ch_rows.append(("102", "A102", "Ant 102", "tuner", "antenna", None, None, 1, 1, 0, 102, 0))
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, made_by, source_kind, playlist_id, "
            "group_title, active, shown, is_favorite, vcn_major, vcn_minor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ch_rows,
        )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            pc_rows,
        )
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) "
            "VALUES (?,?,?,?,?,?)",
            air_rows,
        )
        guide_index.rebuild_channel_genres(c, now=now)

    # All 52 channels: top, q1, half, q3, bottom
    expected = {
        "top": "1",        # idx 0
        "q1": "14",        # round(0.25 * 51) = 13 -> vcn 14
        "half": "27",      # round(0.5 * 51) = 26 -> vcn 27
        "q3": "39",        # round(0.75 * 51) = 38 -> vcn 39
        "bottom": "102",   # last channel
    }
    for pos, want_vcn in expected.items():
        r = client.get("/api/tv/guide/jump", params={"position": pos, "start": now, "limit": 10})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["ok"] is True
        assert d["filter_cleared"] is False
        assert d["cleared_reason"] is None
        assert d["target_vcn"] == want_vcn
        nums = [c["channel"]["number"] for c in d["window"]["channels"]]
        assert want_vcn in nums
        if pos == "top":
            assert nums[0] == "1"
            assert d["window"]["has_prev"] is False
            assert d["window"]["has_next"] is True
        elif pos == "bottom":
            assert nums[-1] == "102"
            assert nums == ["43", "44", "45", "46", "47", "48", "49", "50", "101", "102"]
            assert d["window"]["has_prev"] is True
            assert d["window"]["has_next"] is False

    # Aliases and case-insensitivity + fraction
    assert client.get("/api/tv/guide/jump", params={"position": "QUARTER", "start": now, "limit": 10}).json()["target_vcn"] == "14"
    assert client.get("/api/tv/guide/jump", params={"position": "Middle", "start": now, "limit": 10}).json()["target_vcn"] == "27"
    assert client.get("/api/tv/guide/jump", params={"position": "three_quarters", "start": now, "limit": 10}).json()["target_vcn"] == "39"
    assert client.get("/api/tv/guide/jump", params={"fraction": 0.5, "start": now, "limit": 10}).json()["target_vcn"] == "27"

    # Active source + group + favorites filters are preserved (never cleared)
    grp_half = client.get(
        "/api/tv/guide/jump",
        params={"position": "half", "source": "m3u:1", "category": "SportsGrp", "category_kind": "group", "start": now, "limit": 10},
    ).json()
    assert grp_half["filter_cleared"] is False
    # 20 channels in SportsGrp -> round(0.5 * 19) = 10 -> vcn 11
    assert grp_half["target_vcn"] == "11"
    assert all(int(c["channel"]["number"]) <= 20 for c in grp_half["window"]["channels"])

    fav_bot = client.get(
        "/api/tv/guide/jump",
        params={"position": "bottom", "source": "m3u:1", "favorites": 1, "start": now, "limit": 5},
    ).json()
    assert fav_bot["filter_cleared"] is False
    # m3u:1 favorites are 5,10,15,20,25,30,35,40,45,50 -> last 5 are 30..50
    assert fav_bot["target_vcn"] == "50"
    assert [c["channel"]["number"] for c in fav_bot["window"]["channels"]] == ["30", "35", "40", "45", "50"]

    genre_q3 = client.get(
        "/api/tv/guide/jump",
        params={"position": "q3", "category": "Sports", "category_kind": "genre", "start": now, "limit": 5},
    ).json()
    assert genre_q3["filter_cleared"] is False
    # 15 sports channels -> round(0.75 * 14) = 10 -> vcn 11
    assert genre_q3["target_vcn"] == "11"

    # Empty filter result returns 200 with empty window and filter_cleared=False
    empty = client.get(
        "/api/tv/guide/jump",
        params={"position": "half", "source": "antenna", "category": "News", "category_kind": "genre", "start": now},
    )
    assert empty.status_code == 200
    ed = empty.json()
    assert ed["ok"] is True
    assert ed["target_vcn"] == ""
    assert ed["filter_cleared"] is False
    assert ed["window"]["channels"] == []

    # Invalid position returns 400
    bad = client.get("/api/tv/guide/jump", params={"position": "nowhere"})
    assert bad.status_code == 400


def test_tv_guide_facets_endpoint(client):
    now = int(time.time()) // 3600 * 3600
    with db.tx() as c:
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, active, shown, vcn_major, vcn_minor) "
            "VALUES ('4.1', 'WDAF', 'FOX 4', 1, 1, 4, 1)"
        )
        c.execute(
            "INSERT INTO programs (guid, title, section, genres) "
            "VALUES ('p_f1', 'Live Game', 'sports', '[\"Football\"]')"
        )
        c.execute(
            "INSERT INTO airings (id, program_guid, channel_vcn, resolution, premiere, begins_at, ends_at) "
            "VALUES ('a_f1', 'p_f1', '4.1', '1080', 1, ?, ?)",
            (now - 300, now + 3600),
        )
    r = client.get("/api/tv/guide/facets")
    assert r.status_code == 200
    groups = r.json()
    assert isinstance(groups, list)
    titles = {g["title"] for g in groups}
    assert "Kind" in titles
    kind_ids = {row["id"] for g in groups if g["title"] == "Kind" for row in g["rows"]}
    assert "hd" in kind_ids and "sport" in kind_ids
