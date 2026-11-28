// ethDfuUpload against the fake bootloader (fake-bootloader.mjs): normal upload, protocol
// violations, connection problems, cancellation at every stage.
import test, { describe } from 'node:test';
import assert from 'node:assert/strict';
import net from 'node:net';
import { ethDfuUpload, EthDfuError } from './lib.mjs';
import { startFakeBootloader } from './fake-bootloader.mjs';
import { patterned, makeDat } from './zip.mjs';

const now = () => performance.now();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const url = (s) => `ws://127.0.0.1:${s.port}`;
const pkgOf = (bin) => ({ bin: Uint8Array.from(bin), dat: Uint8Array.from(makeDat(bin)) });
const SMALL = () => pkgOf(patterned(2048, 7));         // 4 data packets, ~1 s upload
const BIG = () => pkgOf(patterned(40 * 1024, 9));      // 80 data packets
/** Many 0xC0 / 0xDB bytes: every packet needs SLIP escaping. */
const NASTY = () => pkgOf(Buffer.from(Array.from({ length: 3000 }, (_, i) => (i % 3 === 0 ? 0xC0 : i % 3 === 1 ? 0xDB : i & 0xFF))));
const PROMPT = 300;   // ms a cancel may take to show

async function withServer(opts, fn) {
  const s = await startFakeBootloader(opts);
  try { return await fn(s); } finally { await s.close(); }
}
/** A port nothing listens on. */
async function freePort() {
  const srv = net.createServer();
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  const { port } = srv.address();
  await new Promise((r) => srv.close(r));
  return port;
}
/** Accepts TCP connections and never says anything (a black hole). */
async function silentServer() {
  const socks = new Set();
  const srv = net.createServer((s) => { socks.add(s); s.on('error', () => {}); s.on('close', () => socks.delete(s)); });
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  return { port: srv.address().port, close: () => { for (const s of socks) s.destroy(); return new Promise((r) => srv.close(r)); } };
}
/** Run an upload, recording callbacks and timing. */
function run(u, pkg, opts = {}) {
  const r = { stages: [], texts: [], progress: [], t0: now() };
  r.promise = ethDfuUpload(u, pkg, {
    ...opts,
    onStatus: (text, stage) => { r.stages.push(stage); r.texts.push(text); opts.onStatus?.(text, stage); },
    onProgress: (a, b) => { r.progress.push([a, b]); opts.onProgress?.(a, b); },
  }).then((v) => { r.t1 = now(); r.value = v; return r; }, (e) => { r.t1 = now(); r.error = e; return r; });
  return r.promise;
}
const assertCancelled = (r, abortedAt) => {
  assert.ok(r.error instanceof EthDfuError, `expected EthDfuError, got ${r.error ?? 'a result: ' + r.value}`);
  assert.equal(r.error.code, 'cancelled');
  assert.ok(r.t1 - abortedAt < PROMPT, `cancel took ${Math.round(r.t1 - abortedAt)} ms`);
};

// Resources still open after everything has finished (the test process itself must exit unaided)
const count = (kind) => process.getActiveResourcesInfo().filter((x) => x === kind).length;
async function assertQuiet(baseline) {
  for (let i = 0; i < 40 && (count('TCPSocketWrap') > baseline.sockets || count('TCPServerWrap') > baseline.servers); i++) await sleep(25);
  assert.ok(count('TCPSocketWrap') <= baseline.sockets, 'a TCP socket is still open');
  assert.ok(count('TCPServerWrap') <= baseline.servers, 'a TCP server is still listening');
}
const baseline = () => ({ sockets: count('TCPSocketWrap'), servers: count('TCPServerWrap') });

describe('successful uploads', () => {
  test('full upload: image, start, init, stop, stages, progress; returns true', async () => {
    const b = baseline();
    await withServer({}, async (s) => {
      const pkg = pkgOf(patterned(5000, 3));   // not a multiple of 512
      const r = await run(url(s), pkg);
      assert.equal(r.error, undefined, String(r.error));
      assert.equal(r.value, true);
      assert.deepEqual(s.received.data, Buffer.from(pkg.bin), 'image differs');
      assert.equal(s.received.start.length, 20);
      assert.equal(s.received.start.readUInt32LE(0), 3, 'START opcode');
      assert.equal(s.received.start.readUInt32LE(4), 4, 'update mode: application');
      assert.equal(s.received.start.readUInt32LE(8), 0, 'softdevice size');
      assert.equal(s.received.start.readUInt32LE(12), 0, 'bootloader size');
      assert.equal(s.received.start.readUInt32LE(16), pkg.bin.length, 'application size');
      assert.deepEqual(s.received.init, Buffer.from(pkg.dat), 'init packet (.dat)');
      assert.equal(s.received.stop, true);
      // packets: start, init, ceil(5000/512)=10 data, stop; sequence numbers 1,2,..,7,0,1,..
      const pk = s.events.filter((e) => e.type === 'packet');
      assert.deepEqual(pk.map((e) => e.op), [3, 1, ...Array(10).fill(4), 5]);
      assert.deepEqual(pk.map((e) => e.seq), pk.map((_, i) => (i + 1) % 8));
      assert.equal(s.events.filter((e) => e.type === 'bad-packet').length, 0);
      // stages
      assert.deepEqual(r.stages, ['connect', 'erase', 'send', 'activate']);
      assert.ok(r.texts.every((t) => typeof t === 'string' && t.length > 3));
      // progress
      assert.equal(r.progress.length, 10);
      assert.ok(r.progress.every(([, total]) => total === 5000));
      for (let i = 1; i < r.progress.length; i++) assert.ok(r.progress[i][0] > r.progress[i - 1][0], 'progress must increase');
      assert.deepEqual(r.progress.at(-1), [5000, 5000]);
      assert.deepEqual(r.progress[0], [512, 5000]);
    });
    await assertQuiet(b);
  });

  test('image of exactly N*512 bytes and a single-packet image', async () => {
    for (const n of [512, 1024, 4]) {
      await withServer({}, async (s) => {
        const pkg = pkgOf(patterned(n, n));
        const r = await run(url(s), pkg);
        assert.equal(r.value, true, String(r.error));
        assert.deepEqual(s.received.data, Buffer.from(pkg.bin));
        assert.deepEqual(r.progress.at(-1), [n, n]);
        assert.equal(r.progress.length, Math.ceil(n / 512));
      });
    }
  });

  test('image full of 0xC0 / 0xDB bytes (SLIP escaping)', async () => {
    await withServer({}, async (s) => {
      const pkg = NASTY();
      const r = await run(url(s), pkg);
      assert.equal(r.value, true, String(r.error));
      assert.deepEqual(s.received.data, Buffer.from(pkg.bin));
    });
  });

  test('works with a Uint8Array subarray as image (byteOffset != 0)', async () => {
    await withServer({}, async (s) => {
      const base = patterned(4096, 5);
      const pkg = { bin: new Uint8Array(base.buffer, base.byteOffset + 8, 2048), dat: makeDat(base) };
      assert.equal(await ethDfuUpload(url(s), pkg), true);
      assert.deepEqual(s.received.data, base.subarray(8, 8 + 2048));
    });
  });

  test('a slow device (every ack delayed 30 ms) still works', async () => {
    await withServer({ ackDelay: 30 }, async (s) => {
      const pkg = SMALL();
      const r = await run(url(s), pkg);
      assert.equal(r.value, true, String(r.error));
      assert.deepEqual(s.received.data, Buffer.from(pkg.bin));
    });
  });

  test('two uploads in a row to the same device', async () => {
    await withServer({}, async (s) => {
      for (let i = 0; i < 2; i++) assert.equal(await ethDfuUpload(url(s), SMALL()), true);
      assert.equal(s.connections, 2);
    });
  });

  test('works without any callbacks or options', async () => {
    await withServer({}, async (s) => { assert.equal(await ethDfuUpload(url(s), SMALL()), true); });
  });

  test('device that confirms late (closes 1 s after STOP) -> true', async () => {
    await withServer({ closeDelay: 1000 }, async (s) => {
      const r = await run(url(s), SMALL());
      assert.equal(r.value, true);
    });
  });

  test('no close after STOP: everything acknowledged but unconfirmed -> false after ~5 s', async () => {
    await withServer({ closeOnStop: false }, async (s) => {
      const pkg = SMALL();
      const r = await run(url(s), pkg);
      assert.equal(r.error, undefined);
      assert.equal(r.value, false);
      assert.equal(s.received.stop, true);
      assert.deepEqual(s.received.data, Buffer.from(pkg.bin));
      const confirmWait = r.t1 - r.t0;
      assert.ok(confirmWait > 5000 && confirmWait < 8000, `took ${Math.round(confirmWait)} ms`);
      await sleep(100);   // the client must close its side
      assert.equal(s.events.filter((e) => e.type === 'close').length, 1, 'client left the connection open');
    });
  });
});

describe('acknowledgement framing', () => {
  for (const [name, opts] of [
    ['every ack byte in its own WebSocket message', { splitAcks: true }],
    ['each ack fragmented over several WebSocket frames', { fragmentAcks: true }],
    ['acks surrounded by extra SLIP delimiters in one message', { coalesceAcks: true }],
    ['split acks and a delay', { splitAcks: true, ackDelay: 5 }],
  ]) {
    test(name, async () => {
      await withServer(opts, async (s) => {
        const pkg = SMALL();
        const r = await run(url(s), pkg);
        assert.equal(r.value, true, String(r.error));
        assert.deepEqual(s.received.data, Buffer.from(pkg.bin));
      });
    });
  }
});

describe('protocol violations and lost connections', () => {
  for (const n of [1, 2, 3, 5]) {
    test(`ack out of sequence at packet ${n} -> error`, async () => {
      await withServer({ wrongAckAt: n }, async (s) => {
        const r = await run(url(s), SMALL());
        assert.ok(r.error instanceof EthDfuError, String(r.value));
        assert.match(r.error.message, /out of sequence/);
        assert.equal(r.error.code, undefined);
        assert.equal(s.packets, n, 'nothing may be sent after the bad ack');
      });
    });
  }
  test('wrong ack on the STOP packet -> error', async () => {
    await withServer({ wrongAckAt: 2 + 4 + 1 }, async (s) => {   // start, init, 4 data, stop
      const r = await run(url(s), SMALL());
      assert.match(r.error?.message ?? String(r.value), /out of sequence/);
    });
  });
  for (const n of [1, 2, 3, 6, 7]) {   // 7 = the STOP packet of SMALL()
    test(`connection dropped when packet ${n} arrives -> "Lost the connection"`, async () => {
      const b = baseline();
      await withServer({ closeAtPacket: n }, async (s) => {
        const r = await run(url(s), SMALL());
        assert.ok(r.error instanceof EthDfuError, String(r.value));
        assert.match(r.error.message, /Lost the connection/);
        assert.equal(s.packets, n);
      });
      await assertQuiet(b);
    });
  }
  test('device that never acknowledges -> timeout error after ~5 s', async () => {
    const b = baseline();
    await withServer({ neverAck: true }, async (s) => {
      const r = await run(url(s), SMALL());
      assert.ok(r.error instanceof EthDfuError, String(r.value));
      assert.match(r.error.message, /No answer from the device/);
      const dt = r.t1 - r.t0;
      assert.ok(dt > 4800 && dt < 7000, `took ${Math.round(dt)} ms`);
      assert.equal(s.packets, 1);
    });
    await assertQuiet(b);
  });
  test('device that answers too slowly (6 s) -> timeout error', async () => {
    await withServer({ ackDelay: 6000 }, async (s) => {
      const r = await run(url(s), SMALL());
      assert.match(r.error?.message ?? String(r.value), /No answer from the device/);
    });
  });
});

describe('connecting', () => {
  test('port that opens late: the connection is retried', async () => {
    await withServer({ refuseFor: 1500 }, async (s) => {
      const pkg = SMALL();
      const r = await run(url(s), pkg, { connectTimeout: 15000 });
      assert.equal(r.error, undefined, String(r.error));
      assert.equal(r.value, true);
      assert.ok(r.t1 - r.t0 > 1500, 'finished before the port opened?');
      assert.deepEqual(s.received.data, Buffer.from(pkg.bin));
      assert.equal(s.connections, 1, 'refused attempts must not reach the server');
    });
  });
  test("port that never opens + short connectTimeout -> code 'unreachable' with a helpful message", async () => {
    const port = await freePort();
    const r = await run(`ws://127.0.0.1:${port}`, SMALL(), { connectTimeout: 1500 });
    assert.ok(r.error instanceof EthDfuError, String(r.value));
    assert.equal(r.error.code, 'unreachable');
    assert.ok(r.error.message.includes(`127.0.0.1:${port}`), r.error.message);
    assert.ok(r.error.message.includes(`TCP ${port}`), r.error.message);
    assert.ok(r.error.message.includes('5 minutes'), r.error.message);
    const dt = r.t1 - r.t0;
    assert.ok(dt >= 1000 && dt < 3000, `took ${Math.round(dt)} ms`);
    assert.deepEqual(r.stages, ['connect']);
  });
  test('connectTimeout 0 -> one attempt, then unreachable', async () => {
    const port = await freePort();
    const r = await run(`ws://127.0.0.1:${port}`, SMALL(), { connectTimeout: 0 });
    assert.equal(r.error?.code, 'unreachable');
    assert.ok(r.t1 - r.t0 < 1000);
  });
  test('black-hole host (TCP accepted, no WebSocket answer) -> unreachable after the attempt timeout (~3 s)', async () => {
    const b = baseline();
    const hole = await silentServer();
    try {
      const r = await run(`ws://127.0.0.1:${hole.port}`, SMALL(), { connectTimeout: 1000 });
      assert.equal(r.error?.code, 'unreachable', String(r.error ?? r.value));
      const dt = r.t1 - r.t0;
      assert.ok(dt > 2500 && dt < 5000, `took ${Math.round(dt)} ms`);
    } finally { await hole.close(); }
    await assertQuiet(b);
  });
  test('server that is not a WebSocket server (plain HTTP 200) -> unreachable', async () => {
    const srv = net.createServer((s) => { s.on('error', () => {}); s.on('data', () => s.end('HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi')); });
    await new Promise((r) => srv.listen(0, '127.0.0.1', r));
    try {
      const r = await run(`ws://127.0.0.1:${srv.address().port}`, SMALL(), { connectTimeout: 1500 });
      assert.equal(r.error?.code, 'unreachable');
    } finally { await new Promise((r) => srv.close(r)); }
  });
  test('invalid addresses -> EthDfuError, nothing started', async () => {
    for (const u of ['', 'not a url', 'http://127.0.0.1:1', 'https://example.com', 'ftp://x', 'ws://', '127.0.0.1:80', undefined, null, 42]) {
      const stages = [];
      await assert.rejects(ethDfuUpload(u, SMALL(), { onStatus: (_, s) => stages.push(s) }),
        (e) => e instanceof EthDfuError && /Invalid device address/.test(e.message) && e.code === undefined, `url ${JSON.stringify(u)}`);
      assert.deepEqual(stages, [], 'no status before the address is validated');
    }
  });
});

describe('cancel', () => {
  test('already-aborted signal -> cancelled at once, never connects', async () => {
    await withServer({}, async (s) => {
      const ac = new AbortController(); ac.abort();
      const t = now();
      const r = await run(url(s), SMALL(), { signal: ac.signal });
      assertCancelled(r, t);
      assert.equal(s.connections, 0);
    });
  });
  test('while retrying a closed port (during the 1 s sleep between attempts)', async () => {
    const port = await freePort();
    const ac = new AbortController();
    const p = run(`ws://127.0.0.1:${port}`, SMALL(), { signal: ac.signal, connectTimeout: 60000 });
    await sleep(400);
    const t = now(); ac.abort();
    assertCancelled(await p, t);
  });
  test('while a connection attempt is pending (black-hole host)', async () => {
    const b = baseline();
    const hole = await silentServer();
    try {
      const ac = new AbortController();
      const p = run(`ws://127.0.0.1:${hole.port}`, SMALL(), { signal: ac.signal, connectTimeout: 60000 });
      await sleep(500);
      const t = now(); ac.abort();
      assertCancelled(await p, t);
    } finally { await hole.close(); }
    await assertQuiet(b);
  });
  test('while the port is late (server refuses, then opens) - abort wins', async () => {
    await withServer({ refuseFor: 30000 }, async (s) => {
      const ac = new AbortController();
      const p = run(url(s), SMALL(), { signal: ac.signal, connectTimeout: 60000 });
      await sleep(1200);
      const t = now(); ac.abort();
      assertCancelled(await p, t);
    });
  });
  test("right at 'erase' (abort inside onStatus): nothing is sent", async () => {
    await withServer({}, async (s) => {
      const ac = new AbortController();
      let t = 0;
      const r = await run(url(s), SMALL(), { signal: ac.signal, onStatus: (_, st) => { if (st === 'erase') { t = now(); ac.abort(); } } });
      assertCancelled(r, t);
      assert.equal(s.packets, 0, 'the erase packet must not be sent after a cancel');
      assert.deepEqual(r.stages, ['connect', 'erase']);
    });
  });
  test('during the post-erase sleep', async () => {
    await withServer({}, async (s) => {
      const ac = new AbortController();
      let t = 0;
      const r = await run(url(s), SMALL(), {
        signal: ac.signal,
        onStatus: (_, st) => { if (st === 'erase') setTimeout(() => { t = now(); ac.abort(); }, 200); },
      });
      assertCancelled(r, t);
      assert.equal(s.packets, 1, 'only the START packet was sent');
      assert.deepEqual(r.stages, ['connect', 'erase']);
    });
  });
  test('while waiting for the ack of a packet', async () => {
    await withServer({ ackDelay: 3000 }, async (s) => {
      const ac = new AbortController();
      const p = run(url(s), SMALL(), { signal: ac.signal });
      await sleep(300);
      const t = now(); ac.abort();
      assertCancelled(await p, t);
    });
  });
  test("mid 'send' (after half of the image)", async () => {
    const b = baseline();
    await withServer({}, async (s) => {
      const ac = new AbortController();
      let t = 0;
      const pkg = BIG();
      const r = await run(url(s), pkg, { signal: ac.signal, onProgress: (a, total) => { if (!t && a >= total / 2) { t = now(); ac.abort(); } } });
      assertCancelled(r, t);
      assert.ok(s.received.data.length >= pkg.bin.length / 2 && s.received.data.length < pkg.bin.length);
      assert.equal(s.received.stop, false);
      assert.deepEqual(r.stages, ['connect', 'erase', 'send']);
      await sleep(50);
      assert.equal(s.events.filter((e) => e.type === 'close').length, 1, 'connection must be closed after cancel');
    });
    await assertQuiet(b);
  });
  test("mid 'send', abort scheduled by a timer during a flash-write sleep", async () => {
    await withServer({}, async (s) => {
      const ac = new AbortController();
      let t = 0;
      const r = await run(url(s), BIG(), {
        signal: ac.signal,
        onStatus: (_, st) => { if (st === 'send') setTimeout(() => { t = now(); ac.abort(); }, 330); },
      });
      assertCancelled(r, t);
    });
  });
  test('last data packet acknowledged, in the final flash-write sleep', async () => {
    await withServer({}, async (s) => {
      const ac = new AbortController();
      let t = 0;
      const pkg = SMALL();
      const r = await run(url(s), pkg, { signal: ac.signal, onProgress: (a, total) => { if (a >= total) setTimeout(() => { t = now(); ac.abort(); }, 20); } });
      assertCancelled(r, t);
      assert.equal(s.received.stop, false);
    });
  });
  test("at 'activate' (abort inside onStatus, before STOP is sent): cancelled, STOP not sent", async () => {
    await withServer({}, async (s) => {
      const ac = new AbortController();
      let t = 0;
      const r = await run(url(s), SMALL(), { signal: ac.signal, onStatus: (_, st) => { if (st === 'activate') { t = now(); ac.abort(); } } });
      assertCancelled(r, t);
      assert.equal(s.received.stop, false);
    });
  });
  test('after STOP was acknowledged: abort has no effect, the confirmation is still returned (true)', async () => {
    await withServer({ closeDelay: 1000 }, async (s) => {
      const ac = new AbortController();
      const r = await run(url(s), SMALL(), { signal: ac.signal, onStatus: (_, st) => { if (st === 'activate') setTimeout(() => ac.abort(), 300); } });
      assert.equal(r.error, undefined, String(r.error));
      assert.equal(r.value, true);
      assert.equal(s.received.stop, true);
    });
  });
  test('after STOP was acknowledged and the device never confirms: abort has no effect, result false', async () => {
    await withServer({ closeOnStop: false }, async (s) => {
      const ac = new AbortController();
      const r = await run(url(s), SMALL(), { signal: ac.signal, onStatus: (_, st) => { if (st === 'activate') setTimeout(() => ac.abort(), 300); } });
      assert.equal(r.error, undefined, String(r.error));
      assert.equal(r.value, false);
    });
  });
  // STOP is on the wire but not yet acknowledged: the device will activate the new firmware regardless,
  // so the upload must run to its end instead of rejecting with 'cancelled'.
  test('abort while the STOP packet is still waiting for its ack: is not reported as "cancelled" (the device activates anyway)', async () => {
    await withServer({ ackDelay: 800 }, async (s) => {
      const ac = new AbortController();
      const r = await run(url(s), SMALL(), { signal: ac.signal, onStatus: (_, st) => { if (st === 'activate') setTimeout(() => ac.abort(), 300); } });
      assert.equal(r.error, undefined, `rejected with ${r.error?.code}: STOP was sent (received.stop=${s.received.stop})`);
    });
  });
  test('abort listener does not break a later upload that reuses the same signal object after completion', async () => {
    await withServer({}, async (s) => {
      const ac = new AbortController();
      assert.equal(await ethDfuUpload(url(s), SMALL(), { signal: ac.signal }), true);
      ac.abort();   // must be harmless now
      await sleep(50);
    });
  });
  test('each cancel leaves nothing hanging', async () => {
    const b = baseline();
    await withServer({ ackDelay: 20 }, async (s) => {
      for (const delay of [0, 100, 450, 700]) {
        const ac = new AbortController();
        const p = run(url(s), BIG(), { signal: ac.signal });
        await sleep(delay); ac.abort();
        const r = await p;
        assert.ok(r.error?.code === 'cancelled', `delay ${delay}: ${r.error ?? r.value}`);
      }
    });
    await assertQuiet(b);
  });
});
