/* Shadow of the SoftDevice manager header. The SoftDevice information structure lives at flash address
   0x3000, below vm.mmap_min_addr, so a host process cannot map it there. The code reads it only through the
   macros below (is_sd_existed(), SD_SIZE_GET(), SD_FWID_GET()); they are pointed at a copy in RAM. */
#ifndef MOCK_NRF_SDM_H
#define MOCK_NRF_SDM_H
#include_next "nrf_sdm.h"
#include <stdint.h>
extern uint8_t g_sd_info[0x20];      /* flash.c: what the SoftDevice puts at 0x3000 (size, FWID, magic) */
#undef SOFTDEVICE_INFO_STRUCT_ADDRESS
#define SOFTDEVICE_INFO_STRUCT_ADDRESS ((uintptr_t) g_sd_info)
#undef SD_SIZE_GET
#define SD_SIZE_GET(baseaddr) (*((uint32_t *) (g_sd_info + 0x08)))
#undef SD_FWID_GET
#define SD_FWID_GET(baseaddr) (*((uint16_t *) (g_sd_info + 0x0C)))
#endif
