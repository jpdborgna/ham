/* Shadow: real app_scheduler.h, but its event header holds a function pointer, which is 16 bytes
   on x86-64 (8 on the target); the real STATIC_ASSERT/buffer math uses this macro. */
#include_next "app_scheduler.h"
#undef APP_SCHED_EVENT_HEADER_SIZE
#define APP_SCHED_EVENT_HEADER_SIZE 16
