#!/usr/bin/env bash
# The CouchElephant the Apple apps' clicking tests talk to, in a container on
# port 8790 (or $PORT), with a fake Firestore for reports on 8792. See scripts/apple_test_server.py. AWAY=1 turns on
# Use away from home (HTTPS with its own certificate on the same port). Stop it with
#   docker rm -f couchelephant-apple-test
# NO_PLEX=1 NAME=couchelephant-apple-noplex PORT=8793 ALIAS_PORT=8794 FIRESTORE_PORT=8892 starts a house with no Plex beside it.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME=${NAME:-couchelephant-apple-test}
PORT=${PORT:-8790}
ALIAS_PORT=${ALIAS_PORT:-8791}
FIRESTORE_PORT=${FIRESTORE_PORT:-8792}
docker build -q -t couchelephant-apple-test . >/dev/null
docker rm -f "$NAME" >/dev/null 2>&1 || true
# The working tree's app, scripts and fakes, read only, over the image's copy.
docker run -d --no-healthcheck --name "$NAME" -p "$PORT:$PORT" -p "$ALIAS_PORT:$ALIAS_PORT" -p "$FIRESTORE_PORT:$FIRESTORE_PORT" -e PORT="$PORT" -e ALIAS_PORT="$ALIAS_PORT" -e FIRESTORE_PORT="$FIRESTORE_PORT" -e AWAY="${AWAY:-}" -e NO_PLEX="${NO_PLEX:-}" -e COUCHELEPHANT_TEST_MODE1="${COUCHELEPHANT_TEST_MODE1:-}" \
  -v "$PWD/app:/app/app:ro" -v "$PWD/tests:/app/tests:ro" -v "$PWD/scripts:/app/scripts:ro" \
  --entrypoint python couchelephant-apple-test scripts/apple_test_server.py >/dev/null
for _ in $(seq 1 60); do
  if curl -fs "http://127.0.0.1:$PORT/api/tv/hello" >/dev/null; then
    docker logs "$NAME" 2>&1 | tail -4
    exit 0
  fi
  sleep 1
done
docker logs "$NAME" 2>&1 | tail -30
echo "the test server did not come up" >&2
exit 1
