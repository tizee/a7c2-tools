# 自定义外观（Creative Look）使用指南

[首页](../README.md) · [LUT / DCP 格式与色彩空间](lut-formats.md) · [开发说明](development.md)

本页说明如何把自己的 LUT（`.cube`）或 Adobe 配置文件（`.dcp`）做成相机里的创意外观，并装到相机上。格式细节与色彩空间见 [LUT / DCP 格式与色彩空间](lut-formats.md)。

## 1. 基本概念

| 名称 | 是什么 | 用在哪里 |
| --- | --- | --- |
| `.cube` | 3D LUT（纯文本） | 输入。需要知道它的输入／输出色彩空间 |
| `.dcp` | Adobe 相机配置文件 | 输入；也是输出之一，用于 Lightroom／Camera Raw 处理 RAW |
| `.a7look` | 本工具生成的机内外观：拟合出的原生矩阵、CC1、Gamma 与 5×9×9 网格，加名称和可选菜单图标 | 写入相机的“自订 1–6”槽位 |

- 相机有 6 个自订外观槽位（“自订 1”到“自订 6”）。
- “默认六款”（NC／CC／NN／AS／RP／RN）是上游已经拟合好的 `.a7look`，由 `./setup.sh` 从 Release `assets-v3.11` 下载到 `desktop-assets/presets/default-six-v1/`。
- 机内外观是**拟合近似**，不能逐像素复现原 LUT 或 DCP（见第 6 节）。

## 2. 准备

```sh
./setup.sh          # 准备 .venv、默认六款，以及外观编译数据
./setup.sh check    # 只读检查，应看到 “Look compiler calibration data … ✓”
```

外观编译器需要 3 个标定数据文件：`src/looks/looktool/r5fit/data/context.npz`、`inputs.npz` 和 `src/looks/assets/cube-dcp-base.dcp`。它们不在 Git 中，`./setup.sh` 从 Release [`assets-v3.17`](https://github.com/tizee/a7c2-tools/releases/tag/assets-v3.17) 下载，并按固定的 SHA-256 校验。来源见第 8 节。

## 3. 第一步：生成 `.a7look`（只处理电脑文件，不连接相机）

### 桌面应用

1. 启动 `.venv/bin/python desktop.py`，进入 **「滤镜」** 页。
2. 点击 **「从 DCP／LUT 生成 A7Look＋DCP…」**。
3. 填写：
   - **DCP / CUBE**：源文件。
   - **外观名称**：完整名称，1–63 个 UTF-8 字节。
   - **CUBE 输入空间／输出空间**：只对 CUBE 有效。按 LUT 作者的说明选择；**「从文件名／TITLE 读取建议」只是建议，必须自己确认**。例如 S-Log3 LUT 选输入“S-Log3 / S-Gamut3.Cine”、输出“Rec.709”。列表里没有的空间，选“自备 bridge”并提供 ST → LUT 输入的桥接 CUBE。
   - **菜单图标（可选）**：1–4 个字符，例如 `F400`、`RN`；留空则自动匹配。
4. 开始转换。输出为同名的 `.a7look`（写相机用）和 `.dcp`（Lightroom 用）。

### 命令行

```sh
.venv/bin/python a7look_compile.py input.cube --input-space sony-st-srgb --output-space srgb \
  --name "My Look" --menu-icon-text ML --output MyLook.a7look
.venv/bin/python a7look_compile.py source.dcp --name "My Look" --menu-icon-text ML --output MyLook.a7look
```

- `--output` 必须是不存在的新 `.a7look` 文件，否则直接报错。
- `--dcp-output` 指定配套 DCP 的路径（默认与 `.a7look` 同名）；已有同名 DCP 且内容不同时报错，不覆盖。
- `--without-menu-icon` 不附图标；`--bridge` 指定自备 ST → LUT 输入的桥接 CUBE。
- `--passes 2..12` 是独立起点次数（默认 12）。先用 `--passes 2` 快速出草稿看大致效果，满意后再用默认值生成正式版。

### 耗时

拟合器默认做 12 次独立起点优化，每次约 2000 次求值（`src/looks/looktool/compilehybrid.py` 的 `--passes`／`--evaluations`）。实测（Apple Silicon Mac，2 点恒等 CUBE，默认 12 个起点）：总计 3407 秒，约 57 分钟；每个起点约 4–5 分钟，最后还有整数精修阶段。转换过程中会持续输出 `native-start-N` 进度，这是正常的，不是卡住。

## 4. 第二步（方式 A）：不刷机，直接写入相机槽位

适合反复试外观。

1. 在 **「滤镜」** 页选择 **连接方式**（USB 或 SSH；USB 需相机选择“海量存储”模式）。
2. 点击 **「+ 添加操作项」**，每一项包括：
   - **槽位**：自订 1–6；
   - **操作**：「写入 A7Look」或「恢复 ST 默认」；
   - **文件**：选择 `.a7look`（这里不能直接选 `.cube` 或 `.dcp`）；
   - **名称**：留空沿用文件内名称；
   - **菜单图标…**：可另存图标。
3. 可以一次添加多项。**只有清单里的槽位会改变，其他槽位保持原样。**
4. 点击 **「查看并应用这 N 项更改」**。写入后完整读回校验。
5. 按弹窗提示关机再开机，让相机加载新外观。
6. 在相机上检查实时取景和拍出的照片。SSH 方式可用「SSH · 重开后核对上次滤镜更新」再核对一次。

命令行：`lut.py`（`a7look_write.py` 是同一入口）是保留的旧版 USB 任务工具，流程为 `configure` → `import`（加 `--write` 才写入）→ `install` → `verify`，可用 `restore-slot` 恢复单个槽位、`recover`／`resume` 处理中断的任务。各命令参数见 `.venv/bin/python lut.py <命令> --help`。日常使用建议用桌面应用。

## 5. 第二步（方式 B）：做进固件

适合把一组外观固定在固件里，随卡刷包一起装上。

1. 进入 **「本地修改官方固件」**，勾选 **「应用自定义外观」**。
2. 选择 **「自选外观」**（默认是「使用默认六款」）。
3. 点击 **「+ 添加外观」**，为每个槽位选择 `.a7look`、名称和可选图标。
4. 生成本地固件，然后按 [固件更新原理](architecture/firmware-update.md) 卡刷。

命令行 `dev/firmware/build.py` 只能选默认六款或空白中性槽位（`--custom-looks --no-default-looks`），**不能指定自己的 `.a7look`**。自选外观请用桌面应用。

## 6. 限制

- 机内是 5×9×9 网格加原生矩阵、CC1、Gamma 的**拟合近似**。65 点 LUT 不代表机内保留 65³ 精度；不能保证与原软件、富士或理光原机完全一致。
- Log LUT 的转换以现有 ST／sRGB 参考为起点，得到的是照片外观近似，**不会开启相机的视频 Log，也不能恢复被裁掉的高光**。
- DCP 输入只复制颜色，不复制其他机型的传感器标定，也不把 DCP 写进 RAW 像素。
- 转换完成或离线校验通过，**都不等于实机色彩验收**。请以相机上的实时取景和照片为准。

## 7. 排错

| 现象 | 原因与处理 |
| --- | --- |
| 转换报错 `No such file or directory: …/inputs.npz`（或 `context.npz`、`cube-dcp-base.dcp`） | 缺少编译数据。运行 `./setup.sh`，再用 `./setup.sh check` 确认 |
| 转换很久没有结束 | 正常。默认设置下一款外观约一小时，看日志里的 `native-start-N` 进度；试效果可先用 `--passes 2` |
| 颜色明显偏离预期 | 多半是 CUBE 输入／输出空间选错。按 LUT 作者说明重新选择；文件名建议不可靠 |
| 写入后相机没有变化 | 需要按提示关机再开机；确认写入的是正确槽位 |
| 写入页无法选择 `.cube`／`.dcp` | 写入页只接受 `.a7look`，先完成第一步转换 |

## 8. 编译数据的来源与许可

`assets-v3.17` 中的 3 个文件原样复制自上游 QAQLeonard/a7c2-fl23-research v3.20 macOS 安装包（`A7C2Tools-macOS-arm64.dmg`，SHA-256 `2acc2fa59cc3c7ac1416d76f36335b3dce16fec09a6217adb0c2beefc33d20b1`）中的 `A7C2Tools.app/Contents/Resources/`。同一安装包中的 `response.json`、`template.json` 与 `calibration/a7c2-2.01.virtual.npz` 和本仓库逐字节一致。按上游 PolyForm Noncommercial License 1.0.0 与 [来源与许可](notices.md) 使用，仅限非商业用途。
