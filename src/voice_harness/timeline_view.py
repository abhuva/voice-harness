"""A live activity timeline and keyboard-accessible stage details."""

from collections import defaultdict
from datetime import datetime

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QPen
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel,
    QSplitter, QVBoxLayout, QWidget,
)

from .nodes import local_time
from .monitor_diagnostics import Table


COLORS = {"loading": "#a27bdb", "waiting": "#cf9c44", "running": "#4c8ed5",
          "completed": "#61a681", "failed": "#cf635d", "cancelled": "#9b8c8d"}


def color(span):
    stage = span["stage"].lower()
    if stage.startswith(("loading", "preparing", "opening", "starting")):
        return COLORS["loading"]
    if stage.startswith(("waiting", "listening", "reserved", "cancelling")):
        return COLORS["waiting"]
    return COLORS["running"]


class Chart(QGraphicsView):
    selected = pyqtSignal(object)
    resized = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setAccessibleName("Activity timeline. Use the activity table to open details with the keyboard.")

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and item is not None and item.data(0) is not None:
            self.selected.emit(item.data(0))
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()


class Timeline(QWidget):
    def __init__(self):
        super().__init__()
        self.activity = []
        self.rows = []
        self.now = 0
        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.period = QComboBox()
        for label, seconds in (("Last 15 seconds", 15), ("Last minute", 60), ("Last 5 minutes", 300), ("Last 15 minutes", 900),
                               ("Last hour", 3600)):
            self.period.addItem(label, seconds)
        self.period.setCurrentIndex(2)
        period_label = QLabel("&Time window")
        period_label.setBuddy(self.period)
        controls.addWidget(period_label)
        controls.addWidget(self.period)
        self.machine = QComboBox()
        self.machine.addItem("All machines", "")
        machine_label = QLabel("&Machine")
        machine_label.setBuddy(self.machine)
        controls.addWidget(machine_label)
        controls.addWidget(self.machine)
        controls.addStretch()
        for tag, title in (("loading", "Loading"), ("waiting", "Waiting"), ("running", "Executing")):
            label = QLabel(title)
            label.setStyleSheet(f"background: {COLORS[tag]}; color: #141a1e; padding: 2px 6px; border-radius: 3px;")
            controls.addWidget(label)
        self.chart = Chart()
        self.table = Table("Activity stages. Press Enter to open details.",
                           ("Machine", "Module", "Stage", "Started", "Duration", "Outcome"))
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.chart)
        splitter.addWidget(self.table)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)
        self.chart.selected.connect(self.details)
        self.chart.resized.connect(self.draw)
        self.table.cellActivated.connect(lambda row, _: self.details(self.rows[row]))
        self.period.currentIndexChanged.connect(self.draw)
        self.machine.currentIndexChanged.connect(self.draw)

    def render(self, activity, now):
        self.activity, self.now = activity, now
        options = [("", "All machines"), *sorted({(span["node"], span["machine"]) for span in activity},
                                               key=lambda item: (item[1].casefold(), item[0]))]
        if options != [(self.machine.itemData(i), self.machine.itemText(i)) for i in range(self.machine.count())]:
            selected = self.machine.currentData()
            self.machine.blockSignals(True)
            self.machine.clear()
            for key, name in options:
                self.machine.addItem(name, key)
            self.machine.setCurrentIndex(max(0, self.machine.findData(selected)))
            self.machine.blockSignals(False)
        self.draw()

    def draw(self):
        scene = self.chart.scene()
        scene.clear()
        if not self.now:
            return
        seconds = self.period.currentData()
        start = self.now - seconds
        selected = self.machine.currentData()
        self.rows = sorted((span for span in self.activity
                            if (not selected or span["node"] == selected)
                            and (span["end"] if span["end"] is not None else self.now) >= start),
                           key=lambda span: span["start"], reverse=True)
        self.table.load(tuple((span["machine"], span["module"], span["stage"], local_time(span["start"]),
                               self.duration(span), span["outcome"] or ("Ended" if span["end"] else "Active"))
                              for span in self.rows))
        width = max(760, self.chart.viewport().width() - 3)
        axis = 228
        lanes = defaultdict(list)
        for span in reversed(self.rows):
            lanes[(span["machine"], span["node"], span["module"])].append(span)
        palette = self.chart.palette()
        text = palette.text().color()
        guide = palette.mid().color()

        def caption(value, x, y):
            item = scene.addSimpleText(value)
            item.setBrush(QBrush(text))
            item.setPos(x, y)

        def point(at):
            return axis + max(0, min(1, (at - start) / seconds)) * (width - axis - 12)

        y = 27
        for (machine, _, module), spans in sorted(lanes.items()):
            caption(f"{machine} · {module}"[:34], 4, y)
            ends = []
            for span in spans:
                at = span["start"]
                end = span["end"] if span["end"] is not None else self.now
                track = next((index for index, previous in enumerate(ends) if previous <= at), len(ends))
                if track == len(ends):
                    ends.append(end)
                else:
                    ends[track] = end
                x = point(at)
                top, length = y + 3 + track * 22, max(5, point(end) - x)
                edge = (QPen(QColor(COLORS.get(span["outcome"], COLORS["cancelled"])), 2)
                        if span["outcome"] else QPen(Qt.PenStyle.NoPen))
                bar = scene.addRect(x, top, length, 16, edge, QBrush(QColor(color(span))))
                bar.setData(0, span)
                bar.setToolTip(f"{span['stage']} · {self.duration(span)}")
                bar.setZValue(1)
                if length >= 45:
                    label = self.chart.fontMetrics().elidedText(span["stage"], Qt.TextElideMode.ElideRight, int(length) - 8)
                    item = scene.addSimpleText(label)
                    item.setBrush(QBrush(QColor("#141a1e")))
                    item.setPos(x + 4, top - 1)
                    item.setData(0, span)
                    item.setToolTip(bar.toolTip())
                    item.setZValue(2)
            y += max(25, len(ends) * 22 + 4)
        if not lanes:
            caption("No activity in this time window.", axis + 12, 31)
            y = 60
        for tick in range(6):
            at = start + seconds * tick / 5
            x = point(at)
            scene.addLine(x, 24, x, y, QPen(guide))
            stamp = "Now" if tick == 5 else datetime.fromtimestamp(at).strftime("%H:%M:%S")
            caption(stamp, min(x + 2, width - 49), 0)
        scene.setSceneRect(0, 0, width, max(65, y + 3))

    def duration(self, span):
        end = self.now if span["end"] is None else span["end"]
        return f"{max(0, end - span['start']):.2f} s"

    def details(self, span):
        dialog = QDialog(self)
        dialog.setWindowTitle("Activity details")
        layout = QFormLayout(dialog)
        for label, value in (
            ("Machine", span["machine"]), ("Module", span["module"]), ("Stage", span["stage"]),
            ("Started", local_time(span["start"])), ("Ended", local_time(span["end"])),
            ("Duration", self.duration(span)), ("Outcome", span["outcome"] or (
                "Active" if span["end"] is None else "Stage ended")), ("Model", span["model"]),
            ("Job", span["job"]), ("Workflow", span["workflow"]), ("Turn", span["turn"]),
        ):
            field = QLabel(value or "—")
            field.setTextFormat(Qt.TextFormat.PlainText)
            field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            field.setWordWrap(True)
            layout.addRow(label, field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.close)
        layout.addRow(buttons)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.show()
