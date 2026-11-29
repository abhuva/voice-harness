"""Desktop controls and presentation. Work advances outside the UI thread."""

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLayout,
    QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget,
    QVBoxLayout, QWidget,
)

from .chat_view import ChatView
from .contracts import CallInput, VoiceError
from .decision_view import DecisionControls, DecisionHeatmap
from .level_meter import LevelMeter
from .lfm3_playground import Playground
from .llm import KINDROID
from .llm_view import LlmControls
from .monitor_window import MonitorWindow
from .phone_view import PhoneControls
from .playback_controls import PlaybackControls
from .routed_model_view import RoutedModelControls
from .routed_tts_view import RoutedTtsControls
from .routing_view import RoutingControls
from .tab_navigation import TabNavigation
from .voice_controls import CloningControls, TtsControls
from .recognizer import STT_MODELS


class DictationControls(QWidget):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        form = self.form = QFormLayout(self)
        self.model = QComboBox()
        for ident, label in STT_MODELS.items():
            self.model.addItem(label, ident)
        self.stt_backend = QComboBox()
        self.stt_backend.addItem("CPU", "cpu")
        self.stt_backend.addItem("GPU (Vulkan)", "vulkan")
        self.stt_backend.setToolTip("GPU is available for Fluid Speech Pro with the optional Windows Vulkan bundle.")
        self.model.currentIndexChanged.connect(self.update_backend)
        self.update_backend()
        self.threads = QSpinBox()
        self.threads.setRange(1, 16)
        self.threshold = QSpinBox()
        self.threshold.setRange(-80, -5)
        self.threshold.setSuffix(" dBFS")
        self.stt_on_demand = QCheckBox("Load recognizer on demand and unload after silence")
        self.stt_on_demand.setToolTip("Clear to load when a call starts and keep the model warm after Stop.")
        self.stt_idle = QSpinBox()
        self.stt_idle.setRange(1, 3600)
        self.stt_idle.setSuffix(" s")
        self.chunk, self.paragraph, self.finish, self.barge_in = (QDoubleSpinBox() for _ in range(4))
        for field in (self.chunk, self.paragraph, self.finish, self.barge_in):
            field.setRange(0.1, 10.0)
            field.setDecimals(1)
            field.setSingleStep(0.1)
            field.setSuffix(" s")
        for text, control in (
            ("&Recognizer", self.model), ("Recognition &device", self.stt_backend), ("CPU &threads", self.threads),
            ("Speech thres&hold", self.threshold), ("Pause to transcribe a chun&k", self.chunk),
            ("Pause for a new p&aragraph", self.paragraph), ("Pause to &finish", self.finish),
        ):
            form.addRow(text, control)
        form.addRow(self.stt_on_demand)
        form.addRow("Unload after &silence", self.stt_idle)
        self.stt_on_demand.toggled.connect(self.stt_idle.setEnabled)
        form.addRow("&Speech needed to interrupt", self.barge_in)
        self.interrupt = QCheckBox("Interrupt Kindroid replies by speaking")
        form.addRow(self.interrupt)
        self.interrupt.toggled.connect(self.barge_in.setEnabled)
        for field in (self.threads, self.threshold, self.chunk, self.paragraph, self.finish, self.stt_idle, self.barge_in):
            field.valueChanged.connect(self.changed)
        for field in (self.model, self.stt_backend):
            field.currentIndexChanged.connect(self.changed)
        for field in (self.interrupt, self.stt_on_demand):
            field.toggled.connect(self.changed)

    def load(self, settings):
        self.model.setCurrentIndex(self.model.findData(settings.model))
        self.stt_backend.setCurrentIndex(self.stt_backend.findData(settings.stt_backend))
        self.interrupt.setChecked(settings.interrupt)
        self.barge_in.setEnabled(settings.interrupt)
        self.stt_on_demand.setChecked(settings.stt_on_demand)
        self.stt_idle.setEnabled(settings.stt_on_demand)
        for name in ("threads", "threshold", "chunk", "paragraph", "finish", "stt_idle", "barge_in"):
            getattr(self, name).setValue(getattr(settings, name))

    def settings(self):
        model = self.model.currentData()
        return CallInput(model, self.threads.value(), self.threshold.value(),
                         self.chunk.value(), self.paragraph.value(), self.finish.value(),
                         self.interrupt.isChecked(), self.stt_idle.value(), self.barge_in.value(),
                         stt_on_demand=self.stt_on_demand.isChecked(),
                         stt_backend=self.stt_backend.currentData() if model == "fluid-speech-pro" else "cpu")

    def update_backend(self):
        fluid = self.model.currentData() == "fluid-speech-pro"
        self.stt_backend.setEnabled(fluid)
        if not fluid:
            self.stt_backend.setCurrentIndex(self.stt_backend.findData("cpu"))

    def show_local_model(self, visible):
        for field in (self.model, self.stt_backend, self.threads):
            self.form.setRowVisible(field, visible)


class Window(QWidget):
    notification = pyqtSignal(str, tuple)

    def __init__(self, application):
        super().__init__()
        self.setWindowTitle("Voice Harness")
        self.resize(1060, 630)
        self._display = None
        self.application = application
        self.operation = None
        self.stopping = False
        self.monitor = MonitorWindow(application.monitor, self)
        self.decision_tick = None
        self.decision_rows = []
        self.decision_questions = ()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        pages = QVBoxLayout()
        self.navigation = TabNavigation(("Chat", "Voice", "Decision", "Network"), pages)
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
        reply_picker = QFormLayout()
        self.reply_profile = QComboBox()
        reply_picker.addRow("Reply &profile", self.reply_profile)
        chat_layout.addLayout(reply_picker)
        self.route_status = QLabel()
        self.route_status.setTextFormat(Qt.TextFormat.PlainText)
        self.route_status.setAccessibleName("Current model placement")
        self.route_status.setWordWrap(True)
        chat_layout.addWidget(self.route_status)
        columns = QSplitter(Qt.Orientation.Horizontal)
        columns.setChildrenCollapsible(False)
        columns.setMaximumHeight(232)
        chat_layout.addWidget(columns, 1)
        conversation = QWidget()
        columns.addWidget(conversation)
        row = QHBoxLayout(conversation)
        row.setContentsMargins(0, 0, 0, 0)
        self.chat_view = ChatView()
        row.addWidget(self.chat_view, 1)
        self.microphone = LevelMeter("Microphone")
        self.speaker = LevelMeter("Output")
        row.addWidget(self.microphone)
        row.addWidget(self.speaker)
        self.heatmap = DecisionHeatmap()
        columns.addWidget(self.heatmap)
        columns.setSizes([630, 400])
        self.playback = PlaybackControls()
        self.playback.changed.connect(lambda: application.tune_output(self.playback.settings()))
        self.playback.save.clicked.connect(self.save_playback)
        chat_layout.addWidget(self.playback)
        chat_layout.addStretch()

        settings_page = QWidget()
        self.sst_page = settings_page
        settings_layout = QVBoxLayout(settings_page)
        self.routed_sst = RoutedModelControls("stt")
        settings_layout.addWidget(self.routed_sst)
        self.dictation = DictationControls()
        settings_layout.addWidget(self.dictation)
        self.strict_memory = QCheckBox("Wait for estimated RAM before starting speech work")
        self.strict_memory.setToolTip(
            "Uses measurements from previous jobs. Leave unchecked to start when the harness is idle."
        )
        settings_layout.addWidget(self.strict_memory)
        self.sst_status = QLabel()
        self.sst_status.setTextFormat(Qt.TextFormat.PlainText)
        self.sst_status.setAccessibleName("Saved SST settings")
        self.sst_status.setWordWrap(True)
        settings_layout.addWidget(self.sst_status)
        self.save = QPushButton("Sa&ve SST settings")
        self.save.clicked.connect(self.save_sst)
        settings_layout.addWidget(self.save)
        settings_layout.addStretch()
        library = application.library
        recipes = library.recipes()
        self.tts = TtsControls(library, recipes)
        self.tts.preview_requested.connect(self.start_preview)
        self.tts.save_requested.connect(self.save_tts)
        self.routed_tts = RoutedTtsControls()
        self.routed_tts.preview_requested.connect(self.start_preview)
        self.routed_tts.save_requested.connect(self.save_tts)
        self.routed_tts.worker_save_requested.connect(application.save_worker_tts)
        self.routed_tts.worker_reload_requested.connect(application.reload_worker_tts)
        self.tts_page = QStackedWidget()
        self.tts_page.addWidget(self.tts)
        self.tts_page.addWidget(self.routed_tts)
        self.llm = LlmControls(application)
        if application.profile_error:
            self.llm.status.setText(application.profile_error + " Save an LLM profile to restore the reply settings.")
        self.llm.saved.connect(self.refresh_reply_profiles)
        self.reply_profile.currentTextChanged.connect(self.select_reply_profile)
        self.completion = Playground(application=application)
        self.cloning = CloningControls(library, recipes)
        self.cloning.import_requested.connect(application.start_import)
        self.cloning.clone_requested.connect(application.start_clone)
        self.decision_controls = DecisionControls(application.decisions.settings, application.save_decisions)
        self.routed_jevos = self.decision_controls.routed_model
        self.model_editors = {"stt": self.routed_sst, "decision": self.routed_jevos}
        for kind, editor in self.model_editors.items():
            editor.worker_save.connect(lambda target, revision, choice, kind=kind:
                                       application.worker_model_settings(kind, target, revision, choice))
            editor.worker_reload.connect(lambda target, kind=kind: application.worker_model_settings(kind, target))
        self.decision_controls.saved.connect(self.refresh_decisions)
        self.decision_controls.saved.connect(self.refresh_model_settings)
        self.routing = RoutingControls(application)
        self.routing.saved.connect(self.refresh_tts)
        self.routing.saved.connect(self.refresh_model_settings)
        self.routing.saved.connect(self.completion.refresh_catalogue)
        for group, name, page in (
            ("Chat", "Chat", self.chat_page), ("Chat", "LLM", self.llm),
            ("Chat", "Text completion", self.completion), ("Voice", "SST", self.sst_page),
            ("Voice", "TTS", self.tts_page), ("Voice", "Voice cloning", self.cloning),
            ("Decision", "JevOS", self.decision_controls), ("Network", "Routing", self.routing),
        ):
            self.navigation.add_page(group, name, page)

        self.delivery = QLabel()
        self.delivery.setWordWrap(True)
        self.delivery.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.delivery)

        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.start = QPushButton("&Call")
        self.start.clicked.connect(lambda: application.start_call())
        self.stop = QPushButton("&Stop")
        self.stop.clicked.connect(lambda: application.stop())
        self.review = QPushButton("I checked &delivery")
        self.review.clicked.connect(application.acknowledge_delivery)
        controls.addWidget(self.start)
        controls.addWidget(self.stop)
        controls.addWidget(self.review)
        controls.addStretch()
        self.monitor_button = QPushButton("&Monitor")
        self.monitor_button.clicked.connect(self.show_monitor)
        controls.addWidget(self.monitor_button)

        self.previous = QLabel(application.previous_status())
        self.previous.setAccessibleName("Previous operation")
        self.previous.setTextFormat(Qt.TextFormat.PlainText)
        self.previous.setWordWrap(True)
        self.previous.hide()
        layout.addWidget(self.previous)
        self.status = QLabel(self.previous.text())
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

        self.tts.load(application.voice)
        self.tts.show_saved(application.voice)
        self.tts_poll = QTimer(self, interval=1000)
        self.tts_poll.timeout.connect(self.refresh_visible_tts)
        self.tts_poll.timeout.connect(self.refresh_visible_model_settings)
        self.tts_poll.start()
        self.navigation.page_changed.connect(self.on_page_changed)
        self.refresh_tts()
        self.dictation.load(application.call_input)
        self.strict_memory.setChecked(application.strict_memory)
        self.dictation.changed.connect(self.show_saved_sst)
        self.strict_memory.toggled.connect(self.show_saved_sst)
        self.show_saved_sst()
        self.refresh_model_settings()
        self.playback.load(application.output)
        if application.startup_error:
            self.status.setText(application.startup_error)
        self.notification.connect(self.show_notification)
        application.notify = lambda kind, *values: self.notification.emit(kind, values)
        self.close_poll = QTimer(self, interval=75)
        self.close_poll.timeout.connect(self.close)
        self.refresh_reply_profiles()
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
        self.start.setEnabled(state.can_call)
        self.stop.setEnabled(state.can_stop)
        self.review.setVisible(pending)
        self.review.setEnabled(not state.busy)
        self.delivery.setVisible(pending)
        self.delivery.setText(state.delivery_review)
        for control in (self.dictation, self.routed_sst, self.routed_jevos.worker_panel, self.strict_memory,
                        self.tts_page, self.cloning,
                        self.save, self.playback.mute, self.playback.save):
            control.setEnabled(not state.busy)
        self.llm.setEnabled(not state.busy and not pending)
        self.reply_profile.setEnabled(not state.busy and not pending)
        self.routing.save.setEnabled(not state.busy)
        self.completion.update_controls(state.busy)

    def refresh_reply_profiles(self):
        previous = self.reply_profile.blockSignals(True)
        self.reply_profile.clear()
        self.reply_profile.addItems([KINDROID, *self.application.profiles])
        self.reply_profile.setCurrentText(self.application.reply_profile)
        self.reply_profile.blockSignals(previous)
        self.update_controls()

    def select_reply_profile(self, name):
        try:
            self.application.select_reply_profile(name)
        except (OSError, VoiceError):
            self.status.setText("Could not save the reply profile selection.")
        self.refresh_reply_profiles()
        self.refresh_decisions()

    def enable_phone(self, origin, pairing, *, show_receiver=True):
        page = PhoneControls(self.application, origin, pairing, show_receiver=show_receiver)
        self.navigation.add_page("Network", "Phone", page)
        return page

    def on_page_changed(self):
        self.content_scroll.verticalScrollBar().setValue(0)
        self.content_scroll.horizontalScrollBar().setValue(0)
        self.refresh_visible_tts()
        self.refresh_visible_model_settings()

    def start_preview(self):
        editor = self.tts_page.currentWidget()
        self.application.start_preview(editor.settings(), editor.text.toPlainText())

    def save_tts(self):
        try:
            self.application.save_tts(self.tts_page.currentWidget().settings())
        except (OSError, VoiceError) as exc:
            self.status.setText(str(exc) if isinstance(exc, VoiceError) else "Could not save TTS settings.")
        else:
            self.tts.show_saved(self.application.voice)
            self.refresh_tts()
            self.status.setText("TTS settings saved for the next call.")

    def refresh_tts(self):
        view = self.application.routed_tts()
        self.routed_tts.render(view)
        self.tts_page.setCurrentWidget(self.tts if view is None else self.routed_tts)

    def refresh_visible_tts(self):
        if self.navigation.current_page is self.tts_page:
            self.refresh_tts()

    def refresh_visible_model_settings(self):
        if self.navigation.current_page in (self.sst_page, self.decision_controls):
            self.refresh_model_settings()

    def refresh_model_settings(self):
        sst = self.application.routed_model("stt")
        self.dictation.show_local_model(sst is None)
        self.routed_sst.render(sst)
        self.show_saved_sst()
        self.decision_controls.show_model_settings(self.application.routed_model("decision"))

    def show_clone(self, ident):
        recipes = self.application.library.recipes()
        self.cloning.refresh_recipes(recipes, ident)
        self.tts.select_clone(ident, recipes)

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
                self.chat_view.put(message.id, message.speaker, message.origin, message.body, message.status)
            case "imported":
                self.cloning.refresh_clips(*values)
            case "cloned":
                self.show_clone(*values)
            case "mic_level":
                self.microphone.set_levels(*values)
            case "speaker_level":
                self.speaker.set_levels(*values)
            case "resources":
                self.status.setToolTip(*values)
            case "route":
                self.route_status.setText(*values)
            case "worker_tts_settings":
                self.routed_tts.show_worker_defaults(*values)
            case "worker_model_settings":
                kind, target, defaults = values
                self.model_editors[kind].accept_defaults(target, defaults)
            case "decision":
                self.refresh_decisions()

    def show_started(self, job, stage):
        self.operation = job
        self.stopping = False
        self.previous.setVisible(job.label == "Recent history" and self.previous.text() != "Ready")
        self.status.setToolTip("")
        if job.label in ("Call", "Voice preview"):
            self.route_status.clear()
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

    def show_monitor(self):
        self.monitor.show()
        self.monitor.raise_()
        self.monitor.activateWindow()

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

    def show_saved_sst(self):
        saved = self.application.call_input
        device = self.dictation.stt_backend.itemText(self.dictation.stt_backend.findData(saved.stt_backend))
        message = ("Call capture settings" if self.routed_sst.view is not None
                   else f"Saved for calls · {STT_MODELS[saved.model]} · {device}")
        if self.dictation.settings() != saved or self.strict_memory.isChecked() != self.application.strict_memory:
            message += "\nUnsaved SST changes"
        self.sst_status.setText(message)

    def save_sst(self):
        try:
            self.application.save_sst(self.dictation.settings(), self.strict_memory.isChecked(), self.routed_sst.settings())
        except (OSError, VoiceError) as exc:
            self.status.setText(str(exc) if isinstance(exc, VoiceError) else "Could not save SST settings.")
        else:
            self.refresh_model_settings()
            self.status.setText("SST settings saved for the next call.")

    def save_playback(self):
        try:
            self.application.save_output(self.playback.settings())
        except (OSError, VoiceError) as exc:
            self.status.setText(str(exc) if isinstance(exc, VoiceError) else "Could not save playback settings.")
        else:
            self.status.setText("Playback settings saved.")

    def closeEvent(self, event):
        self.application.close()
        self.decision_poll.stop()
        self.monitor.close()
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
