# Sony A7C II（ILCE-7CM2）硬件与双处理器固件架构参考

[开发说明](development.md) · [预拍摄技术文档](precapture.md) · [English](../en/hardware-architecture.md)

本文档汇总 Sony A7C II（ILCE-7CM2，官方固件 `2.01 ALLLANG`）的硬件组成、异构双处理器拓扑、闪存分区、启动与模块依赖、跨核 IPC、核心子系统（显示、输入、配置、存储、USB 服务模式、成像管线）以及离线验证方法论，作为本仓库长期维护与新功能开发的领域知识参考。

> **资料来源与边界**：本文档综合了本仓库实证代码、`SONY-FW/a7c2-re`、`YuuLuo/a7c2-service-preload` 及 `chocotan/a7c2-qemu` 的公开逆向与仿真研究记录。文中涉及的偏移与行为均限定于 **ILCE-7CM2 固件 2.01**；仿真接口地址与实体 ASIC 寄存器之间已作明确区分。

---

## 1. 异构双处理器整机架构

A7C II 采用经典的索尼 **AP + CP 异构双处理器**设计，共享外部 DRAM 与内部闪存，通过专用核间队列（UIPC）与 DMM 物理内存池协同工作：

```text
+-------------------------------------------------------------------------+
|                   Sony ILCE-7CM2 (BIONZ XR 平台, FW 2.01)               |
+------------------------------------+------------------------------------+
|  AP (Application Processor)        |  CP (Co-Processor / Imaging RTOS)  |
|  - 架构: AArch64 (Cortex-A35 类)   |  - 架构: ARMv7-A 4核 Cortex-A9 SMP  |
|  - 系统: 定制 Linux + glibc 2.25   |  - 系统: SOLID / 实时操作系统       |
|  - 核心镜像:                       |  - 核心镜像:                       |
|      /usr/bin/bootin.elf, im.elf   |      /cp/cpapp-b.bin (18,090,880B) |
|      /usr/lib/appFw.so (~99.96MB)  |  - 职责:                           |
|      av-cam.bin (内核态成像协同)    |      33MP CMOS 读出与快门时序      |
|  - 职责:                           |      ISP 色彩管线 (Gamma/CC1/LUT)  |
|      MENU/HUD/OSD (640x480)        |      AWB、CAPCON 连拍/预拍调度     |
|      按键/拨轮、BK4 设置管理       |      RAW/JPEG 编码控制与 EXIF 写入 |
|      SD Fsys/RM、USB DWC3/Wi-Fi    |                                    |
+------------------+-----------------+-----------------+------------------+
                   |                                   |
                   +==== UIPC 队列 (/dev/uipc) ========+
                   +==== DMM 共享 DRAM 池 (dmm.ko) ====+
                   +==== NAND Flash (nflasha* / cnflasha*) ====+
```

### 1.1 三套核心地址坐标（逆向与打补丁首要防错点）

不同镜像使用完全不同的地址换算规则，**严禁混用**：

| 镜像 | 架构 | 坐标换算规则 | 常见陷阱 |
| --- | --- | --- | --- |
| `lib/appFw.so` | AArch64 ELF | **必须按 ELF `PT_LOAD` 段表逐段换算**：<br>- `PT_LOAD #0`（RX）：`off=0x0, VA=0x0, filesz=0x51A6CFF`（`VA == off`）<br>- `PT_LOAD #1`（RW）：`off=0x51A7718, VA=0x51B7718`（**`VA = off + 0x10000`**） | 把第二段 VA 当文件偏移使用会错位 `0x10000` 字节；扩展 `PT_LOAD #0` 代码尾隙（`0x51A6D00..0x51A7718`，2,584 B）时必须同步更新 `0x60`（`p_filesz`）与 `0x68`（`p_memsz`）。 |
| `cpapp-b.bin` | ARMv7-A Thumb-2 | **`VA = file_offset + 0x00108000`**<br>文件头段表位于 `0x20124..0x2016C`；标准 `.text` 起始 `0x00128000` | ARM Thumb-2 `b.w`/`bl` 范围仅 `±16 MiB`；跳入高址 `A7_FIXED`（`0x02700000+`）必须走低址 8 字节跳板或 32 位函数指针表。 |
| `av-cam.bin` | AArch64 | `VA = 0xFFFFFFC001000000 + raw_offset` | 属于内核态/底层成像协同模块，与用户态 `appFw.so` 地址无关。 |

---

## 2. 固件容器、闪存分区与启动链

### 2.1 官方更新包结构（`BODYDATA.DAT`）

```text
BODYDATA.DAT (1,139,929,560 B, 官方 2.01 SHA256: eb4943e6...0e1e31)
 └─ Sony DAT 容器 (fwtool.sony.dat)
     └─ 加密 FDAT (CXD90057_k8 加密 -> 明文 1,135,475,712 B)
         ├─ FDAT 头 (model=0x20030014, version=2.01, region=0 ALLLANG)
         └─ TAR 归档 (offset 0x132200)
             ├─ 0110_backup/SYSIPSX-DSLR/PP/*.bin  (12 份区域默认 BK4 配置)
             ├─ 0700_part_image/dev/nflasha*       (各分区原始镜像)
             └─ 0701_part_image_sum/part_image.sum (各分区 CRC32 与字节长度清单)
```

### 2.2 关键闪存分区与用途

| 分区 / 挂载点 | 文件系统 | 典型大小 | 存放内容与修改注意点 |
| --- | --- | ---: | --- |
| `nflasha1` | FAT12 + SquashFS | 25,100,288 B | **Updater 分区**：系统更新器、4 份 RSA 验签库、官方公钥、`dat2/dat3/dat4` 版本标识与 `p1chksum`。首次授信仅替换 5 个既有压缩片段内的公钥与验签库，不改文件长度与分配布局，最后写 `p1chksum`。 |
| `nflasha5` | 原始休眠镜像 | 267,171,648 B | **WBI（Warm Boot Image）快速开机快照**：开机若魔数为 `WBI2` 则直接恢复旧内存镜像，跳过冷加载。修改 `appFw.so`/`cpapp-b.bin` 后，必须将第 3 字节改为 `WBI3`（`firmwarewbi.py`）使其失效，迫使机身冷启动重载新程序。 |
| `nflasha6` | VFAT | — | **Jiritsu 服务挂载区**：服务模式下由 `libJiritsu.so` 挂载至 `/tmp/jiritsu`，用于临时调试/维护。 |
| `nflasha7` | ext2 / rootfs | — | Linux 根文件系统（`/sbin/init2`、内核模块、启动脚本）。 |
| `nflasha8` (`/cp`) | FAT | — | **CP 镜像分区**：存放 `cpapp-b.bin`（18,090,880 B）。 |
| `nflasha15` (`/usr`) | ext2 | — | **AP 用户态分区**：`/lib/appFw.so`、`/usr/bin/a7c2-api`、`/share/app/*.uxc`（文字/图标/竖屏资源）、`/share/screenreader/`（无障碍语音）、`/share/avsystemsound/`（快门音效）。 |
| `cnflasha2` (`/setting`) | 小容量 VFAT | 极小 | **持久配置区**：`Backup.bin`、`sen/smode`、`updater/firmware-version.dat4` 及机内工具临时撤销日志（必须及时清理撤销文件，否则耗尽分区会导致后续写入失败）。 |

### 2.3 AP 内核模块加载依赖序

来自原 `initrc/insmod_drv2` 与 `chocotan/a7c2-qemu` 的实证依赖链（顺序不可颠倒）：

1. **IPC 底座**：`devno.ko` → `osal_utm.ko` → `osal_uipc.ko`（暴露 `/dev/uipc`）
2. **定时与配置**：`utimer.ko` → `backup.ko`（加载 `/setting/Backup.bin`）→ `stream.ko` → `stream2.ko`
3. **日志与共享内存**：`osal_ulogio.ko` → `dmm.ko`（加载 `DmmCfg.bin`）→ `grm_ma.ko`
4. **电源与时间**：`upm.ko` → `udate.ko`（日期服务未初始化会导致确认页断言失败）
5. **主应用**：`/usr/bin/bootin.elf` 拉起相机主进程 `im.elf`（动态加载 `lib/appFw.so`）

> **跨编译 ABI 注意**：机身 Linux 使用 **Sony glibc 2.25**。宿主机新编译器默认生成的 ARM64 outline atomics 或 C23/新 `fstat` 符号在机内不存在，编译运行在 AP 侧的 C 工具需关闭 outline atomics（`-mno-outline-atomics`）并避开新 glibc 符号（或完全静态链接）。

---

## 3. CP 内存管理与 `A7_FIXED` 扩展机制

CP（4 核 Cortex-A9）启动时按只读区域表（`0x00EB7D90`，原生 19 条记录）建立内存映射：
- 第 4 条：`SOLID` 主内存区 `[0x00128000, +0x029D8000)`（止于 `0x02B00000`）。
- 第 5 条：`STACK` 边界起始于 `0x02B00000`（`0x900000` B），且 4 核 × 6 CPU 模式的栈表位于 `cp[0x20004..]`。
- CP 启动桩（`0x001083A0` 拷贝阶段、`0x00108520` 映射阶段）支持可选映射表（`0x006314C0`）。

`a7c2-tools` 在不改动 `SOLID` 物理所有权、不侵入 `STACK` 的前提下，在 `SOLID` 顶部划出 4 MiB 命名子视图 **`A7_FIXED` (`0x02700000..0x02B00000`)**（`src/looks/looktool/fixedregion.py`）：

| 虚拟区间 | 容量 | 权限 | 用途与启动行为 |
| --- | ---: | --- | --- |
| `0x02700000..0x02880000` | 1.5 MiB | RX | 代码区：单核早启动从 `cp[0xA400..0x20000]`（89 KiB）复制。当前承载 `fixed_looks`（`+0x0000`）与 `precapture`（`+0x1000`）。 |
| `0x02880000..0x02A80000` | 2 MiB | RW/XN | 状态区：单核早启动先全量清零，再按需拷入小块 `state_init`（如预拍摄 64 B 初始 `pc_ctx_t`）。 |
| `0x02A80000..0x02B00000` | 512 KiB | RW/XN | 数据区：单核早启动从 `cp[0x1103000..]`（RAM/NOR 统一判断 `0x03E42000`）复制外观曲线与 3D LUT 数据。 |

---

## 4. 核心硬件子系统原理

### 4.1 核间通信（UIPC）与成像控制链

AP 与 CP 通过 `/dev/uipc` 传递定长二进制消息（通过 32 位队列/目标 ID 路由）：
- **AP → CP 主控制通道**：目标 `0x90030001`，例如 EE 成像控制（`0x3003`）、镜头/曝光初始化（`0x4073`）、预拍摄设置与开关（`0x4172` / `0x4173`）。回复包固定在偏移 `+8` 返回状态字，`0xF000` 为成功，`0xF001` 为拒绝。
- **CP → AP 状态推送**：如 `0x80020002` 上的 `0x2040`（1,748 B，由 CP 侧 76 条 getter 按 generation 拼装，承载光圈 `F×100`、快门分数、ISO 枚举等）。
- **CP 内部 CAPCON 事件队列**：目标 `0x900302D9`，事件码 `0x8206` 驱动捕获控制器状态转换。
- **重要原则（来自 `a7c2-qemu` 经验）**：IPC 返回 `0` 或 `0xF000` 只证明**控制消息已接收/提交**，绝不等同于像素帧已产出、编码器已消费或文件已落盘。

### 4.2 色彩管线与创意外观（ISP）

1. **四阶段色管**：CP 侧对照片与实时取景依次经过 **128 节点单调 Gamma 曲线 → 颜色矩阵（27 项）与 CC1 色度参数（24/8 项）→ 5×9×9 signed7 残差 3D LUT 网格**。
2. **自定义槽位映射**：AP 侧 `appFw+0x35287F0` 将 6 个自定义槽位（选择器 `10..15`）映射为内部 ISP 枚举 `249..254`，底色固定为 `ST` 以保留原厂 8 项微调参数。
3. **预览双缓冲确认**：实时取景（EVF/LCD）存在双缓冲生成端与 MMIO 上传消费者，快速切换外观或高刷新率下若未正确清零原生计数器状态机（`ctx+0x27` / `desc+0x28`）或丢失双帧确认，会出现预览定格或取景横线。
4. **元数据与回放分离**：菜单名称（68 份语言资源）、图标（4 套横/竖大/小 `.uxc` 图像库）、实时预览、成片渲染和照片 EXIF/MakerNote（`0xB020` / SR2 `0x7770`）是**彼此独立**的通路，修改其一不自动覆盖其余路径。

### 4.3 配置持久化（BK4 双 Bank）与为何需要取电池冷启动

- `/setting/Backup.bin` 固定 **2,390,264 B**，包含两套独立校验和的 `BK4` bank（bank0 负责 AP 属性如可写组 `0x02cf`，bank1 负责 CP 属性含受保护校准单元）。
- **内存值与持久值分离**：运行中的 AP/CP 持有缓存拷贝，正常关机（电源 OFF）时若存在有效 WBI 快照，下次开机不会重新从 `/cp/cpapp-b.bin` 冷加载 CP RAM，也不会重建已缓存的外观标题/图标。
- **冷启动要求**：通过 USB/Wi-Fi 修改持久文件后，必须等存取灯灭、关机、拔线并**取下电池 ≥ 1 分钟**，彻底掉电清空热保留状态，促使下次开机完整冷加载。

### 4.4 显示（OSD/GPE）与压缩资源

- **OSD 分辨率与像素**：原生 OSD 画布为 `640×480`、小端 16 位 `RGBA4444`（每帧 614,400 B）。
- **图形引擎（GPE）**：处理 Fill、BitBlit（144 B 参数块，回调位于 `+0x80`）、RGBA4444 sprite 与 A8 字体着色（如中文字体 `MYingHeiC-GB18030-SJ_wIcon.ltt`）。
- **资源压缩**：菜单背景、图标和竖屏面板存放在 `/share/app/image_*_IPSX.uxc` 中，采用 Sony Format-7 LZ77 压缩（实机由 `/dev/ldec` 硬件解码）。
- **帧提交双闸门**：`notifyDraw → drawFramebuffer → CmdGpeFlush → 交换缓冲`，经由 LIRO 边界与两把独立闸门（信号量 `0x02886047` 与 ExternalOSDIF gate `0x02886044`）同步提交。

### 4.5 输入子系统（按键与拨轮）

- **三层转换**：硬件/驱动发送 **raw 键码** → `appFw+0x17951C0` 查询哈希表 `0x5F64120`（1,120 对 `{raw, canonical}`，含 3 个重复 raw，原生逻辑保留首项）→ 转为 **UIBIZ 规范码** → 分发业务事件。
- **常见键码参考**（十六进制 `raw -> UIBIZ`）：`MENU` `0x1ab -> 0x13`、`ENTER` `0x1ac -> 0x14`、`AF-ON` `0x0f000004 -> 0x2d7`、`半按` `0x1f1 -> 0x1d`、`全按` `0xa7 -> 0xf`、`REC` `0x1f0 -> 0x1c`。
- **事件语义**：普通键为按下(`1`)→释放(`0`)；拨轮为单发增量（左 `-1024 / 0xfffffc00`，右 `+1024 / 0x400`，无释放事件）；MODE 拨盘与照片/录像/S&Q 三档开关为单发离散枚举值（如 `AUTO=1, P=3, S=4, A=5, M=6`）。

### 4.6 存储与文件系统（Fsys / RM）

- A7C II 仅有一个物理 SD 卡槽，但媒体管理器（RM）使用 RM1/RM2 逻辑通知通道。同一张卡拔出再插入时，原厂 Fsys 会顺序分配新逻辑盘符（`A: → B: → C:`）。
- 相机初始化数据库约占用 `0x939000` B（`PRIVATE/DATABASE/DATABASE.BIN` 约 9.67 MB + `MEDIAPRO.XML`）。
- **写盘分离**：静态照片由 `libmpr` 经 `Fsys_WriteDirectFileAsyncV2` 异步写入 `DCIM/100MSDCF/DSC0xxxx.JPG`；视频走独立的 `Fsys_Write` / `Fsys_WriteAndFlush` 通路。

### 4.7 USB 设备端（DWC3）、服务模式与 Jiritsu 执行链

- **双 USB 身份**：
  1. 普通海量存储（MSC）：`054C:0E8A`（`ILCE-7CM2`）。
  2. 服务模式（Senser）：`054C:0336`（`Sony USB Device`），使用 DWC3 设备控制器，配置 1 / 接口 0（`class 0xff`），暴露 4 个 Bulk 端点（`02, 04, 81, 83`）。
- **认证与绑定**：执行 Start Senser 后进行 7 步 512 B 认证交换（`1→8, 3→4, 1→8, 3→4, 1→8, 3→4, 5→6`，末字节为 `1`），随后绑定 AP 属性 `00e70003`（传统十六进制文本序列号摘要，**不能**用 HASP 哈希替代）。
- **临时维护执行**：服务模式通过挂载 `/dev/nflasha6` 到 `/tmp/jiritsu` 并利用原生 `libJiritsu.so` `dlopen` 入口获得临时 root 执行能力。根据 `a7c2-qemu` DWC3 实证，大体积 Bulk OUT 上传易触及 TRB 边界超时，因此临时 worker 必须保持极精简（~10 KB 级），并在执行完毕后严格执行清理与中和，且**任何结果不明或断连写入都必须停机而非重放**。

---

## 5. 离线研发与验证金字塔（维护规范）

在没有真机或上机前的开发阶段，应按成本与可信度从低到高分层验证，**严禁将低层通过等价为真机验收**：

1. **第 1 层 · 主机 C11 内存与未定义行为审计（最快）**
   - 将纯状态机、边界检查、算术与原子操作抽离为无 libc 的 C11 模块，用 `-std=c11 -Wall -Wextra -Werror -Wconversion -Wshadow -fsanitize=address,undefined` + `llvm-cov` 验证（见 `dev/offline_audit/check_native.sh`）。
2. **第 2 层 · 协议与事务状态机形式化模型（防竞态与掉电残留）**
   - 对跨核 IPC、分区写入、恢复与事务状态机编写 TLA+ 规约并用 `warpspec` / TLC 穷举（见 `dev/offline_audit/{Recovery,TrustWrite,Precapture}.tla`）。
3. **第 3 层 · 指令级 ABI 与字节归属仿真（防寄存器破坏与补丁冲突）**
   - 用 Unicorn 对真实编译出的 ARMv7-A Thumb-2 / AArch64 二进制校验 callee-saved 寄存器、栈平衡、分支目标与跳板（见 `dev/desktop/test_precapture_native.py`、`verify_fixed_looks_native.py`）；用 `Composition` 强制校验全固件单字节所有权无重叠。
4. **第 4 层 · 整机离线构建与可选 QEMU 系统引导**
   - 基于官方 2.01 `BODYDATA.DAT` 跑完整打包、`WBI2 -> WBI3` 审计、`e2fsck` 及解密回读；涉及 AP 菜单/UI/USB 交互时，可借助 `chocotan/a7c2-qemu` 在隔离 Linux VM 中复现原厂界面。但需牢记：**QEMU 仿真仍不覆盖物理 CMOS、硬件 ISP、硬件编码器、真实 NAND 耐久与真机热/供电时序**。
