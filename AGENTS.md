# Repository rules for AI agents

本仓库是 `tizee/a7c2-tools`（基于 `QAQLeonard/a7c2-tools@7d99d5e` 独立维护的 Sony A7C II / ILCE-7CM2 固件 2.01 研究与桌面工具 fork）。开始任何修改前，先读 [docs/development.md](docs/development.md) 与 [docs/architecture/hardware.md](docs/architecture/hardware.md)，再读对应源码与当前 `git status` / `HEAD`。本文件约束优先于仓库内其他说明；用户明确指令优先于本文件。

未经用户明确授权，禁止自行启动额外子代理。

## 工程环境与验证基线

- **Python 环境**：使用 `uv` + `pyproject.toml` / `uv.lock`（Python 3.11），通过 `./setup.sh check` 做只读环境体检，`./setup.sh` 准备 `.venv`、macOS `debugfs`/`e2fsck`/`libkeystone.dylib` 及外部资产。
- **Zig 工具链**：`src/precapture/build_native.py` 仅将 `zig cc` 作为跨平台 freestanding 编译器使用，**不得硬编码或锁定特定 Zig 版本号**；入口符号一律从链接生成的 ELF `.symtab` 动态解析。
- **核心离线校验命令**（改完代码后按改动范围执行，严禁跳过）：
  - 桌面与离线单测：`PYTHONPATH=src:src/looks:src/desktopapp .venv/bin/python -m pytest dev/desktop/test_firmware_features.py dev/desktop/test_fixed_bank_gamma.py dev/desktop/test_precapture_native.py dev/desktop/test_precapture_integration.py dev/offline_audit -q`
  - 原生 C 审计（ASan/UBSan + 覆盖率 + AArch64 语法）：`bash dev/offline_audit/check_native.sh`
  - 形式化状态机（`Recovery.tla`、`TrustWrite.tla`、`Precapture.tla`、`PrecaptureVdf.tla`）：`warpspec check dev/offline_audit/<Model>.tla dev/offline_audit/<Model>.cfg`
  - 文档链接与隐私审计：`.venv/bin/python dev/offline_audit/check_publication.py`

## 架构与原生代码规范

- **单字节归属防冲突**：所有固件功能改动必须经过 `src/desktopapp/firmwarefeatures.py` 的 `Composition` 校验，确保跨功能零意外字节重叠，并提供可验证的精确逆向（exact inverse）。
- **共享 `A7_FIXED` 底座**：新增 CP 侧代码与状态必须通过 `src/looks/looktool/fixedarena.py` 在 `A7_FIXED`（RX `0x02700000+`、RW/XN `0x02880000+`）和低址跳板窗（`0x00C2FD00..0x00C2FEE0`）统一分配；不得扩展 CP `.data` 段头或侵入 `0x01208B80..0x01209B44`。
- **WBI 单字节失效**：所有 AP 改动只写入 `nflasha15` 的 `appFw.so`，由 `src/desktopapp/firmwarewbi.py` 将 `nflasha5` 第 3 字节 `WBI2 -> WBI3` 失效；禁止另行修补 `nflasha5` 休眠副本。
- **C/ASM 工程红线**：新写机内或跨核逻辑优先采用无 libc 的 freestanding C11 核心 + 极薄 `.S` 适配桩；必须携带固定宽度类型、单位化常量、`_Static_assert` ABI 断言、显式 SMP 原子/屏障、边界一次性校验，并在 `-std=c11 -Wall -Wextra -Werror -Wconversion -Wshadow -Wstrict-prototypes` 与 ASan+UBSan 下零警告通过。
- **构建输出事务安全**：本地固件生成在同文件系统独立暂存目录（`.a7c2-build-*`）完成，全部签名与记录落盘后再原子替换 `BODYDATA.DAT`；失败时保留现场且不破坏已有产物。
- **预拍摄与快门声音共存**：预拍摄与电子／机械自定义快门声音零字节冲突，且 `candidate.py` 完整保留原厂 CP `0x0049B54E..0x0049B562`（文件 `0x39354E..0x393562`，20 字节，`capture_type == 2 && [frame+0x66EC] == -1` 跳过发声）守卫；`firmwarefeatures.compose()` 在构建路径中强制校验该 20 字节守卫未被破坏，实机听感与并发流畅度归入实机验收项。

## 相机安全红线

- **绝不重放结果不明的写入**：遇到未知结果、超时或断连立即停机；只从已落盘事务状态恢复，仅对已知只读就绪/忙态重试。
- **显式设备访问**：应用启动、体检、离线构建与测试绝不打开 USB；同一时刻只允许一个服务会话。
- **服务模式绑定**：按普通 USB 产品字符串校验、认证，再用传统十六进制文本序列号摘要绑定 AP 属性 `00e70003`；不得以 TUR/`getCameraInfo` 作为前置，不得用 HASP 哈希替代。
- **内存与 ABI 边界**：严禁把全零存储区当作空闲所有权证据；必须核对精确加载段、引用、生命周期、BSS 边界、ELF `PT_LOAD` 段偏移差（`appFw.so` 第二段 `+0x10000`）与调用约定。
- **禁止复用的历史废弃路径**：不得复用失败的显示/段/图标旧方案、已撤回的 `0xff2f04` 通知改动或已退役的 `bootstrap6`。
- **写后必验与保留项**：写后必须完整逐字节读回；保持 FL/FL2/FL3 正常工作，保留机身校准数据、未选槽位与无关设置。名称、图标、预览、成片与 EXIF 元数据是彼此独立的管线。
- **首次授信与恢复**：`trustinstall.py` 在状态缺失或损坏时必须严格 fail-closed；本地恢复通过官方 2.01 固件和版本准备（`dat4 -> 2.00`）后手动卡刷完成，不重新引入旧 USB 整机直写恢复。

## 证据边界与隐私

- **严禁夸大验证范围**：离线测试、ASan/UBSan、TLA+ 模型、Unicorn/QEMU 仿真和完整磁盘读回均**不等于**实机冷启动成功、热稳定性通过或全模式验收。涉及实机操作时，必须等全部 I/O 结束后再提示拔线、关机并取电池冷启动。
- **隐私与版权红线**：严禁将完整官方/修改固件、机身备份、校准数据、照片、私钥、凭据、本机私有路径或反汇编缓存提交到 Git 或发布包中。本地逆向反汇编中间产物统一放在已 gitignore 的 `.re-cache/` 目录。
- **非商业与署名**：遵循仓库既有非商业许可与第三方署名（见 [docs/notices.md](docs/notices.md)）。

## 文档维护规则

- 本仓库仅维护**单语言（简体中文）**文档，不维护双语镜像：
  - `README.md`：项目首页、Fork 特性、快速启动与使用说明。
  - `docs/development.md`：开发与模块总览。
  - `docs/architecture/`：核心技术架构与领域知识文档（如 `hardware.md`、`precapture.md`）。
  - `docs/lut-formats.md`、`docs/notices.md`、`docs/changelog.md`：格式规范、许可/风险声明（`src/desktopapp/disclaimer.py` 直接读取 `docs/notices.md`）与更新记录。
- 增删或移动文档后，运行 `.venv/bin/python dev/offline_audit/check_publication.py` 确认全部本地链接有效且无私有路径泄露。
