"""Phone gateway settings rendered from the running host's snapshot."""

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget


class PhoneControls(QWidget):
    save_requested = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        self.availability = QLabel("Waiting for the local harness.")
        layout.addWidget(self.availability)
        self.form = QWidget()
        form = QFormLayout(self.form)
        self.link = QLineEdit(readOnly=True)
        self.receiver = QLineEdit(readOnly=True)
        self.link.setPlaceholderText("Available when the phone gateway is running")
        self.receiver.setPlaceholderText("Available when the phone gateway is running")
        form.addRow("&Phone link", self.link)
        form.addRow("Playback &receiver link", self.receiver)
        self.output = QComboBox()
        form.addRow("Play phone call &replies on", self.output)
        self.save = QPushButton("Save playback destination")
        self.save.clicked.connect(lambda: self.save_requested.emit(self.output.currentData()))
        form.addRow(self.save)
        self.notice = QLabel("Applies to the next phone call.")
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        form.addRow(self.notice)
        layout.addWidget(self.form)
        self.receivers = QWidget()
        receiver_form = QFormLayout(self.receivers)
        self.receiver_host = QComboBox()
        receiver_form.addRow("Playback receiver &host", self.receiver_host)
        self.open_receiver = QPushButton("Open playback receiver")
        self.open_receiver.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.receiver_host.currentData())))
        receiver_form.addRow(self.open_receiver)
        layout.addWidget(self.receivers)
        layout.addStretch()
        self.form.hide()
        self.receivers.hide()
        self.saved = None
        self.destinations = None
        self.endpoints = None

    def render(self, phone):
        origin = phone["origin"]
        self.availability.setText("Phone gateway is disabled. Start the harness with -Phone to use the phone link."
                                  if not origin else
                                  "Private Tailscale Serve access" if origin.startswith("https://")
                                  else "Phone gateway is available on this PC.")
        endpoints = phone["endpoints"]
        self.receivers.setVisible(bool(endpoints))
        if self.endpoints != endpoints:
            selected = self.receiver_host.currentData()
            self.receiver_host.clear()
            for label, url in endpoints:
                self.receiver_host.addItem(label, url)
            self.receiver_host.setCurrentIndex(max(0, self.receiver_host.findData(selected)))
            self.endpoints = endpoints
        self.form.show()
        self.link.setText(origin + "/" if origin else "")
        self.receiver.setText(origin + "/listen" if origin else "")
        saved, destinations = phone["saved"], phone["destinations"]
        if self.saved != saved or self.destinations != destinations:
            preferred = self.output.currentData() if self.saved == saved else saved
            self.output.clear()
            for label, value in destinations:
                self.output.addItem(label, value)
            index = self.output.findData(preferred)
            self.output.setCurrentIndex(index if index >= 0 else self.output.findData(saved))
        self.saved, self.destinations = saved, destinations
        if phone["error"]:
            self.notice.setText(phone["error"])
