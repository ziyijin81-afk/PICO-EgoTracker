#!/usr/bin/env python3
"""Reusable v3 (zero-overfitting batch clean-segment median) alignment engine."""

from __future__ import annotations

import concurrent.futures
import csv
import json
import math
import os
import shutil
import statistics
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple


Vec3 = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]
Pose = Tuple[Vec3, Quat]

OPTICAL_FROM_FLU: Quat = (0.5, -0.5, 0.5, 0.5)
EPS = 1e-12
DT_CAM_30FPS_MS = 117.50  # Linear extrapolation from 50/60fps pipeline depth; fine-tune after first 30fps capture
DT_CAM_50FPS_MS = 73.30
DT_CAM_60FPS_MS = 62.25


def q_norm(q: Quat) -> Quat:
    n = math.sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3])
    if n < EPS:
        return (0.0, 0.0, 0.0, 1.0)
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def q_conj(q: Quat) -> Quat:
    return (-q[0], -q[1], -q[2], q[3])


def q_mul(a: Quat, b: Quat) -> Quat:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def q_rot(q: Quat, v: Vec3) -> Vec3:
    qn = q_norm(q)
    r = q_mul(q_mul(qn, (v[0], v[1], v[2], 0.0)), q_conj(qn))
    return (r[0], r[1], r[2])


def q_nlerp(a: Quat, b: Quat, alpha: float) -> Quat:
    dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3]
    if dot < 0.0:
        b = (-b[0], -b[1], -b[2], -b[3])
    return q_norm((
        a[0] * (1.0 - alpha) + b[0] * alpha,
        a[1] * (1.0 - alpha) + b[1] * alpha,
        a[2] * (1.0 - alpha) + b[2] * alpha,
        a[3] * (1.0 - alpha) + b[3] * alpha,
    ))


def pose_lerp(p0: Pose, p1: Pose, alpha: float) -> Pose:
    v0, q0 = p0
    v1, q1 = p1
    v = (
        v0[0] * (1.0 - alpha) + v1[0] * alpha,
        v0[1] * (1.0 - alpha) + v1[1] * alpha,
        v0[2] * (1.0 - alpha) + v1[2] * alpha,
    )
    return (v, q_nlerp(q0, q1, alpha))


def pose_compose(parent: Pose, local: Pose) -> Pose:
    pp, pq = parent
    lp, lq = local
    rp = q_rot(pq, lp)
    return ((pp[0] + rp[0], pp[1] + rp[1], pp[2] + rp[2]), q_norm(q_mul(pq, lq)))


def pose_relative(parent: Pose, world: Pose) -> Pose:
    pp, pq = parent
    wp, wq = world
    inv_q = q_conj(q_norm(pq))
    diff = (wp[0] - pp[0], wp[1] - pp[1], wp[2] - pp[2])
    return (q_rot(inv_q, diff), q_norm(q_mul(inv_q, wq)))


def pos_to_flu(p: Vec3) -> Vec3:
    return (p[2], -p[0], p[1])


def rot_to_flu(q: Quat) -> Quat:
    return q_norm((-q[2], q[0], -q[1], q[3]))


def pose_to_flu(pose: Pose) -> Pose:
    return (pos_to_flu(pose[0]), rot_to_flu(pose[1]))


def camera_flu_to_optical(flu: Pose) -> Pose:
    fp, fq = flu
    return ((-fp[1], -fp[2], fp[0]), q_norm(q_mul(OPTICAL_FROM_FLU, fq)))


def fmt_f(x: float) -> str:
    return f"{x:.9g}"


def load_pose_timestamps(path: Path) -> List[Tuple[int, int, float, float, int, int]]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split()
            rows.append((int(p[0]), int(p[1]), float(p[2]), float(p[3]), int(p[4]), int(p[5])))
    return rows


def load_poses_file(path: Path) -> List[Tuple[int, int, Pose, List[Pose], List[Pose]]]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split()
            idx = int(p[0])
            t_ms = int(p[1])
            vals = [float(x) for x in p[2:]]
            head = ((vals[0], vals[1], vals[2]), (vals[3], vals[4], vals[5], vals[6]))
            left = []
            off = 7
            for _ in range(26):
                left.append(((vals[off], vals[off + 1], vals[off + 2]),
                             (vals[off + 3], vals[off + 4], vals[off + 5], vals[off + 6])))
                off += 7
            right = []
            for _ in range(26):
                right.append(((vals[off], vals[off + 1], vals[off + 2]),
                              (vals[off + 3], vals[off + 4], vals[off + 5], vals[off + 6])))
                off += 7
            rows.append((idx, t_ms, head, left, right))
    return rows


def load_joint_validity(path: Path) -> List[Tuple[int, int, int, int, int, int, int, int]]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split()
            rows.append((int(p[2]), int(p[3]), int(p[5]), int(p[6]), int(p[7]), int(p[8]), int(p[9]), int(p[10])))
    return rows


def load_fusion_status(path: Path) -> List[Tuple[str, int, int]]:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split()
            rows.append((p[2], int(p[3]), int(p[13])))
    return rows


def interp_series_poses(times_s: List[float], poses: List[Pose], valid_mask: List[bool], t_query: float) -> Optional[Pose]:
    n = len(times_s)
    if n == 0:
        return None
    if t_query <= times_s[0]:
        return poses[0] if valid_mask[0] else None
    if t_query >= times_s[-1]:
        return poses[-1] if valid_mask[-1] else None
    lo, hi = 0, n - 1
    while lo + 1 < hi:
        mid = (lo + hi) >> 1
        if times_s[mid] <= t_query:
            lo = mid
        else:
            hi = mid
    if not (valid_mask[lo] and valid_mask[hi]):
        return poses[lo] if (valid_mask[lo] and (t_query - times_s[lo]) <= (times_s[hi] - t_query)) else (
            poses[hi] if valid_mask[hi] else None
        )
    dt = times_s[hi] - times_s[lo]
    if dt <= 1e-12:
        return poses[lo]
    if dt > 0.15:
        return poses[lo] if (t_query - times_s[lo]) <= (times_s[hi] - t_query) else poses[hi]
    alpha = (t_query - times_s[lo]) / dt
    return pose_lerp(poses[lo], poses[hi], alpha)


def run_zero_shift_self_test(ep_dir: Path) -> Tuple[float, float]:
    """Verify exact mathematical equivalence against original ROS outputs at 0 shift."""
    raw_rows = load_poses_file(ep_dir / "poses.txt")
    fus_rows = load_poses_file(ep_dir / "poses_fused.txt")
    val_rows = load_joint_validity(ep_dir / "joint_validity.txt")
    st_left = load_fusion_status(ep_dir / "fusion_status_left.txt")
    st_right = load_fusion_status(ep_dir / "fusion_status.txt")
    cal = json.loads((ep_dir / "camera_calibration.json").read_text(encoding="utf-8"))
    cp = cal["unity_camera_in_head_position"]
    cr = cal["unity_camera_in_head_rotation"]
    cam_in_head: Pose = ((cp["x"], cp["y"], cp["z"]), q_norm((cr["x"], cr["y"], cr["z"], cr["w"])))
    orig_ros_fus = load_poses_file(ep_dir / "ros" / "poses_fused.txt")

    orig_opt: Dict[Tuple[int, str, str], Pose] = {}
    with open(ep_dir / "ros" / "eef_camera_optical.csv", "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["valid"] == "1":
                orig_opt[(int(row["pose_idx"]), row["hand"], row["stream"])] = (
                    (float(row["x"]), float(row["y"]), float(row["z"])),
                    (float(row["qx"]), float(row["qy"]), float(row["qz"]), float(row["qw"])),
                )

    max_pos_err = 0.0
    max_q_err = 0.0
    for i in range(len(raw_rows)):
        _, _, head_u, left_raw, right_raw = raw_rows[i]
        _, _, _, left_fus_orig, right_fus_orig = fus_rows[i]
        hp_v, hr_v, h_tr, _, l_rmask, r_rmask, _, _ = val_rows[i]
        head_valid = bool(hp_v and hr_v and h_tr)

        for _, st, raw_j, fus_j, rmask, orig_flu_j in [
            ("left", st_left[i], left_raw, left_fus_orig, l_rmask, orig_ros_fus[i][3]),
            ("right", st_right[i], right_raw, right_fus_orig, r_rmask, orig_ros_fus[i][4]),
        ]:
            if st[0] == "tracker_root_pico_fingers":
                fw = fus_j[1]
                rw = raw_j[1]
                for k in range(26):
                    if not ((rmask >> k) & 1):
                        continue
                    loc = pose_relative(rw, raw_j[k])
                    rebuilt_flu = pose_to_flu(pose_compose(fw, loc))
                    op, oq = orig_flu_j[k]
                    rp, rq = rebuilt_flu
                    dp = math.sqrt((op[0] - rp[0]) ** 2 + (op[1] - rp[1]) ** 2 + (op[2] - rp[2]) ** 2)
                    dot = abs(oq[0] * rq[0] + oq[1] * rq[1] + oq[2] * rq[2] + oq[3] * rq[3])
                    max_pos_err = max(max_pos_err, dp)
                    max_q_err = max(max_q_err, 1.0 - min(1.0, dot))

        world_cam = pose_compose(head_u, cam_in_head) if head_valid else None
        for side, wrist, mask in [("left", left_raw[1], (l_rmask >> 1) & 1), ("right", right_raw[1], (r_rmask >> 1) & 1)]:
            if head_valid and mask and world_cam is not None and (i, side, "pico_raw") in orig_opt:
                rel_flu = pose_to_flu(pose_relative(world_cam, wrist))
                opt_p, opt_q = camera_flu_to_optical(rel_flu)
                op, oq = orig_opt[(i, side, "pico_raw")]
                dp = math.sqrt((op[0] - opt_p[0]) ** 2 + (op[1] - opt_p[1]) ** 2 + (op[2] - opt_p[2]) ** 2)
                dot = abs(oq[0] * opt_q[0] + oq[1] * opt_q[1] + oq[2] * opt_q[2] + oq[3] * opt_q[3])
                max_pos_err = max(max_pos_err, dp)
                max_q_err = max(max_q_err, 1.0 - min(1.0, dot))

    if max_pos_err >= 1e-4 or max_q_err >= 1e-4:
        raise RuntimeError(f"0-shift identity self-test FAILED on {ep_dir.name}: pos={max_pos_err}, q={max_q_err}")
    return max_pos_err, max_q_err


def _interp_xyz(pts: List[Tuple[float, float, float, float]], t: float) -> Tuple[float, float, float]:
    if t <= pts[0][0]:
        return pts[0][1], pts[0][2], pts[0][3]
    if t >= pts[-1][0]:
        return pts[-1][1], pts[-1][2], pts[-1][3]
    lo, hi = 0, len(pts) - 1
    while lo + 1 < hi:
        m = (lo + hi) >> 1
        if pts[m][0] <= t:
            lo = m
        else:
            hi = m
    dt = pts[hi][0] - pts[lo][0]
    a = (t - pts[lo][0]) / dt if dt > 1e-12 else 0.0
    return (
        pts[lo][1] * (1.0 - a) + pts[hi][1] * a,
        pts[lo][2] * (1.0 - a) + pts[hi][2] * a,
        pts[lo][3] * (1.0 - a) + pts[hi][3] * a,
    )


def _xcorr_2d(
    a_xy: List[Tuple[float, float]],
    b_xy: List[Tuple[float, float]],
    mask: Optional[List[bool]] = None,
    kmin: int = 0,
    kmax: int = 25,
) -> Tuple[float, float]:
    n = len(a_xy)
    corrs: Dict[int, float] = {}
    best_r = -2.0
    best_k = 0
    for k in range(kmin, kmax + 1):
        i0 = max(0, -k)
        i1 = min(n, n - k)
        idxs = [i for i in range(i0, i1) if (mask is None or mask[i])]
        if len(idxs) < 80:
            continue
        num = da = db = 0.0
        for d in range(2):
            ma = sum(a_xy[i][d] for i in idxs) / len(idxs)
            mb = sum(b_xy[i + k][d] for i in idxs) / len(idxs)
            for i in idxs:
                xa = a_xy[i][d] - ma
                xb = b_xy[i + k][d] - mb
                num += xa * xb
                da += xa * xa
                db += xb * xb
        if da * db <= 1e-18:
            continue
        r = num / math.sqrt(da * db)
        corrs[k] = r
        if r > best_r:
            best_r = r
            best_k = k
    if best_r < -1.0:
        return (0.0, 0.0)
    kf = float(best_k)
    if (best_k - 1) in corrs and (best_k + 1) in corrs:
        y1, y2, y3 = corrs[best_k - 1], corrs[best_k], corrs[best_k + 1]
        den = y1 - 2.0 * y2 + y3
        if den < -1e-12:
            kf += max(-0.5, min(0.5, 0.5 * (y1 - y3) / den))
    return (kf * 10.0, best_r)


def estimate_clean_hand_lag(src_dir: Path, hand: str) -> dict:
    """Estimate PICO optical hand lag via 2-pass XY signed velocity xcorr on cleanest 80% frames."""
    fus: List[Tuple[float, float, float, float]] = []
    raw: List[Tuple[float, float, float, float]] = []
    eef_csv = src_dir / "ros" / "eef_camera_optical.csv"
    if not eef_csv.is_file():
        return {"lag_clean_ms": 0.0, "r_clean": 0.0, "lag_p1_ms": 0.0, "r_p1": 0.0}
    with open(eef_csv, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["hand"] != hand or row["valid"] != "1":
                continue
            rec = (float(row["t_ns"]) * 1e-9, float(row["x"]), float(row["y"]), float(row["z"]))
            if row["stream"] == "fused":
                fus.append(rec)
            elif row["stream"] == "pico_raw":
                raw.append(rec)
    if len(fus) < 60 or len(raw) < 60:
        return {"lag_clean_ms": 0.0, "r_clean": 0.0, "lag_p1_ms": 0.0, "r_p1": 0.0}

    t0 = max(fus[0][0], raw[0][0]) + 0.1
    t1 = min(fus[-1][0], raw[-1][0]) - 0.1
    n = int((t1 - t0) / 0.01) + 1
    if n < 150:
        return {"lag_clean_ms": 0.0, "r_clean": 0.0, "lag_p1_ms": 0.0, "r_p1": 0.0}

    fp = [_interp_xyz(fus, t0 + i * 0.01) for i in range(n)]
    rp = [_interp_xyz(raw, t0 + i * 0.01) for i in range(n)]

    def sm_vel_xy(pts: List[Tuple[float, float, float]]) -> List[Tuple[float, float]]:
        sm = [
            (
                sum(pts[j][0] for j in range(i - 2, i + 3)) / 5.0,
                sum(pts[j][1] for j in range(i - 2, i + 3)) / 5.0,
            )
            for i in range(2, len(pts) - 2)
        ]
        return [
            ((sm[i + 2][0] - sm[i - 2][0]) / 0.04, (sm[i + 2][1] - sm[i - 2][1]) / 0.04)
            for i in range(2, len(sm) - 2)
        ]

    f_xy = sm_vel_xy(fp)
    r_xy = sm_vel_xy(rp)
    lag_p1, r_p1 = _xcorr_2d(f_xy, r_xy)

    k0 = int(round((lag_p1 if r_p1 >= 0.50 else 140.0) / 10.0))
    diffs = [
        (
            rp[min(n - 1, max(0, i + k0))][0] - fp[i][0],
            rp[min(n - 1, max(0, i + k0))][1] - fp[i][1],
        )
        for i in range(n)
    ]
    mx = sum(d[0] for d in diffs) / n
    my = sum(d[1] for d in diffs) / n
    errs_v = [math.hypot(diffs[i][0] - mx, diffs[i][1] - my) for i in range(4, 4 + len(f_xy))]
    thresh = sorted(errs_v)[int(0.80 * len(errs_v))]
    clean_mask = [e <= thresh for e in errs_v]
    lag_clean, r_clean = _xcorr_2d(f_xy, r_xy, mask=clean_mask)
    return {
        "lag_clean_ms": lag_clean,
        "r_clean": r_clean,
        "lag_p1_ms": lag_p1,
        "r_p1": r_p1,
    }


def _hand_cn(hand: str) -> str:
    return {"left": "左手", "right": "右手", "both": "双手"}.get(hand, "双手")


def _resolve_ep_dir(src_root: Path, row: dict) -> Path:
    p = Path(row["folder"])
    if p.is_dir():
        return p
    alt = src_root / row["condition"] / _hand_cn(row["hand"]) / row["trial"]
    return alt


def _estimate_task(args: Tuple[Path, dict]) -> dict:
    src_root, row = args
    ep_dir = _resolve_ep_dir(src_root, row)
    if row.get("hand") == "both":
        est_l = estimate_clean_hand_lag(ep_dir, "left")
        est_r = estimate_clean_hand_lag(ep_dir, "right")
        return est_l if est_l.get("r_clean", 0.0) >= est_r.get("r_clean", 0.0) else est_r
    return estimate_clean_hand_lag(ep_dir, row["hand"])


def _repair_episode(task: Tuple[dict, dict]) -> dict:
    row, cfg = task
    src_root = Path(cfg["src_root"])
    src_dir = _resolve_ep_dir(src_root, row)
    dst_dir = Path(cfg["dst_root"]) / row["condition"] / _hand_cn(row["hand"]) / row["trial"]
    (dst_dir / "ros").mkdir(parents=True, exist_ok=True)

    mp4_src = src_dir / "internal.mp4"
    mp4_dst = dst_dir / "internal.mp4"
    if mp4_dst.exists():
        mp4_dst.unlink()
    try:
        os.link(mp4_src, mp4_dst)
    except OSError:
        shutil.copy2(mp4_src, mp4_dst)

    unchanged_root = [
        "camera_calibration.json", "events.jsonl", "fusion_status.txt", "fusion_status_left.txt",
        "joint_validity.txt", "label.json", "log.txt", "metadata.json", "pose_timestamps.txt",
        "tracker.txt", "tracking_status.txt", "wrist_calibration.json",
    ]
    unchanged_ros = [
        "camera_poses.csv", "coordinates.json", "eef_coordinates.json",
        "fusion_status.txt", "fusion_status_left.txt", "tracker.txt",
    ]
    for fn in unchanged_root:
        if (src_dir / fn).exists():
            shutil.copy2(src_dir / fn, dst_dir / fn)
    for fn in unchanged_ros:
        if (src_dir / "ros" / fn).exists():
            shutil.copy2(src_dir / "ros" / fn, dst_dir / "ros" / fn)

    meta = json.loads((src_dir / "metadata.json").read_text(encoding="utf-8"))
    start_mono = float(meta["start_unity_monotonic_seconds"])
    start_utc_ticks = int(meta["start_utc_ticks"])

    cal = json.loads((src_dir / "camera_calibration.json").read_text(encoding="utf-8"))
    cp = cal["unity_camera_in_head_position"]
    cr = cal["unity_camera_in_head_rotation"]
    cam_in_head: Pose = ((cp["x"], cp["y"], cp["z"]), q_norm((cr["x"], cr["y"], cr["z"], cr["w"])))

    vf_rows = []
    with open(src_dir / "video_frames.txt", "r", encoding="utf-8") as f:
        for line in f:
            if not line.strip() or line.startswith("#"):
                continue
            p = line.split()
            vf_rows.append((int(p[0]), int(p[1]), int(p[2]), int(p[3]), float(p[4]), int(p[5])))

    cap_ns = [r[3] for r in vf_rows]
    mono_raw = [r[4] for r in vf_rows]
    dts_ms = [(cap_ns[i + 1] - cap_ns[i]) * 1e-6 for i in range(len(cap_ns) - 1)]
    med_dt_ms = statistics.median(dts_ms)
    max_gap_ms = max(dts_ms)
    actual_fps = (len(vf_rows) - 1) / ((cap_ns[-1] - cap_ns[0]) * 1e-9)

    t_cap_rel = [(c - cap_ns[0]) * 1e-9 for c in cap_ns]
    diffs = [mono_raw[i] - t_cap_rel[i] for i in range(len(vf_rows))]
    jitter_pp_ms = (max(diffs) - min(diffs)) * 1e3
    med_offset = statistics.median(diffs)
    mono_smooth = [t_cap_rel[i] + med_offset for i in range(len(vf_rows))]

    req_fps = int(meta.get("requested_camera_fps") or 60)
    if actual_fps >= 55.0:
        dt_cam_ms = cfg["dt_cam_60fps_ms"]
    elif actual_fps >= 40.0:
        dt_cam_ms = cfg["dt_cam_50fps_ms"]
    else:
        dt_cam_ms = cfg["dt_cam_30fps_ms"]
    if req_fps <= 35:
        quality_flag = "warn_frame_drop" if (max_gap_ms > 80.0 or actual_fps < 28.5 or actual_fps > 31.5) else "ok"
    else:
        quality_flag = "warn_frame_drop" if (max_gap_ms > 80.0 or actual_fps < 40.0) else "ok"

    dt_hand_ms = cfg["dt_hand_default_ms"]
    hand_lag_source = cfg["hand_lag_source"]

    mono_exp = [m - dt_cam_ms * 1e-3 for m in mono_smooth]
    with open(dst_dir / "video_frames.txt", "w", encoding="utf-8") as f:
        f.write("# frame t_ms_from_start encoder_pts_ns camera_capture_time_raw unity_monotonic_seconds utc_ticks\n")
        for i, (frm, _, pts_ns, c_ns, _, _) in enumerate(vf_rows):
            t_exp_rel = mono_exp[i] - start_mono
            t_ms_new = int(round(t_exp_rel * 1000.0))
            utc_new = start_utc_ticks + int(round(t_exp_rel * 1e7))
            f.write(f"{frm} {t_ms_new} {pts_ns} {c_ns} {mono_exp[i]:.12f} {utc_new}\n")

    pt_rows = load_pose_timestamps(src_dir / "pose_timestamps.txt")
    times_s = [r[1] * 1e-9 for r in pt_rows]
    raw_rows = load_poses_file(src_dir / "poses.txt")
    fus_rows = load_poses_file(src_dir / "poses_fused.txt")
    val_rows = load_joint_validity(src_dir / "joint_validity.txt")
    st_left = load_fusion_status(src_dir / "fusion_status_left.txt")
    st_right = load_fusion_status(src_dir / "fusion_status.txt")

    n_poses = len(raw_rows)
    zero_pose: Pose = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))
    left_joint_series: List[Tuple[List[Pose], List[bool]]] = []
    right_joint_series: List[Tuple[List[Pose], List[bool]]] = []
    for k in range(26):
        left_joint_series.append(([raw_rows[i][3][k] for i in range(n_poses)], [bool((val_rows[i][4] >> k) & 1) for i in range(n_poses)]))
        right_joint_series.append(([raw_rows[i][4][k] for i in range(n_poses)], [bool((val_rows[i][5] >> k) & 1) for i in range(n_poses)]))

    dt_hand_s = dt_hand_ms * 1e-3
    repaired_raw_rows = []
    repaired_fus_rows = []

    def append_pose_tokens(buf: List[str], p: Pose) -> None:
        v, q = p
        buf.extend((fmt_f(v[0]), fmt_f(v[1]), fmt_f(v[2]), fmt_f(q[0]), fmt_f(q[1]), fmt_f(q[2]), fmt_f(q[3])))

    with open(dst_dir / "poses.txt", "w", encoding="utf-8") as fp_u, \
         open(dst_dir / "ros" / "poses.txt", "w", encoding="utf-8") as fp_r, \
         open(dst_dir / "poses_fused.txt", "w", encoding="utf-8") as ff_u, \
         open(dst_dir / "ros" / "poses_fused.txt", "w", encoding="utf-8") as ff_r:

        fp_u.write("# idx t_ms head_pos(x y z) head_rot(x y z w) left[26]:(pos+rot) right[26]:(pos+rot)\n")
        fp_u.write("# joints in OpenXR XR_HAND_JOINT order: 0=Palm 1=Wrist 2..5=Thumb(M,P,D,T) 6..10=Index(M,P,I,D,T) 11..15=Middle 16..20=Ring 21..25=Little\n")
        fp_r.write("# idx t_ms head[7] left[26,7] right[26,7]; xyz + xyzw; OpenXR joint order; frame_id=pico_tracking_flu; metres; axes forward/left/up\n")
        ff_u.write("# Offline time-aligned wrist-finger fusion; Tracker wrist at t, PICO fingers shifted +dt_hand_ms; same layout as poses.txt\n")
        ff_r.write("# idx t_ms head[7] left[26,7] right[26,7]; xyz + xyzw; OpenXR joint order; frame_id=pico_tracking_flu; metres; axes forward/left/up\n")

        for i in range(n_poses):
            idx, t_ms, head_u, orig_l_raw, orig_r_raw = raw_rows[i]
            _, _, _, orig_l_fus, orig_r_fus = fus_rows[i]
            _, _, _, _, l_rmask, r_rmask, l_fmask, r_fmask = val_rows[i]
            t_query = min(times_s[i] + dt_hand_s, times_s[-1])

            rep_l_raw: List[Pose] = []
            rep_r_raw: List[Pose] = []
            for k in range(26):
                if (l_rmask >> k) & 1:
                    pl = interp_series_poses(times_s, left_joint_series[k][0], left_joint_series[k][1], t_query)
                    rep_l_raw.append(pl if pl is not None else orig_l_raw[k])
                else:
                    rep_l_raw.append(zero_pose)
                if (r_rmask >> k) & 1:
                    pr = interp_series_poses(times_s, right_joint_series[k][0], right_joint_series[k][1], t_query)
                    rep_r_raw.append(pr if pr is not None else orig_r_raw[k])
                else:
                    rep_r_raw.append(zero_pose)
            repaired_raw_rows.append((idx, t_ms, head_u, rep_l_raw, rep_r_raw))

            def refuse_hand(src: str, orig_fus: List[Pose], rep_raw: List[Pose], rmask: int, fmask: int) -> List[Pose]:
                if src == "tracker_root_pico_fingers" and ((fmask >> 1) & 1) and ((rmask >> 1) & 1):
                    fused_wrist = orig_fus[1]
                    raw_wrist = rep_raw[1]
                    out: List[Pose] = []
                    for k in range(26):
                        if (rmask >> k) & 1:
                            out.append(pose_compose(fused_wrist, pose_relative(raw_wrist, rep_raw[k])))
                        else:
                            out.append(zero_pose)
                    return out
                if src in ("pico_only", "pico_calibrating", "pico_tracker_stale"):
                    return list(rep_raw)
                return list(orig_fus)

            rep_l_fus = refuse_hand(st_left[i][0], orig_l_fus, rep_l_raw, l_rmask, l_fmask)
            rep_r_fus = refuse_hand(st_right[i][0], orig_r_fus, rep_r_raw, r_rmask, r_fmask)
            repaired_fus_rows.append((idx, t_ms, head_u, rep_l_fus, rep_r_fus))

            tok_pu, tok_pr = [str(idx), str(t_ms)], [str(idx), str(t_ms)]
            append_pose_tokens(tok_pu, head_u)
            append_pose_tokens(tok_pr, pose_to_flu(head_u))
            for k in range(26):
                append_pose_tokens(tok_pu, rep_l_raw[k])
                append_pose_tokens(tok_pr, pose_to_flu(rep_l_raw[k]))
            for k in range(26):
                append_pose_tokens(tok_pu, rep_r_raw[k])
                append_pose_tokens(tok_pr, pose_to_flu(rep_r_raw[k]))
            fp_u.write(" ".join(tok_pu) + "\n")
            fp_r.write(" ".join(tok_pr) + "\n")

            tok_fu, tok_fr = [str(idx), str(t_ms)], [str(idx), str(t_ms)]
            append_pose_tokens(tok_fu, head_u)
            append_pose_tokens(tok_fr, pose_to_flu(head_u))
            for k in range(26):
                append_pose_tokens(tok_fu, rep_l_fus[k])
                append_pose_tokens(tok_fr, pose_to_flu(rep_l_fus[k]))
            for k in range(26):
                append_pose_tokens(tok_fu, rep_r_fus[k])
                append_pose_tokens(tok_fr, pose_to_flu(rep_r_fus[k]))
            ff_u.write(" ".join(tok_fu) + "\n")
            ff_r.write(" ".join(tok_fr) + "\n")

    def format_eef_pose_cols(valid: bool, pose: Optional[Pose]) -> List[str]:
        if not valid or pose is None:
            return ["NaN"] * 7
        v, q = pose
        qn = q_norm(q)
        return [fmt_f(v[0]), fmt_f(v[1]), fmt_f(v[2]), fmt_f(qn[0]), fmt_f(qn[1]), fmt_f(qn[2]), fmt_f(qn[3])]

    for csv_name in ["eef_tracking.csv", "eef_camera.csv", "eef_camera_optical.csv"]:
        with open(src_dir / "ros" / csv_name, "r", encoding="utf-8") as fin, \
             open(dst_dir / "ros" / csv_name, "w", encoding="utf-8", newline="") as fout:
            reader = csv.reader(fin)
            writer = csv.writer(fout)
            writer.writerow(next(reader))
            for crow in reader:
                if crow[4] == "pico_raw":
                    pidx = int(crow[0])
                    hand = crow[3]
                    hp_v, hr_v, h_tr, _, l_rmask, r_rmask, _, _ = val_rows[pidx]
                    head_valid = bool(hp_v and hr_v and h_tr)
                    head_u = repaired_raw_rows[pidx][2]
                    wrist_u = repaired_raw_rows[pidx][3][1] if hand == "left" else repaired_raw_rows[pidx][4][1]
                    w_valid = bool(((l_rmask if hand == "left" else r_rmask) >> 1) & 1)
                    if csv_name == "eef_tracking.csv":
                        out_valid = w_valid
                        out_pose = pose_to_flu(wrist_u) if out_valid else None
                    else:
                        out_valid = w_valid and head_valid
                        if out_valid:
                            world_cam = pose_compose(head_u, cam_in_head)
                            rel_flu = pose_to_flu(pose_relative(world_cam, wrist_u))
                            out_pose = rel_flu if csv_name == "eef_camera.csv" else camera_flu_to_optical(rel_flu)
                        else:
                            out_pose = None
                    crow[7] = "1" if out_valid else "0"
                    crow[11:18] = format_eef_pose_cols(out_valid, out_pose)
                writer.writerow(crow)

    cam_poses_series: List[Pose] = []
    cam_valid_mask: List[bool] = []
    with open(dst_dir / "ros" / "camera_poses.csv", "r", encoding="utf-8") as f:
        for crow in csv.DictReader(f):
            v = crow["valid"] == "1"
            cam_valid_mask.append(v)
            cam_poses_series.append(
                ((float(crow["x"]), float(crow["y"]), float(crow["z"])),
                 (float(crow["qx"]), float(crow["qy"]), float(crow["qz"]), float(crow["qw"]))) if v else zero_pose
            )

    opt_left_poses, opt_left_valid = [zero_pose] * n_poses, [False] * n_poses
    opt_right_poses, opt_right_valid = [zero_pose] * n_poses, [False] * n_poses
    with open(dst_dir / "ros" / "eef_camera_optical.csv", "r", encoding="utf-8") as f:
        for crow in csv.DictReader(f):
            if crow["stream"] != "fused":
                continue
            pidx = int(crow["pose_idx"])
            v = crow["valid"] == "1"
            p_opt = ((float(crow["x"]), float(crow["y"]), float(crow["z"])),
                     (float(crow["qx"]), float(crow["qy"]), float(crow["qz"]), float(crow["qw"]))) if v else zero_pose
            if crow["hand"] == "left":
                opt_left_valid[pidx], opt_left_poses[pidx] = v, p_opt
            else:
                opt_right_valid[pidx], opt_right_poses[pidx] = v, p_opt

    l_pinch_series, l_pinch_valid = [], []
    r_pinch_series, r_pinch_valid = [], []
    for i in range(n_poses):
        _, _, _, _, l_rmask, r_rmask, l_fmask, r_fmask = val_rows[i]
        lf_ok = bool(((l_fmask >> 5) & 1) and ((l_fmask >> 10) & 1) and ((l_rmask >> 5) & 1) and ((l_rmask >> 10) & 1))
        rf_ok = bool(((r_fmask >> 5) & 1) and ((r_fmask >> 10) & 1) and ((r_rmask >> 5) & 1) and ((r_rmask >> 10) & 1))
        l_pinch_valid.append(lf_ok)
        r_pinch_valid.append(rf_ok)
        if lf_ok:
            p5, p10 = repaired_fus_rows[i][3][5][0], repaired_fus_rows[i][3][10][0]
            dl = math.sqrt((p5[0] - p10[0]) ** 2 + (p5[1] - p10[1]) ** 2 + (p5[2] - p10[2]) ** 2)
            l_pinch_series.append(((dl, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
        else:
            l_pinch_series.append(zero_pose)
        if rf_ok:
            p5, p10 = repaired_fus_rows[i][4][5][0], repaired_fus_rows[i][4][10][0]
            dr = math.sqrt((p5[0] - p10[0]) ** 2 + (p5[1] - p10[1]) ** 2 + (p5[2] - p10[2]) ** 2)
            r_pinch_series.append(((dr, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))
        else:
            r_pinch_series.append(zero_pose)

    with open(dst_dir / "aligned_video_sync.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "frame_idx", "t_exp_s", "t_cap_smooth_s", "camera_capture_time_raw",
            "cam_x", "cam_y", "cam_z", "cam_qx", "cam_qy", "cam_qz", "cam_qw",
            "left_valid", "left_x", "left_y", "left_z", "left_qx", "left_qy", "left_qz", "left_qw", "left_pinch_m",
            "right_valid", "right_x", "right_y", "right_z", "right_qx", "right_qy", "right_qz", "right_qw", "right_pinch_m",
        ])
        for i, (frm, _, _, c_ns, _, _) in enumerate(vf_rows):
            t_cap_s = mono_smooth[i] - start_mono
            t_exp_s = mono_exp[i] - start_mono
            cp_q = interp_series_poses(times_s, cam_poses_series, cam_valid_mask, t_exp_s)
            lp_q = interp_series_poses(times_s, opt_left_poses, opt_left_valid, t_exp_s)
            rp_q = interp_series_poses(times_s, opt_right_poses, opt_right_valid, t_exp_s)
            l_pin = interp_series_poses(times_s, l_pinch_series, l_pinch_valid, t_exp_s)
            r_pin = interp_series_poses(times_s, r_pinch_series, r_pinch_valid, t_exp_s)
            writer.writerow([
                frm, f"{t_exp_s:.6f}", f"{t_cap_s:.6f}", c_ns,
                *(format_eef_pose_cols(cp_q is not None, cp_q)),
                "1" if lp_q is not None else "0",
                *(format_eef_pose_cols(lp_q is not None, lp_q)),
                fmt_f(l_pin[0][0]) if l_pin is not None else "NaN",
                "1" if rp_q is not None else "0",
                *(format_eef_pose_cols(rp_q is not None, rp_q)),
                fmt_f(r_pin[0][0]) if r_pin is not None else "NaN",
            ])

    info = {
        "schema_version": "pico_alignment/1.0",
        "episode_id": row["episode_id"],
        "condition": row["condition"],
        "active_hand": row["hand"],
        "trial": row["trial"],
        "actual_fps": round(actual_fps, 3),
        "median_frame_interval_ms": round(med_dt_ms, 3),
        "max_frame_gap_ms": round(max_gap_ms, 2),
        "arrival_jitter_pp_ms": round(jitter_pp_ms, 2),
        "dt_cam_ms": round(dt_cam_ms, 2),
        "dt_hand_ms": round(dt_hand_ms, 2),
        "hand_lag_source": hand_lag_source,
        "quality_flag": quality_flag,
        "source_folder": str(src_dir),
    }
    (dst_dir / "alignment_info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "condition": row["condition"],
        "hand": row["hand"],
        "trial": row["trial"],
        "episode_id": row["episode_id"],
        "folder": str(dst_dir),
        "actual_fps": f"{actual_fps:.2f}",
        "max_frame_gap_ms": f"{max_gap_ms:.1f}",
        "jitter_pp_ms": f"{jitter_pp_ms:.1f}",
        "dt_cam_ms": f"{dt_cam_ms:.1f}",
        "dt_hand_ms": f"{dt_hand_ms:.1f}",
        "hand_lag_source": hand_lag_source,
        "quality_flag": quality_flag,
    }


def run_batch_alignment(
    src_root: Path,
    dst_root: Optional[Path] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    hand_filter: Optional[str] = None,
) -> dict:
    """Run non-destructive v3 batch-clean-median alignment on any recorded batch."""
    if dst_root is None:
        dst_root = src_root.parent / f"{src_root.name}_时间对齐修复版"
    index_path = src_root / "有效数据索引.csv"
    if not index_path.is_file():
        raise FileNotFoundError(f"找不到有效数据索引.csv：{index_path}")

    with open(index_path, "r", encoding="utf-8-sig") as f:
        index_rows = list(csv.DictReader(f))
    if hand_filter:
        index_rows = [r for r in index_rows if r.get("hand") == hand_filter]
    if not index_rows:
        raise RuntimeError("有效数据索引.csv 为空，没有可对齐的序列。")

    total = len(index_rows)
    if progress_cb:
        progress_cb(0, total, "正在对首条序列执行 0 偏移刚体数学自检…")

    first_ep = _resolve_ep_dir(src_root, index_rows[0])
    pos_err, q_err = run_zero_shift_self_test(first_ep)

    valid_clean_lags: List[float] = []
    if progress_cb:
        progress_cb(0, total, f"0 偏移自检通过 (误差 {pos_err:.1e} m)；正在全批扫描干净段手部延迟…")
    with concurrent.futures.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
        for est in ex.map(_estimate_task, [(src_root, r) for r in index_rows]):
            if est["r_clean"] >= 0.70 and 20.0 <= est["lag_clean_ms"] <= 220.0:
                valid_clean_lags.append(est["lag_clean_ms"])

    dt_hand_default = statistics.median(valid_clean_lags) if valid_clean_lags else 142.06
    batch_n = len(valid_clean_lags)
    hand_lag_source = "batch_clean_median"

    batch_mean = statistics.mean(valid_clean_lags) if valid_clean_lags else None
    batch_std = statistics.stdev(valid_clean_lags) if len(valid_clean_lags) >= 2 else None
    batch_clean_stats = {
        "n": batch_n,
        "median_ms": round(dt_hand_default, 2),
        "mean_ms": round(batch_mean, 2) if batch_mean is not None else None,
        "std_ms": round(batch_std, 2) if batch_std is not None else None,
    }

    dst_root.mkdir(parents=True, exist_ok=True)
    if (src_root / "批次计划.json").is_file():
        shutil.copy2(src_root / "批次计划.json", dst_root / "批次计划.json")

    cfg = {
        "src_root": str(src_root),
        "dst_root": str(dst_root),
        "dt_cam_30fps_ms": DT_CAM_30FPS_MS,
        "dt_cam_50fps_ms": DT_CAM_50FPS_MS,
        "dt_cam_60fps_ms": DT_CAM_60FPS_MS,
        "dt_hand_default_ms": dt_hand_default,
        "hand_lag_source": hand_lag_source,
    }

    tasks = [(r, cfg) for r in index_rows]
    repaired_rows: List[dict] = []
    done = 0
    with concurrent.futures.ProcessPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as ex:
        for res in ex.map(_repair_episode, tasks):
            repaired_rows.append(res)
            done += 1
            if progress_cb:
                progress_cb(done, total, f"已完成 {done}/{total} · {res['condition']} {res['trial']} ({res['actual_fps']} fps)")

    with open(dst_root / "有效数据索引.csv", "w", encoding="utf-8-sig", newline="") as f:
        fieldnames = ["condition", "hand", "trial", "episode_id", "folder", "actual_fps", "dt_cam_ms", "dt_hand_ms", "quality_flag"]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in repaired_rows:
            writer.writerow({k: r[k] for k in fieldnames})

    with open(dst_root / "alignment_audit_report.csv", "w", encoding="utf-8", newline="") as f:
        fieldnames = [
            "condition", "hand", "trial", "episode_id", "actual_fps", "max_frame_gap_ms",
            "jitter_pp_ms", "dt_cam_ms", "dt_hand_ms", "hand_lag_source", "quality_flag", "folder"
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(repaired_rows)

    anomalies = [r for r in repaired_rows if r["quality_flag"] != "ok"]
    summary = {
        "alignment_version": "v3_batch_clean_median",
        "source_dataset": str(src_root),
        "repaired_dataset": str(dst_root),
        "total_episodes": len(repaired_rows),
        "ok_episodes": len(repaired_rows) - len(anomalies),
        "flagged_episodes": anomalies,
        "dt_cam_30fps_ms": round(DT_CAM_30FPS_MS, 2),
        "dt_cam_50fps_ms": round(DT_CAM_50FPS_MS, 2),
        "dt_cam_60fps_ms": round(DT_CAM_60FPS_MS, 2),
        "dt_hand_default_ms": round(dt_hand_default, 2),
        "dt_hand_batch_n": batch_n,
        "zero_shift_self_test": {"max_pos_err_m": pos_err, "max_quat_err": q_err},
        "hand_lag_sources": {hand_lag_source: len(repaired_rows)},
        "batch_clean_stats": batch_clean_stats,
    }
    (dst_root / "alignment_summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary
