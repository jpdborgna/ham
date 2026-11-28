// Host stub for the nRF52 pieces EthernetDfu.h uses. The test program provides the
// definitions (and maps fake flash/RAM at the real addresses).
#pragma once
#include <stdint.h>
struct FakeUicr { uint32_t NRFFW[15]; };
struct FakePower { uint32_t GPREGRET; };
extern FakeUicr* NRF_UICR;
extern FakePower* NRF_POWER;
extern int g_irq_off;          // set by __disable_irq()
extern uint8_t g_sd_enabled;   // what sd_softdevice_is_enabled() reports
extern uint32_t g_sd_gpregret; // GPREGRET as written through the SoftDevice
static inline void __disable_irq() { g_irq_off = 1; }
[[noreturn]] void NVIC_SystemReset();
static inline uint32_t sd_softdevice_is_enabled(uint8_t* e) { *e = g_sd_enabled; return 0; }
static inline uint32_t sd_power_gpregret_clr(uint32_t, uint32_t m) { g_sd_gpregret &= ~m; return 0; }
static inline uint32_t sd_power_gpregret_set(uint32_t, uint32_t m) { g_sd_gpregret |= m; return 0; }
