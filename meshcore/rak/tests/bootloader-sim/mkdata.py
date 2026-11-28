#!/usr/bin/env python3
"""Create data/app.bin (300 KiB random, 1/8 of bytes forced to 0xC0/0xDB to stress SLIP escaping), data/fw.zip, and the
SoftDevice / bootloader / SoftDevice+bootloader packages (small random payloads) that the Ethernet update must refuse.
Needs adafruit-nrfutil (NRFUTIL, else PATH)."""
import random, subprocess, os, sys, shutil
here = os.path.dirname(os.path.abspath(__file__)); d = here + '/data'; os.makedirs(d, exist_ok=True)
nu = os.environ.get('NRFUTIL') or shutil.which('adafruit-nrfutil')
if not nu: sys.exit('adafruit-nrfutil not found: put it on PATH or set NRFUTIL=/path/to/adafruit-nrfutil')
common = ['dfu', 'genpkg', '--dev-type', '0x0052', '--dev-revision', '52840', '--sd-req', '0xFFFE']
r = random.Random(1234)
if not os.path.exists(d + '/fw.zip'):
    n = 300 * 1024; b = bytearray(r.randbytes(n))
    for i in r.sample(range(n), n // 8): b[i] = r.choice([0xC0, 0xDB])
    open(d + '/app.bin', 'wb').write(b)
    subprocess.check_call([nu, *common, '--application', d + '/app.bin', d + '/fw.zip'])
for name, args in (('sd', ['--softdevice']), ('bl', ['--bootloader']), ('sdbl', ['--softdevice', '--bootloader'])):
    if os.path.exists('%s/%s.zip' % (d, name)): continue
    cmd = [nu, *common]
    for opt in args:
        f = '%s/%s_%s.bin' % (d, name, opt[2:]); open(f, 'wb').write(r.randbytes(8192 if opt == '--softdevice' else 4096)); cmd += [opt, f]
    subprocess.check_call(cmd + ['%s/%s.zip' % (d, name)])

# the application package with one corrupted byte in the image (the init packet still carries the crc16 of the good image)
if not os.path.exists(d + '/fw_badcrc.zip'):
    import zipfile
    zi = zipfile.ZipFile(d + '/fw.zip'); zo = zipfile.ZipFile(d + '/fw_badcrc.zip', 'w', zipfile.ZIP_DEFLATED)
    for n in zi.namelist():
        b = bytearray(zi.read(n))
        if n == 'app.bin': b[150000] ^= 0x10
        zo.writestr(n, bytes(b))
    zo.close()
