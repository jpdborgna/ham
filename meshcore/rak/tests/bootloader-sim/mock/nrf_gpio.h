#ifndef MOCK_NRF_GPIO_H
#define MOCK_NRF_GPIO_H
#include "nrf.h"
typedef enum { NRF_GPIO_PIN_NOPULL, NRF_GPIO_PIN_PULLDOWN = 1, NRF_GPIO_PIN_PULLUP = 3 } nrf_gpio_pin_pull_t;
typedef enum { NRF_GPIO_PIN_DIR_INPUT, NRF_GPIO_PIN_DIR_OUTPUT } nrf_gpio_pin_dir_t;
typedef enum { NRF_GPIO_PIN_INPUT_CONNECT, NRF_GPIO_PIN_INPUT_DISCONNECT } nrf_gpio_pin_input_t;
typedef enum { NRF_GPIO_PIN_S0S1, NRF_GPIO_PIN_H0H1, NRF_GPIO_PIN_S0H1, NRF_GPIO_PIN_H0S1, NRF_GPIO_PIN_D0S1, NRF_GPIO_PIN_D0H1, NRF_GPIO_PIN_S0D1, NRF_GPIO_PIN_H0D1 } nrf_gpio_pin_drive_t;
typedef enum { NRF_GPIO_PIN_NOSENSE, NRF_GPIO_PIN_SENSE_LOW = 3, NRF_GPIO_PIN_SENSE_HIGH = 2 } nrf_gpio_pin_sense_t;
/* implemented in sim.c / w5100s.c */
void mock_gpio_cfg(uint32_t pin, int dir, int input_disc, int pull);
void mock_gpio_write(uint32_t pin, int level);
int  mock_gpio_read(uint32_t pin);
static inline void nrf_gpio_cfg(uint32_t p, nrf_gpio_pin_dir_t d, nrf_gpio_pin_input_t i, nrf_gpio_pin_pull_t pu, nrf_gpio_pin_drive_t dr, nrf_gpio_pin_sense_t s) { (void)dr;(void)s; mock_gpio_cfg(p, d, i, pu); }
static inline void nrf_gpio_cfg_output(uint32_t p) { mock_gpio_cfg(p, 1, 1, 0); }
static inline void nrf_gpio_cfg_input(uint32_t p, nrf_gpio_pin_pull_t pu) { mock_gpio_cfg(p, 0, 0, pu); }
static inline void nrf_gpio_cfg_default(uint32_t p) { mock_gpio_cfg(p, 0, 1, 0); }
static inline void nrf_gpio_cfg_sense_input(uint32_t p, nrf_gpio_pin_pull_t pu, nrf_gpio_pin_sense_t s) { (void)s; mock_gpio_cfg(p, 0, 0, pu); }
static inline void nrf_gpio_pin_dir_set(uint32_t p, nrf_gpio_pin_dir_t d) { mock_gpio_cfg(p, d, d == NRF_GPIO_PIN_DIR_OUTPUT, 0); }
static inline void nrf_gpio_input_disconnect(uint32_t p) { mock_gpio_cfg(p, 0, 1, 0); }
static inline void nrf_gpio_pin_set(uint32_t p) { mock_gpio_write(p, 1); }
static inline void nrf_gpio_pin_clear(uint32_t p) { mock_gpio_write(p, 0); }
static inline void nrf_gpio_pin_write(uint32_t p, uint32_t v) { mock_gpio_write(p, v != 0); }
static inline void nrf_gpio_pin_toggle(uint32_t p) { mock_gpio_write(p, !mock_gpio_read(p)); }
static inline uint32_t nrf_gpio_pin_read(uint32_t p) { return mock_gpio_read(p); }
static inline uint32_t nrf_gpio_pin_out_read(uint32_t p) { return mock_gpio_read(p); }
static inline uint32_t nrf_gpio_pin_input_get(uint32_t p) { return mock_gpio_read(p); }
#endif
