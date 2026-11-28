#!/bin/bash
# One command: start the page server, generate fixtures, take the screenshots, run the click-through flows.
#   ./run-ui.sh [shots|flows]      (default: both)
# env: REPO (app checkout, default ~/src/config.meshcore.io), RUN_DIR (default: fresh mktemp dir, removed at the end;
#      set it to keep the logs), KEEP=1 to keep the default run dir.
set -u
export PYTHONDONTWRITEBYTECODE=1
HERE="$(cd "$(dirname "$0")" && pwd)"
export REPO="${REPO:-$HOME/src/config.meshcore.io}"
if [ -z "${RUN_DIR:-}" ]; then
  export RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/cfgtool-ui.XXXXXX")"; OWN_RUN_DIR=1
else mkdir -p "$RUN_DIR"; OWN_RUN_DIR=0; fi
PORT=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
export BASE="http://localhost:$PORT"
python3 "$HERE/ui/mkfixtures.py" "$RUN_DIR/fixtures" >/dev/null || exit 1
setsid python3 "$HERE/ui/server.py" "$PORT" >"$RUN_DIR/server.out" 2>&1 &
SRV=$!
cleanup() { kill -9 -- -"$SRV" 2>/dev/null; kill -9 "$SRV" 2>/dev/null
  if [ "$OWN_RUN_DIR" = 1 ] && [ -z "${KEEP:-}" ]; then rm -rf "$RUN_DIR"; else echo "run dir kept: $RUN_DIR"; fi; }
trap cleanup EXIT INT TERM
for i in $(seq 50); do curl -s -o /dev/null "$BASE/" && break; sleep 0.1; done
rc=0
what="${1:-all}"
if [ "$what" = all ] || [ "$what" = shots ]; then python3 "$HERE/ui/shots.py" || rc=1; fi
if [ "$what" = all ] || [ "$what" = flows ]; then python3 "$HERE/ui/flows.py" || rc=1; fi
exit $rc
