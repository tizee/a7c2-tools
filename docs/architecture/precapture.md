# 预拍摄（Pre-Capture）架构与实现技术文档

[首页](../../README.md) · [开发说明](../development.md) · [硬件架构参考](hardware.md)

本文档记录 Sony A7C II（ILCE-7CM2，固件 2.01）在本仓库中预拍摄功能的系统设计、内存布局、状态机契约、构建链与离线验证方法，供后续功能维护与审查使用。

> **状态与安全边界**：本实现已完成主机 C11 ASan/UBSan、TLA+ 形式化模型校验、Unicorn ARMv7-A/AArch64 指令级 ABI 仿真以及基于官方 2.01 `BODYDATA.DAT` 的端到端离线构建与 `e2fsck`/WBI 校验。**上述离线证据不代表实机冷启动、长期连续半按热稳定或所有镜头/存储卡/拍摄模式已通过真机验收。**

---

## 1. 设计原理：官方软件锁能力（SSOT）与 A7C II 硬件适配

预拍摄（Pre-Capture）是纯静态照片连拍功能：按住触发键期间相机以电子快门在机身 DRAM 中循环缓存最近一段时间的画面，全按快门时连同按下前的缓存帧一并写入存储卡；松开触发键则直接丢弃缓存。

### 1.1 事实来源（SSOT）：官方 2.01 固件中已内置但被软件锁定的能力

对官方 ILCE-7CM2 2.01 `appFw.so` 与 `cpapp-b.bin` 的静态反汇编证明，预拍摄菜单入口、IPC 调用点、CAPCON 触发分支与预缓存队列骨架在原厂镜像中已经存在，仅通过软件门控与空桩（stub）关闭：

| 层次 | 官方 2.01 固件内置能力（SSOT） | 原厂锁定方式 | 本仓库解锁手段 |
| --- | --- | --- | --- |
| **AP 菜单与模型（`appFw.so`）** | 原生「预拍摄设置」菜单项（主开关开/关、20 档 `5ms–1000ms` 时间表、AP 设置 `0x5CA` 保存的 3 值触发模式 `0/1/2`）。实机（2026-12-21）：菜单位于「拍摄 → 拍摄模式」，**只显示主开关**，时间和触发项不显示，用户只能使用半按触发；仅在连拍（任一档）且电子快门时可以开启；3.17 实测四档都能预拍，每档按自己的速度（Lo 333ms），且都不黑屏 | 3 处可用性门控（`0x01BCFC34` / `6C` / `A4`）与 4 处 `.data` 菜单可见性标志（`0x059D4146`、`0x05A40EF2`、`0x05A40FAA`、`0x05A7895C` 为 `0x00`） | 门控改写为 `mov w20, wzr`、4 处可见性标志改为 `0x01`，直接呈现原厂菜单，不自绘 UI |
| **AP → CP IPC 入口（`appFw.so`）** | 原生设置同步（`0x4172`，RPC `0x12b` `0x034D00B0`）与开关控制（`0x4173`，RPC `0x12c` `0x034D00F0`）调用点 | `0x0352D564` / `0x0352D56C` 被替换为 `str wzr, [x1]; ret` 空桩 | 在 `PT_LOAD #0` 尾隙（`0x051A6D00+`）植入 `bridge_setting` / `bridge_shooting`：`bridge_setting` 统一将菜单值 `0` 归一为 `1`（避免直接 RPC `0x12b` 残留 `staged_trigger=0x40`），`bridge_shooting` 开启时同步归一化菜单并透传 `1`/`2`，关闭与模式退出不依赖 `0x5CA` |
| **CP 触发与队列引擎（`cpapp-b.bin`）** | CAPCON（`0x004B51D0..0x004B5340`）静态反汇编确证 `G+0xF1` 启用位 `0x01` 与三个互斥触发分支 `0x40`（独立多键位集合判断）、`0x10`、`0x20`（注：`0/1/2` 对应 Both / Half-press / AF-ON 的标签由上游 v0.2.0/v0.3.0 与原厂菜单顺序推断）；`0x00B15D99`（`timeshift_queue`）与 `capture_type == 2` 预缓存管线已存在 | IPC 函数指针表项（`0x010FC670` / `0x010FC684`）未接入，缺少 CAPCON 忙态重试、VDF/prequeue 分流与接收器配对收尾 | 挂载表项与低址跳板到共享 `A7_FIXED` 代码区，补齐 IPC/CAPCON 事务状态机、prequeue 分流与 5 态 VDF 生命周期 |
| **CP 预缓存静音守卫（`cpapp-b.bin`）** | 快门音分发入口 `0x0049B54E..0x0049B562`（20 B）已内置 `[frame+0x66E8]==2 && [frame+0x66EC]==-1 -> beq 0x0049B60E` 跳过发声分支 | 未锁死，但需防第三方补丁误破坏 | `firmwarefeatures.compose()` 构建期强制校验该 20 字节原样保留，允许预拍摄与电子/机械快门声音共存 |

### 1.2 面向 A7C II 硬件边界的定向适配

仅仅解除原厂软件锁并不足以安全运行：A7C II 在传感器连拍速度、缓冲容量、存储介质与第三方补丁共存上都有自身硬件与系统约束。本仓库的每一项额外调整均对应具体约束：

| A7C II 硬件／系统约束 | 仅解锁原厂开关的风险 | 本仓库适配实现 | 保持原厂语义的边界 |
| --- | --- | --- | --- |
| **非堆栈 33MP CMOS，电子连拍上限 10fps**（单帧 `100ms`） | 原厂 20 档表含 `5ms–1000ms`（10fps 下 `<100ms` 实际最多回溯约 1 帧）；上游曾把 `index 14` 从 `500ms` 暗改 `800ms`，增加缓存驻留与持续读出发热；菜单值 `0`（`0x41` 多键分支）尚无实机证据且出厂默认值未确认 | 恢复 `index 14 = 500ms` 真实档位（约 5 帧 @10fps）；`bridge_setting` 统一将菜单值 `0` 归一为 `1`（`0x10`），`bridge_shooting` 开启时透传 `1`（半按）与 `2`（AF-ON）并在菜单值为 `0` 时经 `native_ap_trigger_menu_setter` 归一为 `1`，关闭与模式退出不依赖 `0x5CA` | 不篡改原厂 20 档菜单表对应关系；用户选 `1`（半按）或 `2`（AF-ON）时不做覆写 |
| **单 UHS-II SD 卡槽 + 较小 CP RAW 缓冲池**（无 CFexpress Type A，未压缩 RAW 单帧体积大） | 选 `900ms`/`1000ms` 或长时间半按未压缩 RAW 易耗尽原生 RAW 池 `0x01A3F380`，导致停滚动、丢帧或卡死 | `pc_clamp_window_ms()` 将 CP 硬件窗口硬钳位在 **`800ms`**；`pc_should_discard_raw()` 按压缩/无损/未压缩 RAW 权重（`1/2/4`）预留 `2 × weight` 余量，不足时主动淘汰最老预缓存帧（带无符号防下溢） | 正常缓冲范围内不干预；淘汰时至少保留 1 帧，不破坏全按连拍余量 |
| **未出厂启用的跨核与生命周期缺口**（四核 Cortex-A9 SMP、模式切换、按键松开交错） | 切出照片模式（视频/S&Q）残留预拍状态引发花屏/死锁；全按后松键顺序不同导致接收器漏停、下一轮误存；半按红灯常亮；阶段 4/6 与句柄重分配跨核竞态 | `bridge_exit_still` 离开照片模式前强制关闭预拍；64 位原子 `pc_pair_*` 在离线单测与 Unicorn 中对 `0x11` / `0x21` / `0x41` 均会标记并消费配对状态（实机行为目前仅上游在 `0x11` 与 `0x21` 有过反馈，`0x41` 多键并发尚未实机验证）；`pc_is_precache_frame` 过滤预缓存红灯；带纪元 `EMPTY@epoch` 5 态 VDF 令牌与不可变 `pc_reply_t` 单点释放 | 仅作用于 `capture_type == 2` 预拍帧；普通照片与视频/S&Q 保持原生路径；VDF 门关闭回退保留上游阶段 4+6 原生完成语义 |
| **CP 静态区与现有自定义外观补丁共享有限空间** | 独立补丁直接占用 `0x01209000+`、扩展 CP `.data` 头或改写 8 处 WBI 字节，会与 `fixedbankcode` / FL2 / FL3 及单字节 WBI 失效规则硬冲突 | 全部代码与状态迁入共享 `A7_FIXED` 底座（`fixedarena.py` 统一分配代码槽、状态槽与低址跳板，启动拷贝桩按槽位地址动态生成）；WBI 统一走 `WBI2 -> WBI3` 单字节失效 | `Composition` 强制全固件单字节零重叠；每处 AP/CP 补丁均带预像校验与可验证 exact inverse |

---

## 2. 内存与地址布局（共享 `A7_FIXED` 底座）

上游独立研究补丁（`cjryrx/a7c2-precapture`）将 CP 代码放在 `0x00C2F480..0x00C2FF28`、运行时状态放在 `0x01209000..0x01209FE8` 并扩展 CP `.data` 段头，同时修改 8 处 `nflasha5`（WBI）字节。该布局与 `a7c2-tools` 的 `fixedbankcode`（`0x00C2F590..0x00C2FF70`）、FL2/FL3 曲线与 `ROOT_VA`（`0x01208B80..0x01209B44`）以及 `firmwarewbi.py` 单字节失效规则存在硬冲突。

本仓库通过抽离共享底座 `src/looks/looktool/fixedarena.py` 彻底解耦：

```text
CP 虚拟地址空间 (cpapp-b.bin, VA = file_offset + 0x00108000)
├── 0x00128000..0x00C2FFB0   原生 .text + 保留尾隙 (RETAINED_TEXT_LEN = 0xB07FB0)
│   ├── 0x00C2F590..0x00C2F5D8   fixed_looks 9×8B 低址跳板
│   ├── 0x00C2FD00..0x00C2FDA8   precapture 21×8B 低址跳板 (槽位上限 0xC2FD00..0xC2FEE0 = 480B)
│   ├── 0x00C2FEF0..0x00C2FEF8   fixed_looks PROFILE_CHANGE_VENEER
│   └── 0x00C2FF10..0x00C2FF18   fixed_looks CHECKER
├── 0x01208B80..0x01209B44   原属 FL2/FL3 曲线、NATIVE_TABLE、ROOT_VA（预拍摄零触碰）
└── A7_FIXED 4 MiB 独立保留区 (fixedregion.py 启动映射, 类型 3 命名子区)
    ├── 0x02700000..0x02880000  [RX, 1.5 MiB] 代码区 (文件源窗 cp[0xA400..0x20000] = 89 KiB)
    │   ├── 0x02700000..0x02701000  fixed_looks reader (~1,016 B)
    │   └── 0x02701000..0x02705000  precapture CP C11 + 极薄汇编桩 (16 KiB 槽位，由 fixedarena 注入链接基址)
    ├── 0x02880000..0x02A80000  [RW/XN, 2 MiB] 运行时状态区 (单核启动桩先清零再拷 64B state_init)
    │   ├── 0x02880000..0x02880040  pc_ctx_t (64 B, magic='CPB1', ready=1, default=500ms)
    │   ├── 0x02880040..0x02880FE0  pc_token_slot_t[500] (4,000 B, 64 位带 epoch 原子 VDF 令牌)
    │   ├── 0x02880FE0..0x02881000  pc_pair_state_t (32 B, 64 位原子接收器配对位图)
    │   └── 0x02881000..0x02881008  token_alloc_seq (4 B 单调分配纪元 + 4 B 对齐，总计 4,104 B / 8 KiB 槽位)
    └── 0x02A80000..0x02B00000  [RW/XN, 512 KiB] fixed_looks 外观数据区

AP 虚拟地址空间 (lib/appFw.so, PT_LOAD #0 file_offset == VA)
└── 0x051A6D00..0x051A7718   PT_LOAD #0 尾部零填充 (2,584 B 可用)
    └── 0x051A6D00..0x051A6F88   precapture AP C11 桥接 + exit 桩 (~648 B; p_filesz/p_memsz 按 8B 对齐扩展)
```

### 为什么需要低址跳板（Veneer）与类型化函数指针

1. **原厂代码 → `A7_FIXED`（21 个分支 hook）**：ARM Thumb-2 `b.w` / `bl` 立即跳转范围仅 `±16 MiB`，而 `0x0045xxxx..0x00B1xxxx` 到 `0x02701000` 跨越约 22–35 MiB。因此每个 hook 跳到 `0x00C2FD00+` 的 8 字节跳板 `ldr.w pc, [pc, #0]; .word target|1`，**不破坏 `lr`、`r0..r12` 或状态标志**。
2. **函数指针表 → `A7_FIXED`（3 处表项）**：`0x00E77B5C`、`0x010FC670`、`0x010FC684` 是完整 32 位指针，直接写入 `symbol_va | 1`，零跳板开销。
3. **`A7_FIXED` → 原厂 CP 函数**：`cp_hooks.c` 通过类型化函数指针（最低位为 1 的 Thumb VA）调用原生函数，编译器直接生成 `movw/movt + blx`，彻底消除 `ld.lld` 跨 16 MiB `R_ARM_CALL` 非 `STT_FUNC` 互操作告警。
4. **WBI 处理**：全部 AP 修改仅写入 `nflasha15` 内的 `appFw.so`，由 `firmwarewbi.py` 将 `nflasha5` 第 3 字节从 `WBI2` 改为 `WBI3` 令旧休眠快照失效，不再维护任何 `nflasha5` 副本补丁。

---

## 3. 端到端控制流与事务状态机

```text
AP (appFw.so, AArch64 Linux)                       CP (cpapp-b.bin, Cortex-A9 RTOS)
────────────────────────────                       ───────────────────────────────
[用户开关预拍 / 切档]
  ├─ bridge_setting (0x0352D564, RPC 0x12b)
  │    校验 time_idx(0..19) & trig(0..2)；trig==0 统一归一为 1（防止 CP 残留 staged_trigger=0x40）
  │    查原生表 (idx 14 = 500ms)
  │    ── IPC 0x4172 (16B) ──────────────────────▶ cp_setting (table 0x010FC670)
  │                                                  pc_apply_setting: 仅 IDLE 时暂存 staged_*
  ├─ bridge_shooting (0x0352D56C, RPC 0x12c)
  │    1. 加 model_lock 读当前模式（非照片档强制 want=0）与时间/触发菜单索引
  │    2. 仅当 want==1 时：若触发菜单为 0 先解锁调用 setter 归一为 1 再重读快照；校验仅允许 1 或 2 并经 bridge_setting 发 0x4172
  │       （want==0 关闭或模式退出时不读写 0x5CA、不发 0x4172）
  │    3. ── IPC 0x4173 (12B) ───────────────────▶ cp_fastoff (table 0x010FC684)
  │                                                  ├─ 若满足 fastoff 11 项空闲条件 -> 直回 0xF000
  │                                                  └─ 否则 pc_cp_shooting_entry:
  │                                                       IDLE -> QUEUED, 递增 gen
  │                                                       投递 0x8206 (TAG='PCBR') 到 CAPCON 0x900302D9
  │                                                           │
  │                                                           ▼
  │                                                  cp_event_entry (0x004B51D0)
  │                                                  ├─ 空闲: target -> active, QUEUED/DEFERRED -> APPLIED
  │                                                  │        写 G+0xF0/0xF1 硬件门控
  │                                                  │        ──▶ cp_event_done (0x004B55B4):
  │                                                  │             APPLIED -> IDLE, 回 AP 0xF000
  │                                                  └─ 忙碌:
  │                                                       ├─ DEFERRED + WAKE -> 丢弃(不占新环槽)
  │                                                       └─ 预留重试环槽 -> QUEUED -> DEFERRED (清 G+0xF1 bit0)
  │                                                           └─ worker_done / release_clear 空闲时发 WAKE 重入
  └─ bridge_exit_still (0x0338DB78)
       强制发 want=0 给 bridge_shooting，确认返回 0 后恢复 sp -= 0x850 继续原生退出
```

### 运行时抓拍与防泄漏钩子

- **`cp_prequeue_*`（`0x00481B52/66/76`）**：拦截 `capture_type == 2`（预缓存帧），改走原生 `timeshift_queue`（`0x00B15D99`），避免在半按阶段错误触发写卡通知或低分辨率别名冲突。
- **`cp_capture_done_token`（`0x00B15EA0`）+ `cp_pool_allocate_clear`（`0x00B0989C`）**：官方 2.01 逆向核对显示 `0x00B09858` 在池互斥锁内弹出空闲句柄（`0x00B0989C` 钩子位于解锁 `0x005F267C` 之前），`0x00B15EA0` 由多处 `tbb` 状态分发器（`0x00481D00..0x00485CF4` 等）尾调并经 `0x0050FF12` 向队列 `0x01A32AE0` 异步投递闭包。由于不能仅靠静态反汇编假设所有调用者严格单线程串行，本实现将全部 VDF 所有权决策收口至 `pc_core.c`（`pc_token_load`、`pc_vdf_step_stage4`、`pc_vdf_step_stage6`、`pc_token_commit`、`pc_token_clear`）：
  1. **防 ABA 带纪元空槽（`EMPTY@epoch`）**：每次 `cp_pool_allocate_clear` 在池锁内递增 `token_alloc_seq` 并写入 `(low32=0, high32=epoch)`；阶段 4/6 在读取 `handle->stage/frame` 前先快照 `snap_packed`，所有从空槽获取所有权的 CAS 都要求 `current == snap_packed`，从而在重分配发生于 CAS 前一刻时原子失败并直接跳过（`PC_VDF_ACT_SKIP`），杜绝旧帧污染新槽。
  2. **统一所有权与上游回退语义保真**：`cp_hooks.c` 仅读取一次 `stage` 与 4 字节对齐非空 `frame` 快照，不再重复读 `handle`；阶段 4 满足提前条件时经 `pc_vdf_step_stage4()` 原子执行 `EMPTY@epoch -> RESERVED`（仅阶段 6 发布 job）；若阶段 4 不满足提前条件（如 VDF gate 关闭）则仅做只读所有权与纪元校验，保持 `EMPTY@epoch` 不变并走原生完成，保留上游「阶段 4 与阶段 6 各自走一次原生完成」的语义；阶段 6 经 `pc_vdf_step_stage6()` 对 `READY -> CONSUMED`（跳过 VDF 发 job）、`RESERVED -> HANDOFF`（委托阶段 4 补发 job）、`EMPTY@epoch -> CONSUMED`（阻止迟到阶段 4 重复 VDF）；普通非预拍帧（`capture_type != 2`）不触碰令牌槽，保持原生行为。**有意差异说明**：若阶段 6 在被打断的阶段 4 回退事件执行前已抢先取得 `CONSUMED` 并完成原生 `finish + job`，随后恢复的阶段 4 回退回调会被有意丢弃（`finish=1, job=1, job@stage=[6]`），避免在阶段 6 已发布 job 之后再补跑一次 `finish`（上游在同样并发时序下会执行两次）。
- **`precache_exposure_filter`（`0x00B17422`）**：复用同一纯函数 `pc_is_precache_frame()` 抑制预缓存帧触发存取红灯。阶段 4 提前完成（`cp_capture_done_token`）也用这个函数判断。判断条件见下文「非 Hi+ 档位适配（E2）」。
- **`cp_capmode_fold`（`0x0047511C`）**：在拍摄开始处、紧挨原厂自己的 CapMode 折叠（`0x21 → 1`、`2 → 0x17`），对预拍请求（`ctx+0xD8F != 0`）把 Lo CapMode `0x1A` 改为 `1`，并在 CapMode 1 下把 Hi/Mid 速度码（0/1）改为 2。只改请求副本（`ctx+0x158`、`ctx+0x148`），CAM 保留用户选择。详见下文「非 Hi+ 档位适配」。
- **`cp_lo_interval`（`0x004A03E4`）/ `cp_lo_interval_alt`（`0x004A0436`）**：CapMode 1 两个连拍间隔分支中速度码 2 的入口。按用户实际选择的速度（CAM+0x128）分派：Hi/Mid 跳回原厂 Hi/Mid 分支；Lo 在第一个分支返回原厂 Lo 表 `0x0110F5E8` 的值（没有时 333ms），在第二个分支保持原厂 Lo 分支。只有预拍请求会走到速度码 2。详见下文「Lo 间隔行」「Hi/Mid 流畅显示实验」。
- **`raw_pressure_owner`（`0x00B11F46`）**：在 `native_cp_prune` 之后检查 RAW 池压力，防止未压缩 RAW 长时间半按把缓冲打爆。
- **`pair_mark` / `pair_stop_*` / `pair_fallback`（`0x00458AC4/E7C/EE2`, `0x00AE23DA`）**：用 64 位原子 CAS 维护 `(owner, bitmap[0..12])` 接收器配对状态，修复四核 SMP 并发竞争与松键后残余接收器泄漏。

### 预拍摄与电子快门声音的共存机制（原厂 `0x0049B54E..0x0049B562` 静音守卫）

根据 Sony 官方 Help Guide（[ILCE-1M2 Pre-Capture Settings](https://helpguide.sony.net/ilc/2440/v1/en/contents/231h_pre_capture.html)、[ILCE-1M2 Audio Signal(Shooting)](https://helpguide.sony.net/ilc/2440/v1/en/contents/0601B_audio_signals.html)、[ILCE-9M3 Pre-Capture Settings](https://helpguide.sony.net/ilc/2380/v1/en/contents/231h_pre_capture.html)），官方支持预拍摄的机身并未将预拍摄与电子快门声音（`Audio Signal(Shooting)`）设为互斥，而是由声音开关独立控制电子快门提示音。

对官方 A7C II 2.01 `cpapp-b.bin` 的快门音分发函数入口（`0x0049B538` 先执行 `ldr r4, [r0]` 取出与预拍摄相同的 `frame` 指针，随后文件偏移 `0x39354E..0x393562` / `VA 0x0049B54E..0x0049B562`，共 20 字节）反汇编确认，固件在 `tbb` 发声分派前已内置条件跳过分支：

```asm
0049B54E  movw  r0, #0x66E8     ; 加载 capture_type 字段偏移
0049B552  ldr   r0, [r4, r0]    ; 读取 [frame + 0x66E8] (capture_type)
0049B554  cmp   r0, #2          ; 是否为 type-2 预拍摄帧？
0049B556  bne   +8              ; 非预拍摄帧进入正常声音分发
0049B558  movw  r0, #0x66EC     ; 加载 [frame + 0x66EC] 偏移
0049B55C  ldr   r0, [r4, r0]
0049B55E  adds  r0, #1          ; 检查是否为 0xFFFFFFFF (-1)
0049B560  beq   0x0049B60E      ; 等于 -1 时直接返回，跳过发声
```

> **静态证据与推断边界**：上述反汇编确证 `[frame+0x66E8] == 2` 且 `[frame+0x66EC] == -1` 时直接跳过 `tbb` 声音分派；`[frame+0x66EC] == -1` 表示“半按预缓存未提交态”属于静态推断，全按记录期是否正常发声以及发声与连拍并发流畅度仍需实机验证。

`src/shutter_sound/candidate.py` 改写的 5 个窗口均位于 `0x393570` 或之后，与预拍摄补丁零字节重叠，且完整保留 `0x39354E..0x393562` 原厂守卫。`firmwarefeatures.compose()` 在每次启用预拍摄的构建末尾都会调用 `precapture.verify_sound_mute_guard()` 强制校验这 20 字节未被篡改。因此 CLI 与桌面 GUI 均允许「预拍摄 + 默认／电子／机械／双选快门自定义声音」同时构建。

---

## 4. 模块与代码索引

| 文件 | 职责 |
| --- | --- |
| `src/looks/looktool/fixedarena.py` | `A7_FIXED` 代码/状态槽位与低址跳板窗统一分配与合法性校验 |
| `src/precapture/native/pc_types.h` | 固定宽度 ABI 结构体、单位化常量、状态枚举与 14 条 `_Static_assert` |
| `src/precapture/native/pc_core.h`, `pc_core.c` | 无 libc 纯 C11 核心（状态机、500ms 表、800ms 钳位、RAW 压力、原子令牌与配对） |
| `src/precapture/native/cp_hooks.c`, `cp_stubs.S`, `cp_link.ld` | CP 侧钩子逻辑与极薄 ARM Thumb-2 ABI 适配桩（链接至 `0x02701000`） |
| `src/precapture/native/ap_bridge.c`, `ap_stubs.S`, `ap_link.ld` | AP 侧桥接与模式退出桩（链接至 `0x051A6D00`） |
| `src/precapture/build_native.py` | 版本无关 `zig cc` 交叉编译器封装（不锁定 Zig 版本，动态读 ELF `.symtab`） |
| `src/precapture/patch.py` | AP/CP 文件级预像校验补丁、跳板拼装、64 B `state_init` 与精确逆向自检 |
| `src/desktopapp/firmwarefeatures.py` | 组合依赖校验、预拍摄与声音/外观共存组合、`Composition` 单字节冲突检查 |
| `dev/offline_audit/test_precapture_core.c` | 宿主机 ASan+UBSan+`llvm-cov` C11 单元测试（由 `check_native.sh` 执行） |
| `dev/offline_audit/Precapture.tla`, `.cfg` | AP↔CP 协议、并发抢占与延迟/旧 generation 事件过滤的 TLA+ 模型（`warpspec` + `TLC`） |
| `dev/offline_audit/PrecaptureVdf.tla`, `.cfg` | 5 态 VDF 令牌生命周期与跨核阶段 4/6/重分配交错的独立 TLA+ 模型（`warpspec` + `TLC`） |
| `dev/desktop/test_precapture_native.py` | Unicorn ARMv7-A/AArch64 指令级执行、callee-saved 寄存器与栈平衡测试 |
| `dev/desktop/test_precapture_integration.py` | 共享 `A7_FIXED` 底座、独立/共存构建与逆向回退集成测试 |

---

## 5. 构建与离线验证命令

工具链要求：默认优先使用随环境内置的 `ziglang`（由 `uv.lock` 统一管理，确保 CLI、终端启动、Finder 启动与打包 `.app` 生成完全一致的固件字节），若未安装 `ziglang` 则回退至 `PATH` 中的 `zig`；开发者也可通过 `--zig` 或 `A7C2_ZIG` 显式覆盖编译器（代码不锁定具体版本号）。

```bash
# 1. C11 宿主机 ASan + UBSan + 覆盖率审计
bash dev/offline_audit/check_native.sh

# 2. TLA+ 状态机形式化验证（需 warpspec 或 TLC）
warpspec check dev/offline_audit/Precapture.tla dev/offline_audit/Precapture.cfg
warpspec check dev/offline_audit/PrecaptureVdf.tla dev/offline_audit/PrecaptureVdf.cfg

# 3. Unicorn ARM/ARM64 ABI 与集成测试
PYTHONPATH=src:src/looks:src/desktopapp .venv/bin/python -m pytest \
  dev/desktop/test_firmware_features.py \
  dev/desktop/test_fixed_bank_gamma.py \
  dev/desktop/test_precapture_native.py \
  dev/desktop/test_precapture_integration.py \
  dev/offline_audit -q

# 4. 生成包含预拍摄的离线候选固件（自动失效 WBI，可与快门声音、外观、竖屏、白平衡共存）
.venv/bin/python dev/firmware/build.py /path/to/official-2.01/BODYDATA.DAT \
  --output /tmp/a7c2-precapture-out --precapture --sound --vertical --whitebalance --ssh
```

### 已完成离线证据 vs 未完成实机验收

- **已验证（离线）**：
  - `pc_core.c` 在 `-std=c11 -Wall -Wextra -Werror -Wconversion -Wshadow -fsanitize=address,undefined` 下 100% 函数覆盖（31/31）、96.93% 行覆盖（442/456），包含 `PC_PENDING_CLAIMING` 生产者 CAS 互斥、不可变 `pc_reply_t` 单点释放快照与带分配纪元防 ABA 的统一 VDF 所有权核心。
  - `Precapture.tla`（11,273 生成状态、2,940 独立状态、深度 23）与 `PrecaptureVdf.tla`（34,651 生成状态、10,602 独立状态、深度 47，无合成回退守卫，覆盖 `FallbackPreservesStage6`、`Stage6EmptyEntersNative`、`EarlyJobOnlyAtStage6`、`EarlyAtMostOneFinish`、`NoStaleClaim`）在 `warpspec` 与 `TLC` 双引擎下 0 反例通过，并通过阶段 6 跳过空槽、回退写 `CONSUMED`、无纪元空槽 ABA、缺失 owner 守卫、旧 generation 事件及回包串号/重复释放等突变测试。
  - Unicorn 对实际编译产物、官方 2.01 `0x00B15EA4..0x00B15EB2` 原生 continuation 以及独立双栈双上下文抢占实验实测确认：`time_idx=14 -> 500ms`、触发菜单值 `0 -> 1` 归一而 `1/2` 原样透传（零覆写）、CP 接收器配对在离线仿真中覆盖 `0x11 / 0x21 / 0x41` 且拒绝无效态、950ms→800ms 钳位、`fastoff`、`raw_pressure_owner`、低址跳板 ABI、官方 VDF 虚调用 `this` 指针（`r0 == 0x010F5480` → 写 `0x010F5484`）、IPC 成功/失败抢占回包隔离、正常提前路径 `job@stage=[6]`、门关闭回退保留上游 `finish=2, job=2, job@stage=[4, 6]`、首次读槽后 / `device_state_getter` 前 / `vtbl+0x1C` 后 / `RESERVED` 内抢占均保持 `VDF=1, job=1`、CAS 前实时 `cp_pool_allocate_clear` 重分配零旧槽污染且新帧正常完成、普通非预拍帧保持原生路径，以及补丁内 `frame` 零越界读（`UC_HOOK_MEM_READ` 实测）。
  - 完整候选固件构建（`dev/firmware/build.py`，含 `e2fsck`、`WBI2 -> WBI3` 单字节审计与 `0x39354E..0x393562` 守卫校验）：通过独立预拍、预拍+外观+FL23、预拍+外观+FL23+竖屏+白平衡+默认声音（`--sound`）三组全量构建。
  - 生产组合矩阵测试（`firmwarefeatures.compose()`，不含 `e2fsck`）：通过独立预拍、预拍+外观+FL23、以及预拍+外观+FL23+竖屏+白平衡+电子与机械双选自定义声音（`selection='both'`），全部通过 `Composition` 零冲突检查、`fixedbankcode.inspect()`、`0x39354E..0x393562` 守卫校验、Python/C `pc_ctx_init()` 64 字节一致及代码槽 + 状态槽（含 Unicorn 启动桩）全链路重定位校验。
- **已验证（实机，2026-12-21，3.12）**：
  - 卡刷和冷启动正常。
  - 菜单位于「拍摄 → 拍摄模式 → 预拍摄设置」，只有开/关。
  - 必须同时满足连拍（Hi+、Hi、Mid、Lo 任一档）和电子快门才能开启；开启后退出菜单仍保持“开”，说明开启路径正常。
  - **故障**：Hi 档 + 电子快门 + JPEG 下可以打开预拍摄；半按快门时（没有全按）已经进入预拍，能听到随连拍节奏的机身内部哔哔声（Hi+ 半按时也有，Hi 节奏更慢），随后画面卡住花屏、HUD 全部消失，按键和电源开关都没有反应，存取灯持续闪烁，只能取出电池恢复。取电池后正常开机。说明开启路径在 Hi 档正常，故障发生在半按后的缓存路径。Lo 档（2026-12-22）刚半按就卡住，表现相同。E1（3.13）的结果见下文「非 Hi+ 档位适配」。以下结果只在 Hi+ 下成立。
  - 改回机械快门时自动变为“关”，没有异常，说明关闭路径正常。
  - AF-C 下只半按后松开不保存照片；半按后全按一次保存 5 张，与 500ms 窗口吻合。这是【推断】，还没有用计时方法确认这些照片包含全按之前的画面。
  - 触发方式不可设置，只能半按触发。“AF w/ Shutter”为“开”时，半按总会触发，所以 `0x5CA` 的实际值仍未确定。
- **已验证（实机，2026-12-22，3.14 = `aaeec71`，电子快门 + JPEG）**：
  - Hi+、Hi、Mid 半按后全按都能保存，没有卡死。
  - EXIF `SubSecDateTimeOriginal` 间隔：Hi+ 100ms（TIZ00039–46，3.13 上拍摄）、Hi 125ms（TIZ00047–51）、Mid 166ms（TIZ00052–56），与官方规格约 10 / 8 / 6 fps 一致。每档按自己的连拍速度缓存。
  - Hi 与 Mid 都保存 5 张：Hi 5 张跨度 499ms（窗口内最多 5 帧）；Mid 5 张跨度 664ms（窗口内最多 4 帧，另 1 帧拍于全按之后）。张数相同是巧合。
  - Sony `SequenceNumber`：Hi 保存的是第 10–14 张，Mid 是第 11–15 张，说明半按期间已拍了前面的帧，保存的是按时间窗口保留的尾部。这是保存照片包含全按前画面的直接证据；全按时刻没有记录，所以不能精确划分全按前后各几张。
  - Hi、Mid 半按时屏幕随每次拍摄黑屏闪烁，Hi+ 没有。原因是原厂显示设计：Hi+ 连拍时显示已拍画面而不是实时画面（ILCE-7CM2 帮助指南 Cont. Shooting：“The subject is not displayed in real-time on the monitor or viewfinder when shooting in [Continuous Shooting: Hi+] mode.”），Hi/Mid/Lo 显示实时画面，每次拍摄打断一次。
- **已验证（实机，2026-12-22，3.15 = `b2624d6`，电子快门 + JPEG）**：
  - Lo 开启预拍摄后不再卡死，半按后全按能保存，画面没有黑屏闪烁。
  - Lo 的 EXIF 间隔 108ms（TIZ00057–63，1/30s），与同样 1/30s 下的 Hi+（TIZ00064–69）相同，说明折叠后的 Lo 按 Hi+ 节奏拍摄。见下文「Lo 结论」。
- **已验证（实机，2026-12-22，3.16 = `57a8b16`，电子快门 + JPEG，均为 1/30s）**：
  - 四档预拍并保存正常，没有卡死。EXIF 间隔：Hi+ 108ms（TIZ00070–75，6 张）、Hi 125ms（TIZ00076–80，5 张）、Mid 166ms（TIZ00081–84，4 张）、**Lo 333/332ms（TIZ00085–87，3 张，SequenceNumber 12–14）**。Lo 3 张跨度 665ms，500ms 窗口内最多 2 张，另 1 张拍于全按后。
  - 显示：Hi+ 和 Lo 流畅；Hi、Mid 黑屏闪烁。这否定了 3.14 记录中“Hi/Mid/Lo 显示实时画面、每次拍摄打断一次”的解释，也否定了下文“空隙用于实时画面”的推断：Lo 的空隙最长却不闪烁。黑屏与间隔无关，由原厂对速度码 0（Hi）、1（Mid）的专门处理触发；关闭预拍摄时 Hi/Mid 连拍同样黑屏。
- **已验证（实机，2026-12-22，3.17 = `8ea0e02`，电子快门 + JPEG，均为 1/30s）**：
  - 四档预拍并保存正常，没有卡死，屏幕都不黑屏。EXIF 间隔：Hi+ 108ms（6 张）、Lo 333ms（3 张）、Hi 125ms（5 张）、Mid 166ms（4 张）。见下文「Hi/Mid 流畅显示」。
- **未验证（实机）**：Hi/Mid 去掉黑屏后长时间半按的发热；用计时方法精确确认全按前后的帧数、两种松键顺序、长时间半按发热/功耗、AF-ON 键是否触发（菜单不可设置）、门关闭场景成片、切到视频或 S&Q 的自动关闭、断电重启后的开关状态、RAW / RAW+JPEG / 压缩 RAW / 不同卡速与镜头组合，以及半按静音和全按时电子快门自定义声音的实机听感与并发流畅度。

### 非 Hi+ 档位适配（E2 + Lo 折叠 + Lo 间隔行：四档已实机验证）

**问题**：E2 之前的 21 处 CP 补丁点里，只有 2 处依赖帧字段判断：红灯过滤 `precache_exposure_filter`（`0x00B17422`）和阶段 4 提前完成 `cp_capture_done_token`（`0x00B15EA0`）。两处都调用 `pc_is_precache_frame()`。移植时这个判断照搬了上游在 Hi+ 下记录的帧字段快照（`+0x210`、`+0xBB4`、`+0x9ED`、`+0x5C10`、`+0x6078`、`+0x617C`）。不命中的帧走原生路径：原生 VDF 在阶段 4 执行 finish + job，CapMode 1 下保留帧在阶段 6 又执行一次。

**原生管线**（静态分析）：

- `0x00B106CA(handle, stage)` 写 `+0x20`，并按阶段描述表 `0x0110ECA4[stage]` 选该阶段的步骤表。阶段 4 选择函数 `0x004845AD`，阶段 6 选择函数 `0x00B13A75`。
- 阶段 6 的 11 张步骤表中，只有 idx 4–9 调用 VDF（`0x00B15EA0`）；idx 0–3、10 只做清理。阶段 6 选择函数按出队时计算的路线类型 `[[frame+0x5A9C]]` 选表：类型 4/6 → idx 4–7（调用 VDF），其他 → 清理表。
- 出队（`Timeshift_Deque 0x0047A418`）删除帧时写 `+0x6710 = 0`，保留帧写 `1`。随后 `0x0047A5C6` 调用分类函数 `0x00485D28` 重新计算路线，再进入阶段 6。CapMode（`+0x210`）为 1 或 0x21 的 type-2 帧：`(+0x617C & 7) != 0` → 路线 7；否则保留 → 类型 4/6（阶段 6 调用 VDF），删除 → 类型 8（清理）。其他 CapMode 的分支全部落到不调用 VDF 的清理表。
- CapMode 来自请求字段 `req+0x138`（帧初始化 `0x0047589A` 从 `0x01A3AB38` 复制）。AP `set_cap_mode`（`appFw.so 0x035463D8`）的连拍分支：`cont_shooting ≤ 2 → CapMode 1`，`== 3 → CapMode 0x1A`。按枚举名顺序（HI_PLUS、HI、MID、LOW）推断：**Hi+、Hi、Mid 为 CapMode 1，Lo 为 CapMode 0x1A**【推断，枚举值由名称顺序和速度码映射 `0x03519048`（0→3、1→0、2→1、3→2）佐证；3.14 上 Hi/Mid 被 CapMode 1 路线条件修复，与此一致】。档位速度码另由 `msg[9]` 传送，所以各档仍按自己的连拍速度采样（3.14 EXIF 间隔已证实）。

**结论**：“阶段 4 提前 finish、阶段 6 才发 job”只在保留帧的阶段 6 会再次调用 VDF 时成立，即 CapMode 1/0x21、type 2、`(+0x617C & 7) == 0`。与帧是否已提交（`+0x66EC`）无关。

**E1（3.13，已撤回）**：在快照之外加了“`+0x66EC == -1`（未提交帧）”分支。实机：Hi 半按不再卡死，但全按后硬卡死（需取电池）。原因：全按后的新帧带提交序号，两个分支都不命中，在阶段 4 和阶段 6 各执行一次原生 finish + job。Lo 半按后卡住、可关机：CapMode 0x1A 的阶段 6 从不调用 VDF，被推迟的 job 永远发不出。

**E2 修改**：`pc_is_precache_frame()` 改为单一原生路线条件：`stage == 4 && capture_type == 2 && CapMode ∈ {1, 0x21} && +0x5C10 == 0 && (+0x617C & 7) == 0`。

- 上游快照的每一项都蕴含其中一项（`+0x210 == 1`、`+0x5C10 == 0`、`(+0x617C & 0xBF) == 0`），所以 Hi+ 下原来命中的帧全部仍然命中。快照字段与 `+0x66EC` 不再读取。
- `SelectSequence_Timeshift`（`0x0048335C`）把 `+0x5C10 != 0` 的帧分到其他序列，所以预拍帧的 `+0x5C10` 总是 0。
- Lo（CapMode 0x1A）在 E2 下仍走原生路径（E1 之前的半按卡死状态），由下面的 Lo 折叠解决。

**Lo 折叠（方案 b，3.15 实机验证）**：新钩子 `cp_capmode_fold` 替换拍摄开始处的 `ldr.w r0, [r6, #0x158]`（`0x0047511C`），在预拍请求（`ctx+0xD8F != 0`）时把请求副本的 CapMode `0x1A` 改为 `1`，其他请求不变（`pc_request_cap_mode()`）。依据：

- 原厂把 0x1A 当作 CapMode 1 的变体：CP 按 CapMode 分支的 `0x00474130`、`0x0047476C`、帧数函数 `0x00476E1E` 中，1 与 0x1A 跳到同一分支；可用性检查 `0x004FEA38` 在 `0x00876ED8() == 0` 时直接把 0x1A 改成 1。
- 原厂已在同一位置按拍摄折叠 CapMode（`0x004750E8..0x00475146`：`0x21 → 1`、`2 → 0x17`），且只改请求副本，CAM（`0x0165A720+0x138`）保留原值。Lo 折叠沿用同一机制，不引入新状态；随每次拍摄求值，所以开关预拍不需要 AP 重发 CapMode。
- 判断预拍请求用 `ctx+0xD8F`：帧初始化 `0x004758AE` 正是据此把帧标成 type 2。折叠发生在 VDF 状态计算（`0x00475174 → 0x00B0D976`）和帧初始化复制 `0x01A3AB38` 之前，所以阶段 4/6 路线、VDF 状态（3）和帧级 CapMode 分支都按 CapMode 1 走。钩子与原厂折叠同受 `0x00B08868()`（`0x01B1DEA5`）门控，门控置位时两者都跳过。
- **实机结果（3.15）**：Lo 预拍不再卡死，能保存，画面流畅。但 EXIF 间隔是 108ms（TIZ00057–63，1/30s），与同样 1/30s 下的 Hi+ 完全相同（TIZ00064–69：108/107/108/108/107ms；Hi+ 在 1/400s 下为 100ms）。也就是说，CapMode 1 下速度码 2 没有 Lo 的节奏，按 Hi+ 的连续读出运行。折叠前“速度码单独传送，Lo 保持约 3 fps”的推断被实机否定。
- 速度码的消费者没有找到：请求副本由 `0x008DAD74` 整体复制 CAM（0xD64 字节），速度码在 `ctx+0x148`，捕获代码中没有直接读取它的地方；按 µs / 10µs / 100µs / VD 计数 / fps 扫描也没有 4 项速度表。`0x004812C4` 按 `[sl,#0x148]` 分支看似 Hi/Mid 专用设置，但 `sl` 是 `CapRsrc_VFX` 对象，`+0x148` 是 `vfxType`，已排除。

**Lo 结论（第一性原理）**：预拍需要“先缓存、保留后才完成”（阶段 6 才发 job），而 Lo 需要每帧之间约 333ms 的节奏。原厂固件里两者分属两条管线：

| 管线 | 档位 | 保留后才完成 | 节奏 |
| --- | --- | --- | --- |
| CapMode 1 | Hi+、Hi、Mid | 有（保留帧在阶段 6 再调用 VDF） | Hi、Mid 有自己的节奏；速度码 2 按 Hi+ 连续读出 |
| CapMode 0x1A | Lo | 无（阶段 4 即完成，阶段 6 不调用 VDF） | 约 333ms |

原厂没有一条管线同时具备两者。三次实机正好落在两边：3.12 在 0x1A 中先完成后删除 → 硬卡死；3.13 在 0x1A 中推迟完成 → 永远不完成、按键失效；3.15 改走 CapMode 1 → 能用，但按 Hi+ 节奏。（当时推断“流畅显示和节奏是同一件事”，已被 3.16 实机否定，见上文。）一度决定保留 3.15 行为（Lo + 预拍摄 ≈ Hi+）；继续静态分析后找到了节奏的具体位置，见下节。

**Lo 间隔行（L2，3.16 实机验证：Lo 333ms，画面流畅）**：连拍间隔由 `0x004A0264`（`CaptureUtilityCommon.cpp`）计算，结果写入 `frame+0x9C0`（ms；CapUtil 以 `Set IntervalTime = %d(us)` 打印其 1000 倍，传给图像处理器时标为 `int_cont=%dms`）。

- 先按 CapMode 查类别表 `0x00E76EFC`：CapMode 1 → 2，0x1A → 1（返回 0，原厂 Lo 的节奏另有来源）。
- 类别 2、连拍（`frame+0x5C08 == 0`）时按 `frame+0x54`（0..3）分支：0 → 字节表 `0x0110F5A8`，1 → 半字表 `0x0110F5C8`，**2 → 记录 `FATAL CaptureUtilityCommon.cpp:0x44f` 后返回 0**，3 → 字节表 `0x0110F588`。这与速度码 Hi=0、Mid=1、Lo=2、Hi+=3 完全对应：CapMode 1 唯独缺 Lo 行，折叠后的 Lo 拿到间隔 0，即连续读出，所以实测为 Hi+ 节奏。【`frame+0x54` 为速度码是由分支布局与实机结果吻合推断，未追到写入点】
- 同一函数的另一个分支（`0x004A0392`）对速度码 2 读取半字表 `0x0110F5E8`，说明原厂确有 Lo 间隔数据，只是没接到这一分支。
- 钩子 `cp_lo_interval` 替换速度码 2 分支开头（`0x004A03E4`，`movw r0, #0xce1c`），用同样的行列索引（r6、r5）读取 `0x0110F5E8`，有值就返回原厂值，没有则返回 333ms（规格约 3 fps，原厂 Lo 实测 333ms），然后回到 `0x004A0306`。原厂 Lo 用 CapMode 0x1A，不会走到这一行，所以不需要额外条件。
- 显示（推断已被否定）：曾根据 CapUtil 的 `NextCapExclusion_Start() AfterView`、`asynclv fd1st/fd2nd` 字符串推断“两帧之间的空隙用于显示实时画面，所以 Hi/Mid 黑屏，补齐后 Lo 也会黑屏”。3.16 实测 Lo（333ms）不黑屏，推断不成立。
- 离线：C 单测覆盖 `pc_lo_interval_ms()`；Unicorn 覆盖钩子返回原厂表值或 333ms、回到 `0x004A0306`，并保持 r1–r3、r5、r6 与栈平衡。

**其他机型对照**（2026-12 检索，引用厂商帮助/手册或评测）：多数厂商把预拍限制在电子快门的高速连拍：Nikon Z8/Z9 的 Pre-Release Capture 只在 High-Speed Frame Capture+（C15/C30/C60/C120，JPEG）中可用；Fujifilm 的 Pre-Shot ES 只在电子快门 + CH 下可用，CL 不可用；Canon EOS R6 Mark II 的预拍只在约 30fps 的 RAW 连拍模式（电子快门）中提供。Sony α9 III（全局快门，仅电子快门）和 α1 II 在“Cont. Shooting”任一档都可以预拍（α9 III 的 Lo 最高 5fps，可设）；OM System OM-1 的 ProCap 有 5/10/15/20fps 档。这些机型是为预拍设计的新平台；A7C II 原厂从未提供预拍，其 Lo 管线也没有为预拍准备“保留后才完成”的路径。
- 离线：C 单测覆盖 `pc_request_cap_mode()` 各分支；Unicorn 覆盖钩子桩在 0x1A + 预拍时写回 1、非预拍保持 0x1A、其他 CapMode 不变，并保持 r1–r3、r6 与栈平衡；官方 2.01 组合测试通过预像校验与 `Composition` 零冲突。

**证据边界**：离线检查覆盖路线条件各分支（C 单测）与 CapMode 1 下未提交和已提交帧都只 finish 一次、阶段 6 只发一次 job、CapMode 0x1A 与路线 7 走原生、红灯过滤同条件（Unicorn）。实机（3.14）：Hi+、Hi、Mid 在电子快门 + JPEG 短按测试中正常。RAW、长时间半按发热和复杂按键交错仍未测。

**Hi/Mid 流畅显示（H-M，3.17 实机验证）**：3.16 中 Hi+ 与 Lo（CapMode 1，速度码 2，间隔 108–333ms）都不黑屏，只有 Hi/Mid 黑屏，所以黑屏与间隔无关，推断由原厂对速度码 0/1 的专门处理触发（具体位置未找到：`CapRsrc_VFX` 的 `vfxType` 0/1 分支 `0x004811DC`/`0x00481444` 是候选，其来源未追到）。

- CAM+0x128（用户选择的速度码）没有直接读取点，只通过 `0x008DAD74` 整体复制进请求副本 `ctx+0x148`。所以拍摄期间读取速度码的代码都读请求副本，CAM 保留用户选择。
- 实验：预拍请求在 CapMode 1 下把请求副本的 Hi/Mid 速度码改为 2（`pc_request_speed_code()`），走 Lo 已验证流畅的路径；两个速度码 2 间隔入口再按 CAM+0x128 跳回原厂 Hi/Mid 分支（`pc_interval_row()`），间隔保持原厂 125/166ms。
- 依据范围：“CapMode 1 + 速度码 2”已在实机以 108ms（3.15）和 333ms（3.16）稳定运行，Hi/Mid 的间隔落在这一范围内。风险：速度码可能还有未知消费者（如 AF/AE 时序）。
- 实机（3.17 = `8ea0e02`，1/30s）：Hi+ 108ms（TIZ00103–108）、Lo 333ms（TIZ00109–111）、Hi 125ms（TIZ00112–116）、Mid 166ms（TIZ00117–120），四档预拍都不黑屏；关闭预拍摄时 Hi/Mid 连拍仍按原厂行为黑屏。说明黑屏由请求副本中的速度码 0/1 触发，间隔经 CAM+0x128 分派后保持原厂值。具体触发代码仍未定位（候选 `CapRsrc_VFX`）。
- 注意：Hi/Mid 预拍不再在两帧之间停顿，传感器持续读出，长时间半按的发热需要实测。

### 上游已知问题对照

上游 cjryrx v0.3.0 的 `docs/KNOWN_ISSUES.md` 列出了它的实机验证范围。本 fork 移植时没有逐条对照，漏掉了“其他连拍档未验证”等条目，导致实机在 Hi 档卡死。以后升级上游或修改预拍摄时，先更新这张表。

| 上游条目 | 上游状态 | 本 fork 状态 |
| --- | --- | --- |
| 实机结论只适用于上游的“研究组合”；“官方 2.01 输入路线”未在机身安装测试 | 未测 | 本 fork 基于官方 2.01 输入，上游的实机结论不能直接套用。本 fork 自己的实机结果见上文 |
| 电子快门 + Hi+ + 仅 JPEG / 仅未压缩 RAW：取消、保存、再次取消、红灯、回放 | 通过 | Hi+ 仅 JPEG 的取消和保存正常（计时确认未做）；RAW 未测 |
| **其他连拍档** | 未验证 | 3.17：四档正常（电子快门 + JPEG），间隔 108/125/166/333ms，预拍时都不黑屏。见上节 |
| 机械快门 | 未验证 | 原厂菜单不允许在机械快门下开启，改回机械快门会自动关闭 |
| RAW+JPEG、压缩／无损压缩 RAW | 未验证 | 未测 |
| 不同镜头／存储卡 | 未验证 | 未测 |
| 全部对焦设置 | 未验证 | 只测了 AF-C |
| 复杂按键交错 | 未验证 | 未测 |
| 800ms 是配置上限；不能用张数代替时间测量 | 限制 | 同样适用。记录时间在菜单中不可设置。3.14 实测 Hi 与 Mid 都保存 5 张，但 EXIF 间隔不同，印证张数不能代替时间 |
| 长时间缓存、发热、卡速压力、功耗 | 未测 | 未测 |
| 旧版切视频/S&Q 时花屏卡死；v0.3.0 修复研究基线的 Movie 元数据跳转（官方输入没有这处跳转） | 研究组合已修复 | 本 fork 走官方输入路线；切到视频/S&Q 的行为未实机测试 |
| 更早的屏幕／取景器（EVF/LCD）切换故障，触发条件未确认 | 未确认 | 未测。Lo 档半按卡死和它是否同类，未知 |
| 没有通用门控／恢复工具 | 限制 | 有 USB 版本准备和恢复包流程（见[固件更新原理](firmware-update.md)）；相机无法开机时没有工具 |

---

## 6. 致谢与许可边界

本模块针对 Sony ILCE-7CM2 2.01 原生预拍摄引擎与生命周期修复的逆向研究来源于 [cjryrx/a7c2-precapture](https://github.com/cjryrx/a7c2-precapture)（作者 **cjryrx**）。本仓库在其基础上进行了 `A7_FIXED` 内存重定位、C11 核心重构、SMP 原子加固、500ms 菜单档位恢复与组合安全门控，不暗示原作者认可，仅限非商业研究学习。
