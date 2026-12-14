"""GSAS-II 单谱单相精修。客户端只读文本结果，GSAS-II 独立运行。"""

import hashlib
import json
import math
import os
import re
import subprocess
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from application_paths import resource_root
from core import __version__
from core.calibration_peaks import attach_reviews
from core.xrd import read_xrd
from export.provenance import artifact_hashes, git_state

RECORD = "refinement_record.json"
KIND = "gsasii_single_phase_v1"
CALIBRATION = "gsasii_instrument_calibration_v1"


@dataclass(frozen=True)
class RefinementConfig:
    path: Path
    cif: Path
    instrument: Path
    output: Path
    python: str
    gsas_dir: str
    calibrated: bool = False
    calibration: bool = False
    standard_confirmed: bool = False


def engine_defaults():
    """默认只使用本机配置，其他安装可手动指定。"""
    return os.getenv("GSASII_PYTHON", ""), os.getenv("GSASII_DIR", "")


def _engine(config):
    python = Path(config.python).expanduser().absolute()
    if not python.is_file() or not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?", python.name, re.I):
        raise ValueError("请选择 GSAS-II 环境中的 Python 解释器（python.exe）。")
    root = Path(config.gsas_dir).expanduser().resolve() if config.gsas_dir else None
    if root:
        if (root / "GSASIIscriptable.py").is_file() and root.name.lower() == "gsasii":
            root = root.parent
        if not (root / "GSASII" / "GSASIIscriptable.py").is_file():
            raise ValueError("GSAS-II 目录下找不到 GSASII/GSASIIscriptable.py。")
    return str(python), str(root or "")


def _snapshot(source, directory, kind, extensions):
    path = Path(source).resolve()
    if not path.is_file() or path.suffix.lower() not in extensions:
        raise ValueError(f"请选择一个{kind}文件（{' / '.join(extensions)}）。")
    raw = path.read_bytes()
    if not raw.strip():
        raise ValueError(f"{kind}文件为空。")
    if path.suffix.lower() == ".cif":
        if len(re.findall(rb"(?im)^[ \t]*data_\S+", raw.removeprefix(b"\xef\xbb\xbf"))) != 1:
            raise ValueError("单相精修需要仅含一个 data_ 数据块的结构 CIF。")
        filename = "phase.cif"
    else:
        # GSAS-II 会执行 CorrectionCode。仅接收不含脚本的参数快照。
        if b"correctioncode" in b"".join(raw.lower().split()):
            raise ValueError("不支持带有 CorrectionCode 脚本的仪器参数文件。")
        if (len(re.findall(rb"(?im)^#[ \t]*bank[ \t]+\d+", raw)) > 1
                or len(re.findall(rb"(?im)(?:^|;)[ \t]*bank[ \t]*:", raw)) > 1
                or any(int(n) != 1 for n in re.findall(rb"(?im)^INS\s+BANK\s+(\d+)", raw))):
            raise ValueError("仅支持单个 bank 的仪器参数文件。")
        filename = "instrument" + path.suffix.lower()
    (directory / filename).write_bytes(raw)
    return {"path": str(path), "file": filename, "sha256": hashlib.sha256(raw).hexdigest()}


def _prepare(config, directory, record):
    record["cif"] = _snapshot(config.cif, directory, "结构 CIF", (".cif",))
    record["instrument"] = _snapshot(config.instrument, directory, "仪器参数", (".instprm", ".prm"))
    header = (directory / record["instrument"]["file"]).read_bytes().splitlines()[0]
    if b"IMCP-TRIAL" in header:
        if config.calibrated:
            raise ValueError("试算仪器文件不能声明为已标定。请取消勾选或提供已核实的仪器文件。")
        record["warnings"].append("正在使用试算仪器参数，请勿作为正式校准依据。")
    data = read_xrd(config.path)
    x, y = data.frame[["two_theta_deg", "intensity"]].to_numpy(dtype=float).T
    if x[0] <= 0 or x[-1] >= 180:
        raise ValueError("常波长 X 射线精修要求 0° < 2θ < 180°。")
    if np.any(y < 0) or np.count_nonzero(y) < 10:
        raise ValueError("精修需非负原始计数，且至少有 10 个有效正计数点。请勿预先扣背底。")
    record.update(raw_sha256=data.metadata["sha256"], parser=data.metadata["parser"],
                  points=len(x), range_deg=[x[0], x[-1]], sigma="sqrt(max(I,1)); zero counts excluded",
                  measurement_conditions=data.metadata.get("measurement_conditions", {}),
                  companion_sha256=data.metadata.get("companion_sha256"))
    record["warnings"].extend(data.warnings)
    if b"IMCP-" in header:
        bounds = re.search(rb"range=([0-9.]+),([0-9.]+)", header)
        if bounds and (x[0] < float(bounds[1]) - 1e-6 or x[-1] > float(bounds[2]) + 1e-6):
            record["warnings"].append("原始谱超出仪器参数的标定扫描范围，范围外的峰宽未经验证。")
    if np.any(y == 0):
        record["warnings"].append(f"GSAS-II 将 {int(np.sum(y == 0))} 个零计数点赋予零权重。")
    np.savetxt(directory / "pattern.xye", np.column_stack([x, y, np.sqrt(np.maximum(y, 1))]), fmt="%.17g")


def _launch(python, root, directory, instrument, checkpoint, mode="refine"):
    script = resource_root() / "core" / "gsas_worker.py"
    env = os.environ.copy()
    base = Path(python).parent
    bins = ("", "Library/mingw-w64/bin", "Library/usr/bin", "Library/bin", "Scripts", "DLLs")
    env["PATH"] = os.pathsep.join([*(str(base / b) for b in bins), env.get("PATH", "")])
    env["MPLBACKEND"] = "Agg"
    env["MPLCONFIGDIR"] = str(directory.parent / ".mplconfig")
    command = [python, "-I", "-X", "utf8", "-u", str(script), root, instrument, mode]
    steps = 6 if mode == "refine" else 10 if mode == "reference" else 9
    log_path = directory / "gsas.log"
    with log_path.open("wb") as log:
        with subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                              stdout=log, stderr=subprocess.STDOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                last_step = 0
                while process.poll() is None:
                    stage = max((int(p.name[:2]) for p in directory.glob("[0-9][0-9]_*.gpx")), default=0)
                    if stage != last_step:
                        last_step = stage
                        checkpoint(15 + 75 * stage // steps, f"GSAS-II 正在计算方案 {stage}/{steps}")
                    else:
                        checkpoint(None, None)
                    try:
                        process.wait(timeout=0.25)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
    if process.returncode or not (directory / "results.json").is_file():
        with log_path.open("rb") as log:
            log.seek(max(0, log_path.stat().st_size - 1500))
            tail = log.read().decode("utf-8", errors="replace").strip().splitlines()
        reason = tail[-1][-350:] if tail else f"进程退出码 {process.returncode}"
        raise RuntimeError(f"GSAS-II 执行失败。{reason}\n请检查外部环境及结构和仪器参数。日志位于 {log_path}")
    return json.loads((directory / "results.json").read_text(encoding="utf-8"))


def _write(directory, record):
    pending = directory / "record.tmp"
    pending.write_text(json.dumps(record, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")
    pending.replace(directory / RECORD)


def execute(config, *, progress=lambda percent, text: None, cancelled=lambda: False, cancel_exception=None):
    """一次任务只处理一个原始谱、一个结构与一个仪器配置。"""
    python, root = _engine(config)
    now = datetime.now().astimezone()
    sample = Path(config.path).stem
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", sample)[:60].strip(" .")
    run_id = now.strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
    prefix = "calibration" if config.calibration else "refinement"
    directory = Path(config.output).resolve() / f"{prefix}_{name}" / run_id
    directory.mkdir(parents=True)
    record = dict(kind=KIND, sample=sample, run_id=run_id, status="started", software_version=__version__,
                  git=git_state(), started=now.isoformat(), raw_file=str(Path(config.path).resolve()),
                  python=python, gsas_dir=root, calibrated=config.calibrated, warnings=[], review="pending")
    if config.calibration:
        record.update(kind=CALIBRATION, calibration=True, standard_confirmed=config.standard_confirmed)
        if not config.standard_confirmed:
            record["warnings"].append("标样和采集条件尚未确认。仅试算，峰形可能包含标样本身的展宽。")
        record["warnings"].append("导出的 Zero 可能包含装样偏差。换样时请核对高度和光路，限相同配置使用。")
    elif not config.calibrated:
        record["warnings"].append("仪器参数未标定，仅供试算。请勿据此报告晶格常数、尺寸或微应变。")
    _write(directory, record)

    def checkpoint(percent, message):
        if cancelled():
            record["status"] = "cancelled"
            raise (cancel_exception or RuntimeError)("精修已取消，未完成的文件保留在运行目录中。")
        if percent is not None:
            progress(percent, message)

    try:
        checkpoint(5, "核对原始谱、结构与仪器文件")
        _prepare(config, directory, record)
        _write(directory, record)
        checkpoint(15, "正在启动本机 GSAS-II")
        args = python, root, directory, record["instrument"]["file"], checkpoint
        if config.calibration:
            mode = ("reference" if config.calibrated else "standard") if config.standard_confirmed else "trial"
            results = _launch(*args, mode=mode)
            record["warnings"].extend(results["notices"])
        else:
            results = _launch(*args)
        checkpoint(95, "核对精修结果与输出文件")
        candidates = results["candidates"]
        record.update(engine=results["engine"], candidates=candidates)
        failures = [item for item in candidates if item["status"] == "failed"]
        if len(failures) == len(candidates):
            raise RuntimeError(f"精修未产生有效结果。{failures[0]['error']}\n日志位于 {directory / 'gsas.log'}")
        if failures:
            record["warnings"].append(f"{len(failures)} 个方案计算失败，请查看各方案和日志。")
        if config.calibration:
            checkpoint(97, "核对各峰残差及半高宽")
            attach_reviews(directory, candidates, save=True)
            exports = [c["export_kind"] for c in candidates if c.get("instrument_file")]
            record["calibration_status"] = ("candidate" if "candidate" in exports else "trial" if exports else "blocked")
            if not exports:
                record["warnings"].append("没有可用的仪器参数文件。请检查有效峰数、收敛性和峰形参数。")
        hashes = artifact_hashes(directory)
        hashes.pop(RECORD, None)
        record.update(status="success", artifacts_sha256=hashes, finished=datetime.now().astimezone().isoformat())
        _write(directory, record)
        completed = load_completed_run(directory)
        checkpoint(100, "精修计算完成，方案待复核")
        return completed
    except Exception as exc:
        if record["status"] != "cancelled":
            record["status"] = "failed"
        record["error"] = str(exc)
        _write(directory, record)
        raise


def _artifact(directory, record, name, ext):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+" + re.escape(ext), name):
        raise ValueError(f"精修文件路径异常。请检查 {name}。")
    file = directory / name
    if (file.resolve().parent != directory or not file.is_file()
            or hashlib.sha256(file.read_bytes()).hexdigest() != record["artifacts_sha256"].get(name)):
        raise ValueError(f"精修文件缺失或校验不符。请检查 {name}。")
    return file


def instrument_path(completed, candidate):
    """点击复用时重新检查，避免载入后被修改的仪器文件传给新任务。"""
    record = completed["record"]
    if (record.get("kind") != CALIBRATION or candidate not in record["candidates"]
            or candidate.get("status") != "success" or not candidate.get("instrument_file")):
        raise ValueError("当前方案没有可复用的仪器文件。")
    return _artifact(completed["directory"], record, candidate["instrument_file"], ".instprm")


def load_completed_run(directory):
    """仅读取摘要和校验本地文件，不反序列化外部 GPX，也不执行保存的命令。"""
    directory = Path(directory).resolve()
    record = json.loads((directory / RECORD).read_text(encoding="utf-8"))
    if (record.get("kind") not in (KIND, CALIBRATION) or record.get("status") != "success"
            or (record.get("kind") == CALIBRATION) != bool(record.get("calibration"))
            or not isinstance(record.get("sample"), str) or not isinstance(record.get("calibrated"), bool)
            or not isinstance(record.get("warnings"), list) or not isinstance(record.get("candidates"), list)
            or not any(row["status"] == "success" for row in record["candidates"])):
        raise ValueError("请选择已完成的单样品单相精修运行目录。")
    for item in record["candidates"]:
        if (not isinstance(item.get("name"), str) or not isinstance(item.get("warnings"), list)
                or not isinstance(item.get("error", ""), str)):
            raise ValueError("候选方案说明不完整。")
        if item["status"] == "failed":
            if item.get("gpx") or item.get("profile") or item.get("instrument_file") or item.get("fwhm_file"):
                raise ValueError("失败方案不能作为精修结果载入。")
            continue
        values = [*item["cell"], item["rwp"], item["gof"], item["zero"], *item["bragg_deg"]]
        if record.get("calibration"):
            if item.get("peak_review_file"):
                _artifact(directory, record, item["peak_review_file"], ".csv")
            values.extend(item["widths"].values())
            values.extend(item["width_esd"].values())
            if item.get("zero_esd") is not None:
                values.append(item["zero_esd"])
            if item.get("instrument_file"):
                if (item.get("calibration_role") not in ("fixed_cell", "lorentz", "angular")
                        or item.get("export_kind") not in ("trial", "candidate") or item["refine_cell"]
                        or (item["export_kind"] == "candidate" and (item["quality_issues"] or not record["standard_confirmed"]))):
                    raise ValueError("标定候选的记录与输出状态不一致。")
                _artifact(directory, record, item["instrument_file"], ".instprm")
                _artifact(directory, record, item["fwhm_file"], ".csv")
        if item.get("max_shift_sigma") is not None:
            values.append(item["max_shift_sigma"])
        corr = item.get("max_correlation")
        if corr is not None:
            values.append(corr["percent"])
            if len(corr["parameters"]) != 2 or not all(isinstance(p, str) for p in corr["parameters"]):
                raise ValueError("参数相关性记录无效。")
        if item["status"] != "success" or len(item["cell"]) != 7 or not all(math.isfinite(n) for n in values):
            raise ValueError("精修参数缺失或无效。")
        for key, ext in (("gpx", ".gpx"), ("profile", ".csv")):
            _artifact(directory, record, item[key], ext)
    if record.get("calibration"):
        attach_reviews(directory, record["candidates"])
    return {"directory": directory, "record": record, "candidates": record["candidates"]}
