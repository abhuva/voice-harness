"""Qt presentation for routed completion and the standalone loopback launcher."""

from pathlib import Path
import sys
from threading import Event

from PyQt6.QtCore import QSignalBlocker, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut, QTextCursor
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from .completion import (
    DEFAULT_ENDPOINT, DEFAULT_SYSTEM, GENERATION_TIMEOUT, MAX_GENERATION_SECONDS, MAX_PROMPT_CHARS, PROMPT_LIMIT,
    CompletionRequest, GenerationSettings, generate, loopback_endpoint,
)
from .completion_work import CompletionConversation
from .contracts import VoiceError
from .session_profiles import ModelProfile
from .session_view import report_error
from sqlite3 import Error as DatabaseError
from .lfm3_prompt import read_system_file
from .placement import LOCAL


DEFAULT_PROMPT_FILE = Path(__file__).resolve().parents[2] / "var/lfm3/test-prompt.md"


def integer(minimum, maximum, value):
    field = QSpinBox()
    field.setRange(minimum, maximum)
    field.setValue(value)
    return field


class SamplingField(QDoubleSpinBox):
    def __init__(self):
        super().__init__()
        self.saved_value = None
        self.setDecimals(4)
        self.valueChanged.connect(self.edited)
        self.lineEdit().textEdited.connect(self.edited)

    def edited(self, _):
        self.saved_value = None

    def load(self, value):
        self.setValue(value)
        self.saved_value = value

    def sampling_value(self):
        return self.value() if self.saved_value is None else self.saved_value


def decimal(minimum, maximum, value):
    field = SamplingField()
    field.setRange(minimum, maximum)
    field.setSingleStep(0.05)
    field.setValue(value)
    return field


class Generation(QThread):
    update = pyqtSignal(str, str)

    def __init__(self, endpoint, model, request, parent):
        super().__init__(parent)
        self.endpoint, self.model, self.request = endpoint, model, request
        self.stop = Event()
        self.result = None
        self.note = ""

    def run(self):
        try:
            self.result = generate(self.endpoint, self.model, self.request, self.stop, self.update.emit)
            self.note = self.result.status() if self.result is not None else "Stopped."
        except VoiceError as exc:
            self.note = str(exc)
        except Exception:
            self.note = "Could not complete the local request."
        if self.stop.is_set():
            self.note = "Stopped."
            self.result = None


class Playground(QWidget):
    def __init__(self, model_ids=(), *, application=None):
        super().__init__()
        self.setWindowTitle("LFM3 Playground")
        if application is None:
            self.resize(1060, 720)
        self.application = application
        self.conversation = CompletionConversation()
        self.history = self.conversation.history
        self.system_file = None
        self.job = None
        self.clearing = False
        self.closing = False
        self.busy = False
        self.catalogue = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        settings = QGroupBox("Generation settings")
        layout.addWidget(settings)
        settings_layout = QVBoxLayout(settings)
        server = QFormLayout()
        settings_layout.addLayout(server)
        self.model = QComboBox()
        if application is None:
            self.model.setEditable(True)
            self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            self.model.addItems(model_ids or ("lfm3-local",))
            self.endpoint = QLineEdit(DEFAULT_ENDPOINT)
            server.addRow("&Local endpoint", self.endpoint)
        else:
            self.saved_profiles = QComboBox()
            self.saved_profiles.setAccessibleName("Saved local model profiles")
            self.saved_profiles.currentIndexChanged.connect(self.load_profile)
            server.addRow("Saved profile", self.saved_profiles)
            self.profile_name = QLineEdit()
            server.addRow("Profile name", self.profile_name)
            self.route_label = QLabel()
            self.route_label.setTextFormat(Qt.TextFormat.PlainText)
            self.route_label.setAccessibleName("Saved completion destination")
            server.addRow("Destination", self.route_label)
        server.addRow("&Model", self.model)

        sampling = QHBoxLayout()
        settings_layout.addLayout(sampling)
        left, right = QFormLayout(), QFormLayout()
        sampling.addLayout(left, 1)
        sampling.addLayout(right, 1)
        self.temperature = decimal(0, 2, 0.1)
        self.tokens = integer(1, 4096, 192)
        self.top_p = decimal(0, 1, 0.95)
        self.top_k = integer(0, 512, 50)
        self.repeat = decimal(0.5, 2, 1.1)
        self.seed = integer(-1, 2_147_483_647, -1)
        self.prompt_limit = integer(1, MAX_PROMPT_CHARS, PROMPT_LIMIT)
        self.timeout_seconds = integer(1, MAX_GENERATION_SECONDS, GENERATION_TIMEOUT)
        self.prompt_limit.setSingleStep(4096)
        self.timeout_seconds.setSingleStep(60)
        self.seed.setSpecialValueText("Random")
        self.thinking_mode = QComboBox()
        self.thinking_mode.addItem("Off", "off")
        self.thinking_mode.addItem("On", "on")
        self.thinking_mode.addItem("Server default", "server")
        self.thinking_limit = integer(-1, 4096, 64)
        self.thinking_limit.setSpecialValueText("Server default")
        self.thinking_limit.setEnabled(False)
        self.thinking_mode.currentIndexChanged.connect(
            lambda _: self.thinking_limit.setEnabled(self.thinking_mode.currentData() == "on"))
        left.addRow("&Temperature", self.temperature)
        left.addRow("Top &p", self.top_p)
        left.addRow("Top &k", self.top_k)
        left.addRow("&Thinking mode", self.thinking_mode)
        left.addRow("Prompt limit (characters)", self.prompt_limit)
        self.tokens.setToolTip("The output limit includes thinking and final reply tokens.")
        right.addRow("Max output &tokens", self.tokens)
        right.addRow("Repetition &penalty", self.repeat)
        right.addRow("Random s&eed", self.seed)
        right.addRow("Thinking token &limit", self.thinking_limit)
        right.addRow("Generation timeout (seconds)", self.timeout_seconds)

        switches = QHBoxLayout()
        settings_layout.addLayout(switches)
        self.stream = QCheckBox("Stream replies")
        self.stream.setChecked(True)
        switches.addWidget(self.stream)
        self.context = QCheckBox("Include previous turns")
        self.context.setChecked(True)
        switches.addWidget(self.context)
        switches.addStretch()
        if application is not None:
            self.save_generation = QPushButton("Save settings")
            self.save_generation.clicked.connect(self.save_settings)
            switches.addWidget(self.save_generation)
            self.save_model = QPushButton("Save model profile")
            self.save_model.clicked.connect(self.save_profile)
            switches.addWidget(self.save_model)

        workspace = QSplitter(Qt.Orientation.Horizontal)
        workspace.setChildrenCollapsible(False)
        layout.addWidget(workspace, 1)
        prompts = QWidget()
        prompt_layout = QVBoxLayout(prompts)
        prompt_layout.setContentsMargins(0, 0, 4, 0)
        workspace.addWidget(prompts)
        self.system = QPlainTextEdit(DEFAULT_SYSTEM)
        self.system.setAccessibleName("System prompt")
        self.user = QPlainTextEdit()
        self.user.setAccessibleName("User prompt")
        self.user.setPlaceholderText("Type a prompt…")
        system_header = QHBoxLayout()
        prompt_layout.addLayout(system_header)
        system_label = QLabel("&System prompt")
        system_label.setBuddy(self.system)
        system_header.addWidget(system_label, 1)
        self.load_prompt = QPushButton("Load file…")
        self.load_prompt.clicked.connect(self.choose_system_file)
        system_header.addWidget(self.load_prompt)
        self.reload_prompt = QPushButton("Reload file")
        self.reload_prompt.setEnabled(False)
        self.reload_prompt.clicked.connect(self.reload_system_file)
        system_header.addWidget(self.reload_prompt)
        prompt_layout.addWidget(self.system, 1)
        user_label = QLabel("&User prompt")
        user_label.setBuddy(self.user)
        prompt_layout.addWidget(user_label)
        prompt_layout.addWidget(self.user, 1)

        prompt_actions = QHBoxLayout()
        prompt_layout.addLayout(prompt_actions)
        self.send = QPushButton("Send")
        self.send.setToolTip("Send prompt (Ctrl+Enter)")
        self.send.clicked.connect(self.generate)
        prompt_actions.addWidget(self.send)
        self.clear_prompts = QPushButton("Clear prompts")
        self.clear_prompts.clicked.connect(self.reset_prompts)
        prompt_actions.addWidget(self.clear_prompts)
        prompt_actions.addStretch()
        self.shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        self.shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.shortcut.activated.connect(self.generate)

        transcript = QWidget()
        output_layout = QVBoxLayout(transcript)
        output_layout.setContentsMargins(4, 0, 0, 0)
        workspace.addWidget(transcript)
        self.output = QPlainTextEdit()
        self.output.setAccessibleName("Chat output")
        self.output.setReadOnly(True)
        self.output.document().setMaximumBlockCount(2500)
        self.thinking_output = QPlainTextEdit()
        self.thinking_output.setAccessibleName("Thinking text")
        self.thinking_output.setReadOnly(True)
        self.thinking_output.setPlaceholderText("Thinking text appears here when the model returns it.")
        output_tabs = QTabWidget()
        output_tabs.addTab(self.output, "Chat output")
        output_tabs.addTab(self.thinking_output, "Thinking")
        output_layout.addWidget(output_tabs, 1)
        output_actions = QHBoxLayout()
        output_layout.addLayout(output_actions)
        self.stop = QPushButton("Stop")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        self.clear = QPushButton("Clear chat")
        self.clear.clicked.connect(self.clear_chat)
        output_actions.addWidget(self.stop)
        output_actions.addWidget(self.clear)
        output_actions.addStretch()
        workspace.setSizes([445, 560])

        self.status = QLabel("Ready")
        self.status.setAccessibleName("Generation status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.destination = QLabel()
        self.destination.setTextFormat(Qt.TextFormat.PlainText)
        self.destination.setAccessibleName("Completion execution node")
        self.destination.hide()
        layout.addWidget(self.destination)
        self.budget = QLabel()
        self.budget.setAccessibleName("Last request token budget")
        self.budget.setTextFormat(Qt.TextFormat.PlainText)
        self.budget.setWordWrap(True)
        layout.addWidget(self.budget)
        self.settings_fields = settings
        if application is not None:
            self.model.currentIndexChanged.connect(self.load_settings)
            self.discovery = QTimer(self, interval=1000)
            self.discovery.timeout.connect(self.refresh_catalogue)
            self.refresh_profiles()
            self.refresh_catalogue()
        self.user.setFocus()

    def choose_system_file(self):
        current = self.system_file or DEFAULT_PROMPT_FILE
        path, _ = QFileDialog.getOpenFileName(self, "Load system prompt", str(current),
                                              "Markdown and text (*.md *.txt);;All files (*)")
        if path:
            self.load_system_file(Path(path))

    def load_system_file(self, path):
        try:
            prompt = read_system_file(path)
        except VoiceError as exc:
            self.status.setText(str(exc))
            return
        self.system.setPlainText(prompt)
        self.system_file = path
        self.reload_prompt.setEnabled(True)
        self.reload_prompt.setToolTip(str(path))
        self.status.setText(f"Loaded {path.name}.")

    def reload_system_file(self):
        if self.system_file is not None:
            self.load_system_file(self.system_file)

    def showEvent(self, event):
        if self.application is not None:
            self.refresh_catalogue()
            self.discovery.start()
        super().showEvent(event)

    def hideEvent(self, event):
        if self.application is not None:
            self.discovery.stop()
        super().hideEvent(event)

    @property
    def route_target(self):
        return self.application.placement.routes["completion"]

    def refresh_catalogue(self):
        if self.job is not None:
            return
        target = self.route_target
        offers, notice = self.application.completion_models(target)
        snapshot = target, offers, notice
        if snapshot == self.catalogue:
            return
        labels = dict(self.application.completion_routes())
        label = labels.get(LOCAL if target == self.application.placement.identity.ident else target,
                           "Saved destination unavailable")
        self.route_label.setText(f"{label} · set in Routing")
        same_target = self.catalogue is not None and target == self.catalogue[0]
        previous = self.model.currentData() if same_target else None
        preferred = previous if previous in offers else self.application.completion_preferences.last.get(target)
        self.catalogue = snapshot
        with QSignalBlocker(self.model):
            self.model.clear()
            for offer in offers:
                self.model.addItem(f"{offer.model} · {offer.backend.upper()}", offer)
            index = offers.index(preferred) if preferred in offers else -1
            self.model.setCurrentIndex(index if index >= 0 else 0 if offers else -1)
        if self.model.currentData() != previous:
            self.load_settings()
        self.status.setText(notice or self.application.completion_preferences.error or "Ready")
        selected = self.saved_profiles.currentData()
        if selected is not None and self.local_profiles[selected].local()[0] != self.model.currentData():
            self.load_profile()
        self.update_controls(self.busy)

    def generation_settings(self):
        return GenerationSettings(temperature=self.temperature.sampling_value(), max_tokens=self.tokens.value(),
                                  top_p=self.top_p.sampling_value(), top_k=self.top_k.value(),
                                  repeat_penalty=self.repeat.sampling_value(), seed=self.seed.value(),
                                  thinking=self.thinking_mode.currentData(), thinking_limit=self.thinking_limit.value(),
                                  stream=self.stream.isChecked(), prompt_limit=self.prompt_limit.value(),
                                  timeout_seconds=self.timeout_seconds.value())

    def load_settings(self):
        offer = self.model.currentData()
        if offer is None:
            return
        values = self.application.completion_preferences.for_model(self.route_target, offer)
        self.set_generation(values)

    def set_generation(self, values):
        for field, value in ((self.temperature, values.temperature), (self.tokens, values.max_tokens),
                             (self.top_p, values.top_p), (self.top_k, values.top_k),
                             (self.repeat, values.repeat_penalty), (self.seed, values.seed),
                             (self.thinking_limit, values.thinking_limit), (self.prompt_limit, values.prompt_limit),
                             (self.timeout_seconds, values.timeout_seconds)):
            if isinstance(field, SamplingField):
                field.load(value)
            else:
                field.setValue(value)
        self.thinking_mode.setCurrentIndex(self.thinking_mode.findData(values.thinking))
        self.stream.setChecked(values.stream)

    def refresh_profiles(self, selected=None):
        self.local_profiles = {ident: row for ident, row in self.application.sessions.models().items()
                               if row.provider == "local"}
        with QSignalBlocker(self.saved_profiles):
            self.saved_profiles.clear()
            self.saved_profiles.addItem("New local model profile", None)
            for ident, row in self.local_profiles.items():
                self.saved_profiles.addItem(row.name, ident)
            self.saved_profiles.setCurrentIndex(max(0, self.saved_profiles.findData(selected)))

    def load_profile(self, *_):
        profile = self.local_profiles.get(self.saved_profiles.currentData())
        self.profile_name.setText(profile.name if profile else "")
        if profile is None:
            if self.model.currentIndex() == -1 and self.model.count():
                self.model.setCurrentIndex(0)
            self.load_settings()
        else:
            offer, generation = profile.local()
            index = self.model.findData(offer)
            self.model.setCurrentIndex(index)
            self.set_generation(generation)
            if index == -1:
                self.status.setText("This profile’s model is unavailable on the selected route.")
        self.update_controls(self.busy)

    def save_profile(self):
        try:
            profile = ModelProfile.with_local(self.profile_name.text().strip(), self.model.currentData(),
                                              self.generation_settings())
            ident = self.application.save_model_profile(profile, self.saved_profiles.currentData())
            self.refresh_profiles(ident)
            self.status.setText(f"Saved {profile.name}.")
        except (VoiceError, DatabaseError) as exc:
            report_error(self.status, exc)

    def save_settings(self):
        try:
            self.application.save_completion_settings(self.route_target, self.model.currentData(),
                                                      self.generation_settings())
        except (OSError, VoiceError) as exc:
            self.status.setText(str(exc) if isinstance(exc, VoiceError) else "Could not save completion settings.")
        else:
            self.status.setText("Saved for this destination and model.")

    def update_controls(self, busy):
        self.busy = busy
        available = self.application is None or self.model.currentData() is not None
        self.send.setEnabled(available and not busy and self.job is None)
        self.settings_fields.setEnabled(not busy and self.job is None)
        if self.application is not None:
            self.save_generation.setEnabled(available and not busy)
            self.save_model.setEnabled(available and not busy)

    def notification(self, kind, values):
        if self.job is None:
            return
        if kind == "completion_finished":
            ident, note, result = values
            if ident == self.job.id:
                self.job = None
                self.finish_display(note, result)
        elif kind.startswith("completion_"):
            self.show_update(kind.removeprefix("completion_"), values[0])
        elif kind == "stage" and not self.job.stop.is_set():
            self.status.setText(values[0])

    def generate(self):
        if self.job is not None or self.closing or self.busy:
            return
        prompt = self.user.toPlainText().strip()
        try:
            request = CompletionRequest(prompt, self.system.toPlainText(), self.generation_settings())
            if self.application is None:
                endpoint = self.endpoint.text().strip()
                loopback_endpoint(endpoint)
                model = self.model.currentText().strip()
                request = self.conversation.prepare((endpoint, model), request, self.context.isChecked())
                self.job = Generation(endpoint, model, request, self)
                self.history_key = (endpoint, model), self.conversation.revision
                self.job.update.connect(self.show_update)
                self.job.finished.connect(self.finish)
            else:
                offer = self.model.currentData()
                self.job = self.application.start_completion(self.route_target, offer, request,
                                                             include_history=self.context.isChecked())
                model = offer.model
        except (ValueError, VoiceError) as exc:
            self.status.setText(str(exc))
            return

        separator = "" if self.output.document().isEmpty() else "\n\n"
        self.append_text(f"{separator}You\n{prompt}\n\n{model}\n")
        self.thinking_output.clear()
        self.budget.clear()
        self.destination.clear()
        self.destination.hide()
        self.status.setText("Checking model and prompt…")
        self.send.setEnabled(False)
        self.settings_fields.setEnabled(False)
        self.stop.setEnabled(True)
        if self.application is None:
            self.job.start()

    def append_text(self, text, editor=None):
        editor = self.output if editor is None else editor
        cursor = QTextCursor(editor.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        follow = editor.verticalScrollBar().value() == editor.verticalScrollBar().maximum()
        cursor.insertText(text)
        if follow:
            editor.setTextCursor(cursor)
            editor.ensureCursorVisible()

    def append_reply(self, text):
        if self.job is not None and not self.clearing:
            self.append_text(text)

    def append_thinking(self, text):
        if self.job is not None and not self.clearing:
            self.append_text(text, self.thinking_output)

    def show_budget(self, text):
        if self.job is not None and not self.job.stop.is_set():
            self.budget.setText(text)
            self.status.setText("Waiting for the selected model…")

    def show_receiving(self):
        if self.job is not None and not self.job.stop.is_set():
            self.status.setText("Receiving reply…")

    def show_update(self, kind, text):
        if self.job is None or self.job.stop.is_set() or self.clearing:
            return
        if kind == "text":
            self.append_reply(text)
        elif kind == "thinking":
            self.append_thinking(text)
        elif kind == "budget":
            self.show_budget(text)
        elif kind == "first":
            self.show_receiving()
        elif kind == "stage":
            self.status.setText(text)
        elif kind == "destination":
            self.destination.setText(text)
            self.destination.show()

    def cancel(self):
        if self.job is not None:
            if self.application is None:
                self.job.stop.set()
            else:
                self.application.stop_completion()
            self.stop.setEnabled(False)
            self.status.setText("Stopping…")

    def clear_chat(self):
        self.clearing = self.job is not None
        if self.application is None:
            self.conversation.clear()
            self.cancel()
        else:
            self.application.clear_completion()
        self.output.clear()
        self.thinking_output.clear()
        self.budget.clear()
        self.destination.hide()
        if self.clearing:
            self.stop.setEnabled(False)
            self.status.setText("Stopping…")
        else:
            self.status.setText("Chat cleared.")

    def reset_prompts(self):
        self.system.clear()
        self.user.clear()
        self.user.setFocus()

    def finish(self):
        job, self.job = self.job, None
        result = None if job.stop.is_set() else job.result
        if result is not None and not self.clearing:
            self.conversation.remember(*self.history_key, job.request.prompt, result)
        self.finish_display("Stopped." if job.stop.is_set() else job.note, result)
        job.deleteLater()
        if self.closing:
            self.close()

    def finish_display(self, note, result):
        if self.clearing:
            self.status.setText("Chat cleared.")
        else:
            if result is None and note:
                self.append_text(f"\n[{note}]")
            self.status.setText(note)
        self.clearing = False
        self.update_controls(self.busy)
        self.stop.setEnabled(False)

    def closeEvent(self, event):
        if self.job is not None:
            self.closing = True
            self.cancel()
            event.ignore()
        else:
            event.accept()


def main(model_ids=()):
    app = QApplication(sys.argv[:1])
    font = app.font()
    font.setPointSize(11)
    app.setFont(font)
    window = Playground(model_ids)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
