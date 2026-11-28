#!/usr/bin/env python3
"""Adversarial WebSocket tests against the host sim of eth_dfu.c (stdlib only, hand-built bytes).
Usage: ws_adv.py [--sim BINARY] [-j N] [--list] [FILTER ...]
  FILTER: group letter (a..k) or a substring of a group name (e.g. 'h.', 'origin'); default all.
Each group runs against a freshly started sim on its own port (19100-19399); logs in run_adv/<group>/.
Output: one line per case "PASS|FAIL|INFO name: evidence"; exit 1 if any FAIL."""
import glob, os, sys, re, time, socket, struct, base64, hashlib, random, signal, threading, traceback, concurrent.futures as cf
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import scen
RUN = HERE + '/run_adv'
KEY = 'dGhlIHNhbXBsZSBub25jZQ=='; GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
def accept_of(k): return base64.b64encode(hashlib.sha1((k + GUID).encode('latin1')).digest()).decode()
PORT_BASE = int(os.environ.get('ADV_PORT_BASE', '19100'))
_out_lock = threading.Lock()

# ------------------------------------------------------------------ wire helpers
def mframe(op, payload=b'', fin=True, form=None, b0extra=0, mask=None):
    m = mask if mask is not None else os.urandom(4); n = len(payload); b0 = (0x80 if fin else 0) | op | b0extra
    if form == 16 or (form is None and n > 125): h = bytes([b0, 0x80 | 126]) + struct.pack('>H', n)
    else: h = bytes([b0, 0x80 | n])
    return h + m + bytes(b ^ m[i & 3] for i, b in enumerate(payload))
def crc16(d):
    c = 0xFFFF
    for b in d:
        c = ((c >> 8) | (c << 8)) & 0xFFFF; c ^= b; c ^= (c & 0xFF) >> 4; c ^= (c << 12) & 0xFFFF; c ^= ((c & 0xFF) << 5) & 0xFFFF
    return c
def hci_pkt(seq, payload, ack=0):
    n = len(payload); h = bytearray([seq | (ack << 3) | 0x40 | 0x80, 14 | ((n & 0xF) << 4), n >> 4, 0]); h[3] = (-(h[0] + h[1] + h[2])) & 0xFF
    p = bytes(h) + payload; return p + struct.pack('<H', crc16(p))
def slip(p): return b'\xc0' + p.replace(b'\xdb', b'\xdb\xdd').replace(b'\xc0', b'\xdb\xdc') + b'\xc0'
PROBE = slip(hci_pkt(6, b'\0\0\0\0'))   # valid HCI packet with a wrong sequence number: the device drops it but answers with a pure ACK, no state change

def build_req(origin=('Origin: http://localhost',), key=KEY, key_hdr='Sec-WebSocket-Key', path='/', pre=(), post=(), keyline=True, version=True, pad_to=None, key_raw=None):
    L = ['GET %s HTTP/1.1' % path, 'Host: 127.0.0.1', 'Upgrade: websocket', 'Connection: Upgrade'] + list(pre) + list(origin)
    if keyline: L.append(key_raw if key_raw is not None else '%s: %s' % (key_hdr, key))
    if version: L.append('Sec-WebSocket-Version: 13')
    L += list(post)
    r = ('\r\n'.join(L) + '\r\n\r\n')
    if pad_to:   # add an X-Pad header so the total length is exactly pad_to
        base = len(r) + len('X-Pad: ') + 2; k = pad_to - base
        assert k >= 0, 'pad_to too small'
        L.insert(1, 'X-Pad: ' + 'a' * k); r = '\r\n'.join(L) + '\r\n\r\n'; assert len(r) == pad_to
    return r.encode('latin1')

def dial(port, timeout=3.0):
    end = time.time() + timeout
    while True:
        try:
            s = socket.create_connection(('127.0.0.1', port), timeout=2); s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1); return s
        except OSError:
            if time.time() > end: raise
            time.sleep(0.03)
def send(s, data):
    try: s.sendall(data); return True
    except OSError: return False
def read_until(s, term, timeout):
    """Returns (data, how): how in 'term','eof','rst','timeout'."""
    end = time.time() + timeout; d = b''
    while True:
        if term and term in d: return d, 'term'
        left = end - time.time()
        if left <= 0: return d, 'timeout'
        s.settimeout(left)
        try: c = s.recv(4096)
        except socket.timeout: return d, 'timeout'
        except OSError: return d, 'rst'
        if not c: return d, 'eof'
        d += c
def drain_end(s, timeout):
    """After the response: what ends the connection? ('eof'|'rst'|'open', extra bytes)"""
    d, how = read_until(s, None, timeout); return ('open' if how == 'timeout' else how), d
def classify(s, timeout=2.5, key=KEY):
    """Read an answer to a handshake. -> (kind, detail): kind in '101','403','other','eof','rst','held'."""
    d, how = read_until(s, b'\r\n\r\n', timeout)
    if how == 'term':
        line = d.split(b'\r\n')[0].decode('latin1')
        if b' 101 ' in line.encode() or line.startswith('HTTP/1.1 101'):
            ok = ('Sec-WebSocket-Accept: ' + accept_of(key)).encode() in d
            return '101', ('accept ok' if ok else 'ACCEPT WRONG: %r' % d[:200]), d.split(b'\r\n\r\n', 1)[1]
        end, extra = drain_end(s, 1.0)
        return ('403' if b' 403 ' in line.encode() else 'other'), '%r then %s' % (line, end), b''
    if how == 'eof': return 'eof', 'closed, %d bytes (%r)' % (len(d), d[:40]) if d else 'closed without any bytes (EOF)', b''
    if how == 'rst': return 'rst', 'connection reset, %d bytes before (%r)' % (len(d), d[:40]), b''
    return 'held', 'no answer and connection still open after %.1fs, %d bytes' % (timeout, len(d)), b''
LEFT = {}
def ws_connect(port, origin='http://localhost:8001'):
    s = dial(port); send(s, build_req(origin=['Origin: ' + origin] if origin else []))
    k, det, rest = classify(s)
    if k != '101': s.close(); raise RuntimeError('handshake failed: %s %s' % (k, det))
    LEFT[id(s)] = rest; return s
def srv_payloads(buf):
    """parse unmasked server frames from buf -> (list of (op,payload), rest)"""
    out = []
    while len(buf) >= 2:
        op, ln = buf[0] & 15, buf[1] & 127; i = 2
        if ln == 126:
            if len(buf) < 4: break
            ln = struct.unpack('>H', buf[2:4])[0]; i = 4
        if len(buf) < i + ln: break
        out.append((op, buf[i:i + ln])); buf = buf[i + ln:]
    return out, buf
def probe(s, timeout=2.5):
    """valid HCI exchange: returns (ok, text)"""
    if not send(s, mframe(2, PROBE)): return False, 'send failed (connection gone)'
    end = time.time() + timeout; buf = LEFT.get(id(s), b''); sl = b''
    while time.time() < end:
        fr, buf = srv_payloads(buf)
        for op, p in fr:
            if op == 2:
                sl += p
                # pure ACK: C0 <4 bytes> C0, byte0 = expected_seq<<3, type 0
                m = re.search(b'\xc0([^\xc0]{4})\xc0', sl)
                if m and m.group(1)[1] == 0: LEFT[id(s)] = b''; return True, 'HCI ACK received (ack#%d)' % (m.group(1)[0] >> 3)
        d, how = read_until(s, None, 0.15)
        buf += d
        if how in ('eof', 'rst'): return False, 'connection closed (%s)' % how
    return False, 'no ACK within %.1fs (srv bytes %r)' % (timeout, sl[:40])
def closed_within(s, timeout):
    """-> (state 'eof'|'rst'|'open', bytes received)"""
    d, how = read_until(s, None, timeout); return ('open' if how == 'timeout' else how), d

# ------------------------------------------------------------------ sim handling
BAD = [('AddressSanitizer', 'ASan report'), ('runtime error', 'UBSan report'), ('UndefinedBehaviorSanitizer', 'UBSan report'), ('APP_ERROR', 'APP_ERROR'),
       ('VIOLATION', 'chip-model violation'), ('HANG:', 'main loop hang'), ('DEVICE RESET', 'device reset'), ('max runtime', 'max runtime')]
class Env:
    def __init__(self, group, idx, simbin, results):
        self.group = group; self.port = PORT_BASE + idx * 2; self.simbin = simbin; self.lines = []; self.c = scen.Ctx(group, self.port); self.c.frame_ns = '0'
        self.s = None; self.seen = 0; self.expect_exit = None
    def start(self, *args):
        scen.SIM = self.simbin
        self.s = self.c.sim('--startup-ms', 120000, *args)
        if not scen.wait_log(self.s, r'eth_dfu_init\(\) -> 1', 8): raise RuntimeError('sim did not init: ' + scen.text(self.s)[-300:])
    def log(self): return scen.text(self.s)
    def problems(self):
        t = self.log(); new = t[self.seen:]; self.seen = len(t); p = []
        for pat, nm in BAD:
            if pat in new:
                if pat == 'DEVICE RESET' and self.expect_exit: continue
                ln = next(l for l in new.split('\n') if pat in l); p.append('%s in sim log: %s' % (nm, ln.strip()[:200]))
        rc = self.s.poll()
        if rc is not None and not self.expect_exit: p.append('sim exited rc=%s (reason=%s)' % (rc, scen.summary(self.s).get('reason')))
        return p
    def case(self, name, status, ev):
        p = self.problems()
        if p: ev += ' || HEALTH: ' + '; '.join(p); status = 'FAIL'
        self.lines.append((status, '%s: %s' % (name, ev)))
    def stop(self, expect=None):
        """end of group: verify sim state. expect: None -> alive, terminate; or an exit code the sim must already have"""
        t0 = time.time(); self.expect_exit = True
        if expect is None:
            if self.s.poll() is None:
                self.s.send_signal(signal.SIGTERM); scen.wait_exit(self.s, 5)
        else: scen.wait_exit(self.s, expect[1])
        rc = self.s.poll(); sm = scen.summary(self.s); t = self.log(); bad = []
        for pat, nm in BAD:
            if pat in t and pat != 'DEVICE RESET': bad.append(nm)
        if 'DEVICE RESET' in t: bad.append('device reset')
        want_rc, want_reason = (0, 'sigterm') if expect is None else expect[0]
        ok = rc == want_rc and sm.get('reason') == want_reason and sm.get('violations') == '0' and not bad
        self.lines.append(('PASS' if ok else 'FAIL', '%s.sim-health: sim rc=%s reason=%s violations=%s accepts=%s lagged_discons=%s; problems=%s' % (self.group, rc, sm.get('reason'), sm.get('violations'), sm.get('accepts'), sm.get('lagged_discons'), bad or 'none')))
    def transfer(self, *bargs, label='full DFU transfer over WebSocket'):
        self.expect_exit = True; c = self.c; b = c.wsbridge(*bargs)
        if 'connected' not in scen.text(b): return False, '%s: WS handshake failed: %s' % (label, scen.text(b)[-200:].replace('\n', ' | '))
        n = c.nrfutil(b.link); t = time.time(); rc = scen.nuwait(n, 200); dt = time.time() - t; src = scen.wait_exit(self.s, 15); ok, im = scen.image_ok(c)
        return (rc == 0 and src == 0 and ok), '%s: nrfutil rc=%s in %.0fs, sim rc=%s, %s' % (label, rc, dt, src, im)

def wait_alive_listening(env, port=None): pass

# ------------------------------------------------------------------ groups
def g_a(E):
    E.start(); s = dial(E.port); send(s, build_req(origin=[])); k, det, _ = classify(s); s.close()
    E.case('a.accept-vector', 'PASS' if k == '101' and 'ok' in det else 'FAIL', 'key %s -> %s (%s; expected s3pPLMBiTxaQ9kYGzzhZRbK+xOo=, hashlib %s)' % (KEY, k, det, accept_of(KEY)))
    bad = []; r = random.Random(1234)
    for i in range(20):
        key = base64.b64encode(bytes(r.getrandbits(8) for _ in range(16))).decode()
        s = dial(E.port); send(s, build_req(origin=[], key=key)); k, det, _ = classify(s, key=key); s.close()
        if k != '101' or 'ok' not in det: bad.append((key, k, det))
    E.case('a.random-keys', 'PASS' if not bad else 'FAIL', '20 random 16-byte keys checked against hashlib/base64: %s' % ('all 101 with matching Accept' if not bad else bad[:3]))
    E.stop()

def deny_case(E, name, req, info=False, extra=None):
    s = dial(E.port); send(s, req); k, det, _ = classify(s); s.close()
    if info: st = 'INFO'
    else: st = 'PASS' if k in ('403', 'eof', 'rst', 'other') else 'FAIL'
    E.case(name, st, '%s -> %s%s' % ('101 (ALLOWED)' if k == '101' else 'rejected' if k != 'held' else 'HELD', det, ' [403 body %sreceived]' % ('' if k == '403' else 'NOT ')))
    time.sleep(0.05)
def allow_case(E, name, req):
    s = dial(E.port); send(s, req); k, det, _ = classify(s); s.close()
    E.case(name, 'PASS' if k == '101' and 'ok' in det else 'FAIL', '%s %s' % (k, det)); time.sleep(0.05)

def g_b(E):
    E.start(); O = lambda v: ['Origin: ' + v]
    allow_case(E, 'b.origin/none', build_req(origin=[]))
    for v in ('http://localhost', 'http://localhost:8001', 'http://127.0.0.1', 'http://127.0.0.1:5173', 'http://[::1]', 'http://[::1]:80',
              'https://localhost', 'https://localhost:8443', 'https://localhost:443', 'https://127.0.0.1', 'https://127.0.0.1:5173', 'https://[::1]', 'https://[::1]:8443'): allow_case(E, 'b.origin/' + v, build_req(origin=O(v)))
    allow_case(E, 'b.origin/hdr-name-ORIGIN-https', build_req(origin=['ORIGIN: https://localhost']))
    allow_case(E, 'b.origin/many-spaces-https', build_req(origin=['Origin:      https://127.0.0.1:1']))
    allow_case(E, 'b.origin/hdr-name-ORIGIN', build_req(origin=['ORIGIN: http://localhost']))
    allow_case(E, 'b.origin/hdr-name-origin', build_req(origin=['origin: http://localhost']))
    allow_case(E, 'b.origin/no-space-after-colon', build_req(origin=['Origin:http://localhost']))
    allow_case(E, 'b.origin/many-spaces', build_req(origin=['Origin:      http://localhost']))
    for v in ('http://localhost.evil.com', 'http://localhost@evil.com', 'http://localhostx', 'http://127.0.0.1.evil.com', 'http://127.0.0.10', 'null', 'http://evil.com', 'http://192.168.1.10', '', 'http://localhost/',
              # the https additions: still only localhost, and only the exact schemes http / https
              'https://evil.com', 'https://localhost.evil.com', 'https://localhost@evil.com', 'https://localhostx', 'https://127.0.0.1.evil.com', 'https://127.0.0.10', 'https://[::1]x', 'https://192.168.1.10', 'https://localhost/',
              'ftp://localhost', 'httpx://localhost', 'httpss://localhost', 'http//localhost', 'https//localhost', 'http:/localhost', 'http:localhost', 'https:///localhost', 'http:://localhost', 'ws://localhost', 'wss://localhost', 'file://localhost', 'localhost', '127.0.0.1', '//localhost',
              # truncated values: nothing must be read past the end of the header
              'h', 'ht', 'htt', 'http', 'https', 'http:', 'https:', 'http:/', 'https:/', 'http://', 'https://', 'httpsx://localhost'):
        deny_case(E, 'b.origin/deny[%s]' % (v or 'empty'), build_req(origin=O(v)))
    deny_case(E, 'b.origin/doc[http://LOCALHOST]', build_req(origin=O('http://LOCALHOST')), info=True)
    deny_case(E, 'b.origin/doc[HTTPS://localhost]', build_req(origin=O('HTTPS://localhost')), info=True)
    deny_case(E, 'b.origin/doc[https://localhost+trailing-space]', build_req(origin=O('https://localhost ')), info=True)
    deny_case(E, 'b.origin/info[https://localhost:@evil.com]', build_req(origin=O('https://localhost:@evil.com')), info=True)
    deny_case(E, 'b.origin/info[https://localhost:80.evil.com]', build_req(origin=O('https://localhost:80.evil.com')), info=True)
    deny_case(E, 'b.origin/doc[http://localhost+trailing-space]', build_req(origin=O('http://localhost ')), info=True)
    ev = 'Origin: http://evil.com'
    deny_case(E, 'b.origin/decoy[https: X-Origin before real]', build_req(origin=['X-Origin: https://localhost', ev]))
    deny_case(E, 'b.origin/decoy[X-Origin before real]', build_req(origin=['X-Origin: http://localhost', ev]))
    deny_case(E, 'b.origin/decoy[Origin-Foo before real]', build_req(origin=['Origin-Foo: http://localhost', ev]))
    deny_case(E, 'b.origin/decoy[Sec-WebSocket-Origin before real]', build_req(origin=['Sec-WebSocket-Origin: http://localhost', ev]))
    deny_case(E, 'b.origin/decoy[in path /Origin:http://localhost]', build_req(origin=[ev], path='/Origin:http://localhost'))
    deny_case(E, 'b.origin/decoy[in path /?x=%0d%0aOrigin:%20http://localhost]', build_req(origin=[ev], path='/?x=%0d%0aOrigin:%20http://localhost'))
    deny_case(E, 'b.origin/two[evil first, localhost second]', build_req(origin=[ev, 'Origin: http://localhost']), info=True)
    deny_case(E, 'b.origin/two[localhost first, evil second]', build_req(origin=['Origin: http://localhost', ev]), info=True)
    # extra INFO: header-syntax tricks a browser never produces
    deny_case(E, 'b.origin/info[evil in "Origin :" (space before colon)]', build_req(origin=['Origin : http://evil.com']), info=True)
    deny_case(E, 'b.origin/info[tab after colon]', build_req(origin=['Origin:\thttp://localhost']), info=True)
    deny_case(E, 'b.origin/info[http://localhost:@evil.com]', build_req(origin=O('http://localhost:@evil.com')), info=True)
    deny_case(E, 'b.origin/info[http://localhost:80.evil.com]', build_req(origin=O('http://localhost:80.evil.com')), info=True)
    deny_case(E, 'b.origin/info[obs-fold: localhost + folded .evil.com]', build_req(origin=['Origin: http://localhost', ' .evil.com']), info=True)
    E.stop()

def g_c(E):
    E.start(); NO = []
    def one(name, req, expect101=False):
        s = dial(E.port); send(s, req); k, det, _ = classify(s); s.close()
        E.case(name, 'PASS' if (k == '101') == expect101 else 'FAIL', '%s %s%s' % (k, det, '' if not expect101 else ' (expected 101)')); time.sleep(0.05)
    one('c.key/control-24-chars', build_req(origin=NO), True)
    one('c.key/missing', build_req(origin=NO, keyline=False))
    one('c.key/empty', build_req(origin=NO, key=''))
    one('c.key/23-chars', build_req(origin=NO, key=KEY[:23]))
    one('c.key/25-chars', build_req(origin=NO, key=KEY + 'A'))
    one('c.key/last-header-short-value', build_req(origin=NO, key='abc', version=False))
    one('c.key/last-header-empty-value', build_req(origin=NO, key='', version=False))
    one('c.key/trailing-space', build_req(origin=NO, key=KEY + ' '))
    one('c.key/key-in-x-header-only', build_req(origin=NO, keyline=False, pre=['X-Sec-WebSocket-Key: ' + KEY]))
    # stale-buffer probe: _hs is reused between connections and the key length check reads key[24] even when the value is shorter
    # than 24 bytes; after a good handshake _hs holds the 101 response text, whose CR/LF bytes sit at fixed offsets.
    hits = []
    for form in ('empty', 'abc'):
        for N in range(0, 70):
            s = dial(E.port); send(s, build_req(origin=NO)); k, d, _ = classify(s); s.close()   # primes _hs with the 101 response
            pre = 'GET / HTTP/1.1\r\nSec-WebSocket-Key:' + ' ' * N + ('abc' if form == 'abc' else '') + '\r\n\r\n'
            s = dial(E.port); send(s, pre.encode()); k, d, _ = classify(s, timeout=1.0); s.close()
            if k == '101': hits.append((form, N))
    E.case('c.key/short-key-last-header-after-primed-buffer sweep', 'PASS' if not hits else 'FAIL',
           ('no 101 for 140 probes (key value empty/"abc" preceded by 0..69 spaces, last header, after a good handshake)' if not hits else
            '101 returned for a request WITHOUT a valid key (form,leading-spaces)=%s: key[24] read stale bytes of the previous 101 response in _hs' % hits[:6]))
    E.stop()

def g_d(E):
    E.start(); good = build_req(origin=['Origin: http://localhost:8001']); evil = build_req(origin=['Origin: http://evil.com'])
    def pieces(name, req, cuts, gap, expect101):
        s = dial(E.port); prev = 0
        for c in cuts + [len(req)]:
            send(s, req[prev:c]); prev = c; time.sleep(gap)
        k, det, _ = classify(s); s.close()
        E.case(name, 'PASS' if (k == '101') == expect101 else 'FAIL', '%s %s (%d bytes in %d pieces)' % (k, det, len(req), len(cuts) + 1)); time.sleep(0.05)
    pieces('d.seg/1-byte-at-a-time-2ms', good, list(range(1, len(good))), 0.002, True)
    e = good.index(b'\r\n\r\n')
    pieces('d.seg/split-inside-CRLFCRLF[after CRLF CR]', good, [e + 3], 0.15, True)
    pieces('d.seg/split-inside-CRLFCRLF[after CRLF]', good, [e + 2], 0.15, True)
    pieces('d.seg/split-inside-CRLFCRLF[after first CR]', good, [e + 1], 0.15, True)
    o = good.index(b'Origin')
    pieces('d.seg/split-inside-Origin-name[Ori|gin]', good, [o + 3], 0.15, True)
    pieces('d.seg/split-inside-Origin-name[O|rigin]', good, [o + 1], 0.15, True)
    pieces('d.seg/split-before-Origin[\\r\\n|Origin]', good, [o], 0.15, True)
    pieces('d.seg/two-halves', good, [len(good) // 2], 0.15, True)
    pieces('d.seg/1-byte-at-a-time-2ms-EVIL-origin', evil, list(range(1, len(evil))), 0.002, False)
    pieces('d.seg/split-inside-Origin-name-EVIL', evil, [evil.index(b'Origin') + 3], 0.15, False)
    E.stop()

def g_e(E):
    E.start()
    for size in (900, 960, 990, 991, 992, 1000, 1023, 1024, 1025, 2000, 2014, 2015, 2016, 2017, 2047, 2048, 2049, 3000, 5000):
        s = dial(E.port); req = build_req(origin=['Origin: http://localhost'], pad_to=size); send(s, req); k, det, _ = classify(s, timeout=3.0); s.close()
        time.sleep(0.1)
        try: s = dial(E.port); send(s, build_req(origin=[])); k2, det2, _ = classify(s); s.close()
        except Exception as ex: k2, det2 = 'exc', str(ex)
        hung = k == 'held'
        E.case('e.size/%d' % size, 'FAIL' if hung or k2 != '101' else 'INFO', '%d-byte request -> %s (%s); next normal handshake -> %s' % (size, '101' if k == '101' else 'hang-up/reject' if k != 'held' else 'HELD', det, k2))
    E.stop()

def g_f(E):
    E.start()
    def one(name, req, key=KEY):
        s = dial(E.port); send(s, req); k, det, _ = classify(s, timeout=2.0, key=key); s.close(); time.sleep(0.1)
        s = dial(E.port); send(s, build_req(origin=[])); k2, d2, _ = classify(s); s.close()
        E.case(name, 'FAIL' if k2 != '101' else 'INFO', '%s %s; next normal handshake %s' % (k, det, k2))
    EV = 'Origin: http://evil.com'
    one('f.nul/key-then-[X-Pad with NUL]-then-EVIL-origin (origin after NUL)', build_req(origin=[], post=['X-Pad: a\0b', EV]))
    one('f.nul/EVIL-origin-then-NUL-header (origin before NUL)', build_req(origin=[EV], post=['X-Pad: a\0b']))
    one('f.nul/NUL-in-request-line-before-EVIL-origin', build_req(origin=[EV], path='/\0'))
    one('f.nul/NUL-before-key (key header after NUL, no origin)', build_req(origin=[], pre=['X-Pad: a\0b']))
    k2 = KEY[:10] + '\0' + KEY[11:]
    one('f.nul/NUL-inside-key-value', build_req(origin=[], key=k2), key=k2)
    one('f.nul/NUL-right-after-localhost-origin', build_req(origin=['Origin: http://localhost\0.evil.com']))
    one('f.nul/NUL-in-evil-origin-value', build_req(origin=['Origin: http://evil.com\0 http://localhost']))
    one('f.nul/NUL-after-localhost:80', build_req(origin=['Origin: http://localhost:80\0.evil.com']))
    E.stop()

C0 = b'\xc0'
def g_g(E):
    E.start()
    cases = []   # (name, frames bytes or list, expect 'close'|'open')
    hdr = lambda b0, b1, extra=b'': bytes([b0, b1]) + extra
    cases += [('unmasked-frame', b'\x82\x05\xc0\xc0\xc0\xc0\xc0', 'close'),
              ('64-bit-length-frame(len=127)', b'\x82\xff' + struct.pack('>Q', 5) + os.urandom(4) + b'\0' * 5, 'close'),
              ('close-empty', mframe(8, b''), 'close'),
              ('close-with-2-byte-code', mframe(8, struct.pack('>H', 1000)), 'close'),
              ('close-with-125-byte-payload', mframe(8, b'\x03\xe8' + b'r' * 123), 'close'),
              ('ping-0', mframe(9, b''), 'open'), ('ping-5', mframe(9, b'hello'), 'open'), ('ping-125', mframe(9, b'p' * 125), 'open'),
              ('ping-16bit-len(126 form, 300 bytes)', mframe(9, b'q' * 300, form=16), 'open'),
              ('pong-unsolicited', mframe(10, b'abc'), 'open'),
              ('binary-zero-length', mframe(2, b''), 'open'),
              ('binary-16bit-form-len0', mframe(2, b'', form=16), 'open'),
              ('binary-16bit-form-len5(5xC0)', mframe(2, C0 * 5, form=16), 'open'),
              ('text-frame(C0)', mframe(1, C0), 'open'),
              ('fragmented(FIN0 bin + cont + cont FIN)', mframe(2, C0, fin=False) + mframe(0, C0, fin=False) + mframe(0, C0), 'open'),
              ('fragmented with ping in the middle', mframe(2, C0, fin=False) + mframe(9, b'mid') + mframe(0, C0), 'open'),
              ('reserved-opcode-3-with-payload', mframe(3, b'reserved'), 'open'), ('reserved-opcode-0xB-with-payload', mframe(0xB, b'reserved'), 'open'),
              ('reserved-opcode-0xF-no-payload', mframe(0xF, b''), 'open'),
              ('RSV1-set', mframe(2, C0, b0extra=0x40), 'open'), ('RSV2+RSV3-set', mframe(2, C0, b0extra=0x30), 'open'),
              ('continuation-frame-without-start', mframe(0, C0), 'open')]
    for name, data, exp in cases:
        try:
            s = ws_connect(E.port); ok = send(s, data)
            if exp == 'close':
                st, got = closed_within(s, 3.0); ev = 'connection %s%s' % (st, ', %d bytes from device' % len(got) if got else '')
                E.case('g.frame/' + name, 'PASS' if st in ('eof', 'rst') else 'FAIL', ev + ' (expected hang-up)')
            else:
                st, got = closed_within(s, 0.4)
                if st != 'open': E.case('g.frame/' + name, 'FAIL', 'connection %s after the frame (expected to stay open)' % st)
                else:
                    pong = 'device sent %d unsolicited bytes %r' % (len(got), got[:20]) if got else 'no bytes returned (no pong)'
                    LEFT[id(s)] = LEFT.get(id(s), b'') + got; ok, det = probe(s)
                    E.case('g.frame/' + name, 'PASS' if ok else 'FAIL', 'stays open, %s; then valid HCI exchange: %s' % (pong, det))
            s.close()
        except Exception as ex: E.case('g.frame/' + name, 'FAIL', 'exception %r' % ex)
        time.sleep(0.1)
    E.stop()

def pre_frames():
    return b''.join(f for n, f, e in PRE_SET)
PRE_SET = [('p0', mframe(9, b''), 1), ('p1', mframe(9, b'hello'), 1), ('p2', mframe(9, b'p' * 125), 1), ('p3', mframe(9, b'q' * 300, form=16), 1), ('p4', mframe(10, b'abc'), 1),
           ('z0', mframe(2, b''), 1), ('z1', mframe(2, b'', form=16), 1), ('b5', mframe(2, C0 * 5, form=16), 1), ('t', mframe(1, C0), 1),
           ('frag', mframe(2, C0, fin=False) + mframe(9, b'mid') + mframe(0, C0, fin=False) + mframe(0, C0), 1), ('r3', mframe(3, b'reserved'), 1), ('rB', mframe(0xB, b'reserved'), 1),
           ('rsv1', mframe(2, C0, b0extra=0x40), 1), ('cont', mframe(0, C0), 1)]
def g_g_full(E):
    E.start(); ok, ev = E.transfer('--pre', pre_frames().hex(), label='%d stays-open frames (pings/zero-length/fragments/reserved/RSV) injected before the transfer, then full nrfutil transfer' % len(PRE_SET))
    E.case('g.full-after-injection', 'PASS' if ok else 'FAIL', ev); E.stop(expect=((0, 'complete'), 15))
def g_g_inter(E):
    E.start(); ok, ev = E.transfer('--interleave', label='pings/pongs/empty frames/16-bit-length frames/fragmented messages interleaved between data frames during a full transfer')
    E.case('g.full-interleaved', 'PASS' if ok else 'FAIL', ev); E.stop(expect=((0, 'complete'), 15))

def h_payload(kind):
    if kind == 'close+600': return mframe(8, b'') + b'\xa5' * 600, True
    if kind == 'unmasked+600': return b'\x82\x05abcde' + b'\xa5' * 600, True
    if kind == 'len127+600': return b'\x82\xff' + b'\xa5' * 600, True
    if kind == 'reject+600': return build_req(origin=['Origin: http://evil.com'], pad_to=256) + b'\xa5' * 596 + b'\r\n\r\n', False
    if kind == 'nonG+600': return b'Q' + b'\xa5' * 600, False
    if kind == 'oversize+600': return build_req(origin=['Origin: http://localhost'], pad_to=1100) + b'\xa5' * 600, False
    raise KeyError(kind)
def g_h(E, kind, lag):
    E.start('--discon-lag', lag); data, handshake = h_payload(kind)
    s = ws_connect(E.port) if handshake else dial(E.port)
    send(s, data); st, got = closed_within(s, 4.0); s.close(); time.sleep(0.3)
    first = E.problems(); alive = E.s.poll() is None
    stats = ''
    ev = 'lag=%d %s: connection %s%s; sim %s' % (lag, kind, st, ' (%d bytes from device: %r)' % (len(got), got[:30]) if got else '', 'alive' if alive else 'DIED rc=%s' % E.s.poll())
    if first: ev += '; PROBLEMS: ' + '; '.join(first)
    t = E.log()
    if 'AddressSanitizer' in t:
        m = re.search(r'ERROR: AddressSanitizer: [^\n]*', t); ev += '; ' + (m.group(0) if m else 'ASan')
        fr = [l.strip() for l in t.split('\n') if re.match(r'\s+#[0-3] ', l)]; ev += ' stack: ' + ' | '.join(re.sub(r'/\S*/', '', f) for f in fr[:3])
    E.lines.append(('FAIL' if first or not alive else 'PASS', 'h.%s.lag%d.after-garbage: %s' % (kind, lag, ev)))
    if alive:
        ok, ev2 = E.transfer(label='next connection: handshake + full DFU transfer')
        E.case('h.%s.lag%d.recovery' % (kind, lag), 'PASS' if ok else 'FAIL', ev2)
        E.stop(expect=((0, 'complete'), 15))
    else: E.stop(expect=((E.s.poll(), scen.summary(E.s).get('reason')), 1))

def g_i(E, which):
    if which == 'fin':
        E.start('--startup-ms', 60000) if False else E.start()
        s = dial(E.port); send(s, build_req(origin=[])[:100]); time.sleep(0.3); t0 = time.time(); s.shutdown(socket.SHUT_WR); s.close()
        s2 = dial(E.port, 5.0); tc = time.time() - t0; send(s2, build_req(origin=[])); k, det, _ = classify(s2); tt = time.time() - t0; s2.close()
        E.case('i.fin-after-half-handshake', 'PASS' if k == '101' and tc < 1.0 else 'FAIL', 'FIN after 100 bytes; new TCP connection accepted after %.0f ms, full handshake -> %s after %.0f ms' % (tc * 1000, k, tt * 1000))
        E.stop(); return
    E.start_args = None
    scen.SIM = E.simbin; E.s = E.c.sim('--startup-ms', 6000); scen.wait_log(E.s, r'eth_dfu_init\(\) -> 1', 8); E.expect_exit = True
    s = dial(E.port); t0 = time.time(); ping_ok = None
    if which == 'G-only': send(s, b'G')
    elif which == 'half-handshake': send(s, build_req(origin=[])[:100])
    elif which == 'handshake-silent' or which == 'handshake-ping500':
        send(s, build_req(origin=[])); k, det, _ = classify(s); assert k == '101', det
    end = None; npings = 0
    if which == 'handshake-ping500':
        while time.time() - t0 < 12:
            if not send(s, mframe(9, b'')): end = 'send-failed'; break
            npings += 1; s.settimeout(0.5)
            try:
                d = s.recv(100)
                if not d: end = 'eof'; break
            except socket.timeout: pass
            except OSError: end = 'rst'; break
        else: end = 'open'
    else:
        d, how = read_until(s, None, 12); end = 'open' if how == 'timeout' else how
    dt = time.time() - t0; src = scen.wait_exit(E.s, 8); sm = scen.summary(E.s); tf = scen.wall(E.s, r'startup timer fired')
    m = re.search(r'startup timer fired', E.log()); ev = 'client sees connection %s after %.2fs%s; sim rc=%s reason=%s (startup timeout 6000 ms; timer fired at sim t=%s)' % (end, dt, ', %d pings sent' % npings if npings else '', src, sm.get('reason'),
        (re.search(r't=\s*([\d.]+)[^\n]*startup timer fired', E.log()) or [0, '?'])[1])
    s.close()
    E.case('i.hold/' + which, 'PASS' if src == 10 and sm.get('reason') == 'timeout' and end in ('eof', 'rst') else 'FAIL', ev + ' (expected: dropped at the startup timeout, reason timeout)')
    E.stop(expect=((10, 'timeout'), 5))

def g_j(E):
    # The handshake is complete when the blank line has been received; whatever follows it in the same read is dropped. The device reads 64 bytes at a time, so
    # "the same read" is the 64-byte chunk that ends the request: bytes beyond it are taken as WebSocket frames.
    E.start(); frame = mframe(2, C0 * 5)
    def case(name, req, extra, expect, why):
        s = dial(E.port); send(s, req + extra); k, det, rest = classify(s, timeout=2.0); ex = ''; ok = None
        if k == '101':
            LEFT[id(s)] = rest; ok, d2 = probe(s); ex = '; connection usable afterwards: %s' % d2
        s.close(); time.sleep(0.1)
        if expect == 'usable': st = 'PASS' if k == '101' and ok else 'FAIL'
        else: st = 'INFO'
        E.case('j.pipelined/' + name, st, 'request(%d B)+%d extra bytes in one send -> %s %s%s (%s)' % (len(req), len(extra), k, det, ex, why))
    r = lambda n: build_req(origin=[], pad_to=n)       # n = 160: the blank line ends 32 bytes before the end of a 64-byte read
    case('160B+1', r(160), b'x', 'usable', 'extra byte in the same 64-byte read as the blank line: dropped')
    case('160B+CRLFCRLF', r(160), b'\r\n\r\n', 'usable', 'a second blank line in the dropped part must not matter')
    case('160B+masked-frame', r(160), frame, 'usable', 'a first WebSocket frame sent before the 101: dropped (11 bytes <= 32 bytes left in the 64-byte read)')
    case('160B+32', r(160), b'z' * 32, 'usable', 'exactly the rest of the 64-byte read')
    case('160B+second-request', r(160), build_req(origin=[])[:32], 'usable', 'start of another request: dropped')
    case('160B+33', r(160), b'z' * 33, 'info', 'one byte beyond the 64-byte read is taken as the start of a WebSocket frame')
    case('160B+ping106', r(160), mframe(9, b'p' * 100), 'info', 'a frame longer than the rest of the read: the first 32 bytes dropped, the rest parsed as frames from the middle')
    case('185B+masked-frame', r(185), frame, 'info', 'the frame straddles the 64-byte read boundary (7 bytes dropped, 4 parsed)')
    case('192B(aligned)+masked-frame', r(192), frame, 'usable', 'blank line ends exactly at a 64-byte boundary: the frame is read separately and parsed as a frame')
    case('unaligned+masked-frame', build_req(origin=[]), frame, 'info', 'whether the frame is dropped or parsed depends on where the 64-byte reads fall')
    # does the held connection recover (oversize -> hang up)? send more junk
    time.sleep(0.2); s = dial(E.port); send(s, build_req(origin=[])); k, det, _ = classify(s); s.close()
    E.case('j.pipelined/recovery', 'PASS' if k == '101' else 'FAIL', 'normal handshake afterwards -> %s' % k)
    E.stop()

def g_l(E):
    # handshake delivered in two segments cut at every byte boundary around the blank line, and in 1-byte segments across it
    E.start(); req = build_req(origin=['Origin: https://localhost:8443']); e = req.index(b'\r\n\r\n'); res = []
    def pieces(name, cuts, gap, expect101=True):
        s = dial(E.port); prev = 0
        for c in cuts + [len(req)]:
            send(s, req[prev:c]); prev = c; time.sleep(gap)
        k, det, _ = classify(s, timeout=2.0); s.close(); time.sleep(0.05)
        E.case(name, 'PASS' if (k == '101') == expect101 else 'FAIL', '%s %s (%d bytes in %d segments)' % (k, det, len(req), len(cuts) + 1))
    for cut in range(e - 6, e + 5):
        rel = cut - e; pieces('l.hs-boundary/2-segments-cut-at-blank-line%+d' % rel, [cut], 0.12)
    pieces('l.hs-boundary/1-byte-segments-from-blank-line-8-before-to-end', list(range(e - 8, len(req))), 0.03)
    pieces('l.hs-boundary/3-segments[CR|LF CR|LF]', [e + 1, e + 3], 0.12)
    pieces('l.hs-boundary/4-segments[CRLF|CRLF split in 1s]', [e + 1, e + 2, e + 3], 0.12)
    pieces('l.hs-boundary/first-segment-3-bytes', [3], 0.12)
    pieces('l.hs-boundary/first-segment-2-then-1', [2, 3], 0.12)
    # a request whose blank line never comes (truncated by 1..4 bytes), then silence: must be hung up by the idle limit, not accepted
    for cut in (1, 2, 3, 4):
        s = dial(E.port); send(s, req[:len(req) - cut]); k, det, _ = classify(s, timeout=1.0); s.close(); time.sleep(0.05)
        E.case('l.hs-boundary/truncated-by-%d' % cut, 'PASS' if k == 'held' else 'FAIL', 'request without its last %d byte(s): %s (must not be answered)' % (cut, k))
    # a stale blank line from the previous connection's data must not complete a new, short request
    s = dial(E.port); send(s, build_req(origin=[])); classify(s); s.close(); time.sleep(0.1)
    s = dial(E.port); send(s, b'GET / HTTP/1.1\r\nSec-WebSocket-Key: ' + KEY.encode()); k, det, _ = classify(s, timeout=1.0); s.close()
    E.case('l.hs-boundary/no-stale-completion', 'PASS' if k == 'held' else 'FAIL', 'partial request after a completed handshake: %s (must not be answered)' % k)
    time.sleep(0.2); s = dial(E.port); send(s, build_req(origin=[])); k, det, _ = classify(s); s.close()
    E.case('l.hs-boundary/recovery', 'PASS' if k == '101' else 'FAIL', 'normal handshake afterwards -> %s' % k)
    E.stop()

def g_k(E):
    E.start(); r = random.Random(99); good = build_req(origin=['Origin: http://localhost:8001'])
    def junk(n): return bytes(r.getrandbits(8) for _ in range(n))
    kinds = []
    def hsconn(): return ws_connect(E.port)
    def rst(s): s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0)); s.close()
    def k_evil(): s = dial(E.port); send(s, build_req(origin=['Origin: http://evil.com'])); classify(s, 1.0); s.close()
    def k_nokey(): s = dial(E.port); send(s, build_req(origin=[], keyline=False)); classify(s, 1.0); s.close()
    def k_shortkey(): s = dial(E.port); send(s, build_req(origin=[], key='abc')); classify(s, 1.0); s.close()
    def k_half_fin(): s = dial(E.port); send(s, good[:r.randint(1, len(good) - 1)]); time.sleep(0.1); s.close()
    def k_half_rst(): s = dial(E.port); send(s, good[:r.randint(1, len(good) - 1)]); time.sleep(0.1); rst(s)
    def k_G(): s = dial(E.port); send(s, b'G'); time.sleep(0.1); s.close()
    def k_nonG(): s = dial(E.port); send(s, b'Q' + junk(200)); closed_within(s, 1.0); s.close()
    def k_oversize(): s = dial(E.port); send(s, build_req(origin=[], pad_to=3000)); closed_within(s, 1.0); s.close()
    def k_unmasked(): s = hsconn(); send(s, b'\x82\x03abc'); closed_within(s, 1.0); s.close()
    def k_close(): s = hsconn(); send(s, mframe(8, b'\x03\xe8')); closed_within(s, 1.0); s.close()
    def k_len64(): s = hsconn(); send(s, b'\x82\xff' + struct.pack('>Q', 9) + junk(20)); closed_within(s, 1.0); s.close()
    def k_midframe_close(): s = hsconn(); f = mframe(2, junk(200)); send(s, f[:100]); time.sleep(0.1); s.close()   # closed in the middle of a ws frame payload
    def k_midmask_rst(): s = hsconn(); f = mframe(2, junk(20)); send(s, f[:4]); time.sleep(0.1); rst(s)              # in the middle of the mask
    def k_partial_slip(): s = hsconn(); send(s, mframe(2, b'\x55' * 100)); time.sleep(0.1); s.close()                 # SLIP bytes without a delimiter, then close
    def k_partial_slip2(): s = hsconn(); send(s, mframe(2, b'\xc0' + b'\x55' * 100)); time.sleep(0.1); rst(s)        # start of a SLIP frame, then reset
    def k_slip_garbage(): s = dial(E.port); send(s, b'\xc0' + junk(300)); time.sleep(0.2); s.close()
    def k_slip_garbage_ws(): s = hsconn(); send(s, mframe(2, b'\xc0' + junk(100))); time.sleep(0.2); s.close()
    def k_ping_flood(): s = hsconn(); send(s, b''.join(mframe(9, b'x' * 100) for _ in range(30))); time.sleep(0.3); s.close()
    def k_idle_conn(): s = hsconn(); time.sleep(0.2); s.close()
    def k_hs_then_hs(): s = hsconn(); send(s, good); closed_within(s, 0.3); s.close()    # a second HTTP request inside the WS stream
    ks = [k_evil, k_nokey, k_shortkey, k_half_fin, k_half_rst, k_G, k_nonG, k_oversize, k_unmasked, k_close, k_len64, k_midframe_close, k_midmask_rst, k_partial_slip, k_partial_slip2,
          k_slip_garbage, k_slip_garbage_ws, k_ping_flood, k_idle_conn, k_hs_then_hs]
    order = [ks[i % len(ks)] for i in range(30)]; r.shuffle(order); errs = []
    for i, f in enumerate(order):
        try: f(); time.sleep(0.12)
        except Exception as ex: errs.append('%s: %r' % (f.__name__, ex))
        pr = E.problems()
        if pr: errs.append('after #%d %s: %s' % (i, f.__name__, pr))
    E.case('k.reuse/30-abort-sequence', 'PASS' if not errs else 'FAIL', '30 aborted/rejected connections (%s) -> %s' % (','.join(sorted({f.__name__[2:] for f in order})), 'no error, sim healthy' if not errs else errs[:3]))
    ok, ev = E.transfer(label='then full WS DFU transfer')
    E.case('k.reuse/transfer-after', 'PASS' if ok else 'FAIL', ev); E.stop(expect=((0, 'complete'), 15))

# ------------------------------------------------------------------ driver
GROUPS = [('a', 'a.accept', g_a), ('b', 'b.origin', g_b), ('c', 'c.key', g_c), ('d', 'd.segmentation', g_d), ('e', 'e.size', g_e), ('f', 'f.nul', g_f), ('g', 'g.frames', g_g),
          ('g', 'g.full-injected', g_g_full), ('g', 'g.full-interleaved', g_g_inter)]
for kind in ('close+600', 'unmasked+600', 'reject+600', 'nonG+600'):
    for lag in (3, 20, 200): GROUPS.append(('h', 'h.%s.lag%d' % (kind, lag), (lambda k, l: lambda E: g_h(E, k, l))(kind, lag)))
for kind in ('len127+600', 'oversize+600'): GROUPS.append(('h', 'h.%s.lag200' % kind, (lambda k: lambda E: g_h(E, k, 200))(kind)))
GROUPS += [('i', 'i.hold-G-only', lambda E: g_i(E, 'G-only')), ('i', 'i.hold-half-handshake', lambda E: g_i(E, 'half-handshake')), ('i', 'i.hold-handshake-silent', lambda E: g_i(E, 'handshake-silent')),
           ('i', 'i.hold-handshake-ping500', lambda E: g_i(E, 'handshake-ping500')), ('i', 'i.fin', lambda E: g_i(E, 'fin')), ('j', 'j.pipelined', g_j), ('k', 'k.reuse', g_k), ('l', 'l.hs-boundary', g_l)]

def run_group(idx, letter, name, fn, simbin):
    E = Env(name, idx, simbin, None); t = time.time()
    try:
        scen.RUN = RUN; fn(E)
    except Exception as ex:
        E.lines.append(('FAIL', '%s.harness-exception: %s' % (name, traceback.format_exc().replace('\n', ' | ')[-500:])))
        try: E.stop()
        except Exception: pass
    finally: E.c.cleanup()
    return E.lines, time.time() - t

if __name__ == '__main__':
    a = sys.argv[1:]; simbin = HERE + '/build/sim'; j = 6; filt = []
    while a:
        x = a.pop(0)
        if x == '--sim': simbin = os.path.abspath(a.pop(0))
        elif x == '-j': j = int(a.pop(0))
        elif x == '--run-dir': RUN = os.path.abspath(a.pop(0))
        elif x == '--list': print('\n'.join(g[1] for g in GROUPS)); sys.exit(0)
        else: filt.append(x)
    scen.RUN = RUN; os.makedirs(RUN, exist_ok=True)
    sel = [(i, g) for i, g in enumerate(GROUPS) if not filt or any((f == g[0]) if len(f) == 1 else (f in g[1]) for f in filt)]
    srcs = sorted(glob.glob(HERE + '/build/eth_dfu_patched.c'))
    print('# sim binary: %s; compiled eth_dfu source md5 %s; groups: %d; logs: %s/<group>/' % (simbin, hashlib.md5(open(srcs[0], 'rb').read()).hexdigest() if srcs else '?', len(sel), RUN), flush=True)
    nfail = 0
    with cf.ThreadPoolExecutor(j) as ex:
        for lines, dt in ex.map(lambda ig: run_group(ig[0], ig[1][0], ig[1][1], ig[1][2], simbin), sel):
            for st, ev in lines:
                print('%s %s' % (st, ev), flush=True); nfail += st == 'FAIL'
    print('# %d FAIL' % nfail, flush=True); sys.exit(1 if nfail else 0)
