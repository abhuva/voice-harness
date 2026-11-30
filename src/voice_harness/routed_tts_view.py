"""Desktop editor for TTS selections advertised by routed nodes."""

from collections import Counter
from dataclasses import replace

from PyQt6.QtCore import QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QLabel, QPlainTextEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from .node_protocol import TtsChoice
from .presets import TTS_MODELS
from .settings import WORKER_DEFAULT
from .voice_controls import temperature_input


DEVICES = {"cpu": "CPU", "cuda": "GPU (CUDA)", "vulkan": "GPU (Vulkan)"}


def plain_label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class VoiceForm(QWidget):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.voices = ()
        self.model = QComboBox()
        self.device = QComboBox()
        self.voice = QComboBox()
        self.temperature = temperature_input()
        form = QFormLayout(self)
        form.addRow("TTS model", self.model)
        form.addRow("Synthesis device", self.device)
        form.addRow("Voice preset", self.voice)
        form.addRow("Temperature", self.temperature)
        self.model.currentIndexChanged.connect(lambda: self.populate())
        self.device.currentIndexChanged.connect(lambda: self.populate())
        self.voice.currentIndexChanged.connect(self.select_temperature)
        self.temperature.valueChanged.connect(self.changed)

    def populate(self, choice=None):
        offer = choice.offer if choice else None
        model = offer.model if offer else self.model.currentData()
        device = offer.backend if offer else self.device.currentData()
        preset = offer if offer else self.voice.currentData()
        with QSignalBlocker(self.model), QSignalBlocker(self.device), QSignalBlocker(self.voice):
            models = dict.fromkeys(item.choice.offer.model for item in self.voices)
            self.model.clear()
            for key in models:
                self.model.addItem(TTS_MODELS.get(key, key), key)
            self.model.setCurrentIndex(max(0, self.model.findData(model)))
            model_voices = tuple(item for item in self.voices if item.choice.offer.model == self.model.currentData())
            self.device.clear()
            for key in dict.fromkeys(item.choice.offer.backend for item in model_voices):
                self.device.addItem(DEVICES[key], key)
            self.device.setCurrentIndex(max(0, self.device.findData(device)))
            self.voice.clear()
            selected = 0
            choices = tuple(item for item in model_voices if item.choice.offer.backend == self.device.currentData())
            counts = Counter(item.label for item in choices)
            for index, item in enumerate(choices):
                key = item.choice.offer
                label = item.label
                if counts[label] > 1:
                    label += f" · {(key.voice_version or key.preset)[:8]}"
                self.voice.addItem(label, key)
                if key == preset:
                    selected = index
            self.voice.setCurrentIndex(selected)
        if choice is not None and self.voice.currentData() == offer:
            self.temperature.setValue(choice.temperature)
            self.changed.emit()
        else:
            self.select_temperature()

    def select_temperature(self):
        selected = self.voice.currentData()
        choice = next((item.choice for item in self.voices if item.choice.offer == selected), None)
        if choice is not None:
            self.temperature.setValue(choice.temperature)
        self.changed.emit()

    def settings(self):
        offer = self.voice.currentData()
        return TtsChoice(offer, self.temperature.value()) if offer is not None else None


class RoutedTtsControls(QWidget):
    preview_requested = pyqtSignal()
    save_requested = pyqtSignal()
    worker_save_requested = pyqtSignal(str, int, object)
    worker_reload_requested = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.view = None
        self.worker_revision = None
        self.confirmed_defaults = None
        self.title = plain_label()
        self.form = VoiceForm()
        self.follow = QCheckBox("Use worker defaults")
        self.follow.toggled.connect(self.update_active)
        self.form.changed.connect(self.update_active)
        self.text = QPlainTextEdit("Hey, it's good to hear from you. How has your day been?")
        self.text.setAccessibleName("Text to preview")
        self.preview = QPushButton("Speak preview")
        self.preview.clicked.connect(self.preview_requested)
        self.save = QPushButton("Save TTS settings")
        self.save.clicked.connect(self.save_requested)
        self.notice = plain_label()
        self.worker_settings = QPushButton("Worker settings")
        self.worker_settings.clicked.connect(self.toggle_worker_settings)
        self.worker_panel = QGroupBox("Worker defaults")
        self.worker_panel.hide()
        self.worker_notice = plain_label()
        self.worker_form = VoiceForm()
        self.worker_reload = QPushButton("Reload worker settings")
        self.worker_reload.clicked.connect(lambda: self.worker_reload_requested.emit(self.view.target))
        self.worker_save = QPushButton()
        self.worker_save.clicked.connect(self.save_worker_settings)
        worker_layout = QVBoxLayout(self.worker_panel)
        for widget in (self.worker_notice, self.worker_form, self.worker_reload, self.worker_save):
            worker_layout.addWidget(widget)
        layout = QVBoxLayout(self)
        for widget in (self.title, self.form, self.follow, self.text, self.preview, self.save,
                       self.notice, self.worker_settings, self.worker_panel):
            layout.addWidget(widget)

    def settings(self):
        return WORKER_DEFAULT if self.follow.isChecked() else self.form.settings()

    def render(self, view):
        if view is None:
            self.view = None
            self.worker_panel.hide()
            return
        previous = self.view
        switched = previous is None or view.target != previous.target
        if switched:
            self.confirmed_defaults = None
        confirmed = self.confirmed_defaults
        if confirmed is not None and view.defaults is not None and view.defaults.revision < confirmed.revision:
            view = replace(view, defaults=confirmed)
        if view == previous:
            return
        self.view = view
        if switched:
            self.title.setText(f"TTS location · {view.name}")
            self.worker_panel.hide()
            self.worker_save.setText(f"Save to {view.name}")
        if switched or view.voices != previous.voices:
            current = None if switched else self.form.settings()
            if current is None:
                current = view.saved if isinstance(view.saved, TtsChoice) else view.defaults.choice if view.defaults else None
            self.form.voices = view.voices
            self.form.populate(current)
        if switched or view.saved != previous.saved:
            self.follow.setChecked(view.saved == WORKER_DEFAULT)
        self.follow.setVisible(view.defaults is not None or view.saved == WORKER_DEFAULT)
        self.worker_settings.setVisible(view.defaults is not None)
        if not self.worker_panel.isHidden():
            if view.voices != self.worker_form.voices:
                draft = self.worker_form.settings()
                self.worker_form.voices = view.voices
                self.worker_form.populate(draft)
            self.update_worker_status()
        self.update_active()

    def update_active(self):
        if self.view is None:
            return
        view = self.view
        using_defaults = self.follow.isChecked()
        choice = self.settings()
        offers = {item.choice.offer for item in view.voices}
        has_defaults = view.defaults is not None and view.defaults.choice.offer in offers
        self.form.setEnabled(bool(offers) and not using_defaults)
        self.follow.setEnabled(has_defaults or using_defaults)
        valid = view.reachable and (has_defaults if using_defaults else choice is not None)
        self.preview.setEnabled(valid)
        self.save.setEnabled(valid)
        if view.notice:
            message = view.notice
        elif not view.reachable:
            message = f"Waiting for {view.name} to report its TTS voices."
        elif not offers:
            message = "No installed TTS voices are currently reported for this route."
        elif view.saved == WORKER_DEFAULT and not has_defaults:
            message = "The worker default voice is unavailable. Choose and save an installed voice."
        elif isinstance(view.saved, TtsChoice) and view.saved.offer not in offers:
            message = "The saved voice is unavailable on this route. Choose and save an installed voice."
        elif view.saved is None:
            message = "Choose a voice and save it for calls on this route."
        elif choice != view.saved:
            message = "Unsaved TTS changes."
        elif using_defaults:
            message = f"Calls use the defaults saved on {view.name}."
        else:
            message = f"TTS settings saved for calls on {view.name}."
        if using_defaults and has_defaults:
            defaults = view.defaults.choice
            offer = defaults.offer
            label = next(item.label for item in view.voices if item.choice.offer == offer)
            message += f"\n{TTS_MODELS.get(offer.model, offer.model)} · {DEVICES[offer.backend]} · {label}"
            message += f" · Temperature {defaults.temperature:g}"
        self.notice.setText(message)

    def toggle_worker_settings(self):
        opened = self.worker_panel.isHidden()
        self.worker_panel.setVisible(opened)
        if opened:
            self.load_worker_settings()

    def load_worker_settings(self):
        if self.view and self.view.defaults:
            self.show_worker_defaults(self.view.target, self.view.defaults)

    def show_worker_defaults(self, target, defaults):
        if self.view is not None and target == self.view.target:
            self.confirmed_defaults = defaults
            self.view = replace(self.view, defaults=defaults)
            self.worker_revision = defaults.revision
            self.worker_form.voices = self.view.voices
            self.worker_form.populate(defaults.choice)
            self.update_worker_status()
            self.update_active()

    def update_worker_status(self):
        view = self.view
        writable = bool(view.editable and view.defaults and view.voices)
        revision = view.defaults.revision if view.defaults else None
        outdated = revision is not None and self.worker_revision is not None and revision > self.worker_revision
        self.worker_form.setEnabled(writable)
        self.worker_save.setEnabled(writable and not outdated)
        self.worker_reload.setEnabled(view.reachable)
        if not view.reachable:
            message = f"Waiting for {view.name} to report its TTS settings."
        elif outdated:
            message = "Defaults changed on the worker. Reload before saving."
        elif writable:
            message = "Applies to new calls that use this worker’s defaults."
        else:
            message = "You have read-only access to this worker’s defaults."
        self.worker_notice.setText(message)

    def save_worker_settings(self):
        choice = self.worker_form.settings()
        if choice is not None and self.worker_revision is not None:
            self.worker_save_requested.emit(self.view.target, self.worker_revision, choice)
