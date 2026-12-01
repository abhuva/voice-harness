"""Hermes chat and run controls, separate from desktop voice sessions."""

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget,
)

from .contracts import VoiceError
from .hermes_run import HermesRun


class HermesChat(QWidget):
    def __init__(self, settings):
        super().__init__()
        self.runtime = HermesRun(settings)
        self.path = self.runtime.path
        self.poll = self.runtime.poll

        layout = QVBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        self.history = QPlainTextEdit(readOnly=True, accessibleName="Hermes chat history")
        self.history_key = None
        self.activity = QPlainTextEdit(readOnly=True, accessibleName="Hermes run activity")
        self.activity.setMaximumBlockCount(100)
        for title, field in (("Chat history", self.history), ("Run activity", self.activity)):
            pane = QWidget()
            column = QVBoxLayout(pane)
            column.setContentsMargins(0, 0, 0, 0)
            column.addWidget(QLabel(title))
            column.addWidget(field)
            split.addWidget(pane)
        split.setSizes([600, 350])
        layout.addWidget(split, 1)
        self.status = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True, accessibleName="Hermes run status")
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.prompt = QLineEdit(placeholderText="Message Hermes", accessibleName="Message Hermes")
        self.prompt.setMaxLength(12000)
        row.addWidget(self.prompt, 1)
        self.send = QPushButton("Send")
        self.stop = QPushButton("Stop run")
        self.check = QPushButton("Check run")
        self.acknowledge = QPushButton("I checked Hermes")
        for button, action in ((self.send, self.submit), (self.stop, self.stop_run),
                               (self.check, self.check_run), (self.acknowledge, self.acknowledge_run)):
            row.addWidget(button)
            button.clicked.connect(action)
        layout.addLayout(row)
        self.prompt.returnPressed.connect(self.submit)
        self.prompt.textChanged.connect(self.update_controls)

        self.settings_page = QWidget()
        form = QFormLayout(self.settings_page)
        self.endpoint = QLineEdit()
        form.addRow("&API origin", self.endpoint)
        help_text = QLabel("Use the local Hermes launcher, or set HERMES_API_KEY in the Voice Harness "
                           "local .env for a separately configured server.",
                           wordWrap=True)
        form.addRow(help_text)
        self.save_button = QPushButton("Save settings")
        self.save_button.clicked.connect(self.save_settings)
        self.test_button = QPushButton("Test connection")
        self.test_button.clicked.connect(self.test_connection)
        buttons = QHBoxLayout()
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.test_button)
        buttons.addStretch()
        form.addRow(buttons)
        self.settings_status = QLabel(textFormat=Qt.TextFormat.PlainText, wordWrap=True)
        form.addRow(self.settings_status)
        self.endpoint.setText(self.runtime.origin)
        self.repaint_timer = QTimer(self, interval=40)
        self.repaint_timer.timeout.connect(self.render)
        self.repaint_timer.start()
        self.render()

    @property
    def origin(self):
        return self.runtime.origin

    @origin.setter
    def origin(self, value):
        self.runtime.origin = value

    @property
    def run_id(self):
        return self.runtime.run_id

    def connection_key(self):
        return self.runtime.connection_key()

    def apply(self, operation, *args, settings=False):
        try:
            operation(*args)
        except VoiceError as exc:
            if settings:
                self.runtime.connection_status = str(exc)
            else:
                self.runtime.status = str(exc)
            self.render()
            return False
        self.render()
        return True

    def save_settings(self):
        if self.apply(self.runtime.save, self.endpoint.text(), settings=True):
            self.endpoint.setText(self.origin)

    def test_connection(self):
        self.apply(self.runtime.test, settings=True)

    def submit(self):
        if self.send.isEnabled() and self.apply(self.runtime.send, self.prompt.text()):
            self.prompt.clear()

    def stop_run(self):
        self.apply(self.runtime.cancel)

    def check_run(self):
        self.apply(self.runtime.check)

    def acknowledge_run(self):
        self.apply(self.runtime.acknowledge_run)

    def update_controls(self):
        data = self.runtime
        editable = not data.closed and not data.store_error and data.pending is None
        self.send.setEnabled(editable and bool(self.prompt.text().strip()))
        self.check.setEnabled(bool(data.run_id) and not data.busy)
        self.stop.setEnabled(bool(data.run_id) and not data.busy)
        self.acknowledge.setVisible(data.acknowledge)
        self.endpoint.setEnabled(editable)
        self.save_button.setEnabled(editable)
        self.test_button.setEnabled(not data.testing)

    def render(self):
        data = self.runtime
        data.refresh()
        latest = data.turns[-1] if data.turns else {}
        status = latest.get("status")
        shown_status = "" if status in {"completed", "pending"} else status
        key = len(data.turns), latest.get("prompt"), latest.get("reply", ""), shown_status
        if self.history_key != key:
            self.history_key = key
            lines = []
            for turn in data.turns:
                lines.append("You\n" + turn["prompt"])
                if turn.get("reply"):
                    lines.append("Hermes\n" + turn["reply"])
                if turn["status"] not in {"completed", "pending"}:
                    lines.append("System \u00b7 " + turn["status"].capitalize())
            history = "\n\n".join(lines)
            self.history.setPlainText(history)
            self.history.verticalScrollBar().setValue(self.history.verticalScrollBar().maximum())
        activity = "\n".join(data.activity)
        if self.activity.toPlainText() != activity:
            self.activity.setPlainText(activity)
            self.activity.verticalScrollBar().setValue(self.activity.verticalScrollBar().maximum())
        self.status.setText(data.status)
        self.settings_status.setText(data.connection_status)
        self.update_controls()

    def close_monitoring(self):
        self.repaint_timer.stop()
        self.runtime.close()
