"""SST and Jevos model controls for a routed worker."""

from dataclasses import replace

from PyQt6.QtCore import QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from .decisions import DEVICES
from .jevos import MODEL
from .node_protocol import LABELS, ModelChoice
from .recognizer import STT_MODELS
from .settings import WORKER_DEFAULT


def plain_label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class ModelForm(QWidget):
    changed = pyqtSignal()

    def __init__(self, kind):
        super().__init__()
        self.offers = ()
        self.models = STT_MODELS if kind == "stt" else {MODEL: "Jevos v5"}
        self.devices = {"cpu": "CPU", "vulkan": "GPU (Vulkan)"} if kind == "stt" else DEVICES
        self.model = QComboBox()
        self.device = QComboBox()
        self.threads = None
        layout = QFormLayout(self)
        layout.addRow("Recognizer" if kind == "stt" else "Scoring model", self.model)
        layout.addRow("Recognition device" if kind == "stt" else "Scoring device", self.device)
        if kind == "stt":
            self.threads = QSpinBox()
            self.threads.setRange(1, 16)
            self.threads.setValue(4)
            layout.addRow("CPU threads", self.threads)
            self.threads.valueChanged.connect(self.changed)
        self.model.currentIndexChanged.connect(lambda: self.populate())
        self.device.currentIndexChanged.connect(self.changed)

    def populate(self, choice=None):
        model = choice.offer.model if choice else self.model.currentData()
        device = choice.offer.backend if choice else self.device.currentData()
        with QSignalBlocker(self.model), QSignalBlocker(self.device):
            self.model.clear()
            for key in dict.fromkeys(offer.model for offer in self.offers):
                self.model.addItem(self.models.get(key, key), key)
            self.model.setCurrentIndex(max(0, self.model.findData(model)))
            self.device.clear()
            for key in dict.fromkeys(offer.backend for offer in self.offers if offer.model == self.model.currentData()):
                self.device.addItem(self.devices.get(key, key), key)
            self.device.setCurrentIndex(max(0, self.device.findData(device)))
        if self.threads is not None and choice is not None:
            with QSignalBlocker(self.threads):
                self.threads.setValue(choice.threads)
        self.changed.emit()

    def settings(self):
        model, device = self.model.currentData(), self.device.currentData()
        offer = next((offer for offer in self.offers if (offer.model, offer.backend) == (model, device)), None)
        return ModelChoice(offer, self.threads.value() if self.threads is not None else None) if offer else None

    def describe(self, choice):
        offer = choice.offer
        message = f"{self.models.get(offer.model, offer.model)} · {self.devices.get(offer.backend, offer.backend)}"
        if choice.threads is not None:
            message += f" · {choice.threads} threads"
        return message


class RoutedModelControls(QWidget):
    worker_save = pyqtSignal(str, int, object)
    worker_reload = pyqtSignal(str)

    def __init__(self, kind):
        super().__init__()
        self.label = LABELS[kind]
        self.view = None
        self.confirmed_defaults = None
        self.revision = None
        self.title = plain_label()
        self.form = ModelForm(kind)
        self.follow = QCheckBox("Use worker defaults")
        self.notice = plain_label()
        self.notice.setAccessibleName(f"Saved {self.label} model settings")
        self.open_worker = QPushButton("Worker settings")
        self.open_worker.clicked.connect(self.toggle_worker)
        self.worker_panel = QGroupBox("Worker defaults")
        self.worker_form = ModelForm(kind)
        self.worker_notice = plain_label()
        self.reload = QPushButton("Reload worker settings")
        self.reload.clicked.connect(lambda: self.worker_reload.emit(self.view.target))
        self.save = QPushButton()
        self.save.clicked.connect(self.save_worker)
        worker_layout = QVBoxLayout(self.worker_panel)
        for widget in (self.worker_notice, self.worker_form, self.reload, self.save):
            worker_layout.addWidget(widget)
        self.worker_panel.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget in (self.title, self.form, self.follow, self.notice, self.open_worker, self.worker_panel):
            layout.addWidget(widget)
        self.follow.toggled.connect(self.update_notice)
        self.form.changed.connect(self.update_notice)
        self.hide()

    def settings(self):
        if self.view is None:
            return None
        choice = WORKER_DEFAULT if self.follow.isChecked() else self.form.settings()
        return choice if self.view.supports(choice) else None

    def render(self, view):
        self.setVisible(view is not None)
        previous = self.view
        if view is None:
            self.view = None
            self.worker_panel.hide()
            return
        switched = previous is None or view.target != previous.target
        if switched:
            self.confirmed_defaults = None
            self.worker_panel.hide()
            self.title.setText(f"{self.label} location · {view.name}")
            self.save.setText(f"Save to {view.name}")
        confirmed = self.confirmed_defaults
        if confirmed and view.defaults and confirmed.revision > view.defaults.revision:
            view = replace(view, defaults=confirmed)
        if view == previous:
            return
        self.view = view
        if switched or view.offers != previous.offers:
            chosen = None if switched else self.form.settings()
            if chosen is None:
                if isinstance(view.saved, ModelChoice) and view.saved.offer in view.offers:
                    chosen = view.saved
                elif view.defaults is not None:
                    chosen = view.defaults.choice
            self.form.offers = view.offers
            self.form.populate(chosen)
        if switched or view.saved != previous.saved:
            self.follow.setChecked(view.saved == WORKER_DEFAULT)
        self.follow.setVisible(view.defaults is not None or view.saved == WORKER_DEFAULT)
        self.open_worker.setVisible(view.defaults is not None)
        if not self.worker_panel.isHidden():
            if self.worker_form.offers != view.offers:
                draft = self.worker_form.settings()
                self.worker_form.offers = view.offers
                self.worker_form.populate(draft)
            self.update_worker()
        self.update_notice()

    def update_notice(self):
        view = self.view
        if view is None:
            return
        follow = self.follow.isChecked()
        has_defaults = view.supports(WORKER_DEFAULT)
        self.form.setEnabled(bool(view.offers) and not follow)
        self.follow.setEnabled(has_defaults or follow)
        if not view.reachable:
            message = f"Waiting for {view.name} to report its {self.label} models."
        elif not view.offers:
            message = "No installed models are reported for this route."
        elif not view.supports(view.saved):
            message = "The saved model is unavailable. Choose and save an installed model and device."
        elif self.settings() != view.saved:
            message = f"Unsaved {self.label} model settings."
        elif follow:
            message = f"Using the defaults saved on {view.name}."
        else:
            message = f"{self.label} model settings saved for {view.name}."
        if follow and has_defaults:
            message += "\n" + self.form.describe(view.defaults.choice)
        self.notice.setText(message)

    def toggle_worker(self):
        opened = self.worker_panel.isHidden()
        self.worker_panel.setVisible(opened)
        if opened and self.view.defaults is not None:
            self.accept_defaults(self.view.target, self.view.defaults)

    def accept_defaults(self, target, defaults):
        if self.view is not None and self.view.target == target:
            if self.view.defaults is not None and defaults.revision < self.view.defaults.revision:
                return
            self.view = replace(self.view, defaults=defaults)
            self.confirmed_defaults = defaults
            self.revision = defaults.revision
            self.worker_form.offers = self.view.offers
            self.worker_form.populate(defaults.choice)
            self.update_worker()
            self.update_notice()

    def update_worker(self):
        view = self.view
        outdated = view.defaults is not None and self.revision is not None and view.defaults.revision > self.revision
        writable = view.editable and bool(view.offers)
        self.worker_form.setEnabled(writable)
        self.save.setEnabled(writable and not outdated)
        self.reload.setEnabled(view.reachable)
        if not view.reachable:
            message = f"Waiting for {view.name} to report its {self.label} settings."
        elif outdated:
            message = "Defaults changed on the worker. Reload before saving."
        elif not writable:
            message = "You have read-only access to this worker’s defaults."
        elif not view.supports(WORKER_DEFAULT):
            message = "The previous default is unavailable. Select an installed model and device."
        else:
            message = "Applies to new work that uses this worker’s defaults."
        self.worker_notice.setText(message)

    def save_worker(self):
        choice = self.worker_form.settings()
        if choice is not None and self.revision is not None:
            self.worker_save.emit(self.view.target, self.revision, choice)
