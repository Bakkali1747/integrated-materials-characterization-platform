"""单相服务的任务隔离、输入校验和 GSAS-II 数据契约。"""

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from core import gsas_calibration, gsas_worker, refinement_service


@pytest.fixture
def config(tmp_path):
    raw = tmp_path / "示例 粉末.txt"
    raw.write_text("\n".join(f"{25 + i * .02} {i * i}" for i in range(12)))
    cif = tmp_path / "phase.cif"
    cif.write_text("data_test\n")
    instrument = tmp_path / "x.instprm"
    instrument.write_text("#GSAS-II instrument parameters\nType:PXC;Bank:1\n")
    return refinement_service.RefinementConfig(raw, cif, instrument, tmp_path / "out", sys.executable, "")


def _simulate(python, root, directory, instrument, checkpoint):
    assert instrument == "instrument.instprm"
    assert (directory / "phase.cif").read_text() == "data_test\n"
    values = np.loadtxt(directory / "pattern.xye")
    np.testing.assert_array_equal(values[:, 0], 25 + np.arange(12) * .02)
    np.testing.assert_array_equal(values[:, 1], np.arange(12) ** 2)
    np.testing.assert_array_equal(values[:, 2], np.maximum(np.arange(12), 1))
    (directory / "test.gpx").write_bytes(b"opaque")
    (directory / "test.csv").write_bytes(b"synthetic")
    good = dict(name="baseline", status="success", profile="test.csv", gpx="test.gpx", rwp=10.0, gof=2.5,
                cell=[4, 4, 4, 90, 90, 90, 64], zero=0.0, warnings=[], bragg_deg=[25.1])
    bad = dict(name="cell", status="failed", error="failed", warnings=[])
    return {"engine": {"phase": "test"}, "candidates": [good, bad]}


def test_run_preserves_data_and_reopens_without_engine(config, monkeypatch):
    monkeypatch.setattr(refinement_service, "_launch", _simulate)
    raw = config.path.read_bytes()
    run = refinement_service.execute(config)
    assert config.path.read_bytes() == raw
    assert run["record"]["review"] == "pending"
    assert not run["record"]["calibrated"]
    assert "零权重" in str(run["record"]["warnings"])
    assert "未标定" in str(run["record"]["warnings"])
    assert "失败" in str(run["record"]["warnings"])
    other = refinement_service.execute(replace(config, calibrated=True))
    assert other["directory"] != run["directory"] and other["record"]["calibrated"]
    assert refinement_service.load_completed_run(run["directory"]) == run
    (run["directory"] / "test.gpx").write_bytes(b"changed")
    with pytest.raises(ValueError, match="校验不符"):
        refinement_service.load_completed_run(run["directory"])


def test_reject_external_profile(config, monkeypatch):
    monkeypatch.setattr(refinement_service, "_launch", _simulate)
    run = refinement_service.execute(config)
    record = run["record"]
    record["candidates"][0]["profile"] = "../external.csv"
    (run["directory"] / refinement_service.RECORD).write_text(json.dumps(record))
    with pytest.raises(ValueError, match="路径异常"):
        refinement_service.load_completed_run(run["directory"])


@pytest.mark.parametrize("field, text, message", [
    ("instrument", "#GSAS-II\nCorrection Code:print('test')\n", "CorrectionCode"),
    ("instrument", "#GSAS-II\n#Bank 1:\nType:PXC\n#Bank 2:\nType:PXC", "bank"),
    ("instrument", "INS   BANK   2", "bank"),
    ("cif", "data_1\ndata_2\n", "一个 data_"),
    ("cif", "", "为空"),
    ("path", "25 -1\n26 10\n27 20\n28 30\n29 40\n", "非负"),
])
def test_unsupported_inputs_are_rejected_before_launch(config, field, text, message, monkeypatch):
    monkeypatch.setattr(refinement_service, "_launch", lambda *_: pytest.fail("不应启动外部解释器"))
    getattr(config, field).write_text(text)
    with pytest.raises(ValueError, match=message):
        refinement_service.execute(config)
    path, = config.output.rglob(refinement_service.RECORD)
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "failed"


def test_cancel_running_engine(config, monkeypatch):
    class Cancelled(Exception):
        pass

    parent = config.output.parent
    (parent / "core").mkdir()
    (parent / "core" / "gsas_worker.py").write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setattr(refinement_service, "resource_root", lambda: parent)
    checks = iter([False, False, True])
    with pytest.raises(Cancelled):
        refinement_service.execute(config, cancelled=lambda: next(checks), cancel_exception=Cancelled)
    path, = config.output.rglob(refinement_service.RECORD)
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "cancelled"
    with pytest.raises(ValueError, match="已完成"):
        refinement_service.load_completed_run(path.parent)


def test_no_stale_parent_metrics_after_failed_refine():
    histogram = SimpleNamespace(data={"Instrument Parameters": [{"Zero": [0, 0, False]}]})
    phase = SimpleNamespace(set_refinements=lambda flags: None)
    project = SimpleNamespace(data={"Covariance": {"data": {"Rvals": {"Rwp": 12}}}},
                              histograms=lambda: [histogram], phases=lambda: [phase],
                              refine=lambda **kwargs: None)
    with pytest.raises(ValueError, match="未返回新的精修统计量"):
        gsas_worker._refine(project, True, True)


def test_profile_integrity_and_correlation():
    data = {"X": [22, 23], "Yobs": [0, 25], "Yweight": [0, 0.04]}
    hist = SimpleNamespace(getdata=data.__getitem__)
    source = np.array([[22, 0, 1], [23, 25, 5]])
    gsas_worker._check_pattern(hist, source)
    data["Yweight"][0] = 1
    with pytest.raises(ValueError, match="Yweight"):
        gsas_worker._check_pattern(hist, source)
    corr = gsas_worker._max_correlation({"covMatrix": [[4, -1.96], [-1.96, 1]], "varyList": ["zero", "cell"]})
    assert corr["percent"] == pytest.approx(98)
    assert corr["parameters"] == ["zero", "cell"]


def test_installer_includes_standalone_worker():
    spec = Path(__file__).parents[1] / "packaging" / "client.spec"
    assert "core/gsas_worker.py" in spec.read_text(encoding="utf-8")
    assert "core/gsas_calibration.py" in spec.read_text(encoding="utf-8")


@pytest.mark.parametrize("confirmed, calibrated, mode", [
    (False, False, "trial"), (False, True, "trial"), (True, False, "standard"), (True, True, "reference")
])
def test_calibration_round_trip(config, monkeypatch, confirmed, calibrated, mode):
    template = config.instrument.read_bytes()

    def simulate(*args, **kwargs):
        assert kwargs["mode"] == mode
        data = _simulate(*args)
        directory = args[2]
        item = data["candidates"][0]
        kind = "candidate" if confirmed else "trial"
        item.update(id="08_fixed_w", calibration_role="fixed_cell", refine_cell=False, widths={"W": 12.4},
                    width_esd={"W": 0.6}, zero_esd=.002, quality_issues=[] if confirmed else ["未确认"],
                    instrument_file=kind + "_w.instprm", fwhm_file=kind + "_fwhm.csv", export_kind=kind)
        (directory / item["instrument_file"]).write_text("#GSAS-II IMCP-" + kind.upper() + "\nW:12.4\n")
        (directory / item["fwhm_file"]).write_text("two_theta_deg,fwhm_deg\n25,0.06\n26,0.07\n")
        return dict(data, notices=["未放开 U/V/W"])

    monkeypatch.setattr(refinement_service, "_launch", simulate)
    run = refinement_service.execute(replace(config, calibration=True, standard_confirmed=confirmed, calibrated=calibrated))
    assert run["record"]["kind"] == refinement_service.CALIBRATION
    assert run["record"]["calibration_status"] == ("candidate" if confirmed else "trial")
    assert run["record"]["standard_confirmed"] == confirmed
    assert config.instrument.read_bytes() == template
    item = run["candidates"][0]
    inst = refinement_service.instrument_path(run, item)
    assert inst.is_file()
    if not confirmed:
        with pytest.raises(ValueError, match="试算仪器文件不能"):
            refinement_service.execute(replace(config, instrument=inst, calibrated=True))
    (run["directory"] / item["fwhm_file"]).write_text("changed")
    with pytest.raises(ValueError, match="校验不符"):
        refinement_service.load_completed_run(run["directory"])
    inst.write_text("changed")
    with pytest.raises(ValueError, match="校验不符"):
        refinement_service.instrument_path(run, item)


def test_insufficient_standard_data_and_rejected_profile(config, monkeypatch):
    def simulate(*args, **_):
        data = _simulate(*args)
        data["candidates"][0].update(calibration_role="fixed_cell", widths={"W": 2.2}, width_esd={},
                                     quality_issues=["可辨峰不足"], instrument_file=None)
        return dict(data, notices=[])

    monkeypatch.setattr(refinement_service, "_launch", simulate)
    run = refinement_service.execute(replace(config, calibration=True))
    assert run["record"]["calibration_status"] == "blocked"
    with pytest.raises(ValueError, match="没有可复用"):
        refinement_service.instrument_path(run, run["candidates"][0])


def test_calibration_geometry_and_angular_gates():
    plan = {name: (parent, cell, zero) for name, _, parent, cell, zero in gsas_calibration.EXTRA_PLAN}
    assert plan["07_profile_w"] == (4, True, True)
    assert plan["08_fixed_w"] == (3, False, True)
    assert plan["09_fixed_wx"] == (8, False, True)
    assert plan["10_angular"] == (8, False, True)
    base = {"matched_deg": [20, 30, 40, 50, 60, 80]}
    for mode in ("standard", "trial"):
        assert gsas_calibration.skip_reason("angular", mode, base)
    assert not gsas_calibration.skip_reason("angular", "reference", base)
    assert gsas_calibration.skip_reason("angular", "reference", {"matched_deg": [21, 30, 40, 50, 60, 80]})
    assert gsas_calibration.skip_reason("angular", "reference", {"matched_deg": [10, 30, 40, 50, 80]})
    assert gsas_calibration.skip_reason("lorentz", "standard", {"matched_deg": [10, 30]})


def test_unphysical_width_between_positive_end_points():
    # t² - 2t + .9 在 t=1 处为负，但扫描两端为正。
    widths = dict(U=1, V=-2, W=.9, X=0, Y=0, Z=0)
    assert not gsas_calibration._physical(widths, (20, 140))
    assert gsas_calibration._physical(dict(widths, W=1.1), (20, 140))
    assert not gsas_calibration._physical(dict(widths, W=1.1, X=-.1), (20, 140))


def test_count_isolated_peaks_not_duplicate_or_extinct_reflections():
    x = np.arange(200) / 10 + 20
    data = np.zeros(200)
    data[30] = data[100] = data[150] = 250
    calc = data.copy()
    calc[150] = .1
    groups = gsas_calibration._matched(x, data, calc, np.zeros_like(data), [23, 23.1, 30, 35], lambda _: .25)
    assert groups == [23, 30]


def test_stale_profile_flags_are_cleared_and_cell_fixed():
    flags = {}
    inst = {key: [0., 0., True] for key in [*list("UVWXYZ"), "Zero"]}
    hist = SimpleNamespace(data={"Instrument Parameters": [inst]})
    phase = SimpleNamespace(set_refinements=flags.update)
    project = SimpleNamespace(data={"Covariance": {}}, histograms=lambda: [hist], phases=lambda: [phase])
    project.refine = lambda **_: project.data["Covariance"]["data"].update(
        Rvals={"Max shft/sig": 0.003, "converged": True})
    assert gsas_worker._refine(project, False, True, ("W", "X")) == 1
    assert flags == {"Cell": False}
    assert {key for key, value in inst.items() if value[2]} == {"Zero", "W", "X"}
