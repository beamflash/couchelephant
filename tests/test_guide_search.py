"""Tests for split guide search (/api/tv/guide/search) and FTS5 legacy /api/tv/search."""
import time

from app import db
from app.guides import index as guide_index


def _seed_search_data():
    now = int(time.time())
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, enabled) VALUES ('xmltv', 'XMLTV', 1)"
        ).lastrowid
        c.execute(
            "INSERT INTO playlists (id, name, location, enabled) VALUES "
            "(1, 'Main IPTV', 'http://x/1.m3u', 1),"
            "(2, 'Backup IPTV', 'http://x/2.m3u', 1)"
        )
        channels = [
            # (vcn, call_sign, title, network, made_by, hidden, guide_channel_id, guide_link_by)
            ("4.1", "KDAF", "4.1 KDAF (FOX)", "FOX", "tuner", 0, None, None),
            ("14.1", "KQXX", "14.1 KQXX (CBS)", "CBS", "tuner", 0, None, None),
            ("10", "FX", "FX East", "FX", "m3u", 0, 1, None),
            ("101", "FXM", "FX Movies", "FXM", "m3u", 0, 1, None),
            ("200", "AETV", "A&E HD", "A&E", "m3u", 0, 1, None),
            ("300", "CPPTV", "C++ Channel", "CPP", "m3u", 0, 1, None),
            ("1001", "HBOE", "US|HBO-East", "HBO", "m3u", 0, 1, None),
            ("1002", "HBOW", "US|HBO-West", "HBO", "m3u", 0, 1, None),
            ("2001", "SUBFX", "US|FX2-Sub", "FX2", "m3u", 0, 1, None),
            ("2002", "MOVED", "Moved Plex Ch", "MOV", "m3u", 0, 5, "user"),
            ("999", "HIDCH", "Hidden HBO", "HBO", "m3u", 1, 1, None),
        ]
        for vcn, call, title, net, made_by, hidden, gcid, link_by in channels:
            c.execute(
                "INSERT INTO channels (vcn, call_sign, title, network, made_by, hidden, "
                "guide_channel_id, guide_link_by) VALUES (?,?,?,?,?,?,?,?)",
                (vcn, call, title, net, made_by, hidden, gcid, link_by),
            )
        c.executemany(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, group_title, url, vcn, enabled) "
            "VALUES (?,?,?,?,?,?,1)",
            [
                (1, "k10", "FX East", "Entertainment", "http://s/10", "10"),
                (1, "k101", "FX Movies", "Movies", "http://s/101", "101"),
                (1, "k200", "A&E HD", "Entertainment", "http://s/200", "200"),
                (1, "k300", "C++ Channel", "Tech", "http://s/300", "300"),
                (1, "k1001", "US|HBO-East", "Premium", "http://s/1001", "1001"),
                (2, "k1002", "US|HBO-West", "Premium", "http://s/1002", "1002"),
                (2, "k2001", "US|FX2-Sub", "Entertainment", "http://s/2001", "2001"),
                (2, "k2002", "Moved Plex Ch", "Other", "http://s/2002", "2002"),
                (1, "k999", "Hidden HBO", "Premium", "http://s/999", "999"),
            ],
        )
        c.execute("INSERT INTO favorite_channels (vcn, added_at) VALUES ('1001', 1)")
        guide_index.sync_channel_metadata(c)

        news_mask = guide_index.normalize_genre_mask(["News"])
        sports_mask = guide_index.normalize_genre_mask(["Sports"], section="sports")
        drama_mask = guide_index.normalize_genre_mask(["Drama"])

        programs = [
            ("p_jeop", "Jeopardy!", "", "Quiz show", "shows", 0, sid),
            ("p_eve1", "Evening News One", "", "Evening recap", "shows", news_mask, sid),
            ("p_eve2", "Evening Sports Live", "NFL", "Evening kickoff", "sports", sports_mask, sid),
            ("p_muller", "M\u00dcLLER Documentary", "", "Story of Muller", "shows", drama_mask, sid),
            ("p_ae", "A&E Biography", "", "Special on A&E", "shows", drama_mask, sid),
            ("p_onnow", "Now Playing Feature", "", "Current movie", "movies", 0, sid),
            ("plex://episode/moved1", "Jeopardy! Old Plex", "", "Moved Plex row", "shows", 0, None),
        ]
        c.executemany(
            "INSERT INTO programs (guid, title, grandparent_title, summary, section, genre_mask, source_id) "
            "VALUES (?,?,?,?,?,?,?)",
            programs,
        )
        airings = [
            ("a_onnow", "p_onnow", "1001", "HBOE", "US|HBO-East", now - 600, now + 3000, 0),
            ("a_jeop1", "p_jeop", "4.1", "KDAF", "4.1 KDAF (FOX)", now + 3600, now + 5400, 0),
            ("a_jeop2", "p_jeop", "1001", "HBOE", "US|HBO-East", now + 7200, now + 9000, 0),
            ("a_eve1", "p_eve1", "1001", "HBOE", "US|HBO-East", now + 10800, now + 12600, 0),
            ("a_eve2", "p_eve2", "1002", "HBOW", "US|HBO-West", now + 3600, now + 7200, 1),
            ("a_mul", "p_muller", "10", "FX", "FX East", now + 3600, now + 5400, 0),
            ("a_ae", "p_ae", "200", "AETV", "A&E HD", now + 3600, now + 5400, 0),
            ("a_moved", "plex://episode/moved1", "2002", "MOVED", "Moved Plex Ch", now + 3600, now + 5400, 0),
        ]
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, channel_call_sign, "
            "channel_title, begins_at, ends_at, premiere) VALUES (?,?,?,?,?,?,?,?)",
            airings,
        )
        c.execute(
            "INSERT INTO recordings (uid, kind, state, title, show_title, section, channel_vcn, begins_at, ends_at) "
            "VALUES ('rec1', 'recording', 'finished', 'Evening News Archive', 'Evening Show', 'shows', '14.1', ?, ?)",
            (now - 90000, now - 88200),
        )
        c.execute(
            "INSERT INTO recordings (uid, kind, state, title, show_title, section, channel_vcn, begins_at, ends_at) "
            "VALUES ('rec2', 'recording', 'finished', 'Jeopardy! Classic', 'Jeopardy!', 'shows', '4.1', ?, ?)",
            (now - 180000, now - 178200),
        )
        guide_index.rebuild_channel_genres(c, now=now)
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)
    guide_index.bump_meta_version()
    return now


def test_sanitize_fts_query_handles_hostile_inputs():
    from app.guides.search import sanitize_fts_query

    assert sanitize_fts_query("A&E", prefix=True) == '"A"* AND "E"*'
    assert sanitize_fts_query("A&E", prefix=False) == '"A" AND "E"'
    assert sanitize_fts_query("C++", prefix=True) == '"C"*'
    assert sanitize_fts_query("NOT", prefix=True) == '"NOT"*'
    assert sanitize_fts_query("OR", prefix=False) == '"OR"'
    assert sanitize_fts_query('"unclosed', prefix=True) == '"unclosed"*'
    assert sanitize_fts_query("*", prefix=True) == ""
    assert sanitize_fts_query("   ---   ", prefix=False) == ""
    assert sanitize_fts_query("M\u00fcller Show", prefix=True) == '"M\u00fcller"* AND "Show"*'


def test_split_search_defaults_to_channels_when_channel_matches_else_programs(client):
    _seed_search_data()

    r_hbo = client.get("/api/tv/guide/search", params={"q": "hbo"})
    assert r_hbo.status_code == 200
    d_hbo = r_hbo.json()
    assert d_hbo["ok"] is True
    assert d_hbo["q"] == "hbo"
    assert d_hbo["scope"] == "filtered"
    assert d_hbo["default_tab"] == "channels"
    assert d_hbo["channels_count"] == 2  # 1001 and 1002; hidden 999 excluded
    assert d_hbo["channels_has_more"] is False
    nums = [row["channel"]["number"] for row in d_hbo["channels"]]
    assert nums == ["1001", "1002"]

    ch_row = d_hbo["channels"][0]
    assert set(ch_row.keys()) == {"channel", "watchable", "favorite", "no_guide", "on_now"}
    assert ch_row["favorite"] is True
    assert ch_row["watchable"] is True
    assert ch_row["no_guide"] is False
    assert ch_row["channel"]["source_id"] == "m3u:1"
    assert ch_row["channel"]["source_name"] == "Main IPTV"
    assert ch_row["channel"]["group_title"] == "Premium"
    assert ch_row["on_now"] is not None
    assert ch_row["on_now"]["title"] == "Now Playing Feature"

    # "jeopardy" matches airings & recordings only -> default_tab == "programs", moved plex excluded
    r_jeop = client.get("/api/tv/guide/search", params={"q": "jeopardy"})
    assert r_jeop.status_code == 200
    d_jeop = r_jeop.json()
    assert d_jeop["default_tab"] == "programs"
    assert d_jeop["channels_count"] == 0
    assert d_jeop["programs_count"] == 2
    assert d_jeop["recordings_count"] == 1
    assert d_jeop["programs_total"] == 3
    assert [a["id"] for a in d_jeop["airings"]] == ["a_jeop1", "a_jeop2"]
    assert d_jeop["airings"][0]["channel"]["source_id"] == "antenna"
    assert [r["title"] for r in d_jeop["recordings"]] == ["Jeopardy!"]


def test_split_search_sanitizes_hostile_fts_queries_and_short_queries(client):
    _seed_search_data()

    for hostile in ("A&E", "C++", "NOT", "OR", '"unclosed', "*", "---", "   "):
        resp = client.get("/api/tv/guide/search", params={"q": hostile})
        assert resp.status_code == 200, f"failed on {hostile}: {resp.text}"
        assert resp.json()["ok"] is True

    # "A&E" finds A&E channel and A&E Biography program
    d_ae = client.get("/api/tv/guide/search", params={"q": "A&E"}).json()
    assert [c["channel"]["number"] for c in d_ae["channels"]] == ["200"]
    assert [a["id"] for a in d_ae["airings"]] == ["a_ae"]

    # "C++" finds C++ Channel
    d_cpp = client.get("/api/tv/guide/search", params={"q": "C++"}).json()
    assert [c["channel"]["number"] for c in d_cpp["channels"]] == ["300"]

    # Short 2-char alpha query "FX" uses indexed call_sign prefix + ranks exact before prefix
    d_fx = client.get("/api/tv/guide/search", params={"q": "FX"}).json()
    assert d_fx["default_tab"] == "channels"
    assert [c["channel"]["number"] for c in d_fx["channels"]] == ["10", "101"]

    # Short 1-char numeric query "4" matches vcn_major=4 ("4.1")
    d_4 = client.get("/api/tv/guide/search", params={"q": "4"}).json()
    assert d_4["default_tab"] == "channels"
    assert [c["channel"]["number"] for c in d_4["channels"]] == ["4.1"]

    # Diacritic folding in programs_fts ("muller" -> "MÜLLER Documentary")
    d_mul = client.get("/api/tv/guide/search", params={"q": "muller"}).json()
    assert [a["id"] for a in d_mul["airings"]] == ["a_mul"]

    # Ranking: exact vcn ("10") before vcn prefix ("101", "1001", "1002")
    d_10 = client.get("/api/tv/guide/search", params={"q": "10"}).json()
    assert d_10["channels"][0]["channel"]["number"] == "10"


def test_split_search_scope_filtered_keeps_recordings_unscoped_and_totals_match(client):
    _seed_search_data()

    # Filtered to m3u:1 -> channels only 1001 (not 1002), airings only a_eve1 (not a_eve2),
    # recordings still returns rec1 (on 14.1!) unscoped.
    d_filt = client.get(
        "/api/tv/guide/search",
        params={"q": "evening", "source": "m3u:1", "scope": "filtered"},
    ).json()
    assert d_filt["scope"] == "filtered"
    assert d_filt["channels_count"] == 0
    assert [a["id"] for a in d_filt["airings"]] == ["a_eve1"]
    assert d_filt["programs_count"] == 1
    assert d_filt["recordings_count"] == 1
    assert d_filt["programs_total"] == d_filt["programs_count"] + d_filt["recordings_count"]
    assert [r["title"] for r in d_filt["recordings"]] == ["Evening Show"]

    # Filtered by favorites=1 -> only 1001 matches
    d_fav = client.get(
        "/api/tv/guide/search",
        params={"q": "hbo", "favorites": 1, "scope": "filtered"},
    ).json()
    assert [c["channel"]["number"] for c in d_fav["channels"]] == ["1001"]

    # Filtered by curated genre Sports -> only 1002 has Sports airing
    d_spt = client.get(
        "/api/tv/guide/search",
        params={"q": "evening", "category": "Sports", "category_kind": "genre", "scope": "filtered"},
    ).json()
    assert [a["id"] for a in d_spt["airings"]] == ["a_eve2"]

    # scope=all widens search to all playlists and channels
    d_all = client.get(
        "/api/tv/guide/search",
        params={"q": "evening", "source": "m3u:1", "favorites": 1, "scope": "all"},
    ).json()
    assert d_all["scope"] == "all"
    assert [a["id"] for a in d_all["airings"]] == ["a_eve2", "a_eve1"]
    assert d_all["programs_total"] == 3


def test_split_search_pagination_and_1000_cap(client):
    now = int(time.time()) // 3600 * 3600
    with db.tx() as c:
        c.execute("INSERT INTO playlists (id, name, location, enabled) VALUES (1, 'Big', 'http://x', 1)")
        ch_rows = [
            (str(1000 + i), f"HBO{i}", f"HBO Channel {i}", "HBO", "m3u", "m3u", 1, "Prem", 1, 1, 1000 + i, 0)
            for i in range(1005)
        ]
        c.executemany(
            "INSERT INTO channels (vcn, call_sign, title, network, made_by, source_kind, "
            "playlist_id, group_title, active, shown, vcn_major, vcn_minor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ch_rows,
        )
        c.execute("INSERT INTO programs (guid, title, section) VALUES ('p1', 'Marathon Movie', 'movies')")
        air_rows = [
            (f"am{i}", "p1", str(1000 + i), now + 600 + i, now + 4200 + i)
            for i in range(1005)
        ]
        c.executemany(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at) VALUES (?,?,?,?,?)",
            air_rows,
        )
        guide_index.rebuild_channels_fts(c)
        guide_index.rebuild_programs_fts(c)

    d_ch = client.get(
        "/api/tv/guide/search",
        params={"q": "hbo", "ch_limit": 10, "ch_offset": 5},
    ).json()
    assert d_ch["channels_count"] == 1000
    assert d_ch["channels_has_more"] is True
    assert len(d_ch["channels"]) == 10

    d_pr = client.get(
        "/api/tv/guide/search",
        params={"q": "marathon", "prog_limit": 15, "prog_offset": 10},
    ).json()
    assert d_pr["programs_count"] == 1000
    assert d_pr["programs_has_more"] is True
    assert len(d_pr["airings"]) == 15
    assert d_pr["airings"][0]["id"] == "am10"


def test_legacy_tv_search_keeps_response_shape_via_fts5(client):
    _seed_search_data()

    d_hbo = client.get("/api/tv/search", params={"q": "hbo"}).json()
    assert set(d_hbo.keys()) == {"ok", "q", "airings", "recordings"}
    assert d_hbo["ok"] is True
    assert [a["id"] for a in d_hbo["airings"]] == ["a_onnow", "a_eve2", "a_jeop2", "a_eve1"]

    d_vcn = client.get("/api/tv/search", params={"q": "4.1"}).json()
    assert [a["id"] for a in d_vcn["airings"]] == ["a_jeop1"]

    d_short = client.get("/api/tv/search", params={"q": "e", "tab": "sports"}).json()
    assert [a["id"] for a in d_short["airings"]] == ["a_eve2"]
