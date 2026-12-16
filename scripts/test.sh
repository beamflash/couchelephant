#!/usr/bin/env bash
# The whole suite, in a throwaway container.
#
# It never runs in the container that serves the app. A test writes to a
# database and creates recordings, and a suite that inherits a live /data
# destroys the thing it was meant to protect. So: a separate image, a
# container that mounts the source read only and nothing else, and a scratch
# directory inside it that the isolation guard checks before a test runs.
set -euo pipefail

cd "$(dirname "$0")/.."
# CE_TEST_IMAGE lets a second checkout keep its own image.
IMAGE=${CE_TEST_IMAGE:-couchelephant-test}
# Unit and API tests run on this many pytest-xdist workers: a number, or
# "auto" (one per CPU). 0 or --serial runs them in one process.
WORKERS=${CE_WORKERS:-auto}

usage() {
  cat <<'USAGE'
scripts/test.sh [options] [pytest args...]

  --unit      lint plus the Python suite, no browser
  --ui        only the browser suite
  --shots     remake docs/images/*.png from the demo guide, then stop
  --video     record the web clips for the site's promo video, then stop
  --quickstart  remake the wiki Quick Start web pictures into $QS_OUT
              (default ../ce-wiki-pages/images), then stop
  --serial    run the unit suite in one process (default: parallel, CE_WORKERS=n)
  --build     rebuild the test image first
  -h, --help  this

Anything else goes to pytest, so `scripts/test.sh --unit -k passes -x` works.
USAGE
}

WHAT=all
BUILD=0
ARGS=()
for a in "$@"; do
  case "$a" in
    --unit)    WHAT=unit ;;
    --shots)   WHAT=shots ;;
    --video)   WHAT=video ;;
    --quickstart) WHAT=quickstart ;;
    --ui)      WHAT=ui ;;
    --build)   BUILD=1 ;;
    --serial)  WORKERS=0 ;;
    -h|--help) usage; exit 0 ;;
    *)         ARGS+=("$a") ;;
  esac
done

if ! docker info >/dev/null 2>&1; then
  cat >&2 <<'NODOCKER'
This machine cannot talk to Docker (not installed, not running, or your user is
not in the docker group). The suite runs fine without it:

  python3 -m venv .venv && . .venv/bin/activate
  pip install -r requirements.txt -r requirements-dev.txt
  playwright install chromium
  pytest --ignore=tests/ui     # unit and API
  pytest tests/ui              # browser

The container only exists so the run is identical on every machine.
NODOCKER
  exit 1
fi

if [ "$BUILD" = 1 ] || ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "==> building $IMAGE"
  docker build -f Dockerfile.test -t "$IMAGE" .
fi

# The source is copied out of a read-only mount into the container's own
# scratch, so a test cannot write back over the working tree either.
# Every file git tracks (or would track) comes along, so a test that reads
# packaging, the workflows or the Dockerfile finds them as CI does; the test
# folders come whole, with their ignored fixtures.
LIST=$(mktemp)
trap 'rm -f "$LIST"' EXIT
git ls-files -co --exclude-standard -z > "$LIST"
LISTMOUNT=(-v "$LIST:/filelist:ro")
BOOT='mkdir -p /work/home && cd /src && tar --null -T /filelist -cf - | tar -xf - -C /work && cp -r /src/app /src/tests /src/scripts /work/ && cd /work && exec "$@"'

if [ "$WHAT" = shots ]; then
  # The only run that writes to the working tree, and it writes exactly one
  # directory. Mounted read-write for that reason and no other.
  docker run --rm --name "ce-shots-$$" \
    -v "$PWD:/src:ro" "${LISTMOUNT[@]}" -v "$PWD/docs/images:/out" -w /work \
    --tmpfs /work:exec,size=2g --ipc=host \
    -e HOME=/work/home -e PYTHONPATH=/work \
    "$IMAGE" bash -c "$BOOT" -- \
      bash -c 'ln -sfn /out /work/docs-images && mkdir -p /work/docs && \
               rm -rf /work/docs/images && ln -sfn /out /work/docs/images && \
               python3 scripts/screenshots.py'
  exit $?
fi

if [ "$WHAT" = quickstart ]; then
  # Writes only to the folder named by QS_OUT: the wiki clone's images.
  OUTDIR="${QS_OUT:-../ce-wiki-pages/images}"
  mkdir -p "$OUTDIR"
  OUTDIR=$(cd "$OUTDIR" && pwd)
  docker run --rm --name "ce-quickstart-$$" \
    -v "$PWD:/src:ro" "${LISTMOUNT[@]}" -v "$OUTDIR:/out" -w /work \
    --tmpfs /work:exec,size=2g --ipc=host \
    -e HOME=/work/home -e PYTHONPATH=/work -e QS_OUT=/out \
    "$IMAGE" bash -c "$BOOT" -- \
      bash -c "python3 scripts/quickstart_shots.py; rc=\$?; chown -R $(id -u):$(id -g) /out; exit \$rc"
  exit $?
fi

if [ "$WHAT" = video ]; then
  # Writes only to the folder named by PROMO_OUT (default /tmp/claude-1000/promo/web).
  OUTDIR="${PROMO_OUT:-/tmp/claude-1000/promo/web}"
  mkdir -p "$OUTDIR"
  docker run --rm --name "ce-video-$$" \
    -v "$PWD:/src:ro" "${LISTMOUNT[@]}" -v "$OUTDIR:/out" -w /work \
    --tmpfs /work:exec,size=2g --ipc=host \
    -e HOME=/work/home -e PYTHONPATH=/work -e PROMO_OUT=/out \
    "$IMAGE" bash -c "$BOOT" -- python3 scripts/promo_video.py
  exit $?
fi

fail=0

if [ "$WHAT" != ui ] && [ "$WHAT" != shots ]; then
  echo "==> lint"
  docker run --rm --name "ce-lint-$$" \
    -v "$PWD:/src:ro" "${LISTMOUNT[@]}" -w /src \
    "$IMAGE" ruff check --no-cache app tests scripts || fail=1
fi

# Parallel: everything not marked `serial` on N workers, then the serial
# tests alone (timing, fixed ports, multicast). Serial: one plain run.
if [ "$WORKERS" = 0 ]; then
  UNIT='pytest --ignore=tests/ui "$@"'
else
  UNIT='pytest --ignore=tests/ui -n "$WORKERS" --dist loadgroup -m "not serial" "$@"; a=$?; [ $a = 5 ] && a=0;
        pytest --ignore=tests/ui -m serial "$@"; b=$?; [ $a = 0 ] && { [ $b = 0 ] || [ $b = 5 ]; }'
fi

if [ "$WHAT" != ui ]; then
  echo "==> unit and API suite"
  docker run --rm --name "ce-tests-unit-$$" \
    -v "$PWD:/src:ro" "${LISTMOUNT[@]}" -w /work \
    --tmpfs /work:exec,size=2g \
    -e HOME=/work/home -e PYTHONPATH=/work -e WORKERS="$WORKERS" \
    "$IMAGE" bash -c "$BOOT" -- \
      bash -c "$UNIT" unit "${ARGS[@]}" || fail=1
fi

if [ "$WHAT" != unit ]; then
  echo "==> browser suite"
  # The fake guide is anchored just ahead of now, because the grid draws around
  # the current time and a guide dated 2096 would be an empty screen.
  anchor=$(( $(date +%s) / 1800 * 1800 + 3600 ))
  docker run --rm --name "ce-tests-ui-$$" \
    -v "$PWD:/src:ro" "${LISTMOUNT[@]}" -w /work \
    --tmpfs /work:exec,size=2g \
    --ipc=host \
    -e HOME=/work/home -e PYTHONPATH=/work \
    -e COUCHELEPHANT_FAKE_ANCHOR="$anchor" \
    "$IMAGE" bash -c "$BOOT" -- \
      pytest tests/ui "${ARGS[@]}" || fail=1
fi

if [ "$fail" = 0 ]; then
  echo "==> clean"
else
  echo "==> FAILURES above"
fi
exit "$fail"
