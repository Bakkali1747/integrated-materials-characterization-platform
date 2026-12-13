"""单相服务的任务隔离、输入校验和 GSAS-II 数据契约。"""

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from core import gsas_worker, refinement_service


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
