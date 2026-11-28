#!/usr/bin/env python3
"""Take every screenshot at 360x740 and 1100x800 with one-shot headless Firefox.

env (set by run-ui.sh): BASE (http://localhost:PORT), RUN_DIR, SHOT_DIR (default ../screenshots)
usage: shots.py [name ...]     (default: all)
Fails (exit 1) when a PNG is missing / has the wrong width, or the harness logged a FAIL or a page error.
"""
import os, struct, subprocess, sys, shutil, time
from common import *

BASE, RUN_DIR = env('BASE'), env('RUN_DIR')
SHOT_DIR = os.environ.get('SHOT_DIR') or os.path.join(ROOT, 'screenshots')
SIZES = [(360, 740), (1100, 800)]
PROFILES = os.path.join(RUN_DIR, 'profiles')
os.makedirs(PROFILES, exist_ok=True)
os.makedirs(SHOT_DIR, exist_ok=True)

# name -> (path prefix, fake-bootloader args or None, needs closed port, extra query)
REAL = ('/', ['--ack-delay', '100'], False, 'fx=ethernet-big')
SHOTS = {
    'header-http': ('/', None, False, ''),
    'header-https': ('/sim-https/', None, False, ''),
    'choose-empty': ('/', None, False, ''),
    'choose-ok': ('/', None, False, ''),
    'choose-not-ethernet': ('/', None, False, ''),
    'choose-not-ethernet-anyway': ('/', None, False, ''),
    'choose-no-ota': ('/', None, False, ''),
    'choose-bad-file': ('/', None, False, ''),
    'resume-choose': ('/', None, False, ''),
    'uploading': REAL,
    'uploading-cancel-confirm': REAL,
    'done': ('/', [], False, 'fx=ethernet'),
    'done-unconfirmed': ('/', ['--no-close-on-stop'], False, 'fx=ethernet'),
    'failed-erased': REAL,
    'failed-unreachable': ('/', None, True, ''),
    'failed-cancelled-before-erase': ('/', None, True, ''),
    'unavailable-no-bootloader': ('/', None, False, ''),
    'unavailable-old-firmware': ('/', None, False, ''),
    'unavailable-not-connected': ('/', None, False, ''),
    'unavailable-device-error': ('/', None, False, ''),
    'unavailable-no-reply': ('/', None, False, ''),
    'unavailable-page-origin': ('/sim-https/', None, False, ''),
    'actions-eth-button': ('/', None, False, ''),
}


def png_width(path):
    with open(path, 'rb') as f:
        h = f.read(24)
    if h[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('not a PNG')
    return struct.unpack('>II', h[16:24])


def one(name, w, h):
    prefix, fake_args, closed, extra = SHOTS[name]
    out = os.path.join(SHOT_DIR, f'{name}-{w}.png')
    if os.path.exists(out):
        os.remove(out)
    n = f'shot-{name}-{w}'
    clear_log(RUN_DIR, n)
    fake = None
    q = f'shot={name}&n={n}'
    try:
        if fake_args is not None:
            fake, port = start_fake(*fake_args)
            q += f'&fp={port}'
        if closed:
            q += f'&cp={free_port()}'
        if extra:
            q += '&' + extra
        p, prof = firefox(f'{BASE}{prefix}?{q}', PROFILES,
                          ['--screenshot', out, f'--window-size={w},{h}'])
        try:
            p.wait(timeout=180)
        except subprocess.TimeoutExpired:
            pass
        finally:
            kill_group(p)
            shutil.rmtree(prof, ignore_errors=True)
    finally:
        if fake:
            kill_group(fake)
    problems = []
    lg = read_log(RUN_DIR, n)
    if not os.path.exists(out):
        problems.append('no PNG written')
    else:
        try:
            pw, ph = png_width(out)
            if pw != w:
                problems.append(f'PNG width {pw}, expected {w}')
        except Exception as e:
            problems.append(f'bad PNG: {e}')
    if 'SHOT_READY' not in lg:
        problems.append('harness never reached SHOT_READY')
    problems += [l for l in lg.splitlines() if 'CHECK FAIL' in l or 'PAGE_ERROR' in l]
    info = [l.split(' ', 1)[1] for l in lg.splitlines() if ' SHOT dialog top=' in l or ' HEADER ' in l or ' CHECK ' in l]
    size = f'{pw}x{ph}' if os.path.exists(out) and not problems else '?'
    print(f'{"FAIL" if problems else "ok  "} {name}-{w}.png {size}')
    for l in info:
        print('      ' + l)
    for pr in problems:
        print('      PROBLEM: ' + pr)
    return not problems


names = sys.argv[1:] or list(SHOTS)
bad = 0
for name in names:
    for w, h in SIZES:
        if not one(name, w, h):
            bad += 1
print(f'shots: {len(names) * len(SIZES) - bad} ok, {bad} failed')
sys.exit(1 if bad else 0)
