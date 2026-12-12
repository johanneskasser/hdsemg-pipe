"""Before/after review of one manually curated file.

Shows a collapsible tree: whole file -> each grid/muscle -> each MU, with
"before -> after" for MUs, SIL, PNR, CoVISI and r(CST, GA). Only the top row
is visible at first; the user drills down as far as they want.
"""
import math
import os

from PyQt5.QtCore import QThread, pyqtSignal, Qt
from PyQt5.QtGui import QColor, QBrush
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTreeWidget,
    QTreeWidgetItem, QHeaderView,
)

from hdsemg_pipe._log.log_config import logger
from hdsemg_pipe.ui_elements.theme import Styles, Colors, Spacing, Fonts

# (key, header, digits, higher_is_better, tooltip)
_METRICS = [
    ("n", "MUs / spikes", 0, None, "File and grid rows: number of motor units. MU rows: number of discharges"),
    ("sil", "SIL", 3, True, "Silhouette: separation of discharges from noise (higher is better)"),
    ("pnr", "PNR [dB]", 1, True, "Pulse-to-noise ratio (higher is better)"),
    ("covisi", "CoVISI [%]", 1, False, "Coefficient of variation of the inter-spike interval (lower is better)"),
    ("r_ga", "r(CST, GA)", 2, True,
     "Correlation of the smoothed cumulative spike train (per MU: its own spike train) "
     "with the global EMG amplitude of the grid (higher is better)"),
]
_STATUS_TEXT = {"removed": "deleted", "added": "new", "edited": "edited", "unchanged": ""}
_STATUS_COLOR = {"removed": Colors.RED_600, "added": Colors.BLUE_600, "edited": Colors.ORANGE_600}
_BETTER, _WORSE = QColor("#15803d"), QColor("#b91c1c")


class _CompareWorker(QThread):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, before, after, parent=None):
        super().__init__(parent)
        self.before, self.after = before, after

    def run(self):
        try:
            from hdsemg_pipe.actions.curation_comparison import compare
            self.done.emit(compare(self.before, self.after))
        except Exception as exc:
            logger.exception("Curation comparison failed")
            self.failed.emit(str(exc))


def _fmt(v, digits):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "–"
    return f"{v:.{digits}f}" if digits else str(int(v))


class CurationReviewDialog(QDialog):
    """Modal review. After exec_(), `choice` is "continue" or "accept"."""

    def __init__(self, before_path, after_path, after_save=True, parent=None):
        super().__init__(parent)
        self.choice = "accept"
        self.setWindowTitle("Review manual curation")
        self.resize(1000, 560)

        layout = QVBoxLayout(self)
        layout.setSpacing(Spacing.MD)

        title = QLabel(f"<b>{os.path.basename(after_path)}</b>")
        title.setStyleSheet(f"font-size: {Fonts.SIZE_LG}; color: {Colors.TEXT_PRIMARY};")
        layout.addWidget(title)
        hint = QLabel("Before → after your edits. Expand a row to see grids/muscles, "
                      "then single motor units. Green = better, red = worse.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {Colors.TEXT_SECONDARY}; font-size: {Fonts.SIZE_SM};")
        layout.addWidget(hint)

        self.status = QLabel("Computing metrics…")
        self.status.setStyleSheet(f"color: {Colors.TEXT_SECONDARY}; font-style: italic;")
        layout.addWidget(self.status)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([""] + [m[1] for m in _METRICS] + [""])
        for col, m in enumerate(_METRICS, start=1):
            self.tree.headerItem().setToolTip(col, m[4])
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.tree.header().setStretchLastSection(True)
        self.tree.setVisible(False)
        layout.addWidget(self.tree, 1)

        row = QHBoxLayout()
        row.addStretch()
        btn_continue = QPushButton("Continue editing")
        btn_continue.setStyleSheet(Styles.button_secondary())
        btn_continue.clicked.connect(lambda: self._close("continue"))
        btn_accept = QPushButton("Accept file" if after_save else "Close")
        btn_accept.setStyleSheet(Styles.button_primary())
        btn_accept.setDefault(True)
        btn_accept.clicked.connect(lambda: self._close("accept"))
        row.addWidget(btn_continue)
        row.addWidget(btn_accept)
        layout.addLayout(row)

        self._worker = _CompareWorker(before_path, after_path, self)
        self._worker.done.connect(self._fill)
        self._worker.failed.connect(lambda msg: self.status.setText(f"Could not compute metrics: {msg}"))
        self._worker.start()

    def _close(self, choice):
        self.choice = choice
        self.accept()

    def done(self, r):  # also covers Esc / window close
        if self._worker.isRunning():
            self._worker.wait()
        super().done(r)

    # -- filling the tree ------------------------------------------------------

    def _row(self, parent, label, before, after, status=""):
        item = QTreeWidgetItem(parent)
        item.setText(0, label)
        for col, (key, _, digits, higher, _tip) in enumerate(_METRICS, start=1):
            b = before.get(key) if before else None
            a = after.get(key) if after else None
            item.setText(col, f"{_fmt(b, digits)} → {_fmt(a, digits)}")
            item.setTextAlignment(col, Qt.AlignCenter)
            if higher is not None and None not in (a, b) and not math.isnan(a) and not math.isnan(b):
                if abs(a - b) > 10 ** -(digits + 1):
                    item.setForeground(col, QBrush(_BETTER if (a > b) == higher else _WORSE))
        last = len(_METRICS) + 1
        item.setText(last, _STATUS_TEXT.get(status, ""))
        if status in _STATUS_COLOR:
            item.setForeground(last, QBrush(QColor(_STATUS_COLOR[status])))
        return item

    def _fill(self, result):
        self.status.setVisible(False)
        self.tree.setVisible(True)
        g = result["global"]
        top = self._row(self.tree, "Whole file", g["before"], g["after"])
        for port in result["ports"]:
            p_item = self._row(top, port["name"], port["before"], port["after"])
            for mu in port["mus"]:
                self._row(p_item, mu["label"], mu["before"], mu["after"], mu["status"])
        # Collapsed by default on purpose: only the file summary is shown.
