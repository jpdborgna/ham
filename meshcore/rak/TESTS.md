# How it was built and tested

Companion to the [guide](README.md). Raw output of every hardware test is in [`evidence/`](evidence/).

## How this was built

I wrote this with Claude Code (an AI coding assistant). I decided what to build and the trade-offs, read the code, and ran the hardware tests on my node (Claude Code typed the console and upload commands and saved the output; I handled the hardware, the browser and the phone). The binaries were built from the pull-request branches; the uploader was installed from the bootloader repository's `requirements.txt`, as the guide says. Between steps the code went through review rounds by independent AI agents:

- **Two audit rounds before anything was flashed.** They found:
  - two ways the bootloader could hang with the firmware erased;
  - a mis-configured SPI pin;
  - an out-of-bounds write in the bootloader's WebSocket decoder;
  - a reply-buffer overflow;
  - a page that could reboot a node into an update mode it could never upload to;
  - a "success" message for an image the device had rejected.
- **Hardware testing caught one the audits missed.** After going back to the regular bootloader, the firmware still found a leftover copy of the Ethernet bootloader's marker in flash, and offered an update the device couldn't do (H14 below).
- **A final "roast" by four reviewers:** project maintainers, a senior software engineer, an electronics engineer, and an end user. The changes it led to:
  - a real buffer over-read in MeshCore's existing Ethernet CLI, now a separate 3-line fix;
  - the bootloader now refuses non-firmware packages, keeps its network settings across a power loss, and power-cycles the Ethernet module before giving up;
  - the command became `eth.ota`, so the shared CLI code is untouched;
  - the config tool hides everything network-related on the hosted HTTPS site;
  - corrected PoE and battery advice: the PoE module's minimum load is above what this node draws;
  - clearer errors and safety texts.

## Hardware tests on the final code (2026-11-27)

Run on the code in the release, built from the pull-request branches (see [Versions](#versions)):
- bootloader `update-wiscore_rak4631_ethernet_board_bootloader-0.9.2-OTAFIX2.3-BP1.4-10-g7b41ff7_nosd.uf2`;
- firmware `MeshCore-dev-b278ae82-RAK_4631_repeater_ethernet.uf2` / `.zip`;
- the config tool from its `pr/ethernet-ota` branch;
- for P1 and P2, MeshCore's first PR alone and the WebSocket PR alone.

The long-lines and dead-peers PRs weren't flashed on their own: they were checked on the PC (telnet console built against a model of the Ethernet chip, with memory checks) and on hardware as part of the firmware above.

The raw evidence shows some older commit IDs and version strings (for example `-g29d0437`): those are local builds from before the commits were tidied up for upstream. Same code, except that the older firmware builds still blocked `get prv.key` on network consoles; H33 and P2 were re-run after that block was removed.

| # | Test | Expected | Result |
|---|---|---|---|
| H22 | Install the bootloader and firmware by UF2 | `INFO_UF2` shows the Ethernet bootloader; `eth.status` → `ws:8023 ota:8024` | PASS ([`H22-bootloader-info-uf2.txt`](evidence/H22-bootloader-info-uf2.txt), [`H22-firmware-eth-status.txt`](evidence/H22-firmware-eth-status.txt)) |
| P1 | MeshCore PR 1 build alone: 200-character line over telnet | an error for the cut-off command; `ver` works after | PASS: two `Unknown command` (158 + 42 chars), then `ver` OK ([`P1-line-fix-telnet.txt`](evidence/P1-line-fix-telnet.txt)) |
| P2 | MeshCore WebSocket PR build alone: config tool over Network, reboot, telnet, 200-character line on both, `get prv.key` over WebSocket | settings and console work; reconnects; `ERR: line too long` | PASS: console over telnet and WebSocket, key readable, long lines refused; config tool Network re-checked after dropping the telnet filter ([`P2-websocket-cli.txt`](evidence/P2-websocket-cli.txt)) |
| H23 | `eth.ota` over telnet, WebSocket and USB (also with a trailing space); script upload | OK reply; `Device programmed.`, exit 0; node back, LoRa working | PASS on all three consoles, 34 s per upload. LoRa: a ping from a second node (raki1) succeeds ([`H23-eth-ota-script-upload.txt`](evidence/H23-eth-ota-script-upload.txt)) |
| H24 | Browser **Update over Ethernet**, automatic reconnect | progress, "Device programmed", reconnected | PASS ([`H24-browser-update.txt`](evidence/H24-browser-update.txt)) |
| H25 | Browser: pick a non-Ethernet zip | warning plus "Upload anyway"; don't continue | PASS: Start update disabled until "Upload anyway" is ticked ([`H25-non-ethernet-warning.txt`](evidence/H25-non-ethernet-warning.txt)) |
| H26 | Browser: cancel after the erase, then **Resume update** | confirmation shown; the update completes | PASS ([`H26-cancel-resume.txt`](evidence/H26-cancel-resume.txt)) |
| H27 | Silent `nc <ip> 8024` after `eth.ota` | closed after ~30 s; a normal upload right after works | PASS: closed at 30.0 s, upload OK ([`H27-idle-hangup.txt`](evidence/H27-idle-hangup.txt)) |
| H28 | `eth.ota` and no upload | back to its firmware after 5 minutes | PASS: firmware answering 315 s after `eth.ota` ([`H28-no-upload-timeout.txt`](evidence/H28-no-upload-timeout.txt)) |
| H29 | Ctrl+C mid-upload, then retry; cable pulled mid-upload, then retry | retry succeeds | PASS: Ctrl+C at 16%, cable pulled at 47%; both retries OK ([`H29-interrupt-retry.txt`](evidence/H29-interrupt-retry.txt)) |
| H30 | Interrupted upload, then press reset | back in Ethernet update mode, same address | PASS ([`H30-interrupt-reset.txt`](evidence/H30-interrupt-reset.txt)) |
| H31 | No firmware (interrupted upload), double reset | UF2 drive appears | PASS: drive after the double press, recovered by copying the `.uf2` ([`H31-no-app-double-reset-uf2.txt`](evidence/H31-no-app-double-reset-uf2.txt)) |
| H32 | Bluetooth OTA on this bootloader | works as before | PASS; a first try cut by the phone sleeping left the node waiting as `4631_DFU`, the retry completed ([`H32-ble-ota.txt`](evidence/H32-ble-ota.txt)) |
| H33 | `get prv.key` / `set prv.key` over the network; 200-character line over the network | the key is read and set (my choice: I back up and refresh the identity over the network; the console is for trusted networks only); `ERR: line too long` | PASS: key read over telnet and WebSocket, the same key set back over telnet, identity unchanged; long lines refused ([`H33-console-hardening.txt`](evidence/H33-console-hardening.txt)) |
| H34 | Regular OTAFIX bootloader: `eth.ota`, config tool | refused, no reboot; the tool explains | PASS: `ota:no-bootloader`, `ERR: bootloader has no Ethernet update support`, no reboot, the tool explains with a README link; firmware boots across both bootloader swaps ([`H34-regular-bootloader.txt`](evidence/H34-regular-bootloader.txt)) |
| H35 | Script upload of a bootloader package (optional, last, USB ready) | refused within seconds; node boots its firmware | PASS: connection dropped, firmware back with `ota:8024` ([`H35-bootloader-package-refused.txt`](evidence/H35-bootloader-package-refused.txt)) |

## PC-side tests on the final code

| Area | How | Result |
|---|---|---|
| Bootloader | Simulator compiling the real `eth_dfu.c`, `bootloader.c`, DFU and flash code against a W5100S register model, driving the real `adafruit-nrfutil` ([tests/bootloader-sim](tests/bootloader-sim/)) | 55 scenarios pass, 1 known (nrfutil's fixed erase-time assumption, same as over USB), 5 informational. Includes power loss at 7 points, rejected packages, idle connections, chip recovery. |
| Bootloader WebSocket | 213 malformed handshake and frame cases, plain and under AddressSanitizer/UBSan | 213/213 |
| Firmware | The real `EthernetCLI.h`, `EthernetWebSocket.h` and `EthernetDfu.h` on the host against a W5100S library mock, under ASan/UBSan ([tests/meshcore-host](tests/meshcore-host/)) | 60/60 |
| Config tool | Node tests of the uploader and ZIP reader; end-to-end uploads from the real JavaScript to the bootloader simulator; headless Firefox flows and screenshots ([tests/config-tool](tests/config-tool/)) | 138/138; 6/6, byte-identical images; 8/8; 46 screenshots |
| Other boards | `wiscore_rak4631_board` built from master, dev and the PR | byte-identical |

## Not re-run on the final code

From the first round (2026-11-25, first version of the code). Every other first-round test was repeated above on the final code, and its old result was dropped.

| # | Test | Expected | Result | Evidence |
|---|---|---|---|---|
| H13a | PoE + battery, USB unplugged | update mode and full upload work without USB | PASS | [`H13a-poe-battery-no-usb.txt`](evidence/H13a-poe-battery-no-usb.txt) |
| H13b | PoE only (no battery, no USB) | all of the above | not tested: the test unit's battery can't be disconnected | — |
| H15 | Total power loss mid-upload (PoE only) | not bricked: comes back in Bluetooth OTA; double reset reaches UF2 | not tested: the test unit's battery can't be disconnected | — |
| — | Browser: reload the page mid-update, then finish with **Resume update** | update completes | passed on 2026-11-26 code; not re-run on the final code (H26 covers cancel then **Resume update**) | — |

**Observation:** twice during testing, after USB was plugged in to a device that was already running (Ethernet unplugged, on battery), the USB serial console stopped answering (commands timed out) until the device was reset. The unmodified upstream config tool showed the same, and it also happened after a plain reset with no Ethernet update involved. It could not be reproduced afterwards in six attempts: four Ethernet updates with USB plugged in, re-plugging USB, booting without USB, and booting without USB or Ethernet (80 of 80 commands answered over two minutes). Cause unknown. Workaround: press reset once with USB plugged in.

## Versions

H13a ran on the first version of the code (2026-11-25), which was never published.

Everything else (the pull-request branches):

| Component | Branches (commit) | Base |
|---|---|---|
| OTAFIX bootloader | `pr/build-requirements` (`a98d1a0`) → `pr/ethernet-dfu` (`7b41ff7`) | `dev` `5aa44bf` |
| MeshCore | `pr/ethernet-cli-line-fix` (`fb798840`) → `pr/ethernet-cli-long-lines` (`6b3c7097`); `pr/ethernet-cli-dead-peers` (`244f545d`); `pr/ethernet-websocket-cli` (`9cbacfdf`, on both) → `pr/ethernet-ota` (`b278ae82`) | `dev` `b3466741` |
| Config tool | `pr/network-connection` (`9131087`) → `pr/ethernet-ota` (`85183de`) | `main` `aff42ad` |
