#!/bin/sh
# Builds and runs the MeshCore Ethernet CLI host tests.
#   ./run.sh [path-to-MeshCore-checkout] [test-name-filter ...]
# Default checkout: ~/src/MeshCore. Build products go to a temporary directory.
set -e
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=${1:-$HOME/src/MeshCore}
[ $# -gt 0 ] && shift
SRC=$REPO/src
[ -f "$SRC/helpers/nrf52/EthernetCLI.h" ] || { echo "no EthernetCLI.h under $SRC" >&2; exit 2; }
OUT=$(mktemp -d "${TMPDIR:-/tmp}/meshcore-host.XXXXXX")
trap 'rm -rf "$OUT"' EXIT

FLAGS="-std=c++17 -Wall -Wextra -Wno-unused-function -Wno-int-to-pointer-cast -Wno-format-truncation -Wno-clobbered -g -DETHERNET_ENABLED=1 -DETHERNET_TCP_PORT=8123 -DETHERNET_WS_PORT=8124 -I$HERE/stub -I$HERE -I$SRC"
SAN="-O1 -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer"
OTA=0
if [ -f "$SRC/helpers/nrf52/EthernetDfu.h" ]; then OTA=1; FLAGS="$FLAGS -DHAVE_OTA=1"; fi
echo "source: $REPO ($(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo '?')), Ethernet OTA: $OTA"

${CXX:-g++} $FLAGS $SAN "$HERE/unit.cpp" -o "$OUT/unit"
${CXX:-g++} $FLAGS $SAN "$HERE/clihost.cpp" -o "$OUT/clihost-asan"
${CXX:-g++} $FLAGS $SAN -DCMD_BUF=152 "$HERE/clihost.cpp" -o "$OUT/clihost-asan152"

rc=0
ASAN_OPTIONS=detect_leaks=0 "$OUT/unit" || rc=1
CLIHOST_BIN_DIR="$OUT" CLIHOST_OTA=$OTA python3 "$HERE/test_cli.py" "$@" || rc=1
[ $rc = 0 ] && echo "ALL TESTS PASSED" || echo "SOME TESTS FAILED"
exit $rc
