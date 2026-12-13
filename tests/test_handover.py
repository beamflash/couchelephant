"""Cross-OS and network-share handover hardening: permissions, paths, retries."""
import errno
import os
import stat
from types import SimpleNamespace

import pytest

from app import handover, library
from tests.test_recorder import _record


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.mark.parametrize(
    ("parent_mode", "want_dir", "want_file"),
    [
        (0o777, 0o777, 0o666),
        (0o775, 0o775, 0o664),
        (0o755, 0o775, 0o664),
    ],
)
def test_copy_inherits_parent_write_bits_and_defaults_to_group_writable(
        tmp_path, parent_mode, want_dir, want_file):
    old_umask = os.umask(0o022)
    try:
        root = tmp_path / "tv"
        root.mkdir()
        root.chmod(parent_mode)
        src = tmp_path / "broadcast.ts"
        src.write_bytes(b"ts-data" * 10)
        dest = root / "Show Name" / "Season 01" / "Show Name - S01E01.ts"
        handover._copy(str(src), str(dest))
        assert _mode(root / "Show Name") == want_dir
        assert _mode(root / "Show Name" / "Season 01") == want_dir
        assert _mode(dest) == want_file
        assert dest.read_bytes() == src.read_bytes()
    finally:
        os.umask(old_umask)


def test_make_folders_does_not_chmod_already_existing_folders(tmp_path, monkeypatch):
    existing = tmp_path / "Show"
    existing.mkdir()
    calls = []
    real_chmod = os.chmod
    monkeypatch.setattr(os, "chmod", lambda p, m: (calls.append((str(p), m)), real_chmod(p, m)))
    handover._make_folders(str(existing))
    assert calls == []


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError(errno.EPERM, "Operation not permitted"),
        OSError(errno.EOPNOTSUPP, "Operation not supported"),
    ],
)
def test_copy_tolerates_chmod_refusal_on_network_filesystems(tmp_path, monkeypatch, exc):
    root = tmp_path / "smb"
    root.mkdir()
    src = tmp_path / "broadcast.ts"
    src.write_bytes(b"hello" * 20)
    dest = root / "Show" / "Season 01" / "Show - S01E01.ts"

    def refuse_chmod(path, mode):
        raise exc

    monkeypatch.setattr(os, "chmod", refuse_chmod)
    handover._copy(str(src), str(dest))
    assert dest.read_bytes() == src.read_bytes()
    assert not (dest.parent / (dest.name + ".part")).exists()


def test_copy_still_fails_loudly_on_wrong_size(tmp_path, monkeypatch):
    src = tmp_path / "broadcast.ts"
    src.write_bytes(b"1234567890")
    dest = tmp_path / "tv" / "Show" / "ep.ts"
    real_copyfile = handover.shutil.copyfile

    def short_copy(a, b):
        real_copyfile(a, b)
        with open(b, "wb") as f:
            f.write(b"123")

    monkeypatch.setattr(handover.shutil, "copyfile", short_copy)
    with pytest.raises(handover.HandoverError, match="wrong size"):
        handover._copy(str(src), str(dest))
    assert not os.path.exists(str(dest) + ".part")


@pytest.mark.parametrize(
    ("plex_base", "rel_dir", "want"),
    [
        ("/media/video/tv", "Show/Season 01", "/media/video/tv/Show/Season 01"),
        ("/media/video/tv/", r"Show\Season 01", "/media/video/tv/Show/Season 01"),
        (r"D:\Media\TV", "Show/Season 01", r"D:\Media\TV\Show\Season 01"),
        ("D:\\Media\\TV\\", r"Show\Season 01", r"D:\Media\TV\Show\Season 01"),
        (r"\\NAS\Media\TV", "Show/Season 01", r"\\NAS\Media\TV\Show\Season 01"),
    ],
)
def test_plex_folder_normalizes_separators_for_server_os(plex_base, rel_dir, want):
    fake = SimpleNamespace(
        library_sections=lambda: [{"key": "2", "Location": [{"path": plex_base}]}]
    )
    assert handover._plex_folder(fake, "2", rel_dir) == want


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("CON", "CON_"),
        ("nul", "nul_"),
        ("PRN", "PRN_"),
        ("COM1", "COM1_"),
        ("COM9", "COM9_"),
        ("LPT1", "LPT1_"),
        ("LPT9", "LPT9_"),
        ("aux.tv", "aux_.tv"),
        ("AUX.extra", "AUX_.extra"),
        ("aux .tv", "aux_.tv"),
        ("CONAN", "CONAN"),
        ("COM10", "COM10"),
        ("LPT0", "LPT0"),
        ("NUL: The Movie", "NUL The Movie"),
        ("...", "Untitled"),
    ],
)
def test_clean_escapes_windows_reserved_names_only(raw, want):
    assert handover.clean(raw) == want


def test_copy_retries_sharing_violation_and_succeeds(tmp_path, monkeypatch):
    src = tmp_path / "broadcast.ts"
    src.write_bytes(b"payload")
    dest = tmp_path / "tv" / "Show" / "ep.ts"
    real_replace = os.replace
    attempts = []
    sleeps = []

    def flaky_replace(a, b):
        attempts.append((a, b))
        if len(attempts) < 3:
            err = OSError(errno.EACCES, "sharing violation")
            err.winerror = 32
            raise err
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)
    handover._copy(str(src), str(dest), sleep=sleeps.append)
    assert len(attempts) == 3
    assert sleeps == [0.2, 0.4]
    assert dest.read_bytes() == b"payload"
    assert not os.path.exists(str(dest) + ".part")


def test_copy_cleans_up_part_and_raises_after_exhausting_retries(tmp_path, monkeypatch):
    src = tmp_path / "broadcast.ts"
    src.write_bytes(b"payload")
    dest = tmp_path / "tv" / "Show" / "ep.ts"
    sleeps = []

    def locked_replace(a, b):
        raise PermissionError(errno.EACCES, "in use")

    monkeypatch.setattr(os, "replace", locked_replace)
    with pytest.raises(handover.HandoverError, match="another program"):
        handover._copy(str(src), str(dest), sleep=sleeps.append)
    assert sleeps == [0.2, 0.4, 0.8, 1.0]
    assert not os.path.exists(str(dest) + ".part")
    assert not dest.exists()


def test_copy_does_not_retry_non_sharing_oserror(tmp_path, monkeypatch):
    src = tmp_path / "broadcast.ts"
    src.write_bytes(b"payload")
    dest = tmp_path / "tv" / "Show" / "ep.ts"
    sleeps = []

    def disk_full(a, b):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "replace", disk_full)
    with pytest.raises(OSError) as info:
        handover._copy(str(src), str(dest), sleep=sleeps.append)
    assert info.value.errno == errno.ENOSPC
    assert sleeps == []


def test_library_rename_retries_on_sharing_violation(no_plex, tuner, monkeypatch):
    rec = _record(show="NFL Football")
    real_rename = os.rename
    calls = []
    monkeypatch.setattr(handover, "_REPLACE_DELAYS", (0.0, 0.0))

    def flaky_rename(a, b):
        calls.append((a, b))
        if len(calls) == 1:
            raise PermissionError(errno.EACCES, "locked")
        return real_rename(a, b)

    monkeypatch.setattr(os, "rename", flaky_rename)
    dest = library.file_into_library(rec)
    assert len(calls) == 2
    assert os.path.isfile(dest)
