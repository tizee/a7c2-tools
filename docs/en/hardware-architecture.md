# Sony A7C II (ILCE-7CM2) Hardware & Dual-Processor Firmware Architecture

[Development guide](development.md) · [Pre-capture design](precapture.md) · [简体中文](../zh-CN/hardware-architecture.md)

Domain-knowledge reference covering the Sony A7C II (ILCE-7CM2, firmware `2.01 ALLLANG`) heterogeneous dual-processor architecture, flash partitions, boot dependencies, AP↔CP IPC, hardware subsystems, and offline verification hierarchy. Synthesized from this codebase, `SONY-FW/a7c2-re`, `YuuLuo/a7c2-service-preload`, and `chocotan/a7c2-qemu`.

---

## 1. Heterogeneous AP + CP Architecture

- **AP (Application Processor)**: AArch64 (Cortex-A35 class) running custom Sony Linux + glibc 2.25. Executes `/usr/bin/bootin.elf` / `im.elf`, `/usr/lib/appFw.so` (~99.96 MiB), and kernel-coupled `av-cam.bin`. Owns UI/MENU/OSD (`640x480`), input routing, BK4 settings persistence, SD Fsys/RM, USB DWC3, and Wi-Fi/SSH.
- **CP (Co-Processor / Imaging RTOS)**: Quad-core ARMv7-A Cortex-A9 SMP running SOLID/RTOS (`/cp/cpapp-b.bin`, 18,090,880 B). Owns 33MP CMOS readout, shutter timing, ISP color pipeline (Gamma/CC1/matrix/3D LUT/AWB), CAPCON burst/precapture scheduling, RAW/JPEG encode control, and EXIF/MakerNote writing.

### Three Distinct Address Spaces (Never Mix)

| Binary | Arch | Address Mapping | Pitfall |
| --- | --- | --- | --- |
| `lib/appFw.so` | AArch64 ELF | Segment-based (`PT_LOAD #0`: `VA == off`, `filesz = 0x51A6CFF`; `PT_LOAD #1`: `off = 0x51A7718`, `VA = 0x51B7718` -> **`VA = off + 0x10000`**) | Treating `PT_LOAD #1` VA as file offset shifts by `0x10000`. Extending `PT_LOAD #0` RX tail (`0x51A6D00..0x51A7718`) requires updating `p_filesz` (`0x60`) and `p_memsz` (`0x68`). |
| `cpapp-b.bin` | ARMv7-A Thumb-2 | **`VA = file_offset + 0x00108000`**; segment header table at `0x20124..0x2016C` | Thumb-2 `b.w`/`bl` range is `±16 MiB`; reaching `A7_FIXED` (`0x02700000+`) needs 8-byte low veneers or 32-bit table pointers. |
| `av-cam.bin` | AArch64 | `VA = 0xFFFFFFC001000000 + raw_offset` | Kernel/imaging co-module; separate from userspace `appFw.so`. |

---

## 2. Firmware Container, Flash Partitions & Boot Chain

- **Update container (`BODYDATA.DAT`, 1,139,929,560 B)**: Sony DAT wrapper -> `CXD90057_k8` encrypted FDAT (plaintext 1,135,475,712 B, `model=0x20030014`, `ver=2.01`, `ALLLANG`) -> TAR at `0x132200` containing 12 regional BK4 templates (`0110_backup/`), raw partition images (`0700_part_image/dev/nflasha*`), and CRC32 manifest (`0701_part_image_sum/part_image.sum`).
- **Key flash partitions**:
  - `nflasha1` (25,100,288 B, FAT12 + SquashFS): Updater, 4 RSA verification libraries, public key, `dat2/dat3/dat4` version files, and `p1chksum`.
  - `nflasha5` (267,171,648 B): **WBI (Warm Boot Image)** hibernation snapshot (`WBI2`). Flipping byte 3 to `WBI3` (`firmwarewbi.py`) forces a clean cold boot from updated `nflasha15`/`nflasha8`.
  - `nflasha6`: Service-mode VFAT mounted at `/tmp/jiritsu` by `libJiritsu.so`.
  - `nflasha7`: Linux rootfs (`ext2`).
  - `nflasha8` (`/cp`, FAT): `cpapp-b.bin`.
  - `nflasha15` (`/usr`, ext2): `lib/appFw.so`, `/usr/bin/a7c2-api`, `/share/app/*.uxc` resources, `/share/screenreader/`, `/share/avsystemsound/`.
  - `cnflasha2` (`/setting`, small VFAT): `Backup.bin`, `sen/smode`, `updater/firmware-version.dat4`, and transient `a7c2-api` undo files (must be cleaned up so the small VFAT partition never fills).
- **AP kernel module boot order**: `devno.ko` -> `osal_utm.ko` -> `osal_uipc.ko` -> `utimer.ko` -> `backup.ko` -> `stream.ko`/`stream2.ko` -> `osal_ulogio.ko` -> `dmm.ko` -> `grm_ma.ko` -> `upm.ko` -> `udate.ko` -> `bootin.elf`/`im.elf`. Guest AP helpers must target **Sony glibc 2.25** (use `-mno-outline-atomics` or static linking).

---

## 3. CP Memory Map & `A7_FIXED` Arena

CP maps 19 native SOLID region records (`0x00EB7D90`), with `SOLID` spanning `[0x00128000, 0x02B00000)` and `STACK` starting at `0x02B00000`. Without altering SOLID ownership or CPU stacks, `fixedregion.py` registers a 4 MiB type-3 named subregion **`A7_FIXED` (`0x02700000..0x02B00000`)**:
- `0x02700000..0x02880000` (1.5 MiB RX): code copied from `cp[0xA400..0x20000]` (89 KiB source window; shared between `fixed_looks` and `precapture` via `fixedarena.py`).
- `0x02880000..0x02A80000` (2 MiB RW/XN): zeroed at single-core early boot, with optional `state_init` copy.
- `0x02A80000..0x02B00000` (512 KiB RW/XN): color look data copied from `cp[0x1103000..]` (RAM/NOR switch via `0x03E42000`).

---

## 4. Core Hardware Subsystems

- **UIPC & Control**: Fixed-size `/dev/uipc` queues route AP->CP commands (`0x90030001`: EE `0x3003`, lens `0x4073`, precapture `0x4172`/`0x4173`; reply status at `+8`: `0xF000` OK / `0xF001` error), CP->AP status snapshots (`0x80020002`, 1,748 B `0x2040`), and CP-internal CAPCON (`0x900302D9`, event `0x8206`). An IPC ACK proves queue delivery only—never pixel readiness or disk persistence.
- **ISP Color Pipeline**: 128-node monotone Gamma -> 27-term matrix & CC1 chroma -> 5x9x9 signed7 residual 3D LUT. Custom slots 1–6 map to ISP markers `249..254` on an ST base. Live view uses double-buffered MMIO handoff; names, icons, preview, photo output, and EXIF/MakerNote (`0xB020` / SR2 `0x7770`) are separate pipelines.
- **BK4 Settings & Battery-Removal Reload**: `Backup.bin` (2,390,264 B) holds two checksummed BK4 banks (AP writable `0x02cf` + CP protected calibration). Because warm standby/WBI retains runtime caches, file-level CP/resource updates require full power-off and **>= 1 minute battery removal** for a cold load.
- **Display / OSD / Resources**: `640x480` little-endian `RGBA4444` OSD rendered via GPE (Fill/BitBlit/A8 fonts), Format-7 LZ77 compressed `.uxc` banks (hardware `/dev/ldec`), and dual-gate LIRO frame submission (`0x02886047` semaphore + `0x02886044` ExternalOSDIF gate).
- **Input**: Raw codes -> `appFw+0x17951C0` hash table `0x5F64120` (1,120 `{raw, canonical}` entries, first-entry wins on duplicates) -> UIBIZ events. Buttons send `1 -> 0`; dials send single `±1024` deltas; MODE/still-movie-S&Q switches send discrete enum statuses.
- **Storage (Fsys / RM)**: Single physical SD slot with RM1/RM2 logical channels; reinsertion advances drive letters (`A: -> B: -> C:`). Still writes use `libmpr` + `Fsys_WriteDirectFileAsyncV2`; movie uses `Fsys_Write`/`Fsys_WriteAndFlush`.
- **USB DWC3 / Service Mode / Jiritsu**: Switches from MSC (`054C:0E8A`) to Senser service mode (`054C:0336`, DWC3 config 1 / iface 0 `class 0xff` / 4 Bulk EPs `02, 04, 81, 83`), performs 7-step 512 B auth (`1->8, 3->4, ..., 5->6`), binds AP property `00e70003`, and runs small (~10 KB) temporary root workers via `/tmp/jiritsu` (`nflasha6`) without replaying unknown-outcome writes.

---

## 5. Offline Verification Hierarchy

1. **Host C11 ASan/UBSan + `llvm-cov`** (`dev/offline_audit/check_native.sh`): proves memory safety, zero UB, and boundary behavior of pure state logic.
2. **Formal TLA+ model checking** (`dev/offline_audit/{Recovery,TrustWrite,Precapture}.tla` via `warpspec`/TLC): proves protocol invariants and crash/concurrency safety.
3. **Unicorn ARMv7-A / AArch64 ABI simulation & `Composition` byte ownership**: verifies real compiled machine code register/stack contracts and zero cross-feature overlap.
4. **Full official 2.01 offline packaging + optional `chocotan/a7c2-qemu`**: checks WBI invalidation, `e2fsck`, and AP UI/USB flows—while keeping offline emulation strictly separate from physical CMOS/ISP/NAND/thermal qualification.
