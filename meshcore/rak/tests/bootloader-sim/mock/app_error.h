#ifndef MOCK_APP_ERROR_H
#define MOCK_APP_ERROR_H
#include <stdint.h>
#include <stdbool.h>
#include "nrf_error.h"
#include "sdk_errors.h"
/* On the device app_error_fault_handler() ends in NVIC_SystemReset(); do the same here. */
void mock_app_error(uint32_t code, const char *file, int line) __attribute__((noreturn));
#define APP_ERROR_HANDLER(ERR) mock_app_error((uint32_t)(ERR), __FILE__, __LINE__)
#define APP_ERROR_CHECK(ERR) do { uint32_t _e = (uint32_t)(ERR); if (_e != 0) mock_app_error(_e, __FILE__, __LINE__); } while (0)
#define APP_ERROR_CHECK_BOOL(B) do { if (!(B)) mock_app_error(0xB001, __FILE__, __LINE__); } while (0)
void app_error_fault_handler(uint32_t id, uint32_t pc, uint32_t info);
#endif
