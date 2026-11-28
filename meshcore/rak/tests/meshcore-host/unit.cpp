// Direct tests of the Ethernet CLI helpers (no sockets): command dispatch, the
// bootloader marker scan and the params block
// handed to the bootloader. Build with ASan/UBSan: buffers are allocated at their
// exact size so an overrun is reported.
#include <setjmp.h>
#include <string>
#include <vector>
#include <Arduino.h>
#ifdef HAVE_OTA
#include "fake_nrf.h"
static jmp_buf reset_jmp;
static int resets;
void NVIC_SystemReset() { resets++; longjmp(reset_jmp, 1); }
#endif
#include <helpers/nrf52/EthernetCLI.h>

static int fails = 0;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)

// Runs a command through ethernet_handle_command() with a reply buffer of exactly 160 bytes
static bool handle(const std::string& cmd, std::string& reply) {
  char* c = (char*)malloc(cmd.size() + 1); memcpy(c, cmd.c_str(), cmd.size() + 1);
  char* r = (char*)malloc(160); r[0] = 0;
  bool handled = ethernet_handle_command(c, r);
  reply = r; free(r); free(c);
  return handled;
}

#ifdef HAVE_OTA
static void test_dispatch() {
  std::string r;
  // not connected yet: every spelling of eth.ota is handled and refused
  for (const char* c : { "eth.ota", "eth.ota ", "eth.ota   ", "eth.ota\t", " eth.ota", "  eth.ota \t " }) {
    CHECK(handle(c, r));
    if (r != "ERR: Ethernet not connected") { printf("FAIL '%s' -> '%s'\n", c, r.c_str()); fails++; }
  }
  // everything else is left to the CLI
  for (const char* c : { "eth.otax", "eth.ota x", "eth.ota eth", "eth.ot", "eth.", "eth", "", " ", "xeth.ota",
                         "eth.ota.", "ETH.OTA", "start ota eth", "start ota", "eth.ota\r", "01|eth.ota" }) {
    if (handle(c, r) || !r.empty()) { printf("FAIL handled: '%s' -> '%s'\n", c, r.c_str()); fails++; }
  }
  CHECK(!handle("eth.ota" + std::string(1000, 'A'), r) && r.empty());
  CHECK(!handle(std::string(1000, ' ') + "eth.ota" + std::string(1000, ' ') + "x", r) && r.empty());
  CHECK(handle(std::string(1000, ' ') + "eth.ota" + std::string(1000, '\t'), r) && r == "ERR: Ethernet not connected");
  CHECK(!ethernet_dfu_pending);
  CHECK(handle("eth.status", r) && r == "ETH: not connected");
  CHECK(!handle("eth.status ", r));  // upstream: exact match
}

static void test_marker_scan() {
  CHECK(ethernet_dfu_scan_start(0xFFFFFFFF) == 0xF4000);
  CHECK(ethernet_dfu_scan_start(0) == 0xF4000);
  CHECK(ethernet_dfu_scan_start(0x26000) == 0xF4000);
  CHECK(ethernet_dfu_scan_start(0xF3FFF) == 0xF4000);
  CHECK(ethernet_dfu_scan_start(0xF4000) == 0xF4000);
  CHECK(ethernet_dfu_scan_start(0xF5000) == 0xF5000);
  CHECK(ethernet_dfu_scan_start(0xFDFFF) == 0xFDFFF);
  CHECK(ethernet_dfu_scan_start(0xFE000) == 0xF4000);
  const size_t N = 0x400; const char* M = ETH_DFU_MARKER; size_t n = strlen(M);
  for (size_t pos : std::vector<size_t>{ 0, 1, 0x200, N - n - 1, N - n }) {
    char* f = (char*)malloc(N); memset(f, 0xFF, N); memcpy(f + pos, M, n);
    CHECK(ethernet_dfu_find_marker(f, f + N)); free(f);
  }
  char* f = (char*)malloc(N);
  memset(f, 0xFF, N); CHECK(!ethernet_dfu_find_marker(f, f + N));
  memset(f, 'O', N); CHECK(!ethernet_dfu_find_marker(f, f + N));                              // first-char matches only
  memset(f, 0xFF, N); memcpy(f + N - n + 1, M, n - 1); CHECK(!ethernet_dfu_find_marker(f, f + N));  // cut off by the end
  memset(f, 0xFF, N); memcpy(f + 10, "OTAFIX-ETHDFU-2", n); CHECK(!ethernet_dfu_find_marker(f, f + N));
  memcpy(f + 50, "OOTAFIX-ETHDFU-1", n + 1); CHECK(ethernet_dfu_find_marker(f, f + N));
  CHECK(!ethernet_dfu_find_marker(f, f));
  free(f);
  f = (char*)malloc(n - 1); memcpy(f, M, n - 1); CHECK(!ethernet_dfu_find_marker(f, f + n - 1)); free(f);
}

// The bootloader's side of the contract, written from its description (not from the
// firmware header): 28 bytes at 0x20007FC0, magic "ETHD", check = ~(sum of bytes 0..23).
static bool bootloader_accepts(const uint8_t* blk) {
  if (memcmp(blk, "ETHD", 4) != 0) return false;
  uint32_t sum = 0; for (int i = 0; i < 24; i++) sum += blk[i];
  sum = ~sum;
  uint32_t check = blk[24] | (blk[25] << 8) | (blk[26] << 16) | ((uint32_t)blk[27] << 24);
  return check == sum && (blk[22] | (blk[23] << 8)) != 0;
}

static void test_params_block() {
  CHECK(ETH_DFU_PARAMS_ADDR == 0x20007FC0UL && ETH_DFU_GPREGRET_MAGIC == 0x45 && ETH_DFU_PARAMS_MAGIC == 0x44485445UL);
  CHECK(sizeof(EthDfuParams) == 28 && offsetof(EthDfuParams, port) == 22 && offsetof(EthDfuParams, check) == 24);
  CHECK(!strcmp(ETH_DFU_MARKER, "OTAFIX-ETHDFU-1") && ETHERNET_DFU_PORT == 8024);
  uint8_t* blk = (uint8_t*)ETH_DFU_PARAMS_ADDR;
  const uint8_t ip[4] = { 192, 168, 1, 50 }, mask[4] = { 255, 255, 255, 0 }, gw[4] = { 192, 168, 1, 1 };
  const uint8_t mac[6] = { 0x02, 0x92, 0x1F, 0xAA, 0xBB, 0xCC };
  for (int sd = 0; sd < 2; sd++) {
    memset((void*)FAKE_RAM_PAGE, 0xA5, 0x1000);
    NRF_POWER->GPREGRET = 0; g_sd_gpregret = 0xFF /* stale bits */; g_sd_enabled = sd; g_irq_off = 0; resets = 0;
    if (!setjmp(reset_jmp)) { ethernet_dfu_reboot(ip, mask, gw, mac); CHECK(!"returned"); }
    CHECK(resets == 1 && g_irq_off == 1);
    CHECK((sd ? g_sd_gpregret : NRF_POWER->GPREGRET) == 0x45);
    static const uint8_t golden[28] = { 0x45, 0x54, 0x48, 0x44, 192, 168, 1, 50, 255, 255, 255, 0, 192, 168, 1, 1,
                                        0x02, 0x92, 0x1F, 0xAA, 0xBB, 0xCC, 0x58, 0x1F, 0x7D, 0xF5, 0xFF, 0xFF };
    if (memcmp(blk, golden, 28)) {
      printf("FAIL params block:"); for (int i = 0; i < 28; i++) printf(" %02X", blk[i]); printf("\n"); fails++;
    }
    CHECK(bootloader_accepts(blk));
    CHECK(blk[-1] == 0xA5 && blk[28] == 0xA5);  // exactly 28 bytes written
    for (int i = 0; i < 28; i++) for (int bit = 0; bit < 8; bit++) {
      blk[i] ^= 1 << bit; CHECK(!bootloader_accepts(blk)); blk[i] ^= 1 << bit;
    }
  }
}
#endif

int main() {
#ifdef HAVE_OTA
  fake_nrf_init("eth");
  test_dispatch();
  test_marker_scan();
  CHECK(ethernet_bootloader_has_dfu());
  test_params_block();
#endif
  printf(fails ? "unit: FAILED (%d)\n" : "unit: ALL PASS\n", fails);
  return fails != 0;
}
