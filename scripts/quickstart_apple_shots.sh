#!/usr/bin/env bash
# Remake the Apple TV, iPhone and iPad pictures in the wiki's Quick Start guides.
#
#   scripts/quickstart_apple_shots.sh [wiki images folder]
#
# Runs the OnboardingTests (iPhone, iPad) and OnboardingTVTests (Apple TV)
# classes in the funtimes VM against the Apple test server, then copies each
# "qs-..." picture they attach into the folder (default ../ce-wiki-pages/images).
# Takes the VM's Xcode lock first, waiting for another job if it is held, and
# always gives it back. The web pictures are scripts/test.sh --quickstart.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=$(mkdir -p "${1:-../ce-wiki-pages/images}" && cd "${1:-../ce-wiki-pages/images}" && pwd)
HOST_IP=${HOST_IP:-$(hostname -I | awk '{print $1}')}
PORT=${PORT:-8710}
SERVER="http://$HOST_IP:$PORT"
BUILD='~/Documents/aiplayground/couchelephant-apple-build/apple'
RUN=$(date +%s)
WORK=$(mktemp -d)

took_lock=0
cleanup() {
  [ "$took_lock" = 1 ] && ios-run 'rmdir /tmp/ce-xcode.lock' >/dev/null 2>&1 || true
  docker rm -f couchelephant-apple-test >/dev/null 2>&1 || true
  ios-run "rm -rf /tmp/qs-$RUN-*" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

# The VM runs one Xcode job at a time. Wait up to 90 minutes for it.
for _ in $(seq 1 45); do
  if ios-run 'mkdir /tmp/ce-xcode.lock 2>/dev/null && echo locked' | grep -q locked; then
    took_lock=1; break
  fi
  echo "the VM's Xcode lock is held; trying again in 2 minutes"
  sleep 120
done
[ "$took_lock" = 1 ] || { echo "never got the Xcode lock" >&2; exit 1; }

PORT=$PORT scripts/apple_test_server.sh

(cd clients/apple && tar -czf - Shared UITests TV Phone CouchElephant.xcodeproj) | \
  ssh funtimes "cd ${BUILD#\~/} && rm -rf Shared UITests TV Phone CouchElephant.xcodeproj && tar -xzf -"

run() {  # scheme, destination, derived data, test class, bundle name
  ios-run "cd $BUILD && TEST_RUNNER_CE_TEST_SERVER=$SERVER xcodebuild test \
    -project CouchElephant.xcodeproj -scheme $1 -destination '$2' -derivedDataPath $3 \
    -resultBundlePath /tmp/qs-$RUN-$5.xcresult -only-testing:$4 2>&1 \
    | grep -E 'error:|Test Case|TEST (SUCCEEDED|FAILED)' | tail -20"
  ios-run "rm -rf /tmp/qs-$RUN-$5 && xcrun xcresulttool export attachments \
    --path /tmp/qs-$RUN-$5.xcresult --output-path /tmp/qs-$RUN-$5 >/dev/null"
  mkdir -p "$WORK/$5"
  scp -q -r "funtimes:/tmp/qs-$RUN-$5/." "$WORK/$5/"
}

run CouchElephant "platform=tvOS Simulator,name=Apple TV 4K (4th generation)" build-test-tv \
  CouchElephantTVUITests/OnboardingTVTests tv
run CouchElephantPhone "platform=iOS Simulator,name=iPhone 18 Pro" build-test-phone \
  CouchElephantPhoneUITests/OnboardingTests iphone
run CouchElephantPhone "platform=iOS Simulator,name=iPad Pro 13-inch (M5)" build-test-phone \
  CouchElephantPhoneUITests/OnboardingTests ipad

# manifest.json names each exported file; keep the "qs-..." ones by that name.
python3 - "$WORK" "$OUT" <<'PY'
import json, pathlib, sys
from PIL import Image
work, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
n = 0
for manifest in work.glob("*/manifest.json"):
    for test in json.loads(manifest.read_text()):
        for a in test.get("attachments", []):
            name = a.get("suggestedHumanReadableName", "")
            if name.startswith("qs-"):
                stem = name.split("_")[0].rsplit(".", 1)[0]
                # A 4K television picture is far bigger than a page shows.
                width = {"qs-tv": 1280, "qs-ip": 688 if "ipad" in stem else 402}[stem[:5]]
                img = Image.open(manifest.parent / a["exportedFileName"])
                img.resize((width, round(img.height * width / img.width)),
                           Image.LANCZOS).save(out / f"{stem}.png", optimize=True)
                print(" ", f"{stem}.png")
                n += 1
if not n:
    sys.exit("no qs- pictures came back")
PY
