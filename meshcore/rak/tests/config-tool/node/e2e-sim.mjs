// End to end: the real readDfuPackage + ethDfuUpload against the real bootloader code
// (src/eth_dfu.c, the HCI/SLIP transport and dfu_transport_serial.c) running in the host simulator.
//
//   SIM=/path/to/sim node --experimental-websocket e2e-sim.mjs
//
// SIM unset: skipped (exit 0). Run artifacts (sim logs, written image) go to $E2E_TMP (default:
// the system temp dir) and are removed when everything passed (E2E_KEEP=1 keeps them).
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import crypto from 'node:crypto';
import { spawn } from 'node:child_process';
import { readDfuPackage, ethDfuUpload, EthDfuError, LIB_PATH, blob } from './lib.mjs';
import { makeDfuZip } from './zip.mjs';

const SIM = process.env.SIM;
if (!SIM) { console.log('e2e-sim: SIM is not set (path of the bootloader simulator binary); skipping the end-to-end tests'); process.exit(0); }
if (!fs.existsSync(SIM)) { console.error(`e2e-sim: SIM=${SIM} does not exist`); process.exit(1); }

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const tmpBase = process.env.E2E_TMP || os.tmpdir();
fs.mkdirSync(tmpBase, { recursive: true });
const root = fs.mkdtempSync(path.join(tmpBase, 'e2e-sim-'));
console.log(`e2e-sim: library ${LIB_PATH}\ne2e-sim: simulator ${SIM}\ne2e-sim: artifacts in ${root}`);

/** Deterministic pseudo-random image with the OTA marker inside; ~1/8 of the bytes are 0xC0/0xDB (SLIP escapes). */
function makeImage(size, seed) {
  const r = crypto.createHash('sha256').update(String(seed));
  const b = Buffer.alloc(size);
  let block = r.digest();
  for (let i = 0; i < size; i += 32) { block = crypto.createHash('sha256').update(block).digest(); block.copy(b, i, 0, Math.min(32, size - i)); }
  for (let i = 0; i < size; i += 8) b[i] = (b[i + 1] & 1) ? 0xC0 : 0xDB;
  Buffer.from('OTAFIX-ETHDFU-1').copy(b, size >> 1);
  return b;
}
async function freePort() {
  const s = net.createServer();
  await new Promise((r) => s.listen(0, '127.0.0.1', r));
  const { port } = s.address();
  await new Promise((r) => s.close(r));
  return port;
}

const sims = new Set();
// `reboot`: when the bootloader resets itself (it does after a dropped connection, to retry from a clean state)
// the simulator restarts in place and keeps listening, like the device coming back into DFU mode.
async function startSim(name, { reboot = false } = {}) {
  const dir = path.join(root, name);
  fs.mkdirSync(dir, { recursive: true });
  const port = await freePort();
  const logPath = path.join(dir, 'sim.log');
  const fd = fs.openSync(logPath, 'w');
  const p = spawn(SIM, ['--port', String(port), '--out', path.join(dir, 'image.bin'), '--state', path.join(dir, 'state.bin'),
    '--frame-ns', '0', '--startup-ms', '90000', ...(reboot ? ['--reboot'] : [])], { stdio: ['ignore', fd, fd] });
  fs.closeSync(fd);
  const sim = { port, dir, logPath, proc: p, url: `ws://127.0.0.1:${port}`, exit: null };
  sim.exited = new Promise((r) => p.once('exit', (code, sig) => { sim.exit = { code, sig }; r(sim.exit); }));
  sims.add(sim);
  for (let i = 0; ; i++) {
    if (fs.readFileSync(logPath, 'utf8').includes('eth_dfu_init() -> 1')) break;
    if (sim.exit || i > 200) throw new Error(`simulator did not start, see ${logPath}`);
    await sleep(50);
  }
  return sim;
}
const killAll = () => { for (const s of sims) try { s.proc.kill('SIGKILL'); } catch {} };
process.on('exit', killAll);

/** Wait for the simulator to finish (it exits after a good update) and return the image it wrote. */
async function simResult(sim, wait = 15000) {
  const r = await Promise.race([sim.exited, sleep(wait).then(() => null)]);
  if (!r) return { error: `simulator still running ${wait} ms after the upload` };
  let image = null;
  try { image = fs.readFileSync(path.join(sim.dir, 'image.bin')); } catch {}
  return { exit: r, image, summary: (fs.readFileSync(sim.logPath, 'utf8').match(/SIM-SUMMARY.*/) ?? [''])[0] };
}

async function packageFor(image) {
  const z = makeDfuZip({ bin: image, method: 'deflate' });
  const pkg = await readDfuPackage(blob(z.zip, 'e2e.zip'));
  if (pkg.ethernet !== 'ota') throw new Error(`package detected as ${pkg.ethernet}, expected ota`);
  if (Buffer.compare(Buffer.from(pkg.bin), image)) throw new Error('readDfuPackage returned a different image');
  return pkg;
}

// ---------------------------------------------------------------- cases
const cases = [];
const add = (name, fn) => cases.push({ name, fn });

async function fullUpload(name, size, seed) {
  const image = makeImage(size, seed);
  const pkg = await packageFor(image);
  const sim = await startSim(name);
  const stages = [];
  let last = 0, calls = 0;
  const t0 = performance.now();
  const result = await ethDfuUpload(sim.url, pkg, {
    connectTimeout: 15000,
    onStatus: (_, s) => stages.push(s),
    onProgress: (a, total) => { if (a <= last || total !== size) throw new Error(`bad progress ${a}/${total} after ${last}`); last = a; calls++; },
  });
  const upload = performance.now() - t0;
  if (result !== true) throw new Error(`upload resolved ${result} (device did not confirm); see ${sim.logPath}`);
  if (stages.join() !== 'connect,erase,send,activate') throw new Error(`stages ${stages}`);
  if (last !== size || calls !== Math.ceil(size / 512)) throw new Error(`progress ended at ${last}/${size} after ${calls} calls`);
  const res = await simResult(sim);
  if (res.error) throw new Error(`${res.error}; see ${sim.logPath}`);
  if (!res.image) throw new Error(`the simulator wrote no image (${JSON.stringify(res.exit)}); see ${sim.logPath}`);
  if (Buffer.compare(res.image, image)) {
    let d = 0; while (d < res.image.length && res.image[d] === image[d]) d++;
    throw new Error(`IMAGE DIFFERS: sim wrote ${res.image.length} B, package has ${image.length} B, first difference at ${d}`);
  }
  return `image identical (${res.image.length} B), upload ${Math.round(upload)} ms, sim exit ${JSON.stringify(res.exit)}`;
}

add('300 KB image: upload resolves true, simulator image identical', () => fullUpload('big', 300 * 1024, 'big'));
add('small image (2 KB, 4 packets)', () => fullUpload('small', 2048, 'small'));
add('smallest image carrying the marker (32 bytes, 1 packet)', () => fullUpload('tiny', 32, 'tiny'));
add('image that is not a multiple of 512 (100 KB + 36)', () => fullUpload('odd', 100 * 1024 + 36, 'odd'));

add('cancel mid-upload, then a second full upload to the same running simulator ("resume")', async () => {
  const size = 300 * 1024;
  const image = makeImage(size, 'resume');
  const pkg = await packageFor(image);
  const sim = await startSim('resume', { reboot: true });
  const ac = new AbortController();
  let abortedAt = 0, rejectedAt = 0;
  try {
    await ethDfuUpload(sim.url, pkg, { connectTimeout: 15000, signal: ac.signal,
      onProgress: (a, total) => { if (!abortedAt && a >= total * 0.4) { abortedAt = performance.now(); ac.abort(); } } });
    throw new Error('the cancelled upload resolved');
  } catch (e) {
    rejectedAt = performance.now();
    if (!(e instanceof EthDfuError) || e.code !== 'cancelled') throw e;
  }
  const cancelMs = rejectedAt - abortedAt;
  if (sim.exit) throw new Error(`simulator exited after the cancel: ${JSON.stringify(sim.exit)}; see ${sim.logPath}`);
  const reboots = () => (fs.readFileSync(sim.logPath, 'utf8').match(/SIM-REBOOT/g) ?? []).length;
  const t0 = performance.now();
  const result = await ethDfuUpload(sim.url, pkg, { connectTimeout: 30000 });
  const second = performance.now() - t0;
  if (result !== true) throw new Error(`second upload resolved ${result}; see ${sim.logPath}`);
  const res = await simResult(sim);
  if (res.error) throw new Error(`${res.error}; see ${sim.logPath}`);
  if (!res.image || Buffer.compare(res.image, image)) throw new Error(`image after the second upload is not identical (${res.image?.length} B); see ${sim.logPath}`);
  return `(bootloader reset itself after the dropped connection: ${reboots()}x) cancel took ${Math.round(cancelMs)} ms, second upload ${Math.round(second)} ms, image identical (${res.image.length} B)`;
});

add('connection killed from the client side mid-upload (abort), then a small image fully uploaded', async () => {
  const sim = await startSim('abort2', { reboot: true });
  const ac = new AbortController();
  const big = await packageFor(makeImage(200 * 1024, 'abort2-big'));
  await ethDfuUpload(sim.url, big, { signal: ac.signal, onStatus: (_, s) => { if (s === 'send') setTimeout(() => ac.abort(), 150); } })
    .then(() => { throw new Error('resolved'); }, (e) => { if (e.code !== 'cancelled') throw e; });
  const image = makeImage(8192, 'abort2-small');
  const result = await ethDfuUpload(sim.url, await packageFor(image), { connectTimeout: 30000 });
  if (result !== true) throw new Error(`resolved ${result}`);
  const res = await simResult(sim);
  if (!res.image || Buffer.compare(res.image, image)) throw new Error(`image not identical (${res.image?.length} B); see ${sim.logPath}`);
  return `image identical (${res.image.length} B)`;
});

// ---------------------------------------------------------------- runner
let failed = 0;
for (const c of cases) {
  const t0 = performance.now();
  try {
    const detail = await Promise.race([c.fn(), sleep(120000).then(() => { throw new Error('case timed out after 120 s'); })]);
    console.log(`PASS ${c.name} (${Math.round(performance.now() - t0)} ms): ${detail}`);
  } catch (e) {
    failed++;
    console.log(`FAIL ${c.name}: ${e.stack ?? e}`);
  }
  killAll(); sims.clear();
}
console.log(`e2e-sim: ${cases.length - failed} passed, ${failed} failed`);
if (!failed && !process.env.E2E_KEEP) fs.rmSync(root, { recursive: true, force: true });
else console.log(`e2e-sim: artifacts kept in ${root}`);
process.exit(failed ? 1 : 0);
