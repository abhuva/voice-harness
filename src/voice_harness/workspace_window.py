"""Host the Trellis workspace in an independent Qt window."""

import json
from pathlib import Path
from threading import Thread
from time import monotonic

from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QObject, Qt, QTimer, QUrl, QUrlQuery, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QFileDialog, QLabel, QMainWindow, QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from .bases_links import REFERENCE_TYPES
from .contracts import VoiceError
from .ocr_convert import FILE_TYPES as OCR_FILE_TYPES


CLOSE_SAVE_TIMEOUT = 10


class CodexFolderResult(QObject):
    ready = pyqtSignal(object, object, str, str)


class WorkspacePage(QWebEnginePage):
    fullscreen_requested = pyqtSignal()

    def __init__(self, profile, origin, parent, choose_recordings=None, choose_prompt=None, explorer=None,
                 codex_directory=None, codex_session_directory=None, allow_web_frame=None, *, codex_picker_root=None,
                 choose_music_files=None, choose_ocr=None, ocr_picker_root="", bases=None):
        super().__init__(profile, parent)
        self.origin = origin
        self.choose_recordings = choose_recordings
        self.choose_prompt = choose_prompt
        self.choose_ocr = choose_ocr
        self.ocr_picker_root = ocr_picker_root
        self.explorer = explorer
        self.bases = bases
        self.codex_directory = codex_directory
        self.codex_session_directory = codex_session_directory
        self.codex_picker_root = codex_picker_root
        self.allow_web_frame = allow_web_frame
        self.choose_music_files = choose_music_files
        self._codex_folders = {}
        self._codex_folder_result = CodexFolderResult()
        self._codex_folder_result.ready.connect(self.finish_codex_folder, Qt.ConnectionType.QueuedConnection)
        self.loadStarted.connect(self.cancel_codex_folders)
        self.renderProcessTerminated.connect(self.cancel_codex_folders)
        self.newWindowRequested.connect(self.open_link)
        self.settings().setAttribute(QWebEngineSettings.WebAttribute.NavigateOnDropEnabled, False)

    def workspace_url(self, url):
        return (url.scheme(), url.host(), url.port(), url.userInfo()) == (
            self.origin.scheme(), self.origin.host(), self.origin.port(), "")

    def acceptNavigationRequest(self, url, _kind, main_frame):
        if main_frame:
            return self.workspace_url(url)
        if self.workspace_url(url) and url.path() == "/bases_map_frame.html" and not url.hasQuery():
            return True
        if self.allow_web_frame is None or url.userInfo() or url.scheme() not in ("http", "https"):
            return False
        return self.allow_web_frame(url.scheme(), url.host(), url.port(443 if url.scheme() == "https" else 80))

    def chooseFiles(self, mode, old_files, mime_types):
        if mime_types and all(mime in ("image/png", "image/jpeg", "image/webp") for mime in mime_types):
            image_filter = "Images (*.png *.jpg *.jpeg *.webp)"
            if mode == self.FileSelectionMode.FileSelectOpenMultiple:
                paths, _ = QFileDialog.getOpenFileNames(self.parent(), "Choose images", "", image_filter)
                return paths
            if mode == self.FileSelectionMode.FileSelectOpen:
                path, _ = QFileDialog.getOpenFileName(self.parent(), "Choose an image", "", image_filter)
                return [path] if path else []
        return super().chooseFiles(mode, old_files, mime_types)

    def open_picker(self, action):
        if action == "/native/picker/bases-folder":
            path = QFileDialog.getExistingDirectory(self.parent(), "Choose a folder for Bases")
            self.publish_selection("bases-folder", {"path": path})
        elif action == "/native/picker/jevos-folder":
            path = QFileDialog.getExistingDirectory(self.parent(), "Choose the Jevos installation")
            self.publish_selection("jevos-folder", {"path": path})
        elif action == "/native/picker/completion-prompt-file" and self.choose_prompt is not None:
            path, _ = QFileDialog.getOpenFileName(self.parent(), "Load system prompt", "",
                                                  "Markdown and text (*.md *.txt);;All files (*)")
            if path:
                self.choose_prompt(path)
            self.publish_selection("completion-prompt-file", {"selected": bool(path)})
        elif action == "/native/picker/voice-import" and self.choose_recordings is not None:
            paths, _ = QFileDialog.getOpenFileNames(self.parent(), "Import voice recordings", "",
                                                    "Audio recordings (*.wav *.mp3 *.flac *.ogg)")
            detail = {}
            if paths:
                try:
                    detail = {"token": self.choose_recordings(paths)}
                except VoiceError as exc:
                    detail = {"error": str(exc)}
            self.publish_selection("voice-import", detail)
        elif action == "/native/picker/ocr-file" and self.choose_ocr is not None:
            extensions = " ".join(f"*{suffix}" for suffix in OCR_FILE_TYPES)
            title = "Choose a Nextcloud file for Office PC OCR" if self.ocr_picker_root else "Choose a file for OCR"
            path, _ = QFileDialog.getOpenFileName(self.parent(), title, self.ocr_picker_root,
                                                  f"PDF and images ({extensions})")
            detail = {}
            if path:
                try:
                    self.choose_ocr(path)
                    detail = {"selected": True}
                except VoiceError as exc:
                    detail = {"error": str(exc)}
                except OSError:
                    detail = {"error": "Could not read the selected OCR file."}
            self.publish_selection("ocr-file", detail)
        elif action == "/native/picker/music-files" and self.choose_music_files is not None:
            paths, _ = QFileDialog.getOpenFileNames(self.parent(), "Add MP3 files", "", "MP3 files (*.mp3)")
            detail = {}
            if paths:
                try:
                    detail = {"selection": self.choose_music_files(paths)}
                except VoiceError as exc:
                    detail = {"error": str(exc)}
            self.publish_selection("music-files", detail)

    def publish_selection(self, event, detail):
        self.runJavaScript(f"window.dispatchEvent(new CustomEvent({json.dumps(event)}, {{detail: {json.dumps(detail)}}}))")

    def open_link(self, request):
        url = request.requestedUrl()
        if not request.isUserInitiated():
            return
        if not self.workspace_url(url):
            if url.scheme() in ("http", "https") and url.host() and not url.userInfo():
                QDesktopServices.openUrl(url)
        elif url.path() == "/native/window/fullscreen":
            self.fullscreen_requested.emit()
        elif url.path().startswith("/native/explorer/"):
            if self.explorer is not None:
                self.explorer_action(url)
        elif url.path() == "/native/bases/open" and self.bases is not None:
            query = QUrlQuery(url)
            root = query.queryItemValue("root", QUrl.ComponentFormattingOption.FullyDecoded)
            relative = query.queryItemValue("path", QUrl.ComponentFormattingOption.FullyDecoded)
            try:
                _, _, path = self.bases.entry_path(root, relative, REFERENCE_TYPES)
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                    raise VoiceError("Windows could not open this Bases file.")
            except VoiceError as exc:
                self.publish_selection("bases-open-error", {"root": root, "error": str(exc)})
        elif url.path() in ("/native/codex/open-folder", "/native/codex/open-session-folder"):
            self.open_codex_folder(url)
        elif url.path() == "/native/codex/choose-folder":
            ident = QUrlQuery(url).queryItemValue("request")
            path = QFileDialog.getExistingDirectory(self.parent(), "Choose a Codex project folder",
                                                    str(self.codex_picker_root or ""))
            self.publish_selection("codex-project-folder", {"request": ident, "path": path})
        elif url.path() in ("/native/tasks/choose-repository", "/native/tasks/choose-office-config"):
            self.choose_task_path(url)
        elif url.path().startswith("/native/picker/"):
            self.open_picker(url.path())
        else:
            QDesktopServices.openUrl(url)

    def open_codex_folder(self, url):
        query = QUrlQuery(url)
        ident = query.queryItemValue("session")
        from_panel = url.path() == "/native/codex/open-session-folder"
        worktree = not from_panel or query.queryItemValue("worktree") == "1"
        directory = self.codex_directory if worktree else self.codex_session_directory
        request = ("codex-session-folder" if from_panel else "codex-folder", ident)
        if request in self._codex_folders:
            return
        ticket = self._codex_folders[request] = object()
        result = self._codex_folder_result

        def resolve():
            try:
                if directory is None:
                    raise VoiceError("The local Codex folder is unavailable.")
                path = Path(directory(ident))
                if not path.is_absolute() or not path.is_dir():
                    raise VoiceError("The local Codex folder is unavailable.")
            except (VoiceError, OSError, ValueError) as exc:
                result.ready.emit(request, ticket, "", str(exc))
            else:
                result.ready.emit(request, ticket, str(path), "")

        Thread(target=resolve, name="codex-folder-lookup", daemon=True).start()

    @pyqtSlot(object, object, str, str)
    def finish_codex_folder(self, request, ticket, path, error):
        if self._codex_folders.get(request) is not ticket:
            return
        del self._codex_folders[request]
        event, ident = request
        try:
            if path and not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                error = "Windows could not open the Codex folder."
        except OSError as exc:
            error = str(exc)
        self.publish_selection(event, {"session": ident, "error": error})

    @pyqtSlot()
    def cancel_codex_folders(self):
        self._codex_folders.clear()

    def choose_task_path(self, url):
        action = url.path().rsplit("/", 1)[-1]
        start = QUrlQuery(url).queryItemValue("path", QUrl.ComponentFormattingOption.FullyDecoded)
        if action == "choose-repository":
            path = QFileDialog.getExistingDirectory(self.parent(), "Choose the approved repository", start)
        else:
            path, _ = QFileDialog.getOpenFileName(self.parent(), "Choose the Office review configuration", start,
                                                 "JSON files (*.json);;All files (*)")
        self.publish_selection(f"task-settings-{action}", {"path": path})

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
    def __init__(self, origin, token, app, *, choose_recordings=None, choose_prompt=None, explorer=None,
                 codex_directory=None, codex_session_directory=None, allow_web_frame=None, codex_picker_root=None,
                 choose_music_files=None, choose_ocr=None, ocr_picker_root="", bases=None):
        super().__init__()
        self.setWindowTitle("Voice Harness Monitor")
        self.resize(1240, 800)
        self.profile = QWebEngineProfile(app)
        self.web_view = QWebEngineView(self)
        self.web_view.setPage(WorkspacePage(self.profile, QUrl(origin), self.web_view, choose_recordings, choose_prompt,
                                            explorer, codex_directory, codex_session_directory, allow_web_frame,
                                            codex_picker_root=codex_picker_root, choose_music_files=choose_music_files,
                                            choose_ocr=choose_ocr, ocr_picker_root=ocr_picker_root, bases=bases))
        self.web_view.page().fullscreen_requested.connect(self.toggle_fullscreen)
        self.profile.downloadRequested.connect(self.save_bases_csv)
        fullscreen_shortcut = QShortcut(QKeySequence("F11"), self)
        fullscreen_shortcut.setAutoRepeat(False)
        fullscreen_shortcut.activated.connect(self.toggle_fullscreen)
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
        self._replaying_wheel = False
        self.web_view.installEventFilter(self)
        self.web_view.loadFinished.connect(self.loaded)
        self.web_view.renderProcessTerminated.connect(lambda *_: self.loaded(False))
        self._close_attempt = 0
        self._close_deadline = None
        self._allow_close = False
        self._close_confirming = False
        self._close_watchdog = QTimer(self)
        self._close_watchdog.setSingleShot(True)
        self._close_watchdog.setTimerType(Qt.TimerType.PreciseTimer)
        self._close_watchdog.timeout.connect(self._close_timed_out)

    def load_workspace(self):
        self.stack.setCurrentIndex(0)
        self.web_view.load(self.url)

    def save_bases_csv(self, download):
        source = download.url()
        if (source.scheme() != "blob" or not self.web_view.page().workspace_url(QUrl(source.path()))
                or download.mimeType().partition(";")[0].strip().casefold() != "text/csv"):
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Base results", download.suggestedFileName(), "CSV (*.csv)")
        if not path:
            download.cancel()
            return
        destination = Path(path)
        download.setDownloadDirectory(str(destination.parent))
        download.setDownloadFileName(destination.name)
        download.accept()

    def loaded(self, success):
        self.stack.setCurrentIndex(0 if success else 1)
        if success:
            if proxy := self.web_view.focusProxy():
                proxy.installEventFilter(self)
            self._update_fullscreen_control()

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.Wheel and not self._replaying_wheel
                and event.modifiers() == Qt.KeyboardModifier.ShiftModifier):
            angle, pixels = event.angleDelta(), event.pixelDelta()
            delta = angle.y() or angle.x() or pixels.y() or pixels.x()
            if delta:
                # Intercept the gesture before Chromium dispatches it into a frame.
                point = self.web_view.mapFromGlobal(event.globalPosition()) / self.web_view.zoomFactor()
                direction = 1 if delta > 0 else -1
                original = event.clone()

                def deliver_unhandled(handled):
                    if handled or sip.isdeleted(self) or sip.isdeleted(watched) or not watched.isVisible():
                        return
                    self._replaying_wheel = True
                    try:
                        QCoreApplication.sendEvent(watched, original)
                    finally:
                        self._replaying_wheel = False

                self.web_view.page().runJavaScript(
                    f"window.monitorZoomPanel?.({point.x()}, {point.y()}, {direction})", deliver_unhandled)
                return True
        return super().eventFilter(watched, event)

    def toggle_fullscreen(self):
        self.setWindowState(self.windowState() ^ Qt.WindowState.WindowFullScreen)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._update_fullscreen_control()

    def _update_fullscreen_control(self):
        pressed = json.dumps(self.isFullScreen())
        self.web_view.page().runJavaScript(
            f'document.querySelector("#workspace-fullscreen")?.setAttribute("aria-pressed", {pressed})')

    def closeEvent(self, event):
        pending = self._close_deadline is not None or self._close_confirming
        if self._allow_close or (self.stack.currentIndex() != 0 and not pending):
            self.web_view.page().cancel_codex_folders()
            super().closeEvent(event)
            return
        event.ignore()
        if not pending:
            self._close_attempt += 1
            self._close_deadline = monotonic() + CLOSE_SAVE_TIMEOUT
            self.web_view.setEnabled(False)
            self._close_watchdog.start(round(CLOSE_SAVE_TIMEOUT * 1000))
            self._check_close(self._close_attempt)

    def _current_close(self, attempt):
        return not sip.isdeleted(self) and self._close_deadline is not None and attempt == self._close_attempt

    def _check_close(self, attempt):
        if not self._current_close(attempt):
            return
        self.web_view.page().runJavaScript(
            f'window.monitorClose?.({attempt}) ?? "ready"', lambda state: self._finish_close(attempt, state))

    def _close_timed_out(self):
        self._finish_close(self._close_attempt, None)

    def _finish_close(self, attempt, state):
        if not self._current_close(attempt):
            return
        if monotonic() >= self._close_deadline:
            state = None
        if state == "saving":
            QTimer.singleShot(75, lambda: self._check_close(attempt))
            return
        self._close_watchdog.stop()
        self._close_deadline = None
        if state != "ready":
            detail = {
                "files": "Some editor changes could not be saved.",
                "layout": "The working layout could not be saved.",
                "layout-and-files": "The working layout and some editor changes could not be saved.",
            }.get(state, "Monitor could not confirm that the working layout and editor changes were saved.")
            self._close_confirming = True
            try:
                decision = QMessageBox.warning(
                    self, "Unsaved changes", f"{detail} Close Monitor and discard unsaved changes?",
                    QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel)
            finally:
                self._close_confirming = False
            if decision != QMessageBox.StandardButton.Discard:
                self.web_view.setEnabled(True)
                return
        self._allow_close = True
        self.close()
