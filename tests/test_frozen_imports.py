"""The frozen tray ships only app/*.py it imports, no templates or static.
Anything that touches those, or the locked data folder, at import time would
crash it at start."""
import pathlib
import subprocess
import sys

import pytest


@pytest.mark.parametrize("module", ["app.tray", "app.updates"])
def test_tray_side_imports_stay_light(module):
    code = (
        f"import sys, {module}\n"
        "bad = [m for m in ('app.routes._shared', 'app.db', 'app.auth', 'app.recorder',"
        " 'app.web') if m in sys.modules]\n"
        "print(','.join(bad))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True).stdout.strip()
    assert out == "", f"{module} pulled in {out}"


def test_version_has_no_side_effects_and_is_shared():
    from app import version
    from app.routes import _shared
    assert _shared.VERSION == version.VERSION


def test_nacl_imports():
    # The spec bundles it, so frozen builds can seal reports.
    import nacl.public  # noqa: F401


def test_numpy_imports_in_the_frozen_build_list():
    import numpy  # noqa: F401
    root = pathlib.Path(__file__).resolve().parent.parent
    for spec in ("packaging/couchelephant.spec", "packaging/macos/menubar.spec"):
        assert '"numpy"' in (root / spec).read_text(), spec
