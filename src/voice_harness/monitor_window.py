"""Independent read-only desktop monitor for the local harness."""

from PyQt6.QtCore import QTimer, Qt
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


def model_text(key):
    if key.kind == "stt":
        device = "GPU (Vulkan)" if key.configuration[-1] == "vulkan" else "CPU"
        return f"{STT_MODELS.get(key.configuration[1], key.configuration[1])} · {device}"
    if key.kind == "tts":
        device = "GPU (CUDA)" if key.configuration[-1] == "cuda" else "CPU"
        model = key.configuration[1]
        label = "Silencio-2 English" if model == "silencio2" else f"Pocket TTS {model.upper()} REFL"
        return f"{label} · {device}"
    return VULKAN_LABEL if key.configuration[-1] == "vulkan" else "Jevos v5 OpenVINO INT8 · CPU"


class MonitorWindow(QWidget):
    def __init__(self, monitor, parent):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Voice Harness Monitor")
        self.resize(1040, 580)
        self.monitor = monitor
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
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        self.refresh()
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        snapshot = self.monitor.snapshot()
        self.hardware.setText(snapshot.hardware)
        modules = snapshot.modules
        names = (*MODULES, *sorted(set(modules) - set(MODULES)))
        self.modules.load(tuple(
            (name, "Online" if name in modules or name == MODULES[0] else "Idle") for name in names
        ))
        self.models.load(tuple(self.model_row(row, snapshot.usage) for row in snapshot.models))
        load, released = snapshot.load_seconds, snapshot.released_bytes
        cold = "—" if load is None else f"{load:.2f} s"
        memory = "—" if released is None else f"{released / 2**20:,.0f} MiB"
        self.stt_stats.setText(f"Last cold STT load {cold} · STT working-set decrease at idle unload {memory}")

        def seconds(value):
            return "—" if value is None else f"{value:.3f} s"

        self.latency.load(tuple((timing.started.strftime("%H:%M:%S"), *(seconds(x) for x in timing.seconds()), scope.turn_id[:8])
                                for scope, timing in reversed(snapshot.turns)))
        if snapshot.jobs is not None:
            self.jobs.load(tuple((capability, status.title(), owner or "—", ident[:8], turn[:8] if turn else "—")
                                 for ident, capability, status, owner, turn in snapshot.jobs))
            self.note.setText(self.timing_note)
        else:
            self.note.setText("Could not read the local job history.")

    def model_row(self, row, usage):
        measured = usage.get(row.id)
        gpu_backend = row.key.configuration[-1] in ("vulkan", "cuda")

        def memory(size):
            return "—" if size is None else f"{size / 2**20:,.0f} MiB"

        def percent(value):
            return "—" if value is None else f"{value:.1f}%"

        cpu = percent(measured.cpu_pct if measured else None)
        if row.id is not None and row.pid is None and row.key.kind == "stt":
            cpu = "Shared"
        gpu = percent(measured.gpu_pct if measured else None) if gpu_backend else "0.0%"
        vram = memory(measured.vram if measured else None) if gpu_backend else "0 MiB"
        host = measured.rss if measured and measured.rss is not None else row.memory
        return DISPLAY_MODELS[row.key.kind], model_text(row.key), row.state, memory(host), cpu, gpu, vram
