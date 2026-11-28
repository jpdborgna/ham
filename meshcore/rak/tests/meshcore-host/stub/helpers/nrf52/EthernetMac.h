#pragma once
#include <Arduino.h>
static inline void generateEthernetMac(uint8_t* mac) {
  static const uint8_t m[6] = {0x02, 0x92, 0x1F, 0x00, 0x00, 0x01};
  memcpy(mac, m, 6);
}
