/* Flash model for the bootloader sim: a file-backed image of the nRF52840 flash, mapped at its real addresses,
   because the bootloader code under test dereferences absolute addresses (application at DFU_BANK_0_REGION_START,
   bootloader settings page at BOOTLOADER_SETTINGS_ADDRESS). Implements the NVMC functions the bootloader calls
   (nrfx_nvmc_page_erase / nrfx_nvmc_words_write) with NOR semantics (erase -> 0xFF, a write can only clear bits)
   and a configurable blocking time, and checks that only bank 0 and the settings page are touched. */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include "nrf.h"
#include "nrfx_nvmc.h"
#include "nrf_wdt.h"
#include "nrf_sdm.h"
#include "dfu_types.h"
#include "bootloader_types.h"
#include "bootloader_settings.h"
#include "crc16.h"
#include "flash.h"

flash_stats_t g_flash_stats;
long g_erase_ms, g_write_ms_page;
pl_t g_pl;
uint8_t g_sd_info[0x20];
NRF_FICR_Type g_nrf_ficr = { .CODEPAGESIZE = 4096, .CODESIZE = 256 };
NRF_UICR_Type g_nrf_uicr;
NVIC_Type g_nvic;
NRF_WDT_Type g_nrf_wdt;

#define LOGF(...) do { fprintf(stderr, "[flash] " __VA_ARGS__); fputc('\n', stderr); } while (0)
#define VIOLF(...) do { g_flash_stats.violations++; fprintf(stderr, "[flash] VIOLATION: " __VA_ARGS__); fputc('\n', stderr); } while (0)

static uint8_t *fl;   /* fl[addr] for addr >= FLASH_MAP_LO */

uint32_t flash_app_start(void) { return DFU_BANK_0_REGION_START; }
static uint32_t app_end(void) { return BOOTLOADER_REGION_START - DFU_APP_DATA_RESERVED; }
static void block_ms(long ms) { if (ms > 0) { g_blocking = 1; usleep(ms * 1000); g_blocking = 0; } }

static void sd_info_fill(void) {
  memset(g_sd_info, 0, sizeof g_sd_info);
  g_sd_info[0] = 0x20;                         /* info struct size */
  *(uint32_t *) (g_sd_info + 0x04) = SD_MAGIC_NUMBER;
  *(uint32_t *) (g_sd_info + 0x08) = 0x26000;  /* s140 6.1.1: application starts at 0x26000 */
  *(uint16_t *) (g_sd_info + 0x0C) = 0x00B6;   /* its FWID */
}

void flash_open(const char *path, int with_app) {
  sd_info_fill();
  int fd = open(path, O_RDWR | O_CREAT, 0644); struct stat st;
  if (fd < 0 || fstat(fd, &st)) { perror("flash image"); exit(2); }
  int fresh = st.st_size < (off_t) FLASH_SIZE;
  if (fresh) { uint8_t *ff = malloc(FLASH_SIZE); memset(ff, 0xFF, FLASH_SIZE); if (pwrite(fd, ff, FLASH_SIZE, 0) != FLASH_SIZE) { perror("flash init"); exit(2); } free(ff); }
  void *m = mmap((void *) FLASH_MAP_LO, FLASH_SIZE - FLASH_MAP_LO, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED_NOREPLACE, fd, FLASH_MAP_LO);
  if (m == MAP_FAILED) { perror("mmap flash"); exit(2); }
  fl = (uint8_t *) 0;                          /* addresses are absolute */
  close(fd);
  if (fresh && with_app) {                     /* a device with a valid application, as left by an earlier update */
    uint8_t *a = (uint8_t *) (uintptr_t) DFU_BANK_0_REGION_START; unsigned x = 12345;
    for (uint32_t i = 0; i < OLD_APP_SIZE; i++) { x = x * 1103515245u + 12345u; a[i] = x >> 16; }
    *(uint32_t *) a = 0x20040000; *(uint32_t *) (a + 4) = 0x00030001;          /* initial SP, reset vector: not erased flash */
    bootloader_settings_t s; memset(&s, 0, sizeof s);
    s.bank_0 = BANK_VALID_APP; s.bank_1 = BANK_INVALID_APP; s.bank_0_size = OLD_APP_SIZE; s.bank_0_crc = crc16_compute(a, OLD_APP_SIZE, NULL);
    memset((void *) (uintptr_t) BOOTLOADER_SETTINGS_ADDRESS, 0xFF, CODE_PAGE_SIZE);
    memcpy((void *) (uintptr_t) BOOTLOADER_SETTINGS_ADDRESS, &s, sizeof s);
  }
}

void bootloader_util_settings_get(const bootloader_settings_t **pp) { *pp = (bootloader_settings_t const *) (uintptr_t) BOOTLOADER_SETTINGS_ADDRESS; }

static int region_ok(uint32_t a, uint32_t len) {
  uint32_t e = a + len;
  if (a >= DFU_BANK_0_REGION_START && e <= app_end()) return 1;
  if (a >= BOOTLOADER_SETTINGS_ADDRESS && e <= BOOTLOADER_SETTINGS_ADDRESS + CODE_PAGE_SIZE) return 1;
  return 0;
}
static int is_settings(uint32_t a) { return a >= BOOTLOADER_SETTINGS_ADDRESS && a < BOOTLOADER_SETTINGS_ADDRESS + CODE_PAGE_SIZE; }
static int pl_is(const char *k, long n) { return g_pl.kind && !strcmp(g_pl.kind, k) && g_pl.n == n; }

nrfx_err_t nrfx_nvmc_page_erase(uint32_t a) {
  if (a % CODE_PAGE_SIZE) { VIOLF("erase at unaligned address 0x%X", a); return 1; }
  if (!region_ok(a, CODE_PAGE_SIZE)) { VIOLF("erase of 0x%X: outside bank 0 and the settings page", a); return 1; }
  if (!is_settings(a) && pl_is("erase", g_flash_stats.app_erases)) sim_power_loss("before erasing the application page");
  LOGF("erase 0x%05X", a);
  block_ms(g_erase_ms);
  memset((void *) (uintptr_t) a, 0xFF, CODE_PAGE_SIZE); g_flash_stats.erases++;
  if (is_settings(a)) { g_flash_stats.settings_erases++; if (pl_is("settings-erased", g_flash_stats.settings_erases)) sim_power_loss("settings page erased, not yet rewritten"); }
  else g_flash_stats.app_erases++;
  return 0;
}

void nrfx_nvmc_words_write(uint32_t a, void const *src, uint32_t n) {
  if (a % 4) { VIOLF("write at unaligned address 0x%X", a); return; }
  if (!region_ok(a, n * 4)) { VIOLF("write of %u words at 0x%X: outside bank 0 and the settings page", n, a); return; }
  int st = is_settings(a); uint32_t nw = n;
  if (st && pl_is("settings-torn", g_flash_stats.settings_writes + 1)) nw = n / 2;
  LOGF("write 0x%05X %uw%s", a, nw, nw != n ? " (TORN)" : "");
  block_ms(g_write_ms_page * (long) nw / 1024);
  uint32_t *d = (uint32_t *) (uintptr_t) a; uint32_t const *s = src;
  for (uint32_t i = 0; i < nw; i++) {
    if (s[i] & ~d[i]) VIOLF("NOR violation at 0x%X: writing 0x%08X over 0x%08X needs a 0 -> 1 transition (page not erased)", a + 4 * i, s[i], d[i]);
    d[i] &= s[i];
  }
  g_flash_stats.words_written += nw; g_flash_stats.writes++;
  if (st) g_flash_stats.settings_writes++;
  if (nw != n) { g_flash_stats.torn_writes++; sim_power_loss("settings page write torn"); }
  if (st && pl_is("settings-saved", g_flash_stats.settings_writes)) sim_power_loss("settings page saved");
}
void nrfx_nvmc_word_write(uint32_t a, uint32_t v) { nrfx_nvmc_words_write(a, &v, 1); }

void flash_pl_data_packet(long n) { if (pl_is("data", n)) sim_power_loss("in the data phase"); }
