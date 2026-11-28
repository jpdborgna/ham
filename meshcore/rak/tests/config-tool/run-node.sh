#!/usr/bin/env bash
# Node tests for the config tool's firmware uploader (lib/eth-dfu.js).
#   REPO=/path/to/config.meshcore.io checkout   (default: $HOME/src/config.meshcore.io)
#   ETH_DFU=/path/to/eth-dfu.js                 (overrides $REPO/lib/eth-dfu.js)
#   SIM=/path/to/bootloader/sim                 (also run the end-to-end tests against the simulator)
# Exits non-zero when anything fails. Needs Node >= 20 (the global WebSocket is enabled with a flag).
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export REPO="${REPO:-$HOME/src/config.meshcore.io}"
lib="${ETH_DFU:-$REPO/lib/eth-dfu.js}"
[ -f "$lib" ] || { echo "run-node.sh: $lib not found (set REPO or ETH_DFU)" >&2; exit 2; }
echo "run-node.sh: testing $lib ($(node --version))"
status=0
node --experimental-websocket --test "$here"/node/*.test.mjs || status=1
if [ -n "${SIM:-}" ]; then
  node --experimental-websocket "$here/node/e2e-sim.mjs" || status=1
else
  echo "run-node.sh: SIM not set, skipping the end-to-end tests against the bootloader simulator"
fi
[ "$status" -eq 0 ] && echo "run-node.sh: all passed" || echo "run-node.sh: FAILED" >&2
exit "$status"
