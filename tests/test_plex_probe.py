"""The probe reads Plex and the library, and nothing else."""
import builtins
import json
import os
import re
import shutil

import pytest

from scripts import plex_probe
from tests import fake_plex, teststreams
from tests.fake_plex_dvr import PlexDvr

TOKEN = "probe-secret-token-4471"
DATA = os.path.join(os.path.dirname(__file__), "data", "plex_probe")


@pytest.fixture
def library(tmp_path):
    lib = tmp_path / "library"
    (lib / "tv").mkdir(parents=True)
    (lib / "films").mkdir()
    return str(lib)


class _NoWrites:
    """Fails any write under the library, while `on`."""

    def __init__(self, monkeypatch, root):
        self.on = False
        self.root = os.path.realpath(root)

        def under(p):
            try:
                return os.path.realpath(os.fspath(p)).startswith(self.root)
            except TypeError:
                return False

        def refuse(p):
            raise AssertionError(f"wrote inside a Plex folder: {p}")

        real_open, real_osopen = builtins.open, os.open

        def fake_open(file, mode="r", *a, **kw):
            if self.on and under(file) and set(mode) & set("wax+"):
                refuse(file)
            return real_open(file, mode, *a, **kw)

        def fake_osopen(path, flags, *a, **kw):
            if self.on and under(path) and flags & (
                    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                refuse(path)
            return real_osopen(path, flags, *a, **kw)

        monkeypatch.setattr(builtins, "open", fake_open)
        monkeypatch.setattr(os, "open", fake_osopen)
        def wrap1(real):
            return lambda p, *a, **k: (
                refuse(p) if self.on and under(p) else real(p, *a, **k))

        def wrap2(real):
            return lambda s, d, *a, **k: (
                refuse(s) if self.on and (under(s) or under(d)) else real(s, d, *a, **k))

        for name in ("remove", "unlink", "makedirs"):
            monkeypatch.setattr(os, name, wrap1(getattr(os, name)))
        for name in ("rename", "replace"):
            monkeypatch.setattr(os, name, wrap2(getattr(os, name)))
        for name in ("rmtree", "move"):
            monkeypatch.setattr(shutil, name, wrap1(getattr(shutil, name)))


def test_the_probe_only_reads(monkeypatch, library, plex_url, tmp_path, capsys):
    monkeypatch.setenv("PROBE_TOKEN", TOKEN)
    dvr = PlexDvr(library)
    path = dvr.start("g1", "9.1", "Test Show", seconds=60)
    dvr.grow("g1", 2)
    guard = _NoWrites(monkeypatch, library)
    out = str(tmp_path / "probe.jsonl")
    before = {p: os.stat(p).st_size for p in [path]}

    def between(n):
        guard.on = False                # the fake DVR is allowed to write
        if n == 1:
            dvr.grow("g1", 2)
        if n == 2:
            dvr.grow("g1", 2)
            dvr.finish("g1", "rename")
        guard.on = True

    fake_plex.STATE.requests.clear()
    guard.on = True
    rc = plex_probe.main(["--plex", plex_url, "--token-env", "PROBE_TOKEN",
                          "--library", library, "--out", out, "--every", "0",
                          "--ticks", "3"], on_tick=between)
    guard.on = False
    assert rc == 0
    assert fake_plex.STATE.requests
    assert {m for m, _ in fake_plex.STATE.requests} == {"GET"}
    assert before  # the file was there to be read

    log = open(out).read()
    assert TOKEN not in log
    assert TOKEN not in "".join(capsys.readouterr())
    ticks = [json.loads(x) for x in log.splitlines()]
    assert len(ticks) == 3
    assert ticks[0]["scheduled"][0]["status"] == "inprogress"
    assert ticks[0]["grab"]["2"][0]["name"].endswith("0.ts")
    assert ticks[2]["scheduled"][0]["status"] == "complete"
    assert ticks[2]["final"] and ticks[2]["final"][0]["inode"]


def test_the_summary_reads_the_answers_off_a_log(monkeypatch, library, plex_url, tmp_path):
    monkeypatch.setenv("PROBE_TOKEN", TOKEN)
    dvr = PlexDvr(library)
    dvr.start("g1", "9.1", "Test Show", seconds=60)
    dvr.grow("g1", 2)
    out = str(tmp_path / "probe.jsonl")

    def between(n):
        if n == 1:
            dvr.grow("g1", 2)
            dvr.finish("g1", "rename")

    plex_probe.main(["--plex", plex_url, "--token-env", "PROBE_TOKEN",
                     "--library", library, "--out", out, "--every", "0",
                     "--ticks", "3"], on_tick=between)
    ans = plex_probe.summarize(out)
    assert ans["grab_names"][0].endswith("0.ts")
    assert set(ans["status_first_seen_s"]) == {"inprogress", "complete"}
    assert ans["move"] == "rename (same inode)"
    assert ans["dvr_settings"]["comskipEnabled"] == "false"
    assert ans["dvr_item_shape"]["container"] == "mpegts"
    assert ans["dvr_item_shape"]["file_ext"] == ".ts"


def test_a_missing_token_stops_it(monkeypatch, tmp_path):
    monkeypatch.delenv("PROBE_TOKEN", raising=False)
    rc = plex_probe.main(["--plex", "http://127.0.0.1:9", "--token-env", "PROBE_TOKEN",
                          "--library", str(tmp_path), "--out", str(tmp_path / "x")])
    assert rc == 2


@pytest.mark.skipif(not teststreams.available(), reason="the real ffmpeg is not on PATH")
def test_a_new_grab_file_is_ffprobed_once(monkeypatch, library, plex_url, tmp_path):
    monkeypatch.setenv("PROBE_TOKEN", TOKEN)
    src = str(tmp_path / "p.ts")
    teststreams.program(src, 6, seed=2)
    dvr = PlexDvr(library)
    dvr.start("g1", "9.1", "Test Show", seconds=6, source=src)
    dvr.grow("g1", 6)
    out = str(tmp_path / "probe.jsonl")
    plex_probe.main(["--plex", plex_url, "--token-env", "PROBE_TOKEN",
                     "--library", library, "--out", out, "--every", "0", "--ticks", "2"])
    ticks = [json.loads(x) for x in open(out)]
    [probed] = ticks[0]["ffprobe"].values()
    assert {s["codec_name"] for s in probed["streams"]} == {"mpeg2video", "ac3"}
    assert ticks[1]["ffprobe"] == {}


def test_the_samples_are_scrubbed_and_parse():
    names = ["scheduled_inprogress", "scheduled_complete", "item_inprogress",
             "item_final", "dvrs", "sections", "grab_tree", "timeline"]
    for n in names:
        text = open(os.path.join(DATA, n + ".json")).read()
        json.loads(text)
        assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text), n      # no addresses
        assert "X-Plex-Token" not in text and "token" not in text.lower(), n
        assert not re.search(r"/(home|mnt|Users|volume\d?)/", text), n
    assert "synthetic" in open(os.path.join(DATA, "README.md")).read().lower()
