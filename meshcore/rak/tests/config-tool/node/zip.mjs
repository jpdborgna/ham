// Test helpers: a tiny ZIP writer (stored + deflated entries, every field can be
// overridden to build damaged archives) and a builder for DFU packages.
import zlib from 'node:zlib';

export function crc32(buf) { return zlib.crc32 ? zlib.crc32(buf) : crc32Slow(buf); }
function crc32Slow(buf) {
  let crc = 0xFFFFFFFF;
  for (const b of buf) { crc ^= b; for (let k = 0; k < 8; k++) crc = (crc & 1) ? (crc >>> 1) ^ 0xEDB88320 : crc >>> 1; }
  return (crc ^ 0xFFFFFFFF) >>> 0;
}

/** CRC16-CCITT (init 0xFFFF, poly 0x1021), the checksum of nrfutil's init packet. */
export function crc16(buf) {
  let crc = 0xFFFF;
  for (const b of buf) {
    crc ^= b << 8;
    for (let k = 0; k < 8; k++) crc = (crc & 0x8000) ? ((crc << 1) ^ 0x1021) & 0xFFFF : (crc << 1) & 0xFFFF;
  }
  return crc;
}

/**
 * Build a zip. Each entry: { name, data, method: 'stored' | 'deflate' (default stored) } plus
 * optional overrides (all numbers, written verbatim): flags, methodCode, crc, csize, usize, raw
 * (bytes stored instead of the real file data), localOffset.
 * Options: { comment: Buffer, eocd: {count, cdSize, cdOffset} overrides, noEocd }.
 * Returns { zip: Buffer, entries: [{name, localOffset, cdOffset, dataOffset}], cdOffset, eocdOffset }.
 */
export function buildZip(entries, opts = {}) {
  const parts = [];
  let off = 0;
  const info = [];
  const push = (b) => { parts.push(b); off += b.length; };
  for (const e of entries) {
    const data = Buffer.from(e.data ?? '');
    const method = e.method === 'deflate' ? 8 : 0;
    const raw = e.raw ? Buffer.from(e.raw) : method === 8 ? zlib.deflateRawSync(data) : data;
    const name = Buffer.from(e.name);
    const f = {
      name: e.name, localOffset: off, data, raw,
      flags: e.flags ?? 0, methodCode: e.methodCode ?? method,
      crc: e.crc ?? crc32(data), csize: e.csize ?? raw.length, usize: e.usize ?? data.length,
    };
    const lh = Buffer.alloc(30);
    lh.writeUInt32LE(0x04034b50, 0); lh.writeUInt16LE(20, 4); lh.writeUInt16LE(f.flags, 6);
    lh.writeUInt16LE(f.methodCode, 8); lh.writeUInt32LE(f.crc, 14); lh.writeUInt32LE(f.csize, 18);
    lh.writeUInt32LE(f.usize, 22); lh.writeUInt16LE(name.length, 26);
    push(lh); push(name);
    f.dataOffset = off;
    push(raw);
    info.push(f);
  }
  const cdOffset = off;
  for (const f of info) {
    const name = Buffer.from(f.name);
    const ch = Buffer.alloc(46);
    ch.writeUInt32LE(0x02014b50, 0); ch.writeUInt16LE(20, 4); ch.writeUInt16LE(20, 6);
    ch.writeUInt16LE(f.flags, 8); ch.writeUInt16LE(f.methodCode, 10); ch.writeUInt32LE(f.crc, 16);
    ch.writeUInt32LE(f.csize, 20); ch.writeUInt32LE(f.usize, 24); ch.writeUInt16LE(name.length, 28);
    ch.writeUInt32LE(entries[info.indexOf(f)].localOffset ?? f.localOffset, 42);
    f.cdOffset = off;
    push(ch); push(name);
  }
  const cdSize = off - cdOffset;
  const eocdOffset = off;
  if (!opts.noEocd) {
    const comment = opts.comment ?? Buffer.alloc(0);
    const eo = Buffer.alloc(22);
    eo.writeUInt32LE(0x06054b50, 0);
    eo.writeUInt16LE(opts.eocd?.count ?? info.length, 8); eo.writeUInt16LE(opts.eocd?.count ?? info.length, 10);
    eo.writeUInt32LE(opts.eocd?.cdSize ?? cdSize, 12); eo.writeUInt32LE(opts.eocd?.cdOffset ?? cdOffset, 16);
    eo.writeUInt16LE(comment.length, 20);
    push(eo); push(comment);
  }
  return { zip: Buffer.concat(parts), entries: info, cdOffset, eocdOffset };
}

/** Init packet (.dat) as adafruit-nrfutil writes it for `--sd-req 0xFFFE`: 14 bytes, ends with the CRC16 of the image. */
export function makeDat(bin, crc = crc16(bin)) {
  const d = Buffer.alloc(14);
  d.writeUInt16LE(0x0052, 0); d.writeUInt16LE(52840, 2); d.writeUInt32LE(0xFFFFFFFF, 4);
  d.writeUInt16LE(1, 8); d.writeUInt16LE(0xFFFE, 10); d.writeUInt16LE(crc, 12);
  return d;
}

/**
 * A DFU package like the MeshCore build produces. Options:
 *   bin (Buffer, default 2 KB), dat, binName/datName, method ('stored' | 'deflate'),
 *   manifest (object replacing the whole JSON), appExtra (merged into the "application" section),
 *   manifestExtra (merged into "manifest"), extraEntries, omit: ['app.bin', ...], zipOpts.
 */
export function makeDfuZip(o = {}) {
  const bin = Buffer.from(o.bin ?? patterned(2048));
  const dat = Buffer.from(o.dat ?? makeDat(bin));
  const binName = o.binName ?? 'app.bin', datName = o.datName ?? 'app.dat';
  const crc = o.crc16 ?? crc16(bin);
  const manifest = o.manifest ?? {
    manifest: {
      application: {
        bin_file: binName, dat_file: datName,
        init_packet_data: { application_version: 4294967295, device_revision: 52840, device_type: 82, firmware_crc16: crc, softdevice_req: [65534] },
        ...o.appExtra,
      },
      dfu_version: 0.5,
      ...o.manifestExtra,
    },
  };
  const method = o.method ?? 'stored';
  let entries = [
    { name: 'manifest.json', data: typeof manifest === 'string' ? manifest : JSON.stringify(manifest), method },
    { name: binName, data: bin, method },
    { name: datName, data: dat, method },
    ...(o.extraEntries ?? []),
  ];
  if (o.omit) entries = entries.filter((e) => !o.omit.includes(e.name));
  if (o.mapEntries) entries = o.mapEntries(entries);
  return { ...buildZip(entries, o.zipOpts), bin, dat };
}

/** Deterministic, compressible-but-not-trivial test data. */
export function patterned(n, seed = 1) {
  const b = Buffer.alloc(n);
  let x = seed >>> 0;
  for (let i = 0; i < n; i++) { x = (Math.imul(x, 1103515245) + 12345) >>> 0; b[i] = (x >>> 16) & 0xFF; }
  return b;
}

/** An image with `text` at `offset` (negative: from the end); the rest is filler without 'O'/'e' runs that could match. */
export function imageWith(text, { offset = 100, size = 1024 } = {}) {
  const b = Buffer.alloc(size, 0x55);
  const at = offset < 0 ? size + offset : offset;
  Buffer.from(text).copy(b, at);
  return b;
}
