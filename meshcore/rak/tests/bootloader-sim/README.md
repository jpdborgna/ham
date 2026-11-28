# Ethernet DFU bootloader host test

Runs the Ethernet firmware-update code of the nRF52 bootloader (Adafruit_nRF52_Bootloader_OTAFIX with `ETHERNET_DFU`) on the development
machine, against a model of the WIZnet W5100S chip with a real TCP socket behind it, and drives it with the real `adafruit-nrfutil`
(over a pty bridged to TCP or to a WebSocket) and with hand-made clients. Nothing here needs hardware.

One command, against any checkout of the bootloader:

    REPO=/path/to/Adafruit_nRF52_Bootloader_OTAFIX ./run_all.sh

Exit status 0 only if no source check, scenario or adversarial case failed. The last lines are a summary and `RESULT: PASS` or `RESULT: FAIL`.

## Requirements

* Linux (uses `MAP_FIXED_NOREPLACE`, ptys, `/proc/self/exe`), `gcc`, `make`, `python3` (3.8 or newer, standard library only).
* `adafruit-nrfutil` (tested with 0.5.3.post16): on `PATH` (activate its virtualenv) or `NRFUTIL=/path/to/adafruit-nrfutil`.
  It is used both to build the test packages and as the DFU client.
* `REPO` defaults to `../../../Adafruit_nRF52_Bootloader_OTAFIX` relative to this folder. The files are read, never changed. A different
  `REPO` triggers a rebuild.
* The WebSocket tests need nothing extra: the client side is hand-written in `wsbridge.py` / `ws_adv.py`.
* About 2 CPU cores per simulated device while it runs (the simulated main loop spins like the real one); the default is `-j` = number of
  CPUs, at most 12. Several tests measure real time (30 s, 45 s, 60 s limits), so run on a machine that is not overloaded.
* Takes roughly 5 to 8 minutes.

## Usage

    ./run_all.sh                           everything
    ./run_all.sh -j 4                      fewer parallel scenarios
    ./run_all.sh --scen A R1 P3            only these scenarios (names below; skips the adversarial suite)
    ./run_all.sh --adv b l                 only these adversarial groups (a group letter or part of a group name; skips the scenarios)
    ./run_all.sh --scen Q1 --adv h.reject  both
    ./run_all.sh --clean                   remove build/, run*/, data/, __pycache__/

Single steps: `make REPO=...` (builds `build/sim` and `build/sim_asan`), `python3 mkdata.py`, `python3 scen.py [-j N] [NAME...]`,
`python3 ws_adv.py [--sim build/sim_asan --run-dir run_adv_asan] [-j N] [FILTER...]`, `python3 check_loop.py REPO`.

## What is real code and what is a model

Compiled unmodified from `REPO` (by path, at build time):

| file | role |
|---|---|
| `src/eth_dfu.c` | the Ethernet transport. Only the body of the static `spi_xfer()` is replaced (by `patch_spi.py`, on a temporary copy) so that SPI bytes go to the chip model instead of the nRF SPI0 registers |
| `lib/sdk11/.../bootloader_dfu/bootloader.c` | settings save, `bootloader_dfu_update_process()`, `bootloader_app_is_valid()`, `bootloader_dfu_start()` with the real `wait_for_events()` loop and the startup timer handler |
| `lib/sdk11/.../bootloader_dfu/dfu_single_bank.c` | `dfu_start_pkt_handle()`, `dfu_prepare_func_app_erase()` (page erase loop), data/init/validate/activate |
| `lib/sdk11/.../bootloader_dfu/dfu_transport_serial.c` | packet queue and `process_dfu_packet()` (including the teardown on a refused start packet) |
| `src/dfu_init.c` | init packet checks and the CRC16 check of the flashed image |
| `src/flash_nrf5x.c` | page buffering for data writes |
| `lib/sdk/.../hci/*`, `crc16.c`, `app_scheduler.c` | SLIP, HCI transport, CRC, scheduler |

The real functions `dfu_start_pkt_handle`, `dfu_prepare_func_app_erase`, `bootloader_dfu_update_process`, `bootloader_app_is_valid`,
`eth_dfu_params_backup` and `eth_dfu_params_restore` are therefore the ones in `REPO`. The sim observes some of them through the linker's
`--wrap` (`dfu_start_pkt_handle`, `dfu_init_pkt_handle`, `dfu_data_pkt_handle`, `dfu_image_validate`, `dfu_image_activate`,
`bootloader_dfu_update_process`): the wrapper logs and calls the real function.

Modelled or mirrored (this folder):

* `w5100s.c`: the W5100S at SPI frame level (registers, socket 0, 2 KB TX/RX rings, command busy bit) with socket 0 on a real localhost
  TCP socket; PHY-less. Options: chip absent / wedged / slow to come up (`--ready-ms`, default 61 ms), `--latch N` (does not answer soft or
  hardware resets until the slot has been power cycled N times, with CS and RESET held low for at least `--latch-off-ms`). It counts power
  cycles, hardware resets and SPI accesses that come earlier than 61 ms after power-on or reset release (reported as violations).
* `flash.c`: a file-backed image of the nRF52840 flash mapped at its real addresses (application at 0x26000, settings page at 0xFF000),
  `nrfx_nvmc_page_erase()` / `nrfx_nvmc_words_write()` with NOR semantics (erase gives 0xFF, a write may only clear bits; anything else is
  reported as a violation), a configurable blocking time per page erase (`--erase-ms`, the device: up to 85 ms) and per page write
  (`--write-ms-page`), and a check that only bank 0 and the settings page are touched. `bootloader_util_settings_get()` returns the mapped
  settings page. A fresh image has a SoftDevice information struct, a valid 21000-byte application and matching settings.
  Addresses below 0x10000 (MBR, the SoftDevice information struct at 0x3000) cannot be mapped by an ordinary process
  (`vm.mmap_min_addr`); the SoftDevice information struct reads are redirected to a copy in RAM by `mock/nrf_sdm.h`.
* `sim.c`: timers (32768 Hz app_timer on the host clock, driven from the real loop through `nrf_wdt_started()` in `mock/nrf_wdt.h`),
  GPIO/SPI registers, no-init RAM page (network parameters, double reset flag), GPREGRET, soft reset and power loss, pstorage / SoftDevice
  / BLE stubs that abort if they are ever reached (they are not on the Ethernet path), and a hand-copied `main()` and `check_dfu_mode()` of
  `src/main.c` (`main.c` cannot be compiled on the host; the BLE and USB branches end the run with reason `ble_ota` / `usb_dfu`).
  `check_loop.py` compares the original with the recorded md5 in `loop.md5` and prints `WARN` when it has changed: re-read the mirror in
  `sim.c`, then `python3 check_loop.py REPO --update`.
* `mock/`: headers that replace the nRF SDK / CMSIS pieces the real files include.

Boot model: boot 0 is what the harness starts. Normally the application has requested Ethernet DFU (GPREGRET 0x45 and the parameter block in
RAM). `--cold-boot 0` starts as after a power-on (RAM and GPREGRET lost). A soft reset (`NVIC_SystemReset`, also `APP_ERROR_CHECK`) re-executes
the sim with RAM and GPREGRET kept (`--reboot`); a power loss (`--powerloss-at`) re-executes it as a cold boot. The flash file survives both.
Power loss points: `start` (when the start packet arrives), `settings-saved:K` (after the K-th settings page write), `erase:N` (before the
application page erase number N, counted from 0), `data:N` (after N data packets), `settings-erased:K` (settings page erased, not rewritten),
`settings-torn:K` (only the first half of the settings words written).

Not modelled: the PHY link, TCP retransmission timing of the chip, the nRF52 watchdog (the application's watchdog survives into the
bootloader on the device; the sim does not model it, see below), USB, BLE/OTA, the SoftDevice, `board_teardown()` (only its source is
checked, see "Source checks"), flash timing beyond the configured blocking times, interrupts.

## How to read the results

Each scenario prints one line: `STATUS name (seconds) evidence`. The logs are in `run/<name>/` (`sim.log` has every flash erase/write,
every DFU packet and every boot decision; `result.txt` repeats the line). The adversarial suite prints one line per case and logs per
group in `run_adv/<group>/` (`run_adv_asan/` for the sanitizer build).

* `PASS` - the expectation in the evidence text holds.
* `FAIL`, `FINDING` - the run fails. `FINDING` is used for behaviour that looks wrong but is not a plain assertion (device hung, did not reset).
* `KNOWN` - scenario B3 only, see below. Not a failure.
* `INFO` - behaviour that is documented, not asserted (Q4, U1 to U4, and some adversarial cases that describe what the code does).

`SIM-SUMMARY` at the end of each `sim.log` lists counters: flash erases and writes, settings page writes, power cycles, hardware resets, early
SPI accesses, violations (chip model + flash model), the settings page contents (`bank_0`, `eth_saved`).

## Scenarios

Application update over TCP (nrfutil, 300 KiB random image, 600 data packets):

| name | what it checks |
|---|---|
| A, A0 | full update; flash holds the image, settings valid, CRC validated, exactly 75 application page erases, 2 settings page erases and writes (save before the erase, save at completion; the one after the erase is skipped), no power cycle or hardware reset of a healthy chip. A0: no emulated SPI delay |
| B1, B2, B3 | the start packet handler blocks (pages + settings page) x erase time: slightly shorter than, 0.7 s longer than and 2.5 s longer than what nrfutil waits |
| C | connection idle for 20 s before the data starts |
| D | host closes at 200 packets: device resets after about 2 s and a retry succeeds |
| E1, E2 | host vanishes mid-update (chip model blackhole / SIGSTOP): device resets after 60 s |
| F | nobody connects: startup timeout, teardown, pins; with no application the timeout resets back into Ethernet DFU |
| G | idle client until the startup timeout; repeated connect/close; a second client while one is connected |
| H1 to H7 | garbage at the start of a connection or injected mid-transfer (random bytes, oversize SLIP frames): hang-up or recovery, then a clean update |
| I1 | chip never answers: init fails after exactly 3 slot power cycles (4 rounds, one hardware reset each) in about 2.1 to 2.5 s, slot left powered |
| I2 to I4 | chip wedges mid-transfer (3 ways): no hang, reset, back in Ethernet DFU |
| I5 | chip wedges during init: no hang |
| W1 to W5 | the same over WebSocket (browser style, 7-byte frames, foreign Origin, no Origin, close at 200 packets) |

Only application images over Ethernet:

| name | what it checks |
|---|---|
| R1, R2, R3 | SoftDevice-only, bootloader-only, SoftDevice+bootloader package (`adafruit-nrfutil genpkg`) with the real nrfutil: start packet refused with `NRF_ERROR_NOT_SUPPORTED`, connection closed by the device within ms, nrfutil fails in under 5 s, flash and settings byte-identical, no flash operation, device resets and boots the application without re-entering Ethernet DFU; then a normal update on the same device works |
| R4 | the same over WebSocket |
| R5 | raw start packets with update modes 0, 1, 2, 3, 5, 6, 7, 8, 0x0C, 0x80, 0xFF, one fresh device each |
| R6 | the refusal on a device without a valid application: it comes back into Ethernet DFU |

Idle connections before the update (30 s):

| name | what it checks |
|---|---|
| Q1 | silent client is disconnected at 30 s (not earlier, not at the startup timeout), no reset, then a normal update works |
| Q2 | the startup timer is not restarted by the hang-up (45 s timeout, second idle client dropped at 45 s) |
| Q3 | partial WebSocket handshake then silence: disconnected at 30 s; then a WebSocket update works |
| Q4 | INFO: one byte every 20 s keeps the connection (each received byte restarts the idle time) |
| Q5 | mid-update the 30 s limit does not apply (hand-made client, 40 s silence after the start packet, then the init packet is acknowledged) |

Network parameters in the settings page (power loss, `--cold-boot` = RAM and GPREGRET lost):

| name | what it checks |
|---|---|
| P1 to P7 | power lost after the settings save before the erase, after the first erased page, mid erase loop, before the last erase, after the first data packet, mid data phase, after the last data packet: next power-on enters Ethernet DFU with the saved IP/port/MAC, retry succeeds, image identical, copy cleared afterwards |
| P8 | power lost right after the final settings save: next power-on starts the new application, no Ethernet DFU |
| V1 | transfer completes but fails the CRC check: no activation, copy kept, device returns to Ethernet DFU, good retry works |
| N1 | power lost at the start packet (nothing done): application starts |
| N2 | after a successful update, with RAM cleared and the application invalidated by other means: no Ethernet DFU (BLE OTA fallback) |
| N3 | damaged copy (one flipped bit in IP, port, crc, magic; erased) is not used; double reset with an intact copy goes to USB/UF2, not Ethernet; valid application again: starts it |
| N4 | repeated startup timeouts after a power-on from the copy keep the device in Ethernet DFU |
| U1 to U4 | INFO: power lost inside a settings page write (erased not rewritten, torn) before the erase and at completion; documents what the next power-on does |

Slot power cycle:

| name | what it checks |
|---|---|
| T1, T2 | chip latched until power-cycled once / three times (ignores resets): found after the cycle, update works; counters match |
| T3 | latched for more than three cycles: init fails after exactly 3 power cycles, POWER_EN left high |
| T4 | model self-check: a latch that needs 150 ms off is not cleared by the 100 ms the bootloader uses |
| T5 | healthy chip, ready 61 ms and 200 ms after power-on: no power cycle, no hardware reset, no SPI access earlier than 61 ms |

Adversarial WebSocket suite (`ws_adv.py`, plain build and ASan+UBSan build): `a` Accept key, `b` Origin (http and https localhost forms allowed,
everything else refused, truncated values), `c` key header, `d` segmentation, `e` request size, `f` NUL bytes, `g` frames (control, fragmented,
reserved, masks), `h` garbage after close/reject with delayed chip DISCON, `i` connections held until the startup timeout, `j` bytes after the
blank line in the same send, `k` 30 aborted connections in a row, `l` handshake split at every byte boundary around the blank line.

## Source checks (`check_loop.py`)

* the mirrored `main()` / `check_dfu_mode()` of `src/main.c` (see above) and `ETH_DFU_TIMEOUT_MS`;
* `linker/nrf52840.ld` and `nrf52840_debug.ld`: the parameter block has its own region at `ETH_DFU_PARAMS_ADDR`, after NOINIT;
* `src/boards/boards.c`: `board_teardown()` skips `ETH_PIN_POWER_EN` (text match only; nothing runs this code).

## Known limitations

* B3 (`KNOWN`): adafruit-nrfutil sleeps a fixed (pages + 1) x 0.0897 s after the start packet and gives up when the device is still busy
  erasing and does not acknowledge within 1 s. A start packet that blocks the device for 2.5 s longer than that fails with nrfutil. This is a
  property of the host tool; the bootloader erases (and, over Ethernet, saves the settings page first) in the start packet handler.
* nrfutil exits with status 0 even when an upload failed; the scenarios use the "Device programmed" text instead.
* The settings page CRC field stays 0 after a successful update (`m_image_crc` in `dfu_single_bank.c` is never set), so the bootloader does
  not re-check the image CRC at boot. The CRC is checked once, in `dfu_image_validate()`, before the settings are written. This is how the
  stock bootloader behaves.
* The sim runs in real time. The SPI cost per frame is emulated by busy waiting (`--frame-ns`, default 8000 in scen.py).
* The init of a chip that never answers now takes about 2.1 to 2.5 s (previously about 0.5 s). A watchdog started by the application
  persists into the bootloader on the device; this is not modelled.
