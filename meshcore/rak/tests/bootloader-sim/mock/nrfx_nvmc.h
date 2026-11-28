/* Host mock: the flash controller. Implemented in flash.c on a file-backed image of the nRF52840 flash. */
#ifndef MOCK_NRFX_NVMC_H
#define MOCK_NRFX_NVMC_H
#include <stdint.h>
typedef int nrfx_err_t;
nrfx_err_t nrfx_nvmc_page_erase(uint32_t address);
void nrfx_nvmc_word_write(uint32_t address, uint32_t value);
void nrfx_nvmc_words_write(uint32_t address, void const *src, uint32_t num_words);
#endif
