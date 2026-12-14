"""标样峰形标定。由独立的 GSAS-II 进程调用，参数单位沿用 PXC。"""

import io
import math
from pathlib import Path

import numpy as np

# 07 只看几何耦合；真正的标定必须回到固定 CIF 晶胞的 03。
EXTRA_PLAN = (
    ("07_profile_w", "晶胞 + 零点 + W（对照）", 4, True, True),
    ("08_fixed_w", "固定晶胞 · W + 零点", 3, False, True),
    ("09_fixed_wx", "固定晶胞 · W + X + 零点", 8, False, True),
    ("10_angular", "固定晶胞 · U/V/W + 零点", 8, False, True),
)
BRANCHES = {
    "07_profile_w": ("sensitivity", ("W",)),
    "08_fixed_w": ("fixed_cell", ("W",)),
    "09_fixed_wx": ("lorentz", ("W", "X")),
    "10_angular": ("angular", ("U", "V", "W")),
}


def skip_reason(role, mode, baseline):
    peaks = baseline.get("matched_deg", [])
    if role == "lorentz" and len(peaks) < 3:
        return "固定晶胞对照中可辨峰少于 3 组，跳过 W + X。"
    if role == "angular" and (mode != "reference" or len(peaks) < 6 or peaks[-1] - peaks[0] < 60):
        return "未联合拟合 U/V/W。需已标定的输入、确认的标样及至少 6 组可辨峰，峰位跨度至少 60°。"


def _physical(widths, limits):
    """检查整个扫描区间，包括端点之间的极小值，不采用 GSAS-II 的负值截断。"""
    u, v, w, x, y, z = (widths[k] for k in "UVWXYZ")
    lo, hi = np.tan(np.deg2rad(np.array(limits) / 2))
    # t = tan(theta)，Gaussian σ² 和 Lorentzian FWHM 的极值均可直接求。
    points = [lo, hi]
    if u > 0:
        points.append(np.clip(-v / (2 * u), lo, hi))
    if x > abs(y):
        points.append(np.clip(-y / math.sqrt(x**2 - y**2), lo, hi))
    return all(u*t*t + v*t + w > 0 and x*math.hypot(1, t) + y*t + z >= 0 for t in points)


def _matched(x, y, signal, background, ticks, fwhm):
    """数有计算强度和实测信号的独立峰组，不把每条理论反射算作一个峰。"""
    step = float(np.median(np.diff(x)))
    limit = float(signal.max()) * .01
    if limit <= 0:
        return []
    found = []
    for pos in sorted(ticks):
        width = max(2 * step, fwhm(pos))
        if pos - width < x[0] or pos + width > x[-1]:
            continue
        left, right = np.searchsorted(x, [pos - width, pos + width])
        if right <= left or max(signal[left:right]) < limit:
            continue
        height = y[left:right] - background[left:right]
        peak = left + int(np.argmax(height))
        if height.max() < 5 * math.sqrt(max(1, y[peak])):
            continue
        if found and pos - found[-1] < 2 * max(width, fwhm(found[-1])):
            continue
        found.append(pos)
    return found


def _profile_text(hist, kind, limits):
    """由 GSAS-II 原生写出和回读，保存几何类型及波长等固定项，避免修改旧式 PRM。"""
    from GSASII import GSASIIfiles as files

    inst, extra = hist.data["Instrument Parameters"]
    sample = hist.data["Sample Parameters"]
    buffer = io.StringIO()
    files.WriteInstprm(buffer, inst, extra, Sample=sample)
    lines = buffer.getvalue().splitlines(keepends=True)
    lines[0] = f"#GSAS-II instrument parameter file IMCP-{kind.upper()} range={limits[0]:.9f},{limits[1]:.9f}\n"
    restored = {}
    _, (values, _) = files.ReadInstprm(lines, 1, restored)
    for key, value in inst.items():
        if key not in values or values[key][1] != value[1]:
            raise ValueError(f"仪器参数 {key} 回读不一致。")
    if restored.get("Type") != sample.get("Type"):
        raise ValueError("导出的仪器几何与输入不一致。")
    return "".join(lines)


def _issues(result, stats, terms, mode, baseline, step, fwhm):
    issues = []
    if mode == "trial":
        issues.append("标样的本征峰宽和测量条件尚未确认。")
    if result["calibration_role"] == "angular":
        issues.append("U/V/W 联合拟合仅用于评估角度依赖。")
    if result["peak_count"] < 3:
        issues.append("可辨峰少于 3 组。")
    if any(fwhm(p) < 3 * step for p in result["matched_deg"]):
        issues.append("单线半高宽不足三个采样间隔。")
    if not result["converged"] or stats.get("SVD0") or (result["max_shift_sigma"] is None
                                                       or abs(result["max_shift_sigma"]) > .01):
        issues.append("收敛或参数稳定性未通过复核。")
    corr = result["max_correlation"]
    if not corr or corr["percent"] >= 95:
        issues.append("存在强参数相关或缺少协方差。")
    if result["max_residual_fraction"] > .1:
        issues.append("最大绝对残差超过最强实测强度的 10%。")
    if result["rwp"] >= baseline["rwp"]:
        issues.append("相对于较简单的固定晶胞方案，Rwp 未改善。")
    for key in terms:
        sigma = result["width_esd"].get(key)
        if not sigma or sigma <= 0 or abs(result["widths"][key]) < 2 * sigma:
            issues.append(f"{key} 的不确定度过大或不可用。")
    return issues


def assess(result, project, role, terms, mode, source, stem, candidates):
    from GSASII import GSASIIpwd

    hist = project.histograms()[0]
    params = hist.data["Instrument Parameters"][0]
    widths = {k: float(params[k][1]) for k in "UVWXY"}
    widths["Z"] = float(params.get("Z", [0, 0])[1])
    cov = project.data["Covariance"]["data"]
    sigmas = {str(key).split(":")[-1]: float(sigma) for key, sigma in zip(cov["varyList"], cov["sig"])}
    x, y = source[:, :2].T
    bg = np.asarray(hist.getdata("Background"))
    calc = np.asarray(hist.getdata("Ycalc"))
    residual = y - calc
    idx = int(np.argmax(np.abs(residual)))
    limits = (x[0], x[-1])
    physical = _physical(widths, limits)
    instrument = {**params, "Z": params.get("Z", [0., 0., False])}

    def fwhm(pos):
        return float(GSASIIpwd.getFWHM(pos, instrument))

    peaks = _matched(x, y, calc - bg, bg, result["bragg_deg"], fwhm) if physical else []
    result.update(widths=widths, width_esd={k: sigmas[k] for k in terms if k in sigmas},
                  zero_esd=sigmas.get("Zero"), matched_deg=peaks, peak_count=len(peaks),
                  max_residual_fraction=float(abs(residual[idx]) / y.max()),
                  max_residual_deg=float(x[idx]), max_residual=float(residual[idx]),
                  instrument_file=None, fwhm_file=None, export_kind=None, quality_issues=[],
                  calibration_role=role)
    if role in ("geometry", "sensitivity"):
        return
    if not physical:
        result["quality_issues"].append("实测区间内峰形宽度非物理，未导出。")
        return
    if len(peaks) < 3:
        result["quality_issues"].append("可辨峰少于 3 组，未导出。")
        return
    if any(k not in sigmas for k in (*terms, "Zero")) or cov["Rvals"].get("SVD0") or not result["converged"]:
        result["quality_issues"].append("参数缺失、矩阵奇异或未收敛，未导出。")
        return
    baseline = candidates[2] if role == "fixed_cell" else candidates[7]
    step = float(np.median(np.diff(x)))
    issues = _issues(result, cov["Rvals"], terms, mode, baseline, step, fwhm)
    if "Lam2" in params and params.get("I(L2)/I(L1)", [0, 0])[1] <= 0:
        issues.append("输入含第二波长但强度比不为正，请核实双线设置。")
    if np.any(bg < 0):
        issues.append("拟合中出现负背景。")
    kind = "trial" if issues else "candidate"
    name = f"{kind}_{stem}"
    text = _profile_text(hist, kind, limits)
    # 单条谱线的对称峰形估计，不含 Kα 双线间距和轴向不对称项。
    curve = np.array([fwhm(t) for t in x])
    if not np.isfinite(curve).all() or curve.min() <= 0:
        raise ValueError("实测范围内出现无效的仪器半高宽。")
    np.savetxt(name + "_fwhm.csv", np.column_stack([x, curve]), delimiter=",", fmt="%.17g",
               header="two_theta_deg,fwhm_deg", comments="")
    Path(name + ".instprm").write_text(text, encoding="utf-8")
    result.update(export_kind=kind, quality_issues=issues, instrument_file=name + ".instprm",
                  fwhm_file=name + "_fwhm.csv", fwhm_range_deg=[float(curve.min()), float(curve.max())])
