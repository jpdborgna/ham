# MeshCore Ethernet for RAK4631 + RAK13800: test build 2026-11-27

Pre-release builds of the pull requests listed in the [README](../README.md#upstream-status). Tested on one RAK4631 + RAK13800 + RAK19018 PoE on a RAK19007 base; results in [TESTS.md](../TESTS.md).

| File | Built from |
|---|---|
| `update-wiscore_rak4631_ethernet_board_bootloader-0.9.2-OTAFIX2.3-BP1.4-10-g7b41ff7_nosd.uf2` | OTAFIX `pr/ethernet-dfu` `7b41ff7`, `make BOARD=wiscore_rak4631_ethernet_board`, Debian `gcc-arm-none-eabi` 14.2.1 |
| `MeshCore-dev-b278ae82-RAK_4631_repeater_ethernet.uf2` / `.zip` | MeshCore `pr/ethernet-ota` `b278ae82` (on `dev` `b3466741`), `pio run -e RAK_4631_repeater_ethernet` |
| `eth_dfu_upload.py` | OTAFIX `pr/ethernet-dfu` `tools/eth_dfu_upload.py` |

Note: the firmware was built from `b278ae82`. When I opened the PRs I folded one commit into another, so that tree is now commit [`bac1b234`](https://github.com/jpdborgna/MeshCore/commit/bac1b234) on branch `ethernet-ota` of my fork: the same code, file for file.

Checksums: `SHA256SUMS`.

No password on the network console, and no signature check on updates: trusted networks only. Keep USB as your way back.

License: the bootloader, firmware and uploader are built from MIT-licensed projects (OTAFIX bootloader, MeshCore) and stay under MIT.
