#!/usr/bin/env bash
# Multiview's own folder in the funtimes VM, always under the shared lock.
#   vm.sh sync
#   vm.sh build tv|pad|phone
#   vm.sh test tv|pad|phone [-only-testing:...]...
#   vm.sh run '<command>'
set -euo pipefail
LOCK=~/.cache/ce-funtimes.lock
DIR=Documents/aiplayground/couchelephant-multiview-build
SRC=~/gitrepos/couchelephant-multiview/clients
SERVER=${CE_SERVER:-http://172.25.1.16:8780}
FS=${CE_FS:-http://172.25.1.16:8782}
dest() {
  case "$1" in
    tv) echo "-scheme CouchElephant -destination 'platform=tvOS Simulator,name=Apple TV 4K (4th generation)'" ;;
    pad) echo "-scheme CouchElephantPhone -destination 'platform=iOS Simulator,name=iPad Pro 13-inch (M5)'" ;;
    phone) echo "-scheme CouchElephantPhone -destination 'platform=iOS Simulator,name=iPhone 17'" ;;
  esac
}
what=$1; shift
case "$what" in
  sync)
    tar -C "$SRC" --exclude=.git -czf - apple | flock "$LOCK" ssh -o BatchMode=yes funtimes \
      "mkdir -p ~/$DIR && rm -rf ~/$DIR/apple.new && mkdir ~/$DIR/apple.new && tar -xzf - -C ~/$DIR/apple.new && rsync -a --delete ~/$DIR/apple.new/apple/ ~/$DIR/apple/ 2>/dev/null || { rm -rf ~/$DIR/apple; mv ~/$DIR/apple.new/apple ~/$DIR/apple; }; rm -rf ~/$DIR/apple.new" ;;
  test)
    # Runs detached in the VM (a quiet ssh is closed by the relay), polled
    # here while the lock is held.
    k=$1; shift
    d=$(dest "$k")
    only="$*"
    tag=mv-$k-$$
    exec 9>"$LOCK"; flock 9
    ios-run "cd ~/$DIR/apple && rm -rf /tmp/$tag.xcresult /tmp/$tag.log /tmp/$tag.done; (TEST_RUNNER_CE_TEST_SERVER=$SERVER TEST_RUNNER_CE_TEST_FIRESTORE=$FS xcodebuild test-without-building -project CouchElephant.xcodeproj $d -derivedDataPath ~/$DIR/dd -resultBundlePath /tmp/$tag.xcresult $only > /tmp/$tag.log 2>&1; echo \$? > /tmp/$tag.done) </dev/null >/dev/null 2>&1 &"
    for _ in $(seq 1 1440); do
      sleep 15
      if ios-run "test -f /tmp/$tag.done" 2>/dev/null; then break; fi
    done
    ios-run "grep -E 'Test Case .*(passed|failed)|error:|Executed|TEST (EXECUTE )?(SUCCEEDED|FAILED)|XCTAssert|: failed|failed -|waited' /tmp/$tag.log | tail -120; echo exit \$(cat /tmp/$tag.done); echo result /tmp/$tag.xcresult; xcrun simctl shutdown all >/dev/null 2>&1; true" ;;
  build)
    d=$(dest "$1")
    exec 9>"$LOCK"; flock 9
    ios-run "cd ~/$DIR/apple && xcrun simctl shutdown all >/dev/null 2>&1; rm -f /tmp/mv-build.done; (xcodebuild build-for-testing -project CouchElephant.xcodeproj $d -derivedDataPath ~/$DIR/dd > /tmp/mv-build.log 2>&1; echo \$? > /tmp/mv-build.done) </dev/null >/dev/null 2>&1 &"
    for _ in $(seq 1 720); do
      sleep 10
      if ios-run "test -f /tmp/mv-build.done" 2>/dev/null; then break; fi
    done
    ios-run "grep -E 'error:|BUILD|FAILED' /tmp/mv-build.log | grep -v '^ld: warning' | sort -u | head -60; echo exit \$(cat /tmp/mv-build.done)" ;;
  run)
    flock "$LOCK" ios-run "cd ~/$DIR/apple && $*" ;;
esac
