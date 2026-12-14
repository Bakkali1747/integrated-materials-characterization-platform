"""Profile ASCII 的采集条件与标样对照。角度覆盖需另按实测点计算。"""

import math
import re

_ANGLE = {"deg": 1, "°": 1, "degree": 1, "degrees": 1}
_SPEED = {"deg/min": 1, "°/min": 1, "deg/sec": 60, "deg/s": 60, "°/s": 60}
# 原始字段、统一键名、显示名、显示单位和换算系数。狭缝的长度和角度不能互换。
_FIELDS = {
    "target": ("target", "靶材", "", None),
    "voltage": ("voltage_kv", "管电压", " kV", {"kv": 1, "v": .001}),
    "current": ("current_ma", "管电流", " mA", {"ma": 1, "a": 1000, "μa": .001, "ua": .001}),
    "divergence slit": ("divergence_slit_deg", "发散狭缝", "°", _ANGLE),
    "scatter slit": ("scatter_slit_deg", "散射狭缝", "°", _ANGLE),
    "receiving slit": ("receiving_slit_mm", "接收狭缝", " mm", {"mm": 1, "μm": .001, "um": .001}),
    "drive axis": ("drive_axis", "扫描轴", "", None),
    "scan mode": ("scan_mode", "扫描模式", "", None),
    "scan speed": ("scan_speed_deg_min", "扫描速度", "°/min", _SPEED),
    "sampling pitch": ("sampling_pitch_deg", "采样步长", "°", _ANGLE),
    "preset time": ("preset_time_s", "预置时间", " s", {"sec": 1, "s": 1, "ms": .001, "min": 60}),
}
_OPTICS = {"target", "divergence_slit_deg", "scatter_slit_deg", "receiving_slit_mm", "drive_axis"}
_VALUE = re.compile(r"([+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(?:\(([^()]+)\)|([^()]+))")


def _text(key, value):
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    if value.casefold() in {"", "n/a", "na", "none", "unknown", "null", "-", "--", "—", "?", "未知", "未指定"}:
        return None
    if key == "target":
        return value.capitalize() if re.fullmatch(r"[a-zA-Z]{1,2}", value) else None
    if key == "drive_axis":
        value = re.sub(r"\s*[-–−]\s*", "-", value.casefold().replace("θ", "theta"))
        if value == "theta-2theta":
            return "Theta-2Theta"
    return value


def _number(value, factors):
    match = _VALUE.fullmatch(value.strip())
    if not match:
        return None
    unit = "".join((match[2] or match[3]).casefold().split())
    number = float(match[1]) * factors.get(unit, 0)
    return number if math.isfinite(number) and number > 0 else None


def parse_measurement_conditions(header):
    """只识别采集区段中的已知字段。兼容无节标题的简版导出，忽略有冲突或单位不明的值。"""
    result = {}
    active = not any(line.lstrip().startswith("#") for line in header)
    for line in header:
        if line.lstrip().startswith("#"):
            active = " ".join(line.lstrip()[1:].casefold().split()) in {"measurement condition", "measurement conditions"}
            continue
        if not active:
            continue
        name, sep, raw = line.partition("=")
        field = _FIELDS.get(" ".join(name.casefold().split()))
        if not sep or not field:
            continue
        key, _, _, factors = field
        value = _number(raw, factors) if factors else _text(key, raw)
        result[key] = value if key not in result or result[key] == value else None
    return {key: value for key, value in result.items() if value is not None}


def _checked(conditions, key, numeric):
    value = (conditions or {}).get(key)
    if not numeric:
        return _text(key, value)
    if type(value) in (int, float) and math.isfinite(value) and value > 0:
        return value
    return None


def compare_conditions(standard, sample):
    """对照两个 measurement_conditions 字典。缺失与明确不符分别记录。"""
    differences, missing, matches = [], [], []
    optics_mismatch = False
    for key, label, unit, factors in _FIELDS.values():
        a = _checked(standard, key, factors)
        b = _checked(sample, key, factors)
        if a is None or b is None:
            who = "标样和样品" if a is b else "标样" if a is None else "样品"
            missing.append(f"{who}的{label}未知")
            continue
        if factors:
            same = math.isclose(a, b, rel_tol=1e-8)
            left, right = f"{a:.10g}{unit}", f"{b:.10g}{unit}"
        else:
            same = a.casefold() == b.casefold()
            left, right = a, b
        if same:
            matches.append(f"{label} {left}")
        else:
            differences.append(f"{label}不同，标样 {left}，样品 {right}")
            optics_mismatch |= key in _OPTICS
    return {"differences": differences, "missing": missing, "matches": matches, "optics_mismatch": optics_mismatch}
