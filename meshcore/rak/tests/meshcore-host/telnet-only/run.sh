#!/bin/bash
# Telnet-only check for the standalone Ethernet CLI fixes (no WebSocket in the tree).
#   ./run.sh <MeshCore checkout> <mode>
# mode: longlines (long-line fix present: 160+ chars refused), short (lines under 159 only,
# for a tree without the line fixes), stack (same as longlines).
# Builds ../clihost.cpp against <checkout>/src with ASan/UBSan, serves telnet on 127.0.0.1:8123.
set -e
HERE=$(cd "$(dirname "$0")/.." && pwd); SRC=$(cd "$1/src" && pwd); MODE=${2:-longlines}; OUT=$(mktemp -d)
g++ -std=c++17 -w -g -fsanitize=address,undefined -fno-omit-frame-pointer -DETHERNET_ENABLED=1 \
  -DETHERNET_TCP_PORT=8123 -I"$HERE/stub" -I"$HERE" -I"$SRC" "$HERE/clihost.cpp" -o "$OUT/clihost"
"$OUT/clihost" > "$OUT/out" 2> "$OUT/err" & PID=$!
sleep 1.5
python3 -I "$(dirname "$0")/check.py" "$MODE"; RC=$?
kill $PID 2>/dev/null || true; sleep 0.3
N=$(grep -c 'ERROR: AddressSanitizer\|runtime error' "$OUT/err" || true)
echo "sanitizer reports: $N"
[ "$RC" = 0 ] && [ "$N" = 0 ]
