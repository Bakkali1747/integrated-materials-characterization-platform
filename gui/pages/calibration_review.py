"""GSAS-II 标定复核视图。保留所选候选和数据的快照，不在界面内重做标定。"""

import numpy as np
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
)

from gui.widgets.plot_canvas import PlotCanvas
from plotting.style import new_figure


def profile_figure(values, candidate):
    """全谱和逐峰图共用已保存的原始强度、背景及带符号的残差。"""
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


def _number(value, precision=4, unit=""):
    return "—" if value is None else f"{value:.{precision}f}{unit}"


def _interval(bounds, precision=3):
    return f"{bounds[0]:.{precision}f}–{bounds[1]:.{precision}f}" if bounds else "—"


def _label(text, style):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setObjectName(style)
    return label


class _ReviewDialog(QDialog):
    """无阻塞的只读复核窗口。表格始终按后台的记录顺序显示。"""

    def __init__(self, parent, title, summary, description, rows, columns, directory, filename):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1080, 646)
        self.rows = rows
        self.directory = directory
        layout = QVBoxLayout(self)
        self.summary = _label(summary, "sourceHint")
        layout.addWidget(self.summary)
        layout.addWidget(_label(description, "pageSubtitle"))
        self.table = QTableWidget(len(rows), len(columns))
        self.table.setHorizontalHeaderLabels(columns)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(29)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(90)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.details = QTextBrowser()
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.addWidget(self.table)
        self.split.setChildrenCollapsible(False)
        layout.addWidget(self.split, 1)
        footer = QHBoxLayout()
        self.location = _label(filename, "pageSubtitle")
        self.location.setToolTip(str(directory))
        footer.addWidget(self.location, 1)
        folder = QPushButton("打开结果目录")
        folder.clicked.connect(self._open_folder)
        footer.addWidget(folder)
        close = QPushButton("关闭")
        close.clicked.connect(self.close)
        footer.addWidget(close)
        layout.addLayout(footer)

    def _open_folder(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory))):
            self.location.setText(f"无法打开目录 {self.directory}")

    def _populate(self, format_row, selected):
        for row, record in enumerate(self.rows):
            for column, text in enumerate(format_row(record)):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setToolTip(text)
                self.table.setItem(row, column, item)
        def preview(index, previous):
            if index.isValid():
                selected(self.rows[index.row()])

        self.table.selectionModel().currentRowChanged.connect(preview)
        if self.rows:
            self.table.setCurrentCell(0, 0)


class PeakReviewDialog(_ReviewDialog):
    def __init__(self, parent, summary, directory, candidate, profile):
        columns = ["反射峰位\n(°)", "实测峰位\n(°)", "计算峰位\n(°)", "峰位差\n(°)", "实测峰宽\n(°)",
                   "计算峰宽\n(°)", "仪器峰宽\n(°)", "局部 Rwp\n(%)", "相对残差\n(%)"]
        super().__init__(
            parent, "逐峰复核", summary,
            "峰位差为实测减计算。实测和计算峰宽取扣除同一背景后主峰半高线最近两交点的间距，仪器峰宽为对称单线 FWHM。"
            "相对残差为最大绝对差占实测净峰高的比例。",
            candidate["peak_review"], columns, directory,
            candidate.get("peak_review_file") or "此标定未保存逐峰 CSV，当前为复核预览。")
        self.candidate = candidate
        self.profile = profile
        self.plot = PlotCanvas()
        self.plot.selector.hide()
        self.plot.layout.setContentsMargins(0, 0, 6, 0)
        lower = QSplitter()
        lower.addWidget(self.plot)
        lower.addWidget(self.details)
        lower.setSizes([762, 298])
        self.split.addWidget(lower)
        self.split.setSizes([min(232, 66 + 29 * len(self.rows)), 340])
        self.split.setStretchFactor(1, 1)
        self._populate(self._values, self._preview)

    @staticmethod
    def _values(row):
        return [_number(row.get(k), p) for k, p in (
            ("bragg_deg", 4), ("observed_deg", 4), ("calculated_deg", 4), ("shift_deg", 4),
            ("observed_fwhm_deg", 5), ("calculated_fwhm_deg", 5), ("instrument_fwhm_deg", 5),
            ("rwp", 2), ("residual_pct", 2),
        )]

    def _preview(self, row):
        left, right = row["left_deg"], row["right_deg"]
        angle = self.profile[:, 0]
        section = self.profile[(angle >= left) & (angle <= right)]
        if len(section) > 1:
            figure = profile_figure(section, self.candidate)
            if row.get("max_residual_deg") is not None and row.get("max_residual") is not None:
                figure.axes[1].scatter(row["max_residual_deg"], row["max_residual"], s=26, c="#C2410C", zorder=3)
            self.plot.set_figures({"peak": figure})
        else:
            self.plot.set_placeholder("此区间内没有足够的谱线数据。")
            self.plot.set_figures({})
        marker = "（橙点）" if len(section) > 1 and row.get("max_residual") is not None else ""
        notes = [
            f"Bragg 位置  {row['bragg_deg']:.4f}°\n复核区间  {left:.4f}° – {right:.4f}°",
            f"绝对差最大处{marker}  {_number(row.get('max_residual_deg'), 4, '°')}\n"
            f"实测 − 计算  {_number(row.get('max_residual'), 2)}\n"
            f"相对残差  {_number(row.get('residual_pct'), 2, '%')}",
        ]
        if row.get("points") is not None:
            notes.append(f"复核点数  {row['points']}    计权点数  {row['weighted_points']}")
        if row.get("width_delta_deg") is not None:
            notes.append(f"峰宽差（实测 − 计算）  {row['width_delta_deg']:+.5f}°")
        notes.extend(row.get("warnings", []))
        self.details.setPlainText("\n\n".join(notes))


class ApplicabilityDialog(_ReviewDialog):
    def __init__(self, parent, summary, result):
        columns = ["样品", "扫描范围 (°)", "重合范围 (°)", "重合占比", "范围内峰数", "范围外峰数", "条件差异数", "状态"]
        super().__init__(
            parent, "样品适用性", summary,
            "重合占比为重合角度跨度除以样品扫描的 2θ 跨度，采样点数单独统计。"
            "峰筛查采用 9 点平滑（不足 9 点时不平滑）、5% 突出度和 0.25° 最小间隔。"
            "请同时核对标样峰位范围、采集条件和警告。",
            result["rows"], columns, result["directory"], "summary.csv  ·  peaks.csv  ·  comparison.json")
        self.split.addWidget(self.details)
        self.split.setSizes([min(308, 56 + 29 * len(self.rows)), 245])
        for column in range(3, 8):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self._populate(self._values, self._preview)

    @staticmethod
    def _values(row):
        def count(key):
            return "—" if row.get("error") else str(len(row[key]))

        return [row["sample"], _interval(row.get("scan_range"), 2), _interval(row.get("overlap"), 2),
                _number(row.get("coverage_pct"), 2, "%"), count("inside_peaks"), count("outside_peaks"),
                count("differences"), row["status"]]

    def _preview(self, row):
        notes = [f"{row['sample']} · {row['status']}", row.get("error")]
        if not row.get("error"):
            if row.get("optics_mismatch"):
                notes.append("光学配置存在差异，请先核实测试条件。")
            support = row.get("support_range")
            overlap = _interval(row["overlap"], 4) + "°" if row["overlap"] else "无"
            notes.append(f"样品扫描范围  {_interval(row['scan_range'], 4)}°    重合范围  {overlap}\n"
                         "标样可辨峰位范围  " + (_interval(support) + "°" if support else "未能确定"))
            notes.append(f"样品共 {row['point_count']} 点，标样扫描范围内 {row['inside_points']} 点，"
                         f"低于下限 {row['below_points']} 点，高于上限 {row['above_points']} 点。")
            inside = "、".join(f"{angle:.4f}°" for angle in row["inside_peaks"])
            outside = "、".join(f"{angle:.4f}°" for angle in row["outside_peaks"])
            notes.append(f"标样扫描范围内峰位  {inside or '未检出'}\n标样扫描范围外峰位  {outside or '未检出'}")
            unsupported = [p["two_theta_deg"] for p in row.get("peaks", []) if p["inside_scan"] and p["inside_support"] is False]
            if unsupported:
                notes.append("扫描范围内、标样峰位跨度外  " + "、".join(f"{v:.4f}°" for v in unsupported))
            if row["differences"]:
                notes.append("条件差异\n" + "\n".join(row["differences"]))
        notes.extend(row.get("warnings", []))
        if row.get("missing"):
            notes.append("缺失信息\n" + "、".join(row["missing"]))
        if row.get("matches"):
            notes.append("已吻合字段\n" + "、".join(row["matches"]))
        notes.append(str(row["path"]))
        self.details.setPlainText("\n\n".join(note for note in notes if note))
