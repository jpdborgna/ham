// A fake of the Ethernet bootloader's DFU port: a WebSocket server (RFC 6455,
// binary frames only) speaking the legacy serial DFU protocol (HCI packets in
// SLIP frames), with switchable misbehaviours. Dependency-free (node:net,
// node:crypto). Use it as a module or from the command line:
//
//   node fake-bootloader.mjs --port P [--ack-delay MS] [--no-close-on-stop]
//        [--behaviour NAME[:ARG]]...      (prints "listening <port>" when ready)
//
// Options of startFakeBootloader(opts) and the matching --behaviour names:
//   port            0 = ephemeral                                   --port
//   host            default 127.0.0.1                               --host
//   ackDelay        ms before each ack                              --ack-delay
//   closeOnStop     close the connection after the STOP packet,     --no-close-on-stop
//                   which is how the real bootloader confirms (default true)
//   closeDelay      ms between the STOP ack and closing        (module only)
//   wrongAckAt N    ack packet N (1-based) with a wrong number      wrong-ack:N
//   splitAcks       every ack byte in its own WebSocket message     split-acks
//   fragmentAcks    ack in several WebSocket frames of one message  fragment-acks
//   coalesceAcks    ack surrounded by extra SLIP delimiters, in     coalesce-acks
//                   one message (the client must ignore empty frames)
//   closeAtPacket N drop the TCP connection when packet N arrives   close-at:N
//   neverAck        receive but never answer                        never-ack
//   refuseFor MS    ECONNREFUSED for the first MS ms                refuse-for:MS
//
// Result: { port, close(), received: {start, init, data, stop}, events, ... }
//   received.start  Buffer: payload of the START packet (opcode, mode, sd, bl, app size; 20 bytes)
//   received.init   Buffer: INIT payload without opcode and without the 2 pad bytes (= the .dat)
//   received.data   Buffer: all DATA payloads concatenated (= the firmware image)
//   received.stop   boolean
//   events          [{t, type, ...}] connect, packet, ack, bad-packet, close, ...
import net from 'node:net';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';

function crc16(bytes) {
  let crc = 0xFFFF;
  for (const b of bytes) {
    crc = ((crc >> 8) & 0xFF) | ((crc << 8) & 0xFF00);
    crc ^= b;
    crc ^= (crc & 0xFF) >> 4;
    crc ^= (crc << 8) << 4;
    crc ^= ((crc & 0xFF) << 4) << 1;
    crc &= 0xFFFF;
  }
  return crc;
}

// Pure HCI ack: C0 <hdr: ack number in bits 3..5, type 0, length 0, checksum> C0
export function ackFrame(ackNumber) {
  const b0 = (ackNumber & 7) << 3;
  return Buffer.from([0xC0, b0, 0, 0, (~b0 + 1) & 0xFF, 0xC0]);
}

function wsFrame(opcode, payload, fin = true) {
  const n = payload.length;
  const head = n < 126 ? Buffer.from([(fin ? 0x80 : 0) | opcode, n])
    : Buffer.from([(fin ? 0x80 : 0) | opcode, 126, n >> 8, n & 0xFF]);
  return Buffer.concat([head, payload]);
}

export async function startFakeBootloader(opts = {}) {
  const o = { host: '127.0.0.1', port: 0, ackDelay: 0, closeOnStop: true, ...opts };
  const t0 = Date.now();
  const events = [];
  const log = (type, extra = {}) => events.push({ t: Date.now() - t0, type, ...extra });
  const received = { start: null, init: null, data: Buffer.alloc(0), stop: false };
  const sockets = new Set();
  const timers = new Set();
  let packets = 0;  // HCI packets received over all connections

  const later = (ms, fn) => {
    if (!ms) return fn();
    const t = setTimeout(() => { timers.delete(t); fn(); }, ms);
    timers.add(t);
  };

  function onPacket(sock, body) {
    // body = SLIP-decoded: 4 header bytes, payload, 2 CRC bytes
    if (body.length < 6 || ((body[0] + body[1] + body[2] + body[3]) & 0xFF) !== 0
        || crc16(body.subarray(0, body.length - 2)) !== (body[body.length - 2] | (body[body.length - 1] << 8))) {
      log('bad-packet', { length: body.length });
      return;
    }
    const seq = body[0] & 7;
    const payload = body.subarray(4, body.length - 2);
    const n = ++packets;
    const op = payload.length >= 4 ? payload.readUInt32LE(0) : -1;
    log('packet', { n, seq, op, length: payload.length });
    if (op === 3) received.start = Buffer.from(payload);
    else if (op === 1) received.init = Buffer.from(payload.subarray(4, Math.max(4, payload.length - 2)));
    else if (op === 4) received.data = Buffer.concat([received.data, payload.subarray(4)]);
    else if (op === 5) received.stop = true;

    if (o.closeAtPacket === n) { log('drop', { n }); sock.destroy(); return; }
    if (o.neverAck) return;
    let ack = (seq + 1) % 8;
    if (o.wrongAckAt === n) ack = seq;  // what a device still expecting this packet would answer
    later(o.ackDelay, () => {
      if (sock.destroyed) return;
      sendAck(sock, ack);
      log('ack', { n, ack });
      if (op === 5 && o.closeOnStop) {
        later(o.closeDelay, () => {
          if (sock.destroyed) return;
          log('close-after-stop');
          sock.write(wsFrame(8, Buffer.from([0x03, 0xE8])));
          sock.end();
        });
      }
    });
  }

  function sendAck(sock, ack) {
    const frame = ackFrame(ack);
    if (o.splitAcks) {
      for (const b of frame) sock.write(wsFrame(2, Buffer.from([b])));
    } else if (o.fragmentAcks) {
      const mid = frame.length >> 1;
      sock.write(Buffer.concat([wsFrame(2, frame.subarray(0, 2), false), wsFrame(0, frame.subarray(2, mid), false), wsFrame(0, frame.subarray(mid))]));
    } else if (o.coalesceAcks) {
      sock.write(wsFrame(2, Buffer.concat([Buffer.from([0xC0, 0xC0]), frame, Buffer.from([0xC0])])));
    } else {
      sock.write(wsFrame(2, frame));
    }
  }

  const server = net.createServer((sock) => {
    sockets.add(sock);
    sock.on('close', () => { sockets.delete(sock); log('close'); });
    sock.on('error', () => {});
    log('connect');
    let buf = Buffer.alloc(0);
    let upgraded = false;
    let message = [];       // fragments of the current WS message
    // SLIP decoder state
    let inFrame = false, frame = [], esc = false;

    const slip = (bytes) => {
      for (const b of bytes) {
        if (b === 0xC0) {
          if (inFrame && frame.length) onPacket(sock, Buffer.from(frame));
          inFrame = true; frame = []; esc = false;
        } else if (!inFrame) {
          continue;
        } else if (esc) {
          frame.push(b === 0xDC ? 0xC0 : b === 0xDD ? 0xDB : b); esc = false;
        } else if (b === 0xDB) {
          esc = true;
        } else frame.push(b);
      }
    };

    sock.on('data', (chunk) => {
      buf = Buffer.concat([buf, chunk]);
      if (!upgraded) {
        const end = buf.indexOf('\r\n\r\n');
        if (end < 0) return;
        const m = /sec-websocket-key:\s*(\S+)/i.exec(buf.subarray(0, end).toString('latin1'));
        if (!m) { sock.destroy(); return; }
        const accept = crypto.createHash('sha1').update(m[1] + WS_GUID).digest('base64');
        sock.write('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n' +
          `Sec-WebSocket-Accept: ${accept}\r\n\r\n`);
        upgraded = true;
        buf = buf.subarray(end + 4);
      }
      for (;;) {
        if (buf.length < 2) return;
        const fin = !!(buf[0] & 0x80), opcode = buf[0] & 0x0F, masked = !!(buf[1] & 0x80);
        let len = buf[1] & 0x7F, p = 2;
        if (len === 126) { if (buf.length < 4) return; len = buf.readUInt16BE(2); p = 4; }
        else if (len === 127) { if (buf.length < 10) return; len = Number(buf.readBigUInt64BE(2)); p = 10; }
        const need = p + (masked ? 4 : 0) + len;
        if (buf.length < need) return;
        const payload = Buffer.from(buf.subarray(p + (masked ? 4 : 0), need));
        if (masked) { const k = buf.subarray(p, p + 4); for (let i = 0; i < len; i++) payload[i] ^= k[i & 3]; }
        buf = buf.subarray(need);
        if (opcode === 8) { sock.end(wsFrame(8, payload.subarray(0, 2))); return; }
        if (opcode === 9) { sock.write(wsFrame(10, payload)); continue; }
        if (opcode === 10) continue;
        message.push(payload);
        if (fin) { slip(Buffer.concat(message)); message = []; }
      }
    });
  });

  const listen = (port) => new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, o.host, () => { server.off('error', reject); resolve(server.address().port); });
  });

  let port = await listen(o.port);
  if (o.refuseFor) {
    // Really refuse: stop listening, and listen again on the same port later
    await new Promise((r) => server.close(r));
    log('refusing', { ms: o.refuseFor });
    later(o.refuseFor, () => { listen(port).then(() => log('listening', { port })).catch((e) => log('listen-failed', { message: e.message })); });
  }

  return {
    port, events, received,
    get packets() { return packets; },
    get connections() { return events.filter((e) => e.type === 'connect').length; },
    async close() {
      for (const t of timers) clearTimeout(t);
      timers.clear();
      for (const s of sockets) s.destroy();
      await new Promise((r) => (server.listening ? server.close(() => r()) : r()));
    },
  };
}

// ---------------------------------------------------------------- command line
if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const a = process.argv.slice(2);
  const opts = {};
  const behaviour = (spec) => {
    const [name, arg] = spec.split(':');
    const n = Number(arg);
    switch (name) {
      case 'normal': break;
      case 'wrong-ack': opts.wrongAckAt = n; break;
      case 'split-acks': opts.splitAcks = true; break;
      case 'fragment-acks': opts.fragmentAcks = true; break;
      case 'coalesce-acks': opts.coalesceAcks = true; break;
      case 'close-at': opts.closeAtPacket = n; break;
      case 'never-ack': opts.neverAck = true; break;
      case 'no-close-on-stop': opts.closeOnStop = false; break;
      case 'refuse-for': opts.refuseFor = n; break;
      default: console.error(`unknown behaviour ${name}`); process.exit(2);
    }
  };
  for (let i = 0; i < a.length; i++) {
    if (a[i] === '--port') opts.port = Number(a[++i]);
    else if (a[i] === '--host') opts.host = a[++i];
    else if (a[i] === '--ack-delay') opts.ackDelay = Number(a[++i]);
    else if (a[i] === '--no-close-on-stop') opts.closeOnStop = false;
    else if (a[i] === '--behaviour') behaviour(a[++i]);
    else { console.error(`unknown option ${a[i]}`); process.exit(2); }
  }
  const s = await startFakeBootloader(opts);
  console.log(`listening ${s.port}`);
  process.on('SIGINT', () => s.close().then(() => process.exit(0)));
  process.on('SIGTERM', () => s.close().then(() => process.exit(0)));
}
