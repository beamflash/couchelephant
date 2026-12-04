"""Tests for bulk sync, playlist, favorites, and settings index maintenance."""
import json
import time

from app import db, guides, playlist, purge, sync, tunerbox
from app.guides import index as guide_index
from app.guides import sd, xmltv
from app.guides.index import meta_version
from tests import fake_xmltv as fx


def _write_m3u(path, count: int, groups: list[tuple[str, int]] | None = None):
    lines = ["#EXTM3U"]
    idx = 0
    if groups:
        for grp, n in groups:
            for j in range(n):
                idx += 1
                lines.append(
                    f'#EXTINF:-1 tvg-id="id.{idx}" group-title="{grp}",'
                    f'{grp.replace(" ", "")}Ch{j + 1}'
                )
                lines.append(f"http://stream.example/{idx}")
    else:
        for _j in range(count):
            idx += 1
            lines.append(f'#EXTINF:-1 tvg-id="id.{idx}" group-title="General",Chan{idx}')
            lines.append(f"http://stream.example/{idx}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_playlist_refresh_and_group_toggle_update_materialized_columns_and_fts(
    client, tmp_path, no_plex
):
    m3u = _write_m3u(
        tmp_path / "big.m3u",
        0,
        groups=[("US | Sports", 100), ("US | News", 420)],
    )
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO playlists (name, location, enabled) VALUES ('BigList', ?, 1)",
            (str(m3u),),
        ).lastrowid

    v0 = meta_version()
    res = playlist.refresh(pid)
    assert res["ok"] and res["big"] is True and res["entries"] == 520
    assert db.one("SELECT COUNT(*) FROM channels WHERE shown = 1 AND source_kind = 'm3u'")[0] == 0

    v1 = meta_version()
    assert v1 > v0
    r = client.post(
        f"/api/playlists/{pid}/groups",
        data={"group": "US | Sports", "enabled": "1"},
    )
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v1

    shown_rows = db.query(
        "SELECT vcn, source_kind, playlist_id, group_title, active, shown, vcn_major, vcn_minor "
        "FROM channels WHERE shown = 1 AND source_kind = 'm3u'"
    )
    assert len(shown_rows) == 100
    assert all(row["playlist_id"] == pid for row in shown_rows)
    assert all(row["group_title"] == "US | Sports" for row in shown_rows)
    assert all(row["active"] == 1 and row["vcn_major"] < 999999999 for row in shown_rows)

    fts_hits = db.query(
        "SELECT c.vcn FROM channels_fts f JOIN channels c ON c.rowid = f.rowid "
        "WHERE channels_fts MATCH '\"SportsCh\"'"
    )
    assert len(fts_hits) == 100

    # Turn the 100-channel group off (>50 channels removed -> set-based _in_use cleanup).
    v2 = meta_version()
    r = client.post(
        f"/api/playlists/{pid}/groups",
        data={"group": "US | Sports", "enabled": "0"},
    )
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v2
    assert db.one("SELECT COUNT(*) FROM channels WHERE source_kind = 'm3u'")[0] == 0
    assert (
        db.one(
            "SELECT COUNT(*) FROM channels_fts WHERE channels_fts MATCH '\"SportsCh\"'"
        )[0]
        == 0
    )


def test_playlist_rename_and_disable_update_meta_version_and_shown(client, tmp_path, no_plex):
    m3u = _write_m3u(tmp_path / "small.m3u", 3)
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO playlists (name, location, enabled) VALUES ('Starter', ?, 1)",
            (str(m3u),),
        ).lastrowid
    res = playlist.refresh(pid)
    assert res["ok"]
    assert db.one("SELECT COUNT(*) FROM channels WHERE shown = 1 AND playlist_id = ?", (pid,))[0] == 3

    v0 = meta_version()
    r = client.post(f"/api/playlists/{pid}", data={"name": "Renamed IPTV"})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v0

    v1 = meta_version()
    r = client.post(f"/api/playlists/{pid}", data={"enabled": "0"})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v1
    rows = db.query("SELECT active, shown FROM channels WHERE made_by = 'm3u'")
    assert len(rows) == 3
    assert all(row["active"] == 0 and row["shown"] == 0 for row in rows)

    v2 = meta_version()
    r = client.post(f"/api/playlists/{pid}", data={"enabled": "1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v2
    rows = db.query("SELECT active, shown FROM channels WHERE made_by = 'm3u'")
    assert all(row["active"] == 1 and row["shown"] == 1 for row in rows)


def test_bulk_purge_playlist_uses_set_based_in_use_check(
    client, tmp_path, monkeypatch, no_plex
):
    m3u = _write_m3u(tmp_path / "purge200.m3u", 200)
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO playlists (name, location, enabled) VALUES ('PurgeMe', ?, 1)",
            (str(m3u),),
        ).lastrowid
    assert playlist.refresh(pid)["ok"]
    vcns = [r["vcn"] for r in db.query("SELECT vcn FROM channels WHERE playlist_id = ? ORDER BY vcn_major", (pid,))]
    assert len(vcns) == 200
    keep_rec_vcn, keep_pass_vcn = vcns[0], vcns[1]

    with db.tx() as c:
        c.execute(
            "INSERT INTO recordings (uid, kind, state, channel_vcn, title, begins_at, ends_at, starts_at, stops_at) "
            "VALUES ('rec-1', 'recording', 'finished', ?, 'Kept Show', 100, 200, 100, 200)",
            (keep_rec_vcn,),
        )
        c.execute(
            "INSERT INTO passes (kind, series_title, channels, uid) "
            "VALUES ('series', 'My Pass', ?, 'pass-uid-1')",
            (json.dumps([keep_pass_vcn]),),
        )

    # Ensure per-row _in_use is NOT called in a loop for 200 channels.
    def fail_per_row(*_a, **_kw):
        raise AssertionError("_in_use should not be called per row when purging >50 channels")

    monkeypatch.setattr(playlist, "_in_use", fail_per_row)

    v0 = meta_version()
    r = client.request("DELETE", f"/api/playlists/{pid}", data={"confirm": "1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v0

    remaining = db.query("SELECT vcn, active, shown FROM channels WHERE made_by = 'm3u'")
    assert {row["vcn"] for row in remaining} == {keep_rec_vcn, keep_pass_vcn}
    assert all(row["active"] == 0 and row["shown"] == 0 for row in remaining)
    assert db.one("SELECT COUNT(*) FROM channels_fts")[0] == 2


def test_favorites_and_channel_hide_sync_channels_table(client, no_plex):
    with db.tx() as c:
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, made_by, hidden) "
            "VALUES ('4.1', 'WDAF', 'Fox 4', 'tuner', 0)"
        )

    v0 = meta_version()
    r = client.post("/api/tv/favorites/add", data={"vcn": "4.1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert db.one("SELECT is_favorite FROM channels WHERE vcn = '4.1'")["is_favorite"] == 1
    assert meta_version() > v0

    v1 = meta_version()
    r = client.post("/api/tv/favorites/remove", data={"vcn": "4.1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert db.one("SELECT is_favorite FROM channels WHERE vcn = '4.1'")["is_favorite"] == 0
    assert meta_version() > v1

    v2 = meta_version()
    r = client.post("/api/channels/4.1", data={"hidden": "1", "favorite": "1"})
    assert r.status_code == 200 and r.json()["ok"]
    ch = db.one("SELECT hidden, shown, is_favorite FROM channels WHERE vcn = '4.1'")
    assert (ch["hidden"], ch["shown"], ch["is_favorite"]) == (1, 0, 1)
    assert meta_version() > v2

    v3 = meta_version()
    r = client.post("/api/channels/4.1", data={"hidden": "0", "favorite": "0"})
    assert r.status_code == 200 and r.json()["ok"]
    ch = db.one("SELECT hidden, shown, is_favorite FROM channels WHERE vcn = '4.1'")
    assert (ch["hidden"], ch["shown"], ch["is_favorite"]) == (0, 1, 0)
    assert meta_version() > v3


def test_guide_sync_writes_genre_mask_and_rebuilds_channel_genres_and_programs_fts(
    tmp_path, no_plex
):
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, tvg_id, made_by, shown, vcn_major, vcn_minor) "
            "VALUES ('5.1', 'KCTV', 'CBS 5', 'kctv.us', 'tuner', 1, 5, 1)"
        )
    xml_body = (
        fx.channel("kctv.us", "KCTV 5")
        + '<programme start="{s1}" stop="{e1}" channel="kctv.us">'
        "<title>Championship Match</title><category>Sports</category></programme>\n"
        '<programme start="{s2}" stop="{e2}" channel="kctv.us">'
        "<title>Galaxy Laughs</title><category>Science Fiction</category>"
        "<category>Comedy</category></programme>\n"
    ).format(
        s1=time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(now + 1800)),
        e1=time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(now + 5400)),
        s2=time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(now + 5400)),
        e2=time.strftime("%Y%m%d%H%M%S +0000", time.gmtime(now + 9000)),
    )
    xml_path = fx.write(tmp_path / "guide.xml", xml_body)
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, settings) VALUES ('xmltv', 'XML', ?)",
            (json.dumps({"location": str(xml_path)}),),
        ).lastrowid

    ok, detail = xmltv.XmltvSource().run(db.one("SELECT * FROM guide_sources WHERE id = ?", (sid,)))
    assert ok, detail

    progs = {r["title"]: r["genre_mask"] for r in db.query("SELECT title, genre_mask FROM programs")}
    assert progs["Championship Match"] == 1
    assert progs["Galaxy Laughs"] == (256 | 16)

    air_masks = {r["genre_mask"] for r in db.query("SELECT genre_mask FROM airings")}
    assert air_masks == {1, (256 | 16)}

    cg_bits = {r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '5.1'")}
    assert cg_bits == {1, 16, 256}

    assert (
        db.one("SELECT COUNT(*) FROM programs_fts WHERE programs_fts MATCH 'Galaxy'")[0]
        == 1
    )

    # Plex sync_guide also populates genre_mask, channel_genres, programs_fts, and channels_fts.
    class FakePlex:
        def section_all(self, provider, section, type=4):
            if section == "sports":
                return [
                    {
                        "guid": "plex://ep/s1",
                        "ratingKey": "rk1",
                        "title": "Chiefs vs Raiders",
                        "grandparentTitle": "NFL Football",
                        "type": "episode",
                        "Genre": [{"tag": "NFL Football"}],
                        "Media": [
                            {
                                "channelVcn": "9.1",
                                "channelCallSign": "KMBC",
                                "channelTitle": "ABC 9 (ABC)",
                                "channelIdentifier": "id9",
                                "beginsAt": now + 1800,
                                "endsAt": now + 5400,
                            }
                        ],
                    }
                ]
            if section == "movies":
                return [
                    {
                        "guid": "plex://mv/m1",
                        "ratingKey": "rk2",
                        "title": "Star Voyager",
                        "type": "movie",
                        "Genre": [{"tag": "Drama"}],
                        "Media": [
                            {
                                "channelVcn": "9.1",
                                "channelCallSign": "KMBC",
                                "channelTitle": "ABC 9 (ABC)",
                                "channelIdentifier": "id9",
                                "beginsAt": now + 5400,
                                "endsAt": now + 9000,
                            }
                        ],
                    }
                ]
            return []

    counts = sync.sync_guide(FakePlex(), "tv", None, "sports", "movies")
    assert counts == {"programs": 2, "airings": 2}
    assert db.one("SELECT genre_mask FROM programs WHERE guid = 'plex://ep/s1'")["genre_mask"] == 1
    assert (
        db.one("SELECT genre_mask FROM programs WHERE guid = 'plex://mv/m1'")["genre_mask"]
        == (4 | 32)
    )
    cg_9 = {r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '9.1'")}
    assert cg_9 == {1, 4, 32}
    assert db.one("SELECT COUNT(*) FROM programs_fts WHERE programs_fts MATCH 'Voyager'")[0] == 1
    assert db.one("SELECT COUNT(*) FROM channels_fts WHERE channels_fts MATCH '\"KMBC\"'")[0] == 1
    ch9 = db.one("SELECT shown, vcn_major, vcn_minor FROM channels WHERE vcn = '9.1'")
    assert (ch9["shown"], ch9["vcn_major"], ch9["vcn_minor"]) == (1, 9, 1)

    # Purging the XMLTV source cleans its channel_genres and programs_fts entries.
    purge.purge(db.one("SELECT * FROM guide_sources WHERE id = ?", (sid,)))
    assert db.one("SELECT COUNT(*) FROM programs_fts WHERE programs_fts MATCH 'Galaxy'")[0] == 0
    assert db.one("SELECT COUNT(*) FROM channel_genres WHERE channel_vcn = '5.1'")[0] == 0


def test_sd_program_and_airings_write_genre_mask_and_rebuild_indexes(monkeypatch, no_plex):
    monkeypatch.setitem(guides.KINDS, "sd", sd.SdSource)
    now = int(time.time())
    day = time.strftime("%Y-%m-%d", time.gmtime(now + 3600))
    air_dt = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 3600))
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, settings) VALUES ('sd', 'SD', '{}')"
        ).lastrowid
        gid = c.execute(
            "INSERT INTO guide_channels (source_id, ext_id, name, callsign) "
            "VALUES (?, 'ST1', 'SciFi TV', 'SCFI')",
            (sid,),
        ).lastrowid
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, made_by, shown, vcn_major, vcn_minor, "
            "guide_channel_id, guide_link_by) VALUES ('12.1', 'SCFI', 'SciFi TV', 'tuner', 1, 12, 1, ?, 'user')",
            (gid,),
        )

    class FakeSdClient:
        def schedule_md5(self, stations, days):
            return {"ST1": {day: {"md5": "m1"}}}

        def schedules(self, stations, dates=None):
            return [
                {
                    "stationID": "ST1",
                    "metadata": {"startDate": day},
                    "programs": [
                        {
                            "programID": "EP999900010001",
                            "md5": "pm1",
                            "airDateTime": air_dt,
                            "duration": 3600,
                            "new": True,
                        }
                    ],
                }
            ]

        def programs(self, ids):
            return [
                {
                    "programID": "EP999900010001",
                    "titles": [{"title120": "Nebula Quest"}],
                    "episodeTitle150": "Pilot",
                    "descriptions": {"description100": [{"description": "Deep space voyage"}]},
                    "genres": ["Science Fiction", "Drama"],
                    "showType": "Series",
                    "originalAirDate": day,
                }
            ]

    src = sd.SdSource()
    written = src._airings(FakeSdClient(), sid, now)
    assert written == ["EP999900010001"]
    p = db.one("SELECT genre_mask FROM programs WHERE guid = 'sd:EP999900010001'")
    a = db.one("SELECT genre_mask FROM airings WHERE channel_vcn = '12.1'")
    assert p["genre_mask"] == (256 | 32)
    assert a["genre_mask"] == (256 | 32)
    assert {
        r["genre_bit"]
        for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '12.1'")
    } == {32, 256}
    assert db.one("SELECT COUNT(*) FROM programs_fts WHERE programs_fts MATCH 'Nebula'")[0] == 1


def test_tunerbox_and_plex_sync_channels_maintain_materialized_columns_and_fts(tuner):
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    v0 = meta_version()
    n = tunerbox.sync_channels()
    assert n > 0
    assert meta_version() > v0
    ch = db.one("SELECT shown, vcn_major, vcn_minor FROM channels WHERE vcn = '5.1'")
    assert ch["shown"] == 1 and ch["vcn_major"] == 5 and ch["vcn_minor"] == 1
    assert db.one("SELECT COUNT(*) FROM channels_fts WHERE channels_fts MATCH '\"KCTV\"'")[0] == 1

    class FakeDvrPlex:
        def dvrs(self):
            return [
                {
                    "Device": [
                        {
                            "ChannelMapping": [
                                {"deviceIdentifier": "19.2", "channelKey": "k19"}
                            ]
                        }
                    ]
                }
            ]

    v1 = meta_version()
    n2 = sync.sync_channels(FakeDvrPlex())
    assert n2 == 1
    assert meta_version() > v1
    ch19 = db.one("SELECT shown, vcn_major, vcn_minor FROM channels WHERE vcn = '19.2'")
    assert (ch19["shown"], ch19["vcn_major"], ch19["vcn_minor"]) == (1, 19, 2)
    assert db.one("SELECT COUNT(*) FROM channels_fts WHERE channels_fts MATCH '\"19.2\"'")[0] == 1


def test_guide_source_edit_toggle_updates_channel_genres_and_meta_version(client, no_plex):
    now = int(time.time())
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, enabled, settings) "
            "VALUES ('xmltv', 'XML', 1, '{}')"
        ).lastrowid
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, made_by, shown, vcn_major, vcn_minor) "
            "VALUES ('4.1', 'WDAF', 'Fox 4', 'tuner', 1, 4, 1)"
        )
        c.execute(
            "INSERT INTO programs (guid, title, genre_mask, source_id) "
            "VALUES ('p1', 'Sunday Kickoff', 1, ?)",
            (sid,),
        )
        c.execute(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) "
            "VALUES ('a1', 'p1', '4.1', ?, ?, 1)",
            (now + 600, now + 4200),
        )
        guide_index.rebuild_channel_genres(c, now=now)

    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'")
    ] == [1]

    v0 = meta_version()
    r = client.post(f"/api/guide-sources/{sid}", data={"enabled": "0"})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v0
    assert db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'") == []

    v1 = meta_version()
    r = client.post(f"/api/guide-sources/{sid}", data={"enabled": "1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v1
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'")
    ] == [1]


def test_channel_edit_unhide_and_link_update_channel_genres_without_full_rebuilds(
    client, monkeypatch
):
    now = int(time.time())
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, enabled, settings) "
            "VALUES ('xmltv', 'XML', 1, '{}')"
        ).lastrowid
        gid = c.execute(
            "INSERT INTO guide_channels (source_id, ext_id, name, callsign) "
            "VALUES (?, 'fox4', 'Fox 4', 'WDAF')",
            (sid,),
        ).lastrowid
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, made_by, shown, vcn_major, vcn_minor) VALUES "
            "('4.1', 'WDAF', 'Fox 4', 'tuner', 1, 4, 1),"
            "('5.1', 'KCTV', 'CBS 5', 'tuner', 1, 5, 1)"
        )
        c.execute(
            "INSERT INTO programs (guid, title, genre_mask, source_id) VALUES "
            "('plex://ep/1', 'Plex Game', 1, NULL),"
            "('xmltv:news', 'Local News', 2, ?),"
            "('xmltv:comedy', 'Late Laughs', 16, ?)",
            (sid, sid),
        )
        c.execute(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) VALUES "
            "('a_plex', 'plex://ep/1', '4.1', ?, ?, 1),"
            "('a_xml', 'xmltv:news', '4.1', ?, ?, 2),"
            "('a_5', 'xmltv:comedy', '5.1', ?, ?, 16)",
            (
                now + 600, now + 4200,
                now + 600, now + 4200,
                now + 600, now + 4200,
            ),
        )
        guide_index.rebuild_channel_genres(c, now=now)

    assert {
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'")
    } == {1, 2}

    def fail_fts(*_a, **_kw):
        raise AssertionError("rebuild_channels_fts should not be called by channel_edit")

    def fail_full_genres(*_a, **_kw):
        raise AssertionError("rebuild_channel_genres should not be called by channel_edit")

    monkeypatch.setattr(guide_index, "rebuild_channels_fts", fail_fts)
    monkeypatch.setattr(guide_index, "rebuild_channel_genres", fail_full_genres)

    r = client.post("/api/channels/4.1", data={"hidden": "1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'") == []
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '5.1'")
    ] == [16]

    v0 = meta_version()
    r = client.post("/api/channels/4.1", data={"hidden": "0", "user_number": "40"})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v0
    assert {
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'")
    } == {1, 2}

    v1 = meta_version()
    r = client.post("/api/channels/4.1", data={"guide_channel_id": str(gid)})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v1
    assert {
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'")
    } == {2}

    v2 = meta_version()
    r = client.post("/api/channels/4.1", data={"guide_channel_id": ""})
    assert r.status_code == 200 and r.json()["ok"]
    assert meta_version() > v2
    assert {
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '4.1'")
    } == {1, 2}
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = '5.1'")
    ] == [16]


def test_reenabling_playlist_and_group_restores_channel_genres_for_existing_airings(
    client, tmp_path, no_plex
):
    now = int(time.time())
    m3u = _write_m3u(
        tmp_path / "genres.m3u",
        0,
        groups=[("Sports", 1), ("News", 1)],
    )
    with db.tx() as c:
        pid = c.execute(
            "INSERT INTO playlists (name, location, enabled) VALUES ('IPTV', ?, 1)",
            (str(m3u),),
        ).lastrowid
    assert playlist.refresh(pid)["ok"]

    rows = {
        r["group_title"]: r["vcn"]
        for r in db.query("SELECT group_title, vcn FROM channels WHERE playlist_id = ?", (pid,))
    }
    v_sports = rows["Sports"]
    v_news = rows["News"]

    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, enabled, settings) "
            "VALUES ('xmltv', 'XML', 1, '{}')"
        ).lastrowid
        c.execute(
            "INSERT INTO programs (guid, title, genre_mask, source_id) VALUES "
            "('p_sp', 'Big Game', 1, ?),"
            "('p_nw', 'World Report', 2, ?)",
            (sid, sid),
        )
        c.execute(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) VALUES "
            "('a_sp', 'p_sp', ?, ?, ?, 1),"
            "('a_nw', 'p_nw', ?, ?, ?, 2)",
            (v_sports, now + 600, now + 4200, v_news, now + 600, now + 4200),
        )
        guide_index.rebuild_channel_genres(c, now=now)

    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = ?", (v_sports,))
    ] == [1]
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = ?", (v_news,))
    ] == [2]

    # Disable whole playlist -> channel_genres cleared; re-enable -> restored immediately.
    r = client.post(f"/api/playlists/{pid}", data={"enabled": "0"})
    assert r.status_code == 200 and r.json()["ok"]
    assert db.query("SELECT * FROM channel_genres") == []

    r = client.post(f"/api/playlists/{pid}", data={"enabled": "1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = ?", (v_sports,))
    ] == [1]
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = ?", (v_news,))
    ] == [2]

    # Disable Sports group -> cleared for v_sports only; re-enable -> restored immediately.
    r = client.post(f"/api/playlists/{pid}/groups", data={"group": "Sports", "enabled": "0"})
    assert r.status_code == 200 and r.json()["ok"]
    assert db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = ?", (v_sports,)) == []
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = ?", (v_news,))
    ] == [2]

    r = client.post(f"/api/playlists/{pid}/groups", data={"group": "Sports", "enabled": "1"})
    assert r.status_code == 200 and r.json()["ok"]
    assert [
        r["genre_bit"] for r in db.query("SELECT genre_bit FROM channel_genres WHERE channel_vcn = ?", (v_sports,))
    ] == [1]


def test_sync_channels_prunes_hidden_and_moves_freed_playlist_channel_genres(no_plex):
    now = int(time.time())
    with db.tx() as c:
        sid = c.execute(
            "INSERT INTO guide_sources (kind, name, enabled, settings) "
            "VALUES ('xmltv', 'XML', 1, '{}')"
        ).lastrowid
        pid = c.execute(
            "INSERT INTO playlists (name, location, enabled) VALUES ('IPTV', 'http://x', 1)"
        ).lastrowid
        c.execute(
            "INSERT INTO channels (vcn, call_sign, title, made_by, hidden, shown, vcn_major, vcn_minor) VALUES "
            "('7.1', 'TUNE', 'Old Tuner', 'tuner', 0, 1, 7, 1),"
            "('10.1', 'M3U', 'Playlist Ch', 'm3u', 0, 1, 10, 1)"
        )
        c.execute(
            "INSERT INTO playlist_channels (playlist_id, ext_key, name, url, vcn, enabled) "
            "VALUES (?, 'k10', 'Playlist Ch', 'http://x/10', '10.1', 1)",
            (pid,),
        )
        c.execute(
            "INSERT INTO programs (guid, title, genre_mask, source_id) VALUES "
            "('p7', 'Old News', 2, ?),"
            "('p10', 'M3U Sports', 1, ?)",
            (sid, sid),
        )
        c.execute(
            "INSERT INTO airings (id, program_guid, channel_vcn, begins_at, ends_at, genre_mask) VALUES "
            "('a7', 'p7', '7.1', ?, ?, 2),"
            "('a10', 'p10', '10.1', ?, ?, 1)",
            (now + 600, now + 4200, now + 600, now + 4200),
        )
        guide_index.rebuild_channel_genres(c, now=now)

    class FakeDvrPlex:
        def dvrs(self):
            return [
                {
                    "Device": [
                        {
                            "ChannelMapping": [
                                {"deviceIdentifier": "10.1", "channelKey": "k10"}
                            ]
                        }
                    ]
                }
            ]

    assert sync.sync_channels(FakeDvrPlex()) == 1
    assert db.one("SELECT shown FROM channels WHERE vcn = '7.1'")["shown"] == 0
    assert db.query("SELECT * FROM channel_genres WHERE channel_vcn = '7.1'") == []
    assert db.query("SELECT * FROM channel_genres WHERE channel_vcn = '10.1'") == []
    moved = db.query("SELECT genre_bit, vcn_major, vcn_minor, channel_vcn FROM channel_genres")
    assert [(r["genre_bit"], r["vcn_major"], r["vcn_minor"], r["channel_vcn"]) for r in moved] == [
        (1, 1000, 0, "1000")
    ]
