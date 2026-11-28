#!/usr/bin/env python3
"""Stand-in for `socat pty,link=PATH,raw tcp:HOST:PORT` (socat is not installed here).
Connects TCP immediately at startup like socat, exposes a raw pty at PATH, forwards both ways,
exits when the TCP side closes/errors (like socat)."""
import os, pty, sys, socket, select, tty, time
import random
link, host, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
# optional fault injection (not socat behaviour): after N bytes host->device, at the next frame boundary (0xC0) insert LEN random bytes
inj_after = int(sys.argv[sys.argv.index('--inject-after') + 1]) if '--inject-after' in sys.argv else None
inj_len = int(sys.argv[sys.argv.index('--inject-len') + 1]) if '--inject-len' in sys.argv else 300
rng = random.Random(99)
master, slave = pty.openpty(); tty.setraw(slave)
name = os.ttyname(slave)
try: os.unlink(link)
except FileNotFoundError: pass
os.symlink(name, link)
def log(m): print("[bridge %.3f] %s" % (time.time() % 1000, m), file=sys.stderr, flush=True)
try: s = socket.create_connection((host, port), timeout=5)
except OSError as e: log("connect failed: %s" % e); sys.exit(1)
s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1); s.setblocking(False)
log("connected %s:%d, pty %s -> %s" % (host, port, name, link))
tx = rx = 0
while True:
    r, _, _ = select.select([master, s], [], [], 1.0)
    if master in r:
        try: d = os.read(master, 4096)
        except OSError: d = None; time.sleep(0.01)    # EIO while no one has the slave open
        if d:
            if inj_after is not None and tx >= inj_after and d.endswith(b'\xc0'):
                g = bytes(rng.choice([x for x in range(256) if x != 0xC0] if '--inject-noc0' in sys.argv else range(256)) for _ in range(inj_len)); d += (b'\xc0' + g if '--inject-noc0' in sys.argv else g); inj_after = None
                log("injected %d garbage bytes after %d bytes" % (inj_len, tx))
            s.setblocking(True); s.sendall(d); s.setblocking(False); tx += len(d)
    if s in r:
        try: d = s.recv(4096)
        except BlockingIOError: continue
        except OSError as e: log("tcp error %s (tx=%d rx=%d)" % (e, tx, rx)); break
        if not d: log("tcp closed by peer (tx=%d rx=%d)" % (tx, rx)); break
        os.write(master, d); rx += len(d)
os.unlink(link)
