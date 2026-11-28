#ifndef W5100S_H
#define W5100S_H
#include <stdint.h>
typedef struct {
  int absent;            /* -1 = present, else MISO value (0x00/0xFF) when chip does not answer */
  long wedge_after;      /* 0 = never; after N SPI frames the chip wedges */
  int wedge_mode;        /* 0 miso 0xFF, 1 miso 0x00, 2 Sn_CR never clears */
  long frame_ns;         /* busy-wait per frame to emulate SPI speed */
  int cr_busy_reads;     /* reads of Sn_CR/MR(reset) that still show busy after a command */
  const char *bind_ip;
  int rcvbuf;            /* SO_RCVBUF/SNDBUF of the socket, bytes (chip advertises <= 2 KB); 0 = kernel default */
  long ready_ms;         /* chip unresponsive this long after power-on / reset release (PLL lock) */
  int verbose;
  int latch;             /* chip is latched up (does not answer soft or hardware resets) until the slot has been power cycled this many times; 0 = never */
  int latch_miso;        /* what MISO shows while latched: 0x00 or 0xFF */
  long latch_off_ms;     /* a power cycle only counts if the slot stayed off at least this long with CS and RESET held low */
  long discon_lag;       /* after DISCON keep reporting Sn_SR=ESTABLISHED for this many Sn_SR reads (data stays readable); 0 = immediate */
} chip_cfg_t;
typedef struct {
  long frames, reads, writes, violations;
  long cmds[0x80];
  long rx_bytes, tx_bytes, accepts, closes, listens, max_ring_used, timeouts;
  long resets_soft, resets_hw, lagged_discons;
  long power_ons, power_cycles, power_cycles_ineffective, spi_early;   /* power_cycles: slot switched off and on again after the first power-on */
  double min_off_ms;
} chip_stats_t;
extern chip_cfg_t g_chip_cfg;
extern chip_stats_t g_chip_stats;
extern volatile int g_blackhole;       /* peer vanished: no data in, nothing acked */
uint8_t mock_spi_xfer(uint8_t b);
void chip_close_all(void);
uint64_t now_ns(void);
int  chip_pin_level(int pin);
void chip_print_pins(void);
#endif
