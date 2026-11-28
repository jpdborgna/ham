#!/usr/bin/env python3
"""Build-time patch on a TEMP COPY: replace the body of static spi_xfer() in eth_dfu.c by mock_spi_xfer()."""
import re, sys
src, dst = sys.argv[1], sys.argv[2]
t = open(src).read()
m = re.search(r'static\s+(?:inline\s+)?uint8_t\s+spi_xfer\s*\(\s*uint8_t\s+(\w+)\s*\)\s*\{', t)
if not m: sys.exit("PATCH FAILED: static uint8_t spi_xfer(uint8_t) not found in %s" % src)
i, depth = m.end(), 1
while depth and i < len(t):
    depth += (t[i] == '{') - (t[i] == '}'); i += 1
if depth: sys.exit("PATCH FAILED: unbalanced braces in spi_xfer")
line_after = t.count('\n', 0, i) + 1
new = t[:m.end()] + "\n  extern uint8_t mock_spi_xfer(uint8_t); return mock_spi_xfer(%s);\n}\n" % m.group(1) + '#line %d "%s"\n' % (line_after, src) + t[i:]
open(dst, 'w').write('#line 1 "%s"\n' % src + new)
print("patched spi_xfer body in", src)
