#!/usr/bin/env bash
# One command for all config-tool tests: Node tests of lib/eth-dfu.js (plus the
# end-to-end upload when SIM is set), then the headless-Firefox screenshots and flows.
#   REPO=/path/to/config.meshcore.io   (default: $HOME/src/config.meshcore.io; tests whatever is checked out)
#   SIM=/path/to/bootloader/simulator  (optional)
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
rc=0
"$here/run-node.sh" || rc=1
"$here/run-ui.sh" || rc=1
[ "$rc" -eq 0 ] && echo "run.sh: all passed" || echo "run.sh: FAILED" >&2
exit "$rc"
