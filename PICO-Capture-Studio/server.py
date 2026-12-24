#!/usr/bin/env python3
"""Cross-platform local HTTP server for PICO 数采工作台 (PICO Capture Studio)."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Optional

STUDIO_DIR = Path(__file__).resolve().parent
WEB_DIR = STUDIO_DIR / "web"

sys.path.insert(0, str(STUDIO_DIR))
import adb_bridge
import aligner_v3
import qc_and_archive


class StudioState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.bridge_lock = threading.Lock()
        self.settings = qc_and_archive.load_settings(STUDIO_DIR)
        self.demo_mode = False
        self.demo = adb_bridge.DemoSimulator()
        self.active = False
        self.serial = ""
        self.model = ""
        self.local_port = 18765
        self.last_status: Optional[dict] = None
        self.last_seen = 0.0
        self.last_frame_jpg: Optional[bytes] = None
        self.last_frame_seq = ""
        self.last_frame_ts = 0.0
        self.last_status_error = ""
        self.consec_errors = 0
        self.reconnecting = False
        self.reconnect_count = 0
        self.last_reconnect_attempt = 0.0
        self.rgb_fps_est = 0.0
        self.pose_fps_est = 0.0
        self.prev_vframes = 0
        self.prev_pframes = 0
        self.prev_sample_t = 0.0

        # Background jobs
        self.exporting = False
        self.last_export: Optional[dict] = None
        self.export_error = ""
        self.align_running = False
        self.align_progress = {"done": 0, "total": 0, "message": "", "summary": None, "error": ""}

    def output_root(self) -> Path:
        return Path(os.path.expanduser(str(self.settings.get("output_root") or qc_and_archive.DEFAULT_OUTPUT_ROOT)))

    def active_batch_cfg(self, batch_name: Optional[str] = None) -> dict:
        name = str(batch_name or self.settings.get("active_batch") or "杯子放置_100条_20261029")
        batches = self.settings.get("batches", {})
        if name in batches:
            return batches[name]
        # Auto-discover or synthesize default batch config
        bdir = self.output_root() / name
        plan_file = bdir / "批次计划.json"
        if plan_file.is_file():
            try:
                return qc_and_archive.normalize_batch_cfg(json.loads(plan_file.read_text(encoding="utf-8")))
            except Exception:
                pass
        return {
            "batch_name": name,
            "task_prefix": "task",
            "default_duration_s": 10,
            "require_tracker": True,
            "require_frame_drop_qc": True,
            "groups": [
                {"id": "g0", "condition": "正常", "hand": "left", "prefix": "L", "quota": 25, "description": f"{name} 左手"},
                {"id": "g1", "condition": "正常", "hand": "right", "prefix": "R", "quota": 25, "description": f"{name} 右手"},
            ],
        }


STATE = StudioState()


def _open_in_file_manager(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    sysname = platform.system().lower()
    if sysname == "darwin":
        subprocess.Popen(["open", str(target)])
    elif sysname.startswith("win"):
        os.startfile(str(target))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(target)])


def _run_export_job(session_name: str, kind: str, ticket: Optional[dict], expected_dur: float, rejected: bool) -> None:
    try:
        out_root = STATE.output_root()
        out_root.mkdir(parents=True, exist_ok=True)
        batch_cfg = STATE.active_batch_cfg()
        batch_name = str(batch_cfg.get("batch_name") or STATE.settings.get("active_batch") or "默认批次")
        batch_root = out_root / batch_name

        if STATE.demo_mode:
            time.sleep(0.5)
            msg = f"演示模式已模拟完成「{session_name}」导出与质检（未写入真实数据）。"
            with STATE.lock:
                STATE.exporting = False
                STATE.last_export = {
                    "session": session_name,
                    "kind": kind,
                    "accepted": True,
                    "quality_flag": "ok",
                    "reasons": [],
                    "metrics": {"actual_fps": 60.0, "max_frame_gap_ms": 16.7, "full_hand_valid_frames": 600, "active_window_valid_ratio": 1.0, "tracker_full_fusion_frames": 600},
                    "message": msg,
                }
            return

        serial = STATE.serial
        if not serial:
            raise RuntimeError("未绑定设备序列号，请先连接 PICO。")

        stage_dir = out_root / f".pull-{uuid.uuid4().hex[:10]}"
        try:
            pulled = adb_bridge.pull_recording(serial, session_name, stage_dir, STUDIO_DIR)
            meta_file = pulled / "metadata.json"
            if not meta_file.is_file():
                raise RuntimeError("拉取结果缺少 metadata.json，请重试导出。")
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            files = meta.get("files") or []
            for rel in files:
                if rel.startswith("/") or ".." in Path(rel).parts or not (pulled / rel).exists():
                    raise RuntimeError(f"录制文件不完整，缺少：{rel}")
            if meta.get("session_state") == "recording":
                raise RuntimeError("设备仍在保存中，请等待 2 秒后重试导出。")

            rec_kind = meta.get("recording_kind") or kind
            if rec_kind == "calibration" or kind == "calibration":
                dest = batch_root / "标定视频" / session_name
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.move(str(pulled), str(dest))
                saved_ok = meta.get("wrist_calibration_status") == "saved"
                msg = (
                    f"✓ 30 秒腕带标定已保存至 {batch_name}/标定视频/{session_name}，PICO 腕带参数已锁定。"
                    if saved_ok
                    else f"⚠ 标定视频已保存至 {batch_name}/标定视频/{session_name}，但参数未锁定，请保持双腕与 Tracker 可见后重录。"
                )
                result = {"session": session_name, "kind": "calibration", "accepted": saved_ok, "quality_flag": "ok" if saved_ok else "calib_incomplete", "folder": str(dest), "reasons": [], "metrics": {}, "message": msg}
            elif ticket is not None:
                res = qc_and_archive.archive_episode(
                    pulled,
                    batch_root=batch_root,
                    batch_cfg=batch_cfg,
                    ticket=ticket,
                    episode_id=session_name,
                    expected_duration_s=expected_dur,
                    rejected=rejected,
                )
                m = res["metrics"]
                if res["accepted"]:
                    msg = f"✓ {ticket['condition']} · {ticket['hand_cn']} · {ticket['trial']} 质检通过（{m.get('actual_fps', 0)} fps，最大间隔 {m.get('max_frame_gap_ms', 0)} ms）"
                else:
                    msg = "✗ 本条未计入有效条数，已移入待复核：" + "；".join(res["reasons"])
                result = {**res, "session": session_name, "kind": "episode", "message": msg}
            else:
                dest = out_root / session_name
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.move(str(pulled), str(dest))
                vf = qc_and_archive.inspect_video_frames(dest)
                msg = f"✓ 已导出至 {dest.name}（实际 {vf['actual_fps']} fps，最大间隔 {vf['max_frame_gap_ms']} ms）"
                result = {"session": session_name, "kind": "single", "accepted": not vf["frame_drop_warning"], "quality_flag": "warn_frame_drop" if vf["frame_drop_warning"] else "ok", "folder": str(dest), "reasons": ["相机存在掉帧"] if vf["frame_drop_warning"] else [], "metrics": vf, "message": msg}

            with STATE.lock:
                STATE.exporting = False
                STATE.export_error = ""
                STATE.last_export = result
        finally:
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
    except Exception as exc:
        with STATE.lock:
            STATE.exporting = False
            STATE.export_error = str(exc)
            STATE.last_export = {
                "session": session_name,
                "kind": kind,
                "accepted": False,
                "quality_flag": "export_error",
                "reasons": [str(exc)],
                "metrics": {},
                "message": f"导出失败：{exc}",
            }


def _run_align_job(batch_name: str) -> None:
    try:
        src = STATE.output_root() / batch_name
        dst = STATE.output_root() / f"{batch_name}_时间对齐修复版"

        def on_prog(done: int, total: int, msg: str) -> None:
            with STATE.lock:
                STATE.align_progress["done"] = done
                STATE.align_progress["total"] = total
                STATE.align_progress["message"] = msg

        summary = aligner_v3.run_batch_alignment(src, dst, progress_cb=on_prog)
        with STATE.lock:
            STATE.align_running = False
            STATE.align_progress["done"] = summary["total_episodes"]
            STATE.align_progress["total"] = summary["total_episodes"]
            STATE.align_progress["message"] = f"✓ 对齐完成！共处理 {summary['total_episodes']} 条，批次手部延迟中位 {summary['dt_hand_default_ms']} ms。"
            STATE.align_progress["summary"] = summary
            STATE.align_progress["error"] = ""
    except Exception as exc:
        with STATE.lock:
            STATE.align_running = False
            STATE.align_progress["error"] = str(exc)
            STATE.align_progress["message"] = f"对齐失败：{exc}"


class StudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return  # Keep terminal clean

    def _send_json(self, obj: object, code: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        data = self.rfile.read(min(length, 2_000_000))
        return json.loads(data.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/config":
            batch_cfg = STATE.active_batch_cfg()
            batch_root = STATE.output_root() / str(batch_cfg.get("batch_name") or STATE.settings.get("active_batch"))
            progress = []
            for grp in batch_cfg.get("groups", []):
                done = qc_and_archive.count_group_done(batch_root, grp) if batch_root.is_dir() else 0
                nxt = qc_and_archive.next_ticket(batch_root, grp, batch_cfg["batch_name"], batch_cfg.get("task_prefix", "task"))
                progress.append({
                    "id": grp["id"],
                    "condition": grp["condition"],
                    "hand": grp["hand"],
                    "hand_cn": qc_and_archive.hand_cn(grp["hand"]),
                    "quota": int(grp.get("quota", 25)),
                    "done": done,
                    "next_trial": nxt["trial"] if nxt else "已完成",
                    "next_ticket": nxt,
                })
            apk_path = adb_bridge.find_apk(STUDIO_DIR)
            self._send_json({
                "settings": STATE.settings,
                "active_batch_cfg": batch_cfg,
                "group_progress": progress,
                "apk_available": apk_path is not None,
                "apk_path": str(apk_path) if apk_path else "",
                "demo_mode": STATE.demo_mode,
                "system": platform.system(),
            })
            return

        if path == "/api/adb/devices":
            info = adb_bridge.list_devices(STUDIO_DIR)
            info["connected_serial"] = STATE.serial
            info["active"] = STATE.active
            self._send_json(info)
            return

        if path == "/api/status":
            now = time.monotonic()
            with STATE.lock:
                demo_mode = STATE.demo_mode
                active = STATE.active
                exporting = STATE.exporting
                last_seen = STATE.last_seen
                cached_status = STATE.last_status
                err_msg = STATE.last_status_error
                reconnecting = STATE.reconnecting
                reconnect_count = STATE.reconnect_count
                serial = STATE.serial
                model = STATE.model
                rgb_fps_est = STATE.rgb_fps_est
                pose_fps_est = STATE.pose_fps_est
                last_export = STATE.last_export
                export_error = STATE.export_error
                align_running = STATE.align_running
                align_progress = STATE.align_progress

            if demo_mode:
                live = STATE.demo.snapshot()
                err_msg = ""
                online = True
            else:
                grace = 15.0 if exporting else 8.0
                online = bool(active and cached_status is not None and (now - last_seen < grace))
                live = cached_status if online else None

            studio_info = {
                "demo_mode": demo_mode,
                "active": active,
                "serial": serial,
                "model": model,
                "online": online,
                "reconnecting": bool(active and not demo_mode and reconnecting and not online),
                "reconnect_count": reconnect_count,
                "rgb_fps_est": 60.0 if demo_mode else rgb_fps_est,
                "pose_fps_est": 90.0 if demo_mode else pose_fps_est,
                "exporting": exporting,
                "last_export": last_export,
                "export_error": export_error,
                "align_running": align_running,
                "align_progress": align_progress,
                "error": err_msg,
            }
            self._send_json({"device": live, "studio": studio_info})
            return

        if path == "/api/frame.jpg":
            if STATE.demo_mode:
                img_bytes, seq = STATE.demo.render_svg_frame()
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(img_bytes)))
                self.send_header("X-Ego-Frame-Sequence", seq)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(img_bytes)
                return
            with STATE.lock:
                active = STATE.active
                jpg = STATE.last_frame_jpg
                seq = STATE.last_frame_seq
            if not active:
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "not_connected")
                return
            if jpg is None:
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "frame_unavailable")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.send_header("X-Ego-Frame-Sequence", seq)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpg)
            return

        if path == "/api/batches":
            batches = qc_and_archive.scan_batches(STATE.output_root(), STATE.settings)
            self._send_json({"output_root": str(STATE.output_root()), "batches": batches})
            return

        if path == "/api/batches/export_template":
            batch_name = (qs.get("batch") or [STATE.settings.get("active_batch", "")])[0]
            cfg = qc_and_archive.normalize_batch_cfg(STATE.active_batch_cfg(batch_name))
            raw = json.dumps(cfg, ensure_ascii=False, indent=2).encode("utf-8")
            fname_enc = urllib.parse.quote(f"{cfg['batch_name']}_任务模板.json")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Disposition", f"attachment; filename=\"task_template.json\"; filename*=UTF-8''{fname_enc}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/batch/episodes":
            batch_name = (qs.get("batch") or [STATE.settings.get("active_batch", "")])[0]
            bdir = STATE.output_root() / batch_name
            if not bdir.is_dir():
                self._send_json({"batch_dir": str(bdir), "total_valid": 0, "ok_count": 0, "warn_count": 0, "rejected_count": 0, "episodes": [], "rejected": []})
                return
            self._send_json(qc_and_archive.list_batch_episodes(bdir))
            return

        if path == "/api/align/status":
            with STATE.lock:
                self._send_json({"running": STATE.align_running, **STATE.align_progress})
            return

        if path == "/api/video":
            raw_p = (qs.get("path") or [""])[0]
            try:
                target = Path(raw_p).resolve()
                root_res = STATE.output_root().resolve()
                target.relative_to(root_res)
                if not target.is_file():
                    self.send_error(404, "video_not_found")
                    return
            except Exception:
                self.send_error(403, "forbidden")
                return

            file_size = target.stat().st_size
            rng = self.headers.get("Range", "")
            start, end = 0, file_size - 1
            status_code = 200
            if rng.startswith("bytes="):
                spec = rng[6:].split(",")[0].strip()
                if "-" in spec:
                    s_part, e_part = spec.split("-", 1)
                    if s_part:
                        start = int(s_part)
                    if e_part:
                        end = min(file_size - 1, int(e_part))
                    status_code = 206
            length = max(0, end - start + 1)
            self.send_response(status_code)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status_code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(target, "rb") as f:
                f.seek(start)
                rem = length
                while rem > 0:
                    chunk = f.read(min(262144, rem))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    rem -= len(chunk)
            return

        # Serve static files under WEB_DIR
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = (WEB_DIR / rel).resolve()
        try:
            file_path.relative_to(WEB_DIR.resolve())
        except ValueError:
            self.send_error(403)
            return
        if not file_path.is_file():
            self.send_error(404)
            return
        ctype, _ = mimetypes.guess_type(str(file_path))
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json({"ok": False, "error": f"JSON 解析失败：{exc}"}, 400)
            return

        try:
            if path == "/api/demo":
                enabled = bool(body.get("enabled", False))
                with STATE.lock:
                    STATE.demo_mode = enabled
                    STATE.demo = adb_bridge.DemoSimulator()
                self._send_json({"ok": True, "demo_mode": STATE.demo_mode})
                return

            if path == "/api/config":
                s = STATE.settings
                for k in ("output_root", "operator_name", "active_batch", "prep_seconds", "duration_seconds", "auto_export", "auto_loop", "voice_enabled"):
                    if k in body:
                        s[k] = body[k]
                if "batch_cfg" in body and isinstance(body["batch_cfg"], dict):
                    norm = qc_and_archive.normalize_batch_cfg(body["batch_cfg"])
                    s.setdefault("batches", {})[norm["batch_name"]] = norm
                    s["active_batch"] = norm["batch_name"]
                qc_and_archive.save_settings(STUDIO_DIR, s)
                self._send_json({"ok": True, "settings": s})
                return

            if path == "/api/batches/import_template":
                raw_tpl = body.get("template") if isinstance(body.get("template"), dict) else body
                norm = qc_and_archive.normalize_batch_cfg(raw_tpl)
                s = STATE.settings
                s.setdefault("batches", {})[norm["batch_name"]] = norm
                s["active_batch"] = norm["batch_name"]
                qc_and_archive.save_settings(STUDIO_DIR, s)
                self._send_json({"ok": True, "batch_cfg": norm, "settings": s})
                return

            if path == "/api/batches/delete_preset":
                bname = str(body.get("batch_name") or "").strip()
                qc_and_archive.delete_batch_preset(STUDIO_DIR, STATE.settings, bname)
                self._send_json({"ok": True, "settings": STATE.settings})
                return

            if path == "/api/adb/connect":
                serial = str(body.get("serial") or "")
                res = adb_bridge.connect_device(serial=serial, local_port=STATE.local_port, studio_dir=STUDIO_DIR)
                with STATE.lock:
                    STATE.demo_mode = False
                    STATE.active = True
                    STATE.serial = str(res["serial"])
                    STATE.model = str(res.get("model") or "PICO")
                    STATE.last_seen = 0.0
                    STATE.prev_sample_t = 0.0
                    STATE.consec_errors = 0
                    STATE.reconnecting = False
                    STATE.last_status_error = ""
                    STATE.last_frame_jpg = None
                self._send_json({"ok": True, **res})
                return

            if path == "/api/adb/disconnect":
                with STATE.lock:
                    STATE.active = False
                    STATE.serial = ""
                    STATE.model = ""
                    STATE.last_status = None
                    STATE.last_frame_jpg = None
                    STATE.consec_errors = 0
                    STATE.reconnecting = False
                self._send_json({"ok": True})
                return

            if path == "/api/adb/install_apk":
                serial = str(body.get("serial") or STATE.serial or "")
                res = adb_bridge.install_apk(serial=serial, studio_dir=STUDIO_DIR)
                self._send_json({"ok": True, **res})
                return

            if path == "/api/adb/wake":
                serial = str(body.get("serial") or STATE.serial or "")
                res = adb_bridge.wake_headset(serial=serial, local_port=STATE.local_port, studio_dir=STUDIO_DIR)
                with STATE.lock:
                    STATE.demo_mode = False
                    STATE.active = True
                    STATE.serial = str(res["serial"])
                    STATE.model = str(res.get("model") or "PICO")
                    STATE.consec_errors = 0
                    STATE.reconnecting = False
                self._send_json({"ok": True, **res})
                return

            if path == "/api/adb/restart_app":
                serial = str(body.get("serial") or STATE.serial or "")
                res = adb_bridge.restart_app(serial=serial, local_port=STATE.local_port, studio_dir=STUDIO_DIR)
                with STATE.lock:
                    STATE.demo_mode = False
                    STATE.active = True
                    STATE.serial = str(res["serial"])
                    STATE.model = str(res.get("model") or "PICO")
                    STATE.last_seen = 0.0
                    STATE.prev_sample_t = 0.0
                    STATE.consec_errors = 0
                    STATE.reconnecting = False
                    STATE.last_frame_jpg = None
                self._send_json({"ok": True, **res})
                return

            if path == "/api/command":
                action = str(body.get("action") or "")
                ticket = body.get("ticket")
                if STATE.demo_mode:
                    cmd_id, resp = STATE.demo.trigger(action)
                    self._send_json({"ok": True, "command_id": cmd_id, "resp": resp})
                    return
                if not STATE.active:
                    raise RuntimeError("请先连接 PICO 设备（或开启演示模式）。")
                if action == "start" and ticket and body.get("push_config", True):
                    cfg_json = qc_and_archive.build_capture_config(
                        ticket,
                        operator_name=str(STATE.settings.get("operator_name") or ""),
                        note=str(body.get("note") or ""),
                    )
                    adb_bridge.push_capture_config(STATE.serial, cfg_json, studio_dir=STUDIO_DIR)
                with STATE.bridge_lock:
                    cmd_id, resp = adb_bridge.send_command(
                        action,
                        local_port=STATE.local_port,
                        serial=STATE.serial,
                        studio_dir=STUDIO_DIR,
                    )
                self._send_json({"ok": True, "command_id": cmd_id, "resp": resp})
                return

            if path == "/api/export":
                session_name = str(body.get("session") or "")
                if not session_name:
                    raise ValueError("缺少 session 名称")
                with STATE.lock:
                    if STATE.exporting:
                        self._send_json({"ok": False, "error": "当前正在导出上一条，请稍候。"}, 409)
                        return
                    STATE.exporting = True
                    STATE.export_error = ""
                kind = str(body.get("kind") or "episode")
                ticket = body.get("ticket")
                expected_dur = float(body.get("expected_duration_s") or 0.0)
                rejected = bool(body.get("rejected", False))
                th = threading.Thread(
                    target=_run_export_job,
                    args=(session_name, kind, ticket, expected_dur, rejected),
                    daemon=True,
                )
                th.start()
                self._send_json({"ok": True, "accepted": True}, 202)
                return

            if path == "/api/undo":
                folder = Path(str(body.get("folder") or ""))
                batch_name = str(body.get("batch_name") or STATE.settings.get("active_batch"))
                batch_cfg = STATE.settings.get("batches", {}).get(batch_name) or STATE.active_batch_cfg()
                batch_root = STATE.output_root() / batch_name
                dest = qc_and_archive.undo_episode(folder, batch_root, batch_cfg)
                self._send_json({"ok": True, "moved_to": dest})
                return

            if path == "/api/batch/align":
                batch_name = str(body.get("batch_name") or STATE.settings.get("active_batch"))
                with STATE.lock:
                    if STATE.align_running:
                        self._send_json({"ok": False, "error": "时间对齐任务正在运行中。"}, 409)
                        return
                    STATE.align_running = True
                    STATE.align_progress = {"done": 0, "total": 0, "message": "准备启动一键时间对齐…", "summary": None, "error": ""}
                th = threading.Thread(target=_run_align_job, args=(batch_name,), daemon=True)
                th.start()
                self._send_json({"ok": True, "accepted": True}, 202)
                return

            if path == "/api/open_folder":
                sub = str(body.get("sub") or "")
                target = STATE.output_root() / sub if sub else STATE.output_root()
                _open_in_file_manager(target)
                self._send_json({"ok": True, "path": str(target)})
                return

            self._send_json({"ok": False, "error": "unknown_endpoint"}, 404)
        except Exception as exc:
            self._send_json({"ok": False, "error": str(exc)}, 400)


def _device_poller_loop() -> None:
    """Single serialized poller + auto-reconnect watchdog for PICO HTTP bridge."""
    next_frame_poll = 0.0
    while True:
        try:
            with STATE.lock:
                active = STATE.active
                demo_mode = STATE.demo_mode
                local_port = STATE.local_port
                serial = STATE.serial
                exporting = STATE.exporting
            if not active or demo_mode:
                time.sleep(0.2)
                continue

            now = time.monotonic()
            live = None
            status_err = ""
            with STATE.bridge_lock:
                try:
                    live = adb_bridge.fetch_status(local_port, timeout=2.2)
                except Exception as exc:
                    status_err = str(exc)

            if live is not None:
                with STATE.lock:
                    STATE.last_status = live
                    STATE.last_seen = now
                    STATE.consec_errors = 0
                    STATE.reconnecting = False
                    STATE.last_status_error = ""
                    dt = now - STATE.prev_sample_t
                    if dt >= 0.9 and STATE.prev_sample_t > 0:
                        dv = live.get("video_frames", 0) - STATE.prev_vframes
                        dp = live.get("pose_frames", 0) - STATE.prev_pframes
                        if dv >= 0:
                            STATE.rgb_fps_est = round(dv / dt, 1)
                        if dp >= 0:
                            STATE.pose_fps_est = round(dp / dt, 1)
                        STATE.prev_vframes = live.get("video_frames", 0)
                        STATE.prev_pframes = live.get("pose_frames", 0)
                        STATE.prev_sample_t = now
                    elif STATE.prev_sample_t == 0:
                        STATE.prev_sample_t = now
                        STATE.prev_vframes = live.get("video_frames", 0)
                        STATE.prev_pframes = live.get("pose_frames", 0)

                frame_interval = 0.65 if live.get("recording") else 0.25
                if (not exporting) and (now >= next_frame_poll):
                    next_frame_poll = now + frame_interval
                    with STATE.bridge_lock:
                        try:
                            jpg, seq = adb_bridge.fetch_frame_jpg(local_port, timeout=1.5)
                            with STATE.lock:
                                STATE.last_frame_jpg = jpg
                                if seq != STATE.last_frame_seq or not seq:
                                    STATE.last_frame_seq = seq
                                    STATE.last_frame_ts = time.monotonic()
                        except Exception:
                            pass
            else:
                should_reconnect = False
                relaunch = False
                with STATE.lock:
                    STATE.consec_errors += 1
                    STATE.last_status_error = status_err
                    if STATE.consec_errors >= 3 and (now - STATE.last_reconnect_attempt >= 3.0):
                        STATE.reconnecting = True
                        STATE.last_reconnect_attempt = now
                        should_reconnect = True
                        relaunch = STATE.consec_errors >= 12
                if should_reconnect:
                    res = adb_bridge.ensure_forward(
                        serial=serial,
                        local_port=local_port,
                        studio_dir=STUDIO_DIR,
                        relaunch_if_dead=relaunch,
                    )
                    if res.get("ok"):
                        with STATE.lock:
                            STATE.serial = str(res["serial"])
                            STATE.model = str(res.get("model") or STATE.model or "PICO")
                            STATE.reconnect_count += 1
        except Exception:
            pass
        time.sleep(0.15)


def main() -> None:
    parser = argparse.ArgumentParser(description="PICO 数采工作台本地服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    threading.Thread(target=_device_poller_loop, daemon=True).start()

    server = None
    chosen_port = args.port
    for candidate in range(args.port, args.port + 12):
        try:
            server = ThreadingHTTPServer((args.host, candidate), StudioHandler)
            chosen_port = candidate
            break
        except OSError:
            continue
    if server is None:
        raise RuntimeError(f"端口 {args.port}..{args.port + 11} 均已被占用")

    url = f"http://{args.host}:{chosen_port}"
    print(f"PICO 数采工作台已启动：{url}", flush=True)
    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭 PICO 数采工作台…")
        server.shutdown()


if __name__ == "__main__":
    main()
