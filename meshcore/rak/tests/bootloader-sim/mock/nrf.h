/* Host mock of nrf.h: permissive, just enough register structs. */
#ifndef MOCK_NRF_H
#define MOCK_NRF_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#include <stdio.h>
#ifndef NRF52840_XXAA
#define NRF52840_XXAA 1
#endif
#define NRF_UICR_BASE 0x10001000UL
#define __STATIC_INLINE static inline
#define __WEAK __attribute__((weak))
#define NRFX_CEIL_DIV(A, B) (((A) + (B) - 1) / (B))

/* generic SPI0 (legacy) register block; lives in the sim so the chip model can peek at ENABLE */
typedef struct {
  volatile uint32_t EVENTS_READY, TXD, RXD, ENABLE, FREQUENCY, CONFIG;
  struct { volatile uint32_t SCK, MOSI, MISO, CSN; } PSEL;
} NRF_SPI_Type;
extern NRF_SPI_Type g_nrf_spi0;
#define NRF_SPI0 (&g_nrf_spi0)
#define SPI_FREQUENCY_FREQUENCY_M8 0x80000000UL
#define SPI_FREQUENCY_FREQUENCY_M4 0x40000000UL
#define SPI_FREQUENCY_FREQUENCY_M2 0x20000000UL
#define SPI_FREQUENCY_FREQUENCY_M1 0x10000000UL
#define SPI_ENABLE_ENABLE_Enabled 1
#define SPI_ENABLE_ENABLE_Disabled 0

typedef struct { volatile uint32_t GPREGRET, RESETREAS, SYSTEMOFF; } NRF_POWER_Type;
extern NRF_POWER_Type g_nrf_power;
#define NRF_POWER (&g_nrf_power)
#define POWER_RESETREAS_RESETPIN_Msk 1

/* factory/user information registers (only pstorage_platform.h inline helpers refer to them) */
typedef struct { uint32_t CODEPAGESIZE, CODESIZE; } NRF_FICR_Type;
typedef struct { uint32_t NRFFW[15]; } NRF_UICR_Type;
extern NRF_FICR_Type g_nrf_ficr; extern NRF_UICR_Type g_nrf_uicr;
#define NRF_FICR (&g_nrf_ficr)
#define NRF_UICR (&g_nrf_uicr)

/* interrupt controller: only bootloader_app_start() touches it, and the sim never gets there */
typedef struct { volatile uint32_t ICER[2], ICPR[2]; } NVIC_Type;
extern NVIC_Type g_nvic;
#define NVIC (&g_nvic)

void mock_system_reset(void) __attribute__((noreturn));
#define NVIC_SystemReset() mock_system_reset()
static inline void __disable_irq(void) {}
static inline void __enable_irq(void) {}
static inline void __NOP(void) {}
static inline uint32_t __REV(uint32_t v) { return __builtin_bswap32(v); }
static inline uint32_t __REV16(uint32_t v) { return ((v & 0xFF00FF00u) >> 8) | ((v & 0x00FF00FFu) << 8); }
static inline uint32_t __get_PRIMASK(void) { return 0; }
static inline void __set_PRIMASK(uint32_t v) { (void)v; }
static inline void __WFE(void) {}
static inline void __SEV(void) {}
static inline void __DSB(void) {}
static inline void __ISB(void) {}
#endif
