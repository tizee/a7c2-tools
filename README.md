<p align="center"><img src="docs/assets/sony-cloud-logo.png" width="112" height="112" alt="A7C II Tools"></p>

# A7C II Tools (`tizee/a7c2-tools`)

适用于 **Sony A7C II（ILCE-7CM2，官方固件 2.01）** 的独立维护固件定制与桌面工具仓库，基于上游 [QAQLeonard/a7c2-tools](https://github.com/QAQLeonard/a7c2-tools)（`v3.11`）演进。支持本地卡刷固件生成、FL2／FL3、自定义创意外观（A7Look /2 与 LUT/DCP 转换）、快门声音、竖屏显示、自动白平衡优化、原厂功能恢复以及基于共享 `A7_FIXED` 底座的实验性预拍摄（Pre-Capture）集成。

[开发说明](docs/development.md) · [硬件架构参考](docs/architecture/hardware.md) · [预拍摄技术文档](docs/architecture/precapture.md) · [更新日志](docs/changelog.md) · [来源与许可](docs/notices.md)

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
| **预拍摄（Pre-Capture）与 `A7_FIXED` 底座** | `firmwarefeatures.py` 拒绝 `precapture=True`，`A7_FIXED` 仅硬编码服务于自定义外观，无预拍摄实现。 | 抽离共享底座 `src/looks/looktool/fixedarena.py` 统一管理 4 MiB CP 代码/状态与低址跳板；集成基于 [cjryrx/a7c2-precapture](https://github.com/cjryrx/a7c2-precapture) 逆向成果重构的 freestanding C11 预拍摄核心（`src/precapture/`）：仅半按触发、恢复 500ms 真实档位 + 800ms 上限、无下溢 RAW 池丢帧、64 位带纪元原子 SMP 状态、版本无关 `zig cc`（复用内置 `ziglang`）构建，并与快门声音（构建期强制校验原厂 `0x0049B54E..0x0049B562` 静音守卫）及桌面 GUI 选项完整共存。详见 [预拍摄技术文档](docs/architecture/precapture.md)。 |
| **固件构建事务安全** | 在目标输出目录内直接清理旧产物后再开始解码构建，中途失败可能破坏原有产物或同名目录文件。 | 在同文件系统独立暂存目录（`.a7c2-build-*`）构建，待签名与任务记录完成后再原子替换 `BODYDATA.DAT`；失败时完整保留原有文件。 |
| **首次授信与只读备份** | `refresh_trust_controls()` 在状态缺失/损坏时静默清空（fail-open），界面缺少断电核对按钮，未接入 `backup_current`，`trust_partition.c` 缺少 `_Static_assert` 与无符号回绕保护。 | 抽离纯函数状态机严格 fail-closed，恢复左侧「首次授信」只读断电核对按钮；加固 `trust_partition.c`（`_Static_assert`、防回绕、消除 `-Wsign-conversion` 告警）；「高级设置」接入可选只读项目备份。 |
| **离线审计与 `uv` 环境** | 仅有 `desktop-requirements.txt`，无 TLA+ 形式化模型与 C Sanitizer 检查。 | 新增 `pyproject.toml` / `uv.lock` 与 `dev/offline_audit/`：C11 ASan/UBSan + `llvm-cov`（`check_native.sh`）、`warpspec`/TLC 检验的 TLA+ 模型（`Recovery.tla`、`TrustWrite.tla`、`Precapture.tla`）与 Unicorn ARMv7-A/AArch64 指令级 ABI 仿真。 |
| **文档与维护规范** | 维护中英双语 `README` 与 `docs/{en,zh-CN}/`，`AGENTS.md` 含上游私有工作区规则，README 含上游赞助二维码。 | 统一为单语言（简体中文）`README.md` 与扁平化 `docs/`，移除上游赞助图；新增 [硬件架构参考](docs/architecture/hardware.md) 与 [预拍摄技术文档](docs/architecture/precapture.md)，重写 `AGENTS.md` 对齐本 fork 规范。 |

---

## 支持的机型与前置材料

> [!IMPORTANT]
> **仅支持 Sony A7C II（ILCE-7CM2），官方固件 2.01。** 其他机型（初代 A7C、A7 IV、A7CR、A7R V、A6700、A7 V 等）均不兼容，请勿尝试。

- **官方固件来源**：生成安装或恢复固件需自行准备索尼官方 **ILCE-7CM2 2.01 `BODYDATA.DAT`**（本仓库不分发完整官方固件或机身备份）。
- **预拍摄编译依赖**：仅当启用 `--precapture` 构建固件时需要本机安装任意支持 `zig cc` 的 Zig（如 `brew install zig`，不锁定具体版本）。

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
# 本地生成包含预拍摄（500ms 默认 / 800ms 上限）的离线候选固件
.venv/bin/python dev/firmware/build.py /path/to/official-2.01/BODYDATA.DAT \
  --output /tmp/a7c2-build --precapture --vertical --whitebalance --ssh

# 运行 C11 ASan/UBSan 审计与覆盖率
bash dev/offline_audit/check_native.sh

# 运行 TLA+ 形式化模型检验（需安装 warpspec）
warpspec check dev/offline_audit/Precapture.tla dev/offline_audit/Precapture.cfg

# 运行离线测试与文档链接/隐私检查
PYTHONPATH=src:src/looks:src/desktopapp .venv/bin/python -m pytest \
  dev/desktop/test_firmware_features.py dev/desktop/test_fixed_bank_gamma.py \
  dev/desktop/test_precapture_native.py dev/desktop/test_precapture_integration.py \
  dev/offline_audit -q
.venv/bin/python dev/release/check_publication.py
```

---

## 功能与命令行入口速查

| 入口 | 用途 |
| --- | --- |
| `.venv/bin/python desktop.py` | 桌面图形界面主入口 |
| `.venv/bin/python dev/firmware/build.py` | 本地卡刷固件构建 CLI（支持 `--precapture`、`--vertical`、`--whitebalance`、`--ssh`、`--zig`） |
| `.venv/bin/python a7look_compile.py` | 离线将 DCP／CUBE 编译为 `.a7look` 与配套 `.dcp`（详见 [LUT 格式与色彩空间](docs/lut-formats.md)） |
| `FL23.cmd` / `lut.py` / `recovery.py` | 保留的旧版命令行工具 |

---

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [docs/development.md](docs/development.md) | 架构总览、模块关系与历史设计演进 |
| [docs/architecture/hardware.md](docs/architecture/hardware.md) | Sony A7C II 硬件、AP/CP 双核地址空间、闪存分区、UIPC/ISP/BK4/OSD/USB 技术参考 |
| [docs/architecture/precapture.md](docs/architecture/precapture.md) | 预拍摄系统设计、共享 `A7_FIXED` 布局、C11 核心与离线验证矩阵 |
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
