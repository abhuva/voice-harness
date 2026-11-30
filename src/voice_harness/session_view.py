"""Desktop session selection, transcript paging and profile editing."""

from sqlite3 import Error as DatabaseError

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                            QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from .contracts import VoiceError
from .session_store import PromptProfile


def plain(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def report_error(label, error):
    label.setText(str(error) if isinstance(error, VoiceError) else "Could not access the local session database.")
    label.show()


def button(text, action):
    widget = QPushButton(text)
    widget.clicked.connect(action)
    return widget


class SessionControls(QWidget):
    def __init__(self, application, transcript):
        super().__init__()
        self.application = application
        self.transcript = transcript
        self.current = None
        self.before = None
        self.at_latest = True
        self.has_reply = False
        self.busy = False
        self.picker = QComboBox()
        self.picker.setAccessibleName("Saved sessions")
        self.picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.picker.setMinimumContentsLength(16)
        self.picker.currentIndexChanged.connect(self.select)
        self.new = button("New session", lambda: self.configure(True))
        self.change = button("Change profile", lambda: self.configure(False))
        self.prompts = button("Prompt profiles", self.edit_prompts)
        self.active_config = plain()
        self.active_config.setAccessibleName("Active session model and prompt")
        self.note = plain()
        self.note.setAccessibleName("Session status")
        self.older = button("Older messages", self.load_older)
        self.latest = button("Latest messages", self.refresh_transcript)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        row = QHBoxLayout()
        row.addWidget(self.picker, 1)
        for control in (self.new, self.change, self.prompts):
            row.addWidget(control)
        layout.addLayout(row)
        pages = QHBoxLayout()
        pages.addWidget(self.active_config, 1)
        pages.addWidget(self.older)
        pages.addWidget(self.latest)
        layout.addLayout(pages)
        self.note.hide()
        layout.addWidget(self.note)

        self.composer = QWidget()
        composer = QHBoxLayout(self.composer)
        composer.setContentsMargins(0, 0, 0, 0)
        self.text = QPlainTextEdit()
        self.text.setAccessibleName("Type a session message")
        self.text.setPlaceholderText("Type a message")
        self.text.setFixedHeight(44)
        self.send = button("&Send", self.send_message)
        self.play = button("Play last reply", self.play_reply)
        composer.addWidget(self.text, 1)
        composer.addWidget(self.send)
        composer.addWidget(self.play)
        self.refresh()

    def refresh(self):
        try:
            selected = self.application.sessions.get()
            rows = self.application.sessions.list(limit=-1)
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)
            return
        self.current = selected
        with QSignalBlocker(self.picker):
            self.picker.clear()
            for session in rows:
                self.picker.addItem(session.title, session.id)
            self.picker.setCurrentIndex(self.picker.findData(selected.id))
        suffix = (" · Uses the Kindroid persona’s existing conversation"
                  if selected.config.model.provider == "kindroid" else "")
        self.active_config.setText(selected.config.label + suffix)
        self.refresh_transcript()

    def select(self, _index):
        ident = self.picker.currentData()
        if ident is None or (self.current is not None and ident == self.current.id):
            return
        try:
            self.application.select_session(ident)
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)
        else:
            self.text.clear()
            self.note.hide()
        self.refresh()

    def refresh_transcript(self):
        self.show_page(None)

    def update_saved(self):
        if not self.at_latest or self.current is None:
            return
        try:
            messages, self.before = self.application.sessions.transcript(self.current.id, limit=50)
            self.has_reply = bool(self.application.sessions.latest_reply(self.current.id))
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)
            return
        for message in messages:
            self.put(message)
        self.enable(self.busy)

    def load_older(self):
        if self.before is not None:
            self.show_page(self.before)

    def show_page(self, before):
        if self.current is None:
            return
        try:
            messages, previous = self.application.sessions.transcript(self.current.id, limit=50, before=before)
            self.has_reply = bool(self.application.sessions.latest_reply(self.current.id))
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)
            return
        self.transcript.clear()
        self.at_latest, self.before = before is None, previous
        for message in messages:
            self.put(message)
        if not self.at_latest:
            self.transcript.verticalScrollBar().setValue(0)
        self.enable(self.busy)

    def put(self, message):
        self.transcript.put(message.id, message.speaker, message.origin, message.body, message.status)

    def enable(self, busy):
        self.busy = busy
        for widget in (self.picker, self.new, self.change, self.prompts, self.text, self.send):
            widget.setEnabled(not busy)
        self.send.setEnabled(not busy and self.current is not None)
        self.play.setEnabled(not busy and self.has_reply)
        self.older.setEnabled(not busy and self.before is not None)
        self.older.setVisible(self.before is not None)
        self.latest.setEnabled(not self.at_latest)
        self.latest.setVisible(not self.at_latest)

    def send_message(self):
        try:
            self.application.send_session_text(self.current.id, self.text.toPlainText())
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)
        else:
            if not self.at_latest:
                self.refresh_transcript()
            self.text.clear()
            self.note.hide()

    def play_reply(self):
        try:
            self.application.play_session_reply(self.current.id)
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)

    def configure(self, creating):
        try:
            dialog = ConfigureSession(self.application, None if creating else self.current, self)
            if dialog.exec():
                self.refresh()
                self.note.hide()
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)

    def edit_prompts(self):
        try:
            PromptEditor(self.application, self).exec()
        except (VoiceError, DatabaseError) as exc:
            report_error(self.note, exc)


class ConfigureSession(QDialog):
    def __init__(self, application, session, parent):
        super().__init__(parent)
        self.application, self.session = application, session
        self.setWindowTitle("New session" if session is None else "Change session profile")
        form = QFormLayout(self)
        self.title = QLineEdit()
        if session is None:
            form.addRow("Session name", self.title)
        self.choice = QComboBox()
        self.models = application.sessions.models()
        self.prompts = application.sessions.prompts()
        for ident, profile in self.models.items():
            self.choice.addItem(f"{profile.name} ({'Local' if profile.provider == 'local' else 'Cloud'})", (ident, None))
        for ident, profile in self.prompts.items():
            self.choice.addItem(f"{profile.name} · System prompt", (None, ident))
        if session is not None:
            config = session.config
            selection = (None, config.prompt_id) if config.prompt_id else (config.model_id, None)
            current = self.choice.findData(selection)
            if current != -1:
                self.choice.setCurrentIndex(current)
        form.addRow("Profile", self.choice)
        self.notice = plain()
        form.addRow(self.notice)
        self.choice.currentIndexChanged.connect(self.show_notice)
        self.show_notice()
        self.error = plain()
        form.addRow(self.error)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(self.save)
        actions.rejected.connect(self.reject)
        form.addRow(actions)

    def show_notice(self, *_):
        model, prompt = self.choice.currentData()
        profile = self.models[model or self.prompts[prompt].model_id]
        if profile.provider == "kindroid":
            text = "Kindroid continues the provider-side persona’s conversation across sessions using that identity."
        elif profile.provider == "chat_api":
            text = "Sending a message with this cloud profile shares recent completed session turns with its endpoint."
        else:
            text = "The selected local model runs on an eligible node from Network → Routing."
        self.notice.setText(text)

    def save(self):
        model, prompt = self.choice.currentData()
        try:
            self.application.configure_session(title=self.title.text().strip(),
                                               ident=self.session.id if self.session else None,
                                               model_id=model, prompt_id=prompt)
        except (VoiceError, DatabaseError) as exc:
            report_error(self.error, exc)
        else:
            self.accept()


class PromptEditor(QDialog):
    def __init__(self, application, parent):
        super().__init__(parent)
        self.setWindowTitle("Prompt profiles")
        self.application = application
        form = QFormLayout(self)
        self.saved = QComboBox()
        form.addRow("Saved profile", self.saved)
        self.name = QLineEdit()
        form.addRow("Profile name", self.name)
        self.model = QComboBox()
        for ident, profile in application.sessions.models().items():
            self.model.addItem(profile.name, ident)
        form.addRow("Model profile", self.model)
        self.prompt = QPlainTextEdit()
        self.prompt.setAccessibleName("System prompt")
        form.addRow("System prompt", self.prompt)
        self.error = plain()
        form.addRow(self.error)
        actions = QHBoxLayout()
        actions.addWidget(button("Save profile", self.save))
        actions.addWidget(button("Done", self.accept))
        form.addRow(actions)
        self.saved.currentIndexChanged.connect(self.load)
        self.refresh()

    def refresh(self, editing=None):
        self.profiles = self.application.sessions.prompts()
        with QSignalBlocker(self.saved):
            self.saved.clear()
            self.saved.addItem("New prompt profile", None)
            for ident, profile in self.profiles.items():
                self.saved.addItem(profile.name, ident)
            self.saved.setCurrentIndex(max(0, self.saved.findData(editing)))
        self.load()

    def load(self, *_):
        profile = self.profiles.get(self.saved.currentData())
        self.name.setText(profile.name if profile else "")
        self.model.setCurrentIndex(self.model.findData(profile.model_id) if profile else 0)
        self.prompt.setPlainText(profile.prompt if profile else "")

    def save(self):
        try:
            profile = PromptProfile(self.name.text().strip(), self.model.currentData(), self.prompt.toPlainText())
            ident = self.application.save_prompt_profile(profile, self.saved.currentData())
            self.refresh(ident)
            self.error.setText("Saved. Apply the profile in Sessions to use it.")
        except (VoiceError, DatabaseError) as exc:
            report_error(self.error, exc)
