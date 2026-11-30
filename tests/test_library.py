"""The CouchElephant library folder: finished recordings the house does not
hand to Plex file into it, and stay playable."""
import os
import shutil

import pytest

from app import db, folders, handover, library, recorder
from tests.test_recorder import _record


def _lib_root():
    return library.library_dir()


def _file(rec):
    handover.tick(wait=True)
    return recorder.get(rec["id"])


def test_a_finished_recording_moves_into_the_library_layout(no_plex, tuner):
    rec = _record(show="NFL Football")
    src = recorder.broadcast_path(rec["uid"])
    assert os.path.exists(src)
    done = _file(rec)
    want = os.path.join(_lib_root(), handover.relative_path(rec, _lib_root()))
    assert done["library_path"] == want
    assert os.path.isfile(want)
    assert not os.path.exists(src)


def test_it_stays_finished_and_playable(no_plex, tuner, client):
    rec = _record(show="NFL Football")
    done = _file(rec)
    assert done["state"] == "finished"
    uid = done["uid"]
    assert client.get(f"/hls/{uid}/index.m3u8").status_code == 200
    # Viewing copy tidied away: playback is made on demand from the library file.
    shutil.rmtree(recorder.view_dir(uid), ignore_errors=True)
    for name in os.listdir(recorder.rec_dir(uid)):
        if name.endswith(".m3u8"):
            os.remove(os.path.join(recorder.rec_dir(uid), name))
    assert not os.path.exists(recorder.playlist_path(uid))
    assert client.get(f"/hls/{uid}/master.m3u8").status_code == 200
    assert client.get(f"/api/tv/recordings/{done['id']}").status_code == 200


def test_the_move_is_a_rename_on_one_filesystem(no_plex, tuner):
    rec = _record(show="NFL Football")
    inode = os.stat(recorder.broadcast_path(rec["uid"])).st_ino
    done = _file(rec)
    assert os.stat(done["library_path"]).st_ino == inode


def _clone(rec):
    """A second recording row with the same name and its own file."""
    cols = [r["name"] for r in db.query("PRAGMA table_info(recordings)")
            if r["name"] not in ("id", "uid", "library_path")]
    with db.tx() as c:
        cur = c.execute(f"INSERT INTO recordings (uid, {', '.join(cols)}) "
                        f"SELECT 'clone0000000000000000000000000001', {', '.join(cols)} "
                        "FROM recordings WHERE id = ?", (rec["id"],))
        new = cur.lastrowid
    twin = recorder.get(new)
    os.makedirs(recorder.rec_dir(twin["uid"]), exist_ok=True)
    shutil.copyfile(recorder.broadcast_path(rec["uid"]), recorder.broadcast_path(twin["uid"]))
    return twin


def test_two_recordings_with_one_name_do_not_overwrite(no_plex, tuner):
    a = _record(show="NFL Football")
    b = _clone(a)
    first = library.file_into_library(recorder.get(a["id"]))
    second = library.file_into_library(recorder.get(b["id"]))
    assert first != second
    assert os.path.isfile(first) and os.path.isfile(second)


def test_filing_twice_is_harmless(no_plex, tuner):
    rec = _record(show="NFL Football")
    one = library.file_into_library(rec)
    two = library.file_into_library(recorder.get(rec["id"]))
    assert one == two and os.path.isfile(one)


def test_a_plex_house_with_handover_off_files_into_the_library(plex, tuner):
    # Plex is set up but no library folder or section is chosen.
    assert not db.get_setting("recorder_shows_folder")
    rec = _record(show="NFL Football")
    done = _file(rec)
    assert done["state"] == "finished"
    assert done["library_path"] and os.path.isfile(done["library_path"])


def test_a_configured_handover_that_fails_stays_put_and_retries(tuner, plex, monkeypatch):
    from tests.test_recorder import library as _lib  # noqa: F401
    db.set_setting("recorder_shows_folder", "tv")
    db.set_setting("recorder_shows_section", "2")
    os.makedirs(os.path.join(handover.LIB_DIR, "tv"), exist_ok=True)
    rec = _record(show="NFL Football")

    def boom(r):
        raise handover.HandoverError("Plex is slow today.")
    monkeypatch.setattr(handover, "hand_over", boom)
    handover.tick(wait=True)
    after = recorder.get(rec["id"])
    assert after["state"] == "finished"
    assert not after["library_path"]
    assert os.path.exists(recorder.broadcast_path(rec["uid"]))
    assert after["error"] and after["tried_at"]
    # It is tried again once the wait is over.
    assert [r["id"] for r in handover.due(after["tried_at"] + handover.RETRY_SECONDS + 1)] == [rec["id"]]


def test_turning_handover_on_later_hands_over_a_library_recording(plex, tuner):
    rec = _record(show="NFL Football")
    done = _file(rec)
    lib_file = done["library_path"]
    assert lib_file and os.path.isfile(lib_file)
    os.makedirs(os.path.join(handover.LIB_DIR, "tv"), exist_ok=True)
    db.set_setting("recorder_shows_folder", "tv")
    db.set_setting("recorder_shows_section", "2")
    handover.tick(wait=True)
    now = recorder.get(rec["id"])
    assert now["state"] == "in_plex", now["error"]
    assert os.path.isfile(now["plex_path"])
    assert not os.path.exists(lib_file)


def test_a_recording_being_watched_is_not_moved(no_plex, tuner):
    import time
    rec = _record(show="NFL Football")
    recorder._set(rec["id"], watched_at=int(time.time()))
    done = _file(rec)
    assert not done["library_path"]
    assert os.path.exists(recorder.broadcast_path(rec["uid"]))


def test_a_recording_in_plex_is_never_touched(plex, tuner):
    rec = _record(show="NFL Football")
    recorder._set(rec["id"], state="in_plex")
    assert library.file_into_library(recorder.get(rec["id"])) is None
    assert os.path.exists(recorder.broadcast_path(rec["uid"]))


def test_the_library_path_stays_inside_the_library(no_plex, tuner, monkeypatch):
    rec = _record(show="NFL Football")
    monkeypatch.setattr(handover, "relative_path", lambda *a, **k: "../escape.ts")
    with pytest.raises(handover.HandoverError):
        library.file_into_library(rec)
    assert os.path.exists(recorder.broadcast_path(rec["uid"]))


def test_the_folder_is_a_setting_with_a_default_inside_recordings(no_plex):
    assert library.library_dir() == os.path.join(recorder.REC_DIR, "library")
    db.set_setting("library_folder", "/elsewhere/lib")
    assert library.library_dir() == "/elsewhere/lib"


def test_folder_check_words_have_no_plex_when_plex_is_not_set(no_plex, tuner):
    rec = _record(show="NFL Football")
    _file(rec)
    root = library.library_dir()
    assert root in folders.library_roots()
    text = folders.cannot_write(root) + folders.fix_command([root])
    assert "Plex" not in text
    assert "library" in text.lower()


def test_deleting_a_library_recording_removes_its_file(no_plex, tuner):
    rec = _record(show="NFL Football")
    done = _file(rec)
    handover.delete(done)
    assert recorder.get(rec["id"]) is None
    assert not os.path.exists(done["library_path"])


# ---- crash safety, tidy, delete ----

def test_a_crash_after_the_rename_is_recovered(no_plex, tuner, monkeypatch):
    rec = _record(show="NFL Football")
    real = os.rename

    def rename_then_die(a, b):
        real(a, b)
        raise RuntimeError("power cut")
    monkeypatch.setattr(os, "rename", rename_then_die)
    with pytest.raises(RuntimeError):
        library.file_into_library(rec)
    monkeypatch.setattr(os, "rename", real)
    again = library.file_into_library(recorder.get(rec["id"]))
    assert again and os.path.isfile(again)
    assert recorder.get(rec["id"])["library_path"] == again


def test_a_crash_before_the_move_is_finished_by_the_next_try(no_plex, tuner, monkeypatch):
    rec = _record(show="NFL Football")

    def die(a, b):
        raise RuntimeError("power cut")
    monkeypatch.setattr(os, "rename", die)
    with pytest.raises(RuntimeError):
        library.file_into_library(rec)
    monkeypatch.undo()
    named = recorder.get(rec["id"])["library_path"]
    assert named and not os.path.exists(named)
    assert os.path.exists(recorder.broadcast_path(rec["uid"]))
    assert library.file_into_library(recorder.get(rec["id"])) == named
    assert os.path.isfile(named)


def test_the_copy_path_files_correctly_across_filesystems(no_plex, tuner, monkeypatch):
    import errno
    rec = _record(show="NFL Football")
    src = recorder.broadcast_path(rec["uid"])

    def exdev(a, b):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(os, "rename", exdev)
    dest = library.file_into_library(rec)
    assert os.path.isfile(dest) and not os.path.exists(src)
    assert recorder.get(rec["id"])["library_path"] == dest


def test_a_copy_that_died_before_removing_ours_is_cleaned_up(no_plex, tuner):
    rec = _record(show="NFL Football")
    src = recorder.broadcast_path(rec["uid"])
    dest = os.path.join(_lib_root(), "x", "x.ts")
    os.makedirs(os.path.dirname(dest))
    shutil.copyfile(src, dest)
    recorder._set(rec["id"], library_path=dest)
    assert library.file_into_library(recorder.get(rec["id"])) == dest
    assert not os.path.exists(src)


def test_the_viewing_copy_is_tidied_and_the_recording_still_plays(no_plex, tuner, client):
    import time
    rec = _record(show="NFL Football")
    done = _file(rec)
    assert os.path.isdir(recorder.view_dir(done["uid"]))
    handover.tidy(now=int(time.time()) + 3 * 86400)
    assert not os.path.exists(recorder.view_dir(done["uid"]))
    assert recorder.get(rec["id"])["library_path"]
    assert client.get(f"/hls/{done['uid']}/master.m3u8").status_code == 200
    # Opening it does not start a whole conversion.
    client.get(f"/api/tv/recordings/{rec['id']}")
    assert not recorder.busy(rec["id"])


def test_a_young_library_recording_keeps_its_viewing_copy(no_plex, tuner):
    import time
    rec = _record(show="NFL Football")
    done = _file(rec)
    handover.tidy(now=int(time.time()) + 3600)
    assert os.path.isdir(recorder.view_dir(done["uid"]))


def test_cancel_removes_a_library_file(no_plex, tuner):
    rec = _record(show="NFL Football")
    done = _file(rec)
    recorder.cancel(rec["id"])
    assert not os.path.exists(done["library_path"])


def test_a_held_configured_kind_does_not_starve_filing_of_the_other(plex, tuner, monkeypatch):
    # Shows are set up but the mount is missing; movies have no folder chosen.
    db.set_setting("recorder_shows_folder", "tv")
    db.set_setting("recorder_shows_section", "2")
    shows = _record(show="NFL Football")
    movie = _clone(shows)
    recorder._set(movie["id"], ptype="movie", year=2001, title="A Film")
    monkeypatch.setattr(handover, "why_unavailable",
                        lambda rec=None: "The TV folder is not mounted.")
    handover.tick(wait=True)           # the show is held
    handover.tick(wait=True)
    held = recorder.get(shows["id"])
    assert held["state"] == "finished" and not held["library_path"]
    assert held["error"] == "The TV folder is not mounted."
    assert recorder.get(movie["id"])["library_path"]
