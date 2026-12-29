// Include in one C++17 translation unit of a dedicated, motor-free bench image.
#pragma once
#if !defined(VTLINK_ISOLATED_BENCH) || VTLINK_ISOLATED_BENCH != 1
#error This diagnostic must not be linked into a motion-control image.
#endif
#include <SirinEmbedOS/Core/C/Fault.h>
#include <SirinEmbedOS/Kernel/Thread.h>
#include <SirinEmbedOS/Services/Message.h>
#include <SirinEmbedOS/Services/VideoLink.h>
#include <atomic>
#include <cstddef>
#include <cstring>
#ifdef MSWERVE_CONTROL
#error Monitor only
#endif
namespace vtlink_bench {
struct Bench {
  uint32_t id, start, rx, duplicate, bad, late, up, fail, retry, first_tx,
      last_tx, last_rx, sm, raw;
  SRNOS_VideoLinkStats stats;
  uint16_t got[2250];
  uint32_t samples, overflow, neutral, total, gear_other, last_ms, tx_gap,
      max_tx_gap;
  uint16_t times[2400], keys[2400];
  uint8_t status[2400];
  int16_t examples[24][6];
  uint32_t example_count;
};
static_assert(sizeof(Bench) == 16916 && offsetof(Bench, got) == 92 &&
              offsetof(Bench, times) == 4624 && offsetof(Bench, keys) == 9424 &&
              offsetof(Bench, status) == 14224);
extern "C" {
__attribute__((section(".dma_nc_buf"), aligned(32))) Bench bench;
}
static std::atomic<uint32_t> session{0};
static uint32_t word(const uint8_t *p) {
  uint32_t x;
  std::memcpy(&x, p, 4);
  return x;
}
static bool receive(const uint8_t *d, uint16_t n, uint32_t seq, uint32_t now,
                    bool sm) {
  if (n < 12 || std::memcmp(d, "DP27", 4))
    return false;
  const auto id = word(d + 4), i = word(d + 8);
  if (!id || seq != i)
    return false;
  for (unsigned j = 12; j < n; ++j)
    if (d[j] != uint8_t(i * 13 + j * 17 + id)) {
      bench.bad++;
      return false;
    }
  if (i == 0xffffffffu && n == 60 && !sm) {
    if (!session.load()) {
      bench.id = id;
      bench.start = now;
      session.store(id);
    }
    return true;
  }
  if (id != bench.id || i >= 2250 || n != (sm ? 50 : 60)) {
    bench.bad++;
    return false;
  }
  if (bench.got[i]) {
    bench.duplicate++;
    return true;
  }
  if (now - bench.start >= 60000) {
    bench.late++;
    return false;
  }
  bench.got[i] = uint16_t(1 + now - bench.start);
  bench.rx++;
  bench.last_rx = now;
  if (sm)
    bench.sm++;
  else
    bench.raw++;
  return true;
}
static bool raw_rx(const uint8_t *d, uint16_t n, uint8_t seq, uint32_t now,
                   void *) {
  return n == 60 && uint8_t(word(d + 8)) == seq &&
         receive(d, n, word(d + 8), now, false);
}
static SRNOS_MessageResult sm_rx(const SRNOS_MessageInfo *info,
                                 const uint8_t *data, void *) {
  return receive(data, info->length, info->sequence, info->received_ms, true)
             ? SRNOS_MESSAGE_OK
             : SRNOS_MESSAGE_REJECTED;
}
static void setup_bench() {
  std::memset(&bench, 0, sizeof(bench));
  const auto reg = SRNOS_VideoLinkRegisterReceiver(raw_rx, nullptr);
  SRNOS_ASSERT(reg == SRNOS_VIDEO_LINK_OK);
  SRNOS_MessageRouteConfig cfg{};
  cfg.transports = SRNOS_MESSAGE_VIDEO;
  cfg.service = 0x74;
  cfg.type = 0x43;
  cfg.max_payload = 50;
  cfg.handler = sm_rx;
  SRNOS_MessageRoute route;
  const auto result = SRNOS_MessageRegister(&cfg, &route);
  SRNOS_ASSERT(result == SRNOS_MESSAGE_OK);
}
static SRNOS_StepResult step_bench(void *, const SRNOS_ThreadWake *) {
  static unsigned divider;
  static uint32_t last;
  const uint32_t id = session.load(), now = SRNOS_TimeMs();
  if (id && bench.up < 1700 && (!bench.up || uint32_t(now - last) >= 20)) {
    uint8_t buf[300];
    const auto seq = bench.up;
    std::memcpy(buf, "UP27", 4);
    std::memcpy(buf + 4, &id, 4);
    std::memcpy(buf + 8, &seq, 4);
    std::memcpy(buf + 12, &now, 4);
    for (unsigned j = 16; j < 300; ++j)
      buf[j] = uint8_t(seq * 29 + j * 31 + id);
    auto rc = SRNOS_VideoLinkSend(buf);
    if (rc == SRNOS_VIDEO_LINK_OK) {
      if (seq == 0)
        bench.first_tx = now;
      if (seq && now - last != 20) {
        bench.tx_gap++;
        if (now - last > bench.max_tx_gap)
          bench.max_tx_gap = now - last;
      }
      last = bench.last_tx = now;
      ++bench.up;
    } else if (rc == SRNOS_VIDEO_LINK_BUSY)
      ++bench.retry;
    else
      ++bench.fail;
  }
  if (++divider == 10) {
    divider = 0;
    SRNOS_VideoLinkGetStats(&bench.stats);
  }
  return SRNOS_STEP_CONTINUE;
}

// Call after each CRC-valid VT03 frame is published. Buttons: left/right/middle
// bits 0..2.
extern "C" void vtlink_log_vt(uint32_t now, uint16_t key, int16_t x, int16_t y,
                              int16_t z, uint8_t buttons, uint8_t gear) {
  if (!session.load())
    return;
  uint32_t ms = now - bench.start;
  bench.total++;
  bench.last_ms = ms;
  if (gear != 2)
    bench.gear_other++;
  if (!(key || buttons || x || y || z))
    bench.neutral++;
  else
    bench.neutral = 0;
  if (ms < 1600 || ms >= 32600)
    return;
  if (bench.samples >= 2400) {
    bench.overflow++;
    return;
  }
  int i = int(key) - 32769;
  uint8_t flags = buttons;
  if (i >= 0 && i < 2250) {
    if (x == i % 61 - 30)
      flags |= 8;
    if (y == (i * 7) % 59 - 29)
      flags |= 16;
    if (z == i % 3 - 1)
      flags |= 32;
    if (buttons == ((i / 15) % 2) * 4)
      flags |= 64;
    if ((flags & 120) != 120 && bench.example_count < 24) {
      auto &a = bench.examples[bench.example_count++];
      a[0] = i;
      a[1] = x;
      a[2] = y;
      a[3] = z;
      a[4] = buttons;
      a[5] = int16_t(ms);
    }
  }
  const auto n = bench.samples++;
  bench.times[n] = uint16_t(ms);
  bench.keys[n] = key;
  bench.status[n] = flags;
}
} // namespace vtlink_bench
