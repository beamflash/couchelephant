# PyInstaller spec: one folder, with ffmpeg, ffprobe, comskip and fpcalc in bin/.
# Fetch the programs first:  python packaging/fetch_tools.py <os> <arch> packaging/tools
# (and packaging/build_comskip.sh packaging/tools on Linux and macOS).
import os
import sys
from pathlib import Path

root = Path(SPECPATH).parent
tools_bin = Path(os.environ.get("COUCHELEPHANT_TOOLS", root / "packaging" / "tools")) / "bin"

# uvicorn picks these by name at run time, so the analysis cannot see them.
hidden = [
    "uvicorn.logging",
    "uvicorn.loops.auto", "uvicorn.loops.asyncio", "uvicorn.loops.uvloop",
    "uvicorn.protocols.http.auto", "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.wsproto_impl",
    "uvicorn.lifespan.on", "uvicorn.lifespan.off",
    "app.web",
    "app.announce",
    "numpy",
]
# zeroconf has compiled parts and loads some modules by name.
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules
hidden += collect_submodules("zeroconf") + collect_submodules("ifaddr")
# Let's Encrypt: the acme library reads its message types by name, and josepy
# registers its JOSE classes on import.
hidden += collect_submodules("acme") + collect_submodules("josepy")
# PyNaCl (sealed issue reports) wraps libsodium through cffi.
hidden += collect_submodules("nacl") + ["_cffi_backend"]
binaries_nacl = collect_dynamic_libs("nacl")

wanted = ("ffmpeg", "ffprobe", "comskip", "fpcalc")
exe_suffix = ".exe" if sys.platform == "win32" else ""
binaries = [(str(tools_bin / (n + exe_suffix)), "bin") for n in wanted]
binaries += collect_dynamic_libs("zeroconf") + binaries_nacl
missing = [src for src, _ in binaries if not Path(src).is_file()]
if missing:
    raise SystemExit("missing tools, run fetch_tools.py / build_comskip.sh first: " + ", ".join(missing))
# The licence texts live in the repo so every system ships them.
licences = [(str(p), "bin") for p in (root / "packaging" / "licenses").glob("LICENSE-*.txt")]
# The source offer for ffmpeg and comskip sits next to their licences.
licences.append((str(root / "THIRD_PARTY.md"), "bin"))

a = Analysis(
    [str(root / "packaging" / "launcher.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=[
        (str(root / "app" / "templates"), "app/templates"),
        (str(root / "app" / "static"), "app/static"),
        (str(root / "app" / "data"), "app/data"),
    ] + licences,
    hiddenimports=hidden,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    contents_directory=".",           # so bin/ sits beside the executable
    name="couchelephant",
    # A console build on Windows too: a windowed exe has no stdout or stderr,
    # which uvicorn's logging trips over, and the service wrapper logs the output.
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, name="couchelephant")
