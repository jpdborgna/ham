#ifndef MOCK_APP_UTIL_PLATFORM_H
#define MOCK_APP_UTIL_PLATFORM_H
#include "nrf.h"
#include "app_util.h"
#define CRITICAL_REGION_ENTER() {
#define CRITICAL_REGION_EXIT() }
#define APP_IRQ_PRIORITY_LOWEST 7
#define APP_IRQ_PRIORITY_HIGH 1
#define APP_IRQ_PRIORITY_THREAD 15
#define NRF_BREAKPOINT __builtin_trap()
#endif
