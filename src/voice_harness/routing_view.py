"""Edit placement choices and render observed worker capabilities."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QFormLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .node_protocol import CAPABILITIES, LABELS, NodeStatus


class RoutingControls(QWidget):
    save_requested = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self.saved_routes = {}
        self.options = {}
        layout = QVBoxLayout(self)
        self.host = QLabel()
        self.host.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.host)
        form = QFormLayout()
        layout.addLayout(form)
        self.choices = {}
        for kind in CAPABILITIES:
            choice = QComboBox()
            self.choices[kind] = choice
            if kind == "completion":
                choice.setToolTip("Named workers need approval for text completion on this machine.")
            form.addRow(LABELS[kind], choice)
        self.save = QPushButton("Save routing")
        self.save.clicked.connect(self.save_routes)
        self.save.setEnabled(False)
        layout.addWidget(self.save)
        self.notice = QLabel()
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
    def render(self, view):
        self.host.setText(f"This machine · {view['host']}")
        for kind, choice in self.choices.items():
            saved = view["routes"][kind]
            options = view["options"][kind]
            if self.options.get(kind) != options or self.saved_routes.get(kind) != saved:
                preferred = choice.currentData() if self.saved_routes.get(kind) == saved else saved
                choice.clear()
                for ident, label in options:
                    choice.addItem(label, ident)
                if choice.findData(saved) < 0:
                    choice.addItem("Saved placement unavailable", saved)
                index = choice.findData(preferred)
                choice.setCurrentIndex(index if index >= 0 else choice.findData(saved))
        self.saved_routes = view["routes"]
        self.options = view["options"]
        self.save.setEnabled(view["editable"])
        if view["notice"]:
            self.notice.setText(view["notice"])
        rows = view["nodes"]
        scan_error = view["discovery_error"]
        if not rows and not scan_error:
            return
        lines = [scan_error] if scan_error else []
        for row in rows:
            if row["status"] is None:
                lines.append(f"{row['name']} · {row['error'] or 'worker unreachable'}")
                continue
            status = NodeStatus.decode(row["status"])
            detail = " · this machine" if row["local"] else f" · {row['latency'] * 1000:.0f} ms"
            if row["missed"]:
                detail += " · retrying worker check"
            lines.append(row["name"] + detail)
            show_discovery = bool(status.discovered) and "completion" in row["approved"]
            for kind in CAPABILITIES:
                if kind not in row["approved"]:
                    if kind == "completion":
                        lines.append(f"  {LABELS[kind]} · not approved for this caller")
                    continue
                models = sorted({f"{offer.model} ({offer.backend})" +
                                 (" · recent failure" if offer in status.failed else
                                  " · warm" if offer in status.warm else "")
                                 for offer in status.offers if offer.kind == kind})
                empty = "no model advertised by worker" if kind == "completion" and not row["local"] else "no installed model"
                state = "busy" if kind in status.busy else "available" if models else empty
                if kind == "completion" and status.completion_stale:
                    state = "inventory stale · retrying"
                details = " · " + ", ".join(models) if models and (kind != "completion" or not show_discovery) else ""
                lines.append(f"  {LABELS[kind]} · {state}{details}")
                if kind == "completion" and show_discovery:
                    for model in status.discovered:
                        source = "installed locally" if model.source == "file" else "served locally"
                        backend = f" ({model.backend})" if model.backend else ""
                        abilities = " · Pi review" if "review" in model.capabilities else ""
                        availability = ("inventory stale" if status.completion_stale else model.reason
                                        or ("GPU reserved" if model.busy else "available"))
                        lines.append(f"    {model.model}{backend} · {source} · {availability}{abilities}")
            mib = 1024 ** 2
            ram = "RAM unknown" if status.ram is None else f"{status.ram // mib:,} MiB RAM free"
            vram = "VRAM unknown" if status.vram is None else f"{status.vram // mib:,} MiB VRAM free"
            lines.append(f"  {ram} · {vram}")
        self.nodes.setText("\n".join(lines))

    def save_routes(self):
        self.save_requested.emit({kind: choice.currentData() for kind, choice in self.choices.items()})
