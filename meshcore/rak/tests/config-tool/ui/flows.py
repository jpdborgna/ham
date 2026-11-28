#!/usr/bin/env python3
"""Click-through flows F1..F8 in headless Firefox (long-running page; the harness logs to /log).

env (set by run-ui.sh): BASE (http://localhost:PORT), RUN_DIR
usage: flows.py [F1 ...]    prints PASS/FAIL per check; exit 1 on any FAIL / page error / timeout.
"""
import os, shutil, sys, time
from common import *

BASE, RUN_DIR = env('BASE'), env('RUN_DIR')
PROFILES = os.path.join(RUN_DIR, 'profiles')
os.makedirs(PROFILES, exist_ok=True)

# flow -> (path, fake-bootloader args or None, closed port needed, timeout s, description)
FLOWS = {
    'F1': ('/', [], False, 90, 'happy path: pick file, Start, done + confirmed'),
    'F2': ('/', None, True, 60, 'cancel before erase (closed port): straight to failed, no confirmation'),
    'F3': ('/', ['--ack-delay', '25'], False, 180, 'cancel after erase: confirm, keep uploading, cancel, retry'),
    'F4': ('/', None, True, 120, 'unreachable (closed port, 60 s connect timeout)'),
    'F5': ('/', [], False, 60, 'not-an-Ethernet package: Upload anyway gating'),
    'F6': ('/', ['--no-close-on-stop'], False, 90, 'device does not close after STOP: unconfirmed'),
    'F7': ('/sim-https/', None, False, 60, 'sim-https header: only "Connect"'),
    'F8': ('/', None, True, 60, 'Network connect failure alert text'),
}


def run(name):
    path, fake_args, closed, tmo, desc = FLOWS[name]
    n = f'flow-{name}'
    clear_log(RUN_DIR, n)
    fake = None
    q = f'flow={name}&n={n}'
    cp = None
    try:
        if fake_args is not None:
            fake, fp = start_fake(*fake_args)
            q += f'&fp={fp}'
        if closed:
            cp = free_port()
            q += f'&cp={cp}'
        t0 = time.time()
        p, prof = firefox(f'{BASE}{path}?{q}', PROFILES)
        try:
            while time.time() - t0 < tmo and 'FLOW_END' not in read_log(RUN_DIR, n):
                time.sleep(0.3)
        finally:
            kill_group(p)
            shutil.rmtree(prof, ignore_errors=True)
    finally:
        if fake:
            kill_group(fake)
    lg = read_log(RUN_DIR, n)
    ended = 'FLOW_END' in lg
    print(f'--- {name}: {desc}  ({time.time() - t0:.1f} s)')
    nfail = 0
    for l in lg.splitlines():
        body = l.split(' ', 1)[1] if ' ' in l else l
        if body.startswith('CHECK '):
            nfail += body.startswith('CHECK FAIL')
            print('  ' + body.replace('CHECK PASS', 'PASS', 1).replace('CHECK FAIL', 'FAIL', 1))
        elif body.startswith('PAGE_ERROR'):
            nfail += 1
            print('  FAIL page error: ' + body)
        elif body.startswith('ALERT_TEXT_JSON') or body.startswith('header buttons'):
            print('  ' + body)
    if not ended:
        nfail += 1
        print(f'  FAIL flow did not finish within {tmo} s (last log lines below)')
        for l in lg.splitlines()[-6:]:
            print('     ' + l[:300])
    return nfail == 0


names = sys.argv[1:] or list(FLOWS)
bad = [n for n in names if not run(n)]
print(f'flows: {len(names) - len(bad)} passed, {len(bad)} failed' + (f' ({", ".join(bad)})' if bad else ''))
sys.exit(1 if bad else 0)
