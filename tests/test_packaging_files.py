"""Small facts about what the builds and the image ship, checked in the repo."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_build_ships_the_third_party_notice_with_the_licences():
    assert (ROOT / "THIRD_PARTY.md").is_file()
    for spec in ("packaging/couchelephant.spec", "packaging/macos/menubar.spec"):
        assert "THIRD_PARTY.md" in (ROOT / spec).read_text(), spec


def test_the_docker_health_check_follows_the_port_setting():
    line = [ln for ln in (ROOT / "Dockerfile").read_text().splitlines() if "healthz" in ln][0]
    assert "COUCHELEPHANT_PORT" in line


def test_time_zone_data_is_pinned_for_the_frozen_builds():
    assert any(ln.startswith("tzdata==") for ln in (ROOT / "requirements.txt").read_text().splitlines())


def test_the_welcome_page_renders(client):
    assert client.get("/welcome").status_code == 200


def _check_tag(tag):
    import subprocess
    return subprocess.run([str(ROOT / "scripts" / "check_tag_version.sh"), tag],
                          capture_output=True, text=True)


def test_a_release_tag_must_match_the_version():
    from app.version import VERSION
    assert _check_tag("v" + VERSION).returncode == 0
    wrong = _check_tag("v0.0.1")
    assert wrong.returncode == 1 and "does not match" in wrong.stderr


def test_the_release_workflow_runs_that_check_on_tag_pushes_only():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "scripts/check_tag_version.sh" in text
    block = text[text.index("Tag matches VERSION"):]
    assert "github.event_name == 'push'" in block.split("run:")[0]


def test_a_tag_push_publishes_the_release_and_only_a_manual_run_drafts():
    # In a workflow expression '' counts as false, so `cond && '' || '--draft'`
    # gives --draft every time. 1.5.25 came out as a draft that way.
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    line = next(x for x in text.splitlines() if x.strip().startswith("DRAFT:"))
    assert "&& ''" not in line
    assert "github.event_name != 'push' && '--draft' || ''" in line


def test_fpcalc_is_in_every_tools_entry_with_a_license():
    import json
    tools = json.loads((ROOT / "packaging" / "tools.json").read_text())
    platforms = {k: v for k, v in tools.items() if not k.startswith("_")}
    assert platforms
    for plat, entry in platforms.items():
        wanted = "fpcalc.exe" if plat.startswith("windows-") else "fpcalc"
        picked = [out for item in entry["downloads"] for out in item["pick"].values()]
        assert wanted in picked, f"{plat} missing {wanted}"
        for item in entry["downloads"]:
            assert item["url"].startswith("https://")
            assert len(item["sha256"]) == 64
            # Mid-month FFmpeg-Builds autobuild tags expire after 14 days; only
            # end-of-month tags (day 28-31) are kept long term.
            import re
            m = re.search(r"/autobuild-(\d{4})-(\d{2})-(\d{2})-", item["url"])
            if m:
                assert int(m.group(3)) >= 28, f"{plat} pins expiring mid-month tag: {item['url']}"

    installers_yml = (ROOT / ".github" / "workflows" / "installers.yml").read_text()
    assert "--platform \"macosx_13_0_${MAC_ARCH}\"" in installers_yml

    for spec in ("packaging/couchelephant.spec", "packaging/macos/menubar.spec"):
        assert '"fpcalc"' in (ROOT / spec).read_text(), spec

    lic = ROOT / "packaging" / "licenses" / "LICENSE-chromaprint.txt"
    assert lic.is_file() and lic.stat().st_size > 100
    third_party = (ROOT / "THIRD_PARTY.md").read_text()
    assert "fpcalc" in third_party and "LICENSE-chromaprint.txt" in third_party

    for df in ("Dockerfile", "Dockerfile.test", ".github/workflows/ci.yml"):
        assert "libchromaprint-tools" in (ROOT / df).read_text(), df

    rocky = (ROOT / "packaging" / "linux" / "build_in_rocky.sh").read_text()
    assert "CHROMAPRINT_SHA256" in rocky and "for name in comskip fpcalc" in rocky

    assert any(ln.startswith("numpy==") for ln in (ROOT / "requirements.txt").read_text().splitlines())


def test_smoke_checks_fpcalc(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("smoke", ROOT / "packaging" / "smoke.py")
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)

    smoke_src = (ROOT / "packaging" / "smoke.py").read_text()
    assert "_check_fpcalc(" in smoke_src
    assert "COUCHELEPHANT_FPCALC" in smoke_src

    import pytest
    with pytest.raises(SystemExit):
        smoke._check_fpcalc(tmp_path / "missing-fpcalc")

    ok = tmp_path / "fpcalc-ok"
    ok.write_text("#!/bin/sh\necho 'fpcalc version 1.5.1'\n")
    ok.chmod(0o755)
    smoke._check_fpcalc(ok)

    bad = tmp_path / "fpcalc-bad"
    bad.write_text("#!/bin/sh\necho 'missing lib' >&2\nexit 127\n")
    bad.chmod(0o755)
    with pytest.raises(SystemExit):
        smoke._check_fpcalc(bad)


def test_paths_tool_resolves_fpcalc(monkeypatch, tmp_path):
    import os

    from app import paths

    monkeypatch.setenv("COUCHELEPHANT_FPCALC", "/custom/fpcalc")
    assert paths.tool("fpcalc") == "/custom/fpcalc"
    monkeypatch.delenv("COUCHELEPHANT_FPCALC")

    (tmp_path / "bin").mkdir()
    exe = tmp_path / "bin" / ("fpcalc.exe" if os.name == "nt" else "fpcalc")
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setattr(paths, "_bundle_root", lambda: tmp_path)
    assert paths.tool("fpcalc") == str(exe)

    monkeypatch.setattr(paths, "_bundle_root", lambda: None)
    assert paths.tool("fpcalc") == "fpcalc"
