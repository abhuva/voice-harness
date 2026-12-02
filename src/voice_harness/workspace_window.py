"""Host the Trellis workspace in an independent Qt window."""

import json
from time import monotonic

from PyQt6 import sip
from PyQt6.QtCore import QTimer, QUrl, QUrlQuery
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QFileDialog, QLabel, QMainWindow, QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from .contracts import VoiceError


class WorkspacePage(QWebEnginePage):
    def __init__(self, profile, origin, parent, choose_recordings=None, choose_prompt=None, explorer=None):
        super().__init__(profile, parent)
        self.origin = origin
        self.choose_recordings = choose_recordings
        self.choose_prompt = choose_prompt
        self.explorer = explorer
        self.newWindowRequested.connect(self.open_link)
        self.settings().setAttribute(QWebEngineSettings.WebAttribute.NavigateOnDropEnabled, False)

    def acceptNavigationRequest(self, url, _kind, _main_frame):
        return (url.scheme(), url.host(), url.port(), url.userInfo()) == (
            self.origin.scheme(), self.origin.host(), self.origin.port(), "")

    def chooseFiles(self, mode, old_files, mime_types):
        if mode == self.FileSelectionMode.FileSelectOpenMultiple and mime_types and all(
                mime in ("image/png", "image/jpeg", "image/webp") for mime in mime_types):
            paths, _ = QFileDialog.getOpenFileNames(self.parent(), "Attach images to Codex", "",
                                                    "Images (*.png *.jpg *.jpeg *.webp)")
            return paths
        if mode == self.FileSelectionMode.FileSelectUploadFolder:
            path = QFileDialog.getExistingDirectory(self.parent(), "Choose the Jevos installation")
            self.publish_selection("jevos-folder", {"path": path})
            return []
        if mode == self.FileSelectionMode.FileSelectOpen and self.choose_prompt is not None:
            path, _ = QFileDialog.getOpenFileName(self.parent(), "Load system prompt", "",
                                                  "Markdown and text (*.md *.txt);;All files (*)")
            if path:
                self.choose_prompt(path)
            self.publish_selection("completion-prompt-file", {"selected": bool(path)})
            return []
        if self.choose_recordings is None:
            return super().chooseFiles(mode, old_files, mime_types)
        paths, _ = QFileDialog.getOpenFileNames(self.parent(), "Import voice recordings", "",
                                                "Audio recordings (*.wav *.mp3 *.flac *.ogg)")
        detail = {}
        if paths:
            try:
                detail = {"token": self.choose_recordings(paths)}
            except VoiceError as exc:
                detail = {"error": str(exc)}
        self.publish_selection("voice-import", detail)
        return []

    def publish_selection(self, event, detail):
        self.runJavaScript(f"window.dispatchEvent(new CustomEvent({json.dumps(event)}, {{detail: {json.dumps(detail)}}}))")

    def open_link(self, request):
        url = request.requestedUrl()
        if not request.isUserInitiated():
            return
        if url.path().startswith("/native/explorer/") and self.acceptNavigationRequest(url, None, False):
            if self.explorer is not None:
                self.explorer_action(url)
        elif url.scheme() in ("http", "https") and url.host() and not url.userInfo():
            QDesktopServices.openUrl(url)

    def explorer_action(self, url):
        try:
            if url.path() == "/native/explorer/choose":
                path = QFileDialog.getExistingDirectory(self.parent(), "Choose a folder for File Explorer",
                                                        str(self.explorer.selection[1]))
                if path:
                    self.explorer.select_root(path)
                self.publish_selection("explorer-action", {"rootChanged": bool(path)})
            elif url.path() == "/native/explorer/open":
                query = QUrlQuery(url)
                data = query.queryItemValue("entry", QUrl.ComponentFormattingOption.FullyDecoded)
                path = self.explorer.file(json.loads(data))
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                    raise VoiceError("Windows could not open the selected file.")
        except (VoiceError, ValueError, RecursionError) as exc:
            message = str(exc) if isinstance(exc, VoiceError) else "Choose a file to open."
            self.publish_selection("explorer-action", {"error": message})


class WorkspaceWindow(QMainWindow):
    def __init__(self, origin, token, app, *, choose_recordings=None, choose_prompt=None, explorer=None):
        super().__init__()
        self.setWindowTitle("Voice Harness Monitor")
        self.resize(1240, 800)
        self.profile = QWebEngineProfile(app)
        self.web_view = QWebEngineView(self)
        self.web_view.setPage(WorkspacePage(self.profile, QUrl(origin), self.web_view, choose_recordings, choose_prompt,
                                            explorer))
        self.url = QUrl(origin)
        self.url.setPath("/")
        self.url.setFragment(token)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.web_view)
        failure = QWidget()
        failure_layout = QVBoxLayout(failure)
        failure_layout.addStretch()
        message = QLabel("The Monitor workspace could not load.")
        retry = QPushButton("Reload workspace")
        failure_layout.addWidget(message)
        failure_layout.addWidget(retry)
        failure_layout.addStretch()
        self.stack.addWidget(failure)
        self.setCentralWidget(self.stack)
        retry.clicked.connect(self.load_workspace)
        self.web_view.loadFinished.connect(self.loaded)
        self.web_view.renderProcessTerminated.connect(lambda *_: self.loaded(False))
        self._close_attempt = 0
        self._close_deadline = None
        self._allow_close = False

    def load_workspace(self):
        self.stack.setCurrentIndex(0)
        self.web_view.load(self.url)

    def loaded(self, success):
        self.stack.setCurrentIndex(0 if success else 1)

    def closeEvent(self, event):
        if self._allow_close or self.stack.currentIndex() != 0:
            super().closeEvent(event)
            return
        event.ignore()
        if self._close_deadline is None:
            self._close_attempt += 1
            self._close_deadline = monotonic() + 10
            self.web_view.setEnabled(False)
            self._check_close()

    def _check_close(self):
        if sip.isdeleted(self):
            return
        self.web_view.page().runJavaScript(
            f'window.monitorEditorClose?.({self._close_attempt}) ?? "ready"', self._finish_close)

    def _finish_close(self, state):
        if sip.isdeleted(self):
            return
        if state == "saving" and monotonic() < self._close_deadline:
            QTimer.singleShot(75, self._check_close)
            return
        if state != "ready":
            decision = QMessageBox.warning(
                self, "Unsaved files", "Some editor changes could not be saved. Close Monitor and discard them?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if decision != QMessageBox.StandardButton.Discard:
                self._close_deadline = None
                self.web_view.setEnabled(True)
                return
        self._allow_close = True
        self.close()
