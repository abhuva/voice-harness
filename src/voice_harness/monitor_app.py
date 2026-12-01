"""Standalone Qt client for the Voice Harness Monitor."""

import argparse
from pathlib import Path
import sys

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QLabel, QTabWidget, QVBoxLayout, QWidget

from .monitor_ipc import MonitorClient
from .monitor_diagnostics import Diagnostics
from .nodes import NodesPanel
from .phone_view import PhoneControls
from .routing_view import RoutingControls
from .timeline_view import ActivityLog, Timeline


class MonitorWindow(QWidget):
    def __init__(self, root):
        super().__init__()
        self.setWindowTitle("Voice Harness Monitor")
        self.resize(1200, 720)
        layout = QVBoxLayout(self)
        self.status = QLabel("Connecting to the local harness…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setAccessibleName("Monitor connection status")
        layout.addWidget(self.status)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.nodes = NodesPanel()
        self.routing = RoutingControls()
        network = QTabWidget()
        network.addTab(self.nodes, "&Nodes")
        network.addTab(self.routing, "&Routing")
        self.tabs.addTab(network, "&Network")
        self.timeline = Timeline()
        self.activity_log = ActivityLog()
        self.diagnostics = Diagnostics()
        activity = QTabWidget()
        activity.addTab(self.timeline, "&Timeline")
        activity.addTab(self.activity_log, "&Log")
        activity.addTab(self.diagnostics, "&Diagnostics")
        self.tabs.addTab(activity, "&Activity")
        self.phone = PhoneControls()
        self.tabs.addTab(self.phone, "&Settings")
        self.client = MonitorClient(root, self)
        self.client.received.connect(self.render)
        self.client.failed.connect(self.failed)
        self.client.settled.connect(self.settled)
        self.queued = None
        self.saving = None
        self.routing.save_requested.connect(lambda value: self.save("save_routing", value))
        self.phone.save_requested.connect(lambda value: self.save("save_phone", value))
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(lambda: self.client.request("snapshot"))
        self.timer.start()
        self.client.request("snapshot")

    def render(self, snapshot):
        if not snapshot:
            self.status.setText("Waiting for runtime observations.")
            self.routing.save.setEnabled(False)
            self.phone.save.setEnabled(False)
            return
        self.status.setText("Connected to the local harness")
        self.nodes.render(snapshot)
        self.routing.render(snapshot["routing"])
        self.phone.render(snapshot["phone"])
        self.phone.save.setEnabled(self.saving is None and self.queued is None)
        self.timeline.render(snapshot["activity"], snapshot["at"])
        self.activity_log.render(snapshot["activity"], snapshot["at"])
        self.diagnostics.render(snapshot["diagnostics"])
        if self.saving == "save_routing":
            self.routing.notice.setText("Routing saved for new work.")
        elif self.saving == "save_phone":
            self.phone.notice.setText("Saved for the next phone call.")

    def save(self, command, argument):
        if self.queued is None and self.saving is None:
            self.queued = command, argument
            self.send_save()

    def send_save(self):
        if self.queued is not None and self.client.peer is None:
            command, argument = self.queued
            self.queued = None
            self.saving = command
            self.routing.save.setEnabled(False)
            self.phone.save.setEnabled(False)
            self.client.request(command, argument)

    def settled(self):
        if self.saving is not None:
            self.saving = None
            self.client.request("snapshot")
        self.send_save()

    def failed(self, command, message):
        if command == "snapshot":
            self.status.setText(message)
            self.routing.save.setEnabled(False)
            self.phone.save.setEnabled(False)
        elif command == "save_routing":
            self.routing.notice.setText(message)
        else:
            self.phone.notice.setText(message)

    def closeEvent(self, event):
        self.timer.stop()
        self.client.reset()
        super().closeEvent(event)


def main():
    parser = argparse.ArgumentParser(description="Open Voice Harness Monitor.")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Directory used by the running harness")
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    window = MonitorWindow(args.root)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
