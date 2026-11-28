/* WIZnet W5100S model (SPI frame level) with socket 0 backed by a real localhost TCP socket. */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>
#include <fcntl.h>
#include <time.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include "nrf.h"
#include "nrf_gpio.h"
#include "boards.h"
#include "w5100s.h"

chip_cfg_t g_chip_cfg = { .absent = -1, .cr_busy_reads = 1, .bind_ip = "127.0.0.1", .ready_ms = 61, .rcvbuf = 2048, .latch_miso = 0xFF, .latch_off_ms = 50 };
chip_stats_t g_chip_stats;
volatile int g_blackhole;
NRF_SPI_Type g_nrf_spi0;
NRF_POWER_Type g_nrf_power;

uint64_t now_ns(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + t.tv_nsec; }
void mock_delay_us(uint32_t us) { if (us) usleep(us); }

#define VIOL(...) do { g_chip_stats.violations++; fprintf(stderr, "[chip] VIOLATION: " __VA_ARGS__); fputc('\n', stderr); } while (0)
#define LOGC(...) do { if (g_chip_cfg.verbose) { fprintf(stderr, "[chip] " __VA_ARGS__); fputc('\n', stderr); } } while (0)

/* ---------------- GPIO ---------------- */
static struct { int dir, disc, pull, level, writes; } pin[64];
void mock_gpio_cfg(uint32_t p, int dir, int disc, int pull) { if (p < 64) { pin[p].dir = dir; pin[p].disc = disc; pin[p].pull = pull; } }
int mock_gpio_read(uint32_t p) { return p < 64 ? pin[p].level : 0; }
int chip_pin_level(int p) { return pin[p].level; }
void chip_print_pins(void) {
  static const struct { const char *n; int p; } L[] = { {"POWER_EN", ETH_PIN_POWER_EN}, {"RESET", ETH_PIN_RESET}, {"CS", ETH_PIN_CS}, {"SCK", ETH_PIN_SCK}, {"MOSI", ETH_PIN_MOSI}, {"MISO", ETH_PIN_MISO} };
  fprintf(stderr, "[sim] pins at exit:");
  for (unsigned i = 0; i < 6; i++) fprintf(stderr, " %s(dir=%s,lvl=%d,%s)", L[i].n, pin[L[i].p].dir ? "out" : "in", pin[L[i].p].level, pin[L[i].p].disc ? "disc" : "conn");
  fputc('\n', stderr);
}

/* ---------------- chip state ---------------- */
enum { SR_CLOSED = 0, SR_INIT = 0x13, SR_LISTEN = 0x14, SR_EST = 0x17, SR_CLOSE_WAIT = 0x1C };
#define S0 0x0400
#define RING 2048
static uint8_t mem[0x8000];                  /* generic register/TX/RX storage */
static uint8_t sr, ir, mr_reset_busy, cr_cmd, cr_busy;
static uint16_t tx_rd, tx_wr_target, rx_wr, rx_rd_applied;
static int send_pending;
static int discon_pending; static long discon_left;   /* --discon-lag state */
static int lfd = -1, cfd = -1, eof_seen;
static uint64_t last_activity_ns, unacked_since_ns, kp_probe_ns;
static int frame_idx, cs_level = 1;
static uint8_t f_op; static uint16_t f_addr;
static int wedged;
static int pwr, rst_n = 1;
static uint64_t ready_ns;   /* chip answers SPI only after power-up / reset PLL lock */
static uint64_t pwr_on_ns, pwr_off_ns, rst_rel_ns; static int held_low; static long pwr_gen, rst_gen; static long eff_cycles;
__attribute__((constructor)) static void pins_init(void) { pin[ETH_PIN_RESET].level = 1; pin[ETH_PIN_CS].level = 1; }

static void close_fd(int *fd) { if (*fd >= 0) { close(*fd); *fd = -1; g_chip_stats.closes++; } }
static void sock_reset(void) { close_fd(&lfd); close_fd(&cfd); sr = ir = 0; cr_cmd = cr_busy = 0; tx_rd = tx_wr_target = rx_wr = rx_rd_applied = 0; send_pending = eof_seen = 0; discon_pending = 0; }
static void chip_reset(void) {
  memset(mem, 0, sizeof mem); sock_reset();
  mem[0x0017] = 0x07; mem[0x0018] = 0xD0; mem[0x0019] = 8;           /* RTR=0x07D0 (200 ms), RCR=8 */
  mem[S0 + 0x1E] = mem[S0 + 0x1F] = 2; mem[S0 + 0x16] = 0x80;       /* RX/TX buf 2 KB, TTL */
  mr_reset_busy = 0; wedged = 0;
}
static int latched(void) { return g_chip_cfg.latch > eff_cycles; }
static int chip_alive(void) { return g_chip_cfg.absent < 0 && pwr && rst_n && now_ns() >= ready_ns && !latched(); }

void mock_gpio_write(uint32_t p, int lvl) {
  if (p >= 64) return;
  int old = pin[p].level; pin[p].level = lvl; pin[p].writes++;
  if (p == ETH_PIN_POWER_EN && lvl && !old) {
    uint64_t n = now_ns(); g_chip_stats.power_ons++;
    if (g_chip_stats.power_ons > 1) {   /* switched off and on again: a power cycle */
      double off_ms = (n - pwr_off_ns) / 1e6; int eff = held_low && off_ms >= g_chip_cfg.latch_off_ms;
      g_chip_stats.power_cycles++; if (!g_chip_stats.min_off_ms || off_ms < g_chip_stats.min_off_ms) g_chip_stats.min_off_ms = off_ms;
      if (eff) eff_cycles++; else g_chip_stats.power_cycles_ineffective++;
      LOGC("power cycle #%ld: off %.0f ms, CS+RESET %s -> %s", g_chip_stats.power_cycles, off_ms, held_low ? "held low" : "NOT held low", eff ? "effective" : "no effect on a latched chip");
    }
    pwr = 1; chip_reset(); pwr_on_ns = n; ready_ns = n + g_chip_cfg.ready_ms * 1000000ull;
  }
  if (p == ETH_PIN_POWER_EN && !lvl && old) { pwr = 0; pwr_gen++; sock_reset(); pwr_off_ns = now_ns(); held_low = pin[ETH_PIN_CS].level == 0 && pin[ETH_PIN_RESET].level == 0; }
  if (!pwr && lvl && (p == ETH_PIN_CS || p == ETH_PIN_RESET)) held_low = 0;   /* a high input on an unpowered chip back-feeds it through the protection diode */
  if (p == ETH_PIN_RESET) { if (!lvl && old) { rst_n = 0; sock_reset(); rst_gen = pwr_gen; }
    if (lvl && !old) { rst_n = 1; chip_reset(); rst_rel_ns = now_ns(); ready_ns = rst_rel_ns + g_chip_cfg.ready_ms * 1000000ull; if (pwr && rst_gen == pwr_gen) g_chip_stats.resets_hw++; } }   /* a release after the slot was switched off and on with RESET held low is part of the power-up, not a hardware reset */
  if (p == ETH_PIN_CS) {
    if (lvl == cs_level) return;
    cs_level = lvl;
    if (!lvl) frame_idx = 0;
    else if (frame_idx != 0 && frame_idx != 4) VIOL("CS released after %d bytes (frame must be 4 bytes)", frame_idx);
  }
}

/* ---------------- socket 0 behaviour ---------------- */
static void peer_gone(int flags) { discon_pending = 0; close_fd(&cfd); sr = SR_CLOSED; ir |= flags; send_pending = 0; if (flags & 8) g_chip_stats.timeouts++; }
static void do_listen(void) {
  uint16_t port = (mem[S0 + 4] << 8) | mem[S0 + 5];
  int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0), one = 1;
  setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
  if (g_chip_cfg.rcvbuf) { setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &g_chip_cfg.rcvbuf, sizeof(int)); setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &g_chip_cfg.rcvbuf, sizeof(int)); }
  struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(port) };
  inet_pton(AF_INET, g_chip_cfg.bind_ip, &a.sin_addr);
  if (bind(fd, (void *)&a, sizeof a) || listen(fd, 1)) { VIOL("bind/listen port %u failed: %s", port, strerror(errno)); close(fd); return; }
  lfd = fd; sr = SR_LISTEN; g_chip_stats.listens++;
}
static void discon_complete(void) { discon_pending = 0; if (cfd >= 0) shutdown(cfd, SHUT_RDWR); close_fd(&cfd); sr = SR_CLOSED; ir |= 0x02; }
static void exec_cmd(uint8_t c) {
  g_chip_stats.cmds[c & 0x7F]++;
  LOGC("Sn_CR <- 0x%02X (SR=0x%02X)", c, sr);
  switch (c) {
  case 0x01: /* OPEN */
    if (sr == SR_CLOSED && (mem[S0] & 0x0F) == 1) { tx_rd = tx_wr_target = rx_wr = rx_rd_applied = 0; mem[S0+0x22]=mem[S0+0x23]=mem[S0+0x24]=mem[S0+0x25]=mem[S0+0x28]=mem[S0+0x29]=mem[S0+0x2A]=mem[S0+0x2B]=0; sr = SR_INIT; eof_seen = 0; }
    break;
  case 0x02: if (sr == SR_INIT) do_listen(); break;                       /* LISTEN */
  case 0x08: /* DISCON */
    if (sr == SR_EST || sr == SR_CLOSE_WAIT) {
      if (g_chip_cfg.discon_lag > 0) { if (!discon_pending) { discon_pending = 1; discon_left = g_chip_cfg.discon_lag; g_chip_stats.lagged_discons++; } }   /* further DISCONs while pending: accepted, no effect */
      else discon_complete();
    }
    break;
  case 0x10: discon_pending = 0; close_fd(&lfd); close_fd(&cfd); sr = SR_CLOSED; send_pending = 0; break; /* CLOSE */
  case 0x20: case 0x21: /* SEND, SEND_MAC */
    if (sr == SR_EST || sr == SR_CLOSE_WAIT) {
      uint16_t wr = (mem[S0+0x24] << 8) | mem[S0+0x25];
      if ((uint16_t)(wr - tx_rd) > RING) VIOL("SEND with %u bytes pending > 2048 (TX overflow)", (uint16_t)(wr - tx_rd));
      tx_wr_target = wr; send_pending = 1;
    } else VIOL("SEND while SR=0x%02X", sr);
    break;
  case 0x22: break;                                                       /* SEND_KEEP */
  case 0x40: { /* RECV */
    uint16_t rd = (mem[S0+0x28] << 8) | mem[S0+0x29];
    if ((uint16_t)(rd - rx_rd_applied) > (uint16_t)(rx_wr - rx_rd_applied)) VIOL("RECV: RX_RD 0x%04X beyond RX_WR 0x%04X", rd, rx_wr);
    else rx_rd_applied = rd;
    break; }
  default: VIOL("unknown Sn_CR command 0x%02X", c);
  }
}
static void pump(void) {
  if (!chip_alive()) return;
  uint64_t t = now_ns();
  if (sr == SR_LISTEN && lfd >= 0) {
    int c = accept4(lfd, NULL, NULL, SOCK_NONBLOCK);
    if (c >= 0) { int one = 1; setsockopt(c, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
      cfd = c; close_fd(&lfd); sr = SR_EST; ir |= 0x01; g_chip_stats.accepts++; eof_seen = 0; last_activity_ns = t; unacked_since_ns = 0; kp_probe_ns = 0;
      LOGC("accepted connection"); }
  }
  if (cfd < 0 || (sr != SR_EST && sr != SR_CLOSE_WAIT)) return;
  if (g_blackhole) {  /* peer vanished: no traffic either way; chip-side timeouts still apply */
    uint64_t rto = (uint64_t)((mem[0x17] << 8) | mem[0x18]) * 100000ull * (mem[0x19] + 1);
    if (send_pending && !unacked_since_ns) unacked_since_ns = t;
    if (unacked_since_ns && t - unacked_since_ns > rto) { LOGC("unacked data timeout"); peer_gone(0x08 | 0x02); }
    uint8_t kp = mem[S0 + 0x2F];
    if (sr == SR_EST && kp && t - last_activity_ns > kp * 5000000000ull + rto) { LOGC("keep-alive timeout"); peer_gone(0x08 | 0x02); }
    return;
  }
  /* RX: pull from kernel only while the 2 KB ring has room (real TCP backpressure) */
  uint16_t used = rx_wr - rx_rd_applied;
  if (used > g_chip_stats.max_ring_used) g_chip_stats.max_ring_used = used;
  if (!eof_seen && used < RING) {
    uint8_t buf[RING]; ssize_t n = recv(cfd, buf, RING - used, 0);
    if (n > 0) { for (ssize_t i = 0; i < n; i++) mem[0x6000 + ((rx_wr + i) & (RING - 1))] = buf[i];
      rx_wr += n; g_chip_stats.rx_bytes += n; ir |= 0x04; last_activity_ns = t; }
    else if (n == 0) { eof_seen = 1; if (sr == SR_EST) { sr = SR_CLOSE_WAIT; ir |= 0x02; } }
    else if (errno != EAGAIN && errno != EINTR) { peer_gone(errno == ECONNRESET ? 0x02 : 0x0A); return; }
  }
  /* TX */
  while (send_pending && tx_rd != tx_wr_target) {
    uint8_t buf[RING]; uint16_t n = tx_wr_target - tx_rd;
    for (uint16_t i = 0; i < n; i++) buf[i] = mem[0x4000 + ((tx_rd + i) & (RING - 1))];
    ssize_t s = send(cfd, buf, n, MSG_NOSIGNAL);
    if (s > 0) { tx_rd += s; g_chip_stats.tx_bytes += s; last_activity_ns = t; }
    else { if (s < 0 && errno != EAGAIN && errno != EINTR) peer_gone(errno == ECONNRESET ? 0x02 : 0x0A); break; }
  }
  if (send_pending && tx_rd == tx_wr_target) { send_pending = 0; ir |= 0x10; }
  /* keep-alive probe from a live peer is answered by the kernel: counts as activity */
  uint8_t kp = mem[S0 + 0x2F];
  if (kp && sr == SR_EST && t - last_activity_ns > kp * 5000000000ull) { last_activity_ns = t; kp_probe_ns = t; LOGC("keep-alive probe answered"); }
}

/* ---------------- register access ---------------- */
static uint8_t reg_read(uint16_t a) {
  g_chip_stats.reads++;
  if (a == 0x0000) { if (mr_reset_busy) { mr_reset_busy--; return mem[0] | 0x80; } return mem[0] & 0x7F; }
  if (a == 0x0080) return 0x51;
  if (a >= S0 && a < S0 + 0x40) {
    uint16_t o = a - S0, v;
    switch (o) {
    case 1: if (wedged && g_chip_cfg.wedge_mode == 2) return cr_cmd; if (cr_busy) { cr_busy--; return cr_cmd; } return 0;
    case 2: return ir;
    case 3: if (discon_pending) { if (discon_left > 0) { discon_left--; return SR_EST; } discon_complete(); } return sr;
    case 0x20: case 0x21: v = RING - (uint16_t)(((mem[S0+0x24] << 8) | mem[S0+0x25]) - tx_rd); if (v > RING) v = 0; return o == 0x20 ? v >> 8 : v & 0xFF;
    case 0x22: return tx_rd >> 8; case 0x23: return tx_rd & 0xFF;
    case 0x26: case 0x27: v = rx_wr - rx_rd_applied; return o == 0x26 ? v >> 8 : v & 0xFF;
    case 0x2A: return rx_wr >> 8; case 0x2B: return rx_wr & 0xFF;
    }
  }
  return mem[a & 0x7FFF];
}
static void reg_write(uint16_t a, uint8_t d) {
  g_chip_stats.writes++;
  if (a == 0x0000) { if (d & 0x80) { chip_reset(); mr_reset_busy = g_chip_cfg.cr_busy_reads; g_chip_stats.resets_soft++; } else mem[0] = d; return; }
  if (a == 0x0080) return;
  if (a >= S0 && a < S0 + 0x40) {
    switch (a - S0) {
    case 1: if (!(wedged && g_chip_cfg.wedge_mode == 2)) { cr_cmd = d; cr_busy = g_chip_cfg.cr_busy_reads; exec_cmd(d); } return;
    case 2: ir &= ~d; return;
    case 3: case 0x20: case 0x21: case 0x22: case 0x23: case 0x26: case 0x27: case 0x2A: case 0x2B: return; /* read-only */
    }
  }
  if (a >= 0x4000 && a < 0x4000 + RING) { mem[a] = d; return; }
  if (a >= 0x6000 && a < 0x6000 + RING) { VIOL("write to RX memory 0x%04X", a); return; }
  mem[a & 0x7FFF] = d;
}

uint8_t mock_spi_xfer(uint8_t b) {
  if (cs_level) { VIOL("SPI byte with CS high"); return 0xFF; }
  if (g_nrf_spi0.ENABLE != SPI_ENABLE_ENABLE_Enabled) { VIOL("SPI byte while SPI0 disabled"); return 0xFF; }
  if (frame_idx == 0) {
    if (g_chip_stats.frames++ == 0 || 1) {}
    if (g_chip_cfg.wedge_after && g_chip_stats.frames > g_chip_cfg.wedge_after && !wedged) { wedged = 1; fprintf(stderr, "[chip] WEDGED after %ld frames (mode %d)\n", g_chip_stats.frames - 1, g_chip_cfg.wedge_mode); }
    if (g_chip_cfg.frame_ns) { uint64_t e = now_ns() + g_chip_cfg.frame_ns; while (now_ns() < e) {} }
    if (pwr && rst_n) { uint64_t n = now_ns(), ref = pwr_on_ns > rst_rel_ns ? pwr_on_ns : rst_rel_ns; if (n < ref + 61000000ull) { g_chip_stats.spi_early++; VIOL("SPI access %.1f ms after power-on/reset release (the W5100S needs 61 ms)", (n - ref) / 1e6); } }
    pump();
  }
  int i = frame_idx++;
  uint8_t r = 0x00;
  int dead = !chip_alive() || (wedged && g_chip_cfg.wedge_mode < 2);
  uint8_t dead_val = !chip_alive() ? (g_chip_cfg.absent >= 0 ? g_chip_cfg.absent : latched() ? g_chip_cfg.latch_miso : 0xFF) : (g_chip_cfg.wedge_mode == 1 ? 0x00 : 0xFF);
  switch (i) {
  case 0: f_op = b; if (b != 0xF0 && b != 0x0F) VIOL("bad opcode 0x%02X", b); break;
  case 1: f_addr = b << 8; break;
  case 2: f_addr |= b; break;
  case 3:
    if (dead) return dead_val;
    if (f_op == 0x0F) r = reg_read(f_addr); else if (f_op == 0xF0) reg_write(f_addr, b);
    if (f_addr == S0 + 1 && f_op == 0xF0) pump();
    break;
  default: VIOL("more than 4 bytes in one frame"); r = 0xFF;
  }
  return (dead && i < 3) ? dead_val : r;
}

void chip_close_all(void) { close_fd(&lfd); close_fd(&cfd); }
