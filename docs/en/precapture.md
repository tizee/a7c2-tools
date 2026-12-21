# Pre-Capture Architecture and Implementation

[Development guide](development.md) · [Hardware architecture](hardware-architecture.md) · [简体中文](../zh-CN/precapture.md)

Technical reference for the Sony A7C II (ILCE-7CM2, firmware 2.01) pre-capture integration in this repository: memory layout over the shared `A7_FIXED` arena, AP↔CP state machine contract, freestanding C11 core, version-agnostic Zig toolchain, and offline verification evidence.

> **Qualification boundary**: This integration passes host C11 ASan/UBSan + coverage tests, TLA+ formal model checking (`warpspec`), Unicorn ARMv7-A/AArch64 ABI simulation, and end-to-end offline builds + `e2fsck`/WBI checks against official 2.01 `BODYDATA.DAT`. **Offline checks do not establish physical cold-boot acceptance, sustained half-press thermal/power stability, or full lens/card/mode compatibility.**

---

## 1. Goals and Hardware Efficiency Boundaries

Pre-capture is a **still-photo-only** feature: half-pressing the shutter starts electronic-shutter cyclic buffering in camera DRAM; full-pressing saves buffered pre-shutter frames together with post-shutter bursts to SD; releasing half-press discards the buffer.

- **Non-stacked 33MP CMOS constraint**: On the A7C II (electronic burst cap 10 fps Hi+), power draw and heat during half-press come predominantly from continuous CMOS readout, BIONZ XR processing, and DRAM/SD write bandwidth—not from CP patch instructions.
- **Safety focus**: Pre-capture reuses the native electronic-burst path under factory thermal protection. Real failure modes are DRAM pool exhaustion, still↔movie/S&Q state-machine deadlock, 4-core CP SMP races, and byte overlap with other firmware patches.

### Core Efficiency & Safety Controls

| Control | Implementation | Purpose |
| --- | --- | --- |
| **Half-press-only trigger (AF-ON excluded)** | `src/precapture/native/ap_bridge.c` (`bridge_shooting`) | Zero pre-capture overhead while tracking/composing with AF-ON; buffering runs only during brief half-press before release. |
| **Restored native 500ms step + 800ms hard cap** | `src/precapture/native/pc_core.c` (`PC_TIME_TABLE_MS`, `pc_clamp_window_ms`) | Fixes the upstream `time_table[14] = 800` override back to true `500ms` (default ~5 frames @ 10 fps, ~35–40% lower DRAM residency and card write load than 800ms) while clamping higher requests to `800ms`. |
| **RAW pool pressure eviction** | `src/precapture/native/pc_core.c` (`pc_should_discard_raw`) | Monitors native pool `0x01A3F380` with format weights (1/2/4) and explicit unsigned underflow protection; invokes `native_cp_discard` when headroom drops below `2 * weight`. |
| **Mandatory mode-exit shutdown + electronic sound mutex** | `ap_stubs.S` (`bridge_exit_still`) + `src/desktopapp/firmwarefeatures.py` (`options`) | Forces disable IPC `0x4173` before leaving still mode; fails fast at build time if combined with unverified electronic custom shutter audio (mechanical-only custom sound stays allowed). |

---

## 2. Shared `A7_FIXED` Memory & Address Layout

Upstream `cjryrx/a7c2-precapture` placed CP code in `0x00C2F480..0x00C2FF28`, CP RAM state in `0x01209000..0x01209FE8`, expanded CP `.data` segment headers, and patched 8 `nflasha5` (WBI) bytes—all conflicting with `a7c2-tools`.

This repository resolves all collisions via the shared `src/looks/looktool/fixedarena.py` allocator:

- **CP RX code (`A7_FIXED` `0x02700000..0x02880000`)**: `fixed_looks` owns `+0x0000` (4 KiB); `precapture` owns `+0x1000` (`0x02701000`, 16 KiB slot, ~5,220 B used).
- **CP RW/XN state (`A7_FIXED` `0x02880000..0x02A80000`)**: `precapture` owns `+0x0000` (8 KiB slot; `pc_arena_state_t` = exact 4,096 B: 64 B `pc_ctx_t` + 500×8 B `pc_token_slot_t` + 32 B `pc_pair_state_t`). `fixedregion.py` zeroes the region and copies 64 B `state_init` during single-core early boot.
- **CP low-address veneers (`0x00C2FD00..0x00C2FEE0`)**: 18 × 8 B register/LR-preserving Thumb-2 absolute jumps (`ldr.w pc, [pc, #0]; .word target|1`, 144 B used) bridge the >16 MiB Thumb-2 branch distance from `0x0045xxxx..0x00B1xxxx` to `0x02701000+`. The 3 function-pointer table entries (`0x00E77B5C`, `0x010FC670`, `0x010FC684`) point directly to `0x0270xxxx|1`.
- **CP → native calls**: `cp_hooks.c` calls native CP Thumb addresses through typed function pointers so the compiler emits `movw/movt + blx`, avoiding cross-16 MiB `R_ARM_CALL` interworking issues.
- **AP RX tail (`lib/appFw.so` `0x051A6D00..0x051A7718`)**: 648 B compiled C11+ASM bridge inside `PT_LOAD #0` zero padding (2,584 B available); `p_filesz`/`p_memsz` (`0x60`/`0x68`) extend to 8-byte alignment. WBI invalidation uses `firmwarewbi.py` (`WBI2 -> WBI3`) exclusively—zero `nflasha5` duplicate patches.

---

## 3. Control Flow & Module Index

- **AP → CP IPC (`0x90030001`)**: `0x4172` (16 B setting: trigger + ms) stages parameters when `IDLE`; `0x4173` (12 B shooting enable/disable) either takes the 11-invariant `fastoff` path (immediate `0xF000` reply when already idle/disabled) or transitions `IDLE -> QUEUED` and posts CAPCON event `0x8206` (`TAG='PCBR'`) to `0x900302D9`.
- **CAPCON busy deferral**: If the capture pipeline is busy, `cp_event_entry` reserves one retry ring slot (`QUEUED -> DEFERRED`) and drops duplicate `WAKE` events while busy; `cp_worker_done` / `cp_release_clear` post a single `WAKE` when idle so `DEFERRED -> APPLIED -> IDLE` completes cleanly.
- **Capture hooks**: `cp_prequeue_*` routes `capture_type == 2` frames into `timeshift_queue`; `cp_capture_done_token` + `cp_pool_allocate_clear` coordinate stage-4/6 VDF completion via 64-bit atomic tokens; `precache_exposure_filter` reuses `pc_is_precache_frame()` to suppress access-lamp flicker; `pair_*` uses 64-bit CAS on `(owner, bitmap[0..12])` for SMP-safe receiver cleanup.

Key files: `src/looks/looktool/fixedarena.py`, `src/precapture/native/{pc_types.h,pc_core.h,pc_core.c,cp_hooks.c,cp_stubs.S,cp_link.ld,ap_bridge.c,ap_stubs.S,ap_link.ld}`, `src/precapture/{build_native.py,patch.py}`, `src/desktopapp/firmwarefeatures.py`, `dev/offline_audit/{test_precapture_core.c,Precapture.tla,Precapture.cfg}`, `dev/desktop/{test_precapture_native.py,test_precapture_integration.py}`.

---

## 4. Build, Verification & Attribution

Requires any `zig` installation supporting `zig cc` (verified with `zig 0.17.1`; no version pinning; override via `A7C2_ZIG` or `--zig`).

```bash
bash dev/offline_audit/check_native.sh
warpspec check dev/offline_audit/Precapture.tla dev/offline_audit/Precapture.cfg
PYTHONPATH=src:src/looks:src/desktopapp .venv/bin/python -m pytest \
  dev/desktop/test_firmware_features.py dev/desktop/test_fixed_bank_gamma.py \
  dev/desktop/test_precapture_native.py dev/desktop/test_precapture_integration.py \
  dev/offline_audit -q
```

- **Verified offline**: `pc_core.c` 100% function / 97.94% line coverage under ASan+UBSan (`-Wall -Wextra -Werror -Wconversion -Wshadow`); `Precapture.tla` 473 states / 168 distinct / depth 13 / 0 errors; Unicorn ARM/ARM64 ABI tests; end-to-end official 2.01 builds for full coexistence, FL23+precapture, and standalone precapture (`e2fsck`, `WBI2 -> WBI3`, `fixedbankcode.inspect`).
- **Attribution**: Native ILCE-7CM2 2.01 precapture reverse engineering and lifecycle fixes originate from [cjryrx/a7c2-precapture](https://github.com/cjryrx/a7c2-precapture) by **cjryrx** (non-commercial research). Relocated, refactored in C11, and guarded here without implying upstream endorsement.
