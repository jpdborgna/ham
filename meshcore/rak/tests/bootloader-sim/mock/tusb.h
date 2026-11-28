#ifndef MOCK_TUSB_H
#define MOCK_TUSB_H
#include <stdint.h>
#include <stdbool.h>
/* NRF_USBD is defined on the command line so hci_slip.c takes the USB path; tinyusb itself is not linked. */
static inline bool tud_cdc_write_char(char c) { (void)c; return false; }
static inline uint32_t tud_cdc_available(void) { return 0; }
static inline int32_t tud_cdc_read_char(void) { return -1; }
static inline bool tud_mounted(void) { return false; }
static inline bool tusb_inited(void) { return false; }
static inline void tud_task(void) {}
static inline uint32_t tud_cdc_write_flush(void) { return 0; }
#endif
