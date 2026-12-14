"""GSAS-II 页面测试使用预存的合成谱，不依赖外部引擎。"""

import hashlib
import threading

import numpy as np
import pytest

from core import refinement_service
from gui.controllers.analysis_controller import Cancelled
from gui.main_window import MainWindow
from gui.pages.refinement_page import RefinementPage


@pytest.fixture
def run(tmp_path):
    (tmp_path / "one.csv").write_text(
        "two_theta_deg,observed,calculated,difference,background\n"
        "28,15,14,1,3\n28.5,212,214,-2,3\n29,26,25,1,4\n",
        encoding="utf-8",
    )
    candidate = dict(name="scale", status="success", rwp=8.5, gof=1.4, zero=.01,
                     cell=[5.431, 5.431, 5.431, 90, 90, 90, 160.2], profile="one.csv",
                     bragg_deg=[28.5], gpx="one.gpx", warnings=["请核实峰宽"])
    return {
        "directory": tmp_path,
        "record": {"sample": "合成样品", "status": "success", "calibrated": False,
                   "warnings": ["未校准"]},
        "candidates": [candidate, dict(candidate, name="cell", rwp=6.25),
                       {"name": "zero", "status": "failed", "error": "未收敛"}],
    }


def test_refinement_task_and_navigation(qtbot, monkeypatch, run):
    calls = []

    def execute(config, *, progress, cancelled, cancel_exception):
        calls.append(config)
        assert not cancelled() and cancel_exception is Cancelled
        progress(90, "整理结果")
        return run

    monkeypatch.setattr(refinement_service, "engine_defaults", lambda: ("gsas/python.exe", "source"))
    monkeypatch.setattr(refinement_service, "execute", execute)
    window = MainWindow()
    qtbot.addWidget(window)
    for mode in ("full", "simple"):
        window.set_ui_mode(mode)
        assert window.navigation.is_page_visible("xrd.refine")
    window.show_page("xrd.refine")
    page = window.refinement
    assert page in window.task_pages and window.stack.currentWidget() is page
    assert not page.calibrated.isChecked()
    assert page.python.text() == "gsas/python.exe" and page.gsas_dir.text() == "source"
    page.start_button.click()
    assert not calls and "请选择原始谱" in page.error.text()
    window.show_page("xrd.single")
    assert not window.xrd.refine_button.isEnabled()
    page.calibrated.setChecked(True)
    window.xrd.file.setText("Si.txt")
    window.xrd.refine_button.click()
    assert window.stack.currentWidget() is page and page.file.text() == "Si.txt"
    assert not page.calibrated.isChecked() and not calls
    page.cif.setText("Si.cif")
    page.calibrated.setChecked(True)
    page.instrument.setText("instrument.instprm")
    assert not page.calibrated.isChecked()
    page.output.setText(str(run["directory"]))
    page.start_button.click()
    assert page.busy and not window.xrd.isEnabled()
    qtbot.waitUntil(lambda: not page.busy)
    assert window.xrd.isEnabled() and not page.error.text()
    assert len(calls) == 1 and calls[0].path.name == "Si.txt"
    assert calls[0].cif.name == "Si.cif" and calls[0].instrument.name == "instrument.instprm"
    assert not calls[0].calibrated and calls[0].output == run["directory"]
    assert page.completed == run and page.open_button.isEnabled()


def test_reopen_previews_saved_profile_without_ranking(qtbot, monkeypatch, run):
    monkeypatch.setattr(refinement_service, "load_completed_run", lambda directory: run)
    page = RefinementPage()
    qtbot.addWidget(page)
    assert page.open_completed_run(run["directory"])
    assert page.candidates.currentRow() == 0
    assert page.candidates.item(0, 2).text() == "8.500"
    assert page.candidates.item(0, 4).text() == "5.431000"
    assert "待复核" in page.status.text() and "未确认仪器校准" in page.status.text()
    assert "请核实峰宽" in page.diagnostics.toPlainText() and "未校准" in page.diagnostics.toPlainText()
    assert "γ = 90.0000°" in page.diagnostics.toPlainText() and "V = 160.2000 Å³" in page.diagnostics.toPlainText()
    main, residual = page.plot.current_figure().axes
    np.testing.assert_allclose(main.lines[0].get_ydata(), [15, 212, 26])
    np.testing.assert_allclose(main.lines[-1].get_xdata(), [28.5])
    np.testing.assert_allclose(residual.lines[-1].get_ydata(), [1, -2, 1])
    page.candidates.setCurrentCell(2, 0)
    assert "未收敛" in page.diagnostics.toPlainText()
    assert page.plot.current_figure() is None and not page.copy_button.isEnabled()
    (run["directory"] / "one.csv").unlink()
    page.candidates.setCurrentCell(0, 0)
    assert "无法载入谱线" in page.diagnostics.toPlainText()
    assert page.plot.current_figure() is None


@pytest.fixture
def calibration_run(run):
    trial = run["directory"] / "trial.instprm"
    trial.write_bytes(b"test instrument")
    initial = dict(run["candidates"][0], id="01_scale_background", calibration_role="geometry",
                   widths={"U": 1, "V": -1, "W": 3, "X": 0}, peak_count=7)
    fixed = dict(initial, id="08_fixed_w", name="固定晶胞 W + 零点", calibration_role="fixed_cell",
                 rwp=5.25, zero=.02, zero_esd=.001, widths={**initial["widths"], "W": 4.5},
                 max_residual_fraction=.18763, max_residual_deg=28.48, fwhm_range_deg=[.10132, .10174],
                 width_esd={"W": .1}, quality_issues=["待核实标样"], instrument_file=trial.name,
                 fwhm_file="width.csv", export_kind="trial")
    candidates = [initial, dict(initial, id="03_zero_only", name="释放零点", rwp=8),
                  fixed, run["candidates"][2]]
    run["record"].update(kind=refinement_service.CALIBRATION, calibration=True, standard_confirmed=False,
                         candidates=candidates, artifacts_sha256={trial.name: hashlib.sha256(trial.read_bytes()).hexdigest()})
    run["candidates"] = candidates
    return run


def test_calibration_trial_and_checked_transfer(qtbot, monkeypatch, calibration_run):
    calls = []

    def execute(config, **kwargs):
        calls.append(config)
        return calibration_run

    monkeypatch.setattr(refinement_service, "execute", execute)
    window = MainWindow()
    qtbot.addWidget(window)
    for mode in ("full", "simple"):
        window.set_ui_mode(mode)
        assert window.navigation.is_page_visible("xrd.calibrate")
    sample = window.refinement
    sample.file.setText("sample.txt")
    sample.cif.setText("sample.cif")
    sample.python.setText("gsas/python.exe")
    sample.calibrated.setChecked(True)
    sample.calibration_button.click()
    page = window.calibration
    assert page in window.task_pages and window.stack.currentWidget() is page
    assert page.python.text() == sample.python.text() and not page.file.text() and not page.cif.text()
    page.gsas_dir.setText("GSASII")
    assert sample.gsas_dir.text() == "GSASII"
    for edit, value in ((page.file, "std.txt"), (page.cif, "std.cif"), (page.instrument, "first.instprm")):
        page.standard_confirmed.setChecked(True)
        page.calibrated.setChecked(True)
        edit.setText(value)
        assert not page.standard_confirmed.isChecked() and not page.calibrated.isChecked()
    page.start_button.click()
    qtbot.waitUntil(lambda: not page.busy)
    assert calls[0].calibration and not calls[0].calibrated and not calls[0].standard_confirmed
    assert page.candidates.currentRow() == 2 and page.candidates.item(2, 1).text() == "仅试算"
    details = page.diagnostics.toPlainText()
    assert "3 → 4.5 ± 0.1" in details and "-2.750 个百分点" in details
    assert "18.76%" in details and "28.4800°" in details and "0.10132° – 0.10174°" in details
    assert "待核实标样" in details and "width.csv" in details
    page.candidates.setCurrentCell(0, 0)
    assert not page.use_instrument_button.isEnabled() and not page.copy_instrument_button.isEnabled()
    page.candidates.setCurrentCell(2, 0)
    assert page.use_instrument_button.isEnabled() and page.copy_instrument_button.isEnabled()
    page.use_instrument_button.click()
    path = calibration_run["directory"] / "trial.instprm"
    assert window.stack.currentWidget() is sample and sample.instrument.text() == str(path)
    assert sample.file.text() == "sample.txt" and sample.cif.text() == "sample.cif"
    assert not sample.calibrated.isChecked() and "试算" in window.statusBar().currentMessage()
    sample.calibration_button.click()
    path.write_bytes(b"changed")
    page.use_instrument_button.click()
    assert "校验" in page.error.text() and window.stack.currentWidget() is page


def test_calibration_load_keeps_modes_and_approvals_separate(qtbot, monkeypatch, calibration_run):
    calibration_run["record"]["standard_confirmed"] = True
    calibration_run["candidates"][2].update(export_kind="candidate", quality_issues=[])
    monkeypatch.setattr(refinement_service, "load_completed_run", lambda directory: calibration_run)
    page = RefinementPage(calibration=True)
    qtbot.addWidget(page)
    assert page.open_completed_run(calibration_run["directory"])
    assert not page.standard_confirmed.isChecked()
    assert page.candidates.item(2, 1).text() == "候选待复核"
    sample = RefinementPage()
    qtbot.addWidget(sample)
    assert not sample.open_completed_run(calibration_run["directory"])
    assert "仪器峰形标定" in sample.error.text() and sample.completed is None


def test_peak_review_uses_selected_interval_and_clears_on_candidate_change(qtbot, calibration_run):
    candidate = calibration_run["candidates"][2]
    with (calibration_run["directory"] / candidate["profile"]).open("a", encoding="utf-8") as stream:
        stream.write("46,9,10,-1,3\n46.5,80,83,-3,3\n47,11,9,2,4\n")
    first = dict(bragg_deg=28.5, left_deg=28, right_deg=29, observed_deg=28.5, calculated_deg=28.49,
                 shift_deg=.01, observed_fwhm_deg=.53, calculated_fwhm_deg=.51, instrument_fwhm_deg=.50,
                 rwp=1.35, max_residual=-2, max_residual_deg=28.5, residual_pct=.96, warnings=[])
    candidate["peak_review"] = [first, dict(first, bragg_deg=46.5, left_deg=46, right_deg=47,
                                            instrument_fwhm_deg=None, warnings=["单线峰宽缺失"])]
    page = RefinementPage(calibration=True)
    qtbot.addWidget(page)
    assert not page.peak_review_button.isEnabled()
    page._display(calibration_run)
    page.peak_review_button.click()
    dialog = page.peak_review_dialog
    assert dialog.isVisible() and not dialog.isModal()
    assert "仅试算" in dialog.summary.text() and "未保存" in dialog.location.text()
    assert dialog.table.rowCount() == 2 and dialog.table.item(0, 4).text() == "0.53000"
    assert "-2.00" in dialog.details.toPlainText()
    main, residual = dialog.plot.current_figure().axes
    np.testing.assert_allclose(main.lines[0].get_ydata(), [15, 212, 26])
    np.testing.assert_allclose(main.lines[1].get_ydata(), [14, 214, 25])
    np.testing.assert_allclose(main.lines[2].get_ydata(), [3, 3, 4])
    np.testing.assert_allclose(residual.lines[-1].get_ydata(), [1, -2, 1])
    dialog.table.setCurrentCell(1, 0)
    main, residual = dialog.plot.current_figure().axes
    np.testing.assert_allclose(main.lines[0].get_xdata(), [46, 46.5, 47])
    np.testing.assert_allclose(residual.lines[-1].get_ydata(), [-1, -3, 2])
    assert "单线峰宽缺失" in dialog.details.toPlainText() and dialog.table.item(1, 6).text() == "—"
    page.candidates.setCurrentCell(3, 0)
    assert page.peak_review_dialog is None and not page.peak_review_button.isEnabled()
    assert page.open_peak_review(show=False) is None


def test_compare_selected_samples_in_background(qtbot, monkeypatch, calibration_run):
    parent_thread = threading.get_ident()
    calls = []
    root = calibration_run["directory"]
    paths = [root / "A.txt", root / "B.txt"]
    row = dict(sample="A", path=str(paths[0]), status="仅试算 · 部分覆盖",
               scan_range=[5, 85], overlap=[10, 70], coverage_pct=75, point_count=801,
               inside_points=601, below_points=50, above_points=150, support_range=[20, 62],
               inside_peaks=[21.5], outside_peaks=[7.5, 78.2], differences=["狭缝不同"],
               optics_mismatch=True, matches=["靶材 Cu"], missing=["标样电压未知"], warnings=["勿外推"], error="")
    invalid = dict(sample="B", path=str(paths[1]), status="读取失败", error="缺少有效点")

    def compare(completed, candidate, samples, output, *, progress, cancelled, cancel_exception):
        assert threading.get_ident() != parent_thread
        assert not cancelled() and cancel_exception is Cancelled
        calls.append((completed, candidate, samples, output))
        progress(90, "整理适用性结果")
        return {"directory": root / "review", "rows": [row, invalid]}

    monkeypatch.setattr("core.calibration_review.compare_patterns", compare)
    monkeypatch.setattr("gui.pages.refinement_page.QFileDialog.getOpenFileNames",
                        lambda *args: ([str(path) for path in paths], ""))
    page = RefinementPage(calibration=True)
    qtbot.addWidget(page)
    page.output.setText(str(root))
    page._display(calibration_run)
    page.candidates.setCurrentCell(0, 0)
    assert not page.applicability_button.isEnabled()
    page.candidates.setCurrentCell(2, 0)
    page.applicability_button.click()
    assert page.busy
    qtbot.waitUntil(lambda: not page.busy)
    assert not page.error.text()
    assert calls == [(calibration_run, calibration_run["candidates"][2], paths, root)]
    assert page.completed is calibration_run and page.applicability_result["rows"] == [row, invalid]
    dialog = page.applicability_dialog
    assert dialog.isVisible() and not dialog.isModal()
    assert dialog.table.rowCount() == 2 and dialog.table.item(0, 3).text() == "75.00%"
    assert dialog.table.item(0, 5).text() == "2" and dialog.table.item(0, 7).text() == row["status"]
    assert all(text in dialog.details.toPlainText() for text in
               ["801", "601", "20.000", "62.000", "21.5000°", "78.2000°", "狭缝不同", "靶材 Cu", "标样电压未知", "勿外推"])
    dialog.table.setCurrentCell(1, 0)
    assert "缺少有效点" in dialog.details.toPlainText() and "狭缝不同" not in dialog.details.toPlainText()
    page.compare_samples(paths, show=False)
    qtbot.waitUntil(lambda: not page.busy)
    assert page.applicability_dialog is not dialog and not page.applicability_dialog.isVisible()
