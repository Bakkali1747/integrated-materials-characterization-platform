"""GSAS-II 页面测试使用预存的合成谱，不依赖外部引擎。"""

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
