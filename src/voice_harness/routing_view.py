"""Edit placement choices and render observed worker capabilities."""

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QFormLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .contracts import VoiceError
from .node_protocol import CAPABILITIES, LABELS
from .placement import LOCAL


class RoutingControls(QWidget):
    saved = pyqtSignal()

    def __init__(self, application):
        super().__init__()
        self.application = application
        self.placement = application.placement
        layout = QVBoxLayout(self)
        self.host = QLabel(f"This machine · {self.placement.identity.name}")
        self.host.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.host)
        form = QFormLayout()
        layout.addLayout(form)
        self.choices = {}
        for kind in CAPABILITIES:
            choice = QComboBox()
            self.choices[kind] = choice
            for target, label in self.placement.route_options(kind):
                choice.addItem(label, target)
            target = self.placement.routes[kind]
            if choice.findData(target) < 0 and target != self.placement.identity.ident:
                label = "Office worker unavailable" if target == "office" else "Saved placement unavailable"
                choice.addItem(label, target)
            choice.setCurrentIndex(choice.findData(LOCAL if target == self.placement.identity.ident else target))
            if kind == "completion":
                choice.setToolTip("Named workers need approval for text completion on this machine.")
            form.addRow(LABELS[kind], choice)
        self.save = QPushButton("Save routing")
        self.save.clicked.connect(self.save_routes)
        layout.addWidget(self.save)
        self.notice = QLabel(self.placement.error)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.nodes = QLabel("Checking installed models and approved workers…")
        self.nodes.setTextFormat(Qt.TextFormat.PlainText)
        self.nodes.setAccessibleName("Worker capabilities")
        self.nodes.setWordWrap(True)
        self.nodes.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.nodes.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.nodes)
        layout.addWidget(scroll, 1)
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        self.refresh()
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        rows = self.placement.snapshot()
        scan_error = self.placement.discovery_error
        if not rows and not scan_error:
            return
        lines = [scan_error] if scan_error else []
        for key, row in rows.items():
            if row.status is None:
                lines.append(f"{row.name} · {row.probe_error or 'worker unreachable'}")
                continue
            detail = " · this machine" if key == LOCAL else f" · {row.latency * 1000:.0f} ms"
            if row.missed_probes:
                detail += " · retrying worker check"
            lines.append(row.name + detail)
            show_discovery = bool(row.status.discovered) and (
                key == LOCAL or "completion" in self.placement.peers[key].capabilities)
            for kind in CAPABILITIES:
                if key != LOCAL and kind not in self.placement.peers[key].capabilities:
                    if kind == "completion":
                        lines.append(f"  {LABELS[kind]} · not approved for this caller")
                    continue
                models = sorted({f"{offer.model} ({offer.backend})" +
                                 (" · recent failure" if offer in row.status.failed else
                                  " · warm" if offer in row.status.warm else "")
                                 for offer in row.status.offers if offer.kind == kind})
                empty = "no model advertised by worker" if kind == "completion" and key != LOCAL else "no installed model"
                state = "busy" if kind in row.status.busy else "available" if models else empty
                if kind == "completion" and row.status.completion_stale:
                    state = "inventory stale · retrying"
                details = " · " + ", ".join(models) if models and (kind != "completion" or not show_discovery) else ""
                lines.append(f"  {LABELS[kind]} · {state}{details}")
                if kind == "completion" and show_discovery:
                    for model in row.status.discovered:
                        source = "installed locally" if model.source == "file" else "served locally"
                        backend = f" ({model.backend})" if model.backend else ""
                        abilities = " · Pi review" if "review" in model.capabilities else ""
                        status = ("inventory stale" if row.status.completion_stale else model.reason
                                  or ("GPU reserved" if model.busy else "available"))
                        lines.append(f"    {model.model}{backend} · {source} · {status}{abilities}")
            mib = 1024 ** 2
            ram = "RAM unknown" if row.status.ram is None else f"{row.status.ram // mib:,} MiB RAM free"
            vram = "VRAM unknown" if row.status.vram is None else f"{row.status.vram // mib:,} MiB VRAM free"
            lines.append(f"  {ram} · {vram}")
        self.nodes.setText("\n".join(lines))

    def save_routes(self):
        try:
            self.application.save_placement({kind: choice.currentData() for kind, choice in self.choices.items()})
        except (OSError, VoiceError) as exc:
            self.notice.setText(str(exc) if isinstance(exc, VoiceError) else "Could not save routing.")
        else:
            self.notice.setText("Routing saved for new work.")
            self.saved.emit()
