"""Desktop settings for the Kindroid and compatible cloud model adapters."""

from sqlite3 import Error as DatabaseError

from PyQt6.QtCore import QSignalBlocker, pyqtSignal
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                            QLineEdit, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from .contracts import VoiceError
from .llm import LlmProfile
from .session_profiles import DEFAULT_KINDROID, ModelProfile
from .session_view import button, plain, report_error


class CloudModelControls(QWidget):
    test_session = pyqtSignal()

    def __init__(self, application):
        super().__init__()
        self.application = application
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.saved = QComboBox()
        self.saved.currentIndexChanged.connect(self.load)
        picker = QHBoxLayout()
        picker.addWidget(self.saved, 1)
        picker.addWidget(button("New profile", lambda: self.saved.setCurrentIndex(0)))
        form.addRow("Saved cloud profile", picker)
        self.name = QLineEdit()
        form.addRow("Profile name", self.name)
        self.provider = QComboBox()
        self.provider.addItem("OpenRouter / compatible API", "chat_api")
        self.provider.addItem("Kindroid", "kindroid")
        form.addRow("Provider", self.provider)
        pages = QStackedWidget()
        self.provider.currentIndexChanged.connect(pages.setCurrentIndex)
        form.addRow(pages)

        api = QWidget()
        options = QFormLayout(api)
        self.endpoint = QLineEdit()
        self.model = QLineEdit()
        self.key = QLineEdit()
        self.stream = QCheckBox("Stream replies")
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0, 2)
        self.temperature.setSingleStep(0.1)
        self.tokens = QSpinBox()
        self.tokens.setRange(1, 8192)
        options.addRow("Chat completions URL", self.endpoint)
        options.addRow("Model ID", self.model)
        options.addRow("API key variable", self.key)
        options.addRow(self.stream)
        options.addRow("Temperature", self.temperature)
        options.addRow("Reply token limit", self.tokens)
        pages.addWidget(api)

        kindroid = QWidget()
        options = QFormLayout(kindroid)
        self.kin_key = QLineEdit()
        self.kin_id = QLineEdit()
        options.addRow("API key variable", self.kin_key)
        options.addRow("AI ID variable", self.kin_id)
        options.addRow(plain("Calls use the conversation and persona associated with this Kindroid AI ID."))
        pages.addWidget(kindroid)

        self.status = plain("Enter variable names from the host’s .env file.")
        actions = QHBoxLayout()
        actions.addWidget(button("Save cloud profile", self.save))
        self.test = button("Test in a new session", self.start_test)
        actions.addWidget(self.test)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addWidget(self.status)
        layout.addStretch()
        self.refresh()

    def refresh(self, ident=None):
        self.profiles = {key: row for key, row in self.application.sessions.models().items() if row.provider != "local"}
        with QSignalBlocker(self.saved):
            self.saved.clear()
            self.saved.addItem("New cloud profile", None)
            for key, row in self.profiles.items():
                self.saved.addItem(row.name, key)
            self.saved.setCurrentIndex(max(0, self.saved.findData(ident)))
        self.load()

    def load(self, *_):
        profile = self.profiles.get(self.saved.currentData())
        self.provider.setEnabled(profile is None)
        self.test.setEnabled(profile is not None)
        self.provider.setCurrentIndex(1 if profile and profile.provider == "kindroid" else 0)
        self.name.setText(profile.name if profile else "")
        api = profile.api() if profile and profile.provider == "chat_api" else LlmProfile()
        self.endpoint.setText(api.endpoint)
        self.model.setText(api.model)
        self.key.setText(api.credential)
        self.stream.setChecked(api.stream)
        self.temperature.setValue(api.temperature)
        self.tokens.setValue(api.max_tokens)
        kin = profile if profile and profile.provider == "kindroid" else DEFAULT_KINDROID
        self.kin_key.setText(kin.settings["key"])
        self.kin_id.setText(kin.settings["ai_id"])

    def save(self):
        try:
            name = self.name.text().strip()
            if self.provider.currentData() == "kindroid":
                profile = ModelProfile(name, "kindroid", {"key": self.kin_key.text().strip(),
                                                         "ai_id": self.kin_id.text().strip()})
            else:
                profile = ModelProfile.with_api(LlmProfile(
                    name=name, endpoint=self.endpoint.text().strip(), model=self.model.text().strip(),
                    stream=self.stream.isChecked(), temperature=self.temperature.value(),
                    max_tokens=self.tokens.value(), credential=self.key.text().strip()))
            ident = self.application.save_model_profile(profile, self.saved.currentData())
            self.refresh(ident)
            self.status.setText(f"Saved {name}.")
        except (VoiceError, DatabaseError) as exc:
            report_error(self.status, exc)

    def start_test(self):
        ident = self.saved.currentData()
        if ident is None:
            return
        try:
            self.application.configure_session(title="Cloud model test", model_id=ident)
        except (VoiceError, DatabaseError) as exc:
            report_error(self.status, exc)
        else:
            self.test_session.emit()
