// readDfuPackage: valid packages, every kind of damaged or hostile zip, manifest problems,
// refusal of SoftDevice/bootloader packages, Ethernet marker detection.
import test, { describe } from 'node:test';
import assert from 'node:assert/strict';
import zlib from 'node:zlib';
import { readDfuPackage, EthDfuError, LIB_PATH, blob } from './lib.mjs';
import { buildZip, makeDfuZip, makeDat, crc16, patterned, imageWith } from './zip.mjs';

const read = (z, name) => readDfuPackage(blob(z.zip ?? z, name));
const DAMAGED = /Damaged \.zip file/;

test('library under test', (t) => { t.diagnostic(`library: ${LIB_PATH}`); });

describe('valid packages', () => {
  for (const method of ['stored', 'deflate']) {
    test(`${method} entries`, async () => {
      const z = makeDfuZip({ bin: patterned(4096), method });
      const pkg = await read(z, 'fw.zip');
      assert.deepEqual(Buffer.from(pkg.bin), z.bin);
      assert.deepEqual(Buffer.from(pkg.dat), z.dat);
      assert.equal(pkg.name, 'fw.zip');
      assert.equal(pkg.ethernet, 'no');
    });
  }
  test('name defaults to firmware.zip', async () => {
    assert.equal((await read(makeDfuZip())).name, 'firmware.zip');
  });
  test('zip comment after the end-of-central-directory record', async () => {
    const z = makeDfuZip({ zipOpts: { comment: Buffer.from('built by test') } });
    assert.deepEqual(Buffer.from((await read(z)).bin), z.bin);
  });
  test('data-descriptor flag (bit 3) with sizes in the central directory', async () => {
    const z = makeDfuZip({ mapEntries: (es) => es.map((e) => ({ ...e, flags: 8 })) });
    assert.deepEqual(Buffer.from((await read(z)).bin), z.bin);
  });
  test('extra entries and different file names in the package', async () => {
    const z = makeDfuZip({ binName: 'meshcore.bin', datName: 'meshcore.dat', extraEntries: [{ name: 'README', data: 'x' }] });
    assert.deepEqual(Buffer.from((await read(z)).bin), z.bin);
  });
  test('largest accepted image: exactly 1 MB', async () => {
    const z = makeDfuZip({ bin: patterned(1024 * 1024), method: 'deflate' });
    assert.equal((await read(z)).bin.length, 1024 * 1024);
  });
  test('a manifest without firmware_crc16 is accepted (no checksum to compare)', async () => {
    const bin = patterned(64);
    const z = makeDfuZip({ bin, appExtra: { init_packet_data: {} } });
    assert.equal((await read(z)).bin.length, 64);
  });
});

describe('not a zip / damaged zip', () => {
  const good = makeDfuZip({ method: 'deflate' }).zip;
  test('random bytes, text, empty, tiny', async () => {
    for (const b of [patterned(500), Buffer.from('hello, this is not a zip'), Buffer.alloc(0), Buffer.from([0x50, 0x4b])]) {
      await assert.rejects(read(b), /Not a \.zip file/);
    }
  });
  test('zip with no manifest.json', async () => {
    await assert.rejects(read(buildZip([{ name: 'a.txt', data: 'x' }])), /Not a firmware update package/);
  });
  test('truncated at many offsets (the end of central directory is lost)', async () => {
    const offsets = [0, 1, 21, 22, 30, 100, 1000, good.length >> 1, good.length - 23, good.length - 22, good.length - 21, good.length - 1];
    for (const cut of offsets) {
      await assert.rejects(read(good.subarray(0, cut)), (e) => e instanceof Error && /\.zip/.test(e.message), `cut at ${cut}`);
    }
  });
  test('truncated in the middle with the directory re-attached (data cut out)', async () => {
    const z = makeDfuZip({ bin: patterned(4096) });
    const cut = Buffer.concat([z.zip.subarray(0, z.entries[1].dataOffset + 100), z.zip.subarray(z.cdOffset)]);
    await assert.rejects(read(cut), /\.zip/);
  });
  test('EOCD: central directory offset outside the file', async () => {
    for (const cdOffset of [0xFFFFFFFF, good.length, good.length + 1, good.length - 10]) {
      await assert.rejects(read(makeDfuZip({ zipOpts: { eocd: { cdOffset } } })), DAMAGED, `cdOffset ${cdOffset}`);
    }
  });
  test('EOCD: central directory offset points into file data', async () => {
    await assert.rejects(read(makeDfuZip({ zipOpts: { eocd: { cdOffset: 10 } } })), DAMAGED);
  });
  test('EOCD: entry count larger than the directory', async () => {
    await assert.rejects(read(makeDfuZip({ zipOpts: { eocd: { count: 50 } } })), DAMAGED);
  });
  test('EOCD: entry count 0 / smaller than the directory hides the manifest', async () => {
    await assert.rejects(read(makeDfuZip({ zipOpts: { eocd: { count: 0 } } })), /Not a firmware update package/);
  });
  test('central directory entry with a bad signature', async () => {
    const z = makeDfuZip();
    z.zip.writeUInt32LE(0xdeadbeef, z.entries[0].cdOffset);
    await assert.rejects(read(z), DAMAGED);
  });
  test('local header with a bad signature', async () => {
    const z = makeDfuZip();
    z.zip.writeUInt32LE(0, z.entries[1].localOffset);
    await assert.rejects(read(z), DAMAGED);
  });
  test('local header offset outside the file', async () => {
    for (const localOffset of [0xFFFFFFFF, 0x7FFFFFFF]) {
      const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'app.bin' ? { ...e, localOffset } : e) });
      await assert.rejects(read(z), DAMAGED);
    }
  });
  test('entry name running past the end of the directory', async () => {
    const z = makeDfuZip();
    z.zip.writeUInt16LE(0xFFFF, z.entries[2].cdOffset + 28);
    await assert.rejects(read(z), DAMAGED);
  });
});

describe('entry sizes that lie', () => {
  const lie = (name, patch) => (es) => es.map((e) => e.name === name ? { ...e, ...patch } : e);
  for (const method of ['stored', 'deflate']) {
    test(`${method}: csize bigger than the file`, async () => {
      await assert.rejects(read(makeDfuZip({ method, mapEntries: lie('app.bin', { csize: 0x7FFFFFF0 }) })), DAMAGED);
      await assert.rejects(read(makeDfuZip({ method, mapEntries: lie('app.bin', { csize: 0xFFFFFFFF }) })), DAMAGED);
    });
    test(`${method}: csize too small (data cut short)`, async () => {
      await assert.rejects(read(makeDfuZip({ method, bin: patterned(4096), mapEntries: lie('app.bin', { csize: 10 }) })), DAMAGED);
    });
    // (deflate: trailing bytes after a complete stream are ignored by Node's DecompressionStream, and the
    // CRC32 still verifies the data, so only the stored case must fail; browsers may be stricter)
    if (method === 'stored') test(`${method}: csize a little too big (swallows the next entry)`, async () => {
      const z = makeDfuZip({ method, bin: patterned(4096) });
      const real = z.entries[1].raw.length;
      await assert.rejects(read(makeDfuZip({ method, bin: patterned(4096), mapEntries: lie('app.bin', { csize: real + 5 }) })), DAMAGED);
    });
    test(`${method}: usize too small`, async () => {
      await assert.rejects(read(makeDfuZip({ method, bin: patterned(4096), mapEntries: lie('app.bin', { usize: 100 }) })), DAMAGED);
    });
    test(`${method}: usize too big (but within the limit)`, async () => {
      await assert.rejects(read(makeDfuZip({ method, bin: patterned(4096), mapEntries: lie('app.bin', { usize: 100000 }) })), DAMAGED);
    });
    test(`${method}: usize 0 for a non-empty file`, async () => {
      await assert.rejects(read(makeDfuZip({ method, mapEntries: lie('app.bin', { usize: 0 }) })), DAMAGED);
    });
  }
  test('dat usize lying', async () => {
    await assert.rejects(read(makeDfuZip({ method: 'deflate', mapEntries: lie('app.dat', { usize: 3 }) })), DAMAGED);
  });
  test('manifest usize lying', async () => {
    await assert.rejects(read(makeDfuZip({ method: 'deflate', mapEntries: lie('manifest.json', { usize: 3 }) })), /invalid manifest\.json/);
  });
});

describe('size limits and zip bombs', () => {
  test('zip over 8 MB is refused', async () => {
    const big = Buffer.alloc(8 * 1024 * 1024 + 1);
    await assert.rejects(read(big), /too large to be a firmware update package/);
  });
  test('zip of exactly 8 MB is looked at (not a zip)', async () => {
    await assert.rejects(read(Buffer.alloc(8 * 1024 * 1024)), /Not a \.zip file/);
  });
  test('image over 1 MB (real) is refused', async () => {
    const z = makeDfuZip({ bin: Buffer.alloc(1024 * 1024 + 4, 7), method: 'deflate' });
    await assert.rejects(read(z), /too large for this device/);
  });
  test('image declared over 1 MB is refused without inflating (garbage data would otherwise be "Damaged")', async () => {
    for (const method of ['stored', 'deflate']) {
      const z = makeDfuZip({ method, mapEntries: (es) => es.map((e) => e.name === 'app.bin' ? { ...e, usize: 2 * 1024 * 1024, raw: Buffer.from('garbage, not a deflate stream') } : e) });
      await assert.rejects(read(z), /too large for this device/);
    }
    const huge = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'app.bin' ? { ...e, usize: 0xFFFFFFFF } : e) });
    await assert.rejects(read(huge), /too large for this device/);
  });
  test('manifest declared over 64 KB is refused', async () => {
    const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'manifest.json' ? { ...e, usize: 70000 } : e) });
    await assert.rejects(read(z), /invalid manifest\.json.*too large/);
  });
  test('dat declared over 512 bytes is refused', async () => {
    const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'app.dat' ? { ...e, usize: 513 } : e) });
    await assert.rejects(read(z), /too large/);
  });
  test('zip bomb: deflate stream expanding far beyond the declared size', async () => {
    const bomb = zlib.deflateRawSync(Buffer.alloc(64 * 1024 * 1024));   // ~64 KB of zeros -> 64 MB
    assert.ok(bomb.length < 100 * 1024);
    const z = makeDfuZip({
      mapEntries: (es) => es.map((e) => e.name === 'app.bin' ? { ...e, method: 'deflate', raw: bomb, usize: 4096, crc: 0 } : e),
    });
    const heap = process.memoryUsage().rss;
    const t0 = Date.now();
    await assert.rejects(read(z), DAMAGED);
    const grew = process.memoryUsage().rss - heap;
    assert.ok(Date.now() - t0 < 5000, 'took too long');
    assert.ok(grew < 48 * 1024 * 1024, `memory grew by ${grew} bytes`);
  });
  test('zip bomb in the manifest', async () => {
    const bomb = zlib.deflateRawSync(Buffer.alloc(32 * 1024 * 1024, 0x20));
    const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'manifest.json' ? { ...e, method: 'deflate', raw: bomb, usize: 1000, crc: 0 } : e) });
    await assert.rejects(read(z), /invalid manifest\.json/);
  });
  test('deflate stream that is not deflate', async () => {
    const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'app.bin' ? { ...e, method: 'deflate', raw: Buffer.alloc(100, 0xFF) } : e) });
    await assert.rejects(read(z), DAMAGED);
  });
});

describe('checksums', () => {
  const corruptData = (name) => (z) => { z.zip[z.entries.find((e) => e.name === name).dataOffset + 5] ^= 0xFF; return z; };
  test('zip CRC32 wrong in the directory (bin, dat, manifest)', async () => {
    for (const name of ['app.bin', 'app.dat']) {
      const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === name ? { ...e, crc: 0x12345678 } : e) });
      await assert.rejects(read(z), DAMAGED, name);
    }
    const m = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'manifest.json' ? { ...e, crc: 1 } : e) });
    await assert.rejects(read(m), /invalid manifest\.json/);
  });
  test('stored data flipped after the CRC was computed', async () => {
    await assert.rejects(read(corruptData('app.bin')(makeDfuZip())), DAMAGED);
  });
  test('deflated data flipped', async () => {
    const z = makeDfuZip({ method: 'deflate', bin: patterned(4096) });
    z.zip[z.entries[1].dataOffset + 20] ^= 0x10;
    await assert.rejects(read(z), DAMAGED);
  });
  test('firmware CRC16 wrong in the manifest', async () => {
    const bin = patterned(1024);
    await assert.rejects(read(makeDfuZip({ bin, crc16: crc16(bin) ^ 1 })), /does not match its checksum/);
  });
  test('firmware CRC16 wrong in the .dat tail (manifest right)', async () => {
    const bin = patterned(1024);
    await assert.rejects(read(makeDfuZip({ bin, dat: makeDat(bin, crc16(bin) ^ 0x100) })), /does not match its checksum/);
  });
  test('image changed but manifest/dat CRC16 kept (zip CRC32 fixed up)', async () => {
    const good = patterned(1024);
    const other = Buffer.from(good); other[500] ^= 1;
    await assert.rejects(read(makeDfuZip({ bin: other, crc16: crc16(good), dat: makeDat(good) })), /does not match its checksum/);
  });
  test('dat shorter than the CRC16 field', async () => {
    await assert.rejects(read(makeDfuZip({ dat: Buffer.from([1]) })), /does not match its checksum/);
  });
  test('firmware_crc16 as a string is not compared (documents behaviour)', async () => {
    const z = makeDfuZip({ appExtra: { init_packet_data: { firmware_crc16: '123' } } });
    assert.equal((await read(z)).bin.length, 2048);
  });
});

describe('manifest and files', () => {
  test('missing manifest.json', async () => {
    await assert.rejects(read(makeDfuZip({ omit: ['manifest.json'] })), /Not a firmware update package/);
  });
  test('manifest that is not JSON', async () => {
    for (const m of ['{ nope', '', '\u0000\u0001', '<xml/>']) {
      await assert.rejects(read(makeDfuZip({ manifest: m })), /invalid manifest\.json/, JSON.stringify(m));
    }
  });
  test('manifest JSON of the wrong shape', async () => {
    for (const m of ['null', '42', '"x"', '[]', '{}', '{"manifest":null}', '{"manifest":5}', '{"manifest":"x"}']) {
      await assert.rejects(read(makeDfuZip({ manifest: m })), /invalid manifest\.json/, m);
    }
  });
  test('manifest without application', async () => {
    await assert.rejects(read(makeDfuZip({ manifest: { manifest: { dfu_version: 0.5 } } })), /no application firmware/);
    await assert.rejects(read(makeDfuZip({ manifest: { manifest: { application: 'x' } } })), /no application firmware/);
    await assert.rejects(read(makeDfuZip({ manifest: { manifest: { application: null } } })), /no application firmware/);
  });
  test('application without file names / with wrong types', async () => {
    for (const app of [{}, { bin_file: 'app.bin' }, { dat_file: 'app.dat' }, { bin_file: 5, dat_file: 'app.dat' }, { bin_file: 'app.bin', dat_file: null }]) {
      await assert.rejects(read(makeDfuZip({ manifest: { manifest: { application: app } } })), /missing its firmware files/, JSON.stringify(app));
    }
  });
  test('bin or dat file named in the manifest but not in the zip', async () => {
    await assert.rejects(read(makeDfuZip({ omit: ['app.bin'] })), /missing its firmware files/);
    await assert.rejects(read(makeDfuZip({ omit: ['app.dat'] })), /missing its firmware files/);
    await assert.rejects(read(makeDfuZip({ omit: ['app.bin', 'app.dat'] })), /missing its firmware files/);
  });
  test('names that only differ in case or path are different files', async () => {
    await assert.rejects(read(makeDfuZip({ manifest: { manifest: { application: { bin_file: 'APP.BIN', dat_file: 'app.dat' } } } })), /missing its firmware files/);
    await assert.rejects(read(makeDfuZip({ manifest: { manifest: { application: { bin_file: './app.bin', dat_file: 'app.dat' } } } })), /missing its firmware files/);
  });
  test('empty dat', async () => {
    await assert.rejects(read(makeDfuZip({ dat: Buffer.alloc(0), appExtra: { init_packet_data: {} } })), /missing its firmware files/);
  });
  test('duplicate entry names (including the manifest)', async () => {
    await assert.rejects(read(makeDfuZip({ extraEntries: [{ name: 'app.bin', data: 'evil' }] })), DAMAGED);
    await assert.rejects(read(makeDfuZip({ extraEntries: [{ name: 'manifest.json', data: '{}' }] })), DAMAGED);
  });
  test('encrypted entry (flag bit 0)', async () => {
    for (const name of ['app.bin', 'app.dat', 'manifest.json']) {
      const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === name ? { ...e, flags: 1 } : e) });
      await assert.rejects(read(z), /password-protected|invalid manifest\.json/, name);
    }
    const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'app.bin' ? { ...e, flags: 1 } : e) });
    await assert.rejects(read(z), /password-protected/);
  });
  test('unsupported compression methods', async () => {
    for (const methodCode of [1, 6, 9, 12, 14, 93, 99]) {
      const z = makeDfuZip({ mapEntries: (es) => es.map((e) => e.name === 'app.bin' ? { ...e, methodCode } : e) });
      await assert.rejects(read(z), /Unsupported compression in app\.bin/, `method ${methodCode}`);
    }
  });
  test('bin length not a multiple of 4', async () => {
    for (const n of [1, 2, 3, 1001, 4097]) {
      await assert.rejects(read(makeDfuZip({ bin: patterned(n) })), /invalid size/, `${n} bytes`);
    }
  });
  test('empty bin', async () => {
    await assert.rejects(read(makeDfuZip({ bin: Buffer.alloc(0) })), /image in the package is empty/);
  });
  test('errors are plain Errors with user messages (not EthDfuError)', async () => {
    await assert.rejects(read(Buffer.from('x')), (e) => e instanceof Error && !(e instanceof EthDfuError));
  });
});

describe('SoftDevice / bootloader packages are refused (use USB)', () => {
  const USB = /updates the bootloader or SoftDevice.*use USB/;
  const section = { bin_file: 'x.bin', dat_file: 'x.dat', init_packet_data: {} };
  const app = (bin) => ({ bin_file: 'app.bin', dat_file: 'app.dat', init_packet_data: { firmware_crc16: crc16(bin) } });
  for (const key of ['softdevice', 'bootloader', 'softdevice_bootloader']) {
    test(key, async () => {
      await assert.rejects(read(makeDfuZip({ manifest: { manifest: { [key]: section, dfu_version: 0.5 } } })), USB);
    });
    test(`${key} next to an application section`, async () => {
      const z = makeDfuZip();
      const manifest = { manifest: { application: app(z.bin), [key]: section } };
      await assert.rejects(read(makeDfuZip({ manifest })), USB);
    });
  }
  test('application AND bootloader (a valid, complete application part)', async () => {
    const bin = patterned(512);
    const manifest = { manifest: { application: app(bin), bootloader: { bin_file: 'bl.bin', dat_file: 'bl.dat', init_packet_data: {} } } };
    const z = makeDfuZip({ bin, manifest, extraEntries: [{ name: 'bl.bin', data: patterned(64) }, { name: 'bl.dat', data: makeDat(patterned(64)) }] });
    await assert.rejects(read(z), USB);
  });
  test('softdevice section is refused even when empty-ish', async () => {
    await assert.rejects(read(makeDfuZip({ manifest: { manifest: { softdevice: {} } } })), USB);
  });
});

describe('Ethernet marker detection', () => {
  const kind = async (bin) => (await read(makeDfuZip({ bin }))).ethernet;
  const OTA = 'OTAFIX-ETHDFU-1';
  test('no marker at all -> no', async () => { assert.equal(await kind(patterned(1024)), 'no'); });
  test('OTA marker in the middle -> ota', async () => { assert.equal(await kind(imageWith(OTA)), 'ota'); });
  test('OTA marker at offset 0 -> ota', async () => { assert.equal(await kind(imageWith(OTA, { offset: 0 })), 'ota'); });
  test('OTA marker at the very end -> ota', async () => { assert.equal(await kind(imageWith(OTA, { offset: -OTA.length })), 'ota'); });
  test('image consisting only of the marker plus padding to 16 bytes -> ota', async () => {
    assert.equal(await kind(Buffer.concat([Buffer.from(OTA), Buffer.from([0])])), 'ota');
  });
  test('only a prefix of the marker at the very end -> no', async () => {
    for (let n = 1; n < OTA.length; n++) {
      assert.equal(await kind(imageWith(OTA.slice(0, n), { size: 1024, offset: -n })), 'no', `prefix of ${n} chars`);
    }
  });
  test('marker for version 2 -> not recognised', async () => {
    assert.equal(await kind(imageWith('OTAFIX-ETHDFU-2')), 'no');
    assert.equal(await kind(imageWith('OTAFIX-ETHDFU-')), 'no');
    assert.equal(await kind(imageWith('otafix-ethdfu-1')), 'no');
  });
  test('marker interrupted by a byte -> no', async () => {
    assert.equal(await kind(imageWith('OTAFIX-ET\0HDFU-1')), 'no');
  });
  test('false start before the real marker (OOTAFIX-ETHDFU-1) -> ota', async () => {
    assert.equal(await kind(imageWith('OOTAFIX-ETHDFU-1')), 'ota');
    assert.equal(await kind(imageWith('OTAOTAFIX-ETHDFU-1', { offset: -18 })), 'ota');
    assert.equal(await kind(imageWith('OTAFIX-ETHDFOTAFIX-ETHDFU-1')), 'ota');
  });
  test('several false starts, then the marker, with filler ending in O', async () => {
    const b = Buffer.concat([Buffer.from('OTAFIX-ETHDFU-OTAFIX-ETHDFU-OTAFIX-ETHDFU-1'), Buffer.alloc(5, 0x4F)]);
    assert.equal(b.length % 4, 0);
    assert.equal(await kind(b), 'ota');
  });
  test('eth.status only -> no-ota', async () => {
    assert.equal(await kind(imageWith('eth.status')), 'no-ota');
    assert.equal(await kind(imageWith('eth.status', { offset: 0 })), 'no-ota');
    assert.equal(await kind(imageWith('eth.status', { offset: -10 })), 'no-ota');
  });
  test('eth.status prefix at the end -> no', async () => {
    assert.equal(await kind(imageWith('eth.statu', { offset: -9 })), 'no');
    assert.equal(await kind(imageWith('eth.statuz')), 'no');
  });
  test('both markers -> ota; marker for version 2 plus eth.status -> no-ota', async () => {
    const b = imageWith(OTA, { offset: 10 }); Buffer.from('eth.status').copy(b, 500);
    assert.equal(await kind(b), 'ota');
    const c = imageWith('OTAFIX-ETHDFU-2', { offset: 10 }); Buffer.from('eth.status').copy(c, 500);
    assert.equal(await kind(c), 'no-ota');
  });
  test('detection also works on deflated entries', async () => {
    const z = makeDfuZip({ bin: imageWith(OTA), method: 'deflate' });
    assert.equal((await read(z)).ethernet, 'ota');
  });
});
