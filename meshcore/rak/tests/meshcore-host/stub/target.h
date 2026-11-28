// Host stub for the variant's target.h: only the radio driver's powerOff()
#pragma once
extern int g_radio_off;  // 1 once powerOff() was called
struct RadioStub { void powerOff() { g_radio_off = 1; } };
static RadioStub radio_driver;
