# Config tool tests

Tests for the Ethernet parts of the MeshCore config web tool (`config.meshcore.io`):
the network connection UI and the firmware update over Ethernet (`lib/eth-dfu.js`).
They test the checkout in `REPO` (default `~/src/config.meshcore.io`) as it is; nothing
is copied or built into this directory.

```
./run.sh                       # everything (about 7 minutes)
./run-node.sh                  # Node tests only (about 1 minute)
SIM=/path/to/sim ./run-node.sh # ... plus the end-to-end upload to the bootloader simulator
./run-ui.sh [shots|flows]      # headless Firefox: screenshots and/or click-through flows
```

Needs Node 20 or newer, Python 3 and Firefox. No npm packages.

## What is covered

`node/` (Node's own test runner; the library is loaded from `REPO`):

- `package.test.mjs`: `readDfuPackage` with crafted zips: truncated, lying sizes, oversized,
  zip bomb, wrong CRC32 / CRC16, bad manifests, SoftDevice and bootloader packages (refused),
  and the Ethernet-build detection (`OTAFIX-ETHDFU-1` marker).
- `hci.test.mjs`: HCI/SLIP packets against vectors generated with `adafruit-nrfutil`
  (`fixtures/hci_cases.json`).
- `upload.test.mjs`: `ethDfuUpload` against `fake-bootloader.mjs` (a WebSocket server in plain
  Node that acks DFU packets): full upload, out-of-sequence ack, acks split or coalesced
  across messages, connection closed mid-upload, no ack, no confirmation, a port that opens
  late or never, cancel at each stage.
- `e2e-sim.mjs` (only with `SIM`): the real library uploads to the real bootloader code
  running in the host simulator, and the image the simulator wrote is compared with the
  package. The simulator is not in this directory: build it from the bootloader tests and
  pass its binary in `SIM`. It is started as
  `sim --port P --out image.bin --state state.bin --frame-ns 0 --startup-ms 90000 [--reboot]`.

`ui/` (headless Firefox; `server.py` serves `REPO` and injects `harness.js` into the page):

- `shots.py`: the screenshots in `screenshots/`, each at 360 px and 1100 px wide: the header
  on an http page and on a simulated https page, every state of the Ethernet update dialog,
  and the "Update over Ethernet" button.
- `flows.py`: click-through flows with assertions, uploading to `node/fake-bootloader.mjs`:
  happy path, cancel before and after the erase (confirmation), unreachable device,
  not-an-Ethernet package ("Upload anyway"), unconfirmed update, the https header, and the
  text of the network connection failure.

## Limits

- The "https" page is simulated: `server.py` serves the same files under `/sim-https/` with
  `location.protocol` replaced by `'https:'` in `src/gui.js`. It is not a TLS page.
- The flows use the **Resume update** path (no connected device). Sending `eth.ota` to a
  device and reconnecting after the update are not covered here: that needs hardware.
- Some screenshots are set up by writing the dialog state directly instead of going through
  the flow (`failed-unreachable`, `unavailable-device-error`, `unavailable-no-reply`,
  `actions-eth-button`); `harness.js` says which.
- Only Firefox (ESR 153) and Node 20 were used. Web Serial needs Chrome or Edge and is not
  tested here.
