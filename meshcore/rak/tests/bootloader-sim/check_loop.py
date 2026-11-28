#!/usr/bin/env python3
"""Source checks against the repo under test. Usage: check_loop.py REPO [--update]
 1. the boot decision in src/main.c (main() and check_dfu_mode(), plus the DFU_MAGIC_* / DFU_DBL_RESET_* / APP_ASKS_FOR_SINGLE_TAP_RESET lines and
    ETH_DFU_TIMEOUT_MS) is mirrored by hand in sim.c, because main.c cannot be compiled on the host. Its normalised text (comments removed) is compared
    with the md5 recorded in loop.md5: a difference is a WARN, "re-check the mirror in sim.c and run --update".
 2. a few facts about files the sim does not compile (linker script, boards.c) that the changes rely on.
Prints one line per check: PASS|WARN|FAIL name: evidence. Exit status 1 if a check FAILs."""
import sys, re, hashlib, os
repo = sys.argv[1]; here = os.path.dirname(os.path.abspath(__file__)); update = '--update' in sys.argv
def rd(p): return open(os.path.join(repo, p)).read()
def nocomment(s): return re.sub(r'//[^\n]*', '', re.sub(r'/\*.*?\*/', '', s, flags=re.S))
def norm(s): return re.sub(r'\s+', ' ', nocomment(s)).strip()
def body(t, sig):
    m = re.search(sig, t)
    if not m: return None
    i = t.index('{', m.end() - 1) + 1; d = 1; j = i
    while d and j < len(t): d += (t[j] == '{') - (t[j] == '}'); j += 1
    return t[m.start():j]
out = []; fail = 0
def res(st, name, ev):
    global fail; fail += st == 'FAIL'; print('%s %s: %s' % (st, name, ev), flush=True)

# 1. mirrored boot decision
main = rd('src/main.c')
parts = [body(main, r'\nstatic void check_dfu_mode\(void\)\s*\{'), body(main, r'\nint main\(void\)\s*\{')]
defs = [l for l in main.split('\n') if re.match(r'\s*#define\s+(DFU_MAGIC_|DFU_DBL_RESET_|ETH_DFU_TIMEOUT_MS|APP_ASKS_FOR_SINGLE_TAP_RESET)', l)]
if None in parts: res('FAIL', 'src/main.c mirror', 'check_dfu_mode() or main() not found in src/main.c'); sys.exit(1)
cur = hashlib.md5(norm('\n'.join(defs + parts)).encode()).hexdigest()
ref = open(here + '/loop.md5').read().strip() if os.path.exists(here + '/loop.md5') else ''
if update: open(here + '/loop.md5', 'w').write(cur + '\n'); ref = cur
if cur == ref: res('PASS', 'src/main.c mirror', 'check_dfu_mode()/main() as mirrored in sim.c (md5 %s)' % cur)
else: res('WARN', 'src/main.c mirror', 'check_dfu_mode()/main() in src/main.c differ from the version mirrored in sim.c (md5 %s, mirrored %s): re-check sim.c, then run "python3 check_loop.py REPO --update"' % (cur, ref))
m = re.search(r'#define\s+ETH_DFU_TIMEOUT_MS\s+\(?([\d\s*]+)\)?', main); v = eval(m.group(1)) if m else None
res('PASS' if v == 300000 else 'WARN', 'ETH_DFU_TIMEOUT_MS', 'src/main.c: %s ms (the sim default startup timeout is 300000 ms)' % v)

# 2. linker scripts: the params block has its own no-init region, outside what the BLE DFU service keeps in NOINIT
eth = rd('src/eth_dfu.h'); pa = int(re.search(r'#define\s+ETH_DFU_PARAMS_ADDR\s+(0x[0-9A-Fa-f]+)', eth).group(1), 16)
for ld in ('linker/nrf52840.ld', 'linker/nrf52840_debug.ld'):
    try: t = rd(ld)
    except FileNotFoundError: res('WARN', ld, 'not found'); continue
    def region(n):
        m = re.search(r'\b%s\s*\(\w+\)\s*:\s*ORIGIN\s*=\s*(0x[0-9A-Fa-f]+)\s*,\s*LENGTH\s*=\s*(0x[0-9A-Fa-f]+)' % n, t)
        return (int(m.group(1), 16), int(m.group(2), 16)) if m else None
    ni, ep = region('NOINIT'), region('ETH_PARAMS')
    ok = ni and ep and ep[0] == pa and ep[1] >= 28 and ni[0] + ni[1] <= ep[0] and ep[0] + ep[1] <= 0x20008000 and ('.eth_params' in t and '> ETH_PARAMS' in t)
    res('PASS' if ok else 'FAIL', ld, 'NOINIT %s, ETH_PARAMS %s, ETH_DFU_PARAMS_ADDR 0x%X: %s' % (ni and '0x%X+0x%X' % ni, ep and '0x%X+0x%X' % ep, pa, 'params block inside its own region, after NOINIT, below the end of RAM' if ok else 'INCONSISTENT'))
# boards.c: the slot stays powered across the jump to the application
bc = body(rd('src/boards/boards.c'), r'void board_teardown\(void\)\s*\{') or ''
ok = bool(re.search(r'#ifdef ETH_PIN_POWER_EN\s*[^#]*?if\s*\(\s*i\s*==\s*ETH_PIN_POWER_EN\s*\)\s*continue;\s*#endif', nocomment(bc) if False else re.sub(r'//[^\n]*', '', bc), re.S))
res('PASS' if ok else 'FAIL', 'board_teardown() keeps ETH_PIN_POWER_EN', 'src/boards/boards.c: %s (text check only, boards.c is not compiled in the sim)' % ('the loop skips ETH_PIN_POWER_EN' if ok else 'no "if (i == ETH_PIN_POWER_EN) continue;" in board_teardown()'))
sys.exit(1 if fail else 0)
