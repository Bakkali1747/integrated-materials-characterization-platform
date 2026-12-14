"""适用性只比较原始角度和采集条件，不应改写或应用仪器参数。"""

import csv
import hashlib
import json

import numpy as np
import pytest

from core.calibration_review import compare_patterns
from core.refinement_service import CALIBRATION


@pytest.fixture
def run(tmp_path):
    root = tmp_path / "标定"
    root.mkdir()
    file = root / "trial.instprm"
    file.write_text("#GSAS-II instrument parameter file IMCP-TRIAL range=25,60\nW:12\n")
    candidate = dict(name="固定晶胞", id="08_fixed_w", status="success", matched_deg=[28., 47., 56.],
                     export_kind="trial", instrument_file=file.name)
    record = dict(kind=CALIBRATION, sample="standard", range_deg=[25., 60.], candidates=[candidate],
                  raw_sha256="reference", artifacts_sha256={file.name: hashlib.sha256(file.read_bytes()).hexdigest()},
                  run_id="run", measurement_conditions={"target": "Cu", "scan_speed_deg_min": 4.})
    return {"record": record, "directory": root, "candidates": [candidate]}, candidate


def pattern(path, x, target="Cu"):
    header = ("/// Profile Data Ascii Dump (XRD) ///\n# Measurement Condition\n"
              f"target = {target}\nscan speed = 5 (deg/min)\n"
              f"# Data [ Total No. = {len(x)} ]\n<2Theta> <I>\n")
    y = np.full(len(x), 4)
    y[np.isin(x, [15, 44, 65, 82])] = 200
    path.write_text(header + "".join(f"{a} {b}\n" for a, b in zip(x, y, strict=True)))
    return path


def test_comparison_inclusive_nonuniform_range_and_peak_locations(run, tmp_path):
    path = pattern(tmp_path / "=sample.txt", np.r_[np.arange(10, 20, .5), np.arange(20, 91)])
    before = path.read_bytes()
    result = compare_patterns(*run, [path], tmp_path)
    row, = result["rows"]
    assert (row["point_count"], row["below_points"], row["inside_points"], row["above_points"]) == (91, 25, 36, 30)
    assert row["coverage_pct"] == 43.75 and row["overlap"] == [25., 60.]
    assert row["support_range"] == [28., 56.]
    assert row["inside_peaks"] and row["outside_peaks"]
    assert "仅试算" in row["status"] and "部分覆盖" in row["status"]
    assert "扫描速度" in row["differences"][0] and not row["optics_mismatch"]
    assert row["missing"] and row["matches"] == ["靶材 Cu"]
    assert path.read_bytes() == before
    folder = result["directory"]
    record = json.loads((folder / "comparison.json").read_text(encoding="utf-8"))
    assert record["rows"] == result["rows"]
    for name in ("summary.csv", "peaks.csv"):
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == record["artifacts_sha256"][name]
        with (folder / name).open(encoding="utf-8-sig") as fp:
            assert next(csv.DictReader(fp))["sample"] == "'=sample"


def test_six_patterns_in_order_and_no_extrapolation(run, tmp_path):
    paths = [pattern(tmp_path / f"scan{i}.txt", np.linspace(10, 90, 4001)) for i in range(6)]
    report = compare_patterns(*run, paths, tmp_path)
    assert [r["sample"] for r in report["rows"]] == [p.stem for p in paths]
    for row in report["rows"]:
        assert row["inside_points"] == 1751 and row["coverage_pct"] == 43.75
        assert len(row["inside_peaks"]) == 1 and len(row["outside_peaks"]) == 3
        assert all("instrument_fwhm_deg" not in peak for peak in row["peaks"])


def test_optics_mismatch_partial_failure_and_unknown_conditions(run, tmp_path):
    good = pattern(tmp_path / "good.txt", np.arange(30, 51), "Co")
    short = pattern(tmp_path / "short.txt", np.arange(65, 71))
    missing = tmp_path / "missing.txt"
    result = compare_patterns(*run, [missing, good, short], tmp_path)
    error, first, second = result["rows"]
    assert result["status"] == "partial_failure" and error["error"]
    assert first["optics_mismatch"] and first["coverage_pct"] == 100.
    assert second["overlap"] == [] and second["coverage_pct"] == 0 and second["smoothing_points"] == 1
    del run[0]["record"]["measurement_conditions"]
    legacy = compare_patterns(*run, [good], tmp_path)
    assert legacy["rows"][0]["missing"] and not legacy["rows"][0]["matches"]
    assert legacy["directory"] != result["directory"]


def test_cancel_and_tampered_parameter_file(run, tmp_path):
    path = pattern(tmp_path / "a.txt", np.arange(30, 51))
    checks = iter([False, True])
    with pytest.raises(RuntimeError, match="取消"):
        compare_patterns(*run, [path, path], tmp_path, cancelled=lambda: next(checks))
    assert not (tmp_path / "calibration_checks").exists()
    run[0]["record"]["range_deg"] = [10., 90.]
    with pytest.raises(ValueError, match="扫描范围不一致"):
        compare_patterns(*run, [path], tmp_path)
    (run[0]["directory"] / "trial.instprm").write_text("tampered")
    with pytest.raises(ValueError, match="校验不符"):
        compare_patterns(*run, [path], tmp_path)
