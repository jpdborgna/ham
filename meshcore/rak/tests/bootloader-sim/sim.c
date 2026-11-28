/* Host simulator of the bootloader's Ethernet DFU path.
   Real code under test (compiled unmodified from the repo): eth_dfu.c (only the body of spi_xfer() is replaced, see
   patch_spi.py), bootloader.c, dfu_single_bank.c, dfu_transport_serial.c, src/dfu_init.c, src/flash_nrf5x.c,
   hci_slip / hci_transport / hci_mem_pool, crc16, app_scheduler.
   Modelled here: the W5100S (w5100s.c), the nRF52840 flash (flash.c), timers, GPIO/SPI registers, the reset/power-loss
   behaviour of the device, and the boot decision of main.c check_dfu_mode(), which cannot be compiled on the host and
   is mirrored below (check_loop.py warns when the original changes). */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <signal.h>
#include <pthread.h>
#include <execinfo.h>
#include <sys/mman.h>
#include <time.h>
#include "nrf.h"
#include "boards.h"
#include "sdk_common.h"
#include "app_timer.h"
#include "app_scheduler.h"
#include "app_error.h"
#include "dfu.h"
#include "dfu_types.h"
#include "dfu_transport.h"
#include "bootloader.h"
#include "bootloader_types.h"
#include "bootloader_settings.h"
#include "crc16.h"
#include "nrf_mbr.h"
#include "pstorage.h"
#include "eth_dfu.h"
#include "w5100s.h"
#include "flash.h"

/* ---------------- options ---------------- */
static struct {
  int port; const char *flash, *state; long startup_ms, hang_s, max_run_s, wedge_at_pkt, stop_after_data_pkts;
  int reboot, boot, no_app, cold_boot, gpregret, no_params, double_reset, reset_pin, pl_boot;
} O = { .port = 18024, .flash = "flash.bin", .state = "state.bin", .startup_ms = 5 * 60 * 1000, .hang_s = 10, .max_run_s = 300, .cold_boot = -1, .gpregret = -1 };
static int g_blackhole_armed;

/* ---------------- stats / logging ---------------- */
static uint64_t t_boot; static long frames_first, frames_last;
static long n_data_pkts, n_data_bytes, n_resets; static uint64_t t_first_data, t_last_data;
static uint32_t st_sd, st_bl, st_app; static int got_start, activated, start_refused;
static long init_bytes, max_loop_gap_us; static int sched_overflows, startup_fired;
static volatile uint64_t g_loop_iter; volatile int g_blocking;
static double wall(void) { struct timespec t; clock_gettime(CLOCK_REALTIME, &t); return t.tv_sec + t.tv_nsec / 1e9; }
#define LOG(...) do { fprintf(stderr, "[sim t=%7.3f w=%.3f] ", (now_ns() - t_boot) / 1e9, wall()); fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } while (0)

static const char *g_reason = "running";
static void summary(int code) {
  double dt = t_last_data > t_first_data ? (t_last_data - t_first_data) / 1e9 : 0;
  bootloader_settings_t const *bs; bootloader_util_settings_get(&bs);
  chip_print_pins();
  fprintf(stderr, "SIM-SUMMARY reason=%s code=%d boot=%d t=%.3f start=%d sd=%u bl=%u app=%u init_bytes=%ld data_pkts=%ld data_bytes=%ld xfer_s=%.3f kBps=%.2f activated=%d "
          "frames=%ld spi_reads=%ld spi_writes=%ld chip_violations=%ld flash_violations=%ld violations=%ld accepts=%ld listens=%ld closes=%ld rx_bytes=%ld tx_bytes=%ld max_ring_used=%ld timeouts=%ld "
          "resets_hw=%ld resets_soft=%ld lagged_discons=%ld sim_resets=%ld max_loop_gap_ms=%.1f sched_ovf=%d frames_per_data_byte=%.2f "
          "pwr_ons=%ld pwr_cycles=%ld pwr_cycles_ineffective=%ld min_off_ms=%.0f spi_early=%ld pin_power_en=%d "
          "flash_erases=%ld flash_app_erases=%ld settings_erases=%ld flash_writes=%ld settings_writes=%ld bank_0=0x%X bank_0_crc=0x%04X bank_0_size=%u app_valid=%d eth_saved=%d\n",
          g_reason, code, O.boot, (now_ns() - t_boot) / 1e9, got_start, st_sd, st_bl, st_app, init_bytes, n_data_pkts, n_data_bytes, dt,
          dt ? n_data_bytes / 1000.0 / dt : 0, activated, g_chip_stats.frames, g_chip_stats.reads, g_chip_stats.writes, g_chip_stats.violations, g_flash_stats.violations,
          g_chip_stats.violations + g_flash_stats.violations, g_chip_stats.accepts, g_chip_stats.listens,
          g_chip_stats.closes, g_chip_stats.rx_bytes, g_chip_stats.tx_bytes, g_chip_stats.max_ring_used, g_chip_stats.timeouts, g_chip_stats.resets_hw, g_chip_stats.resets_soft, g_chip_stats.lagged_discons, n_resets,
          max_loop_gap_us / 1000.0, sched_overflows, n_data_bytes ? (double)(frames_last - frames_first) / n_data_bytes : 0.0,
          g_chip_stats.power_ons, g_chip_stats.power_cycles, g_chip_stats.power_cycles_ineffective, g_chip_stats.min_off_ms, g_chip_stats.spi_early, chip_pin_level(ETH_PIN_POWER_EN),
          g_flash_stats.erases, g_flash_stats.app_erases, g_flash_stats.settings_erases, g_flash_stats.writes, g_flash_stats.settings_writes, bs->bank_0, bs->bank_0_crc, bs->bank_0_size,
          bootloader_app_is_valid(), bs->eth.params.magic == ETH_DFU_PARAMS_MAGIC);
}
static void finish(const char *reason, int code) { g_reason = reason; summary(code); fflush(NULL); chip_close_all(); _exit(code); }
static void unexpected(const char *what) { LOG("UNEXPECTED call to %s: not reachable in the Ethernet DFU path", what); g_flash_stats.violations++; finish("unexpected_call", 23); }

/* ---------------- no-init RAM (params block, double-reset flag) ---------------- */
#define RAM_PAGE (ETH_DFU_PARAMS_ADDR & ~0xFFFUL)
#define DFU_DBL_RESET_MAGIC 0x5A1AD5
#define DFU_DBL_RESET_APP   0x4ee5677e
#define DFU_DBL_RESET_MEM   0x20007F7C
static void params_build(eth_dfu_params_t *p) {
  memset(p, 0, sizeof *p);
  p->magic = ETH_DFU_PARAMS_MAGIC;
  uint8_t ip[4] = {127,0,0,1}, nm[4] = {255,0,0,0}, gw[4] = {127,0,0,1}, mac[6] = {0x02,0x11,0x22,0x33,0x44,0x55};
  memcpy(p->ip, ip, 4); memcpy(p->netmask, nm, 4); memcpy(p->gateway, gw, 4); memcpy(p->mac, mac, 6);
  p->port = O.port;
  uint32_t sum = 0; const uint8_t *b = (const uint8_t *)p;               /* same as the application's EthernetDfu.h */
  for (size_t i = 0; i < offsetof(eth_dfu_params_t, check); i++) sum += b[i];
  p->check = ~sum;
}
/* How the CPU comes up. Boot 0 is what the harness starts: normally the application has requested Ethernet DFU (GPREGRET and
   the params in RAM). --cold-boot N is a power-on (RAM and GPREGRET lost). Later boots are soft resets: RAM and GPREGRET kept. */
static void ram_setup(void) {
  void *m = mmap((void *) RAM_PAGE, 0x1000, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
  if (m == MAP_FAILED) { perror("mmap RAM page"); exit(2); }
  int cold = O.boot == O.cold_boot; FILE *f;
  if (cold) { g_nrf_power.GPREGRET = O.boot == 0 && O.gpregret >= 0 ? O.gpregret : 0; g_nrf_power.RESETREAS = 0; }
  else if (O.boot > 0) {
    uint32_t g = 0;
    if (!(f = fopen(O.state, "rb")) || fread((void *) RAM_PAGE, 0x1000, 1, f) != 1 || fread(&g, sizeof g, 1, f) != 1) { fprintf(stderr, "no reset state in %s\n", O.state); exit(2); }
    fclose(f); g_nrf_power.GPREGRET = g; g_nrf_power.RESETREAS = 4;   /* SREQ */
  } else {
    eth_dfu_params_t p; params_build(&p); if (!O.no_params) memcpy((void *) ETH_DFU_PARAMS_ADDR, &p, sizeof p);
    g_nrf_power.GPREGRET = O.gpregret >= 0 ? O.gpregret : DFU_MAGIC_ETH_RESET; g_nrf_power.RESETREAS = 4;
  }
  if (O.boot == 0 || cold) {
    if (O.double_reset) *(uint32_t *) DFU_DBL_RESET_MEM = DFU_DBL_RESET_MAGIC;
    if (O.reset_pin || O.double_reset) g_nrf_power.RESETREAS = POWER_RESETREAS_RESETPIN_Msk;
  }
}

/* ---------------- reset ("device reboot") and power loss ---------------- */
static char **g_argv;
static void reexec(int cold) {
  chip_close_all(); fflush(NULL);
  char nb[16]; snprintf(nb, sizeof nb, "%d", O.boot + 1);
  char **av = calloc(1000, sizeof *av); int n = 0; for (; g_argv[n]; n++) av[n] = g_argv[n];
  av[n++] = "--boot"; av[n++] = strdup(nb); if (cold) { av[n++] = "--cold-boot"; av[n++] = strdup(nb); }
  execv("/proc/self/exe", av); perror("execv"); _exit(3);
}
void mock_system_reset(void) {
  n_resets++;
  LOG("DEVICE RESET (NVIC_SystemReset) requested");
  if (!O.reboot) finish("reset", 42);
  FILE *f = fopen(O.state, "wb"); fwrite((void *) RAM_PAGE, 0x1000, 1, f); uint32_t g = g_nrf_power.GPREGRET; fwrite(&g, sizeof g, 1, f); fclose(f);   /* no-init RAM and flash survive */
  fprintf(stderr, "SIM-REBOOT boot=%d summary-before: data_pkts=%ld frames=%ld\n", O.boot, n_data_pkts, g_chip_stats.frames);
  reexec(0);
}
/* The supply is gone: the flash file stays as it is, RAM, GPREGRET and the chip are lost. The next start is a cold boot. */
void sim_power_loss(const char *where) {
  LOG("POWER LOSS %s", where); n_resets++;
  if (!O.reboot) finish("powerloss", 44);
  unlink(O.state);
  fprintf(stderr, "SIM-REBOOT boot=%d (power loss) summary-before: data_pkts=%ld frames=%ld\n", O.boot, n_data_pkts, g_chip_stats.frames);
  reexec(1);
}
void mock_app_error(uint32_t code, const char *file, int line) {
  LOG("APP_ERROR code=0x%x at %s:%d -> device reset (as app_error_fault_handler)", code, file, line);
  mock_system_reset();
}
void app_error_fault_handler(uint32_t id, uint32_t pc, uint32_t info) { (void)id; (void)pc; (void)info; mock_system_reset(); }


/* ---------------- app_timer (host clock, 32768 Hz, 24-bit) ---------------- */
static app_timer_t *timers[16]; static int ntimers;
uint32_t app_timer_init(void) { return NRF_SUCCESS; }
/* Like the real app_timer, the RTC only counts while at least one timer is running (it is stopped otherwise). */
static uint64_t rtc_ns, rtc_last;
static void rtc_sync(void) {
  uint64_t n = now_ns(); int run = 0;
  for (int i = 0; i < ntimers; i++) run |= timers[i]->running;
  if (run && rtc_last) rtc_ns += n - rtc_last;
  rtc_last = n;
}
uint32_t app_timer_cnt_get(void) { rtc_sync(); return (uint32_t)((rtc_ns * 32768ull / 1000000000ull) & 0xFFFFFF); }
uint32_t app_timer_cnt_diff_compute(uint32_t to, uint32_t from) { return (to - from) & 0xFFFFFF; }
uint32_t app_timer_create(app_timer_id_t const *id, app_timer_mode_t mode, app_timer_timeout_handler_t h) {
  app_timer_t *t = *id; t->handler = h; t->mode = mode; t->created = 1; t->running = 0;
  for (int i = 0; i < ntimers; i++) if (timers[i] == t) return NRF_SUCCESS;
  timers[ntimers++] = t; return NRF_SUCCESS;
}
uint32_t app_timer_start(app_timer_id_t t, uint32_t ticks, void *ctx) {
  if (!t->created) return NRF_ERROR_INVALID_STATE;
  if (ticks < APP_TIMER_MIN_TIMEOUT_TICKS) return NRF_ERROR_INVALID_PARAM;
  rtc_sync();
  t->period_ns = (uint64_t)ticks * 1000000000ull / 32768; t->expiry_ns = now_ns() + t->period_ns; t->ctx = ctx; t->running = 1; return NRF_SUCCESS;
}
uint32_t app_timer_stop(app_timer_id_t t) { rtc_sync(); t->running = 0; return NRF_SUCCESS; }
uint32_t app_timer_stop_all(void) { for (int i = 0; i < ntimers; i++) timers[i]->running = 0; return NRF_SUCCESS; }
static void timer_evt(void *data, uint16_t sz) { app_timer_t *t = *(app_timer_t **)data; (void)sz; t->handler(t->ctx); }
void mock_timers_poll(void) {
  uint64_t n = now_ns(); rtc_sync();
  for (int i = 0; i < ntimers; i++) { app_timer_t *t = timers[i];
    if (t->running && n >= t->expiry_ns) {
      if (t->mode == APP_TIMER_MODE_REPEATED) t->expiry_ns += t->period_ns; else t->running = 0;
      startup_fired++; LOG("startup timer fired (packet_received=%d)", dfu_startup_packet_received);
      if (app_sched_event_put(&t, sizeof t, timer_evt) != NRF_SUCCESS) sched_overflows++;
    } }
}


uint32_t board_millis(void) { return (uint32_t)((now_ns() - t_boot) / 1000000ull); }
void __attribute__((weak)) board_init2(void);
void led_state(uint32_t s) { (void)s; }
bool is_ota(void) { return false; }

/* Called once per iteration of the real wait_for_events() (bootloader.c): through nrf_wdt_started() in mock/nrf_wdt.h. */
void mock_loop_tick(void) {
  static uint64_t last; uint64_t n = now_ns();
  g_loop_iter++; if (last) { long gap = (n - last) / 1000; if (gap > max_loop_gap_us) max_loop_gap_us = gap; } last = n;
  mock_timers_poll();
}

/* ---------------- what the real code calls and the sim does not run ---------------- */
uint32_t pstorage_init(void) { return NRF_SUCCESS; }
uint32_t pstorage_register(pstorage_module_param_t *p, pstorage_handle_t *h) { (void)p; h->block_id = 0; return NRF_SUCCESS; }   /* only the OTA/BLE path stores through pstorage */
uint32_t pstorage_clear(pstorage_handle_t *h, pstorage_size_t s) { (void)h; (void)s; unexpected("pstorage_clear (is_ota() is false)"); return 0; }
uint32_t pstorage_store(pstorage_handle_t *h, uint8_t *d, pstorage_size_t s, pstorage_size_t o) { (void)h; (void)d; (void)s; (void)o; unexpected("pstorage_store (is_ota() is false)"); return 0; }
uint8_t *dfu_page_erased; uint32_t dfu_image_page_count, dfu_base_address;   /* pstorage_raw.c: lazy erase state of the OTA path */
uint32_t sd_mbr_command(sd_mbr_command_t *c) { (void)c; unexpected("sd_mbr_command"); return 0; }
uint32_t sd_softdevice_vector_table_base_set(uint32_t a) { (void)a; unexpected("sd_softdevice_vector_table_base_set"); return 0; }
void bootloader_util_app_start(uint32_t a) { (void)a; unexpected("bootloader_util_app_start"); }
uint32_t dfu_transport_ble_update_start(void) { unexpected("dfu_transport_ble_update_start"); return 0; }
uint32_t dfu_transport_ble_close(void) { unexpected("dfu_transport_ble_close"); return 0; }

/* ---------------- observation of the real DFU core (linker --wrap: the real functions run, unchanged) ---------------- */
uint32_t __real_dfu_start_pkt_handle(dfu_update_packet_t *p);
uint32_t __real_dfu_init_pkt_handle(dfu_update_packet_t *p);
uint32_t __real_dfu_data_pkt_handle(dfu_update_packet_t *p);
uint32_t __real_dfu_image_validate(void);
uint32_t __real_dfu_image_activate(void);
void __real_bootloader_dfu_update_process(dfu_update_status_t u);
uint32_t __wrap_dfu_start_pkt_handle(dfu_update_packet_t *p) {
  dfu_start_packet_t *s = p->params.start_packet; st_sd = s->sd_image_size; st_bl = s->bl_image_size; st_app = s->app_image_size; got_start++;
  LOG("DFU START packet: mode=%u sd=%u bl=%u app=%u", s->dfu_update_mode, st_sd, st_bl, st_app);
  if (g_pl.kind && !strcmp(g_pl.kind, "start")) sim_power_loss("when the DFU start packet arrived (nothing done yet)");
  uint64_t t0 = now_ns(); uint32_t rc = __real_dfu_start_pkt_handle(p);
  if (rc) start_refused++;
  LOG("DFU START handled: rc=0x%x%s after %.0f ms (flash: %ld erases, %ld writes so far)", rc, rc ? " REFUSED" : "", (now_ns() - t0) / 1e6, g_flash_stats.erases, g_flash_stats.writes);
  return rc;
}
uint32_t __wrap_dfu_init_pkt_handle(dfu_update_packet_t *p) {
  size_t n = p->params.data_packet.packet_length * 4; init_bytes += n; LOG("DFU INIT packet: %zu bytes", n); return __real_dfu_init_pkt_handle(p);
}
uint32_t __wrap_dfu_data_pkt_handle(dfu_update_packet_t *p) {
  size_t n = p->params.data_packet.packet_length * 4;
  if (!n_data_pkts) { t_first_data = now_ns(); frames_first = g_chip_stats.frames; }
  uint32_t rc = __real_dfu_data_pkt_handle(p);
  n_data_pkts++; n_data_bytes += n; t_last_data = now_ns(); frames_last = g_chip_stats.frames;
  if (n_data_pkts % 100 == 0) LOG("DATA pkts=%ld bytes=%ld", n_data_pkts, n_data_bytes);
  if (O.wedge_at_pkt && n_data_pkts == O.wedge_at_pkt) { g_chip_cfg.wedge_after = g_chip_stats.frames + 1; LOG("WEDGE armed at data pkt %ld", n_data_pkts); }
  if (O.stop_after_data_pkts && n_data_pkts == O.stop_after_data_pkts && g_blackhole_armed) { g_blackhole = 1; LOG("BLACKHOLE: peer vanished after %ld data packets", n_data_pkts); }
  flash_pl_data_packet(n_data_pkts);
  return rc;
}
uint32_t __wrap_dfu_image_validate(void) { uint32_t rc = __real_dfu_image_validate(); LOG("DFU image_validate -> 0x%x%s", rc, rc ? " (CRC/state check FAILED)" : " (CRC ok)"); return rc; }
uint32_t __wrap_dfu_image_activate(void) {
  uint32_t rc = __real_dfu_image_activate(); activated = rc == 0; LOG("DFU image_activate -> 0x%x (%ld data bytes)", rc, n_data_bytes); return rc;
}
void __wrap_bootloader_dfu_update_process(dfu_update_status_t u) {
  static const char *const nm[] = { "APP_COMPLETE", "SD_COMPLETE", "SD_SWAPPED", "BOOT_COMPLETE", "BANK_0_ERASED", "TIMEOUT", "RESET", "UF2_BOOTLOADER_COMPLETE" };
  long e0 = g_flash_stats.settings_erases, w0 = g_flash_stats.settings_writes;
  __real_bootloader_dfu_update_process(u);
  LOG("bootloader_dfu_update_process(%s): settings page %s", u.status_code < 8 ? nm[u.status_code] : "?", g_flash_stats.settings_writes != w0 ? "written" : g_flash_stats.settings_erases != e0 ? "erased only" : "not written");
}

/* ---------------- watchdog thread: detects the main loop making no progress ---------------- */
static pthread_t main_thr; static void *bt[32]; static int bt_n; static volatile int bt_ready;
static void usr2(int s) { (void)s; bt_n = backtrace(bt, 32); bt_ready = 1; }
static void usr1(int s) { (void)s; g_blackhole = !g_blackhole; }
static void term(int s) { (void)s; g_reason = "sigterm"; summary(0); _exit(0); }
static void *watchdog(void *a) {
  (void)a; uint64_t last_it = 0, last_change = now_ns();
  for (;;) {
    usleep(100000); uint64_t it = g_loop_iter, n = now_ns();
    if (it != last_it || g_blocking) { last_it = it; last_change = n; }
    if ((n - last_change) / 1e9 > O.max_run_s * 0 + O.hang_s) {
      pthread_kill(main_thr, SIGUSR2); for (int i = 0; i < 50 && !bt_ready; i++) usleep(20000);
      fprintf(stderr, "HANG: main loop made no progress for %ld s (SPI frames so far: %ld). Stuck at:\n", O.hang_s, g_chip_stats.frames);
      char cmd[2048]; snprintf(cmd, sizeof cmd, "addr2line -f -C -p -e /proc/%d/exe", getpid()); for (int i = 2; i < bt_n; i++) { char t[32]; snprintf(t, sizeof t, " %p", (void *)((char *)bt[i] - 1)); strcat(cmd, t); }
      FILE *p = popen(cmd, "r"); char l[512]; while (p && fgets(l, sizeof l, p)) fprintf(stderr, "HANG:   %s", l); if (p) pclose(p);
      g_reason = "hang"; summary(20); fflush(NULL); _exit(20);
    }
    if ((n - t_boot) / 1e9 > O.max_run_s) { fprintf(stderr, "sim max runtime exceeded\n"); g_reason = "maxrun"; summary(21); _exit(21); }
  }
}


/* ---------------- src/main.c: check_dfu_mode() and main(), mirrored (not compilable on the host) ----------------
   What is left out: buttons, USB/BLE stack bring-up (the sim ends there with reason ble_ota / usb_dfu). The expressions are kept as
   in main.c; check_loop.py compares the original function with the one recorded in loop.md5. */
#define DFU_MAGIC_OTA_APPJUM            BOOTLOADER_DFU_START
#define DFU_MAGIC_OTA_RESET             0xA8
#define DFU_MAGIC_SERIAL_ONLY_RESET     0x4e
#define DFU_MAGIC_UF2_RESET             0x57
#define DFU_MAGIC_SKIP                  0x6d
#define DFU_DBL_RESET_DELAY             500
#define APP_ASKS_FOR_SINGLE_TAP_RESET() (*((uint32_t*)(DFU_BANK_0_REGION_START + 0x200)) == 0x87eeb07c)
static uint32_t* dbl_reset_mem = ((uint32_t*) DFU_DBL_RESET_MEM);
static bool _ota_dfu = false;
static const char *g_end_reason = "app_start"; static int g_end_code = 30;

static void check_dfu_mode(void) {
  uint32_t const gpregret = NRF_POWER->GPREGRET;
  _ota_dfu = (gpregret == DFU_MAGIC_OTA_APPJUM) || (gpregret == DFU_MAGIC_OTA_RESET);
  bool const serial_only_dfu = (gpregret == DFU_MAGIC_SERIAL_ONLY_RESET);
  bool const uf2_dfu         = (gpregret == DFU_MAGIC_UF2_RESET);
  bool const dfu_skip        = (gpregret == DFU_MAGIC_SKIP);

  bool const eth_request = (gpregret == DFU_MAGIC_ETH_RESET);
  bool eth_dfu = eth_request && eth_dfu_params_valid();
  if (eth_request) NRF_POWER->GPREGRET = 0;

  bool const reason_reset_pin = (NRF_POWER->RESETREAS & POWER_RESETREAS_RESETPIN_Msk) ? true : false;
  bool const double_reset = ((*dbl_reset_mem) == DFU_DBL_RESET_MAGIC) && reason_reset_pin;

  bool dfu_start = _ota_dfu || serial_only_dfu || uf2_dfu || eth_dfu ||
                   (((*dbl_reset_mem) == DFU_DBL_RESET_MAGIC) && reason_reset_pin);

  if (dfu_start || dfu_skip) NRF_POWER->GPREGRET = 0;
  if (dfu_skip) return;

  bool const valid_app = bootloader_app_is_valid();
  bool const just_start_app = valid_app && !dfu_start && (*dbl_reset_mem) == DFU_DBL_RESET_APP;

  if (!just_start_app && APP_ASKS_FOR_SINGLE_TAP_RESET()) dfu_start = 1;

  if (!(just_start_app || dfu_start)) {
    if (reason_reset_pin) {
      (*dbl_reset_mem) = DFU_DBL_RESET_MAGIC;
      LOG("reset pin: waiting %d ms for a double reset (not simulated)", DFU_DBL_RESET_DELAY);
    }
  }

  if (APP_ASKS_FOR_SINGLE_TAP_RESET()) {
    (*dbl_reset_mem) = DFU_DBL_RESET_APP;
  } else {
    (*dbl_reset_mem) = 0;
  }

  if (!valid_app && !dfu_start && !double_reset && eth_dfu_params_restore()) eth_dfu = true;

  if ((dfu_start || !valid_app) && !serial_only_dfu && !uf2_dfu && !double_reset && !eth_dfu) {
    _ota_dfu = true;
  }

  LOG("boot decision: gpregret=0x%02x eth_dfu=%d valid_app=%d dfu_start=%d double_reset=%d ota=%d", gpregret, eth_dfu, valid_app, dfu_start, double_reset, _ota_dfu);
  if (dfu_start || !valid_app) {
    if (eth_dfu) {
      _ota_dfu = false;
      led_state(STATE_USB_UNMOUNTED);
      uint64_t t0 = now_ns();
      bool const eth_ok = eth_dfu_init();
      LOG("eth_dfu_init() -> %d in %.1f ms", eth_ok, (now_ns() - t0) / 1e6);
      if (eth_ok) {
        bootloader_dfu_start(false, O.startup_ms, false);
        LOG("bootloader_dfu_start() returned");
        eth_dfu_teardown(); LOG("eth_dfu_teardown() done");
        if (!bootloader_app_is_valid() && !bootloader_dfu_sd_in_progress()) { LOG("no valid app after DFU ended: main.c resets keeping params"); NVIC_SystemReset(); }
        g_end_reason = activated ? "complete" : startup_fired ? "timeout" : "dfu_reset"; g_end_code = activated ? 0 : startup_fired ? 10 : 11;
      }
      eth_dfu_params_clear();
      if (eth_ok || valid_app) { if (!eth_ok) { g_end_reason = "init_failed"; g_end_code = 12; } return; }
      LOG("no Ethernet and no app: main.c falls back to BLE OTA");
      finish("init_failed", 12);
    }
    if (_ota_dfu) finish("ble_ota", 13);
    finish("usb_dfu", 14);
  }
}

int main(int argc, char **argv) {
  g_argv = argv; t_boot = now_ns(); setvbuf(stderr, NULL, _IOLBF, 0);
  for (int i = 1; i < argc; i++) {
    const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : "";
#define OPT(n) (!strcmp(a, n) && ++i)
    if (OPT("--port")) O.port = atoi(v); else if (OPT("--flash")) O.flash = v; else if (OPT("--state")) O.state = v;
    else if (OPT("--startup-ms")) O.startup_ms = atol(v);
    else if (OPT("--erase-ms")) g_erase_ms = atol(v); else if (OPT("--write-ms-page")) g_write_ms_page = atol(v);
    else if (OPT("--hang-s")) O.hang_s = atol(v); else if (OPT("--max-run-s")) O.max_run_s = atol(v);
    else if (OPT("--boot")) O.boot = atoi(v); else if (OPT("--cold-boot")) O.cold_boot = atoi(v); else if (OPT("--gpregret")) O.gpregret = strtol(v, 0, 0);
    else if (OPT("--powerloss-at")) { char *s = strdup(v), *c = strchr(s, ':'); if (c) *c++ = 0; g_pl.kind = s; g_pl.n = c ? atol(c) : 0; }
    else if (OPT("--powerloss-boot")) O.pl_boot = atoi(v);
    else if (OPT("--blackhole-after-data-pkts")) { O.stop_after_data_pkts = atoi(v); g_blackhole_armed = 1; }
    else if (OPT("--wedge-at-data-pkt")) O.wedge_at_pkt = atoi(v);
    else if (!strcmp(a, "--reboot")) O.reboot = 1;
    else if (!strcmp(a, "--no-app")) O.no_app = 1;
    else if (!strcmp(a, "--no-params")) O.no_params = 1;
    else if (!strcmp(a, "--double-reset")) O.double_reset = 1;
    else if (!strcmp(a, "--reset-pin")) O.reset_pin = 1;
    else if (OPT("--absent")) g_chip_cfg.absent = strtol(v, 0, 0);
    else if (OPT("--latch")) g_chip_cfg.latch = atoi(v);
    else if (OPT("--latch-miso")) g_chip_cfg.latch_miso = strtol(v, 0, 0);
    else if (OPT("--latch-off-ms")) g_chip_cfg.latch_off_ms = atol(v);
    else if (OPT("--wedge-after")) g_chip_cfg.wedge_after = atol(v);
    else if (OPT("--wedge-mode")) g_chip_cfg.wedge_mode = atoi(v);
    else if (OPT("--rcvbuf")) g_chip_cfg.rcvbuf = atoi(v);
    else if (OPT("--ready-ms")) g_chip_cfg.ready_ms = atol(v);
    else if (OPT("--discon-lag")) g_chip_cfg.discon_lag = atol(v);
    else if (OPT("--frame-ns")) g_chip_cfg.frame_ns = atol(v);
    else if (OPT("--cr-busy-reads")) g_chip_cfg.cr_busy_reads = atoi(v);
    else if (!strcmp(a, "--chip-verbose")) g_chip_cfg.verbose = 1;
    else { fprintf(stderr, "unknown option %s\n", a); return 2; }
  }
  main_thr = pthread_self();
  signal(SIGUSR1, usr1); signal(SIGUSR2, usr2); signal(SIGTERM, term); signal(SIGINT, term); signal(SIGPIPE, SIG_IGN);
  if (O.boot != O.pl_boot) g_pl.kind = NULL;
  flash_open(O.flash, !O.no_app);
  ram_setup();
  if (board_init2) board_init2();                       /* board_init() calls it on the device */
  static uint32_t sched_buf[CEIL_DIV(APP_SCHED_BUF_SIZE(16, 32), 4)];
  app_sched_init(16, 32, sched_buf);
  pthread_t th; pthread_create(&th, NULL, watchdog, NULL);
  LOG("BOOT #%d%s  port=%d startup_timeout=%ldms erase=%ldms/page write=%ldms/page ready=%ldms powerloss=%s:%ld", O.boot, O.boot == O.cold_boot ? " (power-on, RAM lost)" : O.boot ? " (reset, RAM kept)" : "",
      O.port, O.startup_ms, g_erase_ms, g_write_ms_page, g_chip_cfg.ready_ms, g_pl.kind ? g_pl.kind : "-", g_pl.n);

  /* main() */
  bootloader_init();
  if (bootloader_dfu_sd_in_progress()) { LOG("bootloader settings say a SoftDevice/bootloader update is in progress: the real bootloader would swap it in here"); finish("sd_update_in_progress", 15); }
  check_dfu_mode();
  if (bootloader_app_is_valid() && !bootloader_dfu_sd_in_progress()) { LOG("app is valid: the bootloader jumps to it (reason %s)", g_end_reason); finish(g_end_reason, g_end_code); }
  LOG("no valid application: main.c sets GPREGRET 0xA8 and resets (BLE OTA DFU)");
  NRF_POWER->GPREGRET = 0xA8; NVIC_SystemReset();
  return 0;
}
