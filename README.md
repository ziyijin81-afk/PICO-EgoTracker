# PICO EgoTracker V2.1

基于 PICO 4 Ultra Enterprise 头显与双腕独立 6DoF 体感追踪器（Motion Tracker）的第一视角 RGB、头部 6DoF 与双手 26 关节融合采集系统，配套跨平台电脑端工作台 `PICO-Capture-Studio`。

无需额外腕部相机：标定后的 Tracker 提供稳定的手腕根位姿，PICO 视觉手追（Unity XR Hands）提供相对手指形态，融合重构完整 26 关节手骨架，并同步保存原始与融合两路数据。预编译头显安装包 `PICOEgoTrackerCapture.apk`（Build 29，固定 30 Hz）通过 [GitHub Releases](https://github.com/ziyijin81-afk/PICO-EgoTracker/releases) 分发。

## 核心特性

- **一次性 30 秒腕带标定**：左右手 Tracker 自动配对并锁定身份，估计并锁定安装外参（平移 + 旋转），后续批量录制直接复用，支持单手运动 / 另一手静止。
- **跨平台本地 Web 工作台（`PICO-Capture-Studio/`）**：纯 Python 3 标准库 + ADB，零第三方依赖，通用支持 macOS / Windows / Linux 与任意 PICO 4 Ultra 头显，支持一键装 APK、实时预览画面/骨架/Tracker 状态。
- **批量采集与实时自动质检**：可配置任务模板、手别、配额与录制时长，带语音提示与快捷键（`R` 重录、`空格` 暂停）；每条录制完成自动拉取并执行时长、相机帧率/掉帧（30 Hz 模式要求 `28.5–31.5 fps` 且最大帧间隔 `≤ 80 ms`，兼容历史 50/60 Hz 批次）、26 关节覆盖率、EEF 朝向与 Tracker 融合质检。
- **离线一键时间对齐（`aligner_v3.py`）**：先执行 0 偏移刚体数学自检，再扫描全批平稳运动段取手部延迟中位数，补偿相机曝光延迟与视觉手追算法延迟，非破坏生成 `<批次名>_时间对齐修复版`。
- **多坐标系导出**：保留 Unity 原始坐标数据，同时在 `ros/` 导出 ROS 右手 FLU 系及相机光学系（`pico_eef/1.1`）。

## 目录结构

```text
PICO-Capture-Studio/    跨平台零依赖电脑端数采工作台（Python stdlib + ADB）
  server.py             本地 HTTP 服务与状态调度
  adb_bridge.py         ADB 通信、设备管理与 APK 一键安装
  qc_and_archive.py     批次配置、掉帧/手追/融合自动质检与归档
  aligner_v3.py         v3 全批平稳段中位数一键时间对齐引擎
  web/                  前端界面（实时采集、数据复查回放、一键时间对齐）
  同事使用说明.md        跨电脑/新头显快速上手说明
unity-overlay/          自有 Unity/Android 源码及配置（覆盖至另备基础工程）
  Assets/EgoCapture/    录制、持久标定、双手配对融合、ROS/EEF 导出、桥接服务
  Assets/Editor/        构建入口、Manifest 配置与 7 组自测/回放脚本
  Assets/Plugins/Android/  音量键、相册发布、相机恢复 Activity
  Assets/XR/            XR 配置
  Assets/Resources/     PICO 手追与透视设置
  Packages/             依赖清单（不含 SDK 本体）
  ProjectSettings/      Unity 工程配置
tools/                  覆盖层安装脚本、稳定性分析、视频拼接
docs/                   安装、融合逻辑、数据格式、第三方来源
```

本仓库为**轻量化源码仓库**：不包含 PICO SDK 本体、NatCorder 插件、Unity 缓存、本地配置（`studio_settings.json`）或真实录制数据；预编译 APK 请从 Releases 下载。

## 使用方式

### 方式一：直接采数（推荐）

1. 准备 **Python 3.9+** 与 Android **ADB**（`platform-tools`，加入 `PATH` 或直接放入 `PICO-Capture-Studio/platform-tools/`）。
2. 从 [GitHub Releases](https://github.com/ziyijin81-afk/PICO-EgoTracker/releases) 下载 `PICOEgoTrackerCapture.apk`，放入 `PICO-Capture-Studio/apk/` 目录。
3. 头显开启「开发者选项 → USB 调试」并插线授权，双击启动工作台（macOS：`启动数采工作台.command`；Windows：`启动数采工作台.bat`；Linux：`./start_studio.sh`）。
4. 按网页端 4 步引导操作：**穿戴并连接头显（新设备点「一键装 APK」）→ 30s 腕带标定 → 批次采集与实时质检 → 一键时间对齐**。

详见 [同事使用说明](PICO-Capture-Studio/同事使用说明.md)。

### 方式二：从源码构建 APK

1. 按 [安装与构建](docs/setup.md) 准备 Unity 2022.3.21f1、PICO SDK 3.4.0 及基础工程。
2. 运行覆盖脚本将自有源码同步至基础工程：
   ```bash
   python3 tools/apply_overlay.py /path/to/base-unity-project
   ```
3. 在 Unity 中构建生成 `PICOEgoTrackerCapture.apk`。

## 最终交付核心文件

每条已完成时间对齐的有效序列目录包含：

- `internal.mp4`：第一视角左目 RGB 视频（1280×960）。
- `aligned_video_sync.csv`：逐帧 1:1 时间对齐总表（对应相机位姿、左右手融合 EEF 位姿及捏合距离 `pinch_m`）。
- `ros/`：ROS 右手系完整位姿数据（`eef_camera_optical.csv`、`eef_camera.csv`、`eef_tracking.csv`、`camera_poses.csv` 及原始/融合全关节文件）。
- 批次根目录：`有效数据索引.csv`、`alignment_audit_report.csv`、`alignment_summary.json`。

**交付前可选压缩**：批次体积较大时，可在对齐完成后将 `internal.mp4` 保持 1280×960 与原帧数转码为低码率 H.264、按需精简未融合的原始全关节文件（`poses.txt` / `ros/poses.txt`）并打包为 `.zip`，典型 98 条批次可由约 2.5 GB 缩减至约 486 MB（约 -80%），不影响逐帧对齐关系。

更多技术说明见 [双手配对与融合](docs/fusion.md) 与 [数据格式](docs/data-format.md)。
