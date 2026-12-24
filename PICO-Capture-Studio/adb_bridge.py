#!/usr/bin/env python3
"""Cross-platform ADB bridge, HTTP proxy to PICO EgoCapture, and offline Demo Simulator.

Zero third-party dependencies (Python 3 stdlib only). Works on macOS, Windows, and Linux.
"""

from __future__ import annotations

import json
import math
import os
import platform
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple


CONTROL_HEADER = "pico-mac-v1"
PICO_PACKAGE = "org.local.picoegotracker"
PICO_ACTIVITY = "org.local.picoegotracker/org.local.picoegotracker.EgoCaptureActivity"
DEVICE_RECORDINGS_DIR = f"/sdcard/Android/data/{PICO_PACKAGE}/files/Recordings"
DEVICE_FILES_DIR = f"/sdcard/Android/data/{PICO_PACKAGE}/files"


def find_adb(studio_dir: Optional[Path] = None) -> Optional[str]:
    """Locate adb / adb.exe across bundled folder, PATH, and standard OS SDK paths."""
    is_win = platform.system().lower().startswith("win")
    exe = "adb.exe" if is_win else "adb"
    candidates: List[Path] = []
    if studio_dir is not None:
        candidates.extend([
            studio_dir / "platform-tools" / exe,
            studio_dir.parent / "platform-tools" / exe,
        ])
    env_which = shutil.which(exe) or shutil.which("adb")
    if env_which:
        candidates.append(Path(env_which))

    home = Path.home()
    if is_win:
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.append(Path(local_app) / "Android" / "Sdk" / "platform-tools" / exe)
        candidates.extend([
            Path("C:/platform-tools") / exe,
            home / "AppData" / "Local" / "Android" / "Sdk" / "platform-tools" / exe,
        ])
    else:
        candidates.extend([
            Path("/opt/homebrew/bin/adb"),
            Path("/usr/local/bin/adb"),
            home / "Library" / "Android" / "sdk" / "platform-tools" / "adb",
            home / "Android" / "Sdk" / "platform-tools" / "adb",
        ])

    for p in candidates:
        try:
            if p.is_file() and (is_win or os.access(p, os.X_OK)):
                return str(p)
        except OSError:
            continue
    return None


def find_apk(studio_dir: Path) -> Optional[Path]:
    """Locate PICOEgoTrackerCapture.apk inside Studio or sibling Builds directory."""
    candidates = [
        studio_dir / "apk" / "PICOEgoTrackerCapture.apk",
        studio_dir / "PICOEgoTrackerCapture.apk",
        studio_dir.parent / "Builds" / "PICOEgoTrackerCapture.apk",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def run_adb(args: List[str], adb_path: Optional[str] = None, timeout: float = 20.0) -> Tuple[int, str]:
    adb = adb_path or find_adb()
    if not adb:
        raise FileNotFoundError("找不到 ADB（请将 Android platform-tools 放入 PICO-Capture-Studio/platform-tools 或安装至系统 PATH）")
    proc = subprocess.run(
        [adb, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out.strip()


def list_devices(studio_dir: Optional[Path] = None) -> Dict[str, object]:
    adb = find_adb(studio_dir)
    if not adb:
        return {
            "adb_found": False,
            "adb_path": None,
            "devices": [],
            "hint": "未检测到 ADB。请先安装 Android platform-tools，或将 platform-tools 文件夹直接复制到工作台目录内。",
        }
    try:
        rc, out = run_adb(["devices", "-l"], adb_path=adb, timeout=8.0)
    except Exception as exc:
        return {"adb_found": True, "adb_path": adb, "devices": [], "hint": f"ADB 查询失败：{exc}"}

    devices = []
    for line in out.splitlines():
        s = line.strip()
        if not s or s.startswith("List of devices") or s.startswith("* daemon"):
            continue
        parts = s.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        meta_str = " ".join(parts[2:])
        model = ""
        for tok in parts[2:]:
            if tok.startswith("model:"):
                model = tok.split(":", 1)[1]
                break
        is_pico = ("pico" in meta_str.lower()) or ("a921" in meta_str.lower()) or serial.startswith("PA9")
        devices.append({
            "serial": serial,
            "state": state,
            "model": model or ("PICO" if is_pico else "Android"),
            "is_pico": is_pico,
            "detail": meta_str,
        })

    hint = ""
    if not devices:
        hint = "未检测到已授权 ADB 设备。请确认 USB 数据线已插好、头显已戴上解锁屏幕，并在「开发者选项」中开启 USB 调试且允许授权。"
    elif any(d["state"] == "unauthorized" for d in devices):
        hint = "检测到头显但未授权调试：请戴上 PICO 头显，在弹出的「允许 USB 调试」窗口勾选一律允许并确认。"
    return {
        "adb_found": True,
        "adb_path": adb,
        "devices": devices,
        "hint": hint,
    }


def pick_device(devices: List[dict], preferred_serial: str = "") -> Optional[dict]:
    online = [d for d in devices if d["state"] == "device"]
    if not online:
        return None
    if preferred_serial:
        for d in online:
            if d["serial"] == preferred_serial:
                return d
    for d in online:
        if d.get("is_pico"):
            return d
    return online[0]


def apply_usb_keep_awake(serial: str, adb_path: str) -> Dict[str, bool]:
    """Best-effort ADB keep-awake over USB and extended screen timeout."""
    stayon_ok = False
    timeout_ok = False
    try:
        rc1, _ = run_adb(["-s", serial, "shell", "svc", "power", "stayon", "usb"], adb_path=adb_path, timeout=8.0)
        stayon_ok = rc1 == 0
    except Exception:
        pass
    try:
        rc2, _ = run_adb(["-s", serial, "shell", "settings", "put", "system", "screen_off_timeout", "2147483647"], adb_path=adb_path, timeout=8.0)
        timeout_ok = rc2 == 0
    except Exception:
        pass
    return {"stayon_ok": stayon_ok, "timeout_ok": timeout_ok}


def connect_device(serial: str = "", local_port: int = 18765, studio_dir: Optional[Path] = None) -> Dict[str, object]:
    adb = find_adb(studio_dir)
    if not adb:
        raise RuntimeError("找不到 ADB，无法连接设备。")
    info = list_devices(studio_dir)
    dev = pick_device(info["devices"], serial)  # type: ignore[arg-type]
    if dev is None:
        raise RuntimeError(str(info.get("hint") or "未找到在线的 PICO 设备。"))

    chosen_serial = dev["serial"]
    keep_awake = apply_usb_keep_awake(chosen_serial, adb)
    rc1, out1 = run_adb(["-s", chosen_serial, "forward", f"tcp:{local_port}", "tcp:8765"], adb_path=adb, timeout=10.0)
    if rc1 != 0:
        raise RuntimeError(f"ADB 端口转发失败：{out1}")
    rc2, out2 = run_adb(["-s", chosen_serial, "shell", "am", "start", "-n", PICO_ACTIVITY], adb_path=adb, timeout=12.0)
    if rc2 != 0:
        raise RuntimeError(f"启动头显采集 App 失败（请确认已点击「一键装 APK」）：{out2}")
    return {"serial": chosen_serial, "model": dev.get("model", ""), "local_port": local_port, "keep_awake": keep_awake}


def wake_headset(serial: str = "", local_port: int = 18765, studio_dir: Optional[Path] = None) -> Dict[str, object]:
    adb = find_adb(studio_dir)
    if not adb:
        raise RuntimeError("找不到 ADB，无法唤醒设备。")
    info = list_devices(studio_dir)
    dev = pick_device(info["devices"], serial)  # type: ignore[arg-type]
    if dev is None:
        raise RuntimeError(str(info.get("hint") or "未找到在线的 PICO 设备。"))

    chosen_serial = dev["serial"]
    run_adb(["-s", chosen_serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"], adb_path=adb, timeout=8.0)
    keep_awake = apply_usb_keep_awake(chosen_serial, adb)
    rc1, out1 = run_adb(["-s", chosen_serial, "forward", f"tcp:{local_port}", "tcp:8765"], adb_path=adb, timeout=10.0)
    if rc1 != 0:
        raise RuntimeError(f"ADB 端口转发失败：{out1}")
    rc2, out2 = run_adb(["-s", chosen_serial, "shell", "am", "start", "-n", PICO_ACTIVITY], adb_path=adb, timeout=12.0)
    if rc2 != 0:
        raise RuntimeError(f"唤醒后拉起采集 App 失败：{out2}")
    return {"serial": chosen_serial, "model": dev.get("model", ""), "local_port": local_port, "keep_awake": keep_awake}


def ensure_forward(
    serial: str = "",
    local_port: int = 18765,
    studio_dir: Optional[Path] = None,
    relaunch_if_dead: bool = False,
) -> Dict[str, object]:
    """Ensure ADB port forwarding tcp:local_port->tcp:8765 and keep-awake are active."""
    adb = find_adb(studio_dir)
    if not adb:
        return {"ok": False, "reason": "adb_not_found"}
    info = list_devices(studio_dir)
    dev = pick_device(info["devices"], serial)  # type: ignore[arg-type]
    if dev is None:
        return {"ok": False, "reason": "device_offline"}
    chosen_serial = str(dev["serial"])
    rc1, out1 = run_adb(["-s", chosen_serial, "forward", f"tcp:{local_port}", "tcp:8765"], adb_path=adb, timeout=8.0)
    apply_usb_keep_awake(chosen_serial, adb)
    relaunched = False
    if relaunch_if_dead and rc1 == 0:
        rc_pid, out_pid = run_adb(["-s", chosen_serial, "shell", "pidof", "org.local.picoegotracker"], adb_path=adb, timeout=6.0)
        if rc_pid != 0 or not out_pid.strip():
            rc_am, _ = run_adb(["-s", chosen_serial, "shell", "am", "start", "-n", PICO_ACTIVITY], adb_path=adb, timeout=10.0)
            relaunched = rc_am == 0
    return {
        "ok": rc1 == 0,
        "serial": chosen_serial,
        "model": dev.get("model", ""),
        "relaunched": relaunched,
        "reason": "" if rc1 == 0 else out1,
    }


def restart_app(serial: str = "", local_port: int = 18765, studio_dir: Optional[Path] = None) -> Dict[str, object]:
    adb = find_adb(studio_dir)
    if not adb:
        raise RuntimeError("找不到 ADB，无法重启 App。")
    info = list_devices(studio_dir)
    dev = pick_device(info["devices"], serial)  # type: ignore[arg-type]
    if dev is None:
        raise RuntimeError(str(info.get("hint") or "未找到在线的 PICO 设备。"))

    chosen_serial = dev["serial"]
    run_adb(["-s", chosen_serial, "shell", "am", "force-stop", "org.local.picoegotracker"], adb_path=adb, timeout=10.0)
    time.sleep(0.6)
    run_adb(["-s", chosen_serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"], adb_path=adb, timeout=8.0)
    keep_awake = apply_usb_keep_awake(chosen_serial, adb)
    rc1, out1 = run_adb(["-s", chosen_serial, "forward", f"tcp:{local_port}", "tcp:8765"], adb_path=adb, timeout=10.0)
    if rc1 != 0:
        raise RuntimeError(f"ADB 端口转发失败：{out1}")
    rc2, out2 = run_adb(["-s", chosen_serial, "shell", "am", "start", "-n", PICO_ACTIVITY], adb_path=adb, timeout=12.0)
    if rc2 != 0:
        raise RuntimeError(f"重启采集 App 失败：{out2}")
    return {"serial": chosen_serial, "model": dev.get("model", ""), "local_port": local_port, "keep_awake": keep_awake}


def install_apk(serial: str = "", studio_dir: Optional[Path] = None) -> Dict[str, object]:
    if studio_dir is None:
        studio_dir = Path(__file__).resolve().parent
    apk = find_apk(studio_dir)
    if apk is None:
        raise FileNotFoundError("未找到 PICOEgoTrackerCapture.apk（请放入 PICO-Capture-Studio/apk/ 或 Builds/）")
    adb = find_adb(studio_dir)
    if not adb:
        raise RuntimeError("找不到 ADB，无法安装 APK。")
    info = list_devices(studio_dir)
    dev = pick_device(info["devices"], serial)  # type: ignore[arg-type]
    if dev is None:
        raise RuntimeError(str(info.get("hint") or "未找到可安装 APK 的在线设备。"))
    chosen_serial = dev["serial"]
    rc, out = run_adb(["-s", chosen_serial, "install", "-r", str(apk)], adb_path=adb, timeout=120.0)
    if rc != 0:
        raise RuntimeError(f"APK 安装失败：{out}")
    return {"serial": chosen_serial, "apk": str(apk), "output": out}


def push_capture_config(serial: str, config_obj: dict, studio_dir: Optional[Path] = None) -> None:
    adb = find_adb(studio_dir)
    if not adb:
        raise RuntimeError("找不到 ADB，无法写入 capture_config.json。")
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(config_obj, tf, ensure_ascii=False, indent=2)
        tmp_path = tf.name
    pending = f"{DEVICE_FILES_DIR}/capture_config.json.pending"
    target = f"{DEVICE_FILES_DIR}/capture_config.json"
    try:
        rc1, out1 = run_adb(["-s", serial, "push", tmp_path, pending], adb_path=adb, timeout=15.0)
        if rc1 != 0:
            raise RuntimeError(f"推送 capture_config 失败：{out1}")
        rc2, out2 = run_adb(["-s", serial, "shell", "mv", pending, target], adb_path=adb, timeout=10.0)
        if rc2 != 0:
            raise RuntimeError(f"生效 capture_config 失败：{out2}")
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def pull_recording(serial: str, session_name: str, stage_dir: Path, studio_dir: Optional[Path] = None) -> Path:
    adb = find_adb(studio_dir)
    if not adb:
        raise RuntimeError("找不到 ADB，无法导出录像。")
    stage_dir.mkdir(parents=True, exist_ok=True)
    remote = f"{DEVICE_RECORDINGS_DIR}/{session_name}"
    rc, out = run_adb(["-s", serial, "pull", remote, str(stage_dir)], adb_path=adb, timeout=180.0)
    if rc != 0:
        time.sleep(1.2)
        ensure_forward(serial=serial, studio_dir=studio_dir, relaunch_if_dead=False)
        rc, out = run_adb(["-s", serial, "pull", remote, str(stage_dir)], adb_path=adb, timeout=180.0)
    if rc != 0:
        raise RuntimeError(f"ADB 拉取录像失败：{out}")
    pulled = stage_dir / session_name
    if not pulled.is_dir():
        raise RuntimeError(f"拉取完成但未找到目录：{pulled}")
    return pulled


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_OPENER = _no_proxy_opener()


def fetch_status(local_port: int = 18765, timeout: float = 2.0) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{local_port}/v1/status",
        headers={"Cache-Control": "no-store", "Connection": "close"},
    )
    with _OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_frame_jpg(local_port: int = 18765, timeout: float = 1.6) -> Tuple[bytes, str]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{local_port}/v1/frame.jpg",
        headers={"Cache-Control": "no-store", "Connection": "close"},
    )
    with _OPENER.open(req, timeout=timeout) as resp:
        seq = resp.headers.get("X-Ego-Frame-Sequence", "")
        return resp.read(), seq


def send_command(
    action: str,
    local_port: int = 18765,
    timeout: float = 3.0,
    serial: str = "",
    studio_dir: Optional[Path] = None,
) -> Tuple[str, dict]:
    if action not in ("start", "stop", "calibrate"):
        raise ValueError(f"不支持的控制指令：{action}")
    req_id = str(uuid.uuid4())
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        req = urllib.request.Request(
            f"http://127.0.0.1:{local_port}/v1/record/{action}",
            method="POST",
            data=b"",
            headers={
                "X-Ego-Control": CONTROL_HEADER,
                "X-Ego-Request-Id": req_id,
                "Connection": "close",
            },
        )
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8") or "{}")
                return req_id, body
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                ensure_forward(serial=serial, local_port=local_port, studio_dir=studio_dir, relaunch_if_dead=False)
                time.sleep(0.25)
    assert last_exc is not None
    raise last_exc


class DemoSimulator:
    """Realistic offline PICO stream simulator for testing & training without a headset."""

    def __init__(self) -> None:
        self.t0 = time.monotonic()
        self.recording = False
        self.saving = False
        self.recording_kind = "episode"
        self.rec_started_at = 0.0
        self.calibration_ready = True
        self.session = ""
        self.last_cmd_id = ""
        self.last_cmd_res = ""
        self.frame_seq = 0

    def trigger(self, action: str) -> Tuple[str, dict]:
        cmd_id = str(uuid.uuid4())
        self.last_cmd_id = cmd_id
        if action in ("start", "calibrate") and not self.recording:
            self.recording = True
            self.recording_kind = "calibration" if action == "calibrate" else "episode"
            self.rec_started_at = time.monotonic()
            self.session = time.strftime("%Y%m%d_%H%M%S_demo_0000cafe")
            self.last_cmd_res = "started"
        elif action == "stop" and self.recording:
            self.recording = False
            self.last_cmd_res = "stopping"
        else:
            self.last_cmd_res = "ignored"
        return cmd_id, {"accepted": True}

    def _make_hand(self, side: str, t: float, lag: float = 0.0) -> dict:
        sign_y = 0.16 if side == "left" else -0.16
        phase = t - lag + (0.0 if side == "right" else 1.4)
        wx = 0.36 + 0.07 * math.sin(phase * 1.7)
        wy = sign_y + 0.06 * math.cos(phase * 1.1)
        wz = 0.92 + 0.05 * math.sin(phase * 2.1)

        # OpenXR 26-joint approximate articulated layout in FLU (+X forward, +Y left, +Z up)
        offsets = [None] * 26
        offsets[0] = (0.04, 0.0, 0.005)
        offsets[1] = (0.0, 0.0, 0.0)
        pinch = 0.5 + 0.5 * math.sin(phase * 2.4)
        spread = 0.018 + 0.025 * pinch
        finger_specs = [
            (2, [(0.02, -0.02 * (1 if side == "right" else -1), 0.0), (0.04, -0.028 * (1 if side == "right" else -1), -0.01 + 0.015 * pinch),
                 (0.06, -0.022 * (1 if side == "right" else -1), -0.015 + 0.022 * pinch), (0.075, -0.012 * (1 if side == "right" else -1), -0.018 + 0.025 * pinch)]),
            (6, [(0.05, -0.015, 0.01), (0.085, -0.016, 0.012), (0.11, -0.016, 0.01 + 0.008 * pinch), (0.128, -0.015, 0.006 + 0.01 * pinch), (0.142, -0.014, -spread + 0.015)]),
            (11, [(0.052, 0.0, 0.012), (0.09, 0.0, 0.015), (0.118, 0.0, 0.012), (0.138, 0.0, 0.005), (0.152, 0.0, -0.002)]),
            (16, [(0.05, 0.015, 0.009), (0.085, 0.017, 0.01), (0.11, 0.018, 0.006), (0.128, 0.018, 0.0), (0.140, 0.018, -0.008)]),
            (21, [(0.046, 0.028, 0.004), (0.076, 0.031, 0.003), (0.096, 0.032, -0.001), (0.112, 0.033, -0.006), (0.124, 0.033, -0.012)]),
        ]
        for base_idx, segs in finger_specs:
            for k, off in enumerate(segs):
                offsets[base_idx + k] = off

        raw = []
        fused = []
        for idx in range(26):
            ox, oy, oz = offsets[idx] or (0.0, 0.0, 0.0)
            raw.append({
                "valid": True,
                "x": round(wx + ox, 5), "y": round(wy + oy, 5), "z": round(wz + oz, 5),
                "qx": 0.0, "qy": 0.0, "qz": 0.0, "qw": 1.0,
            })
            # Fused wrist has 0 lag; fingers follow
            wx_f = 0.36 + 0.07 * math.sin((t + (0.0 if side == "right" else 1.4)) * 1.7)
            wy_f = sign_y + 0.06 * math.cos((t + (0.0 if side == "right" else 1.4)) * 1.1)
            wz_f = 0.92 + 0.05 * math.sin((t + (0.0 if side == "right" else 1.4)) * 2.1)
            fused.append({
                "valid": True,
                "x": round(wx_f + ox, 5), "y": round(wy_f + oy, 5), "z": round(wz_f + oz, 5),
                "qx": 0.0, "qy": 0.0, "qz": 0.0, "qw": 1.0,
            })
        return {
            "valid_count": 26,
            "calibration_samples": 180,
            "tracker_id": "2" if side == "left" else "1",
            "source": "tracker_root_pico_fingers",
            "raw": raw,
            "fused": fused,
        }

    def snapshot(self) -> dict:
        now = time.monotonic()
        t = now - self.t0
        sec = (now - self.rec_started_at) if self.recording else 0.0
        left = self._make_hand("left", t, lag=0.14)
        right = self._make_hand("right", t, lag=0.14)
        return {
            "protocol": "pico_mac/1.0",
            "coordinate_frame": "pico_tracking_flu",
            "build_code": 28,
            "keep_awake_enterprise": False,
            "proximity_sensor_off": False,
            "battery_percent": 86,
            "battery_temp_c": 34.2,
            "is_charging": True,
            "state": "recording" if self.recording else "ready",
            "camera": "XR_CAMERA_ID_RGB_LEFT_PICO (Demo 60Hz)",
            "session": self.session,
            "error": "",
            "last_command_id": self.last_cmd_id,
            "last_command_result": self.last_cmd_res,
            "ready": True,
            "recording": self.recording,
            "saving": False,
            "camera_eef_valid": True,
            "calibration_ready": self.calibration_ready,
            "calibration_status": "locked",
            "calibration_id": "demo_calib_001",
            "recording_kind": self.recording_kind,
            "seconds": round(sec, 2),
            "timestamp_ms": int(time.time() * 1000),
            "pose_frames": int(sec * 90) if self.recording else 0,
            "video_frames": int(sec * 60) if self.recording else 0,
            "left": left,
            "right": right,
            "trackers": [
                {"id": "1", "pose": right["fused"][1]},
                {"id": "2", "pose": left["fused"][1]},
            ],
            "demo_mode": True,
        }

    def render_svg_frame(self) -> Tuple[bytes, str]:
        self.frame_seq += 1
        t = time.monotonic() - self.t0
        rx = 390 + 48 * math.cos(t * 1.1)
        ry = 290 - 45 * math.sin(t * 2.1)
        lx = 230 + 42 * math.cos(t * 1.1 + 1.4)
        ly = 305 - 40 * math.sin(t * 2.1 + 1.4)
        cx = 320 + 25 * math.sin(t * 1.7)
        cy = 240 - 20 * math.sin(t * 2.1)
        rec_badge = (
            '<circle cx="44" cy="40" r="8" fill="#ef4444"/><text x="60" y="45" fill="#fecaca" font-size="15" font-family="monospace">REC DEMO</text>'
            if self.recording
            else '<circle cx="44" cy="40" r="7" fill="#10b981"/><text x="60" y="45" fill="#a7f3d0" font-size="15" font-family="monospace">PREVIEW DEMO · 60 FPS</text>'
        )
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 480">
<defs><linearGradient id="bg" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#0f172a"/><stop offset="100%" stop-color="#1e293b"/></linearGradient></defs>
<rect width="640" height="480" fill="url(#bg)"/>
<polygon points="80,460 560,460 500,250 140,250" fill="#1e293b" stroke="#334155" stroke-width="2"/>
<rect x="275" y="295" width="90" height="58" rx="8" fill="#0f172a" stroke="#475569" stroke-width="2"/>
<text x="320" y="328" text-anchor="middle" fill="#64748b" font-size="12" font-family="sans-serif">目标区</text>
<ellipse cx="{cx:.1f}" cy="{cy:.1f}" rx="28" ry="12" fill="#38bdf8" opacity="0.35" stroke="#38bdf8" stroke-width="2"/>
<rect x="{cx-26:.1f}" y="{cy:.1f}" width="52" height="54" rx="8" fill="#0284c7" opacity="0.55" stroke="#7dd3fc" stroke-width="2"/>
<circle cx="{lx:.1f}" cy="{ly:.1f}" r="18" fill="none" stroke="#22d3ee" stroke-width="2.5"/>
<circle cx="{lx:.1f}" cy="{ly:.1f}" r="5" fill="#22d3ee"/>
<text x="{lx:.1f}" y="{ly+32:.1f}" text-anchor="middle" fill="#67e8f9" font-size="12" font-family="monospace">LEFT</text>
<circle cx="{rx:.1f}" cy="{ry:.1f}" r="18" fill="none" stroke="#34d399" stroke-width="2.5"/>
<circle cx="{rx:.1f}" cy="{ry:.1f}" r="5" fill="#34d399"/>
<text x="{rx:.1f}" y="{ry+32:.1f}" text-anchor="middle" fill="#6ee7b7" font-size="12" font-family="monospace">RIGHT</text>
<rect x="18" y="18" width="245" height="40" rx="8" fill="#020617" opacity="0.72"/>
{rec_badge}
<text x="618" y="458" text-anchor="end" fill="#64748b" font-size="12" font-family="monospace">1280x960 RGB Left Optical</text>
</svg>'''
        return svg.encode("utf-8"), str(self.frame_seq)
