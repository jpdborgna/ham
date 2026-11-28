// Host model of the Arduino-Ethernet (W5100S) library on POSIX sockets, 127.0.0.1.
// 4 hardware socket slots shared by listeners and clients; semantics follow
// RAK13800-W5100S EthernetServer.cpp / EthernetClient.cpp.
#pragma once
#include <Arduino.h>
#include <SPI.h>
#include <string>
#include <sys/socket.h>
#include <sys/ioctl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include <fcntl.h>
#include <poll.h>
#include <errno.h>
#include <signal.h>

#define MAX_SOCK_NUM 4

enum EthernetHardwareStatus { EthernetNoHardware, EthernetW5100, EthernetW5200, EthernetW5500 };
enum EthernetLinkStatus { Unknown, LinkON, LinkOFF };

class IPAddress {
  uint8_t b[4];
public:
  IPAddress() { memset(b, 0, 4); }
  IPAddress(uint8_t a, uint8_t bb, uint8_t c, uint8_t d) { b[0] = a; b[1] = bb; b[2] = c; b[3] = d; }
  uint8_t operator[](int i) const { return b[i]; }
  bool operator==(const IPAddress& o) const { return memcmp(b, o.b, 4) == 0; }
};

namespace stub {
enum { FREE, LISTEN, CONN };
struct Slot { int kind = FREE; int fd = -1; uint16_t port = 0; uint32_t sends = 0; uint32_t gen = 0; };  // gen: only to detect stale handles
inline Slot slots[MAX_SOCK_NUM];
inline int hw = 0, last_used = -1;
inline unsigned long sends_total = 0, starved = 0, dropped = 0, stale = 0;
// maintain(): calls, and calls made while no slot was free. A DHCP renewal that came due
// in such a call would find no socket (and the real library then never renews again).
inline unsigned long maint = 0, maint_full = 0;

inline int used() { int n = 0; for (auto& s : slots) n += s.kind != FREE; return n; }
inline std::string kinds() { std::string k; for (auto& s : slots) k += s.kind == FREE ? '-' : s.kind == LISTEN ? 'L' : 'C'; return k; }
inline void note() {  // log every change of slot usage
  int u = used(); if (u > hw) hw = u;
  if (u != last_used) { last_used = u; fprintf(stderr, "SLOTS used=%d hw=%d kinds=%s\n", u, hw, kinds().c_str()); }
}
inline void dump_stats() {  // SIGUSR1 -> main loop calls this
  fprintf(stderr, "STATS used=%d hw=%d kinds=%s sends_total=%lu starved=%lu dropped=%lu stale=%lu maint=%lu maint_full=%lu slotsends=%u,%u,%u,%u\n",
          used(), hw, kinds().c_str(), sends_total, starved, dropped, stale, maint, maint_full,
          slots[0].sends, slots[1].sends, slots[2].sends, slots[3].sends);
}
inline void conn_free(int i) {
  if (slots[i].fd >= 0) close(slots[i].fd);
  uint32_t g = slots[i].gen + 1; slots[i] = Slot(); slots[i].gen = g; note();
}
inline int fd_avail(int fd) { int n = 0; if (ioctl(fd, FIONREAD, &n) < 0) return 0; return n; }

// "Chip step": a listening slot that got a connection becomes the client socket right
// away (listener gone, queued extra SYNs refused); connections that were reset become CLOSED.
inline void pump() {
  for (int i = 0; i < MAX_SOCK_NUM; i++) {
    Slot& s = slots[i];
    if (s.kind == LISTEN) {
      int c = accept4(s.fd, nullptr, nullptr, SOCK_NONBLOCK);
      if (c >= 0) {
        int one = 1; setsockopt(c, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        close(s.fd); s.fd = c; s.kind = CONN; s.sends = 0; note();
      }
    } else if (s.kind == CONN) {
      char ch; ssize_t n = recv(s.fd, &ch, 1, MSG_PEEK | MSG_DONTWAIT);
      if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) conn_free(i);
    }
  }
}
inline int listen_on(uint16_t port) {
  int i = 0; while (i < MAX_SOCK_NUM && slots[i].kind != FREE) i++;
  if (i == MAX_SOCK_NUM) { starved++; fprintf(stderr, "STUB: no free socket slot for listener on %u\n", port); return -1; }
  int fd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0); int one = 1;
  setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
  sockaddr_in a{}; a.sin_family = AF_INET; a.sin_port = htons(port); a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  if (bind(fd, (sockaddr*)&a, sizeof a) < 0 || listen(fd, 1) < 0) {
    fprintf(stderr, "STUB: bind/listen %u failed: %s\n", port, strerror(errno)); close(fd); return -1;
  }
  slots[i].kind = LISTEN; slots[i].fd = fd; slots[i].port = port; slots[i].sends = 0; note();
  return i;
}
}  // namespace stub

class EthernetClient {
  uint8_t sockindex; uint32_t gen = 0;
  void stale_check(stub::Slot* s, const char* op) const {  // detection only; behaviour stays faithful
    if (s->kind != stub::FREE && s->gen != gen) { stub::stale++; fprintf(stderr, "STALE: %s() on slot %d through a handle from an earlier socket\n", op, sockindex); }
  }
  stub::Slot* conn() const {  // the slot if it is currently a live client socket
    if (sockindex >= MAX_SOCK_NUM) return nullptr;
    stub::Slot* s = &stub::slots[sockindex];
    if (s->kind == stub::CONN) { stale_check(s, "use"); return s; }
    return nullptr;
  }
public:
  EthernetClient() : sockindex(MAX_SOCK_NUM) {}
  EthernetClient(uint8_t s) : sockindex(s) { if (s < MAX_SOCK_NUM) gen = stub::slots[s].gen; }
  operator bool() { return sockindex < MAX_SOCK_NUM; }  // like the real one: no state check
  bool operator==(const EthernetClient& r) { return sockindex == r.sockindex && sockindex < MAX_SOCK_NUM; }
  bool operator!=(const EthernetClient& r) { return !(*this == r); }
  uint8_t getSocketNumber() const { return sockindex; }

  int available() { stub::pump(); auto* s = conn(); return s ? stub::fd_avail(s->fd) : 0; }
  uint8_t connected() {
    stub::pump(); auto* s = conn(); if (!s) return 0;
    if (stub::fd_avail(s->fd) > 0) return 1;
    char c; ssize_t n = recv(s->fd, &c, 1, MSG_PEEK | MSG_DONTWAIT);
    return n != 0;  // 0 == peer closed (CLOSE_WAIT) and nothing unread
  }
  uint8_t status() { return conn() ? 0x17 : 0; }
  int read() { uint8_t b; return read(&b, 1) > 0 ? b : -1; }
  int read(uint8_t* buf, size_t n) {
    auto* s = conn(); if (!s) return 0;
    ssize_t r = recv(s->fd, buf, n, MSG_DONTWAIT); return r > 0 ? (int)r : 0;
  }
  int peek() { auto* s = conn(); uint8_t b; if (!s || recv(s->fd, &b, 1, MSG_PEEK | MSG_DONTWAIT) != 1) return -1; return b; }
  void flush() {}
  int availableForWrite() { return conn() ? 2048 : 0; }
  void setConnectionTimeout(uint16_t) {}
  uint16_t localPort() { return 0; }
  uint16_t remotePort() { return 0; }
  IPAddress remoteIP() {
    auto* s = conn(); if (!s) return IPAddress();
    sockaddr_in a{}; socklen_t l = sizeof a;
    if (getpeername(s->fd, (sockaddr*)&a, &l) < 0) return IPAddress();
    uint32_t ip = ntohl(a.sin_addr.s_addr); return IPAddress(ip >> 24, ip >> 16, ip >> 8, ip);
  }
  // One call == one socket send (on the real chip each blocks until ACKed). Bounded retry, then drop.
  size_t write(const uint8_t* buf, size_t n) {
    auto* s = conn(); if (!s) return 0;
    s->sends++; stub::sends_total++;
    size_t off = 0; int tries = 0;
    while (off < n) {
      ssize_t r = send(s->fd, buf + off, n - off, MSG_NOSIGNAL);
      if (r > 0) { off += r; continue; }
      if (r < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) && tries++ < 5) {
        pollfd p{s->fd, POLLOUT, 0}; poll(&p, 1, 20); continue;
      }
      break;
    }
    if (off < n) { stub::dropped++; fprintf(stderr, "STUB: write dropped %zu of %zu bytes (slot %d)\n", n - off, n, sockindex); }
    return off;
  }
  size_t write(uint8_t b) { return write(&b, 1); }
  size_t print(const char* s) { return write((const uint8_t*)s, strlen(s)); }          // Print::print: one write
  size_t println() { return write((const uint8_t*)"\r\n", 2); }
  size_t println(const char* s) { size_t n = print(s); return n + println(); }          // Print::println: two writes
  void stop() {
    if (sockindex >= MAX_SOCK_NUM) return;
    stub::Slot& s = stub::slots[sockindex];
    if (s.kind != stub::FREE) {
      stale_check(&s, "stop");
      if (s.kind == stub::CONN) {  // graceful close: drain unread input so we send FIN, not RST
        char tmp[256]; while (recv(s.fd, tmp, sizeof tmp, MSG_DONTWAIT) > 0) {}
        shutdown(s.fd, SHUT_WR);
      }
      stub::conn_free(sockindex);
    }
    sockindex = MAX_SOCK_NUM;
  }
};

class EthernetServer {
  uint16_t _port;
public:
  EthernetServer(uint16_t port) : _port(port) {}
  void begin() { stub::listen_on(_port); }
  EthernetClient accept() {
    stub::pump();
    bool listening = false; uint8_t idx = MAX_SOCK_NUM;
    for (uint8_t i = 0; i < MAX_SOCK_NUM; i++) {
      stub::Slot& s = stub::slots[i];
      if (s.port != _port) continue;
      if (s.kind == stub::CONN && idx == MAX_SOCK_NUM) { idx = i; s.port = 0; }  // hand out once
      else if (s.kind == stub::LISTEN) listening = true;
    }
    if (!listening) begin();
    return EthernetClient(idx);
  }
  EthernetClient available() {
    stub::pump();
    bool listening = false; uint8_t idx = MAX_SOCK_NUM;
    for (uint8_t i = 0; i < MAX_SOCK_NUM; i++) {
      stub::Slot& s = stub::slots[i];
      if (s.port != _port) continue;
      if (s.kind == stub::CONN && stub::fd_avail(s.fd) > 0) idx = i;
      else if (s.kind == stub::LISTEN) listening = true;
    }
    if (!listening) begin();
    return EthernetClient(idx);
  }
  explicit operator bool() {
    for (auto& s : stub::slots) if (s.port == _port && s.kind == stub::LISTEN) return true;
    return false;
  }
  size_t write(const uint8_t*, size_t n) { return n; }
};

class EthernetClass {
public:
  void init(SPIClass&, int) {}
  int begin(uint8_t*, unsigned long = 60000, unsigned long = 4000) { signal(SIGPIPE, SIG_IGN); return 1; }
  IPAddress localIP() { return getenv("CLIHOST_NO_IP") ? IPAddress(0, 0, 0, 0) : IPAddress(127, 0, 0, 1); }
  IPAddress subnetMask() { return IPAddress(255, 255, 255, 0); }
  IPAddress gatewayIP() { return IPAddress(127, 0, 0, 254); }
  EthernetHardwareStatus hardwareStatus() { return EthernetW5500; }
  EthernetLinkStatus linkStatus() { return LinkON; }
  int maintain() {
    stub::pump(); stub::maint++;
    if (stub::used() >= MAX_SOCK_NUM) stub::maint_full++;
    return 0;
  }
  void setRetransmissionCount(uint8_t) {}
  void setRetransmissionTimeout(uint16_t) {}
};
inline EthernetClass Ethernet;
