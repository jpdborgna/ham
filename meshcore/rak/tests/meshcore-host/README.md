# MeshCore Ethernet CLI: host tests

Runs the firmware's Ethernet CLI code (`src/helpers/nrf52/EthernetCLI.h`,
`EthernetWebSocket.h`, `EthernetDfu.h`) on a PC, unmodified, against a model of the
W5100S library, under AddressSanitizer and UBSan. No hardware needed.

## Run

    ./run.sh                      # tests ~/src/MeshCore (whatever is checked out)
    ./run.sh /path/to/MeshCore    # another checkout or worktree
    ./run.sh /path/to/MeshCore "24 " "26 "   # only the cases whose name contains these

Needs `g++` (C++17, with ASan/UBSan), `python3` (standard library only) and Linux
(the tests map fake flash/RAM at the nRF52 addresses with `mmap`). Takes about
3 minutes. Uses TCP ports 8123 and 8124 on 127.0.0.1, so run one copy at a time.
Build products go to a temporary directory and are removed afterwards.

A checkout without `EthernetDfu.h` (the WebSocket CLI on its own) is detected, and the
`eth.ota` tests are skipped.

## What is tested

`unit.cpp`, calling the functions directly:

- `eth.ota` dispatch: exact, spaces/tabs around it, look-alikes (`eth.otax`,
  `eth.ota x`), 1000 characters of garbage; reply buffers are exactly 160 bytes.
- The bootloader marker scan (start address clamping, marker at the edges).
- The 28-byte params block handed to the bootloader: exact bytes, GPREGRET 0x45, with
  and without the SoftDevice, nothing written outside the block, and a bootloader-side
  check written from the contract accepts it.

`test_cli.py`, over real TCP connections to `clihost` (a mimic of the firmware's main
loop; commands the Ethernet code doesn't handle are answered `got[<command>]`):

- 01-13, 15, 16: WebSocket handshake, Origin rules, framing, ping/close, protocol
  errors, a seeded fuzz run.
- 14: over-long lines are answered `ERR: line too long` and never run, for two
  buffer sizes, over telnet and WebSocket; the longest line that fits still runs.
- 17-22: sessions (newest wins, pending handshakes don't disturb the session), no
  stale half-lines, socket slots return to two listeners, number of sends per reply.
- 23, 27: `eth.status`.
- 24: `get prv.key` and `set prv.key` reach the CLI on network sessions (nothing is filtered).
- 25: `Ethernet.maintain()` (DHCP) is never called while all four sockets are in use,
  and resumes afterwards.
- 26-30: `eth.ota` end to end: reply first, then radio off, params block, reset;
  refused without the bootloader marker (also when only a stale marker is left beyond
  the first 1 KB) and without an IP address; look-alikes reach the CLI and nothing
  resets.

## Files

- `run.sh`: builds and runs everything.
- `unit.cpp`, `clihost.cpp`, `test_cli.py`: the tests.
- `fake_nrf.h`: fake bootloader flash and params RAM at the real addresses.
- `stub/`: host versions of `Arduino.h`, the RAK13800 W5100S library (four socket
  slots on POSIX sockets), the nRF52 SDK calls and `target.h`.

## Limits

This is a model: the W5100S library stub follows the real library's socket handling,
but timing, SPI and the chip itself are not simulated. DHCP is not modelled beyond
counting `maintain()` calls. The real CLI (`CommonCLI`) is not linked in.

## Telnet-only check (standalone fixes)

`telnet-only/run.sh <checkout> longlines|short|stack` builds the same `clihost.cpp` against a tree
without the WebSocket (the long-line and dead-connection PRs on their own) and checks telnet:
lines of 158-1000 characters, CRLF, reconnects, an abrupt client reset. ASan/UBSan. The W5100S
mock does not model retransmission timing.
