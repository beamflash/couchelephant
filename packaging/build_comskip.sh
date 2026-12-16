#!/usr/bin/env bash
# Build comskip from the commit the Dockerfile pins, on Linux or macOS.
#   packaging/build_comskip.sh <dest>      writes <dest>/bin/comskip
# Needs a C toolchain, autoconf, automake, libtool, pkg-config, argtable2 and the
# ffmpeg development libraries, version 7 or older (8 removed ticks_per_frame).
# The Dockerfile's comskip stage lists the apt packages; on macOS:
#   brew install autoconf automake libtool pkg-config argtable ffmpeg@7
set -euo pipefail

COMMIT=a140b6ac8bc8f596729e9052819affc779c3b377
dest="${1:?usage: build_comskip.sh <dest>}"
mkdir -p "$dest/bin"
dest="$(cd "$dest" && pwd)"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 "https://codeload.github.com/erikkaashoek/Comskip/tar.gz/${COMMIT}" | tar xz
cd "Comskip-${COMMIT}"
./autogen.sh
./configure
make -j"$(getconf _NPROCESSORS_ONLN)"
install -m 755 comskip "$dest/bin/comskip"
echo "built $dest/bin/comskip"
