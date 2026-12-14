"""标样与样品采集条件的读取、单位换算、缺失和差异。"""

import pytest

from core.xrd import inspect_xrd_table, read_xrd
from core.xrd_conditions import compare_conditions, parse_measurement_conditions

_HEADER = """# Measurement Condition
    X-ray tube
        target = Cu
        voltage = 40.0 (kV)
        current = 30.0 (mA)
    Slits
        divergence slit = 1.0 (deg)
        scatter slit = 1.0 (deg)
        receiving slit = 0.300 (mm)
    Scanning
        drive axis = Theta-2Theta
        scan range = 25.000 - 60.000
        scan mode = Continuous Scan
        scan speed = 4.0 (deg/min)
        sampling pitch = 0.0200 (deg)
        preset time = 0.30 (sec)
"""


def test_profile_conditions_in_preview_and_reader(tmp_path):
    path = tmp_path / "profile.txt"
    text = ("/// Profile Data Ascii Dump (XRD) ///\nGroup : 测试\n# Profile Datafile\ncurrent = 1 (mA)\n"
            + _HEADER + "# Data [ Total No. = 5 ]\n<2Theta> <I>\n25 2\n25.02 4\n25.04 6\n25.06 3\n25.08 1\n")
    path.write_bytes(text.encode("gbk"))
    info = read_xrd(path).metadata
    assert info["xray_target"] == "Cu"
    assert info["measurement_conditions"] == inspect_xrd_table(path)["metadata"]["measurement_conditions"]
    assert info["measurement_conditions"] == {
        "target": "Cu", "voltage_kv": 40., "current_ma": 30., "divergence_slit_deg": 1., "scatter_slit_deg": 1.,
        "receiving_slit_mm": .3, "drive_axis": "Theta-2Theta", "scan_mode": "Continuous Scan",
        "scan_speed_deg_min": 4., "sampling_pitch_deg": .02, "preset_time_s": .3,
    }


def test_equivalent_conditions_across_units_and_spacing():
    reference = parse_measurement_conditions(_HEADER.splitlines())
    translated = parse_measurement_conditions([
        "target = CU", "Voltage=40000 V", "current = .03 ( A )", "divergence   slit = 1°",
        "scatter slit = +1 (degree)", "  receiving slit = 300 (µm)", "drive axis= θ - 2θ",
        "scan mode=Continuous  SCAN", "scan speed = 4 ° / min", "sampling pitch = 2e-2°", "preset time=300 ms",
    ])
    check = compare_conditions(reference, translated)
    assert not check["optics_mismatch"]
    assert check["differences"] == check["missing"] == []
    assert len(check["matches"]) == 11


def test_speed_and_time_differences_are_not_optics_changes():
    conditions = parse_measurement_conditions(_HEADER.splitlines())
    check = compare_conditions(conditions, dict(conditions, scan_speed_deg_min=5, preset_time_s=.24))
    assert check["differences"] == ["扫描速度不同，标样 4°/min，样品 5°/min", "预置时间不同，标样 0.3 s，样品 0.24 s"]
    assert not check["optics_mismatch"]
    assert not check["missing"] and len(check["matches"]) == 9


@pytest.mark.parametrize("key, other", [
    ("target", "Co"), ("drive_axis", "2Theta"), ("divergence_slit_deg", .5),
    ("scatter_slit_deg", 2), ("receiving_slit_mm", .6),
])
def test_optics_mismatch(key, other):
    conditions = parse_measurement_conditions(_HEADER.splitlines())
    check = compare_conditions(conditions, {**conditions, key: other})
    assert check["optics_mismatch"] and len(check["differences"]) == 1


def test_conflicting_unknown_and_missing_conditions():
    unknown = parse_measurement_conditions([
        "# Profile Datafile", "drive axis = Theta-2Theta", "# Measurement Condition",
        "target = Cu", "target = Co", "divergence slit = 1 mm", "receiving slit = 0.3 deg", "voltage = 40",
        "scan speed = nan (deg/min)", "preset time = 1e999 (sec)", "scan mode = unknown",
        "# Other", "current = 30 mA",
    ])
    assert unknown == {}
    check = compare_conditions(None, {"target": "Cu", "voltage_kv": -1, "current_ma": float("nan")})
    assert not check["differences"] and not check["matches"] and not check["optics_mismatch"]
    assert len(check["missing"]) == 11
    assert "标样的靶材未知" in check["missing"]
