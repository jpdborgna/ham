"""Shared helpers for shots.py and flows.py (stdlib only)."""
import os, signal, socket, subprocess, tempfile, shutil, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAKE = os.path.join(ROOT, 'node', 'fake-bootloader.mjs')
FIREFOX = os.environ.get('FIREFOX', '/usr/bin/firefox')


def env(name):
    v = os.environ.get(name)
    if not v:
        raise SystemExit(f'{name} not set (run via run-ui.sh)')
    return v


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


def kill_group(p):
    """Kill only a process group this script started."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        p.wait(timeout=5)
    except Exception:
        pass


def start_fake(*args):
    """Start the fake bootloader on an ephemeral port; returns (proc, port)."""
    port = free_port()
    p = subprocess.Popen(['node', FAKE, '--port', str(port), *args], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, start_new_session=True)
    line = p.stdout.readline()
    if f'listening {port}' not in line:
        kill_group(p)
        raise SystemExit(f'fake bootloader did not start: {line!r}')
    return p, port


def firefox(url, profile_root, extra=()):
    """Start headless Firefox with a fresh profile; returns (proc, profile dir)."""
    prof = tempfile.mkdtemp(prefix='ffprof-', dir=profile_root)
    p = subprocess.Popen([FIREFOX, '--headless', '--no-remote', '--profile', prof, *extra, url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return p, prof


def read_log(run_dir, name):
    try:
        return open(os.path.join(run_dir, 'logs', name + '.txt'), errors='replace').read()
    except FileNotFoundError:
        return ''


def clear_log(run_dir, name):
    try:
        os.remove(os.path.join(run_dir, 'logs', name + '.txt'))
    except FileNotFoundError:
        pass
