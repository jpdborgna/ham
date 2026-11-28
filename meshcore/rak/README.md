# Ethernet for MeshCore on the RAK4631

I have a RAK4631 node up on a pole. It used to run Meshtastic and I moved it to MeshCore. It has a RAK13800 Ethernet module and a RAK19018 PoE module, so it's wired, but every config change or firmware update still meant USB or a phone in Bluetooth range. That means a ladder.

So I spent a few days making it manageable over Ethernet, with a lot of help from Claude Code:

- **The web config tool connects to the node by IP.** The firmware serves its console on a WebSocket, and the tool talks to it like it talks to USB.
- **Firmware updates over Ethernet,** from the browser or the command line, in under a minute.

This folder has the guide, the binaries I tested, the test suites and the raw evidence from the hardware tests. The changes are proposed upstream; see [Upstream status](#upstream-status).

| | |
|---|---|
| [Guide](#before-you-start-is-this-for-you) | Install and use it on your own node |
| [`TESTS.md`](TESTS.md) | How it was built and tested, every test with its result |
| [`evidence/`](evidence/) | Raw output of the hardware tests |
| [`tests/`](tests/) | PC-side test suites: bootloader simulator, firmware console on the host, config tool |
| [Releases](https://github.com/jpdborgna/ham/releases) | The binaries (bootloader, firmware, uploader script) with `SHA256SUMS` |

## Before you start: is this for you?

- **Tested hardware:** one unit only, a **RAK4631 + RAK13800 + RAK19018 PoE on a RAK19007 base**, powered by PoE with a battery, with and without USB plugged in. Untested: PoE with no battery (my unit's battery can't be disconnected), other base boards and other Ethernet modules.
- **Power:** keep a charged battery on PoE nodes. The RAK19018 needs a minimum load of 200 mA at 5 V, and this node draws roughly half that. Below the minimum, a PoE switch may cut power, more likely when the Ethernet link drops. A charged LiPo keeps the node alive through that, and through a cable pull during an update, for a few hours.
- **Security:** the node's network ports have **no password**: the console (telnet on port 23, WebSocket on 8023) and the update port (8024). Anyone who can reach the node on your network can change settings, read or replace the node's private key (its identity on the mesh) and install any firmware. Put the node on a network you trust.
- **Your way back is USB.** Keep a USB cable and the regular OTAFIX bootloader at hand (step 1), and you can always undo everything.

## What you need

- The node, on a network with DHCP.
- A USB cable, for the one-time setup.
- A PC on the same network, with:
  - a Chromium-based browser (Chrome, Edge, Brave) for the USB steps; any modern browser should work for the network steps (tested with Brave);
  - a way to serve a folder locally: Python, or Node.js (see step 5);
  - a telnet or netcat client for the network check (see step 4).

**Downloads** (from this repository's [releases](https://github.com/jpdborgna/ham/releases)):

| File | What it is |
|---|---|
| `update-wiscore_rak4631_ethernet_board_bootloader-…-g7b41ff7_nosd.uf2` | The OTAFIX bootloader with Ethernet update support |
| `MeshCore-dev-b278ae82-RAK_4631_repeater_ethernet.uf2` and `.zip` | MeshCore repeater, Ethernet build, from MeshCore `dev` plus the pull requests below. The `.uf2` is for step 2, the `.zip` for updates. |
| `eth_dfu_upload.py` | Command-line uploader (also in the bootloader branch, `tools/`) |
| `SHA256SUMS` | Checksums |

## Step 1: Install the Ethernet-capable bootloader

[OTAFIX](https://github.com/oltaco/Adafruit_nRF52_Bootloader_OTAFIX) is the community bootloader most MeshCore RAK users already run; this is a version of it that can also receive firmware over Ethernet. Your settings and node identity are kept, since they live in a separate area of flash. Still, export your config first (Info & Actions → Export).

1. Connect the node over USB and **double-press reset** within half a second. A drive called **RAK4631** appears.
2. Optional: copy `INFO_UF2.TXT` somewhere, so you know what you had. For a rollback, also download the regular OTAFIX `update-wiscore_rak4631_board_bootloader-…_nosd.uf2` from its [releases](https://github.com/oltaco/Adafruit_nRF52_Bootloader_OTAFIX/releases).
3. Copy the Ethernet bootloader `.uf2` onto the drive. The drive disappears and the LEDs blink. **Don't unplug for 10 seconds.** Windows may complain that the copy didn't finish; that's normal.
4. The node comes back as the **RAK4631** drive. Open `INFO_UF2.TXT`: the first line shows the new version. Press reset **once**, and your current firmware starts as before. (A double press keeps it on the drive.)

## Step 2: Install the Ethernet firmware

Same drag-and-drop: double-press reset, then copy the firmware `.uf2` onto the **RAK4631** drive. The node reboots into the new firmware by itself.

From now on, only install **Ethernet builds** (`RAK_4631_repeater_ethernet` or the room-server equivalent). A non-Ethernet build takes the node off the network. The config tool warns you if you pick one.

## Step 3: Find the node's IP

Either:
- look in your router's list of DHCP clients, or
- in the config tool connected over USB, run `eth.status` in the console. It answers `ETH: 192.168.1.50:23 ws:8023 ota:8024`.

Then **reserve that address in your router** so it doesn't change: the node only uses DHCP.

## Step 4: Check it over the network, then put it up

Before you unplug USB and climb anything, make sure you can talk to the node over Ethernet. Open a plain TCP connection to port 23 from your PC:

- **Linux / macOS:** `nc <node-ip> 23` (or `telnet <node-ip> 23`)
- **Windows:** `telnet <node-ip> 23` (turn on **Telnet Client** in *Windows Features* first), or PuTTY with connection type **Telnet**

You get `MeshCore Repeater CLI`. Type `ver` and Enter: it answers with the firmware version. Then `eth.status`: `ota:8024` at the end means updates over Ethernet will work.

Now unplug USB and try once more, so you know it works on PoE (and battery) alone. If it does, you're done with USB: the node can go up the pole. Everything from here on happens over the network.

Don't use `ping` for this check: the Ethernet chip answers ping on its own, even when the firmware isn't running.

## Step 5: Configure it from the config tool (any time)

You don't need this to finish the setup: the node already works. This is how you change its settings from now on, without USB.

The hosted site, https://config.meshcore.io, can't do this. The node speaks plain, unencrypted WebSocket, and browsers don't let HTTPS pages use that. The node also refuses pages from anywhere but your own computer, so a website you visit can't reconfigure it. So you run a copy of the same tool locally. Nothing gets installed; it's just a folder served on your computer.

1. Get the tool with the Ethernet changes: [`jpdborgna/config.meshcore.io`, branch `ethernet-ota`](https://github.com/jpdborgna/config.meshcore.io/tree/ethernet-ota) (or `git clone -b ethernet-ota https://github.com/jpdborgna/config.meshcore.io.git`). No git? Use GitHub's **Code → Download ZIP** and unzip it.
2. In that folder, start a local server and leave the window open:
   - **Linux / macOS:** `python3 -m http.server 8000 --bind 127.0.0.1`
   - **Windows:** `py -m http.server 8000 --bind 127.0.0.1`
   - **No Python:** `npx serve -l tcp://127.0.0.1:8000` (needs Node.js)
3. Open **http://localhost:8000**, type the node's IP in the header and click **Network**.

It works as it does over USB. Run `eth.status`: `ota:8024` means the firmware found the Ethernet-capable bootloader.

## Step 6: Update the firmware over Ethernet (when there's a new version)

Nothing to do now: the node already runs the Ethernet firmware from step 2. Come back here when you want to install a newer Ethernet build.

1. Connected over **Network**, click **Update over Ethernet** under **Info & Actions**.
2. Pick the new firmware `.zip`. The tool checks it before anything is sent: a valid package, and an Ethernet build.
3. Click **Start update** and keep the page open and in front; browsers slow down background tabs. The node reboots into update mode and stops repeating until it's done. The page uploads the firmware with a progress bar, in under a minute.
4. On **Device programmed**, the node starts the new firmware and the page reconnects by itself.

If the upload is interrupted, the node waits in update mode: click **Retry**. If you reloaded or closed the page, open it again and click **Resume update** in the header. If you start the update mode and never upload, the node goes back to its current firmware after 5 minutes.

**From the command line instead**, with the standard `adafruit-nrfutil` uploader:

```
python3 -m venv .venv && . .venv/bin/activate
pip install adafruit-nrfutil intelhex       # or: pip install -r requirements.txt in the bootloader repository
python eth_dfu_upload.py <node-ip> firmware.zip
```

Run `eth.ota` in the node's console first; it answers with the address to upload to.

## When something goes wrong

| What you see | What to do |
|---|---|
| **Network** can't connect | Check that the node runs an Ethernet build with WebSocket: `eth.status` over USB shows `ws:8023`. Check that your PC can reach the node's network: no VLAN or firewall blocking TCP 8023. Note that another open session (telnet, another tab) is replaced by the new one. Don't rely on `ping`: the Ethernet chip answers it on its own, even when the firmware isn't running. |
| `eth.status` says `ota:no-bootloader` | The node has the regular bootloader. Do step 1 (needs USB). |
| The upload can't reach the node | TCP 8024 must be reachable from your PC. If nothing was uploaded, the node goes back to its firmware after 5 minutes. |
| The upload stopped halfway | The old firmware is already erased, and the node waits in update mode. Retry, or **Resume update** after a reload. |
| Power was lost during the update | The node should come back in update mode at the same address when power returns: retry. This was tested in simulation, not on hardware. If it doesn't come back: Bluetooth OTA from a phone, or USB (double-press reset, then copy a firmware `.uf2`). |
| A Bluetooth OTA was cut off (the phone slept) | The node waits in Bluetooth update mode, advertised as `4631_DFU`. Retry the update from the phone and keep the screen on. |
| You want to undo everything | Copy the regular OTAFIX `.uf2` onto the drive (step 1). Your firmware keeps working, without Ethernet updates. |

## Known limitations

- **DHCP only.** The node can't be given a fixed address; use a DHCP reservation. During an update, the bootloader keeps the leased address without renewing it.
- **Over Ethernet you can only update MeshCore itself.** The bootloader, and the Bluetooth stack it relies on (Nordic's SoftDevice), can't be updated over the network. Those still need USB, like step 1. The bootloader refuses such packages over Ethernet before erasing anything.
- **No password on the console or the update port, and updates aren't signed.** Anyone who can reach the node on your network can configure it or install firmware. Trusted networks only.
- **Power cut during a tiny window** (about 0.1 s, while the bootloader saves its settings): the node comes back in Bluetooth update mode instead of Ethernet.
- **Untested:** PoE with no battery connected (every test here ran on PoE with a battery, with and without USB), other base boards and other Ethernet modules.

## How it works, in short

Browsers can't open raw network connections but can open WebSockets, so the Ethernet firmware now serves its console on a WebSocket (port 8023) too. The config tool treats it like the USB serial port.

For updates, there's no room in flash for a second copy of the firmware, so the bootloader writes the new one over the old, as Bluetooth OTA already does. The firmware hands its network settings to the bootloader and reboots. The bootloader receives the firmware on port 8024, using the same protocol as the USB uploader, so standard tools work too. The details, and every test with its evidence, are in [`TESTS.md`](TESTS.md).

## Building it yourself (Linux, or WSL on Windows)

**Bootloader** (needs `arm-none-eabi-gcc`, e.g. `sudo apt install gcc-arm-none-eabi`):
```
git clone --recurse-submodules -b ethernet-dfu https://github.com/jpdborgna/Adafruit_nRF52_Bootloader_OTAFIX.git
cd Adafruit_nRF52_Bootloader_OTAFIX
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
make BOARD=wiscore_rak4631_ethernet_board all
# -> _build/build-wiscore_rak4631_ethernet_board/update-…_nosd.uf2
```

**Firmware:**
```
git clone -b ethernet-ota https://github.com/jpdborgna/MeshCore.git
cd MeshCore
python3 -m venv .venv && . .venv/bin/activate
pip install platformio
pio run -e RAK_4631_repeater_ethernet
# -> .pio/build/RAK_4631_repeater_ethernet/firmware.zip (and firmware.hex)
```

## Upstream status

Everything is proposed upstream. Until it's merged, use the binaries from the release or build from my forks: [MeshCore](https://github.com/jpdborgna/MeshCore/tree/ethernet-ota) (`ethernet-ota`), [bootloader](https://github.com/jpdborgna/Adafruit_nRF52_Bootloader_OTAFIX/tree/ethernet-dfu) (`ethernet-dfu`), [config tool](https://github.com/jpdborgna/config.meshcore.io/tree/ethernet-ota) (`ethernet-ota`).

| Project | Change | Status |
|---|---|---|
| MeshCore | Ethernet CLI: fix a buffer over-read when a line fills the buffer | [#3980](https://github.com/meshcore-dev/MeshCore/pull/3980) |
| MeshCore | Ethernet CLI: refuse lines that don't fit the buffer | [#3981](https://github.com/meshcore-dev/MeshCore/pull/3981) |
| MeshCore | WebSocket access to the CLI | issue [#3983](https://github.com/meshcore-dev/MeshCore/issues/3983), PR [#3985](https://github.com/meshcore-dev/MeshCore/pull/3985) |
| MeshCore | `eth.ota` | [#3986](https://github.com/meshcore-dev/MeshCore/pull/3986), waits for the bootloader |
| OTAFIX | Build requirements | [#65](https://github.com/oltaco/Adafruit_nRF52_Bootloader_OTAFIX/pull/65) |
| OTAFIX | Ethernet update mode | [#66](https://github.com/oltaco/Adafruit_nRF52_Bootloader_OTAFIX/pull/66) |
| Config tool | Network connection; update over Ethernet | [#6](https://github.com/meshcore-dev/config.meshcore.io/pull/6), [#7](https://github.com/meshcore-dev/config.meshcore.io/pull/7) |

---

Built with Claude Code (an AI coding assistant). I decided what to build, read the code and ran the hardware tests on my node; [`TESTS.md`](TESTS.md) has the details.
