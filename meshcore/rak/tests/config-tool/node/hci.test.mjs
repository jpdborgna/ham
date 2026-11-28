// hciPacket against reference vectors generated with adafruit-nrfutil's HciPacket + SLIP encoder.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { hciPacket } from './lib.mjs';

const cases = JSON.parse(fs.readFileSync(new URL('./fixtures/hci_cases.json', import.meta.url), 'utf8'));

test('reference vectors present', () => { assert.ok(cases.length >= 8, `${cases.length} cases`); });

test('hciPacket matches adafruit-nrfutil for every reference vector', () => {
  for (const [i, c] of cases.entries()) {
    assert.deepEqual([...hciPacket(c.seq, c.payload)], c.expect, `case ${i} (seq ${c.seq}, ${c.payload.length} bytes)`);
  }
});

test('result is a Uint8Array delimited by 0xC0 with no raw 0xC0 inside', () => {
  const p = hciPacket(3, [0xC0, 0xDB, 0xC0]);
  assert.ok(p instanceof Uint8Array);
  assert.equal(p[0], 0xC0); assert.equal(p[p.length - 1], 0xC0);
  assert.ok(!p.subarray(1, -1).includes(0xC0));
});

test('accepts a Uint8Array payload (as the uploader passes sub-arrays)', () => {
  const c = cases.find((x) => x.payload.length > 4);
  assert.deepEqual([...hciPacket(c.seq, Uint8Array.from(c.payload))], c.expect);
});
