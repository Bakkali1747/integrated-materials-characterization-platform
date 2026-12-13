"""单样品、单相精修与已保存的 GSAS-II 候选结果复核。"""

from pathlib import Path

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
)

from core import refinement_service
from core.xrd import SUPPORTED_SUFFIXES
from gui.controllers.analysis_controller import ROOT, Cancelled
from gui.pages.task_page import TaskPage
from gui.widgets.plot_canvas import PlotCanvas
from plotting.style import new_figure


def _artifact(directory, relative, suffix):
    """只访问当前精修目录中的数据或项目文件。"""
    root = Path(directory).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != suffix or not path.is_file():
        raise ValueError(f"缺少文件或路径无效：{relative}")
    return path


def _profile_figure(directory, candidate):
    """只绘制该候选保存的数值，不重新计算或平移差值曲线。"""
    path = _artifact(directory, candidate["profile"], ".csv")
    fields = ["two_theta_deg", "observed", "calculated", "difference", "background"]
    values = pd.read_csv(path, usecols=fields)[fields].to_numpy(dtype=float)
    if len(values) < 2 or not np.isfinite(values).all():
        raise ValueError("谱线数据不足或含有非有限值。")
    angle, observed, calculated, difference, background = values.T
    figure = new_figure()
    main, residual = figure.subplots(2, 1, sharex=True, height_ratios=(3, 1))
    main.plot(angle, observed, "o", ms=2.5, mfc="none", mew=.6, color="#334155", label="Observed")
    main.plot(angle, calculated, color="#C2410C", lw=1.3, label="Calculated")
    main.plot(angle, background, "--", color="#0072B2", lw=1, label="Background")
    main.set_ylabel("Intensity", fontsize=9)
    ticks = [t for t in candidate.get("bragg_deg", []) if angle[0] <= t <= angle[-1]]
    if ticks:
        main.plot(ticks, np.zeros(len(ticks)), "|", color="#008465", ms=7,
                  transform=main.get_xaxis_transform(), clip_on=False, label="Bragg")
    main.set_xlim(angle[0], angle[-1])
    main.legend(loc="lower center", bbox_to_anchor=(.5, 1), ncols=4, frameon=False, fontsize=8)
    residual.axhline(0, color="#94A3B8", lw=.8)
    residual.plot(angle, difference, color="#1D4ED8", lw=1)
    residual.set_ylabel("Obs−Calc", fontsize=8)
    residual.set_xlabel("2θ (°)", fontsize=9)
    for axis in (main, residual):
        axis.tick_params(labelsize=8)
    return figure


def _format(value, precision):
    return "—" if value is None else f"{value:.{precision}f}"


class RefinementPage(TaskPage):
    def __init__(self):
        super().__init__("XRD 单相精修 · GSAS-II")
        inputs = QGridLayout()
        inputs.setColumnStretch(1, 1)
        inputs.setColumnStretch(4, 1)
        self.layout.addLayout(inputs)

        def field(row, column, label, hint, filters=None, initial=""):
            edit = QLineEdit(initial)
            edit.setAccessibleName(label)
            edit.setPlaceholderText(hint)
            button = QPushButton("浏览…")
            button.clicked.connect(lambda: self._browse(edit, label, filters))
            inputs.addWidget(QLabel(label), row, column)
            inputs.addWidget(edit, row, column + 1)
            inputs.addWidget(button, row, column + 2)
            return edit

        patterns = " ".join(f"*{ext}" for ext in sorted(SUPPORTED_SUFFIXES))
        self.file = field(0, 0, "原始谱", "2θ 与强度", f"XRD ({patterns})")
        self.cif = field(0, 3, "单相结构", "晶体结构文件", "CIF (*.cif)")
        self.instrument = field(1, 0, "仪器参数", "与采集条件匹配的参数", "GSAS-II (*.instprm *.prm)")
        self.output = field(1, 3, "输出目录", "精修结果的上级目录", initial=str(ROOT / "output"))
        python, source = refinement_service.engine_defaults()
        self.python = field(2, 0, "Python", "安装了 GSAS-II 的解释器",
                            "Python (python*.exe);;所有文件 (*)", python)
        self.gsas_dir = field(2, 3, "GSAS-II", "可选，GSASII 目录或其父目录", initial=source)

        actions = QHBoxLayout()
        self.calibrated = QCheckBox("仪器参数已用标样校准")
        self.file.textChanged.connect(lambda: self.calibrated.setChecked(False))
        self.instrument.textChanged.connect(lambda: self.calibrated.setChecked(False))
        actions.addWidget(self.calibrated)
        actions.addStretch()
        self.start_button = QPushButton("开始精修")
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self.start_analysis)
        actions.addWidget(self.start_button)
        load_button = QPushButton("载入已有精修…")
        load_button.clicked.connect(self.choose_run)
        actions.addWidget(load_button)
        self.open_button = QPushButton("打开结果目录")
        self.open_button.clicked.connect(self.open_output)
        self.open_button.setEnabled(False)
        actions.addWidget(self.open_button)
        self.copy_button = QPushButton("复制 GPX 路径")
        self.copy_button.clicked.connect(self.copy_project_path)
        self.copy_button.setEnabled(False)
        actions.addWidget(self.copy_button)
        self.layout.addLayout(actions)

        self.status = QLabel("选择一份原始谱、一份单相 CIF 和仪器参数文件，或载入已有精修目录。")
        self.status.setObjectName("sourceHint")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.layout.addWidget(self.status)
        self.candidates = QTableWidget(0, 8)
        self.candidates.setHorizontalHeaderLabels(
            ["候选方案", "状态", "Rwp (%)", "GOF", "a (Å)", "b (Å)", "c (Å)", "零点 (°)"])
        self.candidates.verticalHeader().hide()
        self.candidates.verticalHeader().setDefaultSectionSize(25)
        self.candidates.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.candidates.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.candidates.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.candidates.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.candidates.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.candidates.currentCellChanged.connect(self.preview_candidate)
        self.plot = PlotCanvas()
        self.plot.layout.setContentsMargins(0, 0, 6, 0)
        self.plot.selector.hide()
        self.plot.set_placeholder("选择候选方案，查看实测谱、计算谱、背景和差值。")
        self.diagnostics = QTextBrowser()
        self.diagnostics.setPlainText("复核提示\n\n检查峰位、峰形和差值曲线，并核实仪器校准条件。"
                                      "仅凭最低 Rwp 无法确定最终方案。")
        review = QSplitter()
        review.addWidget(self.plot)
        review.addWidget(self.diagnostics)
        review.setSizes([720, 230])
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.candidates)
        split.addWidget(review)
        split.setSizes([195, 265])
        split.setStretchFactor(1, 1)
        self.layout.addWidget(split, 1)

    def _browse(self, edit, label, filters):
        if filters:
            path, _ = QFileDialog.getOpenFileName(self, f"选择{label}", edit.text(), filters)
        else:
            path = QFileDialog.getExistingDirectory(self, f"选择{label}", edit.text())
        if path:
            edit.setText(path)

    def start_analysis(self):
        if self.busy:
            return
        for edit in (self.file, self.cif, self.instrument, self.output, self.python):
            if not edit.text().strip():
                self.show_error(f"请选择{edit.accessibleName()}。")
                edit.setFocus()
                return
        config = refinement_service.RefinementConfig(
            path=Path(self.file.text().strip()), cif=Path(self.cif.text().strip()),
            instrument=Path(self.instrument.text().strip()), output=Path(self.output.text().strip()),
            python=self.python.text().strip(), gsas_dir=self.gsas_dir.text().strip(),
            calibrated=self.calibrated.isChecked(),
        )
        self.launch(lambda progress, cancelled: refinement_service.execute(
            config, progress=progress, cancelled=cancelled, cancel_exception=Cancelled), self._display)

    def choose_run(self):
        directory = QFileDialog.getExistingDirectory(self, "选择精修结果目录", self.output.text())
        if directory:
            self.open_completed_run(directory)

    def open_completed_run(self, directory):
        if self.busy:
            return False
        try:
            result = refinement_service.load_completed_run(Path(directory))
        except Exception as error:
            self.show_error(f"无法载入精修结果：{error}")
            return False
        self._display(result)
        return True

    def _display(self, result):
        self.error.clear()
        self.completed = result
        self.open_button.setEnabled(True)
        record, candidates = result["record"], result["candidates"]
        first = next((i for i, c in enumerate(candidates) if c["status"] == "success"), None)
        state = "计算完成，候选方案待复核" if first is not None else "没有成功的候选方案"
        calibration = "已声明仪器校准" if record["calibrated"] else "未确认仪器校准"
        self.status.setText(f"当前结果  ·  {record['sample']}  ·  {calibration}  ·  {state}")
        self.status.setToolTip(str(result["directory"]))
        self.candidates.setRowCount(0)
        self.candidates.setRowCount(len(candidates))
        for row, candidate in enumerate(candidates):
            state = "待复核" if candidate["status"] == "success" else "失败"
            cell = candidate.get("cell") or [None] * 3
            values = [candidate["name"], state, _format(candidate.get("rwp"), 3),
                      _format(candidate.get("gof"), 3), *(_format(v, 6) for v in cell[:3]),
                      _format(candidate.get("zero"), 5)]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.candidates.setItem(row, column, item)
        # 仅按执行顺序预览，不按 Rwp 排序或指定最佳方案。
        if candidates:
            self.candidates.setCurrentCell(first if first is not None else 0, 0)
        else:
            self.preview_candidate(-1)
        self.message.emit(self.status.text())

    def preview_candidate(self, row, *_):
        record = self.completed["record"]
        candidate = self.completed["candidates"][row] if row >= 0 else {}
        self.copy_button.setEnabled(bool(candidate.get("gpx")))
        notes = [candidate.get("name", ""), candidate.get("error")]
        warnings = [*record.get("warnings", []), *candidate.get("warnings", [])]
        if warnings:
            notes.append("复核提示\n" + "\n".join(f"• {warning}" for warning in warnings))
        if "converged" in candidate:
            convergence = "已收敛" if candidate["converged"] else "未报告收敛"
            shift = _format(candidate.get("max_shift_sigma"), 5)
            notes.append(f"GSAS-II {convergence}\n最大位移 / σ：{shift}")
        if candidate.get("max_correlation"):
            corr = candidate["max_correlation"]
            notes.append(f"最大绝对相关系数：{corr['percent']:.2f}%\n" + " 与 ".join(corr["parameters"]))
        if candidate.get("cell"):
            alpha, beta, gamma, volume = candidate["cell"][3:]
            notes.append(f"α = {alpha:.4f}°\nβ = {beta:.4f}°\nγ = {gamma:.4f}°\nV = {volume:.4f} Å³")
        if candidate.get("gpx"):
            notes.append(f"GPX 项目\n{candidate['gpx']}")
        if candidate.get("profile"):
            try:
                figure = _profile_figure(self.completed["directory"], candidate)
                self.plot.set_figures({"profile": figure})
            except (OSError, ValueError, KeyError, TypeError) as error:
                notes.append(f"无法载入谱线：{error}")
                self.plot.set_placeholder("无法载入该候选的谱线，请查看诊断。")
                self.plot.set_figures({})
        else:
            self.plot.set_placeholder("该候选没有可用谱线。")
            self.plot.set_figures({})
        self.diagnostics.setPlainText("\n\n".join(note for note in notes if note))

    def copy_project_path(self):
        row = self.candidates.currentRow()
        if row < 0:
            return
        candidate = self.completed["candidates"][row]
        try:
            path = _artifact(self.completed["directory"], candidate["gpx"], ".gpx")
        except (OSError, ValueError) as error:
            self.show_error(str(error))
            return
        QApplication.clipboard().setText(str(path))
        self.message.emit("已复制项目路径，可在 GSAS-II 中打开。")
