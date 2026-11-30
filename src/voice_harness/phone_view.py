"""Show phone and receiver links and edit the saved playback destination."""

from socket import gethostname

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QPushButton, QWidget

from .contracts import VoiceError


class PhoneControls(QWidget):
    def __init__(self, application, origin, *, show_receiver):
        super().__init__()
        self.application = application
        form = QFormLayout(self)
        self.link = QLineEdit(f"{origin}/")
        self.link.setReadOnly(True)
        form.addRow("Phone &link", self.link)
        form.addRow("Access", QLabel("Tailscale Serve" if origin.startswith("https://") else "This PC only"))
        form.addRow("Microphone", QLabel("Phone browser"))
        form.addRow("Processing", QLabel(f"{gethostname()} (this PC)"))
        if show_receiver:
            receiver_link = QLineEdit(f"{origin}/listen")
            receiver_link.setReadOnly(True)
            form.addRow("Playback receiver &link", receiver_link)
            open_receiver = QPushButton("Open playback receiver")
            open_receiver.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(receiver_link.text())))
            form.addRow(open_receiver)

        self.output = QComboBox()
        self.output_status = QLabel(application.phone_output_error or "Applies to the next phone call.")
        self.output_status.setAccessibleName("Phone playback status")
        form.addRow("Play phone call &replies on", self.output)
        form.addRow(self.output_status)
        self.refresh_outputs()
        self.output.currentIndexChanged.connect(self.save_output)
        if show_receiver:
            refresh = QTimer(self, interval=1000)
            refresh.timeout.connect(self.refresh_outputs)
            refresh.start()

    def refresh_outputs(self):
        output = self.output
        saved = self.application.phone_output
        items = [("Smartphone", "phone"), ("Work PC default audio output", "desktop")]
        for receiver in self.application.phone_destinations():
            label = f"{receiver.name} ({receiver.address})" if receiver.address else receiver.name
            items.append((label, f"receiver:{receiver.ident}"))
        if not any(value == saved for _, value in items):
            items.append(("Saved playback receiver disconnected", saved))
        if items == [(output.itemText(i), output.itemData(i)) for i in range(output.count())]:
            return
        previous = output.blockSignals(True)
        output.clear()
        for label, value in items:
            output.addItem(label, value)
        output.setCurrentIndex(output.findData(saved))
        output.blockSignals(previous)

    def save_output(self, _index):
        try:
            self.application.save_phone_output(self.output.currentData())
        except (OSError, VoiceError):
            previous = self.output.blockSignals(True)
            self.output.setCurrentIndex(self.output.findData(self.application.phone_output))
            self.output.blockSignals(previous)
            self.output_status.setText("Could not save the phone playback destination.")
        else:
            self.output_status.setText("Saved for the next phone call.")
