# 版本记录

## V2.0 — 2026-12-24

### 头显端（APK V1.0 Build 27 / `unity-overlay/`）
- 新增 30 秒一次性持久腕带标定与外参复用（`EgoWristCalibrationProfile.cs`、`EgoCaptureCalibration.cs`），标定锁定后后续批量录制可直接复用。
- 修复单手运动、另一手静止时的融合支持：静止 Tracker 可正常配对、标定并持续融合。
- 修正 RGB 相机局部轴外参转换，新增 ROS 右手 FLU 系及相机光学系 EEF 导出（`pico_eef/1.1`、`EgoRosCaptureWriter.cs`、`EgoEefCaptureWriter.cs`、`EgoCaptureDataWriter.cs`）。
- 新增电脑端 ADB/HTTP 控制桥接（`EgoMacBridge.cs`、`EgoCaptureMac.cs`），支持实时画面预览、骨架/Tracker 状态回传及远程启停控制。
- 新增 6 组 Editor 自测与回放脚本（`EgoCaptureDataSelfTest`、`EgoEefCaptureSelfTest`、`EgoMacBridgeSelfTest`、`EgoPersistentCalibrationSelfTest`、`EgoRosCaptureSelfTest`、`EgoStationaryFusionReplay`）。

### 电脑端（`PICO-Capture-Studio/`）
- 新增跨平台零依赖本地 Web 工作台（纯 Python 3 标准库 + ADB，支持 macOS / Windows / Linux）。
- 支持通用设备识别（不绑定序列号）、一键安装 APK、30s 腕带标定引导、可配置批次模板与自动循环采集（带中文语音播报及 `R` / `空格` 快捷键）。
- 新增实时自动质检与归档（`qc_and_archive.py`）：覆盖时长完整性、相机实际帧率/掉帧间隔报警（`< 40 fps` 或 `> 80 ms`）、26 关节有效帧与覆盖率、EEF 朝向及 Tracker 融合检查，并支持网页端视频复查回放与人工标废。
- 新增 v3 一键时间对齐引擎（`aligner_v3.py`）：0 偏移刚体数学自检 + 全批平稳运动段手部延迟中位数估计，非破坏生成 `<批次名>_时间对齐修复版` 及逐帧 1:1 对齐表 `aligned_video_sync.csv`。

### 发布件
- 预编译头显端安装包 `PICOEgoTrackerCapture.apk`（V1.0 Build 27，约 131 MB）通过 GitHub Releases 分发，不纳入 Git 提交历史。

## V1.0 — 2026-10-09

- 将右手专用融合核心命名为通用 `EgoWristFusion`，左右各创建独立实例。
- 新增双手共享配对协调器，阻止同一 Tracker 同时绑定左右手，拒绝不可区分的腕部候选。
- 左右独立标定、锁定偏移、掉线/陈旧回退；原始双手数据继续保留。
- HUD 分别显示 LEFT / RIGHT 对应 ID、配对进度、标定进度和融合状态。
- 新增左侧状态文件；保留旧右侧状态文件格式。手追状态里的关节数改为实际有效数量。
- 提供双手配对与融合自测。
- 整理为 SDK 外置的 Unity 源码覆盖层，并提供可传参数的分析、视频脚本。
