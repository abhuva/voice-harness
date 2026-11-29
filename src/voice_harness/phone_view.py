"""Show pairing information and edit the saved phone playback destination."""

from socket import gethostname

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QPushButton, QWidget

from .contracts import VoiceError


class PhoneControls(QWidget):
    def __init__(self, application, origin, pairing, *, show_receiver):
        super().__init__()
        self.application = application
        self.origin = origin
        self.pairing = pairing
        form = QFormLayout(self)
        self.pin = QLineEdit(pairing.pin)
        self.pin.setMaxLength(8)
        self.pin.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly)
        font = self.pin.font()
        font.setPointSize(24)
        self.pin.setFont(font)
        form.addRow("Pairing &PIN", self.pin)
        save_pin = QPushButton("Set pairing PIN")
        form.addRow(save_pin)
        self.notice = QLabel("Use 4 to 8 digits.")
        self.notice.setAccessibleName("Pairing PIN status")
        form.addRow(self.notice)
        self.link = QLineEdit(f"{origin}/#code={pairing.pin}")
        self.link.setReadOnly(True)
        form.addRow("Phone pairing &link", self.link)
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

        self.pin.textEdited.connect(lambda _: self.notice.setText("Click Set pairing PIN to apply."))
        self.pin.returnPressed.connect(self.save_pin)
        save_pin.clicked.connect(self.save_pin)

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

    def save_pin(self):
        try:
            self.pairing.set_pin(self.pin.text().strip())
        except VoiceError as exc:
            self.notice.setText(str(exc))
            return
        self.pin.setText(self.pairing.pin)
        self.link.setText(f"{self.origin}/#code={self.pairing.pin}")
        self.notice.setText("Pairing PIN set.")
