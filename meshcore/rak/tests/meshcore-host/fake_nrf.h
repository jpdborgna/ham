// Fake nRF52 memory for the host tests: flash at the bootloader's real address and the
// RAM page that holds the Ethernet DFU params block, so EthernetDfu.h runs unmodified.
#pragma once
#include <sys/mman.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <nrf_soc.h>

static FakeUicr fake_uicr;  FakeUicr* NRF_UICR = &fake_uicr;
static FakePower fake_power; FakePower* NRF_POWER = &fake_power;
int g_irq_off; uint8_t g_sd_enabled; uint32_t g_sd_gpregret; int g_radio_off;

#define FAKE_BL_START   0xF4000UL
#define FAKE_BL_END     0xFE000UL
#define FAKE_RAM_PAGE   0x20007000UL
#define FAKE_PARAMS     0x20007FC0UL
#define FAKE_MARKER     "OTAFIX-ETHDFU-1"

// bootloader: "eth" = marker 0x200 into the bootloader, "stale" = marker only in a later
// page (left over from a larger bootloader), anything else = no marker
static void fake_nrf_init(const char* bootloader) {
  void* f = mmap((void*)FAKE_BL_START, FAKE_BL_END - FAKE_BL_START, PROT_READ | PROT_WRITE,
                 MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
  void* r = mmap((void*)FAKE_RAM_PAGE, 0x1000, PROT_READ | PROT_WRITE,
                 MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
  if (f != (void*)FAKE_BL_START || r != (void*)FAKE_RAM_PAGE) { perror("mmap"); exit(2); }
  memset(f, 0xFF, FAKE_BL_END - FAKE_BL_START);
  memset(r, 0xA5, 0x1000);
  fake_uicr.NRFFW[0] = 0xFFFFFFFF;  // erased: the firmware falls back to the default start
  if (bootloader && !strcmp(bootloader, "eth")) memcpy((char*)f + 0x200, FAKE_MARKER, strlen(FAKE_MARKER));
  if (bootloader && !strcmp(bootloader, "stale")) memcpy((char*)f + 0x9000, FAKE_MARKER, strlen(FAKE_MARKER));
}
