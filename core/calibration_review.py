"""按真实扫描区间和采集条件复核标样对其他粉末谱的覆盖情况，不执行样品精修。"""

import csv
import json
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np

from core import __version__
from core.refinement_service import instrument_path
from core.xrd import analyze_xrd, read_xrd
from core.xrd_conditions import compare_conditions
from export.csv_safety import safe_cell
from export.provenance import artifact_hashes, git_state

DETECTION = dict(min_prominence_relative=0.05, min_distance_deg=0.25, fit_peaks=False)
SUMMARY = ("sample", "status", "scan_range", "standard_range", "overlap", "coverage_pct", "point_count",
           "inside_points", "below_points", "above_points", "support_range", "inside_peaks", "outside_peaks",
           "differences", "missing", "matches", "warnings", "error", "path", "sha256")
PEAKS = ("sample", "two_theta_deg", "intensity", "prominence", "inside_scan", "inside_support", "path")


def _csv(path, fields, rows):
    def cell(value):
        if isinstance(value, list):
            value = " | ".join(str(item) for item in value)
        return safe_cell(value)

    with path.open("x", encoding="utf-8-sig", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: cell(row.get(k)) for k in fields})


def _standard(completed, candidate):
    inst = instrument_path(completed, candidate)
    record = completed["record"]
    trial = candidate.get("export_kind") == "trial"
    marker = "IMCP-TRIAL" if trial else "IMCP-CANDIDATE"
    with inst.open(encoding="utf-8-sig") as fp:
        header = fp.readline().split()
    if marker not in header:
        raise ValueError("仪器文件的标定状态与记录不一致。")
    lo, hi = record["range_deg"]
    bounds = next((s.removeprefix("range=") for s in header if s.startswith("range=")), "")
    if not 0 < lo < hi < 180 or len(bounds.split(",")) != 2 or not np.allclose(
            [float(n) for n in bounds.split(",")], [lo, hi], atol=1e-8, rtol=0):
        raise ValueError("仪器文件与标样记录的扫描范围不一致。")
    peaks = candidate.get("matched_deg", [])
    return dict(sample=record["sample"], directory=str(completed["directory"]), run_id=record["run_id"],
                raw_sha256=record["raw_sha256"], candidate=candidate["id"], name=candidate["name"],
                export_kind=candidate["export_kind"], instrument_file=inst.name,
                instrument_sha256=record["artifacts_sha256"][inst.name],
                conditions=record.get("measurement_conditions", {}), scan_range=[lo, hi],
                support_range=[min(peaks), max(peaks)] if peaks else [],
                quality_issues=candidate.get("quality_issues", []))


def _compare(data, standard):
    x = data.frame["two_theta_deg"].to_numpy(dtype=float)
    low, high = float(x[0]), float(x[-1])
    if not 0 < low < high < 180:
        raise ValueError("样品的 2θ 范围应在 0° 和 180° 之间。")
    lo, hi = standard["scan_range"]
    support = standard["support_range"]
    left, right = max(low, lo), min(high, hi)
    pct = 100 * max(0., right - left) / (high - low)
    below, above = int(np.count_nonzero(x < lo)), int(np.count_nonzero(x > hi))
    inside = len(x) - below - above
    conditions = data.metadata.get("measurement_conditions", {})
    check = compare_conditions(standard["conditions"], conditions)
    smooth = 9 if len(x) >= 9 else 1
    warnings = list(data.warnings)
    peaks = []
    # 这里只筛查候选峰落点，不代入试算参数，不报告相、尺寸或校正后峰宽。
    if data.frame["intensity"].max() <= 0:
        raise ValueError("样品缺少有效的正强度。")
    result = analyze_xrd(data, smoothing_points=smooth, **DETECTION)
    for item in result["peaks"]:
        pos = item["two_theta_deg"]
        peaks.append(dict(two_theta_deg=pos, intensity=item["intensity"], prominence=item["prominence"],
                          inside_scan=lo <= pos <= hi,
                          inside_support=support[0] <= pos <= support[1] if support else None))
    within = [p["two_theta_deg"] for p in peaks if p["inside_scan"]]
    outside = [p["two_theta_deg"] for p in peaks if not p["inside_scan"]]
    scope = "全覆盖" if not below and not above else "部分覆盖" if pct > 0 and inside else "无有效重合"
    if standard["export_kind"] == "trial":
        warnings.append("所选仪器参数仅供试算，不能作为正式标定。")
    if check["optics_mismatch"]:
        warnings.append("靶材、狭缝或扫描轴存在差异，请使用同一光路下测得的标样。")
    if check["missing"]:
        warnings.append("部分采集条件未知，无法确认测量条件一致。")
    if outside:
        warnings.append(f"{len(outside)} 个候选峰超出标样扫描范围。请勿向范围外推算仪器峰宽。")
    elif not peaks:
        warnings.append("未检测到明显峰，不能凭扫描区间判断峰宽是否适用。")
    if not support:
        warnings.append("缺少标样有效峰位记录。")
    elif any(p["inside_scan"] and not p["inside_support"] for p in peaks):
        warnings.append("部分峰落在标样扫描区间内，但超出标样有效峰跨度。")
    if not below and not above and not check["differences"] and not check["missing"]:
        warnings.append("角度覆盖和已知条件吻合，仍需核实实际波长组合及标样展宽。")
    status = ("仅试算" if standard["export_kind"] == "trial" else "待复核") + " · " + scope
    return dict(status=status, scan_range=[low, high], overlap=[left, right] if left <= right else [],
                coverage_pct=pct, point_count=len(x), inside_points=inside, below_points=below, above_points=above,
                conditions=conditions, **check, peaks=peaks, inside_peaks=within, outside_peaks=outside,
                warnings=warnings, smoothing_points=smooth, sha256=data.metadata["sha256"],
                companion_sha256=data.metadata.get("companion_sha256"), parser=data.metadata["parser"])


def compare_patterns(completed, candidate, paths, output, *, progress=lambda percent, text: None,
                     cancelled=lambda: False, cancel_exception=None):
    """逐个读入待测谱。每次对照另存，取消时不写半份报告，单个坏文件不影响其余样品。"""
    paths = [Path(p).resolve() for p in paths]
    if not paths:
        raise ValueError("请至少选择一份待核对的样品谱。")
    standard = _standard(completed, candidate)
    rows = []

    def checkpoint():
        if cancelled():
            raise (cancel_exception or RuntimeError)("已取消样品适用性核对。")

    for index, path in enumerate(paths):
        checkpoint()
        progress(int(95 * index / len(paths)), f"核对样品 {index + 1}/{len(paths)} · {path.name}")
        row = dict(sample=path.stem, path=str(path), standard_range=standard["scan_range"],
                   support_range=standard["support_range"], error="")
        try:
            row.update(_compare(read_xrd(path), standard))
        except (OSError, ValueError, csv.Error) as error:
            row.update(status="读取失败", error=str(error), scan_range=[], overlap=[], coverage_pct=None,
                       inside_peaks=[], outside_peaks=[], peaks=[], warnings=[], matches=[], differences=[], missing=[])
        rows.append(row)
    checkpoint()
    now = datetime.now().astimezone()
    directory = Path(output).resolve() / "calibration_checks" / (now.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8])
    directory.mkdir(parents=True)
    _csv(directory / "summary.csv", SUMMARY, rows)
    _csv(directory / "peaks.csv", PEAKS,
         (dict(sample=r["sample"], path=r["path"], **p) for r in rows for p in r["peaks"]))
    failed = sum(bool(row["error"]) for row in rows)
    result = dict(kind="gsasii_calibration_comparison_v1", generated=now.isoformat(), software_version=__version__,
                  git=git_state(), standard=standard, detection=DETECTION, rows=rows,
                  status="failed" if failed == len(rows) else "partial_failure" if failed else "success",
                  artifacts_sha256=artifact_hashes(directory))
    (directory / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False),
                                               encoding="utf-8")
    progress(100, f"已完成 {len(rows) - failed} 份样品核对，{failed} 份读取失败。")
    return {"directory": directory, **result}
