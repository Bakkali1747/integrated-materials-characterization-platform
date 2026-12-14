"""使用已保存的标定谱复核每个峰组。保留原始角度网格，不另行拟合。"""

import csv
from pathlib import Path

import numpy as np

from core.xrd import _fwhm
from export.csv_safety import safe_cell


def _peak(x, net, label, warnings):
    index = int(np.argmax(net))
    height = float(net[index])
    if height <= 0 or index in (0, len(x) - 1):
        warnings.append(f"{label}缺少正净峰或峰顶位于窗口边界。")
        return None, None
    center = float(x[index])
    width = _fwhm(x, net, index, 0.)
    if width is None:
        warnings.append(f"{label}窗口内缺少完整的半高交点。")
    else:
        if width < 3 * np.median(np.diff(x)):
            warnings.append(f"{label}半高宽不足三个采样间隔。")
        if np.any(np.diff(np.flatnonzero(net >= height / 2)) > 1):
            warnings.append(f"{label}有多段高于半高的信号，仅计主峰最近的两个交点。")
    return center, width


def _anchors(positions, reference, radius):
    # 以同一组标样反射为基准，比较不同方案时避免因微小峰移改变 Rwp 的积分区间。
    if len(reference) == len(positions) and np.all(np.abs(reference - positions) < radius / 2):
        return reference
    return positions


def peak_review(profile, positions, reference=(), curve=None):
    """按峰组给出局部 Rwp、残差极值和实测/计算包络半高宽。"""
    x, obs, calc, difference, bg = np.asarray(profile, dtype=float).T
    points = np.sort(np.asarray(positions, dtype=float))
    if (len(x) < 2 or not np.isfinite(profile).all() or np.any(np.diff(x) <= 0)
            or not np.allclose(obs - calc, difference, rtol=1e-9, atol=1e-9)
            or not np.isfinite(points).all() or np.any(np.diff(points) <= 0)
            or np.any((points < x[0]) | (points > x[-1]))):
        raise ValueError("标定曲线与反射位置不一致，无法逐峰复核。")
    if curve is not None:
        cx, fw = np.asarray(curve, dtype=float).T
        if not np.array_equal(cx, x) or not np.isfinite(fw).all() or np.any(fw <= 0):
            raise ValueError("仪器峰宽曲线与标定谱网格不一致或含无效峰宽。")
    radius = max(.5, float(np.median(np.diff(x))) * 10)
    anchors = _anchors(points, np.sort(np.asarray(reference, dtype=float)), radius)
    if np.any(np.diff(anchors) <= 0) or (len(anchors) > 1 and
            np.any(np.diff(anchors) / 2 <= np.maximum(abs(anchors - points)[1:], abs(anchors - points)[:-1]))):
        anchors = points
    edges = np.r_[-np.inf, (anchors[1:] + anchors[:-1]) / 2, np.inf]
    rows = []
    for i, (pos, anchor) in enumerate(zip(points, anchors, strict=True)):
        warnings = []
        left = np.searchsorted(x, max(anchor - radius, edges[i]))
        right = min(np.searchsorted(x, anchor + radius, side="right"), np.searchsorted(x, edges[i + 1]))
        if edges[i] > anchor - radius or edges[i + 1] < anchor + radius:
            warnings.append("相邻峰窗口重叠，已在峰间中点分开。")
        if x[0] > anchor - radius or x[-1] < anchor + radius:
            warnings.append("复核窗口受扫描边界限制。")
        if right <= left:
            # 稀疏网格没有独立的采样点，不能从邻峰借用数据。
            continue
        region = slice(left, right)
        grid, y, diff = x[region], obs[region], difference[region]
        observed_net = y - bg[region]
        a, aw = _peak(grid, observed_net, "实测峰", warnings)
        b, bw = _peak(grid, calc[region] - bg[region], "计算峰", warnings)
        positive = y > 0
        rwp = None
        if positive.any():
            rwp = float(100 * np.sqrt(np.sum(diff[positive]**2 / y[positive]) / np.sum(y[positive])))
        else:
            warnings.append("窗口缺少正计数，不能计算局部 Rwp。")
        idx = int(np.argmax(np.abs(diff)))
        residual = float(diff[idx])
        height = float(observed_net.max())
        rows.append(dict(
            bragg_deg=float(pos), left_deg=float(grid[0]), right_deg=float(grid[-1]),
            points=len(grid), weighted_points=int(positive.sum()),
            observed_deg=a, calculated_deg=b, shift_deg=None if a is None or b is None else a - b,
            observed_fwhm_deg=aw, calculated_fwhm_deg=bw,
            width_delta_deg=None if aw is None or bw is None else aw - bw,
            instrument_fwhm_deg=float(np.interp(pos, cx, fw)) if curve is not None else None,
            rwp=rwp, max_residual=residual, max_residual_deg=float(grid[idx]),
            residual_pct=100 * abs(residual) / height if height > 0 else None, warnings=warnings))
    return rows


def attach_reviews(directory, candidates, *, save=False):
    """为新运行写入逐峰 CSV。旧版只从校验过的谱线在内存中重算。"""
    reference = next((c.get("matched_deg", []) for c in candidates if c.get("id") == "03_zero_only"), [])
    for item in candidates:
        if item["status"] != "success" or not item.get("matched_deg"):
            continue
        profile = np.loadtxt(directory / item["profile"], delimiter=",", skiprows=1, ndmin=2)
        curve = None
        if item.get("instrument_file"):
            curve = np.loadtxt(directory / item["fwhm_file"], delimiter=",", skiprows=1, ndmin=2)
        rows = peak_review(profile, item["matched_deg"], reference, curve)
        item["peak_review"] = rows
        if save and rows:
            name = Path(item["profile"]).stem + "_peaks.csv"
            with (directory / name).open("x", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                for row in rows:
                    writer.writerow({**row, "warnings": safe_cell(" | ".join(row["warnings"]))})
            item["peak_review_file"] = name
