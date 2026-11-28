#!/bin/bash
# One-command build + run of the whole Ethernet DFU bootloader host test.
#   REPO=/path/to/bootloader [NRFUTIL=/path/to/adafruit-nrfutil] ./run_all.sh [-j N] [--scen NAME...] [--adv FILTER...] [--clean]
# No --scen/--adv: everything (source checks, build, all scenarios, adversarial WebSocket suite on the plain build and on the ASan/UBSan build).
# --scen NAME...   only these scenarios (names: python3 scen.py --list); --adv FILTER...   only these adversarial groups (group letter or part of
# the group name, python3 ws_adv.py --list). Giving one of them skips the other part. --clean removes everything generated and exits.
# Exit status 0 only if no check, scenario or adversarial case FAILED.
set -u
HERE=$(cd "$(dirname "$0")" && pwd); cd "$HERE" || exit 2
if [ "${1:-}" = "--clean" ]; then rm -rf build run run_adv run_adv_asan data __pycache__ *.pyc; echo "cleaned"; exit 0; fi
J=$(nproc 2>/dev/null || echo 4); [ "$J" -gt 12 ] && J=12
SCEN=(); ADV=(); MODE=all; ONLY_SCEN=0; ONLY_ADV=0
while [ $# -gt 0 ]; do
  case "$1" in
    -j) J=$2; shift 2;;
    --scen) ONLY_SCEN=1; shift; while [ $# -gt 0 ] && [[ "$1" != --* ]] && [ "$1" != -j ]; do SCEN+=("$1"); shift; done;;
    --adv)  ONLY_ADV=1;  shift; while [ $# -gt 0 ] && [[ "$1" != --* ]] && [ "$1" != -j ]; do ADV+=("$1"); shift; done;;
    -h|--help) sed -n 2,9p "$0"; exit 0;;
    *) echo "unknown argument: $1 (see --help)"; exit 2;;
  esac
done
RUN_SCEN=1; RUN_ADV=1; [ $ONLY_SCEN = 1 ] && [ $ONLY_ADV = 0 ] && RUN_ADV=0; [ $ONLY_ADV = 1 ] && [ $ONLY_SCEN = 0 ] && RUN_SCEN=0

REPO=${REPO:-$HERE/../../../Adafruit_nRF52_Bootloader_OTAFIX}
if [ ! -f "$REPO/src/eth_dfu.c" ] || [ ! -f "$REPO/lib/sdk11/components/libraries/bootloader_dfu/bootloader.c" ]; then echo "REPO=$REPO is not an Ethernet-DFU bootloader checkout (src/eth_dfu.c or bootloader.c missing). Set REPO=/path/to/checkout."; exit 2; fi
REPO=$(cd "$REPO" && pwd); export REPO
NRFUTIL=${NRFUTIL:-$(command -v adafruit-nrfutil || true)}
if [ -z "$NRFUTIL" ] || ! "$NRFUTIL" version >/dev/null 2>&1; then echo "adafruit-nrfutil not found: put it on PATH (e.g. activate its virtualenv) or set NRFUTIL=/path/to/adafruit-nrfutil"; exit 2; fi
export NRFUTIL
for tool in gcc make python3; do command -v $tool >/dev/null || { echo "$tool not found"; exit 2; }; done

echo "== Ethernet DFU bootloader host test =="
echo "repo      : $REPO"
echo "nrfutil   : $NRFUTIL ($("$NRFUTIL" version 2>&1 | head -1))"
echo "toolchain : $(gcc --version | head -1), $(python3 --version), $(nproc) CPUs, -j $J"
echo "started   : $(date -u +%Y-%m-%dT%H:%M:%SZ)"
T=$(mktemp -d) || exit 2; trap 'rm -rf "$T"' EXIT
FAIL=0; SUM=()
note() { SUM+=("$1"); }

echo; echo "== source checks (python3 check_loop.py) =="
python3 -I check_loop.py "$REPO" | tee $T/checks ; [ "${PIPESTATUS[0]}" -ne 0 ] && FAIL=1
note "source checks: $(grep -c '^PASS' $T/checks) pass, $(grep -c '^WARN' $T/checks) warn, $(grep -c '^FAIL' $T/checks) fail"
grep -q '^WARN' $T/checks && note "  WARNING: the mirrored boot decision or a related source changed, see above"

echo; echo "== build =="
if ! make -s REPO="$REPO" all 2>&1 | grep -v '^cc \|^ln -sf\|^python3 -I patch\|^patched spi_xfer\|^cat boards\|^mkdir -p'; then :; fi
if [ ! -x build/sim ] || [ ! -x build/sim_asan ]; then echo "BUILD FAILED"; exit 1; fi
echo "built build/sim and build/sim_asan against $REPO"
python3 -I mkdata.py >/dev/null || { echo "could not create the test data (adafruit-nrfutil genpkg failed)"; exit 1; }

if [ $RUN_SCEN = 1 ]; then
  echo; echo "== scenarios (python3 scen.py -j $J ${SCEN[*]:-}; logs and result.txt per scenario in run/<name>/) =="
  python3 -I scen.py -j "$J" "${SCEN[@]}" 2>&1 | tee $T/scen; RC=${PIPESTATUS[0]}; [ $RC -ne 0 ] && FAIL=1
  note "scenarios: $(grep '^# scenarios:' $T/scen | sed 's/^# scenarios: //')"
  grep -q '^KNOWN' $T/scen && note "  (KNOWN = nrfutil's fixed erase-time assumption, scenario B3: a limitation of the host tool, not counted as a failure)"
fi
if [ $RUN_ADV = 1 ]; then
  echo; echo "== adversarial WebSocket suite, plain build (python3 ws_adv.py; logs in run_adv/) =="
  python3 -I ws_adv.py --sim build/sim -j "$((J > 8 ? 8 : J))" "${ADV[@]}" 2>&1 | tee $T/adv; [ "${PIPESTATUS[0]}" -ne 0 ] && FAIL=1
  note "adversarial, plain build: $(grep -c '^PASS' $T/adv) pass, $(grep -c '^FAIL' $T/adv) fail, $(grep -c '^INFO' $T/adv) info"
  echo; echo "== adversarial WebSocket suite, ASan+UBSan build (logs in run_adv_asan/) =="
  ADV_PORT_BASE=19500 python3 -I ws_adv.py --sim build/sim_asan --run-dir run_adv_asan -j "$((J > 8 ? 8 : J))" "${ADV[@]}" 2>&1 | tee $T/adv2; [ "${PIPESTATUS[0]}" -ne 0 ] && FAIL=1
  note "adversarial, ASan/UBSan build: $(grep -c '^PASS' $T/adv2) pass, $(grep -c '^FAIL' $T/adv2) fail, $(grep -c '^INFO' $T/adv2) info"
fi
echo; echo "== summary =="
for l in "${SUM[@]}"; do echo "$l"; done
echo "finished  : $(date -u +%Y-%m-%dT%H:%M:%SZ)"
if [ $FAIL = 0 ]; then echo "RESULT: PASS"; else echo "RESULT: FAIL (see the FAIL lines above)"; fi
exit $FAIL
