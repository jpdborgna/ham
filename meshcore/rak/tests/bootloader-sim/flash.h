#ifndef FLASH_H
#define FLASH_H
#include <stdint.h>
#include <stdbool.h>
/* File-backed model of the nRF52840 flash, mapped at its real addresses. See flash.c. */
#define FLASH_SIZE      0x100000u
#define FLASH_MAP_LO    0x10000u        /* addresses below vm.mmap_min_addr cannot be mapped (MBR, SoftDevice start) */
#define OLD_APP_SIZE    21000u          /* application present in a freshly created flash image */
typedef struct {
  long erases, app_erases, settings_erases, words_written, writes, settings_writes, settings_skipped_identical, violations;
  long torn_writes;
} flash_stats_t;
extern flash_stats_t g_flash_stats;
extern long g_erase_ms;                 /* time a page erase blocks the CPU (the device: up to 85 ms) */
extern long g_write_ms_page;            /* time writing one 4 KiB page blocks the CPU */
extern volatile int g_blocking;
extern uint8_t g_sd_info[0x20];
/* power loss triggers (the sim decides what to do; these never return) */
void sim_power_loss(const char *where) __attribute__((noreturn));
typedef struct { const char *kind; long n; } pl_t;
extern pl_t g_pl;                       /* armed trigger, kind == NULL when none */
void flash_open(const char *path, int with_app);   /* creates the image (erased, SoftDevice info, optionally a valid old app) if missing */
void flash_pl_data_packet(long n_data_pkts);       /* called by the sim after each data packet */
uint32_t flash_app_start(void);
#endif
