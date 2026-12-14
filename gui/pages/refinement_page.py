"""单样品单相精修、标样仪器峰形标定与 GSAS-II 候选结果复核。"""

from pathlib import Path

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt, Signal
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
from gui.pages.calibration_review import ApplicabilityDialog, PeakReviewDialog, profile_figure
from gui.pages.task_page import TaskPage
from gui.widgets.plot_canvas import PlotCanvas


def _artifact(directory, relative, suffix):
    """只访问当前精修目录中的数据或项目文件。"""
    root = Path(directory).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != suffix or not path.is_file():
        raise ValueError(f"缺少文件或路径无效：{relative}")
    return path


def _profile_values(directory, candidate):
    """一次读取当前方案的数值，供全谱和逐峰复核共用。"""
    path = _artifact(directory, candidate["profile"], ".csv")
    fields = ["two_theta_deg", "observed", "calculated", "difference", "background"]
    values = pd.read_csv(path, usecols=fields, float_precision="round_trip")[fields].to_numpy(dtype=float)
    if len(values) < 2 or not np.isfinite(values).all():
        raise ValueError("谱线数据不足或含有非有限值。")
    return values


def _format(value, precision):
    return "—" if value is None else f"{value:.{precision}f}"


def _calibration_state(candidate):
    if candidate["status"] != "success":
        return "失败"
    if candidate.get("instrument_file"):
        return "候选待复核" if candidate.get("export_kind") == "candidate" else "仅试算"
    if candidate.get("calibration_role") == "geometry":
        return "几何对照"
    if candidate.get("calibration_role") == "sensitivity":
        return "敏感性"
    return "无参数文件"


def _calibration_summary(candidate):
    lines = [f"{candidate['name']} · {_calibration_state(candidate)}"]
    fraction, position = candidate.get("max_residual_fraction"), candidate.get("max_residual_deg")
    if fraction is not None:
        at = f"\n残差位置 2θ = {position:.4f}°" if position is not None else ""
        lines.append(f"最大绝对残差 / 实测最大强度 {fraction:.2%}{at}")
    limits = candidate.get("fwhm_range_deg")
    if limits and len(limits) == 2:
        lines.append(f"估计 FWHM {limits[0]:.5f}° – {limits[1]:.5f}°")
    return "\n".join(lines)


def _calibration_details(candidate, candidates):
    """显示初始峰形和同为固定晶胞的对照，避免把不同自由度的变化混在一起。"""
    notes = []
    if candidate.get("instrument_file"):
        notes.append(f"仪器参数 · {candidate['instrument_file']}")
    if candidate.get("fwhm_file"):
        notes.append(f"估计峰宽曲线 · {candidate['fwhm_file']}")
    successful = {c.get("id"): c for c in candidates if c["status"] == "success"}
    initial = successful.get("01_scale_background", {})
    baselines = {"fixed_cell": "03_zero_only", "lorentz": "08_fixed_w", "angular": "08_fixed_w"}
    baseline = successful.get(baselines.get(candidate.get("calibration_role"), ""))
    if baseline:
        delta = candidate["rwp"] - baseline["rwp"]
        notes.append(f"对照方案 · {baseline['name']}\nRwp {baseline['rwp']:.3f}% → {candidate['rwp']:.3f}%"
                     f"\n变化 {delta:+.3f} 个百分点")
    before = {**initial.get("widths", {}), "零点 (°)": initial.get("zero")}
    after = {**candidate.get("widths", {}), "零点 (°)": candidate["zero"]}
    esds = {**candidate.get("width_esd", {}), "零点 (°)": candidate.get("zero_esd")}
    lines = ["初始值 → 当前值（± 标准不确定度）" if initial else "当前值（± 标准不确定度）"]
    for key, value in after.items():
        original = f"{before[key]:.6g} → " if before.get(key) is not None else ""
        uncertainty = f" ± {esds[key]:.3g}" if esds.get(key) is not None else ""
        lines.append(f"{key}  {original}{value:.6g}{uncertainty}")
    notes.append("\n".join(lines))
    return notes


class RefinementPage(TaskPage):
    instrument_selected = Signal(str, bool)

    def __init__(self, *, calibration=False):
        super().__init__("XRD 仪器峰形标定 · GSAS-II" if calibration else "XRD 单相精修 · GSAS-II")
        self.calibration = calibration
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
        self.xrd_filter = f"XRD ({patterns})"
        self.file = field(0, 0, "标样原始谱" if calibration else "原始谱", "2θ 与强度", self.xrd_filter)
        self.cif = field(0, 3, "标样结构" if calibration else "单相结构", "晶体结构文件", "CIF (*.cif)")
        self.instrument = field(1, 0, "仪器参数", "与采集条件匹配的参数", "GSAS-II (*.instprm *.prm)")
        self.output = field(1, 3, "输出目录", "结果的上级目录", initial=str(ROOT / "output"))
        python, source = refinement_service.engine_defaults()
        self.python = field(2, 0, "Python", "安装了 GSAS-II 的解释器",
                            "Python (python*.exe);;所有文件 (*)", python)
        self.gsas_dir = field(2, 3, "GSAS-II", "可选，GSASII 目录或其父目录", initial=source)

        actions = QHBoxLayout()
        self.calibrated = QCheckBox("输入峰形已标定" if calibration else "仪器参数已用标样校准")
        if calibration:
            self.standard_confirmed = QCheckBox("已核实结构和测量条件，标样展宽可忽略")
            self.standard_confirmed.setToolTip("未确认时仅作试算。更换谱、结构或仪器文件后请重新核实。")
            self.calibrated.setToolTip("仅在输入峰形已标定、标样已确认且角度范围和峰数充分时试算 U/V/W。")
            actions.addWidget(self.standard_confirmed)
        for edit in (self.file, self.cif, self.instrument):
            edit.textChanged.connect(self._reset_confirmation)
        actions.addWidget(self.calibrated)
        actions.addStretch()
        if not calibration:
            self.calibration_button = QPushButton("仪器峰形标定")
            actions.addWidget(self.calibration_button)
        self.start_button = QPushButton("开始标定" if calibration else "开始精修")
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self.start_analysis)
        actions.addWidget(self.start_button)
        load_button = QPushButton("载入已有标定…" if calibration else "载入已有精修…")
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

        self.status = QLabel("选择标样原始谱、标样 CIF 和初始仪器参数。标样条件未经确认时仅作试算。"
                             if calibration else "选择一份原始谱、一份单相 CIF 和仪器参数文件，或载入已有精修目录。")
        self.status.setObjectName("sourceHint")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        result_actions = QHBoxLayout()
        result_actions.addWidget(self.status, 1)
        if calibration:
            self.peak_review_dialog = None
            self.applicability_dialog = None
            self.applicability_result = None
            self.peak_review_button = QPushButton("逐峰复核")
            self.peak_review_button.setToolTip("逐峰查看实测与计算峰位、峰宽、局部拟合和残差。")
            self.peak_review_button.clicked.connect(self.open_peak_review)
            self.applicability_button = QPushButton("样品适用性")
            self.applicability_button.setToolTip("多选样品原始谱，对照标样扫描范围和采集条件。仅限生成仪器文件的方案。")
            self.applicability_button.clicked.connect(self.choose_samples)
            self.copy_instrument_button = QPushButton("复制参数路径")
            self.use_instrument_button = QPushButton("带入单相精修")
            self.use_instrument_button.setToolTip("仅带入所选 .instprm 文件，保留样品谱与结构。请重新核实校准条件。")
            self.copy_instrument_button.clicked.connect(lambda: self._select_instrument(copy=True))
            self.use_instrument_button.clicked.connect(lambda: self._select_instrument(copy=False))
            for button in (self.peak_review_button, self.applicability_button,
                           self.copy_instrument_button, self.use_instrument_button):
                button.setEnabled(False)
                result_actions.addWidget(button)
        self.layout.addLayout(result_actions)
        self.candidates = QTableWidget(0, 8)
        self.candidates.setHorizontalHeaderLabels(
            ["候选方案", "状态", "Rwp (%)", "GOF", "有效峰", "W", "X", "零点 (°)"] if calibration else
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
        self.diagnostics.setPlainText(
            "复核提示\n\n对照固定晶胞下的峰形和差值。输入峰形已标定、标样已确认且角度范围和峰数充分时，"
            "另试算 U/V/W。请勿把试算参数作为校准结果。" if calibration else
            "复核提示\n\n检查峰位、峰形和差值曲线，并核实仪器校准条件。仅凭最低 Rwp 无法确定最终方案。")
        review = QSplitter()
        review.addWidget(self.plot)
        review.addWidget(self.diagnostics)
        review.setSizes([640, 310] if calibration else [720, 230])
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.candidates)
        split.addWidget(review)
        split.setSizes([195, 265])
        split.setStretchFactor(1, 1)
        self.layout.addWidget(split, 1)

    def _reset_confirmation(self):
        self.calibrated.setChecked(False)
        if self.calibration:
            self.standard_confirmed.setChecked(False)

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
            calibration=self.calibration,
            standard_confirmed=self.calibration and self.standard_confirmed.isChecked(),
        )
        self.launch(lambda progress, cancelled: refinement_service.execute(
            config, progress=progress, cancelled=cancelled, cancel_exception=Cancelled), self._display)

    def choose_run(self):
        title = "选择标定结果目录" if self.calibration else "选择精修结果目录"
        directory = QFileDialog.getExistingDirectory(self, title, self.output.text())
        if directory:
            self.open_completed_run(directory)

    def open_completed_run(self, directory):
        if self.busy:
            return False
        try:
            result = refinement_service.load_completed_run(Path(directory))
            if result["record"].get("calibration", False) != self.calibration:
                target = "单相精修" if self.calibration else "仪器峰形标定"
                raise ValueError(f"请在「{target}」页面载入这个目录。")
        except Exception as error:
            self.show_error(f"无法载入结果：{error}")
            return False
        self._display(result)
        return True

    def _display(self, result):
        self.error.clear()
        self.completed = result
        self.open_button.setEnabled(True)
        record, candidates = result["record"], result["candidates"]
        first = next((i for i, c in enumerate(candidates) if c["status"] == "success"), None)
        if self.calibration:
            self._clear_applicability()
            # 优先展示固定晶胞下的 W + 零点；对照仍按原顺序保留。
            first = next((i for i, c in enumerate(candidates)
                          if c["status"] == "success" and c.get("calibration_role") == "fixed_cell"), first)
            calibration = "已确认标样条件" if record.get("standard_confirmed") else "标样条件未确认"
            files = [c.get("export_kind") for c in candidates if c.get("instrument_file")]
            state = "候选参数待复核" if "candidate" in files else "仅试算" if files else "未生成参数文件"
        else:
            state = "计算完成，候选方案待复核" if first is not None else "没有成功的候选方案"
            calibration = "已声明仪器校准" if record["calibrated"] else "未确认仪器校准"
        self.status.setText(f"当前结果  ·  {record['sample']}  ·  {calibration}  ·  {state}")
        self.status.setToolTip(str(result["directory"]))
        self.candidates.setRowCount(0)
        self.candidates.setRowCount(len(candidates))
        for row, candidate in enumerate(candidates):
            if self.calibration:
                state = _calibration_state(candidate)
                widths = candidate.get("widths", {})
                params = [str(candidate.get("peak_count", "—")), _format(widths.get("W"), 5), _format(widths.get("X"), 5)]
            else:
                state = "待复核" if candidate["status"] == "success" else "失败"
                cell = candidate.get("cell") or [None] * 3
                params = [_format(v, 6) for v in cell[:3]]
            values = [candidate["name"], state, _format(candidate.get("rwp"), 3),
                      _format(candidate.get("gof"), 3), *params, _format(candidate.get("zero"), 5)]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.candidates.setItem(row, column, item)
        if candidates:
            self.candidates.setCurrentCell(first if first is not None else 0, 0)
            self.candidates.scrollToItem(self.candidates.currentItem(), QAbstractItemView.ScrollHint.PositionAtCenter)
        else:
            self.preview_candidate(-1)
        self.message.emit(self.status.text())

    def preview_candidate(self, row, *_):
        record = self.completed["record"]
        candidate = self.completed["candidates"][row] if row >= 0 else {}
        self.copy_button.setEnabled(bool(candidate.get("gpx")))
        notes = [candidate.get("name", ""), candidate.get("error")]
        if self.calibration:
            if self.peak_review_dialog is not None:
                self.peak_review_dialog.close()
                self.peak_review_dialog.deleteLater()
                self.peak_review_dialog = None
            available = bool(candidate.get("instrument_file")) and candidate["status"] == "success"
            self.copy_instrument_button.setEnabled(available)
            self.use_instrument_button.setEnabled(available)
            self.applicability_button.setEnabled(available)
            if candidate.get("status") == "success":
                notes[0] = _calibration_summary(candidate)
                notes.extend(_calibration_details(candidate, self.completed["candidates"]))
        warnings = [*candidate.get("quality_issues", []), *record.get("warnings", []), *candidate.get("warnings", [])]
        if warnings:
            notes.insert(2, "复核提示\n" + "\n".join(f"• {warning}" for warning in dict.fromkeys(warnings)))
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
        self._profile = None
        if candidate.get("profile"):
            try:
                self._profile = _profile_values(self.completed["directory"], candidate)
                figure = profile_figure(self._profile, candidate)
                self.plot.set_figures({"profile": figure})
            except (OSError, ValueError, KeyError, TypeError) as error:
                notes.append(f"无法载入谱线：{error}")
                self.plot.set_placeholder("无法载入该候选的谱线，请查看诊断。")
                self.plot.set_figures({})
        else:
            self.plot.set_placeholder("该候选没有可用谱线。")
            self.plot.set_figures({})
        if self.calibration:
            self.peak_review_button.setEnabled(bool(candidate.get("peak_review")) and self._profile is not None)
        self.diagnostics.setPlainText("\n\n".join(note for note in notes if note))

    def _review_summary(self, candidate):
        record = self.completed["record"]
        state = _calibration_state(candidate)
        if not record.get("standard_confirmed"):
            state = "标样条件尚未确认，仅试算"
        bounds = record.get("range_deg")
        coverage = f"  ·  标样扫描 {bounds[0]:.3f}° – {bounds[1]:.3f}°" if bounds else ""
        return f"标样 {record['sample']}  ·  {candidate['name']}  ·  {state}{coverage}"

    def open_peak_review(self, *, show=True):
        if not self.calibration or self.busy or not self.peak_review_button.isEnabled():
            return None
        if self.peak_review_dialog is None:
            candidate = self.completed["candidates"][self.candidates.currentRow()]
            self.peak_review_dialog = PeakReviewDialog(
                self, self._review_summary(candidate), self.completed["directory"], candidate, self._profile)
        if show:
            self.peak_review_dialog.show()
            self.peak_review_dialog.raise_()
        return self.peak_review_dialog

    def choose_samples(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择待核对的样品原始谱", self.file.text(), self.xrd_filter)
        if paths:
            self.compare_samples(paths)

    def _clear_applicability(self):
        self.applicability_result = None
        if self.applicability_dialog is not None:
            self.applicability_dialog.close()
            self.applicability_dialog.deleteLater()
            self.applicability_dialog = None

    def compare_samples(self, paths, *, show=True):
        if not self.calibration or self.busy or not self.applicability_button.isEnabled() or not paths:
            return
        if not self.output.text().strip():
            self.show_error("请选择样品适用性结果的输出目录。")
            return
        self._clear_applicability()
        completed = self.completed
        candidate = completed["candidates"][self.candidates.currentRow()]
        output = Path(self.output.text().strip())
        samples = [Path(path) for path in paths]
        self._comparison_view = self._review_summary(candidate), show

        def operation(progress, cancelled):
            from core.calibration_review import compare_patterns

            return compare_patterns(completed, candidate, samples, output, progress=progress, cancelled=cancelled,
                                    cancel_exception=Cancelled)

        self.launch(operation, self._comparison_completed)

    def _comparison_completed(self, result):
        self.applicability_result = result
        summary, show = self._comparison_view
        self.applicability_dialog = ApplicabilityDialog(self, summary, result)
        if show:
            self.applicability_dialog.show()
        failed = sum(bool(row.get("error")) for row in result["rows"])
        self.message.emit(f"已核对 {len(result['rows']) - failed} 份样品，{failed} 份读取失败，结果保存在 {result['directory']}")

    def _select_instrument(self, *, copy):
        row = self.candidates.currentRow()
        if row < 0 or not self.completed:
            return
        candidate = self.completed["candidates"][row]
        if not candidate.get("instrument_file"):
            return
        try:
            path = refinement_service.instrument_path(self.completed, candidate)
        except (OSError, ValueError, KeyError) as error:
            self.show_error(f"无法使用仪器参数：{error}")
            return
        self.error.clear()
        if copy:
            QApplication.clipboard().setText(str(path))
            self.message.emit(f"已复制参数路径 · {_calibration_state(candidate)}")
        else:
            self.instrument_selected.emit(str(path), candidate.get("export_kind") != "candidate")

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
