#!/usr/bin/env python3
"""End-to-end scenarios for the Ethernet DFU host sim. Usage: scen.py [-j N] [NAME ...]  (default: all)."""
import os, hashlib, struct, shutil, re, sys, time, signal, socket, subprocess, zipfile, random, traceback, concurrent.futures as cf
HERE = os.path.dirname(os.path.abspath(__file__))
SIM = os.environ.get('SIM', HERE + '/build/sim'); BRIDGE = HERE + '/tcpbridge.py'; RUN = os.environ.get('RUNDIR', HERE + '/run')
NU = os.environ.get('NRFUTIL') or shutil.which('adafruit-nrfutil') or 'adafruit-nrfutil'
PKG = HERE + '/data/fw.zip'; APP = open(HERE + '/data/app.bin', 'rb').read()
FRAME_NS = os.environ.get('FRAME_NS', '8000')      # emulated SPI cost per 4-byte frame
ERASE_WAIT = (len(APP) // 4096 + 1) * 0.0897        # what nrfutil sleeps after the start packet
OBSERVE_S = float(os.environ.get('OBSERVE_S', '75'))  # how long the "host vanished" scenarios watch the device

class Ctx:
    def __init__(self, name, port): self.name, self.port, self.procs, self.frame_ns = name, port, [], FRAME_NS; self.dir = '%s/%s' % (RUN, name); shutil.rmtree(self.dir, ignore_errors=True); os.makedirs(self.dir, exist_ok=True); self.n = 0
    def spawn(self, argv, tag, **kw):
        self.n += 1; log = '%s/%s.log' % (self.dir, tag); f = open(log, 'w')
        p = subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, **kw); p.logfile = log; p.t0 = time.time(); self.procs.append(p); return p
    def sim(self, *args, tag='sim', wait_init=True, keep_flash=False):
        # a new sim process is a new device (fresh flash image with a valid old application), unless keep_flash: the same device again
        if not keep_flash:
            for f in ('flash.bin', 'state.bin'):
                try: os.unlink(self.dir + '/' + f)
                except FileNotFoundError: pass
        p = self.spawn([SIM, '--port', str(self.port), '--flash', self.dir + '/flash.bin', '--state', self.dir + '/state.bin', '--frame-ns', self.frame_ns, *map(str, args)], tag)
        if wait_init: wait_log(p, r'eth_dfu_init\(\) -> \d', 8)
        return p
    def bridge(self, *extra):
        link = '%s/ttyETH%d' % (self.dir, self.n)
        p = self.spawn(['python3', BRIDGE, link, '127.0.0.1', str(self.port), *map(str, extra)], 'bridge%d' % self.n); p.link = link
        wait_log(p, r'connected|failed', 5); return p
    def wsbridge(self, *extra):
        link = '%s/ttyWS%d' % (self.dir, self.n)
        p = self.spawn(['python3', HERE + '/wsbridge.py', link, '127.0.0.1', str(self.port), *map(str, extra)], 'wsbridge%d' % self.n); p.link = link
        wait_log(p, r'connected|FAILED|closed|Error', 5); return p
    def nrfutil(self, link, pkg=None):
        return self.spawn([NU, 'dfu', 'serial', '--singlebank', '-b', '115200', '-t', '1200', '-p', link, '-pkg', pkg or PKG], 'nrfutil%d' % self.n)
    def cleanup(self):
        for p in self.procs:
            try: os.killpg(p.pid, signal.SIGCONT); os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError: pass
        time.sleep(0.3)
        for p in self.procs:
            try: os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            p.wait()

def kill(p, sig):
    try: os.killpg(p.pid, sig)
    except ProcessLookupError: pass
def text(p): return open(p.logfile, errors='replace').read()
def wait_log(p, pat, timeout, n=1):
    t = time.time() + timeout
    while True:
        m = list(re.finditer(pat, text(p)))
        if len(m) >= n: return m[n - 1]
        if time.time() >= t or (p.poll() is not None and time.time() > t - timeout + 0.3): return None
        time.sleep(0.05)
def wait_exit(p, timeout):
    try: return p.wait(timeout)
    except subprocess.TimeoutExpired: return None
def summary(p):
    m = re.findall(r'SIM-SUMMARY (.*)', text(p)); 
    return dict(kv.split('=', 1) for kv in m[-1].split()) if m else {}
def wall(p, pat, n=1):
    m = wait_log(p, pat, 0, n); 
    if not m: return None
    line = text(p)[:m.end()].rsplit('\n', 1)[-1] + text(p)[m.end():].split('\n', 1)[0]
    w = re.search(r'w=([\d.]+)', line); return float(w.group(1)) if w else None
FLASH_APP, FLASH_SET, FLASH_END = 0x26000, 0xFF000, 0x100000
def crc16(d):   # crc16_compute() of the SDK (CRC-CCITT, init 0xFFFF)
    c = 0xFFFF
    for b in d:
        c = ((c >> 8) | (c << 8)) & 0xFFFF; c ^= b; c ^= (c & 0xFF) >> 4; c ^= (c << 12) & 0xFFFF; c ^= ((c & 0xFF) << 5) & 0xFFFF
    return c
def flash_bytes(ctx):
    try: return open(ctx.dir + '/flash.bin', 'rb').read()
    except FileNotFoundError: return b''
def settings(ctx, fl=None):
    """the bootloader settings page as the bootloader wrote it (bootloader_settings_t with the Ethernet copy appended)"""
    fl = fl or flash_bytes(ctx)
    if len(fl) < FLASH_END: return None
    b0, crc, b1, size, sd, bl, app, sdstart = struct.unpack_from('<HHHxxIIIII', fl, FLASH_SET)
    magic, ip, nm, gw, mac, port, chk, ecrc = struct.unpack_from('<I4s4s4s6sHII', fl, FLASH_SET + 28)
    return dict(bank_0=b0, crc=crc, bank_1=b1, size=size, sd=sd, bl=bl, app=app, eth_magic=magic, eth_ip=ip, eth_port=port, eth_mac=mac, eth_raw=fl[FLASH_SET + 28:FLASH_SET + 60], eth_crc=ecrc)
def eth_saved(st):
    """True if the settings page holds a valid copy of the network parameters (magic and crc16 as eth_dfu_params_restore() checks them)"""
    return bool(st) and st['eth_magic'] == 0x44485445 and st['eth_crc'] == crc16(st['eth_raw'][:28])
def image_ok(ctx, app=None, with_settings=True):
    """flash holds `app` at the application address, settings mark it valid (bank_0, size, crc16 of the image) and carry no Ethernet params"""
    app = APP if app is None else app; fl = flash_bytes(ctx)
    if len(fl) < FLASH_END: return False, 'no flash image'
    img = fl[FLASH_APP:FLASH_APP + len(app)]; same = img == app
    s = settings(ctx, fl); sok = s['bank_0'] == 1 and s['size'] == len(app) and s['crc'] == 0 and s['eth_magic'] == 0 and not any(s['eth_raw'])
    txt = 'flash holds %d bytes %s' % (len(app), 'identical to package app.bin' if same else 'DIFFERENT from package app.bin (first diff at %s)' % next((i for i, (a, b) in enumerate(zip(img, app)) if a != b), None))
    # settings crc: dfu_single_bank.c never sets m_image_crc, so the stock bootloader stores 0 ("no CRC check at boot"); the image CRC is
    # checked once, by dfu_image_validate() against the init packet, before the settings are written
    if with_settings: txt += '; settings bank_0=%s size=%d crc=0x%04X (0 = stock: boot-time CRC check off)%s' % ('VALID' if s['bank_0'] == 1 else '0x%X' % s['bank_0'], s['size'], s['crc'], ', Ethernet copy cleared' if s['eth_magic'] == 0 and not any(s['eth_raw']) else ', Ethernet copy PRESENT')
    return same and (sok or not with_settings), txt
def nuwait(n, timeout):
    rc = wait_exit(n, timeout)
    return 'rc0-but-FAILED' if rc == 0 and 'Device programmed' not in text(n) else rc
def nu_stats(p): 
    t = text(p); return 'nrfutil: %d ack-timeouts' % len(re.findall(r'Timed out', t))
def transfer(ctx, timeout=150, **bridge_kw):
    b = ctx.bridge(*bridge_kw.get('bridge_args', [])); n = ctx.nrfutil(b.link); t = time.time(); rc = nuwait(n, timeout); return b, n, rc, time.time() - t
def hang_stack(t):
    fr = [re.sub(r' at \S*/(\S+)', r' at \1', l[8:].strip()) for l in t.split('\n') if l.startswith('HANG:   ')]
    fr = [f for f in fr if not f.startswith('??') and 'w5100s.c' not in f and 'now_ns' not in f]
    return 'stack (innermost first, mock frames dropped): ' + ' <- '.join(fr[:7])
def validated(p): return bool(re.search(r'DFU image_validate -> 0x0 \(CRC ok\)', text(p)))   # dfu_init_postvalidate(): crc16 of the flashed image == crc in the init packet
def evid(s): return ' '.join('%s=%s' % (k, s.get(k)) for k in ('reason', 'data_pkts', 'xfer_s', 'kBps', 'frames_per_data_byte', 'max_ring_used', 'violations', 'accepts', 'max_loop_gap_ms'))

# ---------------------------------------------------------------- scenarios: return (status, evidence)
def sc_A0(c): c.frame_ns = '0'; return sc_A(c)
def sc_A(c):
    s = c.sim('--startup-ms', 60000); b, n, rc, dt = transfer(c); src = wait_exit(s, 10); sm = summary(s); ok, im = image_ok(c)
    pages = (len(APP) + 4095) // 4096
    flashok = sm.get('flash_app_erases') == str(pages) and sm.get('settings_erases') == '2' and sm.get('settings_writes') == '2' and sm.get('flash_writes') == str(pages + 2)
    chipok = sm.get('pwr_cycles') == '0' and sm.get('resets_hw') == '0' and sm.get('spi_early') == '0'
    st = 'PASS' if rc == 0 and src == 0 and ok and sm.get('data_pkts') == '600' and sm.get('violations') == '0' and flashok and chipok and validated(s) else 'FAIL'
    return st, 'nrfutil rc=%s in %.1fs, sim rc=%s, %s, image CRC validated=%s; flash: %s app-page erases (expect %d), %s settings erases + %s settings writes (expect 2+2: save before the erase, save at completion; the save after the erase is skipped as identical), %s page writes (expect %d); healthy chip: power_cycles=%s hw_resets=%s early_spi=%s; %s; %s; emulated SPI %sns/frame (frames/byte includes idle polling; nrfutil itself caps at ~40 kB/s by sleeping 0.1s per 4KB); nrfutil never retransmits (send_packet has no retry), so HCI retransmissions=0 by construction; duplicates would show as data_pkts!=600' % (rc, dt, src, im, validated(s), sm.get('flash_app_erases'), pages, sm.get('settings_erases'), sm.get('settings_writes'), sm.get('flash_writes'), pages + 2, sm.get('pwr_cycles'), sm.get('resets_hw'), sm.get('spi_early'), nu_stats(n), evid(sm), c.frame_ns)
def _B(blockms, c):
    pages = (len(APP) + 4095) // 4096   # the start packet handler erases the settings page once (save before the erase), then the application pages
    s = c.sim('--startup-ms', 120000, '--erase-ms', '%.2f' % (blockms / (pages + 1)), '--write-ms-page', 32); b, n, rc, dt = transfer(c, 200); src = wait_exit(s, 5); ok, im = image_ok(c); sm = summary(s)
    if src is None: s.send_signal(signal.SIGTERM); wait_exit(s, 3); sm = summary(s)
    good = rc == 0 and src == 0 and ok
    return good, 'start packet blocks %dms = %.1f ms x (%d app pages + settings page) (nrfutil erase wait %.2fs): nrfutil rc=%s in %.1fs, sim rc=%s reason=%s, %s, %s; %s; tail: %s' % (blockms, blockms / (pages + 1), pages, ERASE_WAIT, rc, dt, src, sm.get('reason'), im, nu_stats(n), evid(sm), re.sub(r'#+', '#', text(n))[-150:].replace('\n', ' | '))
def sc_B1(c): g, e = _B(int(ERASE_WAIT * 1000) - 300, c); return ('PASS' if g else 'FAIL'), e + ' [erase block slightly shorter than nrfutil wait]'
def sc_B2(c): g, e = _B(int(ERASE_WAIT * 1000) + 700, c); return ('PASS' if g else 'FINDING'), e + ' [block 0.7s longer than nrfutil wait, < its 1s ack timeout]'
def sc_B3(c): g, e = _B(int(ERASE_WAIT * 1000) + 2500, c); return ('PASS' if g else 'KNOWN'), e + ' [block 2.5s longer than nrfutil wait, > its 1s ack timeout. KNOWN LIMITATION of adafruit-nrfutil, not of the bootloader: it sleeps a fixed (pages+1) x 0.0897 s after the start packet and gives up when the device is still erasing and does not acknowledge within 1 s; not counted as a failure]'
def sc_C(c):
    s = c.sim('--startup-ms', 60000); b = c.bridge(); time.sleep(20); n = c.nrfutil(b.link); rc = nuwait(n, 150); src = wait_exit(s, 10); ok, im = image_ok(c); sm = summary(s)
    return ('PASS' if rc == 0 and src == 0 and ok else 'FAIL'), 'connection idle 20s before data: nrfutil rc=%s sim rc=%s %s; %s' % (rc, src, im, evid(sm))
def sc_D(c):
    s = c.sim('--startup-ms', 120000, '--reboot'); b = c.bridge(); n = c.nrfutil(b.link)
    if not wait_log(s, r'DATA pkts=200', 60): return 'FAIL', 'transfer never reached 200 packets'
    tk = time.time(); os.killpg(b.pid, signal.SIGTERM); os.killpg(n.pid, signal.SIGKILL)   # clean TCP close of the host side (like killing socat)
    if not wait_log(s, r'DEVICE RESET', 15): return 'FINDING', 'host closed cleanly at 200 pkts; device did NOT reset within 15 s. ' + evid(summary(s))
    tr = wall(s, r'DEVICE RESET'); delay = tr - tk
    if not wait_log(s, r'eth_dfu_init\(\) -> 1', 10, 2): return 'FAIL', 'reset after %.2fs but no re-init: %s' % (delay, text(s)[-300:])
    c.n += 10; b2 = c.bridge(); n2 = c.nrfutil(b2.link); rc = nuwait(n2, 150); src = wait_exit(s, 10); ok, im = image_ok(c)
    return ('PASS' if rc == 0 and src == 0 and ok else 'FAIL'), 'clean close at 200 pkts -> device reset %.2fs later (expected ~2s); after reboot (params preserved) retry: nrfutil rc=%s sim rc=%s %s' % (delay, rc, src, im)
def _vanish(c, how):
    s = c.sim('--startup-ms', 120000, *(['--blackhole-after-data-pkts', 100] if how == 'model' else [])); b = c.bridge(); n = c.nrfutil(b.link)
    if not wait_log(s, r'BLACKHOLE' if how == 'model' else r'DATA pkts=100', 60): return 'FAIL', 'never reached 100 packets'
    tv = time.time()
    if how == 'stop': os.killpg(b.pid, signal.SIGSTOP); os.killpg(n.pid, signal.SIGSTOP)
    src = wait_exit(s, OBSERVE_S); sm = summary(s); frames = sm.get('frames')
    if src is None:
        st = 'FINDING'; r = 'device still looping %.0fs after host vanished (no reset, no timeout, no close): waits forever as far as observed' % OBSERVE_S
    else: st = 'PASS'; r = 'device ended after %.1fs: reason=%s rc=%s' % (time.time() - tv, sm.get('reason'), src)
    return st, '%s [%s]; nrfutil still running=%s' % (r, 'model blackhole: chip sees no data, peer never ACKs' if how == 'model' else 'SIGSTOP on bridge+nrfutil: kernel keeps ACKing', n.poll() is None)
def sc_E1(c): return _vanish(c, 'model')
def sc_E2(c): return _vanish(c, 'stop')
def sc_F(c):
    s = c.sim('--startup-ms', 4000); t = time.time(); src = wait_exit(s, 10); dt = time.time() - s.t0; sm = summary(s); t1 = text(s)
    ok = src == 10 and 3.9 < dt < 5.5 and 'eth_dfu_teardown() done' in t1
    r1 = ('PASS' if ok else 'FAIL', 'nobody connects, 4s timeout: sim rc=%s (10=timeout) after %.2fs, teardown logged=%s, %s' % (src, dt, 'eth_dfu_teardown() done' in t1, re.search(r'pins at exit.*', t1).group(0) if 'pins at' in t1 else ''))
    c.port += 1; s2 = c.sim('--startup-ms', 3000, '--no-app', '--reboot', tag='sim2'); m = wait_log(s2, r'eth_dfu_init\(\) -> 1', 10, 2); time.sleep(0.5)
    r2 = 'with no valid app: timeout -> reset keeping params -> back in Ethernet DFU (%s)' % ('yes, BOOT #1 listening' if m else 'NO re-init seen; ' + text(s2)[-200:].replace('\n', ' | '))
    return (r1[0] if m else 'FAIL'), r1[1] + '; ' + r2
def sc_G(c):
    out = []; s = c.sim('--startup-ms', 6000); k = socket.create_connection(('127.0.0.1', c.port)); k.settimeout(0.2); t0 = time.time(); got = None
    while time.time() - t0 < 12 and got is None:
        try: d = k.recv(10); got = 'EOF' if d == b'' else 'data'
        except socket.timeout: pass
        except OSError as e: got = 'error %s' % e.errno
    src = wait_exit(s, 5); out.append('G1 idle connection until 6s startup timeout: sim rc=%s, client saw %s after %.1fs' % (src, got, time.time() - t0)); st = ok1 = src == 10 and got is not None
    c.port += 1; s = c.sim('--startup-ms', 120000, tag='sim2'); refused = 0
    for i in range(5):
        for _ in range(100):
            try: k = socket.create_connection(('127.0.0.1', c.port), timeout=1); break
            except ConnectionRefusedError: refused += 1; time.sleep(0.05)
        else: out.append('G2 connect #%d never accepted' % i); st = False; break
        time.sleep(0.2); k.close()
    out.append('G2 5x connect/close without data: %d connect attempts refused while device was re-opening the socket' % refused)
    b = c.bridge(); k2 = None
    try: k2 = socket.create_connection(('127.0.0.1', c.port), timeout=1); k2.settimeout(1.0); r = 'connected'; 
    except OSError as e: r = 'refused/err %s' % e.errno
    if k2:
        try: d = k2.recv(10); r += ', recv -> %s' % ('EOF' if d == b'' else 'data')
        except socket.timeout: r += ' and silently held (no RST), not serviced'
        except OSError as e: r += ', recv error %s' % e.errno
    out.append('G3 second client while one is connected: %s' % r)
    n = c.nrfutil(b.link); rc = nuwait(n, 150); src = wait_exit(s, 10); ok, im = image_ok(c); out.append('then normal transfer on first client: nrfutil rc=%s sim rc=%s %s %s' % (rc, src, im, 'accepts=' + summary(s).get('accepts', '?')))
    return ('PASS' if st and rc == 0 and src == 0 and ok else 'FAIL'), '; '.join(out)
def _garbage(c, desc, payload, inject=None):
    s = c.sim('--startup-ms', 120000, '--reboot'); out = []
    if payload is not None:
        k = socket.create_connection(('127.0.0.1', c.port), timeout=2); k.settimeout(0.3); k.sendall(payload); tg = time.time(); seen = None
        while time.time() - tg < 7 and seen is None:
            try: d = k.recv(100); seen = 'EOF' if d == b'' else 'data'
            except socket.timeout: pass
            except OSError as e: seen = 'reset(errno %s)' % e.errno
        k.close(); time.sleep(3.5); rst = 'DEVICE RESET' in text(s)
        if rst: wait_log(s, r'eth_dfu_init\(\) -> 1', 10, 2)
        out.append('%d garbage bytes: device hung up=%s, reset=%s' % (len(payload), seen, rst))
    b, n, rc, dt = transfer(c, 100, bridge_args=inject or []); src = wait_exit(s, 8)
    if src is None: s.send_signal(signal.SIGTERM); wait_exit(s, 3)
    ok, im = image_ok(c); sm = summary(s); good = rc == 0 and src == 0 and ok
    out.append('then %s: nrfutil rc=%s (%s), sim rc=%s, %s, violations=%s APP_ERRORs=%d' % ('transfer with injection' if inject else 'normal transfer on new connection', rc, nu_stats(n), src, im, sm.get('violations'), len(re.findall('APP_ERROR', text(s)))))
    return ('PASS' if good else 'FINDING'), desc + ': ' + '; '.join(out)
def sc_H1(c): return _garbage(c, 'H1 5000 random bytes, first byte not C0', b'\x01' + random.Random(7).randbytes(5000))
def sc_H2(c): return _garbage(c, 'H2 C0 + 5000 random bytes (contains >600-byte runs without C0)', b'\xc0' + random.Random(7).randbytes(5000))
def sc_H3(c): return _garbage(c, 'H3 C0 + 700 bytes 0x55 (one 700-byte SLIP frame > 600-byte RX buffer)', b'\xc0' + b'\x55' * 700)
def sc_H4(c):
    r = random.Random(7); g = bytearray(b'\xc0')
    while len(g) < 5000: g += bytes(x for x in r.randbytes(100) if x not in (0xC0, 0xDB)) + b'\xc0'
    return _garbage(c, 'H4 C0 + 5000 bytes of short (<=100 B) garbage frames', bytes(g))
def sc_H5(c): return _garbage(c, 'H5 300 random bytes injected between frames mid-transfer', None, ['--inject-after', 100000, '--inject-len', 300])
def sc_H6(c): return _garbage(c, 'H6 700 random bytes injected between frames mid-transfer', None, ['--inject-after', 100000, '--inject-len', 700])
def sc_H7(c): return _garbage(c, 'H7 C0 + 700 random non-C0 bytes (an oversize SLIP frame) injected between frames mid-transfer', None, ['--inject-after', 100000, '--inject-len', 700, '--inject-noc0'])
def sc_I1(c):
    # chip never answers: eth_dfu_init() tries 4 rounds (3 soft-reset probes + one hardware reset each), with a slot power cycle between rounds: exactly 3
    out = []; good = True
    for i, v in enumerate((0x00, 0xFF)):
        c.port += 1; s = c.sim('--absent', v, '--startup-ms', 5000, tag='sim%d' % i); src = wait_exit(s, 15); t = text(s); sm = summary(s); m = re.search(r'eth_dfu_init\(\) -> (\d) in ([\d.]+) ms', t)
        probe = 20 if v == 0xFF else 0   # chip_probe() polls MR 20 x 1 ms while it reads busy (0xFF)
        exp = 4 * (3 * (100 + probe) + 2 + 150 + probe) + 3 * 100
        g = src == 12 and m and m.group(1) == '0' and exp - 50 < float(m.group(2)) < exp + 600 and sm.get('pwr_cycles') == '3' and sm.get('resets_hw') == '4' and sm.get('pin_power_en') == '1' and sm.get('spi_early') == '0' and sm.get('violations') == '0'
        good &= bool(g)
        out.append('MISO=0x%02X: init -> %s in %s ms (4 rounds + 3 x 100 ms off: ~%d ms expected), power cycles=%s (expect exactly 3) hw resets=%s (one per round, expect 4), POWER_EN level at exit=%s (slot left powered), sim rc=%s (12=init failed), %s' % (v, m and m.group(1), m and m.group(2), exp, sm.get('pwr_cycles'), sm.get('resets_hw'), sm.get('pin_power_en'), src, re.search(r'pins at exit.*', t).group(0)[:200] if 'pins at' in t else 'no pin dump: ' + t[-100:]))
    return ('PASS' if good else 'FAIL'), '; '.join(out)
def _wedge(c, mode, label, at):
    s = c.sim('--startup-ms', 120000, '--reboot', '--hang-s', 10, *at, '--wedge-mode', mode, wait_init=False); wait_log(s, r'eth_dfu_init\(\)', 10)
    b = c.bridge(); n = c.nrfutil(b.link); wait_log(s, r'DEVICE RESET|HANG:', 40); end = s.poll(); t = text(s); tw = wall(s, r'WEDGE armed')
    if 'HANG:' in t: return 'FINDING', '%s: MAIN LOOP HUNG >10s. %s' % (label, hang_stack(t))
    if 'DEVICE RESET' not in t: return 'FINDING', '%s: no reset and no hang detected within 40 s; log tail: %s' % (label, t[-300:].replace(chr(10), ' | '))
    tr = wall(s, r'DEVICE RESET'); reboot = 'BOOT #1' in t
    return 'PASS', '%s: no hang; device reset %.2fs after wedge, rebooted into Ethernet DFU again=%s' % (label, (tr - tw) if tr and tw else -1, reboot)
def sc_I2(c): return _wedge(c, 0, 'chip wedges mid-transfer (MISO stuck 0xFF)', ['--wedge-at-data-pkt', 100])
def sc_I3(c): return _wedge(c, 2, 'chip wedges mid-transfer (Sn_CR never clears)', ['--wedge-at-data-pkt', 100])
def sc_I4(c): return _wedge(c, 1, 'chip wedges mid-transfer (MISO stuck 0x00)', ['--wedge-at-data-pkt', 100])
def sc_I5(c):
    res = []
    for mode in (0, 2):
        for after in (5, 30):
            c.port += 1; s = c.sim('--startup-ms', 5000, '--wedge-after', after, '--wedge-mode', mode, '--hang-s', 10, tag='sim%d_%d' % (mode, after), wait_init=False); end = wait_exit(s, 40); t = text(s); m = re.search(r'eth_dfu_init\(\) -> (\d) in ([\d.]+) ms', t)
            res.append('mode%d@%d frames: %s' % (mode, after, 'HUNG: ' + hang_stack(t) if 'HANG:' in t else 'no hang, init->%s in %s ms, sim rc=%s' % (m and m.group(1), m and m.group(2), end)))
    return ('FINDING' if any('HUNG' in r for r in res) else 'PASS'), 'chip wedges during eth_dfu_init(): ' + '; '.join(res)

# ---- WebSocket transport (browser path)
def _ws_full(c, *bargs, label=''):
    s = c.sim('--startup-ms', 60000); b = c.wsbridge(*bargs)
    if 'connected' not in text(b): return 'FAIL', '%s: websocket handshake failed: %s' % (label, text(b)[-300:])
    n = c.nrfutil(b.link); t = time.time(); rc = nuwait(n, 150); dt = time.time() - t; src = wait_exit(s, 10); sm = summary(s); ok, im = image_ok(c)
    st = 'PASS' if rc == 0 and src == 0 and ok and sm.get('data_pkts') == '600' and sm.get('violations') == '0' else 'FAIL'
    return st, '%s: nrfutil over WebSocket rc=%s in %.1fs, sim rc=%s, %s, %s; %s' % (label, rc, dt, src, im, nu_stats(n), evid(sm))
def sc_W1(c): return _ws_full(c, label='browser-style WebSocket (Origin http://localhost:8001)')
def sc_W2(c): return _ws_full(c, '--chunk', 7, label='WebSocket, 7-byte frames (SLIP frames split across WS frames)')
def sc_W4(c): return _ws_full(c, '--origin', 'none', label='WebSocket without Origin header (non-browser client)')
def sc_W3(c):
    s = c.sim('--startup-ms', 60000); b = c.wsbridge('--origin', 'https://evil.example')
    wait_exit(b, 5); bt = text(b); denied = '403' in bt and 'connected' not in bt
    time.sleep(1); b2, n2, rc, dt = transfer(c); src = wait_exit(s, 10); ok, im = image_ok(c)
    return ('PASS' if denied and rc == 0 and src == 0 and ok else 'FAIL'), 'foreign Origin: %s; then plain TCP upload rc=%s sim rc=%s %s' % ('rejected with 403' if denied else 'NOT rejected: ' + bt[-200:], rc, src, im)
def sc_W5(c):
    s = c.sim('--startup-ms', 120000, '--reboot'); b = c.wsbridge(); n = c.nrfutil(b.link)
    if not wait_log(s, r'DATA pkts=200', 60): return 'FAIL', 'WS transfer never reached 200 packets: ' + text(b)[-200:]
    tk = time.time(); os.killpg(b.pid, signal.SIGTERM); os.killpg(n.pid, signal.SIGKILL)
    if not wait_log(s, r'DEVICE RESET', 15): return 'FINDING', 'WS host closed at 200 pkts; device did NOT reset within 15 s'
    delay = wall(s, r'DEVICE RESET') - tk
    if not wait_log(s, r'eth_dfu_init\(\) -> 1', 10, 2): return 'FAIL', 'no re-init after reset'
    c.n += 10; b2 = c.wsbridge(); n2 = c.nrfutil(b2.link); rc = nuwait(n2, 150); src = wait_exit(s, 10); ok, im = image_ok(c)
    return ('PASS' if rc == 0 and src == 0 and ok else 'FAIL'), 'WS closed at 200 pkts -> reset %.2fs later; retry over WS: nrfutil rc=%s sim rc=%s %s' % (delay, rc, src, im)


# ================================================================ scenarios for the changes of this round
def md5(b): return hashlib.md5(b).hexdigest()[:10]
def flash_ops(p): return len(re.findall(r'^\[flash\] (?:erase|write) ', text(p), re.M))
def exit_wait(procs, timeout):
    """-> {proc: (rc, time of exit)} for the processes that ended within timeout (polled every 10 ms)"""
    end = time.time() + timeout; out = {}
    while time.time() < end and len(out) < len(procs):
        for p in procs:
            if p not in out and p.poll() is not None: out[p] = (p.poll(), time.time())
        time.sleep(0.01)
    return out
PARAMS_IP, PARAMS_MAC = bytes([127, 0, 0, 1]), bytes([2, 0x11, 0x22, 0x33, 0x44, 0x55])
def saved_ok(st, port): return eth_saved(st) and st['eth_ip'] == PARAMS_IP and st['eth_port'] == port and st['eth_mac'] == PARAMS_MAC
def saved_txt(st, port):
    if not eth_saved(st): return 'no valid network parameter copy in the settings page (magic 0x%08X)' % st['eth_magic']
    return 'settings page holds the network parameter copy (ip %s port %d mac %s)%s' % ('.'.join(map(str, st['eth_ip'])), st['eth_port'], st['eth_mac'].hex(':'), '' if saved_ok(st, port) else ' DIFFERENT from what the application passed')
def boot_lines(p): return re.findall(r'boot decision: [^\n]*', text(p))

# ---- 1. only application images over Ethernet
def _refuse(c, pkg, label, ws=False):
    s = c.sim('--startup-ms', 120000, '--reboot'); fl0 = flash_bytes(c); h0 = md5(fl0)
    b = c.wsbridge() if ws else c.bridge()
    if 'connected' not in text(b): return 'FAIL', '%s: connection failed: %s' % (label, text(b)[-200:])
    n = c.nrfutil(b.link, pkg); tstart = time.time()
    if not wait_log(s, r'DFU START handled', 40): return 'FAIL', '%s: device never handled the start packet. nrfutil: %s' % (label, re.sub(r'#+', '#', text(n))[-200:].replace('\n', ' | '))
    tr = wall(s, r'DFU START handled'); m = re.search(r'DFU START packet: mode=(\d+) sd=(\d+) bl=(\d+) app=(\d+)', text(s)); h = re.search(r'DFU START handled: rc=(0x[0-9a-f]+)( REFUSED)?', text(s))
    ex = exit_wait([n, b], 30); rc, tn = ex.get(n, (None, None)); tb = ex.get(b, (None, None))[1]; src = wait_exit(s, 15); t = text(s); sm = summary(s)
    h1 = md5(flash_bytes(c)); decisions = boot_lines(s)
    refused = bool(h and h.group(2) and h.group(1) == '0x6')   # NRF_ERROR_NOT_SUPPORTED
    untouched = h1 == h0 and flash_ops(s) == 0
    fast = tn is not None and tn - tr < 5.0; nfail = rc is not None and 'Device programmed' not in text(n)   # adafruit-nrfutil exits 0 even when the upload failed
    rebooted = 'DEVICE RESET' in t and len(decisions) == 2 and 'eth_dfu=0 valid_app=1' in decisions[-1] and src == 30 and sm.get('reason') == 'app_start' and len(re.findall(r'eth_dfu_init\(\)', t)) == 1
    ev = '%s: start packet mode=%s sd=%s bl=%s app=%s -> rc=%s%s; connection closed by device %s after the refusal, nrfutil %s (rc=%s) %s after it; flash/settings md5 %s -> %s, %d flash erase/write operations; device reset, boot #1 decision "%s" -> %s (rc %s), Ethernet DFU entered %d time(s)' % (
        label, m and m.group(1), m and m.group(2), m and m.group(3), m and m.group(4), h and h.group(1), ' (REFUSED)' if h and h.group(2) else '', 'in %.2fs' % (tb - tr) if tb else 'NEVER', 'FAILED' if nfail else 'reported success' if rc is not None else 'STILL RUNNING', rc, '%.2fs' % (tn - tr) if tn else 'never',
        h0, h1, flash_ops(s), decisions[-1][15:] if decisions else '-', sm.get('reason'), src, len(re.findall(r'eth_dfu_init\(\)', t)))
    if not (refused and untouched and fast and rebooted and nfail): return 'FAIL', ev
    # then a normal application update: a new request into Ethernet DFU on the same device
    c.n += 10; s2 = c.sim('--startup-ms', 60000, keep_flash=True, tag='sim2'); b2, n2, rc2, dt = transfer(c, 150); src2 = wait_exit(s2, 10); ok, im = image_ok(c)
    return ('PASS' if rc2 == 0 and src2 == 0 and ok else 'FAIL'), ev + '. Then application update on the same device: nrfutil rc=%s sim rc=%s, %s' % (rc2, src2, im)
def sc_R1(c): return _refuse(c, HERE + '/data/sd.zip', 'SoftDevice-only package (8 KiB) over TCP')
def sc_R2(c): return _refuse(c, HERE + '/data/bl.zip', 'bootloader-only package (4 KiB) over TCP')
def sc_R3(c): return _refuse(c, HERE + '/data/sdbl.zip', 'SoftDevice+bootloader package (8+4 KiB) over TCP')
def sc_R4(c): return _refuse(c, HERE + '/data/sd.zip', 'SoftDevice-only package over WebSocket', ws=True)
def _hci_rx_end(k, timeout):
    end = time.time() + timeout; d = b''
    while time.time() < end:
        k.settimeout(max(0.01, end - time.time()))
        try: x = k.recv(4096)
        except socket.timeout: break
        except OSError: return d, 'rst'
        if not x: return d, 'eof'
        d += x
    return d, 'open'
def hci_pkt(seq, payload, ack=0):
    n = len(payload); h = bytearray([seq | (ack << 3) | 0x40 | 0x80, 14 | ((n & 0xF) << 4), n >> 4, 0]); h[3] = (-(h[0] + h[1] + h[2])) & 0xFF
    p = bytes(h) + payload; return p + struct.pack('<H', crc16(p))
def slip(p): return b'\xc0' + p.replace(b'\xdb', b'\xdb\xdd').replace(b'\xc0', b'\xdb\xdc') + b'\xc0'
def sc_R5(c):
    # raw DFU start packets with every kind of update mode, sent by hand: all but "application only" (4) must be refused before anything is erased
    modes = [0, 1, 2, 3, 5, 6, 7, 8, 0x0C, 0x80, 0xFF]; res = []; bad = []
    for mode in modes:
        s = c.sim('--startup-ms', 120000, '--reboot', tag='sim_m%02x' % mode); h0 = md5(flash_bytes(c))
        k = socket.create_connection(('127.0.0.1', c.port), timeout=3); t0 = time.time()
        pkt = struct.pack('<IIIII', 3, mode, 8192 if mode & 1 else 0, 4096 if mode & 2 else 0, 20000 if mode & 4 or not mode & 3 else 0)   # START_PACKET, mode, sd, bl, app sizes
        k.sendall(slip(hci_pkt(1, pkt))); d, how = _hci_rx_end(k, 4.0); dt = time.time() - t0; k.close(); src = wait_exit(s, 10); t = text(s); sm = summary(s)
        h = re.search(r'DFU START handled: rc=(0x[0-9a-f]+)( REFUSED)?', t); ok = bool(h and h.group(2) and h.group(1) == '0x6') and md5(flash_bytes(c)) == h0 and flash_ops(s) == 0 and how in ('eof', 'rst') and src == 30
        res.append('%#04x:%s(%.2fs,%s)' % (mode, 'refused' if ok else 'BAD', dt, how)); 
        if not ok: bad.append((mode, h and h.groups(), how, src, flash_ops(s)))
    return ('PASS' if not bad else 'FAIL'), 'raw start packets, one fresh device each; per mode: refused with NOT_SUPPORTED (0x6), flash/settings untouched, 0 flash operations, connection closed by the device (time, how), boot #1 starts the application: ' + ' '.join(res) + ('' if not bad else '; PROBLEMS %s' % bad)

def sc_R6(c):
    # same refusal on a device WITHOUT a valid application (e.g. after an interrupted update): the reset after the refusal must put it back into Ethernet DFU, not leave it unreachable
    s = c.sim('--startup-ms', 120000, '--reboot', '--no-app'); h0 = md5(flash_bytes(c)); b = c.bridge(); n = c.nrfutil(b.link, HERE + '/data/sdbl.zip')
    if not wait_log(s, r'DFU START handled', 30): return 'FAIL', 'no start packet seen'
    ok_init = wait_log(s, r'eth_dfu_init\(\) -> 1', 15, 2); dec = boot_lines(s); same = md5(flash_bytes(c)) == h0; nfail = wait_exit(n, 20) is not None and 'Device programmed' not in text(n)
    c.n += 10; b2, n2, rc, dt = transfer(c); src = wait_exit(s, 15); ok, im = image_ok(c)
    good = ok_init and same and nfail and 'eth_dfu=1 valid_app=0' in dec[-1] and rc == 0 and src == 0 and flash_ops(s) > 0
    return ('PASS' if good else 'FAIL'), 'SoftDevice+bootloader package refused on a device with no application: nrfutil failed=%s, flash untouched by the refusal=%s, boot #1 decision "%s", Ethernet DFU entered again=%s; then application update: nrfutil rc=%s sim rc=%s %s' % (nfail, same, dec[-1][15:] if dec else '-', bool(ok_init), rc, src, im)

# ---- 2. idle connections before the update are hung up after 30 s
def _until_eof(k, limit):
    t0 = time.time(); k.settimeout(0.2)
    while time.time() - t0 < limit:
        try:
            d = k.recv(100)
            return ('EOF' if d == b'' else 'data %r' % d[:10]), time.time() - t0
        except socket.timeout: pass
        except OSError as e: return 'reset(%s)' % e.errno, time.time() - t0
    return 'still connected', time.time() - t0
def sc_Q1(c):
    s = c.sim('--startup-ms', 120000, '--reboot'); k = socket.create_connection(('127.0.0.1', c.port), timeout=3); what, dt = _until_eof(k, 40); k.close()
    t = text(s); alive = s.poll() is None and 'DEVICE RESET' not in t and 'startup timer fired' not in t
    a1 = 29.5 < dt < 32.5 and what == 'EOF'
    time.sleep(0.5); b, n, rc, dtu = transfer(c, 150); src = wait_exit(s, 10); ok, im = image_ok(c); sm = summary(s)
    return ('PASS' if a1 and alive and rc == 0 and src == 0 and ok else 'FAIL'), 'client connects and sends nothing (startup timeout 120 s): %s after %.1fs (expect ~30 s: CONNECT_IDLE_MS; not earlier, not at the startup timeout); device not reset, startup timer not fired, sim alive=%s; then normal upload on a new connection: nrfutil rc=%s sim rc=%s %s; accepts=%s' % (what, dt, alive, rc, src, im, sm.get('accepts'))
def sc_Q2(c):
    # the 5-minute startup timer is not restarted by the hang-up: 45 s timeout, idle client hung up at 30 s, a second idle client is dropped by the startup timer at 45 s
    s = c.sim('--startup-ms', 45000); k = socket.create_connection(('127.0.0.1', c.port), timeout=3); w1, d1 = _until_eof(k, 40); k.close()
    k2 = None
    for _ in range(100):
        try: k2 = socket.create_connection(('127.0.0.1', c.port), timeout=1); break
        except OSError: time.sleep(0.05)
    w2, d2 = _until_eof(k2, 40) if k2 else ('no second connection', 0); src = wait_exit(s, 10); sm = summary(s); tf = re.search(r't=\s*([\d.]+)[^\n]*startup timer fired', text(s)); tf = float(tf.group(1)) if tf else None
    ok = w1 == 'EOF' and 29.5 < d1 < 32.5 and src == 10 and sm.get('reason') == 'timeout' and tf and 44.5 < tf < 46.5 and w2 == 'EOF'
    return ('PASS' if ok else 'FAIL'), 'startup timeout 45 s: first idle client hung up (%s) after %.1fs; second idle client (connected right after) ended with %s after %.1fs; startup timer fired at sim t=%s (expect 45 s, i.e. not restarted at 30 s); sim rc=%s reason=%s, no device reset=%s' % (w1, d1, w2, d2, tf, src, sm.get('reason'), 'DEVICE RESET' not in text(s))
def sc_Q3(c):
    # partial WebSocket handshake, then silence; a second client that connects first sends a handshake of which the last bytes never come
    s = c.sim('--startup-ms', 120000, '--reboot'); k = socket.create_connection(('127.0.0.1', c.port), timeout=3); req = b'GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n'   # no terminating blank line
    k.sendall(req); what, dt = _until_eof(k, 40); k.close(); t = text(s); alive = s.poll() is None and 'DEVICE RESET' not in t
    time.sleep(0.5); b = c.wsbridge()
    if 'connected' not in text(b): return 'FAIL', 'partial handshake: %s after %.1fs; but then a WebSocket handshake failed: %s' % (what, dt, text(b)[-200:])
    n = c.nrfutil(b.link); rc = nuwait(n, 150); src = wait_exit(s, 10); ok, im = image_ok(c)
    return ('PASS' if what == 'EOF' and 29.5 < dt < 32.5 and alive and rc == 0 and src == 0 and ok else 'FAIL'), 'partial WebSocket handshake (%d bytes, no blank line) then silence: %s after %.1fs (expect ~30 s); device not reset=%s; then full upload over WebSocket on a new connection: nrfutil rc=%s sim rc=%s %s' % (len(req), what, dt, alive, rc, src, im)
def sc_Q4(c):
    # a client that dribbles one byte every 20 s stays connected: every byte received restarts the idle time (INFO: bounded by the startup timeout only)
    s = c.sim('--startup-ms', 100000); k = socket.create_connection(('127.0.0.1', c.port), timeout=3); t0 = time.time(); req = b'GET / HTTP/1.1\r\n'; sent = 0; end = None
    while time.time() - t0 < 60:
        try: k.sendall(req[sent:sent + 1]); sent += 1
        except OSError as e: end = 'send failed %s' % e.errno; break
        k.settimeout(0.2)
        try:
            d = k.recv(10)
            if not d: end = 'EOF'; break
        except socket.timeout: pass
        except OSError as e: end = 'reset'; break
        time.sleep(19.8)
    dt = time.time() - t0; k.close()
    return 'INFO', 'one byte every 20 s (a partial HTTP request): after %.0fs the connection was %s (%d bytes sent; startup timeout 100 s): a client dribbling bytes holds the only socket until the startup timeout, because each received byte restarts the 30 s idle time' % (dt, 'closed by the device (%s)' % end if end else 'still connected', sent)
def _acks(buf):
    """HCI acknowledgements (C0 <4 bytes, type 0> C0) in a SLIP stream -> list of ack numbers"""
    return [m.group(1)[0] >> 3 & 7 for m in re.finditer(b'\xc0([^\xc0]{4})\xc0', buf) if m.group(1)[1] & 0x0F == 0]
def sc_Q5(c):
    # mid-update the 30 s limit does not apply (the 60 s idle reset does: E1/E2). A hand-made client sends the start packet (4 KiB application, flash erased),
    # goes silent for 40 s, then sends the init packet: the connection must still be there and the packet acknowledged.
    # (adafruit-nrfutil cannot be used for this: it gives up after about a second without an acknowledgement.)
    s = c.sim('--startup-ms', 120000, '--reboot'); k = socket.create_connection(('127.0.0.1', c.port), timeout=3)
    k.sendall(slip(hci_pkt(1, struct.pack('<IIIII', 3, 4, 0, 0, 4096)))); d, how = _hci_rx_end(k, 2.0); a1 = _acks(d); t0 = time.time()
    wait_log(s, r'DFU START handled', 5); w, dt = _until_eof(k, 40); resets = 'DEVICE RESET' in text(s)
    ack2 = None
    if w == 'still connected':
        dat = zipfile.ZipFile(PKG).read('app.dat')   # the init packet of the package, as nrfutil sends it
        k.sendall(slip(hci_pkt(2, struct.pack('<I', 1) + dat + bytes(-len(dat) % 4)))); d2, how2 = _hci_rx_end(k, 2.0); ack2 = _acks(d2); 
    k.close(); s.send_signal(signal.SIGTERM); wait_exit(s, 5)
    ok = a1 == [2] and w == 'still connected' and not resets and ack2 == [3]
    return ('PASS' if ok else 'FAIL'), 'start packet acknowledged (ack %s) and handled (flash erased: %s page erases), then silence: after %.0fs the connection is %s, device reset=%s (idle > 30 s but an update is under way: only the 60 s idle reset applies); init packet sent after 40 s: acknowledged=%s (ack numbers %s)' % (a1, summary(s).get('flash_app_erases'), dt, w, resets, ack2 == [3], ack2)

# ---- 3. network parameters kept in flash: power loss during an update
def _pl_positive(c, at, label):
    s = c.sim('--startup-ms', 120000, '--reboot', '--powerloss-at', at, '--frame-ns', 0); b = c.bridge(); n = c.nrfutil(b.link)
    if not wait_log(s, r'POWER LOSS', 90): return 'FAIL', '%s: the power-loss point was never reached' % label
    why = re.search(r'POWER LOSS ([^\n]*)', text(s)).group(1); pk = re.search(r'power loss\) summary-before: data_pkts=(\d+)', text(s)) or wait_log(s, r'SIM-REBOOT boot=0 \(power loss\) summary-before: data_pkts=(\d+)', 5)
    if not wait_log(s, r'BOOT #1', 10): return 'FAIL', '%s: no reboot after the power loss' % label
    st = settings(c); kill(b, signal.SIGKILL); kill(n, signal.SIGKILL); fl = flash_bytes(c)
    st0 = ('bank_0=0x%X' % st['bank_0']) + (', app region first word 0x%08X' % struct.unpack_from('<I', fl, FLASH_APP)[0])
    back = wait_log(s, r'eth_dfu_init\(\) -> 1', 15, 2); dec = boot_lines(s)
    if not back or not dec or 'gpregret=0x00 eth_dfu=1 valid_app=0' not in dec[-1]: return 'FAIL', '%s (%s): after the power loss the device did NOT enter Ethernet DFU: %s; %s; log tail: %s' % (label, why, dec[-1:] , saved_txt(st, c.port), text(s)[-250:].replace('\n', ' | '))
    c.n += 10; b2 = c.bridge(); n2 = c.nrfutil(b2.link); rc = nuwait(n2, 150); src = wait_exit(s, 15); ok, im = image_ok(c); sm = summary(s); t = text(s)
    good = saved_ok(st, c.port) and 'power-on, RAM lost' in t and rc == 0 and src == 0 and ok and sm.get('violations') == '0' and 'RAM lost' in t
    return ('PASS' if good else 'FAIL'), '%s: power lost %s (after %s data packets); flash then: %s, %s; cold boot (RAM params and GPREGRET lost) -> "%s"; retry with nrfutil: rc=%s, sim rc=%s, %s; violations=%s' % (label, why, pk and pk.group(1), st0, saved_txt(st, c.port), dec[-1][15:], rc, src, im, sm.get('violations'))
def sc_P1(c): return _pl_positive(c, 'settings-saved:1', 'power loss right after the settings save that precedes the erase (application still intact, marked invalid)')
def sc_P2(c): return _pl_positive(c, 'erase:1', 'power loss after the first application page was erased')
def sc_P3(c): return _pl_positive(c, 'erase:37', 'power loss in the middle of the erase loop (page 37 of 75)')
def sc_P4(c): return _pl_positive(c, 'erase:74', 'power loss before the last application page erase (page 74 of 75)')
def sc_P5(c): return _pl_positive(c, 'data:1', 'power loss after the first data packet')
def sc_P6(c): return _pl_positive(c, 'data:300', 'power loss in the data phase (packet 300 of 600)')
def sc_P7(c): return _pl_positive(c, 'data:600', 'power loss after the last data packet (everything written, not validated or activated)')
def sc_P8(c):
    # power lost right after the final settings save: the update is done; the next power-on starts the new application and does not enter Ethernet DFU
    s = c.sim('--startup-ms', 120000, '--reboot', '--powerloss-at', 'settings-saved:2', '--frame-ns', 0); b = c.bridge(); n = c.nrfutil(b.link)
    if not wait_log(s, r'POWER LOSS', 90): return 'FAIL', 'power-loss point never reached'
    src = wait_exit(s, 15); nrc = nuwait(n, 20); ok, im = image_ok(c); sm = summary(s); dec = boot_lines(s)
    good = ok and src == 30 and sm.get('reason') == 'app_start' and dec and 'eth_dfu=0 valid_app=1' in dec[-1] and sm.get('eth_saved') == '0'
    return ('PASS' if good else 'FAIL'), 'power lost right after the settings save that marks the new application valid: cold boot "%s" -> %s (rc %s); %s' % (dec[-1][15:] if dec else '-', sm.get('reason'), src, im)

# a transfer that completes but fails the CRC check, ended by the host: the copy of the parameters is still in the settings page and the retry works
def sc_V1(c):
    s = c.sim('--startup-ms', 120000, '--reboot', '--frame-ns', 0); b = c.bridge(); n = c.nrfutil(b.link, HERE + '/data/fw_badcrc.zip'); rc = nuwait(n, 150)
    m = wait_log(s, r'DFU image_validate -> (0x[0-9a-f]+)', 20); st = settings(c); t = text(s)
    state = 'validate -> %s, activation %s, settings bank_0=0x%X, %s' % (m and m.group(1), (lambda a: 'refused (rc %s)' % a.group(1) if a and a.group(1) != '0x0' else 'DONE' if a else 'not attempted')(re.search(r'DFU image_activate -> (0x[0-9a-f]+)', t)), st['bank_0'], saved_txt(st, c.port))
    kill(b, signal.SIGTERM)    # the host goes away (clean close)
    if not wait_log(s, r'DEVICE RESET', 15) or not wait_log(s, r'eth_dfu_init\(\) -> 1', 10, 2): return 'FAIL', 'bad image: %s; but the device did not come back into Ethernet DFU: %s' % (state, t[-300:].replace('\n', ' | '))
    c.n += 10; b2, n2, rc2, dt = transfer(c); src = wait_exit(s, 15); ok, im = image_ok(c); dec = boot_lines(s)
    good = m and m.group(1) != '0x0' and 'image_activate -> 0x0' not in t and st['bank_0'] != 1 and saved_ok(st, c.port) and rc2 == 0 and src == 0 and ok and 'eth_dfu=1 valid_app=0' in dec[-1]
    return ('PASS' if good else 'FAIL'), 'package with one corrupted byte: %s (nrfutil itself reports %s: the legacy protocol has no final status); host closes, device resets and boots into Ethernet DFU again ("%s"); retry with the good package: nrfutil rc=%s sim rc=%s, %s' % (state, 'success' if rc == 0 else 'failure', dec[-1][15:], rc2, src, im)

# negative cases
def _lose_power_then_stop(c, at, *extra):
    """run until the power-loss point, WITHOUT reboot (sim exits rc 44): the flash image stays for the next start"""
    s = c.sim('--startup-ms', 120000, '--powerloss-at', at, '--frame-ns', 0, *extra); b = c.bridge(); n = c.nrfutil(b.link); src = wait_exit(s, 90); kill(b, signal.SIGKILL); kill(n, signal.SIGKILL); return s, src
def sc_N1(c):
    # power lost when the start packet arrives (nothing erased yet, application valid): next power-on starts the application
    s, src = _lose_power_then_stop(c, 'start:0'); h0 = md5(flash_bytes(c)); st = settings(c); st_txt = 'bank_0=0x%X, %s' % (st['bank_0'], saved_txt(st, c.port))
    c.n += 10; s2 = c.sim('--cold-boot', 0, keep_flash=True, tag='sim2', wait_init=False); src2 = wait_exit(s2, 10); t = text(s2); sm = summary(s2); dec = boot_lines(s2)
    good = src == 44 and h0 == md5(flash_bytes(c)) and src2 == 30 and sm.get('reason') == 'app_start' and 'eth_dfu=0 valid_app=1' in dec[-1] and 'eth_dfu_init' not in t
    return ('PASS' if good else 'FAIL'), 'power lost at the start packet (sim rc=%s): flash %s; settings %s; power-on: "%s" -> %s (rc %s), Ethernet DFU entered=%s' % (src, 'unchanged by the interrupted attempt' if h0 == md5(flash_bytes(c)) else 'CHANGED', st_txt, dec[-1][15:], sm.get('reason'), src2, 'eth_dfu_init' in t)
def sc_N2(c):
    # after a successful update the flash copy is gone: with RAM cleared and the application made invalid by other means the device must not enter Ethernet DFU
    s = c.sim('--startup-ms', 120000); b, n, rc, dt = transfer(c); src = wait_exit(s, 10); ok, im = image_ok(c)
    if not (rc == 0 and src == 0 and ok): return 'FAIL', 'update itself failed: nrfutil rc=%s sim rc=%s %s' % (rc, src, im)
    fl = bytearray(flash_bytes(c)); fl[FLASH_APP:FLASH_APP + 8] = b'\xff' * 8; open(c.dir + '/flash.bin', 'r+b').write(bytes(fl[:FLASH_APP + 8]))   # first two words of the application erased: bootloader_app_is_valid() says no
    c.n += 10; s2 = c.sim('--cold-boot', 0, keep_flash=True, tag='sim2', wait_init=False); src2 = wait_exit(s2, 10); t = text(s2); sm = summary(s2); dec = boot_lines(s2)
    good = src2 == 13 and sm.get('reason') == 'ble_ota' and 'eth_dfu=0 valid_app=0' in dec[-1] and 'eth_dfu_init' not in t and sm.get('eth_saved') == '0'
    return ('PASS' if good else 'FAIL'), 'update succeeded (%s). Then application invalidated, RAM params and GPREGRET cleared (power-on): "%s" -> %s (rc %s: BLE OTA DFU, as without Ethernet), Ethernet DFU entered=%s, eth copy in settings=%s' % (im, dec[-1][15:], sm.get('reason'), src2, 'eth_dfu_init' in t, sm.get('eth_saved'))
def sc_N3(c):
    # interrupted update, then the saved copy is damaged in different ways; and a double reset with an intact copy
    out = []; good = True
    s, src = _lose_power_then_stop(c, 'settings-saved:1'); base = flash_bytes(c); st = settings(c, base); out.append('flash after the power loss: ' + saved_txt(st, c.port))
    good &= src == 44 and saved_ok(st, c.port)
    def boot(label, fl, *extra, expect_eth):
        nonlocal good
        c.n += 10; open(c.dir + '/flash.bin', 'wb').write(fl); sx = c.spawn([SIM, '--port', str(c.port), '--flash', c.dir + '/flash.bin', '--state', c.dir + '/state.bin', '--cold-boot', '0', '--startup-ms', '20000', *map(str, extra)], 'sim_%s' % label.split()[0])
        wait_exit(sx, 6); t = text(sx); sm = summary(sx); dec = boot_lines(sx); eth = 'eth_dfu=1' in (dec[-1] if dec else ''); good &= eth == expect_eth
        if sx.poll() is None: kill(sx, signal.SIGKILL)
        out.append('%s -> "%s" (%s)%s' % (label, dec[-1][15:] if dec else t[-100:], sm.get('reason') or 'killed while listening', '' if eth == expect_eth else ' UNEXPECTED'))
        return sx
    boot('control, intact copy', base, expect_eth=True)
    off = FLASH_SET + 28
    for label, pos in (('one bit of the IP flipped', off + 4), ('port byte flipped', off + 20), ('crc byte flipped', off + 28), ('magic byte flipped', off)):
        fl = bytearray(base); fl[pos] ^= 0x01; boot(label, bytes(fl), expect_eth=False)
    fl = bytearray(base); fl[off:off + 32] = b'\xff' * 32; boot('copy erased (0xFF)', bytes(fl), expect_eth=False)
    boot('intact copy but double reset', base, '--double-reset', expect_eth=False)
    boot('intact copy but the application is valid again (bank_0 restored)', bytes(base[:FLASH_SET]) + struct.pack('<HHH', 1, 0, 0xFF) + bytes(base[FLASH_SET + 6:]), expect_eth=False)
    return ('PASS' if good else 'FAIL'), '; '.join(out)
def sc_N4(c):
    # interrupted update, power-on enters Ethernet DFU from the flash copy; nobody connects: startup timeout -> reset keeps the RAM params, so it stays in Ethernet DFU (twice more)
    s, src = _lose_power_then_stop(c, 'erase:10'); c.n += 10
    s2 = c.sim('--cold-boot', 0, '--startup-ms', 2500, '--reboot', keep_flash=True, tag='sim2', wait_init=False); m = wait_log(s2, r'eth_dfu_init\(\) -> 1', 25, 3); dec = boot_lines(s2); st = settings(c)
    good = bool(m) and src == 44 and len(dec) == 3 and 'eth_dfu=1 valid_app=0' in dec[0] and saved_ok(st, c.port)
    return ('PASS' if good else 'FAIL'), 'power-on after the loss (cold), startup timeout 2.5 s, nobody connects: boot decisions %s; Ethernet DFU entered %s times; %s' % ([d[15:] for d in dec], len(re.findall(r'eth_dfu_init\(\) -> 1', text(s2))), saved_txt(st, c.port))

# power loss inside a settings page write: documents what the bootloader cannot recover (no network parameters survive, or no valid application)
def _unrecov(c, at, label, early):
    s, src = _lose_power_then_stop(c, at); st = settings(c); fl = flash_bytes(c); c.n += 10
    s2 = c.sim('--cold-boot', 0, keep_flash=True, tag='sim2', wait_init=False); src2 = wait_exit(s2, 8); t = text(s2); sm = summary(s2); dec = boot_lines(s2)
    desc = 'bank_0=0x%X, %s, app first word 0x%08X' % (st['bank_0'], saved_txt(st, c.port), struct.unpack_from('<I', fl, FLASH_APP)[0])
    if sm.get('reason') == 'app_start': out = 'next power-on starts the application (rc %s)' % src2
    else: out = 'next power-on: "%s" -> %s (rc %s)' % (dec[-1][15:] if dec else '-', sm.get('reason'), src2)
    return 'INFO', '%s: power lost %s; flash: %s; %s' % (label, re.search(r'POWER LOSS ([^\n]*)', text(s)).group(1) if 'POWER LOSS' in text(s) else '?', desc, out)
def sc_U1(c): return _unrecov(c, 'settings-erased:1', 'settings page erased, not yet rewritten, in the save BEFORE the application erase', True)
def sc_U2(c): return _unrecov(c, 'settings-torn:1', 'save before the erase torn (first 7 of 15 words written)', True)
def sc_U3(c): return _unrecov(c, 'settings-erased:2', 'settings page erased, not yet rewritten, in the final save (new image complete and CRC-validated)', False)
def sc_U4(c): return _unrecov(c, 'settings-torn:2', 'final save torn (first 7 of 15 words written)', False)

# ---- 4. slot power cycle when the chip does not answer
def _chip_up(c, label, *args, ready=None, upload=True, expect_cycles=0, expect_hw=0):
    s = c.sim('--startup-ms', 60000, *args, *(['--ready-ms', ready] if ready else []), wait_init=False); m = wait_log(s, r'eth_dfu_init\(\) -> (\d) in ([\d.]+) ms', 12)
    if not m or m.group(1) != '1': return False, '%s: init failed: %s' % (label, text(s)[-200:].replace('\n', ' | '))
    if upload:
        b, n, rc, dt = transfer(c); src = wait_exit(s, 15); ok, im = image_ok(c); sm = summary(s)
    else:
        time.sleep(1.0); s.send_signal(signal.SIGTERM); src = wait_exit(s, 5); sm = summary(s); rc = 0; ok = True; im = 'no upload'
    good = rc == 0 and ok and (src == 0 or not upload) and sm.get('pwr_cycles') == str(expect_cycles) and sm.get('resets_hw') == str(expect_hw) and sm.get('spi_early') == '0' and sm.get('violations') == '0' and sm.get('pin_power_en') == '1'
    return good, '%s: init ok after %s ms, power cycles=%s (expect %d), hw resets=%s (expect %d), SPI accesses earlier than 61 ms after power-on/reset=%s, violations=%s%s' % (label, m.group(2), sm.get('pwr_cycles'), expect_cycles, sm.get('resets_hw'), expect_hw, sm.get('spi_early'), sm.get('violations'), '; upload: nrfutil rc=%s sim rc=%s %s' % (rc, src, im) if upload else '')
def sc_T1(c): g, e = _chip_up(c, 'chip latched until power-cycled once (ignores soft and hardware reset), ready 61 ms after power-on', '--latch', 1, expect_cycles=1, expect_hw=1); return ('PASS' if g else 'FAIL'), e
def sc_T2(c): g, e = _chip_up(c, 'chip latched until power-cycled 3 times (found in the last round)', '--latch', 3, '--latch-miso', 0, expect_cycles=3, expect_hw=3); return ('PASS' if g else 'FAIL'), e
def sc_T3(c):
    out = []; good = True
    for i, (lat, miso) in enumerate(((4, 0xFF), (9, 0x00))):
        c.port += 1; s = c.sim('--latch', lat, '--latch-miso', miso, '--startup-ms', 5000, tag='sim%d' % i, wait_init=False); src = wait_exit(s, 15); t = text(s); sm = summary(s); m = re.search(r'eth_dfu_init\(\) -> (\d) in ([\d.]+) ms', t)
        g = src == 12 and m and m.group(1) == '0' and sm.get('pwr_cycles') == '3' and sm.get('pin_power_en') == '1' and sm.get('spi_early') == '0' and sm.get('violations') == '0'; good &= bool(g)
        out.append('latched until %d cycles (MISO 0x%02X): init -> %s in %s ms, power cycles=%s (expect exactly 3), hw resets=%s, POWER_EN at exit=%s, sim rc=%s (12 = init failed)' % (lat, miso, m and m.group(1), m and m.group(2), sm.get('pwr_cycles'), sm.get('resets_hw'), sm.get('pin_power_en'), src))
    return ('PASS' if good else 'FAIL'), '; '.join(out)
def sc_T4(c):
    # harness self-check of the model: a latch that needs the slot off for 150 ms is not cleared by the 100 ms the bootloader uses
    s = c.sim('--latch', 1, '--latch-off-ms', 150, '--startup-ms', 5000, wait_init=False); src = wait_exit(s, 15); sm = summary(s)
    return ('PASS' if src == 12 and sm.get('pwr_cycles') == '3' and sm.get('pwr_cycles_ineffective') == '3' else 'FAIL'), 'model self-check: latch needs >= 150 ms power-off, the bootloader switches off for ~100 ms: init fails after %s power cycles, %s of them without effect (shortest power-off seen %s ms) (sim rc=%s). Shows that the model reacts to the off time' % (sm.get('pwr_cycles'), sm.get('pwr_cycles_ineffective'), sm.get('min_off_ms'), src)
def sc_T5(c):
    out = []; good = True
    for i, rd in enumerate((61, 200)):
        c.port += 1; g, e = _chip_up(c, 'healthy chip, ready %d ms after power-on' % rd, ready=rd, upload=False, expect_cycles=0, expect_hw=0); good &= g; out.append(e)
    return ('PASS' if good else 'FAIL'), '; '.join(out)

OLD = ['A', 'A0', 'B1', 'B2', 'B3', 'C', 'D', 'E1', 'E2', 'F', 'G', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'H7', 'I1', 'I2', 'I3', 'I4', 'I5', 'W1', 'W2', 'W3', 'W4', 'W5']
NEW = ['R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'Q1', 'Q2', 'Q3', 'Q4', 'Q5', 'P1', 'P2', 'P3', 'P4', 'P5', 'P6', 'P7', 'P8', 'V1', 'N1', 'N2', 'N3', 'N4', 'U1', 'U2', 'U3', 'U4', 'T1', 'T2', 'T3', 'T4', 'T5']
ORDER = OLD + NEW
def run(i, name):
    c = Ctx(name, 18100 + i * 10); t = time.time()
    try: st, ev = globals()['sc_' + name](c)
    except Exception: st, ev = 'FAIL', 'harness exception: ' + traceback.format_exc().replace('\n', ' | ')[-600:]
    finally: c.cleanup()
    line = '%-7s %-3s (%.0fs) %s' % (st, name, time.time() - t, ev); open('%s/result.txt' % c.dir, 'w').write(line + '\n'); return st, line

if __name__ == '__main__':
    a = sys.argv[1:]; j = 8
    if a[:1] == ['--list']: print(' '.join(ORDER)); sys.exit(0)
    if a[:1] == ['-j']: j = int(a[1]); a = a[2:]
    names = a or ORDER; unknown = [n for n in names if n not in ORDER]
    if unknown: sys.exit('unknown scenario(s) %s; known: %s' % (unknown, ' '.join(ORDER)))
    os.makedirs(RUN, exist_ok=True); cnt = {}
    with cf.ThreadPoolExecutor(j) as ex:
        for st, line in ex.map(lambda t: run(*t), [(ORDER.index(n), n) for n in names]):
            print(line, flush=True); cnt[st] = cnt.get(st, 0) + 1
    print('# scenarios: ' + ', '.join('%d %s' % (v, k) for k, v in sorted(cnt.items())), flush=True)
    sys.exit(1 if cnt.get('FAIL') or cnt.get('FINDING') else 0)
