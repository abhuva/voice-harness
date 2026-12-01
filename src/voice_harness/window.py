"""Desktop controls and presentation. Work advances outside the UI thread."""

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QVBoxLayout, QWidget,
)

from .chat_view import ChatView
from .cloud_model_view import CloudModelControls
from .contracts import VoiceError
from .decision_view import DecisionControls, DecisionHeatmap
from .hermes_view import HermesChat
from .level_meter import LevelMeter
from .lfm3_playground import Playground
from .playback_controls import PlaybackControls
from .session_view import SessionControls
from .tab_navigation import TabNavigation


class Window(QWidget):
    notification = pyqtSignal(str, tuple)

    def __init__(self, application, *, open_monitor=None):
        super().__init__()
        self.setWindowTitle("Voice Harness")
        self.resize(1060, 630)
        self._display = None
        self.application = application
        self.operation = None
        self.stopping = False
        self.decision_tick = None
        self.decision_rows = []
        self.decision_questions = ()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        pages = QVBoxLayout()
        self.navigation = TabNavigation(("Chat", "Decision", "Hermes"), pages)
        outer.addWidget(self.navigation)
        self.content_scroll = QScrollArea()
        self.content_scroll.setAccessibleName("Voice Harness content")
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setWidgetResizable(True)
        outer.addWidget(self.content_scroll, 1)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.addLayout(pages, 1)
        self.chat_page = QWidget()
        chat_layout = QVBoxLayout(self.chat_page)
        chat_layout.setContentsMargins(4, 4, 4, 4)
        chat_layout.setSpacing(4)
        self.chat_view = ChatView()
        self.sessions = SessionControls(application, self.chat_view)
        chat_layout.addWidget(self.sessions)
        self.route_status = QLabel()
        self.route_status.setTextFormat(Qt.TextFormat.PlainText)
        self.route_status.setAccessibleName("Current model placement")
        self.route_status.setWordWrap(True)
        self.route_status.hide()
        chat_layout.addWidget(self.route_status)
        columns = QSplitter(Qt.Orientation.Horizontal)
        columns.setChildrenCollapsible(False)
        columns.setMaximumHeight(232)
        chat_layout.addWidget(columns, 1)
        conversation = QWidget()
        columns.addWidget(conversation)
        row = QHBoxLayout(conversation)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.chat_view, 1)
        self.microphone = LevelMeter("Microphone")
        self.speaker = LevelMeter("Output")
        row.addWidget(self.microphone)
        row.addWidget(self.speaker)
        self.heatmap = DecisionHeatmap()
        columns.addWidget(self.heatmap)
        columns.setSizes([630, 400])
        chat_layout.addWidget(self.sessions.composer)
        self.playback = PlaybackControls()
        self.playback.changed.connect(lambda: application.tune_output(self.playback.settings()))
        self.playback.save.clicked.connect(self.save_playback)
        chat_layout.addWidget(self.playback)
        chat_layout.addStretch()

        self.cloud = CloudModelControls(application)
        self.cloud.test_session.connect(self.show_test_session)
        self.completion = Playground(application=application)
        self.decision_controls = DecisionControls(application.decisions.settings, application.save_decisions)
        self.routed_jevos = self.decision_controls.routed_model
        self.routed_jevos.worker_save.connect(lambda target, revision, choice:
                                             application.worker_model_settings("decision", target, revision, choice))
        self.routed_jevos.worker_reload.connect(lambda target: application.worker_model_settings("decision", target))
        self.decision_controls.saved.connect(self.refresh_decisions)
        self.decision_controls.saved.connect(self.refresh_model_settings)
        self.hermes = HermesChat(application.settings)
        for group, name, page in (
            ("Chat", "Sessions", self.chat_page), ("Chat", "Local Model", self.completion),
            ("Chat", "Cloud Model", self.cloud),
            ("Decision", "JevOS", self.decision_controls),
            ("Hermes", "Chat", self.hermes), ("Hermes", "Settings", self.hermes.settings_page),
        ):
            self.navigation.add_page(group, name, page)

        self.delivery = QLabel()
        self.delivery.setWordWrap(True)
        self.delivery.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.delivery)

        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.start = QPushButton("&Call")
        self.start.clicked.connect(lambda: application.start_call(session_id=self.sessions.current.id))
        self.stop = QPushButton("&Stop")
        self.stop.clicked.connect(lambda: application.stop())
        self.review = QPushButton("I checked &delivery")
        self.review.clicked.connect(application.acknowledge_delivery)
        controls.addWidget(self.start)
        controls.addWidget(self.stop)
        controls.addWidget(self.review)
        controls.addStretch()
        self.monitor_button = QPushButton("&Monitor")
        if open_monitor is not None:
            self.monitor_button.clicked.connect(
                lambda: None if open_monitor() else self.status.setText("Could not open Voice Harness Monitor."))
        self.monitor_button.setEnabled(open_monitor is not None)
        controls.addWidget(self.monitor_button)

        self.status = QLabel(application.previous_status())
        self.status.setAccessibleName("Operation status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.decision_status = QLabel()
        self.decision_status.setAccessibleName("Jevos work status")
        self.decision_status.setTextFormat(Qt.TextFormat.PlainText)
        self.decision_status.setWordWrap(True)
        layout.addWidget(self.decision_status)
        self.decision_progress = QProgressBar()
        self.decision_progress.setRange(0, 0)
        self.decision_progress.setTextVisible(False)
        layout.addWidget(self.decision_progress)
        self.decision_poll = QTimer(self)
        self.decision_poll.setInterval(750)
        self.decision_poll.timeout.connect(self.refresh_decisions)
        self.refresh_decisions()

        self.model_poll = QTimer(self, interval=1000)
        self.model_poll.timeout.connect(self.refresh_visible_model_settings)
        self.model_poll.start()
        self.navigation.page_changed.connect(self.on_page_changed)
        self.refresh_model_settings()
        self.playback.load(application.output)
        if application.startup_error:
            self.status.setText(application.startup_error)
        self.notification.connect(self.show_notification)
        application.notify = lambda kind, *values: self.notification.emit(kind, values)
        self.close_poll = QTimer(self, interval=75)
        self.close_poll.timeout.connect(self.close)
        self.update_controls()
        self.content_scroll.setWidget(content)

    def showEvent(self, event):
        super().showEvent(event)
        if self._display is None:
            handle = self.windowHandle()
            handle.screenChanged.connect(self.update_display)
            self.update_display(handle.screen())

    def update_display(self, display):
        if self._display is not None:
            self._display.availableGeometryChanged.disconnect(self.fit_work_area)
        self._display = display
        if display is not None:
            display.availableGeometryChanged.connect(self.fit_work_area)
            self.fit_work_area(display.availableGeometry())

    def fit_work_area(self, work_area):
        frame_margins = self.windowHandle().frameMargins()
        self.setMaximumSize(work_area.marginsRemoved(frame_margins).size())
        if self.isMinimized() or self.isMaximized() or self.isFullScreen():
            return
        frame = self.frameGeometry()
        left = max(work_area.left(), min(frame.left(), work_area.right() - frame.width() + 1))
        top = max(work_area.top(), min(frame.top(), work_area.bottom() - frame.height() + 1))
        if (left, top) != (frame.x(), frame.y()):
            self.move(left, top)

    def update_controls(self):
        state = self.application.controls()
        if state.error:
            self.status.setText(state.error)
        pending = bool(state.delivery_review)
        self.start.setEnabled(state.can_call and self.sessions.current is not None)
        self.stop.setEnabled(state.can_stop)
        self.review.setVisible(pending)
        self.review.setEnabled(not state.busy)
        self.delivery.setVisible(pending)
        self.delivery.setText(state.delivery_review)
        for control in (self.routed_jevos.worker_panel, self.playback.mute, self.playback.save):
            control.setEnabled(not state.busy)
        self.cloud.setEnabled(not state.busy)
        self.sessions.enable(state.busy)
        self.completion.update_controls(state.busy)

    def show_test_session(self):
        self.sessions.refresh()
        self.navigation.show_page(self.chat_page)
        self.sessions.text.setFocus()

    def on_page_changed(self):
        self.content_scroll.verticalScrollBar().setValue(0)
        self.content_scroll.horizontalScrollBar().setValue(0)
        self.refresh_visible_model_settings()

    def refresh_visible_model_settings(self):
        if self.navigation.current_page is self.decision_controls:
            self.refresh_model_settings()

    def refresh_model_settings(self):
        self.decision_controls.show_model_settings(self.application.routed_model("decision"))

    def show_notification(self, kind, values):
        self.completion.notification(kind, values)
        match kind:
            case "started":
                self.show_started(*values)
            case "finished":
                self.show_finished(*values)
            case "stopping":
                self.show_stage(*values)
                self.stopping = True
                self.update_controls()
            case "status":
                self.status.setText(*values)
                self.update_controls()
            case "stage":
                if self.operation is not None and not self.stopping:
                    self.show_stage(*values)
            case "progress":
                if self.operation is not None and not self.stopping:
                    self.show_progress(*values)
            case "message":
                message, = values
                self.sessions.put(message)
            case "session_message":
                ident, message = values
                if self.sessions.current and ident == self.sessions.current.id and self.sessions.at_latest:
                    self.sessions.put(message)
            case "session_saved":
                if self.sessions.current and values[0] == self.sessions.current.id:
                    self.sessions.update_saved()
            case "mic_level":
                self.microphone.set_levels(*values)
            case "speaker_level":
                self.speaker.set_levels(*values)
            case "resources":
                self.status.setToolTip(*values)
            case "route":
                self.route_status.setText(*values)
                self.route_status.show()
            case "worker_model_settings":
                kind, target, defaults = values
                if kind == "decision":
                    self.routed_jevos.accept_defaults(target, defaults)
            case "decision":
                self.refresh_decisions()
            case "routing_saved":
                self.refresh_model_settings()
                self.completion.refresh_catalogue()

    def show_started(self, job, stage):
        self.operation = job
        self.stopping = False
        self.status.setToolTip("")
        if job.label in ("Call", "Voice preview"):
            self.route_status.clear()
            self.route_status.hide()
        self.show_stage(stage)
        self.progress.show()
        self.update_controls()

    def refresh_decisions(self):
        snapshot = self.application.decision_status(self.decision_tick)
        self.heatmap.setVisible(snapshot.enabled)
        if (snapshot.enabled or not snapshot.stopped) and not self.application.closing:
            if not self.decision_poll.isActive():
                self.decision_poll.start()
        else:
            self.decision_poll.stop()
        self.decision_status.setText(snapshot.status)
        self.decision_progress.setAccessibleName(snapshot.status)
        self.decision_progress.setVisible(snapshot.busy)
        if snapshot.error:
            self.heatmap.summary.setText(snapshot.error)
        elif snapshot.enabled:
            self.decision_tick = snapshot.tick
            if snapshot.rows is not None or snapshot.questions != self.decision_questions:
                if snapshot.rows is not None:
                    self.decision_rows = snapshot.rows
                self.heatmap.load(self.decision_rows, snapshot.questions)
                self.decision_questions = snapshot.questions

    def show_stage(self, text):
        self.status.setText(text)
        self.progress.setAccessibleName(text)
        self.progress.setRange(0, 0)

    def show_progress(self, done, total, unit):
        text = f"{done} of {total} {unit}"
        self.status.setText(text)
        self.progress.setAccessibleName(text)
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def show_finished(self, text):
        self.operation = None
        self.status.setText(text)
        self.progress.hide()
        self.microphone.reset()
        self.speaker.reset()
        self.update_controls()

    def save_playback(self):
        try:
            self.application.save_output(self.playback.settings())
        except (OSError, VoiceError) as exc:
            self.status.setText(str(exc) if isinstance(exc, VoiceError) else "Could not save playback settings.")
        else:
            self.status.setText("Playback settings saved.")

    def closeEvent(self, event):
        self.hermes.close_monitoring()
        self.application.close()
        self.decision_poll.stop()
        if not self.application.stopped:
            event.ignore()
            self.decision_status.setText("Closing · waiting for local workers")
            self.decision_progress.setAccessibleName(self.decision_status.text())
            self.decision_progress.show()
            if not self.close_poll.isActive():
                self.close_poll.start()
            return
        self.close_poll.stop()
        event.accept()
