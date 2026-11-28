/* Host app_timer: 32768 Hz, 24-bit counter on the host monotonic clock. Handlers run from the
   main loop (via mock_timers_poll() -> app_sched_event_put, like APP_TIMER_CONFIG_USE_SCHEDULER=1). */
#ifndef MOCK_APP_TIMER_H
#define MOCK_APP_TIMER_H
#include <stdint.h>
#include <stdbool.h>
#include "nrf_error.h"
#include "nordic_common.h"
#include "sdk_errors.h"
#include "app_util.h"
#define APP_TIMER_CLOCK_FREQ 32768
#define APP_TIMER_MIN_TIMEOUT_TICKS 5
#define APP_TIMER_CONFIG_RTC_FREQUENCY 0
#define APP_TIMER_TICKS(MS) ((uint32_t)ROUNDED_DIV((MS) * (uint64_t)APP_TIMER_CLOCK_FREQ, 1000))
typedef void (*app_timer_timeout_handler_t)(void *p_context);
typedef enum { APP_TIMER_MODE_SINGLE_SHOT, APP_TIMER_MODE_REPEATED } app_timer_mode_t;
typedef struct app_timer_t {
  app_timer_timeout_handler_t handler; app_timer_mode_t mode;
  bool created, running; uint64_t expiry_ns, period_ns; void *ctx; struct app_timer_t *next;
} app_timer_t;
typedef app_timer_t *app_timer_id_t;
#define APP_TIMER_DEF(id) static app_timer_t id##_data; static const app_timer_id_t id = &id##_data
uint32_t app_timer_init(void);
uint32_t app_timer_create(app_timer_id_t const *p_id, app_timer_mode_t mode, app_timer_timeout_handler_t h);
uint32_t app_timer_start(app_timer_id_t id, uint32_t ticks, void *ctx);
uint32_t app_timer_stop(app_timer_id_t id);
uint32_t app_timer_stop_all(void);
uint32_t app_timer_cnt_get(void);
uint32_t app_timer_cnt_diff_compute(uint32_t to, uint32_t from);
void mock_timers_poll(void);   /* sim main loop */
#endif
