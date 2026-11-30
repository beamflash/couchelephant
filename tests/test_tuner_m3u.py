"""A playlist is a tuner with a stream limit."""
import pytest

from app import db, playlist, tuner, tunerbox

SECRET = "http://user:pw@stream.example/live/abc123.ts"


def _playlist(max_streams=2, enabled=1):
    with db.tx() as c:
        pid = c.execute("INSERT INTO playlists (name, location, max_streams, enabled) "
                        "VALUES ('Mine', 'x', ?, ?)", (max_streams, enabled)).lastrowid
        c.execute("INSERT INTO playlist_channels (playlist_id, ext_key, name, url, number, "
                  "vcn, enabled) VALUES (?, 'k1', 'Game One', ?, '2001', '2001', 1)",
                  (pid, SECRET))
    playlist._sync_box(pid)
    return pid


def _box(pid):
    return db.one("SELECT * FROM tuner_boxes WHERE address = ?", (f"playlist:{pid}",))


def test_a_playlist_channel_picks_its_playlist():
    pid = _playlist()
    got = tuner.pick("2001")
    assert [(b["address"], u) for b, u in got] == [(f"playlist:{pid}", SECRET)]
    assert _box(pid)["kind"] == "m3u" and _box(pid)["tuner_count"] == 2


def test_max_streams_limits_picks():
    pid = _playlist(max_streams=1)
    tuner.hold(1, _box(pid)["id"], "2001")
    try:
        with pytest.raises(tuner.NoTunerFree, match="Every tuner is in use."):
            tuner.pick("2001")
    finally:
        tuner.release(1)
    assert tuner.pick("2001")


def test_free_and_total_count_playlists():
    pid = _playlist(max_streams=3)
    assert tuner.free() == 3 and tuner.free("2001") == 3 and tuner.total() == 3
    tuner.hold(7, _box(pid)["id"], "2001")
    try:
        assert tuner.free() == 2
        assert [t["state"] for t in tuner.box_tuners(_box(pid))] == ["ours", "free", "free"]
        assert tunerbox.status(_box(pid)) is None
    finally:
        tuner.release(7)


def test_hdhr_discovery_ignores_m3u_rows(monkeypatch):
    pid = _playlist()
    seen = []
    monkeypatch.setattr(tunerbox, "_probe", lambda a: seen.append(a) or (None, "no"))
    monkeypatch.setattr(tunerbox, "broadcast", lambda *a, **k: [])
    tunerbox.discover()
    assert f"playlist:{pid}" not in seen
    assert _box(pid)["error"] is None


def test_a_removed_playlist_takes_its_box_and_a_disabled_one_turns_it_off():
    pid = _playlist()
    with db.tx() as c:
        c.execute("UPDATE playlists SET enabled = 0 WHERE id = ?", (pid,))
    playlist._sync_box(pid)
    assert _box(pid)["enabled"] == 0
    with db.tx() as c:
        c.execute("DELETE FROM playlists WHERE id = ?", (pid,))
    playlist._sync_box(pid)
    assert _box(pid) is None


def test_prefer_kind_orders_a_mixed_pick(two_boxes):
    a, _ = two_boxes
    pid = _playlist()
    with db.tx() as c:
        c.execute("UPDATE playlist_channels SET vcn = '5.1', number = '5.1'")
    db.set_setting("prefer_kind", "iptv")
    assert tuner.pick("5.1")[0][0]["kind"] == "m3u"
    db.set_setting("prefer_kind", "hdhr")
    assert tuner.pick("5.1")[0][0]["kind"] == "hdhr"
    assert pid


def test_the_pick_error_never_contains_the_url():
    pid = _playlist(max_streams=1)
    tuner.hold(1, _box(pid)["id"], "2001")
    try:
        with pytest.raises(tuner.NoTunerFree) as e:
            tuner.pick("2001")
    finally:
        tuner.release(1)
    assert "abc123" not in str(e.value) and "pw" not in str(e.value)
    with pytest.raises(tuner.TunerError) as e2:
        tuner.pick("9999")
    assert "abc123" not in str(e2.value)


def test_refresh_keeps_the_box_row_in_step(no_plex):
    import os
    sample = os.path.join(os.path.dirname(__file__), "data", "sample.m3u")
    with db.tx() as c:
        pid = c.execute("INSERT INTO playlists (name, location, max_streams) "
                        "VALUES ('Mine', ?, 3)", (sample,)).lastrowid
    playlist.refresh(pid)
    assert (_box(pid)["tuner_count"], _box(pid)["kind"]) == (3, "m3u")
    assert tuner.pick("7")[0][0]["address"] == f"playlist:{pid}"
