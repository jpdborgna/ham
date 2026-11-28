#ifndef MOCK_NRFX_H
#define MOCK_NRFX_H
#include "nrf.h"
#include "nrfx_nvmc.h"
#include <unistd.h>
#include <stdint.h>
void mock_delay_us(uint32_t us);
#define NRFX_DELAY_US(us) mock_delay_us((uint32_t)(us))
#define NRFX_DELAY_MS(ms) mock_delay_us(1000u * (uint32_t)(ms))
#define nrf_delay_us(us) mock_delay_us((uint32_t)(us))
#define nrf_delay_ms(ms) mock_delay_us(1000u * (uint32_t)(ms))
#define NRFX_SUCCESS 0
#define NRFX_ASSERT(x) ((void)(x))
#define NRFX_CRITICAL_SECTION_ENTER() do {} while (0)
#define NRFX_CRITICAL_SECTION_EXIT()  do {} while (0)
#endif
