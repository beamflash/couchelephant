"""Finding the .grab file Plex is recording into."""
import json
import os
import stat
import sys
import time

from app import db, plexrec, recorder, sync
from app.plex import Plex
from app.plexrec import find, places, rows
from tests import fake_plex

DATA = os.path.join(os.path.dirname(__file__), "data", "plex_probe")


def _learn_places():
    with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
        places.learn(plex)


def _setup_channel(vcn="9.1", call_sign="KMBC", title="KMBC-TV"):
    now = int(time.time())
    with db.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO channels (vcn, call_sign, title, updated_at) "
            "VALUES (?, ?, ?, ?)", (vcn, call_sign, title, now))


def _fake_ffprobe(tmp_path, monkeypatch, by_name: dict):
    """Install an ffprobe script that returns per-filename JSON from `by_name`."""
    map_file = tmp_path / "ffprobe_map.json"
    map_file.write_text(json.dumps(by_name))
    script = tmp_path / "ffprobe"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"data = json.load(open({str(map_file)!r}))\n"
        "path = sys.argv[-1]\n"
        "entry = data[path] if path in data else data.get(os.path.basename(path), {})\n"
        "if entry is None:\n"
        "    sys.exit(1)\n"
        "print(json.dumps(entry))\n"
    )
    script.chmod(0o755)
    monkeypatch.setattr(recorder, "FFPROBE", str(script))


def _patch_stat(monkeypatch, ctimes: dict):
    """Return custom st_ctime per path while keeping real size and mode."""
    real_stat = os.stat

    def fake_stat(p, *a, **kw):
        st = real_stat(p, *a, **kw)
        key = os.path.normpath(os.fspath(p))
        if key in ctimes:
            return os.stat_result((
                st.st_mode, st.st_ino, st.st_dev, st.st_nlink,
                st.st_uid, st.st_gid, st.st_size,
                st.st_atime, st.st_mtime, ctimes[key],
            ))
        return st

    monkeypatch.setattr(os, "stat", fake_stat)


def test_one_growing_file_is_it(mode1, plex_folder_guard):
    _learn_places()
    lib = mode1.library
    now = int(time.time())
    with plex_folder_guard(os.path.join(lib, "tv")) as g:
        with g.allow():
            src = mode1.start("g1", "9.1", "Chiefs Game", seconds=300)
            mode1.grow("g1", 1)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)

        # First tick sees the initial size; no growth yet, plex_seen_at stamped once.
        plexrec.tick(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g1'")
        assert rec["plex_src_path"] is None
        assert rec["plex_seen_at"] == now

        # Second tick after the file grows matches it and keeps plex_seen_at.
        with g.allow():
            mode1.grow("g1", 2)
        plexrec.tick(now + 5)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g1'")
        assert rec["plex_src_path"] == src
        assert rec["plex_seen_at"] == now

        # Once matched, locate never re-matches even if the source moves.
        with g.allow():
            moved = os.path.join(lib, "tv", "Chiefs Game.ts")
            os.rename(src, moved)
        assert find.locate(rec, plexrec._growth, now + 10) == src
        assert db.one("SELECT plex_src_path FROM recordings WHERE id = ?", (rec["id"],))[0] == src


def test_two_at_once_are_told_apart_by_start_and_service_name(
        mode1, plex_folder_guard, tmp_path, monkeypatch):
    _learn_places()
    _setup_channel("5.1", "KCTV", "KCTV5")
    lib = mode1.library
    now = 2_000_000_000
    with plex_folder_guard(os.path.join(lib, "tv")) as g:
        with g.allow():
            p_right = mode1.start("g-right", "5.1", "Right Show", seconds=1800)
            p_other = mode1.start("g-other", "9.1", "Other Show", seconds=1800)
            # Both start with initial bytes, then both grow so both are candidates.
            with open(p_right, "wb") as f:
                f.write(b"\x47" * 188 * 100)
            with open(p_other, "wb") as f:
                f.write(b"\x47" * 188 * 100)
        # g-right has 2 min start padding: expected start = begins_at - 120.
        with db.tx() as c:
            c.execute(
                "INSERT INTO plex_subscriptions (key, title, type, target_section, settings) "
                "VALUES ('sub-pad', 'Sub', '4', '2', ?)",
                (json.dumps({"startOffsetMinutes": "2", "endOffsetMinutes": "0"}),))
            c.execute(
                "INSERT INTO plex_grabs (id, subscription, status, title, channel_vcn, "
                "begins_at, ends_at, updated_at) "
                "VALUES ('g-right', 'sub-pad', 'inprogress', 'Right Show', '5.1', ?, ?, ?)",
                (now + 120, now + 1920, now))
        made = rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE id = ?", (made[0],))
        assert rec["starts_at"] == now

        _patch_stat(monkeypatch, {
            os.path.normpath(p_right): now - 10,      # within 120 s of starts_at -> 0.5
            os.path.normpath(p_other): now - 540,     # 540 s off -> 0.0625
        })
        _fake_ffprobe(tmp_path, monkeypatch, {
            p_right: {
                "format": {"format_name": "mpegts", "bit_rate": "150400"},
                "programs": [{"tags": {"service_name": "KCTV DT", "service_provider": "CBS"}}],
            },
            p_other: {
                "format": {"format_name": "mpegts", "bit_rate": "150400"},
                "programs": [{"tags": {"service_name": "KMBC DT", "service_provider": "ABC"}}],
            },
        })
        # Also verify ffprobe ignores case and spaces on callsign ("k c tv").
        assert find.score(p_right, rec, "k c tv", now + 10) > find.score(p_other, rec, "k c tv", now + 10)

        growth = find.Growth()
        find.candidates(places.grab_dirs("2"), growth, now)
        with g.allow():
            with open(p_right, "ab") as f:
                f.write(b"\x47" * 188 * 100)
            with open(p_other, "ab") as f:
                f.write(b"\x47" * 188 * 100)
        # Note: both files in PlexDvr have basename "0.ts"; use odd_name=False style or unique names
        # so the fake ffprobe script distinguishes them by full path too!
        assert find.locate(rec, growth, now + 10) == p_right


def test_no_clear_winner_matches_nothing(mode1, plex_folder_guard, tmp_path, monkeypatch):
    _learn_places()
    _setup_channel("5.1", "KCTV", "KCTV5")
    lib = mode1.library
    now = 2_000_000_000
    with plex_folder_guard(os.path.join(lib, "tv")) as g:
        grab_dir = os.path.join(lib, "tv", ".grab")
        with g.allow():
            os.makedirs(os.path.join(grab_dir, "a"), exist_ok=True)
            os.makedirs(os.path.join(grab_dir, "b"), exist_ok=True)
            pa = os.path.join(grab_dir, "a", "a.ts")
            pb = os.path.join(grab_dir, "b", "b.ts")
            open(pa, "wb").write(b"\x47" * 188 * 50)
            open(pb, "wb").write(b"\x47" * 188 * 50)
        with db.tx() as c:
            c.execute(
                "INSERT INTO plex_grabs (id, status, title, channel_vcn, begins_at, ends_at, updated_at) "
                "VALUES ('g-tie', 'inprogress', 'Show', '5.1', ?, ?, ?)",
                (now, now + 1800, now))
        (rid,) = rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE id = ?", (rid,))

        # Identical ctime, no service match, identical bitrate -> margin 0 < 0.25 -> None.
        _patch_stat(monkeypatch, {os.path.normpath(pa): now, os.path.normpath(pb): now})
        _fake_ffprobe(tmp_path, monkeypatch, {
            "a.ts": {"format": {"format_name": "mpegts", "bit_rate": "80000"}, "programs": []},
            "b.ts": {"format": {"format_name": "mpegts", "bit_rate": "80000"}, "programs": []},
        })
        growth = find.Growth()
        find.candidates([grab_dir], growth, now)
        with g.allow():
            open(pa, "ab").write(b"\x47" * 188 * 50)
            open(pb, "ab").write(b"\x47" * 188 * 50)

        assert find.locate(rec, growth, now + 5) is None
        updated = db.one("SELECT * FROM recordings WHERE id = ?", (rid,))
        assert updated["plex_src_path"] is None
        assert updated["plex_seen_at"] == now + 5
        # Still looking later keeps plex_seen_at from the first try.
        assert find.locate(updated, growth, now + 30) is None
        assert db.one("SELECT plex_seen_at FROM recordings WHERE id = ?", (rid,))[0] == now + 5


def test_part_file_from_plex_is_used_first(mode1, plex_folder_guard):
    _learn_places()
    lib = mode1.library
    now = int(time.time())
    with plex_folder_guard(os.path.join(lib, "tv")) as g:
        with g.allow():
            src = mode1.start("g-part", "9.1", "Part Show", seconds=600)
            other = mode1.start("g-other", "5.1", "Noise Show", seconds=600)
            mode1.grow("g-other", 1)
        rel = os.path.relpath(src, lib)
        fake_plex.STATE.grabs["g-part"]["Metadata"]["Media"][0]["Part"] = [
            {"file": f"/media/video/{rel}"}]
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        rows.from_grabs(now)
        rec = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g-part'")

        # Even without waiting a second tick for Growth, an existing part_file wins first.
        growth = find.Growth()
        assert find.locate(rec, growth, now) == src
        assert db.one("SELECT plex_src_path FROM recordings WHERE id = ?", (rec["id"],))[0] == src

        # If part_file points to a file missing from disk, fall back to .grab scan.
        with db.tx() as c:
            c.execute("UPDATE plex_grabs SET part_file = '/media/video/tv/.grab/missing/0.ts' "
                      "WHERE id = 'g-part'")
            c.execute("UPDATE recordings SET plex_src_path = NULL WHERE id = ?", (rec["id"],))
        rec2 = db.one("SELECT * FROM recordings WHERE id = ?", (rec["id"],))
        with g.allow():
            mode1.grow("g-other", 1)
        find.candidates(places.grab_dirs("2"), growth, now)
        with g.allow():
            mode1.grow("g-other", 1)
        assert find.locate(rec2, growth, now + 5) == other


def test_a_held_path_is_not_matched_twice(mode1, plex_folder_guard):
    _learn_places()
    lib = mode1.library
    now = int(time.time())
    with plex_folder_guard(os.path.join(lib, "tv")) as g:
        with g.allow():
            held_path = mode1.start("g1", "9.1", "First Show", seconds=600)
            mode1.grow("g1", 1)
        with Plex(db.get_setting("plex_url"), db.get_setting("plex_token")) as plex:
            sync.refresh_grabs(plex)
        with db.tx() as c:
            c.execute(
                "INSERT INTO plex_grabs (id, subscription, status, title, channel_vcn, "
                "begins_at, ends_at, updated_at) "
                "VALUES ('g2', '900', 'inprogress', 'Second Show', '5.1', ?, ?, ?)",
                (now, now + 600, now))
            c.execute(
                "INSERT INTO plex_subscriptions (key, title, type, target_section, settings) "
                "VALUES ('900', 'Rule', '4', '2', '{}')")
        rows.from_grabs(now)
        r1 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g1'")
        r2 = db.one("SELECT * FROM recordings WHERE plex_grab_id = 'g2'")

        growth = find.Growth()
        find.candidates(places.grab_dirs("2"), growth, now)
        with g.allow():
            mode1.grow("g1", 2)
        assert find.locate(r1, growth, now + 5) == held_path
        # Only held_path is growing in .grab, so r2 must skip it and return None.
        assert find.locate(r2, growth, now + 5) is None
        assert db.one("SELECT plex_src_path FROM recordings WHERE id = ?", (r2["id"],))[0] is None


def test_a_file_that_stopped_growing_is_not_a_candidate(mode1, plex_folder_guard):
    _learn_places()
    lib = mode1.library
    now = 1_000_000.0
    with plex_folder_guard(os.path.join(lib, "tv")) as g:
        with g.allow():
            path = mode1.start("g-stale", "9.1", "Stale Show", seconds=600)
            mode1.grow("g-stale", 1)
        dirs = places.grab_dirs("2")
        growth = find.Growth()

        # First sight at t=0: not yet seen growing.
        assert find.candidates(dirs, growth, now) == []
        # Grew at t=5: candidate!
        with g.allow():
            mode1.grow("g-stale", 1)
        assert find.candidates(dirs, growth, now + 5) == [path]
        # Same size at t=50 (45 s since last growth <= 60 s): still a candidate.
        assert find.candidates(dirs, growth, now + 50) == [path]
        # Same size at t=66 (61 s since last growth > 60 s): no longer a candidate.
        assert find.candidates(dirs, growth, now + 66) == []


def test_odd_folder_names_do_not_matter(mode1, plex_folder_guard, tmp_path, monkeypatch):
    _learn_places()
    lib = mode1.library
    now = 1_000_000.0
    sample = json.load(open(os.path.join(DATA, "grab_tree.json")))[0]["name"]
    assert sample == "4f1c9a7be2d0-grab/0.ts"
    with plex_folder_guard(os.path.join(lib, "tv")) as g:
        grab_root = os.path.join(lib, "tv", ".grab")
        odd_ts = os.path.join(grab_root, sample)
        deep_bin = os.path.join(grab_root, "weird folder (2026)", "sub", "recording.dat")
        junk = os.path.join(grab_root, "weird folder (2026)", "sub", "metadata.nfo")
        with g.allow():
            os.makedirs(os.path.dirname(odd_ts), exist_ok=True)
            os.makedirs(os.path.dirname(deep_bin), exist_ok=True)
            open(odd_ts, "wb").write(b"\x47" * 188 * 10)
            open(deep_bin, "wb").write(b"\x47" * 188 * 10)
            open(junk, "wb").write(b"<nfo/>")

        _fake_ffprobe(tmp_path, monkeypatch, {
            "recording.dat": {"format": {"format_name": "mpegts"}, "programs": []},
            "metadata.nfo": None,
        })

        growth = find.Growth()
        assert find.candidates([grab_root], growth, now) == []
        with g.allow():
            open(odd_ts, "ab").write(b"\x47" * 188 * 10)
            open(deep_bin, "ab").write(b"\x47" * 188 * 10)
            open(junk, "ab").write(b"more")

        got = sorted(find.candidates([grab_root], growth, now + 5))
        assert got == sorted([odd_ts, deep_bin])
        assert not any(stat.S_ISDIR(os.stat(p).st_mode) for p in got)
