"""Detailed tables behind the Monitor's Activity tab."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .jevos_vulkan import VULKAN_LABEL
from .recognizer import STT_MODELS


MODULES = (
    "Harness / job scheduler", "Call orchestrator", "Microphone / speech detection", "Speech recognition",
    "Kindroid connector", "Speech synthesis", "Audio playback", "Decision workflow", "Jevos scorer",
)
DISPLAY_MODELS = {"stt": "Speech recognition", "tts": "Speech synthesis", "decision": "Decision scoring"}


class Table(QTableWidget):
    def __init__(self, name, headers):
        super().__init__(0, len(headers))
        self.setAccessibleName(name)
        self.setHorizontalHeaderLabels(headers)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.verticalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self._rows = None

    def load(self, rows):
        if self._rows == rows:
            return
        self._rows = rows
        self.setRowCount(len(rows))
        for y, row in enumerate(rows):
            for x, text in enumerate(row):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.setItem(y, x, item)


def model_text(row):
    kind, backend, model = row["kind"], row["backend"], row["model"]
    if kind == "stt":
        device = "GPU (Vulkan)" if backend == "vulkan" else "CPU"
        return f"{STT_MODELS.get(model, model)} · {device}"
    if kind == "tts":
        device = "GPU (CUDA)" if backend == "cuda" else "CPU"
        label = "Silencio-2 English" if model == "silencio2" else f"Pocket TTS {model.upper()} REFL"
        return f"{label} · {device}"
    return VULKAN_LABEL if backend == "vulkan" else "Jevos v5 OpenVINO INT8 · CPU"


class Diagnostics(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        self.hardware = QLabel("Reading CPU, GPU and memory…")
        self.hardware.setTextFormat(Qt.TextFormat.PlainText)
        self.hardware.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.hardware.setAccessibleName("CPU, GPU and memory")
        self.hardware.setWordWrap(True)
        layout.addWidget(self.hardware)

        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        self.models = Table("Loaded models", ("Capability", "Model and device", "State", "Host RAM", "CPU", "GPU", "VRAM"))
        self.modules = Table("Module activity", ("Module", "State"))
        self.jobs = Table("Recent harness jobs", ("Capability", "Status", "Owner", "Job ID", "Turn ID"))
        self.latency = Table("Call timing by turn", (
            "Turn started", "Last speech → STT ready", "Send → first reply text", "First text → first audio", "Turn ID",
        ))
        models_page = QWidget()
        model_layout = QVBoxLayout(models_page)
        self.stt_stats = QLabel()
        self.stt_stats.setAccessibleName("Speech recognition load and unload measurements")
        self.stt_stats.setWordWrap(True)
        model_layout.addWidget(self.stt_stats)
        model_layout.addWidget(self.models, 1)
        readings = QLabel("CPU is a share of total CPU capacity. GPU shows the busiest engine. "
                          "Shared CPU belongs to the Python process. An em dash marks an unavailable reading.")
        readings.setWordWrap(True)
        model_layout.addWidget(readings)
        for page, title in ((self.modules, "Modules"), (models_page, "Models"),
                            (self.jobs, "Jobs"), (self.latency, "Call timings")):
            tabs.addTab(page, title)
        self.timing_note = "An em dash marks an unreached timing milestone. First audio uses the output device timestamp."
        self.note = QLabel(self.timing_note)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)

    def render(self, snapshot):
        self.hardware.setText(snapshot["hardware"])
        modules = snapshot["modules"]
        names = (*MODULES, *sorted(set(modules) - set(MODULES)))
        self.modules.load(tuple(
            (name, "Online" if name in modules or name == MODULES[0] else "Idle") for name in names
        ))
        self.models.load(tuple(self.model_row(row, snapshot["usage"]) for row in snapshot["models"]))
        load, released = snapshot["load_seconds"], snapshot["released_bytes"]
        cold = "—" if load is None else f"{load:.2f} s"
        memory = "—" if released is None else f"{released / 2**20:,.0f} MiB"
        self.stt_stats.setText(f"Last cold STT load {cold} · STT working-set decrease at idle unload {memory}")

        def seconds(value):
            return "—" if value is None else f"{value:.3f} s"

        self.latency.load(tuple((start, *(seconds(x) for x in readings), turn[:8])
                                for start, readings, turn in snapshot["turns"]))
        if snapshot["jobs"] is not None:
            self.jobs.load(tuple((capability, status.title(), owner or "—", ident[:8], turn[:8] if turn else "—")
                                 for ident, capability, status, owner, turn in snapshot["jobs"]))
            self.note.setText(self.timing_note)
        else:
            self.note.setText("Could not read the local job history.")

    def model_row(self, row, usage):
        measured = usage.get(str(row["id"]), {})
        kind = row["kind"]
        gpu_backend = row["backend"] in ("vulkan", "cuda")

        def memory(size):
            return "—" if size is None else f"{size / 2**20:,.0f} MiB"

        def percent(value):
            return "—" if value is None else f"{value:.1f}%"

        cpu = percent(measured.get("cpu_pct"))
        if row["id"] is not None and row["pid"] is None and kind == "stt":
            cpu = "Shared"
        gpu = percent(measured.get("gpu_pct")) if gpu_backend else "0.0%"
        vram = memory(measured.get("vram")) if gpu_backend else "0 MiB"
        host = measured.get("rss")
        return (DISPLAY_MODELS.get(kind, kind), model_text(row), row["state"],
                memory(row["memory"] if host is None else host), cpu, gpu, vram)
