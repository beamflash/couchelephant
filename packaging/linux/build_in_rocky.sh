#!/bin/bash
# Freeze the server, with portable comskip and fpcalc, inside a Rocky Linux 9 container.
#   docker run --rm -v "$PWD:/src" -w /src mirror.gcr.io/library/rockylinux:9 \
#       packaging/linux/build_in_rocky.sh <x64|arm64> <tools-dir> [<owner uid:gid>]
# Rocky 9 has glibc 2.34, the oldest of the distros we install on (Debian 12,
# Ubuntu 22.04, Fedora 40, Rocky 9). A bundle frozen on a newer system asks for
# a newer glibc and will not start on those. comskip (and fpcalc on arm64) link
# ffmpeg statically, built here, so they need nothing the base system lacks.
set -euo pipefail

arch=${1:?usage: build_in_rocky.sh <x64|arm64> <tools-dir> [uid:gid]}
tools=${2:?tools dir}
owner=${3:-}
FFMPEG_VERSION=7.1.1       # ffmpeg 8 dropped a field comskip still uses
FFMPEG_SHA256=733984395e0dbbe5c046abda2dc49a5544e7e0e1e2366bba849222ae9e3a03b1
ARGTABLE_SHA256=8f77e8a7ced5301af6e22f47302fdbc3b1ff41f2b83c43c77ae5ca041771ddbf
CHROMAPRINT_VERSION=1.6.2
CHROMAPRINT_SHA256=d54ada62c16b2db396d3251ec54fc7a58909c163131a1cfcf7fa6407dbc14360

root=$(pwd)
mkdir -p "$tools/bin"
tools=$(cd "$tools" && pwd)

# nasm and libstdc++-static live in the CRB repository; only x86 needs nasm.
extra=""; [ "$arch" = x64 ] && extra=nasm
dnf install -y -q --enablerepo=crb gcc gcc-c++ make cmake autoconf automake libtool pkgconf-pkg-config \
    $extra libstdc++-static xz tar gzip findutils which diffutils zlib-devel python3.12 python3.12-pip >/dev/null

need_comskip=0; [ -x "$tools/bin/comskip" ] || need_comskip=1
need_fpcalc=0; "$tools/bin/fpcalc" -version >/dev/null 2>&1 || need_fpcalc=1

if [ "$need_comskip" = 1 ] || [ "$need_fpcalc" = 1 ]; then
    prefix=/opt/static
    work=$(mktemp -d)
    cd "$work"

    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o ff.tar.xz "https://ffmpeg.org/releases/ffmpeg-$FFMPEG_VERSION.tar.xz"
    echo "$FFMPEG_SHA256  ff.tar.xz" | sha256sum -c -
    tar xf ff.tar.xz
    (cd "ffmpeg-$FFMPEG_VERSION" && ./configure --prefix=$prefix --enable-static --disable-shared \
        --enable-pic --disable-programs --disable-doc --disable-autodetect --enable-zlib \
        && sed -i 's/-latomic//g' ffbuild/config.mak && make -j"$(nproc)" && make install)

    if [ "$need_comskip" = 1 ]; then
        curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o at.tgz \
            "https://downloads.sourceforge.net/project/argtable/argtable/argtable-2.13/argtable2-13.tar.gz"
        echo "$ARGTABLE_SHA256  at.tgz" | sha256sum -c -
        tar xf at.tgz
        # An old autoconf tree: refresh config.guess so aarch64 is recognized.
        (cd argtable2-13 && cp /usr/share/automake-*/config.guess /usr/share/automake-*/config.sub . \
            && ./configure --prefix=$prefix --disable-shared --enable-static && make -j"$(nproc)" && make install)

        sed -i 's/-latomic//g' $prefix/lib/pkgconfig/*.pc
        export PKG_CONFIG_PATH=$prefix/lib/pkgconfig
        export CPPFLAGS="-I$prefix/include" LDFLAGS="-L$prefix/lib"
        # The static ffmpeg libraries need their own dependencies spelled out.
        export LIBS="$(pkg-config --static --libs libavformat libavcodec libavutil libswscale) -lm -lpthread"
        # ffmpeg probes -latomic first, but its atomics are all 8 bytes or less and
        # gcc inlines those, so leave libatomic out and the base system alone.
        LIBS=${LIBS//-latomic/}
        export LIBS
        "$root/packaging/build_comskip.sh" "$work/out"
        install -m 755 "$work/out/bin/comskip" "$tools/bin/comskip"
    fi

    # Upstream linux-arm64 fpcalc links GLIBC_2.35 (Rocky 9 is 2.34), so rebuild
    # it against our static ffmpeg when the downloaded binary cannot start here.
    if [ "$need_fpcalc" = 1 ]; then
        curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o cp.tar.gz \
            "https://github.com/acoustid/chromaprint/releases/download/v$CHROMAPRINT_VERSION/chromaprint-$CHROMAPRINT_VERSION.tar.gz"
        echo "$CHROMAPRINT_SHA256  cp.tar.gz" | sha256sum -c -
        tar xf cp.tar.gz
        FFMPEG_DIR="$prefix" cmake -S "chromaprint-$CHROMAPRINT_VERSION" -B cp-build \
            -DCMAKE_BUILD_TYPE=Release \
            -DBUILD_SHARED_LIBS=OFF \
            -DBUILD_TOOLS=ON \
            -DBUILD_TESTS=OFF \
            -DFFT_LIB=kissfft \
            -DCMAKE_EXE_LINKER_FLAGS="-lz -static-libstdc++ -static-libgcc"
        cmake --build cp-build --target fpcalc -j"$(nproc)"
        install -m 755 cp-build/src/cmd/fpcalc "$tools/bin/fpcalc"
    fi

    cd "$root"
    rm -rf "$work"
fi

# Prove the base glibc/zlib is all comskip and fpcalc ask the system for.
for name in comskip fpcalc; do
    echo "$name links:"
    links=$(ldd "$tools/bin/$name" 2>&1 || true)
    printf '%s\n' "$links"
    if printf '%s\n' "$links" | grep -q -E 'not a dynamic executable|statically linked'; then
        continue
    fi
    extra=$(printf '%s\n' "$links" | awk '{print $1}' \
        | grep -v -E '^(linux-vdso|linux-gate|ld-linux|libc\.|libm\.|libpthread|libdl|librt|libz\.|/lib)' || true)
    [ -z "$extra" ] || { echo "$name needs more than the base system: $extra" >&2; exit 1; }
done

python3.12 -m pip install -q -r requirements.txt "pyinstaller==6.*"
COUCHELEPHANT_TOOLS="$tools" python3.12 -m PyInstaller --noconfirm packaging/couchelephant.spec
python3.12 packaging/smoke.py dist/couchelephant/couchelephant

# Leave the files to the runner's user, not root.
if [ -n "$owner" ]; then chown -R "$owner" dist build "$tools" 2>/dev/null || true; fi
