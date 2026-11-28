#!/usr/bin/env python3
"""mkfixtures.py OUTDIR: write fixture DFU zips (see readDfuPackage in lib/eth-dfu.js)."""
import json, os, sys, zipfile


def ccitt(data):  # CRC16-CCITT, init 0xFFFF, poly 0x1021 (what the DFU init packet uses)
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def make(path, marker, size=64 * 1024):
    bin_ = bytearray((i * 7 + 3) & 0xFF for i in range(size))  # deterministic, no ASCII markers
    if marker:
        bin_[1000:1000 + len(marker)] = marker
    bin_ = bytes(bin_)
    assert len(bin_) % 4 == 0
    crc = ccitt(bin_)
    dat = bytes(12) + bytes([crc & 0xFF, crc >> 8])  # 14 bytes, ends with LE crc16
    manifest = {'manifest': {'application': {
        'bin_file': 'firmware.bin', 'dat_file': 'firmware.dat',
        'init_packet_data': {'firmware_crc16': crc}}}}
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_STORED) as z:
        z.writestr('manifest.json', json.dumps(manifest))
        z.writestr('firmware.bin', bin_)
        z.writestr('firmware.dat', dat)


if __name__ == '__main__':
    out = sys.argv[1]
    os.makedirs(out, exist_ok=True)
    make(f'{out}/ethernet.zip', b'OTAFIX-ETHDFU-1')
    make(f'{out}/no-ota.zip', b'eth.status')
    make(f'{out}/plain.zip', b'')
    # slow-upload fixture: bigger image (more packets) so --ack-delay gives a long upload
    make(f'{out}/ethernet-big.zip', b'OTAFIX-ETHDFU-1', size=256 * 1024)
    open(f'{out}/not-a-zip.zip', 'wb').write(b'this is just text, not a zip file\n' * 20)
    print('fixtures in', out)
