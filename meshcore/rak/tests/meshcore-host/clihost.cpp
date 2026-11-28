// Host mimic of the firmware main loop (examples/simple_repeater/main.cpp) around
// EthernetCLI.h. Commands the Ethernet code doesn't handle are answered "got[<command>]",
// so a test can tell exactly which line reached the CLI.
//   SIGUSR1                -> prints a STATS line (socket slots, send counts)
//   CLIHOST_BOOTLOADER=eth -> the fake bootloader has the Ethernet DFU marker
//   CLIHOST_NO_IP=1        -> Ethernet.localIP() is 0.0.0.0
// With OTA sources, the "reset" prints a RESET line (GPREGRET, params block) and exits.
#include <signal.h>
#include <Arduino.h>
#ifdef HAVE_OTA
#include "fake_nrf.h"
void NVIC_SystemReset() {
  fprintf(stderr, "RESET gpregret=%02X irq_off=%d radio_off=%d params=",
          (unsigned)(g_sd_enabled ? g_sd_gpregret : NRF_POWER->GPREGRET), g_irq_off, g_radio_off);
  for (int i = 0; i < 28; i++) fprintf(stderr, "%02X", ((const uint8_t*)FAKE_PARAMS)[i]);
  fprintf(stderr, "\n");
  _exit(0);
}
#endif
#include <helpers/nrf52/EthernetCLI.h>

#ifndef CMD_BUF
#define CMD_BUF 160
#endif
static char ethernet_command[CMD_BUF];
static volatile sig_atomic_t want_stats = 0;
static void on_usr1(int) { want_stats = 1; }

int main() {
  setvbuf(stderr, NULL, _IOLBF, 0);
  signal(SIGUSR1, on_usr1);
#ifdef HAVE_OTA
  fake_nrf_init(getenv("CLIHOST_BOOTLOADER"));
#endif
  ethernet_command[0] = 0;
  ethernet_start_task();
  for (;;) {
    ethernet_loop_maintain();
    if (ethernet_read_line(ethernet_command, sizeof(ethernet_command))) {
      char reply[160]; reply[0] = 0;
      if (!ethernet_handle_command(ethernet_command, reply)) {
        if (strcmp(ethernet_command, "noreply") != 0)
          snprintf(reply, sizeof reply, "got[%s]", ethernet_command);  // truncates safely
      }
      ethernet_send_reply(reply);
      ethernet_command[0] = 0;
    }
    if (want_stats) { want_stats = 0; stub::dump_stats(); }
    usleep(500);
  }
}
