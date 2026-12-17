"""Fixtures. Every one of them is scratch, and the guard proves it."""
import os
import shutil
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The environment has to be set before the app imports, because db.py reads
# these at module level. Doing it in a fixture would be too late.
_ROOT = tempfile.mkdtemp(prefix="ce-test-")
# Each xdist worker is its own process with its own root. Temp files go there
# too, so a test that lists or sweeps the shared /tmp never sees another worker's.
os.makedirs(os.path.join(_ROOT, "tmp"), exist_ok=True)
tempfile.tempdir = os.path.join(_ROOT, "tmp")
os.environ["COUCHELEPHANT_DB"] = os.path.join(_ROOT, "couchelephant.db")
# Anything that asks for the data folder (the own certificate) gets scratch.
os.environ["COUCHELEPHANT_DATA"] = os.path.join(_ROOT, "data")
os.environ["COUCHELEPHANT_AI_HOME"] = os.path.join(_ROOT, "ai")
os.environ["COUCHELEPHANT_AUTH_DB"] = os.path.join(_ROOT, "auth.db")
os.environ["COUCHELEPHANT_LOGOS"] = os.path.join(_ROOT, "logos")
os.environ["COUCHELEPHANT_RECORDINGS"] = os.path.join(_ROOT, "recordings")
os.environ["COUCHELEPHANT_LIBRARY"] = os.path.join(_ROOT, "library")
# Not the real ffmpeg: no codecs to install, and nothing to wait for.
os.environ["COUCHELEPHANT_FFMPEG"] = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fake_ffmpeg.py")
# The capture of a playlist stream gets a guard that fails and writes nothing;
# a test that needs the real ffmpeg (or a shim) sets its own.
os.environ["COUCHELEPHANT_CAPTURE_FFMPEG"] = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fake_capture_guard.py")
# No comskip unless a test brings its stand-in, so a comskip installed on the
# machine running the suite is never started by it.
# Updates off unless a test brings a fake feed; never the real GitHub.
os.environ["COUCHELEPHANT_RELEASES_URL"] = ""
os.environ["COUCHELEPHANT_COMSKIP"] = os.path.join(_ROOT, "no-comskip")
# Never the owner's real Firestore: a closed port, and a test that wants a
# Firestore brings the fake. The shipped values are blanked per test below.
os.environ["COUCHELEPHANT_REPORT_FIRESTORE_URL"] = "http://127.0.0.1:9"

from tests import fake_plex, fake_tuner, isolation  # noqa: E402

isolation.assert_isolated()                      # before anything is imported

from app import (  # noqa: E402
    adrecon,
    adskip,
    auth,
    db,
    handover,
    plexrec,
    ratelimit,
    recorder,
    reportconfig,  # noqa: E402
    sync,
    thumbs,
    tunerbox,
)

# The shipped report settings, kept for the test that checks them.
SHIPPED_REPORT_CONFIG = {k: getattr(reportconfig, k)
                         for k in ("PROJECT", "API_KEY", "PUBLIC_KEY_B64", "KEY_ID")}


@pytest.fixture(autouse=True)
def no_real_reports(request, monkeypatch):
    """Reports are "not set up" unless a test sets the env to the fake. Only
    a `live` test (opt in with COUCHELEPHANT_REPORT_LIVE=1) gets the real one."""
    if request.node.get_closest_marker("live"):
        monkeypatch.setenv("COUCHELEPHANT_REPORT_FIRESTORE_URL", reportconfig.DEFAULT_URL)
        return
    for k in SHIPPED_REPORT_CONFIG:
        monkeypatch.setattr(reportconfig, k, "")


# Schedules Direct ships enabled by default. This fixture still ensures
# SD_ENABLED and guides.KINDS["sd"] are set for SD test modules.
_SD_TESTS = ("test_sd_", "test_fake_sd")


@pytest.fixture(autouse=True)
def sd_switched_on_for_its_tests(request, monkeypatch):
    name = os.path.basename(str(request.node.fspath))
    if not name.startswith(_SD_TESTS):
        yield
        return
    from app import guides
    from app.guides import sd
    monkeypatch.setattr(sd, "SD_ENABLED", True)
    monkeypatch.setitem(guides.KINDS, "sd", sd.SdSource)
    yield


# Tests that share something fixed across workers (CI's one Pebble service
# answers on one TLS port) run together on one worker (--dist loadgroup).
_SHARED_GROUPS = {"pebble": "pebble", "at_pebble": "pebble"}


def pytest_collection_modifyitems(items):
    for item in items:
        for fixture, group in _SHARED_GROUPS.items():
            if fixture in getattr(item, "fixturenames", ()):
                item.add_marker(pytest.mark.xdist_group(group))
                break


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_ROOT, ignore_errors=True)


@pytest.fixture(scope="session")
def plex_url():
    url, stop = fake_plex.start()
    os.environ["COUCHELEPHANT_TEST_PLEX"] = url
    isolation.assert_isolated()
    yield url
    stop()


@pytest.fixture(autouse=True)
def clean_db(plex_url):
    """A fresh database for every test.

    Dropping and recreating rather than reusing, because a test that leaves a
    pass behind changes what the next one sees, and a suite that only passes in
    order is worth very little.
    """
    isolation.assert_isolated()
    # No worker from the last test may still be writing, and no file of its
    # may be left for this one to find.
    recorder.shutdown()
    handover.shutdown()
    adskip.shutdown()
    adrecon.shutdown()
    plexrec.shutdown()
    thumbs.shutdown()
    from app.guides import index as guide_index
    from app.guides import query as guide_query
    guide_query.clear_meta_cache()
    guide_index.bump_meta_version()
    tunerbox.reset_cache()
    # Nothing is remembered between asks, so a test that changes what a box
    # says sees it at once.
    tunerbox.STATUS_TTL = tunerbox.STATUS_FAIL_TTL = 0
    for name in ("COUCHELEPHANT_RECORDINGS", "COUCHELEPHANT_LIBRARY"):
        shutil.rmtree(os.environ[name], ignore_errors=True)
        # A thread of the last test (a folder rescan) may make it again.
        os.makedirs(os.environ[name], exist_ok=True)
    db.init()
    conn = db.connect()
    # Order would otherwise matter, and a new table would break the wipe the
    # first time somebody added one. Turning the constraints off for the
    # duration says what is meant: start from nothing.
    conn.executescript("PRAGMA foreign_keys=OFF")
    fts = _fts_tables(conn)
    for table in fts:
        conn.execute(f"INSERT INTO {table}({table}) VALUES('delete-all')")
    for table in _tables(conn, fts):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    conn.executescript("PRAGMA foreign_keys=ON")
    a = auth._con()
    a.executescript("DELETE FROM users; DELETE FROM sessions; "
                    "DELETE FROM email_map; DELETE FROM prefs;")
    a.commit()
    db.set_setting("plex_url", plex_url)
    db.set_setting("plex_token", "test-token")
    db.set_setting("dry_run", "0")
    ratelimit.reset()
    db.set_setting("auth_mode", "none")
    # The guide is drawn from the server's configured timezone and positioned
    # by the browser's clock. They have to agree, or the grid asks for a window
    # a day away from the data. Both are pinned to UTC for the suite; the
    # browser side is pinned in tests/ui/conftest.py.
    db.set_setting("timezone", "UTC")
    # The suite's scratch install has the recorder on, which now makes it the
    # default. Every test written before that books with Plex and says so by
    # saying nothing, so Plex is pinned here and the tests about the default
    # set it themselves.
    db.set_setting("recorder_default", "plex")
    # And marked as chosen, or the app's own start-up would move it to auto.
    db.set_setting("recorder_default_auto", "1")
    fake_plex.STATE.reset()
    yield


def _fts_tables(conn):
    return [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND sql LIKE '%USING fts5%'"
        )
    ]


_FTS_SHADOW_SUFFIXES = ("_data", "_idx", "_content", "_docsize", "_config")


def _tables(conn, fts_tables=()):
    shadow_tables = {
        f"{t}{suffix}"
        for t in fts_tables
        for suffix in _FTS_SHADOW_SUFFIXES
    }
    fts_set = set(fts_tables)
    return [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
        if r[0] not in fts_set and r[0] not in shadow_tables
    ]


@pytest.fixture(scope="session")
def tuner_url():
    url, stop = fake_tuner.start()
    yield url
    stop()


@pytest.fixture
def tuner(tuner_url):
    """The fake HDHomeRun, set as the tuner, with every tuner free."""
    fake_tuner.STATE.reset()
    db.set_setting("tuner_url", tuner_url)
    tunerbox.migrate_settings()
    db.set_setting("recorder_encoder", "software")
    yield fake_tuner.STATE
    recorder.shutdown()


@pytest.fixture
def two_boxes():
    """Two fake boxes, both typed rows. A: 4 tuners, 5.1 9.1 41.1. B: 2
    tuners, 5.1 62.1. Yields (stateA, stateB); each has `.url`."""
    url_a, stop_a, a = fake_tuner.start_box(
        device_id="FAKE000A", total=4,
        lineup=[("5.1", "KCTV"), ("9.1", "KMBC"), ("41.1", "KSHB")])
    url_b, stop_b, b = fake_tuner.start_box(
        device_id="FAKE000B", total=2, lineup=[("5.1", "KCTV"), ("62.1", "KXXX")])
    db.set_setting("recorder_encoder", "software")
    tunerbox.add_typed(url_a)
    tunerbox.add_typed(url_b)
    yield a, b
    recorder.shutdown()
    stop_a()
    stop_b()


@pytest.fixture
def plex(plex_url):
    from app.plex import Plex
    p = Plex(plex_url, "test-token")
    yield p
    p.close()


@pytest.fixture
def synced(plex):
    """A database with the fake server's guide already pulled in."""
    ok, detail = sync.full_sync()
    assert ok, detail
    return detail


@pytest.fixture
def client():
    """The app, driven in-process. No network, no port."""
    from fastapi.testclient import TestClient

    from app.web import app
    with TestClient(app, base_url="http://testserver") as c:
        # Same-origin by default, so the guard does not reject every call.
        c.headers.update({"Origin": "http://testserver", "Host": "testserver"})
        # The app's start-up saw the suite's Plex and marked the house set up.
        # A test starts from a fresh install, so it starts without the mark.
        db.set_setting("setup_done", "")
        yield c


@pytest.fixture
def plex_house(synced, tuner):
    """The Plex house as it runs in production: the guide synced, plus one
    recording that finished and was handed over to Plex."""
    from app import db, handover, recorder
    from tests.test_recorder import _record
    for sub in ("tv/NFL Football (2002)/Season 2026",):
        os.makedirs(os.path.join(handover.LIB_DIR, sub), exist_ok=True)
    db.set_setting("recorder_shows_folder", "tv")
    db.set_setting("recorder_shows_section", "2")
    rec = _record(show="NFL Football")
    handover.tick(wait=True)
    assert recorder.get(rec["id"])["state"] == "in_plex"
    return rec["id"]


@pytest.fixture
def no_plex_guard(monkeypatch):
    """Opt in: building a Plex client fails the test."""
    from tests import fake_noplex
    fake_noplex.install(monkeypatch)


@pytest.fixture
def no_plex(no_plex_guard):
    """A house with no Plex: the settings are empty and the guard is on."""
    db.set_setting("plex_url", "")
    db.set_setting("plex_token", "")
    db.set_setting("recorder_default", "couchelephant")
    with db.tx() as c:
        c.execute("DELETE FROM guide_sources WHERE kind = 'plex'")


# ---------- Plex recordings (Mode 1) ----------

def _tree(root):
    """Names, sizes, mtimes and inodes under a folder."""
    out = {}
    for base, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(base, n)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            out[os.path.relpath(p, root)] = (st.st_size, st.st_mtime_ns, st.st_ino)
    return out


class _PlexFolderGuard:
    """Anything that writes inside the folder fails at once, and a snapshot of
    the tree must be the same at the end. Plex's own doing (PlexDvr) goes
    through `allow()` or `resync()` so it is not counted against the code."""

    def __init__(self, path, monkeypatch):
        self.root = os.path.realpath(path)
        self.mp = monkeypatch
        self.before = {}
        self.paused = 0

    def _inside(self, p):
        try:
            p = os.path.realpath(os.fspath(p))
        except (TypeError, ValueError):
            return False
        return p == self.root or p.startswith(self.root + os.sep)

    def _refuse(self, p):
        if not self.paused and self._inside(p):
            raise AssertionError(f"wrote inside a Plex folder: {p}")

    def resync(self):
        self.before = _tree(self.root)

    def allow(self):
        from contextlib import contextmanager

        @contextmanager
        def _cm():
            self.paused += 1
            try:
                yield
            finally:
                self.paused -= 1
                self.resync()
        return _cm()

    def __enter__(self):
        import builtins
        import shutil as _shutil
        g = self
        real_open, real_osopen = builtins.open, os.open

        def guarded_open(file, mode="r", *a, **k):
            if isinstance(file, (str, bytes, os.PathLike)) and any(c in mode for c in "wax+"):
                g._refuse(file)
            return real_open(file, mode, *a, **k)

        def guarded_osopen(path, flags, *a, **k):
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                g._refuse(path)
            return real_osopen(path, flags, *a, **k)

        self.mp.setattr(builtins, "open", guarded_open)
        self.mp.setattr(os, "open", guarded_osopen)

        def wrap(mod, name, *idx):
            real = getattr(mod, name)

            def f(*a, **k):
                for i in idx:
                    if len(a) > i:
                        g._refuse(a[i])
                return real(*a, **k)
            self.mp.setattr(mod, name, f)

        for n in ("remove", "unlink", "makedirs", "mkdir", "rmdir", "truncate"):
            wrap(os, n, 0)
        for n in ("rename", "replace"):
            wrap(os, n, 0, 1)
        wrap(_shutil, "rmtree", 0)
        wrap(_shutil, "move", 0, 1)
        self.resync()
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            after = _tree(self.root)
            assert after == self.before, "the Plex folder changed"
        return False


@pytest.fixture
def plex_folder_guard(monkeypatch):
    """`with plex_folder_guard(path):` fails any write under `path` and any
    change to its tree. Inside it, `g.allow()` is for what Plex itself does."""
    def make(path):
        return _PlexFolderGuard(path, monkeypatch)
    return make


@pytest.fixture
def mode1(plex_house):
    """Mode 1: the Plex house, Plex makes the recordings, the library folder
    is there and the fake Plex DVR is ready. Yields the PlexDvr."""
    from tests.fake_plex_dvr import PlexDvr
    db.set_setting("recorder_default", "plex")
    lib = os.environ["COUCHELEPHANT_LIBRARY"]
    for sub in ("films", "tv"):
        os.makedirs(os.path.join(lib, sub), exist_ok=True)
    yield PlexDvr(lib)
