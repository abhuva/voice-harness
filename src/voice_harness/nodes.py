"""Tailnet nodes and observed machine capacity."""

from datetime import datetime

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHeaderView, QLabel, QProgressBar, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget


TELEMETRY_LABELS = {
    "not_enrolled": "No enrolled worker",
    "unreachable": "Worker unreachable",
    "unsupported": "Worker update needed",
    "sampling": "Sampling",
    "stale": "Stale",
    "live": "Live",
}


def local_time(value):
    try:
        if isinstance(value, str):
            date = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
        else:
            date = datetime.fromtimestamp(value)
        return date.strftime("%Y-%m-%d %H:%M:%S") if date.year > 1970 else "—"
    except (ValueError, TypeError, OSError, OverflowError):
        return "—"


class Capacity(QWidget):
    def __init__(self, readings, stale):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)
        if not readings:
            readings = [("No telemetry", None)]
        for label, used in readings:
            title = QLabel(label)
            title.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(title)
            if used is None:
                continue
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(round(used * 10))
            text = f"{used:.1f}% used · {100 - used:.1f}% available · 100% total"
            bar.setFormat(text)
            bar.setAccessibleName(f"{label}. {text}" + (" (last sample)" if stale else ""))
            background, chunk = ("#d5d9d8", "#a9a197") if stale else ("#9ed9b8", "#f0ca66")
            bar.setStyleSheet(
                f"QProgressBar {{ background: {background}; color: #17231e; text-align: center; "
                "border: 1px solid #57665f; border-radius: 3px; min-height: 19px; } "
                f"QProgressBar::chunk {{ background: {chunk}; }}"
            )
            layout.addWidget(bar)


class NodesPanel(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        self.notice = QLabel("Waiting for Tailscale presence and machine readings.")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("Tailnet nodes and resources")
        self.table.setHorizontalHeaderLabels(("Machine", "Tailscale and worker", "CPU", "GPU", "Last seen",
                                              "Telemetry"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        headings = self.table.horizontalHeader()
        headings.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        headings.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        headings.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setWordWrap(True)
        layout.addWidget(self.table)
        self.rows = []

    def render(self, view):
        self.notice.setText(view["inventory_error"] or (
            "Tailscale status unavailable. Showing known devices." if not view["presence"] else ""))
        rows = view["nodes"]
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            if index < len(self.rows) and row == self.rows[index]:
                continue
            sample = row["sample"]
            telemetry = row.get("telemetry", "live" if sample else "sampling")
            old = bool(sample and telemetry in ("stale", "unsupported", "unreachable"))
            state = "Present in inventory · status unknown" if row["registered"] else row["state"]
            link = " · ".join(filter(None, (state, row["details"] or row["worker"])))
            name = row["name"] + (" (this PC)" if row["local"] else "")
            for col, value in ((0, name), (1, link), (4, local_time(row["last_seen"])),
                               (5, TELEMETRY_LABELS[telemetry])):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setToolTip("\n".join(row["addresses"]))
                elif col == 5 and sample:
                    item.setToolTip(f"{value} · last sample {local_time(sample['at'])}")
                else:
                    item.setToolTip(value)
                self.table.setItem(index, col, item)
            cpu, gpus = [], []
            gpu_stale = old
            if sample:
                info = sample["cpu"]
                cpu = [(f"{info['name']} · {info['cores']} logical CPUs", info["used"])]
                for gpu in sample["gpus"]:
                    gpu_stale |= gpu.get("stale", False)
                    free, total = gpu["vram_available"], gpu["vram_total"]
                    vram = (f"{max(0, total - free):,} used · {free:,} available · {total:,} MiB total"
                            if free is not None and total is not None else "VRAM unavailable")
                    label = f"{gpu['name']} · {vram}"
                    if gpu.get("stale"):
                        label += " · Last reading"
                    gpus.append((label, gpu["used"]))
            self.table.setCellWidget(index, 2, Capacity(cpu, old))
            self.table.setCellWidget(index, 3, Capacity(gpus, gpu_stale))
            self.table.resizeRowToContents(index)
        self.rows = rows
