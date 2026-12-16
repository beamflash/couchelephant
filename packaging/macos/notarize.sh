#!/usr/bin/env bash
# Notarize one file (zip or dmg) with time limits. A plain `notarytool --wait`
# never gives up: in 1.5.88 Apple did not answer for 2.5 hours. Here each wait
# stops after 25 minutes, then the file is sent again once.
#   packaging/macos/notarize.sh <file> <asc-key.p8> <key-id> <issuer>
set -euo pipefail
file="${1:?file}"; p8="${2:?p8 path}"; key_id="${3:?key id}"; issuer="${4:?issuer}"
auth=(--key "$p8" --key-id "$key_id" --issuer "$issuer")
field() { python3 -c "import json,sys; print(json.load(sys.stdin).get('$1',''))"; }

for try in 1 2; do
  id="$(xcrun notarytool submit "$file" "${auth[@]}" --output-format json | field id)"
  echo "Sent $file to Apple as $id (try $try)"
  # wait's exit code is not trusted; Apple's status decides.
  xcrun notarytool wait "$id" "${auth[@]}" --timeout 25m || true
  status="$(xcrun notarytool info "$id" "${auth[@]}" --output-format json | field status)"
  case "$status" in
    Accepted) echo "Apple accepted $file"; exit 0 ;;
    "In Progress") echo "::warning::Apple gave no answer for $id in 25 minutes." ;;
    *) echo "::error::Apple said '$status' for $file"
       xcrun notarytool log "$id" "${auth[@]}" || true
       exit 1 ;;
  esac
done
echo "::error::Apple gave no notarization answer for $file after two tries."
exit 1
