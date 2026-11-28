#ifndef MOCK_NRF_ASSERT_H
#define MOCK_NRF_ASSERT_H
#include "app_error.h"
#define ASSERT(expr) do { if (!(expr)) mock_app_error(0xA55E, __FILE__, __LINE__); } while (0)
#endif
