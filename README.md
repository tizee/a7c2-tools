<p align="center"><img src="docs/assets/sony-cloud-logo.png" width="112" height="112" alt="A7C II Tools"></p>

# A7C II Tools (`tizee/a7c2-tools`)

适用于 **Sony A7C II（ILCE-7CM2，官方固件 2.01）** 的独立维护固件定制与桌面工具仓库，基于上游 [QAQLeonard/a7c2-tools](https://github.com/QAQLeonard/a7c2-tools)（`v3.11`）演进。支持本地卡刷固件生成、FL2／FL3、自定义创意外观（A7Look /2 与 LUT/DCP 转换）、快门声音、竖屏显示、自动白平衡优化、原厂功能恢复以及基于共享 `A7_FIXED` 底座的预拍摄（Pre-Capture）集成。

[开发说明](docs/development.md) · [硬件架构参考](docs/architecture/hardware.md) · [预拍摄技术文档](docs/architecture/precapture.md) · [固件更新原理](docs/architecture/firmware-update.md) · [更新日志](docs/changelog.md) · [来源与许可](docs/notices.md)

> [!WARNING]
>
> ### 使用前必读 · 风险与免责声明
>
> **本工具属于非官方独立研究，仅供学习与技术交流，与索尼无隶属、授权或背书关系。修改相机固件可能导致无法开机（变砖）、反复重启、拍摄或回放崩溃、功能异常、数据丢失或失去保修，且不保证恢复成功。**
>
> **离线测试、形式化验证、指令仿真及文件完整读回，均不代表实机启动安全、长时热稳定或全部拍摄模式已通过验证。遇到错误、断连或写入结果不明时，请立即停止操作并保留诊断，不要反复重试写入。**
>
> **严禁一切商用牟利行为**（收费代刷、倒卖工具、付费解锁、制作或售卖激活码／加密狗等）。项目原创代码适用 [PolyForm Noncommercial License 1.0.0](LICENSE)，第三方组件与研究来源保留各自许可，详见 [来源与许可与完整风险声明](docs/notices.md#风险告知与使用声明)。

---

## 与上游仓库（`QAQLeonard/a7c2-tools`）的区别

本仓库基于上游 [QAQLeonard/a7c2-tools](https://github.com/QAQLeonard/a7c2-tools)（`main@7d99d5e`，工具版本 3.11）fork 并独立维护，重点改进了**仓库体积、主机端写入与授信安全、共享 `A7_FIXED` 底座上的预拍摄集成、离线审计体系与单语言文档结构**：

| 维度 | 上游仓库（`QAQLeonard/a7c2-tools`） | 本仓库（`tizee/a7c2-tools`） |
| --- | --- | --- |
| **仓库体积与外部资产** | 将 18 张高清对比样张（`133.6 MiB`）、Windows 开源依赖源码包（`37.5 MiB`）与竖屏 `.uxc` 资源（`14.2 MiB`）直接提交在 Git 中，浅克隆约 `188.8 MiB`。 | 将大体积资产、默认六款 `.a7look` 与 ARM64 `dropbear` 移至 Release [`assets-v3.11`](https://github.com/tizee/a7c2-tools/releases/tag/assets-v3.11)（附 `SHA256SUMS.txt`），浅克隆降至约 `3.5 MiB`；新增 `./setup.sh` 自动准备 `.venv`（`uv` + Python 3.11）、链接 macOS 工具链并校验拉取外部资产。 |
| **预拍摄（Pre-Capture）与 `A7_FIXED` 底座** | `firmwarefeatures.py` 拒绝 `precapture=True`，`A7_FIXED` 仅硬编码服务于自定义外观，无预拍摄实现。 | 抽离共享底座 `src/looks/looktool/fixedarena.py` 统一管理 4 MiB CP 代码/状态与低址跳板；集成基于 [cjryrx/a7c2-precapture](https://github.com/cjryrx/a7c2-precapture) 逆向成果重构的 freestanding C11 预拍摄核心（`src/precapture/`）：支持半按快门（`0x11`）与 AF-ON（`0x21`）触发（未实测的菜单值 `0` / `0x41` 先归一为半按）、恢复 500ms 真实档位 + 800ms 上限、无下溢 RAW 池丢帧、64 位带纪元原子 SMP 状态、版本无关 `zig cc`（复用内置 `ziglang`）构建，并与快门声音（构建期强制校验原厂 `0x0049B54E..0x0049B562` 静音守卫）及桌面 GUI 选项完整共存。详见 [预拍摄技术文档](docs/architecture/precapture.md)。 |
| **固件构建事务安全** | 在目标输出目录内直接清理旧产物后再开始解码构建，中途失败可能破坏原有产物或同名目录文件。 | 在同文件系统独立暂存目录（`.a7c2-build-*`）构建，待签名与任务记录完成后再原子替换 `BODYDATA.DAT`；失败时完整保留原有文件。 |
| **首次授信与只读备份** | `refresh_trust_controls()` 在状态缺失/损坏时静默清空（fail-open），界面缺少断电核对按钮，未接入 `backup_current`，`trust_partition.c` 缺少 `_Static_assert` 与无符号回绕保护。 | 抽离纯函数状态机严格 fail-closed，恢复左侧「首次授信」只读断电核对按钮；加固 `trust_partition.c`（`_Static_assert`、防回绕、消除 `-Wsign-conversion` 告警）；「高级设置」接入可选只读项目备份。 |
| **离线审计与 `uv` 环境** | 仅有 `desktop-requirements.txt`，无 TLA+ 形式化模型与 C Sanitizer 检查。 | 新增 `pyproject.toml` / `uv.lock` 与 `dev/offline_audit/`：C11 ASan/UBSan + `llvm-cov`（`check_native.sh`）、`warpspec`/TLC 检验的 TLA+ 模型（`Recovery.tla`、`TrustWrite.tla`、`Precapture.tla`、`PrecaptureVdf.tla`）与 Unicorn ARMv7-A/AArch64 指令级 ABI 仿真。 |
| **文档与维护规范** | 维护中英双语 `README` 与 `docs/{en,zh-CN}/`，`AGENTS.md` 含上游私有工作区规则，README 含上游赞助二维码。 | 统一为单语言（简体中文）`README.md` 与扁平化 `docs/`，移除上游赞助图；新增 [硬件架构参考](docs/architecture/hardware.md) 与 [预拍摄技术文档](docs/architecture/precapture.md)，重写 `AGENTS.md` 对齐本 fork 规范。 |

---

## 支持的机型与前置材料

> [!IMPORTANT]
> **仅支持 Sony A7C II（ILCE-7CM2），官方固件 2.01。** 其他机型（初代 A7C、A7 IV、A7CR、A7R V、A6700、A7 V 等）均不兼容，请勿尝试。

- **官方固件来源**：生成安装或恢复固件需自行准备索尼官方 **ILCE-7CM2 2.01 `BODYDATA.DAT`**（本仓库不分发完整官方固件或机身备份）。
- **预拍摄编译依赖**：默认优先使用 `./setup.sh` 在 `.venv` 中安装的内置 `ziglang`（与打包桌面应用一致，确保构建产物确定性）；开发者也可用 `--zig` 或 `A7C2_ZIG` 覆盖其他 Zig 版本。

---

## 预拍摄（Pre-Capture）功能说明

本 fork 在共享 `A7_FIXED` 底座上独立整合了面向 A7C II 2.01 的预拍摄功能（逆向研究致谢 [cjryrx/a7c2-precapture](https://github.com/cjryrx/a7c2-precapture)），可在静态照片连拍模式下于半按快门期间预先在机身 DRAM 中循环缓存电子快门连拍帧，全按快门时连同按下前的缓存帧一并写入存储卡。

### 相机内菜单与行为约定

刷入包含预拍摄的固件后，相机原生菜单会显示 Sony 原厂的 **「预拍摄设置」**，无需第三方自绘菜单。以下为 3.12–3.14 上的实机结果（2026-12-21/22）：

- **菜单位置与内容**：`MENU → 拍摄 → 拍摄模式 → 预拍摄设置`。这一页**只有开／关一个选项**，没有记录时间和触发方式。
- **开启条件与可用档位**：驱动模式为连拍（Hi+、Hi、Mid、Lo 任一档），并且快门类型为电子快门时，原厂菜单允许打开。条件不满足时，进入该项只有“说明”和“返回”，不能选择。
  - **当前状态（3.17，2026-12-22，电子快门 + JPEG）：四档都能预拍并保存，没有卡死，每档按自己的速度缓存，屏幕都不黑屏。**
  - **Lo + 预拍摄**：实测 EXIF 间隔 333ms（约 3 fps），半按后全按保存 3 张（全按前最多缓存 2 张，另 1 张拍于全按后），画面流畅、没有黑屏闪烁。实现方式：预拍时 Lo 改走 Hi+/Hi/Mid 的管线（CapMode 1），并补齐这条管线连拍间隔表中原厂缺失的 Lo 行。关闭预拍摄时 Lo 不受影响。
  - **预拍时四档屏幕都流畅，不黑屏闪烁。** 关闭预拍摄时，Hi/Mid 连拍仍按原厂行为黑屏。原厂的黑屏由 Hi、Mid 这两个速度码的专门处理触发，与拍摄间隔无关（Lo 间隔最长却不闪烁）。预拍时本固件让 Hi/Mid 走 Lo 已验证流畅的路径，间隔仍用原厂 Hi/Mid 的值（实测 125/166ms 不变）。注意：去掉黑屏后传感器持续读出，长时间半按的发热尚未实测。
  - **每档按自己的连拍速度缓存**：实测 EXIF 拍摄时间间隔（1/30s）Hi+ 108ms、Hi 125ms、Mid 166ms、Lo 333ms（Hi+ 在 1/400s 下为 100ms）。缓存窗口按时间计算（默认 500ms），所以每档在窗口内最多缓存约 5–6 / 5 / 4 / 2 张，再加上按住快门期间拍到的张数。保存张数相同不代表速度相同。
  - 适配过程：3.12 只有 Hi+ 正常，Hi、Lo 半按即卡死；3.13（E1）Hi 全按后卡死、Lo 半按后卡住；3.14（E2）修复 Hi 和 Mid；3.15 让 Lo 改走 Hi+ 的管线（但按 Hi+ 节奏）；3.16 补齐 Lo 的间隔行，Lo 恢复约 3 fps；3.17 让 Hi/Mid 预拍不再黑屏。原理见 [预拍摄架构文档](docs/architecture/precapture.md)「非 Hi+ 档位适配」。
- **开关行为**：选“开”后退出菜单，仍保持“开”。改回机械快门时会自动变为“关”。切换到视频或 S&Q 时，由 `bridge_exit_still` 关闭。断电重启后开关状态是否保留，尚未确认。
- **触发方式：只能半按快门触发**。菜单中没有触发方式选项，用户无法设置。实测（AF-C）：只半按后松开，不保存照片；半按后全按一次，保存 5 张。
  - 代码中的触发值来自隐藏设置 `0x5CA`：值为 `0` 时归一为 `1`（半按），值为 `1`/`2` 时原样使用。
  - 当“AF w/ Shutter”为“开”时，无论触发方式设为什么，半按都会启动预拍（见 [Sony α1 II 帮助指南](https://helpguide.sony.net/ilc/2440/v1/en/contents/231h_pre_capture.html)）。所以 `0x5CA` 的实际值仍未确定，AF-ON 键是否也会触发预拍，没有测试。
- **记录时间**：菜单中不显示，无法设置，实际值来自隐藏设置。CP 侧硬限为 **`800ms`**。实测在 Hi+ 下半按后全按一次，保存 5 张，与 `500ms` 档位吻合。这是【推断】，没有用计时方法测量。
- **RAW 缓冲水位保护**：按压缩／无损／未压缩 RAW 权重监控原生内存池，余量不足时主动淘汰最老缓存帧。
- **与其他功能完整共存**：
  - 通过共享 `A7_FIXED` 代码/状态槽与低址跳板窗，与 **自定义创意外观（A7Look /2）、FL2／FL3、竖屏显示、自动白平衡优化、电子与机械快门自定义声音** 零字节冲突共存。
  - 构建期强制校验官方 CP `0x0049B54E..0x0049B562`（20 字节）原厂静音守卫完好保留（`capture_type == 2` 且 `[frame+0x66EC] == -1` 时跳过发声分派）。

### 如何构建包含预拍摄的固件

- **桌面 GUI**：启动 `.venv/bin/python desktop.py` → 进入 **「本地修改官方固件」**（或安装向导第 1 步）→ 在「固件功能」中确认 **「加入预拍摄（Hi+／Hi／Mid／Lo 四档连拍，半按快门触发，默认 500ms）」** 已勾选（默认勾选；不需要时可取消）。
- **命令行 CLI**：在 `dev/firmware/build.py` 中附加 `--precapture`（见下方示例）。CLI 不默认开启。

> [!NOTE]
> **验证范围**：在电子快门 + JPEG、四档连拍、短时半按下已实机验证，下列“仍待实机验收”的场景尚未测试。离线方面，本功能已完成宿主机 C11 ASan/UBSan（100% 函数覆盖）、`Precapture.tla` + `PrecaptureVdf.tla` 双引擎（`warpspec` + `TLC`）形式化验证与突变测试、Unicorn ARMv7-A/AArch64 官方 continuation 及双上下文抢占仿真、以及官方 2.01 离线固件构建与 `WBI2 -> WBI3` / `e2fsck` 审计。
>
> **已实机确认**（2026-12-21，3.12）：卡刷和冷启动正常；菜单开关和开启条件如上文所述；在 Hi+ 下，只半按后松开不误存，半按后全按保存 5 张；改回机械快门时自动关闭，没有异常。
>
> **已实机确认**（2026-12-22，3.14）：Hi+、Hi、Mid 在电子快门 + JPEG 下半按后全按都能保存，没有卡死。EXIF 显示保存的连拍从 Sony `SequenceNumber` 第 10（Hi）/ 第 11（Mid）张开始，说明半按期间已经拍了前面的帧，保存的是按时间窗口保留的尾部。这是保存照片包含全按前画面的直接证据，但全按时刻没有记录，所以不能精确划分全按前后各几张。
>
> **已实机确认**（2026-12-22，3.17）：四档开启预拍摄都能保存，没有卡死，屏幕都不黑屏；EXIF 间隔 Hi+ 108ms、Hi 125ms、Mid 166ms、Lo 333ms（均为 1/30s）。
>
> **仍待实机验收**：Hi/Mid 去掉黑屏后长时间半按的发热；用计时方法精确确认全按前后的帧数；两种松键顺序；RAW 下的表现；VDF 门关闭场景；半按预缓存期是否静音、全按连拍期快门音是否正常；连续半按的发热；切到视频或 S&Q 后是否自动关闭；断电重启后开关状态。上游已知问题的逐条对照见 [预拍摄技术文档](docs/architecture/precapture.md)“上游已知问题对照”。

---

## 快速开始

### 1. 初始化本地环境

```bash
git clone --depth=1 git@github.com:tizee/a7c2-tools.git
cd a7c2-tools
./setup.sh check      # 只读环境体检
./setup.sh            # 自动准备 .venv、工具链链接并下载校验外部资产
```

### 2. 启动桌面应用

```bash
.venv/bin/python desktop.py
```

桌面应用覆盖安装向导（生成固件、首次授信、写入刷前配置与手动卡刷）、FL2／FL3、自定义创意外观（默认 6 款 NC／CC／NN／AS／RP／RN 或自选 `.a7look`）、LUT/DCP 转换、Lightroom 插件、快门声音、竖屏显示与恢复原厂功能。

> **冷启动提示**：通过 USB／Wi-Fi 保存外观或声音后，需断开所有外部供电、正常关机并等存取灯完全熄灭、**取出电池至少 1 分钟**再装回开机，才能绕过 WBI 休眠快照完成 CP 完整冷加载（刷前配置除外：写完后保持开机直接卡刷）。

### 3. 命令行构建与离线审计

```bash
# 本地生成包含预拍摄（500ms 默认 / 800ms 上限）与快门声音共存的离线候选固件
.venv/bin/python dev/firmware/build.py /path/to/official-2.01/BODYDATA.DAT \
  --output /tmp/a7c2-build --precapture --sound --vertical --whitebalance --ssh

# 运行 C11 ASan/UBSan 审计与覆盖率
bash dev/offline_audit/check_native.sh

# 运行 TLA+ 形式化模型检验（需安装 warpspec）
warpspec check dev/offline_audit/Precapture.tla dev/offline_audit/Precapture.cfg
warpspec check dev/offline_audit/PrecaptureVdf.tla dev/offline_audit/PrecaptureVdf.cfg

# 运行离线测试与文档链接/隐私检查
PYTHONPATH=src:src/looks:src/desktopapp .venv/bin/python -m pytest \
  dev/desktop/test_firmware_features.py dev/desktop/test_fixed_bank_gamma.py \
  dev/desktop/test_precapture_native.py dev/desktop/test_precapture_integration.py \
  dev/offline_audit -q
.venv/bin/python dev/offline_audit/check_publication.py
```

---

## 功能与命令行入口速查

| 入口 | 用途 |
| --- | --- |
| `.venv/bin/python desktop.py` | 桌面图形界面主入口 |
| `.venv/bin/python dev/firmware/build.py` | 本地卡刷固件构建 CLI（支持 `--precapture`、`--sound`、`--vertical`、`--whitebalance`、`--ssh`、`--zig`） |
| `.venv/bin/python a7look_compile.py` | 离线将 DCP／CUBE 编译为 `.a7look` 与配套 `.dcp`（详见 [自定义外观使用指南](docs/custom-looks.md)） |
| `.venv/bin/python a7look_write.py` | 旧版 USB 任务方式写入外观槽位（同 `lut.py`；日常请用桌面应用「滤镜」页） |
| `FL23.cmd` / `lut.py` / `recovery.py` | 保留的旧版命令行工具 |

---

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [docs/development.md](docs/development.md) | 架构总览、模块关系与历史设计演进 |
| [docs/architecture/hardware.md](docs/architecture/hardware.md) | Sony A7C II 硬件、AP/CP 双核地址空间、闪存分区、UIPC/ISP/BK4/OSD/USB 技术参考 |
| [docs/architecture/precapture.md](docs/architecture/precapture.md) | 预拍摄系统设计、共享 `A7_FIXED` 布局、C11 核心与离线验证矩阵 |
| [docs/architecture/firmware-update.md](docs/architecture/firmware-update.md) | 卡刷签名与版本门禁、签名身份、刷前配置、回滚与恢复原厂流程，以及历次踩坑记录 |
| [docs/custom-looks.md](docs/custom-looks.md) | 自定义外观使用指南：从 LUT／DCP 生成 `.a7look`，写入相机槽位或做进固件 |
| [docs/lut-formats.md](docs/lut-formats.md) | `.a7look` 格式、色彩空间与 LUT/DCP 转换约定 |
| [docs/changelog.md](docs/changelog.md) | 版本变更与实机／离线验收边界记录 |
| [docs/notices.md](docs/notices.md) | 第三方源码许可、研究致谢与完整风险声明 |
| [AGENTS.md](AGENTS.md) | AI 代理与维护者的仓库安全规范 |

---

## 致谢与社区参考

本项目建立在诸多开源研究者成果之上：
- [QAQLeonard/a7c2-tools](https://github.com/QAQLeonard/a7c2-tools)：本 fork 的上游起点，涵盖卡刷流程、A7Look /2、固定槽位、快门声与桌面工具。
- [cjryrx/a7c2-precapture](https://github.com/cjryrx/a7c2-precapture)：A7C II 2.01 原生预拍摄引擎激活与生命周期修复逆向来源。
- [chocotan/a7c2-qemu](https://github.com/chocotan/a7c2-qemu) 与 [SONY-FW/a7c2-re](https://github.com/SONY-FW/a7c2-re)：A7C II 启动链、AP/CP 架构、显示/输入/USB DWC3 仿真与底层逆向资料。
- [Hearts-Ace/sony-a7r5-custom-firmware](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware)、[Erlla/sony-a7m4-custom-firmware](https://github.com/Erlla/sony-a7m4-custom-firmware)、[happyfrog2026/a7m4-color-research](https://github.com/happyfrog2026/a7m4-color-research)、[lzh2016zzz/a7cr-fl23-research](https://github.com/lzh2016zzz/a7cr-fl23-research)、[MDHan/a7c2-fl23-macos](https://github.com/MDHan/a7c2-fl23-macos)、[YuuLuo/a7c2-service-preload](https://github.com/YuuLuo/a7c2-service-preload)、[ma1co/Sony-PMCA-RE](https://github.com/ma1co/Sony-PMCA-RE) 与 [ma1co/fwtool.py](https://github.com/ma1co/fwtool.py)。

完整署名与许可条款见 [docs/notices.md](docs/notices.md)。
