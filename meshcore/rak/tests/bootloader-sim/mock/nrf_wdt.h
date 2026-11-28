#ifndef MOCK_NRF_WDT_H
#define MOCK_NRF_WDT_H
#include "nrf.h"
typedef struct { int dummy; } NRF_WDT_Type;
extern NRF_WDT_Type g_nrf_wdt;
#define NRF_WDT (&g_nrf_wdt)
typedef int nrf_wdt_rr_register_t;
/* The WDT is never started. bootloader.c wait_for_events() asks this once per loop iteration, which is the
   hook the sim uses to run its timers and power-loss triggers inside the real loop. */
extern void mock_loop_tick(void);
static inline bool nrf_wdt_started(NRF_WDT_Type *w) { (void)w; mock_loop_tick(); return false; }
static inline void nrf_wdt_reload_request_set(NRF_WDT_Type *w, int i) { (void)w; (void)i; }
#endif
