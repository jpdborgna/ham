// Host stub for <Arduino.h>: just enough for EthernetCLI.h / EthernetWebSocket.h
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdarg.h>
#include <unistd.h>
#include <time.h>

#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define INPUT 0
#define WB_IO2 34
#define NRF_SPIM1 1
#define pdMS_TO_TICKS(x) (x)

// millis() can run faster than real time (env WS_TEST_MILLIS_SCALE) so the 5 s
// handshake timeout is testable in a couple of real seconds.
static inline uint32_t millis() {
  static double scale = -1; static timespec t0;
  if (scale < 0) {
    const char* e = getenv("WS_TEST_MILLIS_SCALE");
    scale = e ? atof(e) : 1.0; if (scale <= 0) scale = 1.0;
    clock_gettime(CLOCK_MONOTONIC, &t0);
  }
  timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
  double ms = (t.tv_sec - t0.tv_sec) * 1000.0 + (t.tv_nsec - t0.tv_nsec) / 1e6;
  return (uint32_t)(ms * scale) + 1000;
}
static inline void delay(uint32_t ms) { usleep(ms * 1000); }
static inline void pinMode(int, int) {}
static inline void digitalWrite(int, int) {}

struct SerialStub {
  void printf(const char* f, ...) __attribute__((format(printf, 2, 3))) {
    fputs("SER: ", stderr); va_list a; va_start(a, f); vfprintf(stderr, f, a); va_end(a);
  }
  void print(const char* s) { fprintf(stderr, "SER: %s", s); }
  void println(const char* s) { fprintf(stderr, "SER: %s\n", s); }
  void println() { fputs("SER: \n", stderr); }
  void flush() { fflush(stderr); }
};
static SerialStub Serial;

// FreeRTOS: the init task just runs synchronously
typedef void (*TaskFunction_t)(void*);
static inline int xTaskCreate(TaskFunction_t fn, const char*, uint32_t, void* arg, int, void*) { fn(arg); return 1; }
static inline void vTaskDelete(void*) {}
static inline void vTaskDelay(uint32_t ms) { delay(ms); }
