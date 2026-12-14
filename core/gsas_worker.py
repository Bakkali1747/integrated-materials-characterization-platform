"""独立运行于 GSAS-II Python 中。只使用当前任务目录内的新项目。"""

import json
import math
import platform
import shutil
import sys
import traceback
from pathlib import Path

if sys.platform == "win32" and __name__ == "__main__":
    # 冻结客户端可能把自己的 DLL 目录传给子进程。只在本进程恢复默认查找顺序。
    import ctypes

    ctypes.windll.kernel32.SetDllDirectoryW(None)

import numpy as np  # noqa: E402

# 每项从指定的父项目复制，避免前一方案污染下一方案。
PLAN = (
    ("01_scale_background", "尺度与背景", 0, False, False),
    ("02_cell_only", "释放晶胞", 1, True, False),
    ("03_zero_only", "释放零点", 1, False, True),
    ("04_cell_zero_simultaneous", "同时释放晶胞和零点", 1, True, True),
    ("05_cell_then_zero", "先晶胞后零点", 2, True, True),
    ("06_zero_then_cell", "先零点后晶胞", 3, True, True),
)
CELL_KEYS = ("length_a", "length_b", "length_c", "angle_alpha", "angle_beta", "angle_gamma", "volume")


def _check_pattern(hist, source):
    x, y, sigma = source.T
    for code, expected in (("X", x), ("Yobs", y), ("Yweight", np.where(y > 0, 1 / sigma**2, 0))):
        actual = np.asarray(hist.getdata(code))
        if actual.shape != x.shape or not np.allclose(actual, expected, atol=0, rtol=1e-12):
            raise ValueError(f"GSAS-II 的 {code} 与原始数据不一致，请检查谱线和仪器文件。")


def _create_project(gsas, instrument, source, initial):
    project = gsas.G2Project(newgpx=str(initial))
    hist = project.add_powder_histogram(str(Path("pattern.xye").resolve()), str(Path(instrument).resolve()), fmthint="xye")
    params = hist.data["Instrument Parameters"][0]
    if params["Type"][0] != "PXC" or "Zero" not in params:
        raise ValueError("仅支持含 Zero 参数的常波长粉末 X 射线仪器文件（PXC）。")
    _check_pattern(hist, source)
    phase = project.add_phase(str(Path("phase.cif").resolve()), histograms=[hist], fmthint="CIF", useNet=False)
    if len(project.histograms()) != 1 or len(project.phases()) != 1 or not phase.atoms():
        raise ValueError("精修需要一条粉末谱和一个含有原子位点的晶体结构。")
    hist.clear_refinements({"Sample Parameters": ["Scale", "Shift", "DisplaceX", "DisplaceY", "Transparency",
                                                   "Absorption", "SurfRoughA", "SurfRoughB"]})
    hist.set_refinements({"Background": {"type": "chebyschev-1", "no. coeffs": 6, "refine": True}})
    phase.clear_HAP_refinements({k: True for k in ("Scale", "Mustrain", "Size", "Pref.Ori.", "HStrain")}, [hist])
    phase.set_HAP_refinements({"Scale": True}, [hist])
    phase.set_refinements({"Atoms": {"all": ""}, "Cell": False})
    for value in params.values():
        if isinstance(value, list) and len(value) >= 3 and isinstance(value[2], bool):
            value[2] = False
    project.set_Controls("cycles", 8)
    project.save()
    return phase.name


def _max_correlation(cov):
    matrix = np.asarray(cov.get("covMatrix"), dtype=float)
    if matrix.ndim != 2 or not np.all(np.isfinite(matrix)) or np.any(np.diag(matrix) <= 0):
        return None
    sigma = np.sqrt(np.diag(matrix))
    corr = np.abs(matrix / np.outer(sigma, sigma))
    np.fill_diagonal(corr, 0)
    i, j = np.unravel_index(corr.argmax(), corr.shape)
    return {"percent": float(corr[i, j] * 100), "parameters": [str(cov["varyList"][k]) for k in (i, j)]}


def _refine(project, cell, zero, terms=(), max_passes=4):
    project.phases()[0].set_refinements({"Cell": cell})
    instrument = project.histograms()[0].data["Instrument Parameters"][0]
    instrument["Zero"][2] = zero
    for key in ("U", "V", "W", "X", "Y", "Z"):
        if key in instrument:
            instrument[key][2] = key in terms
        elif key in terms:
            raise ValueError(f"缺少峰形参数 {key}。")
    for count in range(1, max_passes + 1):
        # 原生 refine 可能只打印失败。先清掉继承的协方差，防止误读父项目指标。
        project.data["Covariance"]["data"] = {}
        project.refine(makeBack=False)
        values = project.data["Covariance"]["data"].get("Rvals")
        if not values:
            raise ValueError("GSAS-II 未返回新的精修统计量，请检查日志。")
        shift = values.get("Max shft/sig")
        if values.get("converged") and shift is not None and abs(shift) <= 0.01:
            break
    return count


def _collect(project, stem, source):
    hist, phase = project.histograms()[0], project.phases()[0]
    _check_pattern(hist, source)
    cov = project.data["Covariance"]["data"]
    stats = cov["Rvals"]
    params = hist.data["Instrument Parameters"][0]
    values, esds = phase.get_cell_and_esd()
    cell = [float(values[key]) for key in CELL_KEYS]
    scale = float(phase.data["Histograms"][hist.name]["Scale"][0])
    if min(cell) <= 0 or max(cell[3:6]) >= 180 or scale <= 0:
        raise ValueError("出现不合理的晶胞或非正的相尺度，请检查结构、谱线和仪器参数。")
    x, observed, calculated, background = [np.asarray(hist.getdata(key), dtype=float)
                                           for key in ("X", "Yobs", "Ycalc", "Background")]
    profile = np.column_stack((x, observed, calculated, observed - calculated, background))
    if not np.isfinite(profile).all():
        raise ValueError("谱线含非有限数值。")
    refs = hist.reflections()[phase.name]
    ticks = [float(r[5 + int(refs.get("Super", 0))]) for r in refs["RefList"]]
    ticks = [t for t in ticks if x[0] <= t <= x[-1]]
    if not ticks:
        raise ValueError("扫描范围内没有该相的 Bragg 反射。")
    warnings = []
    shift = stats.get("Max shft/sig")
    if not stats.get("converged"):
        warnings.append("GSAS-II 未报告收敛。")
    if shift is None or not math.isfinite(shift):
        warnings.append("缺少最大参数位移与标准不确定度之比。")
    elif abs(shift) > 0.01:
        warnings.append(f"最大位移 / σ 为 {shift:.4g}，超过 0.01，参数仍可能变化。")
    if stats.get("SVD0"):
        warnings.append(f"有 {stats['SVD0']} 个奇异方向，参数可能无法独立确定。")
    correlation = _max_correlation(cov)
    if correlation is None:
        warnings.append("协方差不可用，无法验证参数相关性。")
    elif correlation["percent"] >= 95:
        names = correlation["parameters"]
        if any(p.endswith(":Zero") for p in names) and any("::A" in p for p in names):
            warnings.append("晶胞与零点高度相关。建议先用标样确定零点，再复核晶胞参数。")
        else:
            warnings.append("存在高度相关的参数，请核实是否能同时精修。")
    message = str(stats.get("msg") or "").strip()
    if message and not message.startswith("Note highly correlated parameters:"):
        warnings.append(message)
    if np.any(background < 0):
        warnings.append("存在负背景，请核对背景模型。")
    if len(ticks) < 4:
        warnings.append("扫描范围内反射数少，晶胞和零点可能难以分离。")
    filename = f"{stem}.csv"
    np.savetxt(filename, profile, delimiter=",", fmt="%.17g", comments="",
               header="two_theta_deg,observed,calculated,difference,background")
    return dict(rwp=float(stats["Rwp"]), gof=float(stats["GOF"]), scale=scale, cell=cell,
                cell_esd=[float(esds.get(k, 0)) or None for k in CELL_KEYS], zero=float(params["Zero"][1]),
                nobs=int(stats["Nobs"]), nvars=int(stats["Nvars"]), converged=bool(stats.get("converged")),
                max_shift_sigma=float(shift) if shift is not None else None, max_correlation=correlation,
                gsas_message=message,
                refined_parameters=[str(k) for k in cov["varyList"]], bragg_deg=ticks,
                gpx=f"{stem}.gpx", profile=filename, warnings=warnings)


def run(root, instrument, mode="refine"):
    if root:
        sys.path.insert(0, root)
    from GSASII import GSASIIpath
    from GSASII import GSASIIscriptable as gsas

    initial = Path("00_unrefined.gpx").resolve()
    source = np.loadtxt("pattern.xye")
    phase = _create_project(gsas, instrument, source, initial)
    engine = dict(python=platform.python_version(), gsas=GSASIIpath.getG2VersionInfo(), phase=phase,
                  background="chebyschev-1 (6)", profile="locked", cycles=8, max_passes=4)
    plan = list(PLAN)
    notices = []
    calibration = mode != "refine"
    if calibration:
        # -I 隔离系统环境，只从随安装包提供的同目录载入标定模块。
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import gsas_calibration as cal

        plan.extend(cal.EXTRA_PLAN)
        engine.update(profile="standard", calibration_mode=mode, calibration_max_passes=12)
    projects = {0: initial}
    candidates = []
    for index, (stem, label, parent, cell, zero) in enumerate(plan, 1):
        print(f"--- {stem} ---", flush=True)
        item = dict(name=label, id=stem, parent=parent, refine_cell=cell, refine_zero=zero)
        terms = ()
        if calibration:
            role, terms = cal.BRANCHES.get(stem, ("geometry", ()))
            item.update(calibration_role=role, released_widths=terms)
            if role in ("lorentz", "angular"):
                reason = cal.skip_reason(role, mode, candidates[2])
                if reason:
                    notices.append(reason)
                    continue
        try:
            if parent not in projects:
                raise ValueError("前置方案计算失败，已跳过。")
            path = initial.with_name(stem + ".gpx")
            shutil.copyfile(projects[parent], path)
            project = gsas.G2Project(str(path))
            passes = _refine(project, cell, zero, terms, 12 if index >= 8 else 4)
            result = _collect(project, stem, source)
            if calibration:
                cal.assess(result, project, role, terms, mode, source, stem, candidates)
            json.dumps(result, allow_nan=False)
            item.update(result, status="success", passes=passes)
            projects[index] = path
        except Exception as exc:
            traceback.print_exc()
            item.update(status="failed", error=f"{type(exc).__name__}: {exc}", warnings=[], gpx=None, profile=None)
        candidates.append(item)
    Path("results.json").write_text(json.dumps(dict(engine=engine, candidates=candidates, notices=notices),
                                              ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    run(*sys.argv[1:])
