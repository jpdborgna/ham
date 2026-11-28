# Host sim of Ethernet DFU. Repo files are referenced by path and compiled unmodified, as they are at build time.
#   make REPO=/path/to/bootloader      (default: ../../../Adafruit_nRF52_Bootloader_OTAFIX relative to this folder)
HERE := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
REPO ?= $(abspath $(HERE)/../../../Adafruit_nRF52_Bootloader_OTAFIX)
SDK  := $(REPO)/lib/sdk/components
SDK11:= $(REPO)/lib/sdk11/components
SD   := $(REPO)/lib/softdevice/s140_nrf52_7.3.0/s140_nrf52_7.3.0_API/include
B    := build
CC   ?= gcc
CFLAGS := -g -O1 -std=gnu11 -no-pie -fno-pie -fno-omit-frame-pointer -w -DETHERNET_DFU -DNRF_USBD -DNRF52840_XXAA -DSVCALL_AS_NORMAL_FUNCTION \
  -DDFU_APP_DATA_RESERVED=40960 -DBOOTLOADER_REGION_START=0xF4000 \
  -Imock -I$(B) -I$(REPO)/src -I. \
  -I$(SDK11)/libraries/bootloader_dfu/hci_transport -I$(SDK11)/libraries/bootloader_dfu -I$(SDK11)/drivers_nrf/pstorage \
  -I$(SDK)/libraries/scheduler -I$(SDK)/libraries/crc16 -I$(SDK)/libraries/util -I$(SDK)/libraries/hci \
  -I$(REPO)/lib/nrfx/mdk -I$(SD) -I$(SD)/nrf52 -I$(REPO)/lib/softdevice/mbr/headers
# the real DFU core: observed through the linker's --wrap, which calls the real function
comma := ,
WRAPS := $(addprefix -Wl$(comma)--wrap=,dfu_start_pkt_handle dfu_init_pkt_handle dfu_data_pkt_handle dfu_image_validate dfu_image_activate bootloader_dfu_update_process)
REPO_SRCS := $(SDK)/libraries/hci/hci_slip.c $(SDK)/libraries/hci/hci_transport.c $(SDK)/libraries/hci/hci_mem_pool.c \
  $(SDK)/libraries/crc16/crc16.c $(B)/app_scheduler.c \
  $(SDK11)/libraries/bootloader_dfu/dfu_transport_serial.c $(SDK11)/libraries/bootloader_dfu/bootloader.c $(SDK11)/libraries/bootloader_dfu/dfu_single_bank.c \
  $(REPO)/src/dfu_init.c $(REPO)/src/flash_nrf5x.c
SANFLAGS := -fsanitize=address,undefined -fno-sanitize-recover=undefined
SIMDEPS := sim.c flash.c flash.h w5100s.c w5100s.h $(B)/boards.h $(B)/repo.stamp $(REPO_SRCS) $(SDK)/libraries/scheduler/app_scheduler.c $(wildcard mock/*.h) $(REPO)/src/eth_dfu.h $(REPO)/src/eth_dfu.c
.PHONY: all clean FORCE
all: $(B)/sim $(B)/sim_asan
$(B):
	mkdir -p $(B)
# rebuild when REPO points somewhere else
$(B)/repo.stamp: FORCE | $(B)
	@echo '$(REPO)' | cmp -s - $@ || echo '$(REPO)' > $@
FORCE:
$(B)/boards.h: $(REPO)/src/boards/wiscore_rak4631_ethernet_board/board.h boards.h.in | $(B)
	cat boards.h.in > $@; grep -E '^#define +ETH_PIN_' $< >> $@; echo '#endif' >> $@
# app_scheduler.c is compiled unmodified through a symlink: with a quote-include next to the real header the
# mock shadow (x86-64 event header is 16 bytes, not 8) would be bypassed.
$(B)/app_scheduler.c: $(SDK)/libraries/scheduler/app_scheduler.c $(B)/repo.stamp | $(B)
	ln -sf $< $@
# eth_dfu.c: the body of the static spi_xfer() is replaced by the chip model, everything else is as in the repo
$(B)/eth_dfu_patched.c: $(REPO)/src/eth_dfu.c patch_spi.py $(B)/repo.stamp | $(B)
	python3 -I patch_spi.py $< $@
$(B)/sim: $(SIMDEPS) $(B)/eth_dfu_patched.c
	$(CC) $(CFLAGS) $(WRAPS) -o $@ sim.c flash.c w5100s.c $(B)/eth_dfu_patched.c $(REPO_SRCS) -lpthread
# ASan + UBSan build, used by the adversarial suite
$(B)/sim_asan: $(SIMDEPS) $(B)/eth_dfu_patched.c
	$(CC) $(CFLAGS) $(SANFLAGS) $(WRAPS) -o $@ sim.c flash.c w5100s.c $(B)/eth_dfu_patched.c $(REPO_SRCS) -lpthread
clean:
	rm -rf $(B)
