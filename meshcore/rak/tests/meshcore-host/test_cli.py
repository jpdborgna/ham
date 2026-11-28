#!/usr/bin/env python3
"""Black-box tests for EthernetCLI.h (telnet :8123, WebSocket :8124) running in clihost-asan
(see clihost.cpp). Each case gets a freshly started server process. Stdlib only.
Run through run.sh, which builds the binaries and sets CLIHOST_BIN_DIR / CLIHOST_OTA."""
import base64, hashlib, os, random, re, signal, socket, struct, subprocess, sys, threading, time

HERE = os.environ.get("CLIHOST_BIN_DIR") or os.path.dirname(os.path.abspath(__file__))
OTA = os.environ.get("CLIHOST_OTA") == "1"   # sources include "eth.ota" (EthernetDfu.h)
TEL, WSP = 8123, 8124
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
BANNER = b"MeshCore CLI\r\n"
SCALE = 2.0                      # WS_TEST_MILLIS_SCALE: 5 s handshake timeout ~ 2.5 s real
HS_TIMEOUT_REAL = 5.0 / SCALE
SAN_RE = re.compile(r"AddressSanitizer|UndefinedBehaviorSanitizer|runtime error:|LeakSanitizer|SUMMARY:")

# ---------------------------------------------------------------- server process
class Server:
    def __init__(self, binary, extra_env=None):
        self.binary, self.lines, self.lock = binary, [], threading.Lock()
        env = dict(os.environ, WS_TEST_MILLIS_SCALE=str(SCALE), ASAN_OPTIONS="detect_leaks=0:abort_on_error=0",
                   UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=1")
        env.update(extra_env or {})
        self.p = subprocess.Popen([os.path.join(HERE, binary)], stderr=subprocess.PIPE, env=env)
        self.t = threading.Thread(target=self._rd, daemon=True); self.t.start()
        end = time.time() + 5
        while time.time() < end and not self.has("WebSocket on port"):
            time.sleep(0.01)
        time.sleep(0.05)
    def _rd(self):
        for raw in self.p.stderr:
            with self.lock: self.lines.append(raw.decode("latin1").rstrip("\n"))
    def has(self, s):
        with self.lock: return any(s in l for l in self.lines)
    def alive(self): return self.p.poll() is None
    def stats(self):
        with self.lock: n = len(self.lines)
        self.p.send_signal(signal.SIGUSR1)
        end = time.time() + 2
        while time.time() < end:
            with self.lock:
                for l in self.lines[n:]:
                    if l.startswith("STATS "):
                        d = dict(kv.split("=", 1) for kv in l[6:].split())
                        return {k: (int(v) if v.isdigit() else v) for k, v in d.items()}
            time.sleep(0.01)
        raise AssertionError("no STATS line from server")
    def san_lines(self):
        with self.lock: return [l for l in self.lines if SAN_RE.search(l)]
    def kill(self):
        if self.alive():
            self.p.terminate()
            try: self.p.wait(2)
            except subprocess.TimeoutExpired: self.p.kill(); self.p.wait()
        self.t.join(1)

REFUSED = [0]; STALE = [0]
# ---------------------------------------------------------------- raw connection helper
class Conn:
    def __init__(self, port):
        # The chip refuses SYNs in the window between a listener slot turning into a client
        # and the next accept() re-listening; retry briefly (counted, reported at the end).
        end = time.time() + 1.0
        while True:
            try: self.s = socket.create_connection(("127.0.0.1", port), 3); break
            except ConnectionRefusedError:
                REFUSED[0] += 1
                if time.time() > end: raise
                time.sleep(0.002)
        self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buf = bytearray(); self.eof = False
    def send(self, b): self.s.sendall(b)
    def pump(self, t=0.2):
        """read whatever arrives within t seconds (stops early on EOF)"""
        end = time.time() + t
        while not self.eof:
            rem = end - time.time()
            if rem <= 0: break
            self.s.settimeout(rem)
            try:
                d = self.s.recv(65536)
                if not d: self.eof = True
                else: self.buf += d
            except socket.timeout: break
            except OSError: self.eof = True
    def until(self, pred, t=3.0):
        end = time.time() + t
        while time.time() < end and not pred(self.buf):
            if self.eof: break
            self.pump(min(0.05, max(0.0, end - time.time())))
        return pred(self.buf)
    def wait_closed(self, t=3.0):
        end = time.time() + t
        while not self.eof and time.time() < end: self.pump(0.05)
        return self.eof
    def close(self, rst=False):
        try:
            if rst: self.s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.s.close()
        except OSError: pass

def check(cond, msg, observed=None):
    if not cond:
        raise AssertionError(msg + ("" if observed is None else "\n      observed: %r" % (bytes(observed) if isinstance(observed, bytearray) else observed,)))

# ---------------------------------------------------------------- WebSocket client
def mkframe(op, payload=b"", fin=True, mask=True, rsv=0, lenmode=None, rawlen=None):
    b0 = (0x80 if fin else 0) | (rsv << 4) | op
    n = len(payload)
    lm = lenmode or ("7" if n < 126 else "16" if n < 65536 else "64")
    mbit = 0x80 if mask else 0
    if rawlen is not None: hdr = bytes([b0, mbit | 127]) + rawlen
    elif lm == "7": hdr = bytes([b0, mbit | n])
    elif lm == "16": hdr = bytes([b0, mbit | 126]) + struct.pack(">H", n)
    else: hdr = bytes([b0, mbit | 127]) + struct.pack(">Q", n)
    if mask:
        key = os.urandom(4)
        return hdr + key + bytes(c ^ key[i % 4] for i, c in enumerate(payload))
    return hdr + payload

def mkreq(origin=None, key=None, method="GET", version="13", upgrade="websocket", drop=(), names=None, extra=""):
    key = key if key is not None else base64.b64encode(os.urandom(16)).decode()
    n = {"key": "Sec-WebSocket-Key", "upgrade": "Upgrade", "origin": "Origin"}
    n.update(names or {})
    h = [f"{method} / HTTP/1.1", "Host: 127.0.0.1:8124"]
    if "upgrade" not in drop: h.append(f"{n['upgrade']}: {upgrade}")
    h.append("Connection: Upgrade")
    if "key" not in drop: h.append(f"{n['key']}: {key}")
    h.append(f"Sec-WebSocket-Version: {version}")
    if origin is not None: h.append(f"{n['origin']}: {origin}")
    return ("\r\n".join(h) + "\r\n" + extra + "\r\n").encode(), key

class WS(Conn):
    """Conn with HTTP upgrade + server-frame parser (server frames must be unmasked)."""
    def __init__(self): super().__init__(WSP); self.http = None; self.data = bytearray(); self.ctrl = []; self.rest = bytearray(); self.bad = None
    def handshake(self, **kw):
        req, key = mkreq(**kw); self.send(req); self.key = key
        return self.read_http()
    def read_http(self, t=3.0):
        self.until(lambda b: b"\r\n\r\n" in b, t)
        i = self.buf.find(b"\r\n\r\n")
        if i < 0: self.http = bytes(self.buf); return self.http
        self.http = bytes(self.buf[:i + 4]); self.rest = bytearray(self.buf[i + 4:]); self.buf = bytearray()
        return self.http
    def status(self): return int(self.http.split(b" ", 2)[1]) if self.http and self.http.startswith(b"HTTP/") else None
    def open_ok(self, **kw):
        h = self.handshake(**kw)
        check(self.status() == 101, "expected 101", h)
        exp = base64.b64encode(hashlib.sha1((self.key + GUID).encode()).digest()).decode().encode()
        m = re.search(rb"(?im)^Sec-WebSocket-Accept:\s*(\S+)\r$", h)
        check(m and m.group(1) == exp, "bad Sec-WebSocket-Accept (want %r)" % exp, h)
        self.expect_banner(); return self
    def frames(self, t=0.2):
        """pump and parse; returns when t elapsed. data frames -> self.data, others -> self.ctrl"""
        self.buf = self.rest + self.buf; self.rest = bytearray()
        self.pump(t); self.buf = self.rest + self.buf if self.rest else self.buf
        b = self.buf
        while len(b) >= 2:
            fin, op, ln, hl = b[0] >> 7, b[0] & 15, b[1] & 0x7f, 2
            if b[1] & 0x80: self.bad = "server frame masked"
            if ln == 126:
                if len(b) < 4: break
                ln, hl = struct.unpack(">H", b[2:4])[0], 4
            elif ln == 127:
                if len(b) < 10: break
                ln, hl = struct.unpack(">Q", b[2:10])[0], 10
            if len(b) < hl + ln: break
            pl = bytes(b[hl:hl + ln]); del b[:hl + ln]
            if op in (1, 2): self.data += pl
            else: self.ctrl.append((op, pl))
        return self
    def wait_data(self, want, t=3.0, extra=0.15):
        end = time.time() + t
        while time.time() < end and want not in self.data and not self.eof: self.frames(0.05)
        if extra: self.frames(extra)
        return bytes(self.data)
    def expect_banner(self):
        d = self.wait_data(BANNER, extra=0.05)
        check(d == BANNER, "banner mismatch", d); self.data.clear()
    def cmd(self, c, **kw):
        self.send(mkframe(2, c.encode() + b"\r", **kw)); return self
    def expect_reply(self, c, t=3.0):
        want = b"\r\n  -> got[" + c.encode() + b"]\r\n"
        d = self.wait_data(want, t); check(d == want, "reply mismatch (want %r)" % want, d); self.data.clear()
    def roundtrip(self, c): self.cmd(c); self.expect_reply(c)
    def expect_close_frame(self, code, t=3.0):
        end = time.time() + t
        while time.time() < end and not any(o == 8 for o, _ in self.ctrl) and not self.eof: self.frames(0.05)
        cl = [p for o, p in self.ctrl if o == 8]
        check(cl, "no close frame", (self.ctrl, bytes(self.data), bytes(self.buf)))
        want = struct.pack(">H", code) if code is not None else b""
        check(cl[0] == want, "close payload mismatch (want %r)" % want, self.ctrl)
        check(self.wait_closed(3.0), "TCP not closed after close frame", self.ctrl)

class Tel(Conn):
    def __init__(self, banner=True):
        super().__init__(TEL)
        if banner:
            check(self.until(lambda b: b == BANNER or len(b) >= len(BANNER)), "no telnet banner", self.buf)
            check(bytes(self.buf) == BANNER, "telnet banner mismatch", self.buf); self.buf.clear()
    def roundtrip(self, c):
        self.send(c.encode() + b"\r"); self.expect_reply(c)
    def expect_reply(self, c, t=3.0):
        want = b"\r\n  -> got[" + c.encode() + b"]\r\n"
        self.until(lambda b: len(b) >= len(want), t); self.pump(0.15)
        check(bytes(self.buf) == want, "reply mismatch (want %r)" % want, self.buf); self.buf.clear()

def closed(c, t=3.0):
    """session was dropped: EOF/RST (WS: after optional frames)"""
    if isinstance(c, WS):
        end = time.time() + t
        while time.time() < end and not c.eof: c.frames(0.05)
        return c.eof
    return c.wait_closed(t)

def reply_for(cmd, bufsz=160):
    s = "got[%s]" % cmd
    return b"\r\n  -> " + s[:159].encode() + b"\r\n"

# ---------------------------------------------------------------- cases
CASES = []
def case(name, binary="clihost-asan", env=None, ota=False):
    """env: extra environment for the server; ota: only for sources with eth.ota"""
    def deco(f):
        if OTA or not ota: CASES.append((name, binary, f, env))
        return f
    return deco

@case("01 handshake valid, no Origin")
def _():
    w = WS().open_ok(); w.roundtrip("ver")

@case("02 handshake allowed origins")
def _():
    for o in ["http://localhost:8000", "http://127.0.0.1", "https://localhost", "http://[::1]:5173"]:
        w = WS()
        try: w.open_ok(origin=o)
        except AssertionError as e: raise AssertionError("origin %s: %s" % (o, e))
        w.close()

@case("03 handshake rejected origins -> 403 + close")
def _():
    bad = ["https://evil.com", "http://localhost.evil.com", "http://127.0.0.1.evil.com", "http://localhostx",
           "null", "ftp://localhost", "", "http://localhost." + "a" * 283]
    fails = []
    for o in bad:
        w = WS(); h = w.handshake(origin=o)
        ok = w.status() == 403 and w.wait_closed(3)
        if not ok: fails.append((o[:40] + ("...(%d)" % len(o) if len(o) > 40 else ""), h, bytes(w.rest)))
        w.close()
    check(not fails, "origin(s) not rejected with 403+close", fails)

@case("04 handshake malformed -> 400/426")
def _():
    fails = []
    variants = {"no Upgrade": dict(drop=("upgrade",)), "no key": dict(drop=("key",)), "60-char key": dict(key="A" * 60),
                "POST": dict(method="POST")}
    for n, kw in variants.items():
        w = WS(); h = w.handshake(**kw)
        if w.status() != 400: fails.append((n, h))
        w.close()
    w = WS(); h = w.handshake(version="8")
    if w.status() != 426 or not re.search(rb"(?i)Sec-WebSocket-Version:\s*13\r\n", h): fails.append(("version 8", h))
    check(not fails, "wrong response", fails)

@case("05 header names in odd case")
def _():
    w = WS().open_ok(names={"key": "sec-websocket-key", "upgrade": "UPGRADE"}, upgrade="WebSocket"); w.roundtrip("ver"); w.close()
    w = WS(); h = w.handshake(origin="https://evil.com", names={"origin": "ORIGIN"})
    check(w.status() == 403, "ORIGIN: not enforced", h)
    w = WS().open_ok(origin="http://localhost:1", names={"origin": "ORIGIN", "key": "SEC-WEBSOCKET-KEY"})

@case("06a oversize request without terminator -> 431/closed")
def _():
    w = WS(); w.send(b"GET / HTTP/1.1\r\nX-Pad: " + b"a" * 1976)
    w.wait_closed(3); h = bytes(w.buf)
    check(w.eof, "connection not closed", h)
    check(h.startswith(b"HTTP/1.1 431"), "expected 431 response", h)
    WS().open_ok().roundtrip("ver")

@case("06b handshake one byte at a time")
def _():
    req, key = mkreq(origin="http://localhost:8000"); w = WS(); w.key = key
    check(len(req) * 0.002 < HS_TIMEOUT_REAL * 0.6, "test problem: request too long for timeout")
    for b in req: w.send(bytes([b])); time.sleep(0.002)
    w.read_http(); check(w.status() == 101, "expected 101", w.http); w.expect_banner(); w.roundtrip("ver")

@case("06c stalled handshake closed after ~5 s")
def _():
    w = WS(); w.send(b"GET / HTTP/1.1\r\nHost: x\r\n")
    t0 = time.time(); ok = w.wait_closed(HS_TIMEOUT_REAL + 2.5)
    check(ok, "stalled handshake not closed within %.1fs (real; scale %g)" % (time.time() - t0, SCALE), w.buf)
    check(time.time() - t0 > HS_TIMEOUT_REAL * 0.6, "closed suspiciously early (%.2fs)" % (time.time() - t0), w.buf)

@case("07 handshake + frame in same send -> 400")
def _():
    req, _k = mkreq(); w = WS(); w.send(req + mkframe(2, b"ver\r")); w.read_http(); w.wait_closed(2)
    check(w.status() == 400, "expected 400", (w.http, bytes(w.buf)))
    check(b"got[" not in w.http + bytes(w.buf), "command executed", w.buf)

@case("08 plain HTTP GET -> 400, nothing executed")
def _():
    w = WS(); w.send(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"); w.read_http(); w.wait_closed(2)
    check(w.status() == 400, "expected 400", (w.http, bytes(w.buf)))
    check(b"got[" not in w.http + bytes(w.buf), "request was executed as CLI", w.buf)
    t = Tel(); t.roundtrip("after")

@case("09a binary frame / text frame")
def _():
    w = WS().open_ok(); w.roundtrip("ver"); w.send(mkframe(1, b"txt\r")); w.expect_reply("txt")

@case("09b 16-bit and 64-bit length encodings")
def _():
    w = WS().open_ok(); c = "ver" + " " * 127   # 130 chars
    w.send(mkframe(2, c.encode() + b"\r")); w.expect_reply(c)
    w.send(mkframe(2, b"ab\r", lenmode="16")); w.expect_reply("ab")
    w.send(mkframe(2, b"cd\r", lenmode="64")); w.expect_reply("cd")

@case("10a fragmented message with interleaved pings")
def _():
    w = WS().open_ok()
    w.send(mkframe(2, b"v", fin=False)); w.send(mkframe(9, b"hello")); time.sleep(0.05)
    w.send(mkframe(0, b"e", fin=False)); w.send(mkframe(9, b"world")); time.sleep(0.05)
    w.send(mkframe(0, b"r\r", fin=True))
    w.expect_reply("ver")
    check([p for o, p in w.ctrl if o == 10] == [b"hello", b"world"] and not [1 for o, _ in w.ctrl if o != 10], "pong payloads", w.ctrl)

@case("10b frame header delivered byte by byte")
def _():
    w = WS().open_ok()
    for b in mkframe(2, b"ver\r"): w.send(bytes([b])); time.sleep(0.01)
    w.expect_reply("ver")

@case("11a several commands in one frame / several frames in one send / CRLF")
def _():
    w = WS().open_ok(); R = lambda c: b"\r\n  -> got[" + c + b"]\r\n"
    w.send(mkframe(2, b"a\rb\rc\r")); d = w.wait_data(R(b"a") + R(b"b") + R(b"c"))
    check(d == R(b"a") + R(b"b") + R(b"c"), "single-frame multi-cmd", d); w.data.clear()
    w.send(mkframe(2, b"d\r") + mkframe(2, b"e\r") + mkframe(1, b"f\r")); d = w.wait_data(R(b"d") + R(b"e") + R(b"f"))
    check(d == R(b"d") + R(b"e") + R(b"f"), "back-to-back frames", d); w.data.clear()
    w.send(mkframe(2, b"g\r\nh\r\n")); d = w.wait_data(R(b"g") + R(b"h"))
    check(d == R(b"g") + R(b"h"), "CRLF endings", d)

@case("11b CRLF over telnet")
def _():
    t = Tel(); t.send(b"g\r\nh\r\n"); R = lambda c: b"\r\n  -> got[" + c + b"]\r\n"
    t.until(lambda b: len(b) >= 2 * len(R(b"g"))); t.pump(0.15)
    check(bytes(t.buf) == R(b"g") + R(b"h"), "CRLF over telnet", t.buf)

@case("12 ping 0 / 125 bytes, unsolicited pong")
def _():
    w = WS().open_ok(); p = bytes(range(125))
    w.send(mkframe(9, b"")); w.send(mkframe(9, p)); w.frames(0.3)
    check(w.ctrl == [(10, b""), (10, p)], "pongs", w.ctrl)
    w.send(mkframe(10, b"unsolicited")); w.frames(0.2); check(len(w.ctrl) == 2 and not w.data and not w.eof, "pong not ignored", (w.ctrl, w.data, w.eof))
    w.roundtrip("ver")

@case("13a close frame code 1000 echoed")
def _():
    w = WS().open_ok(); w.send(mkframe(8, struct.pack(">H", 1000))); w.expect_close_frame(1000)

@case("13b empty close echoed")
def _():
    w = WS().open_ok(); w.send(mkframe(8, b"")); w.expect_close_frame(None)

ERR_LONG = b"\r\n  -> ERR: line too long\r\n"

def send_lines(c, kind, data, last, t=3.0):
    """send raw line data, wait for the reply to the last line, return everything received"""
    if kind == "ws": c.send(mkframe(2, data)); return c.wait_data(last, t)
    c.send(data); c.until(lambda b: last in b, t); c.pump(0.2); return bytes(c.buf)

def overlong_check(kind, bufsz):
    """a line that doesn't fit is answered with an error and never run, not even truncated"""
    mk = lambda: WS().open_ok() if kind == "ws" else Tel()
    fits = "B" * (bufsz - 1)                                    # longest line that fits: runs whole
    d = send_lines(mk(), kind, fits.encode() + b"\r" + b"ver1\r", b"got[ver1]")
    check(d == reply_for(fits) + reply_for("ver1"), "line of bufsz-1 chars must run", d)
    for n in (bufsz, bufsz + 1, 400):
        d = send_lines(mk(), kind, b"A" * n + b"\r" + b"ver2\r", b"got[ver2]")
        check(d == ERR_LONG + reply_for("ver2"), "%d-char line: want one error, then ver2" % n, d)
    # a real command followed by junk must not run as the command
    d = send_lines(mk(), kind, b"eth.status" + b" " * 300 + b"x\r\n" + b"ver3\r\n", b"got[ver3]")
    check(d == ERR_LONG + reply_for("ver3"), "over-long line starting with a command", d)

for _bin, _n in (("clihost-asan", 160), ("clihost-asan152", 152)):
    for _kind in ("ws", "telnet"):
        def _mk(kind=_kind, n=_n):
            def f(): overlong_check(kind, n)
            return f
        CASES.append(("14 over-long line refused, CMD_BUF=%d via %s" % (_n, _kind), _bin, _mk(), None))

@case("14c 5000-byte line without CR, then \\rok\\r")
def _():
    w = WS().open_ok()
    for _ in range(10): w.send(mkframe(2, b"B" * 500)); time.sleep(0.01)
    w.send(mkframe(2, b"\rok\r")); d = w.wait_data(b"got[ok]", 5)
    check(d == ERR_LONG + reply_for("ok") and not w.eof, "want one error for the long line, then ok", d)

PROTO = {
    "unmasked frame": mkframe(2, b"ver\r", mask=False),
    "RSV1 set": mkframe(2, b"ver\r", rsv=4),
    "reserved opcode 0x3": mkframe(3, b"x"),
    "reserved opcode 0xB": mkframe(11, b"x"),
    "ping FIN=0": mkframe(9, b"x", fin=False),
    "ping 126-byte payload": mkframe(9, b"p" * 126),
    "continuation without message": mkframe(0, b"x"),
    "new binary frame during fragmented msg": mkframe(2, b"ab", fin=False) + mkframe(2, b"cd\r"),
    "64-bit length top bit set": mkframe(2, b"", rawlen=struct.pack(">Q", 0x8000000000000010)) + os.urandom(4),
}
for _n, _fr in PROTO.items():
    def _mk(fr=_fr):
        def f(): w = WS().open_ok(); w.send(fr); w.expect_close_frame(1002)
        return f
    CASES.append(("15 protocol error: " + _n, "clihost-asan", _mk(), None))

@case("16 fuzz (seeded, 300 iterations)")
def _():
    rnd = random.Random(0xC0FFEE); fails = []
    for i in range(300):
        mode = rnd.choice(["pre", "pre_hs", "post", "post_frames"])
        try:
            c = WS()
            if mode == "pre": c.send(bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 400))))
            elif mode == "pre_hs":
                req, _k = mkreq(origin=rnd.choice([None, "http://localhost", "x"])); k = rnd.randint(1, len(req))
                c.send(req[:k] + bytes(rnd.getrandbits(8) for _ in range(rnd.randint(0, 100))))
            else:
                c.handshake(); c.pump(0.03)
                if mode == "post": c.send(bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 600))))
                else:
                    for _ in range(rnd.randint(1, 6)):
                        pl = bytes(rnd.getrandbits(8) for _ in range(rnd.choice([0, 1, 5, 100, 130])))
                        c.send(mkframe(rnd.choice([0, 1, 2, 8, 9, 10, 3, 15]), pl, fin=rnd.random() < .7, mask=rnd.random() < .85,
                                       rsv=rnd.choice([0, 0, 0, 1, 4]), lenmode=rnd.choice([None, "16", "64"])))
            c.pump(rnd.choice([0, 0.01, 0.03]))
            c.close(rst=rnd.random() < 0.5)
        except OSError: pass  # server may legitimately close mid-garbage (1002/400); health check below still runs
        v = None; time.sleep(0.005)  # let the server loop re-listen (mock resets backlog-queued connects; the chip would refuse the SYN)
        try:
            v = WS().open_ok(); v.roundtrip("fz%d" % i); v.close()
        except (AssertionError, OSError) as e:
            fails.append((i, mode, str(e).replace("\n", " ")[:200]))
            if len(fails) >= 5: break
    check(not fails, "server not healthy after fuzz iteration(s)", fails)

@case("17 telnet banner + command")
def _():
    Tel().roundtrip("ver")

@case("18 newest session wins")
def _():
    a = Tel(); b = WS().open_ok()
    check(closed(a), "A (telnet) not closed when WS B took over", a.buf); b.roundtrip("b1")
    c = Tel(); check(closed(b), "B (ws) not closed when telnet C took over", (b.ctrl, bytes(b.data))); c.roundtrip("c1")
    d = WS().open_ok(); check(closed(c), "C (telnet) not closed when WS D took over"); d.roundtrip("d1")
    e = WS().open_ok(); check(closed(d), "D (ws) not closed when WS E took over", (d.ctrl, bytes(d.data))); e.roundtrip("e1")

def make_active(kind): return Tel() if kind == "telnet" else WS().open_ok()

for _kind in ("telnet", "ws"):
    def _mk(kind=_kind):
        def f():
            a = make_active(kind); a.roundtrip("a0")
            x = Conn(WSP)                       # (a) idle raw TCP to the ws port
            a.roundtrip("a1")
            time.sleep(0.2); a.roundtrip("a2")
            y = WS(); h = y.handshake(origin="https://evil.com")   # (b) rejected handshake
            check(y.status() == 403, "expected 403 for evil origin", h); y.wait_closed(2)
            check(not closed(a, 0.3), "active session %s was dropped by pending/rejected WS connection" % kind)
            a.roundtrip("a3")
            ok = x.wait_closed(HS_TIMEOUT_REAL + 2.5)
            check(ok, "idle WS connection not dropped at handshake timeout")
            a.roundtrip("a4")
        return f
    CASES.append(("19 pending WS handshake leaves active %s session alone" % _kind, "clihost-asan", _mk(), None))

for _ka in ("telnet", "ws"):
    for _kb in ("telnet", "ws"):
        for _what in ("short", "long"):
            def _mk(ka=_ka, kb=_kb, what=_what):
                def f():
                    a = make_active(ka)
                    junk = b"reb" if what == "short" else b"X" * 400
                    a.send(junk if ka == "telnet" else mkframe(2, junk)); time.sleep(0.15)
                    b = make_active(kb); b.send(b"ver\r" if kb == "telnet" else mkframe(2, b"ver\r"))
                    if kb == "ws": b.wait_data(b"got[", 2)
                    else: b.until(lambda x: b"got[" in x, 2); b.pump(0.15)
                    d = bytes(b.data if kb == "ws" else b.buf)
                    check(d == b"\r\n  -> got[ver]\r\n", "stale partial line leaked into new %s session" % kb, d)
                return f
            CASES.append(("20 no stale line: %s(%s) -> %s" % (_ka, _what, _kb), "clihost-asan", _mk(), None))

@case("21 socket budget, 30 connect/disconnect cycles")
def _():
    srv = CUR["srv"]
    for i in range(30):
        k = i % 5
        if k == 0: t = Tel(); t.roundtrip("c%d" % i); t.close()
        elif k == 1: w = WS().open_ok(); w.roundtrip("c%d" % i); w.close()
        elif k == 2: w = WS(); w.handshake(); w.close(rst=True)              # abrupt, banner unread
        elif k == 3: t = Tel(banner=False); t.close(rst=True)                # abrupt telnet
        else:
            t = Tel(); w = WS(); w.send(b"GET / HT"); t.close(); time.sleep(0.05); w.close(rst=True)
        time.sleep(0.02)
    time.sleep(0.4)
    t = Tel(); t.close(); time.sleep(0.8)                                   # lone telnet client disconnects, nobody replaces it
    time.sleep(HS_TIMEOUT_REAL + 0.5)
    st = srv.stats()
    print("      stats after cycles: %s" % st)
    check(st["hw"] <= 4, "slot high-water mark > 4", st)
    check(st["used"] == 2 and st["kinds"].count("L") == 2, "slots not back to 2 listeners when idle", st)
    Tel().roundtrip("t-ok"); WS().open_ok().roundtrip("w-ok")

def sends_delta(srv, fn, settle=0.3):
    s0 = srv.stats()["sends_total"]; fn(); time.sleep(settle); return srv.stats()["sends_total"] - s0

@case("22 send counts")
def _():
    srv = CUR["srv"]; box = {}
    def conn_ws(): box["w"] = WS().open_ok()
    d = sends_delta(srv, conn_ws); check(d == 2, "ws connect (101 + banner frame) expected 2 sends, got %d" % d)
    w = box["w"]
    d = sends_delta(srv, lambda: (w.cmd("ver"), w.expect_reply("ver"))); check(d == 2, "ws cmd with reply: expected 2 sends, got %d" % d)
    d = sends_delta(srv, lambda: (w.cmd("noreply"), w.frames(0.2))); check(d == 1, "ws cmd without reply: expected 1 send (newline echo), got %d" % d)
    box["t"] = Tel(); t = box["t"]
    d = sends_delta(srv, lambda: (t.send(b"ver\r"), t.expect_reply("ver"))); check(d == 2, "telnet cmd with reply: expected 2 sends, got %d" % d)

@case("23 eth.status")
def _():
    t = Tel(); t.send(b"eth.status\r"); t.until(lambda b: b":8123 ws:8124" in b); t.pump(0.1)
    check(b":8123 ws:8124" in t.buf and b"\r\n  -> " in t.buf, "telnet eth.status", t.buf)
    w = WS().open_ok(); w.cmd("eth.status"); d = w.wait_data(b":8123 ws:8124"); check(b":8123 ws:8124" in d, "ws eth.status", d)

# ---------------------------------------------------------------- network sessions and the private key
def both(fn):
    fn("telnet", Tel()); fn("ws", WS().open_ok())

@case("24 get prv.key and set prv.key reach the CLI on network sessions")
def _():
    # The owner backs up and replaces the identity over the network on purpose; the network
    # console is documented as trusted-networks-only. Nothing is filtered.
    def f(kind, c):
        for cmd in ("get prv.key", "01|get prv.key", "set prv.key 0011", "get name"):
            d = send_lines(c, kind, cmd.encode() + b"\r", b"got[" + cmd.encode() + b"]")
            check(d == reply_for(cmd), "%s: %r must reach the CLI" % (kind, cmd), d)
            c.buf.clear(); getattr(c, "data", bytearray()).clear()
    both(f)

# ---------------------------------------------------------------- DHCP renewal needs a free socket
@case("25 DHCP maintain() never runs with all 4 sockets in use")
def _():
    srv = CUR["srv"]
    t = Tel(); t.roundtrip("a")
    m0 = srv.stats()
    check(m0["maint"] > 0 and m0["maint_full"] == 0, "maintain() should run while sockets are free", m0)
    w = WS(); w.send(b"GET / HTTP/1.1\r\nHost: x\r\n")       # handshake left pending next to the session
    time.sleep(0.5)
    m1 = srv.stats()
    check(m1["used"] == 4, "expected all 4 slots in use (2 listeners, session, pending handshake)", m1)
    time.sleep(0.3)
    m2 = srv.stats()
    check(m2["maint_full"] == 0, "maintain() was called with no socket free", m2)
    check(m2["maint"] == m1["maint"], "maintain() should be held back while the sockets are full", (m1, m2))
    t.roundtrip("b")                                           # the session itself keeps working
    time.sleep(HS_TIMEOUT_REAL + 0.5)                          # handshake times out: socket free again
    m3 = srv.stats(); time.sleep(0.2); m4 = srv.stats()
    check(m3["used"] == 3 and m4["maint"] > m3["maint"] and m4["maint_full"] == 0, "maintain() should resume", (m3, m4))
    t.roundtrip("c")

# ---------------------------------------------------------------- eth.ota (Ethernet firmware update)
OK_OTA = b"\r\n  -> OK - rebooting into Ethernet update mode, 127.0.0.1:8024\r\n"
# "ETHD", ip 127.0.0.1, mask 255.255.255.0, gw 127.0.0.254, MAC 02:92:1F:00:00:01, port 8024, ~sum
def params_hex():
    b = b"ETHD" + bytes([127, 0, 0, 1, 255, 255, 255, 0, 127, 0, 0, 254, 2, 0x92, 0x1F, 0, 0, 1]) + struct.pack("<H", 8024)
    return (b + struct.pack("<I", ~sum(b) & 0xFFFFFFFF)).hex().upper()

def expect_reset(srv):
    CUR["exits"] = True
    try: srv.p.wait(5)
    except subprocess.TimeoutExpired: raise AssertionError("device did not reset after eth.ota")
    srv.t.join(1)
    with srv.lock: r = [l for l in srv.lines if l.startswith("RESET ")]
    check(len(r) == 1, "expected one RESET line", r)
    want = "RESET gpregret=45 irq_off=1 radio_off=1 params=" + params_hex()
    check(r[0] == want, "hand-off to the bootloader (want %s)" % want, r[0])
    check(srv.p.returncode == 0, "exit code", srv.p.returncode)

for _kind, _cmd in (("telnet", b"eth.ota\r"), ("ws", b"eth.ota\r\n"), ("telnet", b"eth.ota  \t \r\n"), ("ws", b"  eth.ota \r")):
    def _mk(kind=_kind, cmd=_cmd):
        def f():
            srv = CUR["srv"]; c = Tel() if kind == "telnet" else WS().open_ok()
            d = send_lines(c, kind, cmd, b"8024\r\n")
            check(d == OK_OTA, "eth.ota reply", d)       # the reply arrives before the reset
            expect_reset(srv)
        return f
    if OTA: CASES.append(("26 eth.ota %r via %s -> reply, radio off, params, reset" % (_cmd, _kind), "clihost-asan", _mk(), {"CLIHOST_BOOTLOADER": "eth"}))

@case("27 eth.status reports ota:8024 with an Ethernet DFU bootloader", env={"CLIHOST_BOOTLOADER": "eth"}, ota=True)
def _():
    t = Tel(); d = send_lines(t, "telnet", b"eth.status\r", b"\r\n  -> ETH")
    check(d == b"\r\n  -> ETH: 127.0.0.1:8123 ws:8124 ota:8024\r\n", "eth.status", d)

for _bl in ("stock", "stale"):
    def _mk(bl=_bl):
        def f():
            srv = CUR["srv"]
            def g(kind, c):
                d = send_lines(c, kind, b"eth.ota\r" + b"eth.status\r" + b"ver\r", b"got[ver]")
                want = (b"\r\n  -> ERR: bootloader has no Ethernet update support\r\n"
                        b"\r\n  -> ETH: 127.0.0.1:8123 ws:8124 ota:no-bootloader\r\n") + reply_for("ver")
                check(d == want, "%s: refusal without the bootloader marker" % kind, d)
            both(g)
            time.sleep(1.0 / SCALE + 0.3)                       # past the 500 ms reboot delay: still running
            check(srv.alive() and not srv.has("RESET "), "device must keep running")
            Tel().roundtrip("alive")
        return f
    if OTA: CASES.append(("28 eth.ota refused, bootloader=%s" % _bl, "clihost-asan", _mk(), {"CLIHOST_BOOTLOADER": _bl}))

@case("29 eth.ota without an IP address", env={"CLIHOST_BOOTLOADER": "eth", "CLIHOST_NO_IP": "1"}, ota=True)
def _():
    srv = CUR["srv"]; t = Tel()
    d = send_lines(t, "telnet", b"eth.ota\r" + b"ver\r", b"got[ver]")
    check(d == b"\r\n  -> ERR: no IP address\r\n" + reply_for("ver"), "eth.ota with 0.0.0.0", d)
    time.sleep(1.0 / SCALE + 0.3); check(srv.alive() and not srv.has("RESET "), "device must keep running")

@case("30 eth.ota look-alikes are left to the CLI, nothing resets", env={"CLIHOST_BOOTLOADER": "eth"}, ota=True)
def _():
    srv = CUR["srv"]
    def g(kind, c):
        for cmd in ("eth.otax", "eth.ota x", "eth.ota eth", "eth.ot", "xeth.ota", "start ota eth", "eth.ota" + "Z" * 100):
            d = send_lines(c, kind, cmd.encode() + b"\r", b"]\r\n")
            check(d == reply_for(cmd), "%s: %r must not be handled as eth.ota" % (kind, cmd), d)
            c.buf.clear(); getattr(c, "data", bytearray()).clear()
        d = send_lines(c, kind, b"eth.ota" + b"Z" * 400 + b"\r" + b"ver\r", b"got[ver]")
        check(d == ERR_LONG + reply_for("ver"), "%s: eth.ota + long garbage" % kind, d)
    both(g)
    time.sleep(1.0 / SCALE + 0.3); check(srv.alive() and not srv.has("RESET "), "device must keep running")

# ---------------------------------------------------------------- runner
CUR = {}
def main():
    only = sys.argv[1:]
    res, hw, san_all = [], 0, []
    for name, binary, fn, env in CASES:
        if only and not any(o in name for o in only): continue
        srv = Server(binary, env); CUR["srv"] = srv; CUR["exits"] = False; err = None; t0 = time.time()
        try: fn()
        except AssertionError as e: err = str(e)
        except Exception as e: err = "test exception %s: %r" % (type(e).__name__, e)
        time.sleep(0.1)
        if CUR["exits"]: pass   # the case made the "device" reset and checked how
        elif not srv.alive(): err = (err + "\n      " if err else "") + "SERVER CRASHED rc=%s" % srv.p.returncode
        else:
            try: hw = max(hw, srv.stats()["hw"])
            except AssertionError: pass
        with srv.lock: st = [l for l in srv.lines if l.startswith("STALE:")]
        if st: print("      WARN %d stale-handle op(s), e.g. %s" % (len(st), st[0])); STALE[0] += len(st)
        san = srv.san_lines()
        if san:
            err = (err + "\n      " if err else "") + "SANITIZER: " + " | ".join(san[:4]); san_all += san
        srv.kill()
        res.append((name, err is None)); print("%s  %s  (%.1fs)" % ("PASS" if err is None else "FAIL", name, time.time() - t0))
        if err: print("      " + err)
        sys.stdout.flush()
    fails = [n for n, ok in res if not ok]
    print("\n%d/%d passed; max slot high-water over all server runs: %d; sanitizer reports: %d; transient connect refusals retried: %d; stale-handle ops: %d" % (len(res) - len(fails), len(res), hw, len(san_all), REFUSED[0], STALE[0]))
    if hw > 4: print("FAIL slot high-water mark > 4"); fails.append("hw")
    return 1 if fails else 0

if __name__ == "__main__":
    try: rc = main()
    finally: [subprocess.call(["pkill", "-x", n], stderr=subprocess.DEVNULL) for n in ("clihost", "clihost-asan", "clihost-asan152")]
    sys.exit(rc)
