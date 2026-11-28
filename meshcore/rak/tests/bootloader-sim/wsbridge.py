#!/usr/bin/env python3
"""Like tcpbridge.py, but talks to the device through a WebSocket (as a browser would):
pty <-> masked binary WebSocket frames <-> device. Usage: wsbridge.py LINK HOST PORT [--origin O] [--chunk N] [--interleave] [--pre HEX]"""
import os, pty, sys, socket, select, tty, time, base64, hashlib, struct
link, host, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
origin = sys.argv[sys.argv.index('--origin') + 1] if '--origin' in sys.argv else 'http://localhost:8001'
chunk = int(sys.argv[sys.argv.index('--chunk') + 1]) if '--chunk' in sys.argv else 4096
interleave = '--interleave' in sys.argv   # between data frames also send pings, pongs, empty binary frames, fragmented messages
def log(m): print("[wsbridge %.3f] %s" % (time.time() % 1000, m), file=sys.stderr, flush=True)
master, slave = pty.openpty(); tty.setraw(slave)
try: os.unlink(link)
except FileNotFoundError: pass
os.symlink(os.ttyname(slave), link)
s = socket.create_connection((host, port), timeout=5)
key = base64.b64encode(os.urandom(16)).decode()
req = ("GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
       "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n" % (host, port, key))
if origin != 'none': req += "Origin: %s\r\n" % origin
req += "User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36\r\n"
req += "Accept-Encoding: gzip, deflate\r\nAccept-Language: en-US,en;q=0.9\r\nSec-WebSocket-Extensions: permessage-deflate; client_max_window_bits\r\n\r\n"
s.sendall(req.encode())
resp = b''
while b'\r\n\r\n' not in resp:
    d = s.recv(4096)
    if not d: log("closed during handshake: %r" % resp); sys.exit(2)
    resp += d
head, rest = resp.split(b'\r\n\r\n', 1)
log("handshake response: %r" % head.split(b'\r\n')[0])
want = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
if b'101' not in head.split(b'\r\n')[0] or ('Sec-WebSocket-Accept: ' + want).encode() not in head:
    log("handshake FAILED (expected accept %s)" % want); sys.exit(3)
log("connected (accept key verified), pty -> %s" % link)
if '--pre' in sys.argv:   # raw bytes (hex) sent right after the handshake, before the pty is serviced
    s.sendall(bytes.fromhex(sys.argv[sys.argv.index('--pre') + 1])); log("sent %d pre-injected bytes" % len(bytes.fromhex(sys.argv[sys.argv.index('--pre') + 1])))
s.setblocking(False); buf = rest; tx = rx = 0
def frame(payload):
    m = os.urandom(4); n = len(payload)
    h = bytes([0x82, 0x80 | n]) if n < 126 else bytes([0x82, 0x80 | 126]) + struct.pack('>H', n)
    return h + m + bytes(b ^ m[i & 3] for i, b in enumerate(payload))
def mframe(op, payload, fin=True, form=None):
    m = os.urandom(4); n = len(payload); b0 = (0x80 if fin else 0) | op
    if form == 16 or n > 125: h = bytes([b0, 0x80 | 126]) + struct.pack('>H', n)
    else: h = bytes([b0, 0x80 | n])
    return h + m + bytes(b ^ m[i & 3] for i, b in enumerate(payload))
nfr = 0
def interleaved(d):
    # one data chunk d sent as a mix of legal frame forms, with control/empty frames around and inside it
    global nfr
    nfr += 1; k = nfr % 6; out = b''
    if k == 0: out += mframe(0x9, b'')
    elif k == 1: out += mframe(0x9, b'hello') + mframe(0x2, b'')
    elif k == 2: out += mframe(0x9, os.urandom(300)) + mframe(0xA, b'unsolicited')
    elif k == 3: out += mframe(0x2, b'', form=16)
    if k in (3, 4, 5) and len(d) >= 4:   # fragmented: FIN=0 binary, ping in between, continuation(s)
        a, b_, c_ = d[:len(d)//3], d[len(d)//3:2*len(d)//3], d[2*len(d)//3:]
        out += mframe(0x2, a, fin=False) + mframe(0x9, b'x') + mframe(0x0, b_, fin=False, form=16 if k == 5 else None) + mframe(0x0, c_, fin=True)
    else: out += mframe(0x2, d, form=16 if k == 1 else None)
    return out
def parse():
    global buf
    out = b''
    while len(buf) >= 2:
        op, ln = buf[0] & 15, buf[1] & 127; i = 2
        if buf[1] & 0x80: log("server frame masked!"); sys.exit(4)
        if ln == 126:
            if len(buf) < 4: break
            ln = struct.unpack('>H', buf[2:4])[0]; i = 4
        elif ln == 127: log("64-bit length from server"); sys.exit(4)
        if len(buf) < i + ln: break
        p = buf[i:i+ln]; buf = buf[i+ln:]
        if op == 2: out += p
        elif op == 8: log("close frame from server"); return out, True
    return out, False
while True:
    r, _, _ = select.select([master, s], [], [], 1.0)
    if master in r:
        try: d = os.read(master, 4096)
        except OSError: d = None; time.sleep(0.01)
        if d:
            s.setblocking(True)
            for i in range(0, len(d), chunk): s.sendall(interleaved(d[i:i+chunk]) if interleave else frame(d[i:i+chunk]))
            s.setblocking(False); tx += len(d)
    if s in r:
        try: d = s.recv(4096)
        except BlockingIOError: continue
        except OSError as e: log("tcp error %s (tx=%d rx=%d)" % (e, tx, rx)); break
        if not d: log("tcp closed by peer (tx=%d rx=%d)" % (tx, rx)); break
        buf += d; out, closed = parse()
        if out: os.write(master, out); rx += len(out)
        if closed: break
os.unlink(link)
