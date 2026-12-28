#!/usr/bin/env python3
"""Flexible batch plan management, upgraded camera+tracking QC, and episode archival."""

from __future__ import annotations

import csv
import json
import math
import shutil
import statistics
from pathlib import Path
from typing import Dict, List, Optional, Tuple


DEFAULT_OUTPUT_ROOT = str(Path.home() / "Desktop" / "PICO数采数据")

DEFAULT_SETTINGS = {
    "output_root": DEFAULT_OUTPUT_ROOT,
    "operator_name": "",
    "active_batch": "杯子放置_100条_20261029",
    "prep_seconds": 10,
    "duration_seconds": 10,
    "auto_export": True,
    "auto_loop": True,
    "voice_enabled": True,
    "batches": {
        "杯子放置_100条_20261029": {
            "batch_name": "杯子放置_100条_20261029",
            "task_prefix": "cup",
            "default_duration_s": 10,
            "require_tracker": True,
            "require_frame_drop_qc": True,
            "groups": [
                {"id": "g0", "condition": "正确", "hand": "left", "prefix": "L", "quota": 25, "description": "正确示范：左手将杯子放到桌面空位，松手并收回手"},
                {"id": "g1", "condition": "正确", "hand": "right", "prefix": "R", "quota": 25, "description": "正确示范：右手将杯子放到桌面空位，松手并收回手"},
                {"id": "g2", "condition": "错误_放手机", "hand": "left", "prefix": "L", "quota": 25, "description": "错误示范：左手将杯子放到手机上，松手并收回手"},
                {"id": "g3", "condition": "错误_放手机", "hand": "right", "prefix": "R", "quota": 25, "description": "错误示范：右手将杯子放到手机上，松手并收回手"},
            ],
        },
        "通用双手抓放_新批次": {
            "batch_name": "通用双手抓放_新批次",
            "task_prefix": "pick_place",
            "default_duration_s": 10,
            "require_tracker": True,
            "require_frame_drop_qc": True,
            "groups": [
                {"id": "g0", "condition": "正常抓取", "hand": "left", "prefix": "L", "quota": 25, "description": "左手完成抓取并放置目标物体，松手收回"},
                {"id": "g1", "condition": "正常抓取", "hand": "right", "prefix": "R", "quota": 25, "description": "右手完成抓取并放置目标物体，松手收回"},
            ],
        },
        "双手协同_示例任务": {
            "batch_name": "双手协同_示例任务",
            "task_prefix": "bimanual",
            "default_duration_s": 15,
            "require_tracker": True,
            "require_frame_drop_qc": True,
            "groups": [
                {"id": "g0", "condition": "双手协同", "hand": "both", "prefix": "B", "quota": 50, "description": "双手协同完成动作后双双松手收回（示例任务，可复制修改）"},
            ],
        },
    },
}


def default_prefix(hand: str) -> str:
    return {"left": "L", "right": "R", "both": "B"}.get(hand, "B")


def hand_cn(hand: str) -> str:
    return {"left": "左手", "right": "右手", "both": "双手"}.get(hand, "双手")


def normalize_batch_cfg(raw: dict) -> dict:
    """Validate and normalize any task/batch template config for cross-PC portability."""
    bname = str(raw.get("batch_name") or "").strip()
    if not bname:
        raise ValueError("任务模板缺少 batch_name")
    task_prefix = str(raw.get("task_prefix") or "task").strip() or "task"
    try:
        def_dur = int(raw.get("default_duration_s", 10))
    except Exception:
        def_dur = 10
    if def_dur not in (0, 5, 10, 15, 20, 30, 60):
        def_dur = max(0, min(600, def_dur))
    req_tracker = bool(raw.get("require_tracker", True))
    req_drop = bool(raw.get("require_frame_drop_qc", True))

    raw_groups = raw.get("groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        raise ValueError("任务模板至少需要 1 个分组")
    groups: List[dict] = []
    for idx, grp in enumerate(raw_groups):
        if not isinstance(grp, dict):
            continue
        cond = str(grp.get("condition") or f"阶段{idx + 1}").strip() or f"阶段{idx + 1}"
        hand = str(grp.get("hand") or "both").strip().lower()
        if hand not in ("left", "right", "both"):
            hand = "both"
        prefix = str(grp.get("prefix") or default_prefix(hand)).strip() or default_prefix(hand)
        try:
            quota = max(1, min(9999, int(grp.get("quota") or 25)))
        except Exception:
            quota = 25
        groups.append({
            "id": str(grp.get("id") or f"g{idx}"),
            "condition": cond,
            "hand": hand,
            "prefix": prefix,
            "quota": quota,
            "description": str(grp.get("description") or "").strip(),
        })
    if not groups:
        raise ValueError("任务模板分组格式无效")
    return {
        "batch_name": bname,
        "task_prefix": task_prefix,
        "default_duration_s": def_dur,
        "require_tracker": req_tracker,
        "require_frame_drop_qc": req_drop,
        "groups": groups,
    }


def load_settings(studio_dir: Path) -> dict:
    cfg_path = studio_dir / "studio_settings.json"
    if not cfg_path.is_file():
        save_settings(studio_dir, DEFAULT_SETTINGS)
        return json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return json.loads(json.dumps(DEFAULT_SETTINGS))
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    for k, v in data.items():
        if k == "batches" and isinstance(v, dict) and len(v) > 0:
            merged["batches"] = {}
            for bname, bcfg in v.items():
                try:
                    norm = normalize_batch_cfg({**bcfg, "batch_name": bname})
                    merged["batches"][norm["batch_name"]] = norm
                except Exception:
                    pass
        else:
            merged[k] = v
    if not merged["batches"]:
        merged["batches"] = json.loads(json.dumps(DEFAULT_SETTINGS["batches"]))
    if merged.get("active_batch") not in merged["batches"]:
        merged["active_batch"] = next(iter(merged["batches"].keys()))
    return merged


def save_settings(studio_dir: Path, settings: dict) -> dict:
    cfg_path = studio_dir / "studio_settings.json"
    cfg_path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    return settings


def delete_batch_preset(studio_dir: Path, settings: dict, batch_name: str) -> dict:
    """Remove a task template from settings without deleting recorded files on disk."""
    batches = settings.get("batches", {})
    if batch_name not in batches:
        raise KeyError(f"找不到任务模板：{batch_name}")
    if len(batches) <= 1:
        raise ValueError("至少需要保留 1 个任务模板。")
    del batches[batch_name]
    if settings.get("active_batch") == batch_name:
        settings["active_batch"] = next(iter(batches.keys()))
    save_settings(studio_dir, settings)
    return settings


def make_trial(prefix: str, number: int) -> str:
    return f"{prefix}{number:03d}"


def episode_folder(batch_root: Path, group: dict, number: int) -> Path:
    return batch_root / group["condition"] / hand_cn(group["hand"]) / make_trial(group.get("prefix") or default_prefix(group["hand"]), number)


def count_group_done(batch_root: Path, group: dict) -> int:
    quota = int(group.get("quota", 25))
    cnt = 0
    for n in range(1, quota + 1):
        if (episode_folder(batch_root, group, n) / "label.json").is_file():
            cnt += 1
    return cnt


def next_ticket(batch_root: Path, group: dict, batch_name: str, task_prefix: str = "task") -> Optional[dict]:
    quota = int(group.get("quota", 25))
    prefix = group.get("prefix") or default_prefix(group["hand"])
    for n in range(1, quota + 1):
        dest = episode_folder(batch_root, group, n)
        if not dest.exists():
            trial = make_trial(prefix, n)
            return {
                "batch_name": batch_name,
                "group_id": group["id"],
                "condition": group["condition"],
                "hand": group["hand"],
                "hand_cn": hand_cn(group["hand"]),
                "prefix": prefix,
                "number": n,
                "quota": quota,
                "trial": trial,
                "identifier": f"{task_prefix}_{group['condition']}_{group['hand']}_{trial}",
                "description": group.get("description", ""),
            }
    return None


def build_capture_config(ticket: dict, operator_name: str = "", note: str = "") -> dict:
    notes = (
        f"batch_id={ticket['batch_name']}; target_hand={ticket['hand']}; "
        f"condition={ticket['condition']}; trial={ticket['trial']}; recording_control=studio_batch"
    )
    clean_note = str(note or "").strip().replace("\n", " ")
    if clean_note:
        notes += f"; note={clean_note}"
    return {
        "task_id": ticket["identifier"],
        "task_description": ticket.get("description") or f"{ticket['condition']}：{ticket['hand_cn']} {ticket['trial']}",
        "operator_name": operator_name,
        "notes": notes,
    }


def inspect_video_frames(ep_dir: Path, requested_fps: Optional[int] = None) -> Dict[str, object]:
    """Read video_frames.txt hardware capture timestamps to detect frame drops & jitter."""
    if requested_fps is None:
        meta_path = ep_dir / "metadata.json"
        if meta_path.is_file():
            try:
                requested_fps = int(json.loads(meta_path.read_text(encoding="utf-8")).get("requested_camera_fps") or 60)
            except Exception:
                requested_fps = 60
        else:
            requested_fps = 60
    req_fps = int(requested_fps)

    vf_path = ep_dir / "video_frames.txt"
    if not vf_path.is_file():
        return {
            "requested_camera_fps": req_fps,
            "video_frames_rows": 0,
            "actual_fps": 0.0,
            "median_dt_ms": 0.0,
            "max_frame_gap_ms": 0.0,
            "jitter_pp_ms": 0.0,
            "frame_drop_warning": True,
        }
    cap_ns: List[int] = []
    mono: List[float] = []
    with open(vf_path, "r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split()
            if len(parts) < 5:
                continue
            cap_ns.append(int(parts[3]))
            mono.append(float(parts[4]))

    if len(cap_ns) < 2:
        return {
            "requested_camera_fps": req_fps,
            "video_frames_rows": len(cap_ns),
            "actual_fps": 0.0,
            "median_dt_ms": 0.0,
            "max_frame_gap_ms": 0.0,
            "jitter_pp_ms": 0.0,
            "frame_drop_warning": True,
        }

    dts_ms = [(cap_ns[i + 1] - cap_ns[i]) * 1e-6 for i in range(len(cap_ns) - 1)]
    span_s = max(1e-6, (cap_ns[-1] - cap_ns[0]) * 1e-9)
    actual_fps = (len(cap_ns) - 1) / span_s
    med_dt_ms = statistics.median(dts_ms)
    max_gap_ms = max(dts_ms)

    rel_cap = [(c - cap_ns[0]) * 1e-9 for c in cap_ns]
    diffs = [mono[i] - rel_cap[i] for i in range(len(cap_ns))]
    jitter_pp_ms = (max(diffs) - min(diffs)) * 1000.0
    if req_fps <= 35:
        warn = (max_gap_ms > 80.0) or (actual_fps < 28.5) or (actual_fps > 31.5)
    else:
        warn = (max_gap_ms > 80.0) or (actual_fps < 40.0)
    return {
        "requested_camera_fps": req_fps,
        "video_frames_rows": len(cap_ns),
        "actual_fps": round(actual_fps, 2),
        "median_dt_ms": round(med_dt_ms, 2),
        "max_frame_gap_ms": round(max_gap_ms, 1),
        "jitter_pp_ms": round(jitter_pp_ms, 1),
        "frame_drop_warning": warn,
    }


def run_episode_qc(
    ep_dir: Path,
    target_hand: str,
    expected_duration_s: float = 0.0,
    rejected: bool = False,
    require_tracker: bool = True,
    require_frame_drop_qc: bool = True,
) -> Dict[str, object]:
    """Run full tracking + camera drop-frame QC on a recorded episode (left, right, or both)."""
    reasons: List[str] = []
    metrics: Dict[str, object] = {}

    if rejected:
        reasons.append("用户标记本条重录")

    meta_path = ep_dir / "metadata.json"
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "accepted": False,
            "quality_flag": "error_metadata",
            "reasons": [f"metadata.json 读取失败：{exc}"],
            "metrics": {},
        }

    duration = float(meta.get("duration_seconds") or 0.0)
    metrics["duration_seconds"] = round(duration, 2)
    if expected_duration_s > 0:
        lo = max(1.5, expected_duration_s - 1.5)
        hi = expected_duration_s + 3.0
        if duration < lo or duration > hi:
            reasons.append(f"录制时长 ({duration:.1f}s) 偏离目标 {expected_duration_s:.0f}s")

    if meta.get("session_state") != "complete" or meta.get("video_status") != "saved":
        reasons.append("录制未正常完成")

    mp4_path = ep_dir / "internal.mp4"
    if not mp4_path.is_file() or mp4_path.stat().st_size == 0:
        reasons.append("缺少有效视频 internal.mp4")

    # Camera frame-drop & jitter QC
    req_fps = int(meta.get("requested_camera_fps") or 60)
    vf_stats = inspect_video_frames(ep_dir, requested_fps=req_fps)
    metrics.update(vf_stats)
    if require_frame_drop_qc and vf_stats["frame_drop_warning"]:
        reasons.append(
            f"相机帧率/掉帧异常（目标 {req_fps} fps，实际 {vf_stats['actual_fps']:.1f} fps，最大帧间隔 {vf_stats['max_frame_gap_ms']:.0f} ms）"
        )

    hands_to_check = ["left", "right"] if target_hand == "both" else [target_hand]

    # 26-joint hand validity check per checked hand
    jv_path = ep_dir / "joint_validity.txt"
    jv_lines: List[List[str]] = []
    if jv_path.is_file():
        with open(jv_path, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if s and not s.startswith("#"):
                    parts = s.split()
                    if len(parts) >= 11:
                        jv_lines.append(parts)

    min_valid_frames: Optional[int] = None
    min_coverage: Optional[float] = None
    for side in hands_to_check:
        side_label = "左手" if side == "left" else "右手"
        col = 7 if side == "left" else 8
        full_indices: List[int] = []
        for idx_row, parts in enumerate(jv_lines):
            try:
                if int(parts[col]) == 67108863:
                    full_indices.append(idx_row)
            except ValueError:
                pass
        active_span = (full_indices[-1] - full_indices[0] + 1) if full_indices else 0
        coverage = (len(full_indices) / max(1, active_span)) if full_indices else 0.0
        metrics[f"{side}_valid_frames"] = len(full_indices)
        metrics[f"{side}_valid_ratio"] = round(coverage, 3)
        min_valid_frames = len(full_indices) if min_valid_frames is None else min(min_valid_frames, len(full_indices))
        min_coverage = coverage if min_coverage is None else min(min_coverage, coverage)
        if len(full_indices) < 60:
            reasons.append(f"{side_label}完整 26 关节有效帧过少 ({len(full_indices)} 帧)")
        elif coverage < 0.80:
            reasons.append(f"{side_label}动作区间手追丢失较多 (覆盖率 {coverage * 100:.0f}%)")

    metrics["full_hand_valid_frames"] = int(min_valid_frames or 0)
    metrics["active_window_valid_ratio"] = round(float(min_coverage or 0.0), 3)

    # ROS EEF + optional Tracker fusion check per checked hand
    eef_path = ep_dir / "ros" / "eef_camera.csv"
    eef_counts: Dict[str, Dict[str, int]] = {
        h: {"valid_raw": 0, "forward_ok": 0, "fused_ok": 0} for h in hands_to_check
    }
    if eef_path.is_file():
        with open(eef_path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                h = row.get("hand")
                if h not in eef_counts or row.get("valid") != "1":
                    continue
                if row.get("stream") == "pico_raw":
                    try:
                        vals = [float(row[k]) for k in ("x", "y", "z", "qx", "qy", "qz", "qw")]
                        if all(math.isfinite(v) for v in vals):
                            eef_counts[h]["valid_raw"] += 1
                            if vals[0] > 0:
                                eef_counts[h]["forward_ok"] += 1
                    except (ValueError, KeyError):
                        pass
                elif row.get("stream") == "fused" and row.get("source") == "tracker_root_pico_fingers":
                    eef_counts[h]["fused_ok"] += 1

    min_raw = min(eef_counts[h]["valid_raw"] for h in hands_to_check)
    min_fwd = min(eef_counts[h]["forward_ok"] for h in hands_to_check)
    min_fused = min(eef_counts[h]["fused_ok"] for h in hands_to_check)
    metrics["eef_valid_frames"] = min_raw
    metrics["camera_forward_frames"] = min_fwd
    metrics["tracker_full_fusion_frames"] = min_fused

    for h in hands_to_check:
        side_label = "左手" if h == "left" else "右手"
        vr = eef_counts[h]["valid_raw"]
        fw = eef_counts[h]["forward_ok"]
        fu = eef_counts[h]["fused_ok"]
        if vr < 60:
            reasons.append(f"{side_label}有效 EEF 帧不足 ({vr} 帧)")
        if vr > 0 and (fw / vr) < 0.90:
            reasons.append(f"{side_label}相机前方坐标检查未通过")
        if require_tracker and fu < 30:
            reasons.append(f"{side_label} Tracker 融合采样不足 ({fu} 帧)")

    if int(meta.get("tracking_origin_changes") or 0) > 0:
        reasons.append("录制期间追踪原点变化")

    accepted = len(reasons) == 0
    quality_flag = (
        "ok"
        if accepted
        else ("warn_frame_drop" if (require_frame_drop_qc and vf_stats["frame_drop_warning"]) else "qc_rejected")
    )
    return {
        "accepted": accepted,
        "quality_flag": quality_flag,
        "reasons": reasons,
        "metrics": metrics,
    }


def write_batch_index(batch_root: Path, batch_cfg: dict) -> int:
    batch_root.mkdir(parents=True, exist_ok=True)
    lines = ["condition,hand,trial,episode_id,folder"]
    count = 0
    for grp in batch_cfg.get("groups", []):
        quota = int(grp.get("quota", 25))
        for n in range(1, quota + 1):
            dest = episode_folder(batch_root, grp, n)
            lbl_path = dest / "label.json"
            if not lbl_path.is_file():
                continue
            try:
                lbl = json.loads(lbl_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if lbl.get("accepted") is True:
                prefix = grp.get("prefix") or default_prefix(grp["hand"])
                trial = make_trial(prefix, n)
                lines.append(",".join([grp["condition"], grp["hand"], trial, str(lbl.get("episode_id", "")), str(dest)]))
                count += 1
    index_path = batch_root / "有效数据索引.csv"
    index_path.write_text("\ufeff" + "\n".join(lines) + "\n", encoding="utf-8")
    return count


def archive_episode(
    source_dir: Path,
    batch_root: Path,
    batch_cfg: dict,
    ticket: dict,
    episode_id: str,
    expected_duration_s: float = 0.0,
    rejected: bool = False,
) -> dict:
    req_tracker = bool(batch_cfg.get("require_tracker", True))
    req_drop = bool(batch_cfg.get("require_frame_drop_qc", True))
    qc = run_episode_qc(
        source_dir,
        ticket["hand"],
        expected_duration_s=expected_duration_s,
        rejected=rejected,
        require_tracker=req_tracker,
        require_frame_drop_qc=req_drop,
    )
    accepted = bool(qc["accepted"])
    grp = next((g for g in batch_cfg["groups"] if g["id"] == ticket["group_id"]), None)
    if grp is None:
        grp = {"condition": ticket["condition"], "hand": ticket["hand"], "prefix": ticket["prefix"], "quota": ticket["quota"]}

    if accepted:
        dest = episode_folder(batch_root, grp, ticket["number"])
    else:
        dest = batch_root / "待复核" / ticket["condition"] / hand_cn(ticket["hand"]) / f"{ticket['trial']}_{episode_id}"

    if dest.exists():
        raise FileExistsError(f"目标编号目录已存在：{dest}")

    label = {
        "batch_id": batch_cfg["batch_name"],
        "group_id": ticket["group_id"],
        "trial": ticket["trial"],
        "number": ticket["number"],
        "condition": ticket["condition"],
        "target_hand": ticket["hand"],
        "episode_id": episode_id,
        "accepted": accepted,
        "quality_flag": qc["quality_flag"],
        "label_source": "studio_batch_qc",
        "qc_reasons": qc["reasons"],
        "capture_metrics": qc["metrics"],
    }
    (source_dir / "label.json").write_text(json.dumps(label, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source_dir), str(dest))
    # Persist batch plan JSON for portability across computers
    (batch_root / "批次计划.json").write_text(json.dumps(batch_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    write_batch_index(batch_root, batch_cfg)
    return {
        "ticket": ticket,
        "episode_id": episode_id,
        "folder": str(dest),
        "accepted": accepted,
        "quality_flag": qc["quality_flag"],
        "reasons": qc["reasons"],
        "metrics": qc["metrics"],
    }


def undo_episode(folder_path: Path, batch_root: Path, batch_cfg: dict, reason: str = "用户标记本条重录") -> str:
    if not folder_path.is_dir():
        raise FileNotFoundError(f"找不到目录：{folder_path}")
    lbl_path = folder_path / "label.json"
    lbl = json.loads(lbl_path.read_text(encoding="utf-8")) if lbl_path.is_file() else {}
    condition = str(lbl.get("condition") or folder_path.parent.parent.name)
    hand_folder = folder_path.parent.name
    inferred_hand = "left" if hand_folder == "左手" else ("right" if hand_folder == "右手" else "both")
    hand = str(lbl.get("target_hand") or inferred_hand)
    trial = str(lbl.get("trial") or folder_path.name)
    ep_id = str(lbl.get("episode_id") or "")

    dest = batch_root / "待复核" / condition / hand_cn(hand) / f"{trial}_重录_{ep_id}"
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(folder_path), str(dest))

    lbl["accepted"] = False
    lbl["quality_flag"] = "user_rejected"
    lbl["qc_reasons"] = [reason]
    (dest / "label.json").write_text(json.dumps(lbl, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    write_batch_index(batch_root, batch_cfg)
    return str(dest)


def scan_batches(output_root: Path, settings: dict) -> List[dict]:
    """List known & discovered batches inside output_root with alignment status."""
    seen = set()
    items: List[dict] = []

    def add_batch(name: str, cfg: Optional[dict] = None) -> None:
        if name in seen or name.endswith("_时间对齐修复版") or name in ("标定视频",):
            return
        seen.add(name)
        b_dir = output_root / name
        idx_file = b_dir / "有效数据索引.csv"
        aligned_dir = output_root / f"{name}_时间对齐修复版"
        aligned_summary = aligned_dir / "alignment_summary.json"
        ep_count = 0
        if idx_file.is_file():
            with open(idx_file, "r", encoding="utf-8-sig") as f:
                ep_count = sum(1 for _ in csv.DictReader(f))
        aligned_info = None
        if aligned_summary.is_file():
            try:
                aligned_info = json.loads(aligned_summary.read_text(encoding="utf-8"))
            except Exception:
                pass
        items.append({
            "batch_name": name,
            "exists": b_dir.is_dir(),
            "episode_count": ep_count,
            "aligned_exists": aligned_dir.is_dir(),
            "aligned_summary": aligned_info,
            "config": cfg,
        })

    for name, cfg in settings.get("batches", {}).items():
        add_batch(name, cfg)

    if output_root.is_dir():
        for child in sorted(output_root.iterdir()):
            if child.is_dir() and (child / "有效数据索引.csv").is_file():
                add_batch(child.name, None)
    return items


def list_batch_episodes(batch_dir: Path) -> Dict[str, object]:
    """Read episodes in a batch (from 有效数据索引.csv + 待复核) with live video/QC metrics."""
    episodes: List[dict] = []
    idx_path = batch_dir / "有效数据索引.csv"
    if idx_path.is_file():
        with open(idx_path, "r", encoding="utf-8-sig") as f:
            for i, row in enumerate(csv.DictReader(f), start=1):
                ep_dir = Path(row["folder"])
                if not ep_dir.is_dir():
                    # Fallback relative lookup if moved from another Mac/Windows machine!
                    alt = batch_dir / row["condition"] / hand_cn(row["hand"]) / row["trial"]
                    if alt.is_dir():
                        ep_dir = alt
                vf = inspect_video_frames(ep_dir) if ep_dir.is_dir() else {
                    "actual_fps": 0.0, "max_frame_gap_ms": 0.0, "jitter_pp_ms": 0.0, "frame_drop_warning": False, "video_frames_rows": 0
                }
                lbl = {}
                if (ep_dir / "label.json").is_file():
                    try:
                        lbl = json.loads((ep_dir / "label.json").read_text(encoding="utf-8"))
                    except Exception:
                        pass
                meta = {}
                if (ep_dir / "metadata.json").is_file():
                    try:
                        meta = json.loads((ep_dir / "metadata.json").read_text(encoding="utf-8"))
                    except Exception:
                        pass
                has_mp4 = (ep_dir / "internal.mp4").is_file()
                has_sync = (ep_dir / "aligned_video_sync.csv").is_file()
                flag = "warn_frame_drop" if vf["frame_drop_warning"] else "ok"
                episodes.append({
                    "idx": i,
                    "condition": row["condition"],
                    "hand": row["hand"],
                    "hand_cn": hand_cn(row["hand"]),
                    "trial": row["trial"],
                    "episode_id": row["episode_id"],
                    "folder": str(ep_dir),
                    "mp4_path": str(ep_dir / "internal.mp4") if has_mp4 else "",
                    "duration_s": round(float(meta.get("duration_seconds") or 0.0), 2),
                    "actual_fps": vf["actual_fps"],
                    "max_frame_gap_ms": vf["max_frame_gap_ms"],
                    "jitter_pp_ms": vf["jitter_pp_ms"],
                    "video_frames": vf["video_frames_rows"],
                    "pose_frames": int(meta.get("pose_frames") or 0),
                    "quality_flag": flag,
                    "accepted": True,
                    "qc_reasons": lbl.get("qc_reasons", []),
                    "has_aligned_sync": has_sync,
                })

    rejected_list: List[dict] = []
    review_dir = batch_dir / "待复核"
    if review_dir.is_dir():
        for lbl_file in sorted(review_dir.rglob("label.json")):
            ep_dir = lbl_file.parent
            try:
                lbl = json.loads(lbl_file.read_text(encoding="utf-8"))
            except Exception:
                lbl = {}
            vf = inspect_video_frames(ep_dir)
            rejected_list.append({
                "condition": str(lbl.get("condition") or ""),
                "hand": str(lbl.get("target_hand") or ""),
                "trial": str(lbl.get("trial") or ep_dir.name),
                "episode_id": str(lbl.get("episode_id") or ""),
                "folder": str(ep_dir),
                "mp4_path": str(ep_dir / "internal.mp4") if (ep_dir / "internal.mp4").is_file() else "",
                "actual_fps": vf["actual_fps"],
                "max_frame_gap_ms": vf["max_frame_gap_ms"],
                "quality_flag": str(lbl.get("quality_flag") or "qc_rejected"),
                "qc_reasons": lbl.get("qc_reasons", []),
            })

    warn_cnt = sum(1 for e in episodes if e["quality_flag"] != "ok")
    return {
        "batch_dir": str(batch_dir),
        "total_valid": len(episodes),
        "ok_count": len(episodes) - warn_cnt,
        "warn_count": warn_cnt,
        "rejected_count": len(rejected_list),
        "episodes": episodes,
        "rejected": rejected_list,
    }
