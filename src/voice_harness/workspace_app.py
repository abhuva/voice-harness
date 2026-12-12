"""Serve the local workspace and relay its Monitor requests to the running host."""

import argparse
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path, PurePosixPath
from secrets import token_urlsafe
import sqlite3
import sys
from threading import Lock, Thread
from time import monotonic

from . import bases_edit
from .bases_query import list_views, query as query_base
from .bases_store import BasesStore
from .bases_yaml import frontmatter_source
from .codex_bridge import CodexBridge
from .code_graph_worker import CodeGraphWorker
from .codex_media import MEDIA_BODY_LIMIT
from .contracts import VoiceError
from .local_files import BASES_IMAGE_TYPES, MARKDOWN_TYPES
from .monitor_ipc import MAX_REQUEST, OPERATOR_COMMANDS, VOICE_COMMANDS, encode, local_exchange, socket_name
from .process_monitor import ProcessReadings, ProcessSampler
from .supernote_import import SupernoteImport
from .workspace_host import WorkspaceHost
from .workspace_explorer import WorkspaceExplorer
from .workspace_documents import DocumentChanged, EDITOR_REQUEST_LIMIT, WorkspaceDocuments
from .workspace_images import IMAGE_REQUEST_LIMIT, WorkspaceImages, cover_preview
from .workspace_layouts import REQUEST_LIMIT, WorkspaceLayouts
from .workspace_navigation import NAVIGATION_LIMIT, NavigationChanged, WorkspaceNavigation
from .workspace_ocr import WorkspaceOCR
from .workspace_preferences import WorkspacePreferences
from .workspace_websites import FRAME_SOURCES, WorkspaceWebsites
from .hannah_tasks import HannahTasks
from .hannah_tasks_remote import HannahTasksRemote
from .task_documents import publish_documents
from .task_prompts import prompt_path
from .task_store import TaskStore, ident


WEB = Path(__file__).with_name("workspace_web")
ASSETS = {
    "/": ("index.html", "text/html"),
    "/workspace.css": ("workspace.css", "text/css"),
    "/workspace_palettes.css": ("workspace_palettes.css", "text/css"),
    "/workspace.js": ("workspace.js", "text/javascript"),
    "/web_viewer.js": ("web_viewer.js", "text/javascript"),
    "/web_viewer.css": ("web_viewer.css", "text/css"),
    "/music_player.js": ("music_player.js", "text/javascript"),
    "/music_player.css": ("music_player.css", "text/css"),
    "/codex_panel.js": ("codex_panel.js", "text/javascript"),
    "/codex.css": ("codex.css", "text/css"),
    "/codex_manager.js": ("codex_manager.js", "text/javascript"),
    "/agent_skills.js": ("agent_skills.js", "text/javascript"),
    "/agent_skills.css": ("agent_skills.css", "text/css"),
    "/processes.js": ("processes.js", "text/javascript"),
    "/processes.css": ("processes.css", "text/css"),
    "/file_explorer.js": ("file_explorer.js", "text/javascript"),
    "/file_explorer.css": ("file_explorer.css", "text/css"),
    "/code_graph.js": ("code_graph.js", "text/javascript"),
    "/code_graph_canvas.js": ("code_graph_canvas.js", "text/javascript"),
    "/code_graph.css": ("code_graph.css", "text/css"),
    "/bases.js": ("bases.js", "text/javascript"),
    "/bases_controls.js": ("bases_controls.js", "text/javascript"),
    "/bases_grid.js": ("bases_grid.js", "text/javascript"),
    "/bases_map.js": ("bases_map.js", "text/javascript"),
    "/bases_map_frame.html": ("bases_map_frame.html", "text/html"),
    "/bases_map_frame.js": ("bases_map_frame.js", "text/javascript"),
    "/bases_map_frame.css": ("bases_map_frame.css", "text/css"),
    "/vendor/maplibre-gl.js": ("vendor/maplibre-gl.js", "text/javascript"),
    "/vendor/maplibre-gl.css": ("vendor/maplibre-gl.css", "text/css"),
    "/bases_cell.js": ("bases_cell.js", "text/javascript"),
    "/bases_render.js": ("bases_render.js", "text/javascript"),
    "/bases.css": ("bases.css", "text/css"),
    "/vendor/lucide-bases.svg": ("vendor/lucide-bases.svg", "image/svg+xml"),
    "/file_editor.js": ("file_editor.js", "text/javascript"),
    "/file_editor.css": ("file_editor.css", "text/css"),
    "/tasks.js": ("tasks.js", "text/javascript"),
    "/hannah_tasks.js": ("hannah_tasks.js", "text/javascript"),
    "/task_settings.js": ("task_settings.js", "text/javascript"),
    "/tasks.css": ("tasks.css", "text/css"),
    "/supernote.js": ("supernote.js", "text/javascript"),
    "/supernote.css": ("supernote.css", "text/css"),
    "/ocr.js": ("ocr.js", "text/javascript"),
    "/ocr.css": ("ocr.css", "text/css"),
    "/workspace_controls.js": ("workspace_controls.js", "text/javascript"),
    "/workspace_desktop.js": ("workspace_desktop.js", "text/javascript"),
    "/workspace_images.js": ("workspace_images.js", "text/javascript"),
    "/workspace_minimap.js": ("workspace_minimap.js", "text/javascript"),
    "/workspace_navigation.js": ("workspace_navigation.js", "text/javascript"),
    "/navigation_panels.js": ("navigation_panels.js", "text/javascript"),
    "/workspace_navigation.css": ("workspace_navigation.css", "text/css"),
    "/workspace_layout.js": ("workspace_layout.js", "text/javascript"),
    "/workspace_map.js": ("workspace_map.js", "text/javascript"),
    "/workspace_themes.js": ("workspace_themes.js", "text/javascript"),
    "/workspace_ui.js": ("workspace_ui.js", "text/javascript"),
    "/workspace_switcher.js": ("workspace_switcher.js", "text/javascript"),
    "/workspace_groups.js": ("workspace_groups.js", "text/javascript"),
    "/view.js": ("view.js", "text/javascript"),
    "/nodes.js": ("nodes.js", "text/javascript"),
    "/activity.js": ("activity.js", "text/javascript"),
    "/configuration.js": ("configuration.js", "text/javascript"),
    "/voice.js": ("voice.js", "text/javascript"),
    "/host.js": ("host.js", "text/javascript"),
    "/operator_forms.js": ("operator_forms.js", "text/javascript"),
    "/sessions.js": ("sessions.js", "text/javascript"),
    "/session_audio.js": ("session_audio.js", "text/javascript"),
    "/session_markdown.js": ("session_markdown.js", "text/javascript"),
    "/session_profile.js": ("session_profile.js", "text/javascript"),
    "/local_model.js": ("local_model.js", "text/javascript"),
    "/cloud_model.js": ("cloud_model.js", "text/javascript"),
    "/operator_panels.js": ("operator_panels.js", "text/javascript"),
    "/diagnostics.js": ("diagnostics.js", "text/javascript"),
    "/vendor/trellis.js": ("vendor/trellis.js", "text/javascript"),
    "/vendor/trellis.css": ("vendor/trellis.css", "text/css"),
    "/vendor/LICENSE.md": ("vendor/LICENSE.md", "text/plain"),
    "/vendor/LICENSE-NONCOMMERCIAL.md": ("vendor/LICENSE-NONCOMMERCIAL.md", "text/plain"),
    "/vendor/LICENSE-COMMERCIAL.md": ("vendor/LICENSE-COMMERCIAL.md", "text/plain"),
}
COMMANDS = {"/api/routing": "save_routing", "/api/phone-output": "save_phone"}


def monitor_exchange(root, command, argument=None):
    return local_exchange(socket_name(root), command, argument)


class WorkspaceServer(ThreadingHTTPServer):
    def __init__(self, root, assets=None, *, music=None):
        self.explorer = WorkspaceExplorer(root)
        self.code_graph = CodeGraphWorker(root)
        self.bases = BasesStore(root / "var")
        self.tasks = TaskStore(root.resolve() / "var" / "tasks")
        self.hannah_tasks = HannahTasks(root.resolve() / "var")
        self.documents = WorkspaceDocuments(self.explorer, readonly=self.tasks.documents)
        super().__init__(("127.0.0.1", 0), WorkspaceHandler)
        self.root = root
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.token = token_urlsafe(32)
        self.layouts = WorkspaceLayouts(root / "var" / "workspace-layout.json")
        self.websites = WorkspaceWebsites(root / "var" / "monitor-websites.json", self.server_port)
        self.navigation = WorkspaceNavigation(root / "var" / "monitor-navigation.json")
        self.images = WorkspaceImages(root / "var" / "monitor-images")
        self.music = music
        self.preferences = WorkspacePreferences(root / "var" / "monitor-settings.json", self.layouts.legacy_theme)
        self.host = WorkspaceHost(root, assets, monitor_exchange)
        self.codex = CodexBridge(root / "var")
        self.processes = ProcessReadings(ProcessSampler(root.resolve(), self.voice_processes, self.codex.local_processes))
        self.supernote = SupernoteImport(root / "var" / "supernote" / "inbox.sqlite3")
        self.ocr = WorkspaceOCR(root / "var" / "ocr")
        self.import_lock = Lock()
        self.import_selection = None
        self.prompt_file = None

    def server_close(self):
        self.processes.close()
        self.code_graph.close()
        self.supernote.close()
        self.ocr.close()
        self.explorer.close()
        super().server_close()

    def voice_processes(self):
        try:
            try:
                return monitor_exchange(self.root, "processes")
            except VoiceError as exc:
                if str(exc) != "Unsupported Monitor command.":
                    return None
                return monitor_exchange(self.root, "snapshot")
        except (OSError, ValueError, VoiceError):
            return None

    def select_prompt_file(self, path):
        with self.import_lock:
            self.prompt_file = Path(path)

    def read_prompt_file(self):
        with self.import_lock:
            path = self.prompt_file
        if path is None:
            raise VoiceError("Choose a system prompt file first.")
        try:
            with path.open("rb") as file:
                data = file.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise VoiceError("Use a system prompt file of up to 1 MiB.")
            return {"name": path.name, "text": data.decode("utf-8-sig")}
        except (OSError, UnicodeError):
            raise VoiceError("Could not read the selected UTF-8 prompt file.") from None

    def select_recordings(self, paths):
        if len(encode({"command": "import_recordings", "argument": paths})) >= 64 * 1024:
            raise VoiceError("Choose fewer recordings per import.")
        token = token_urlsafe(24)
        with self.import_lock:
            self.import_selection = (token, paths, monotonic() + 60)
        return token

    def take_recordings(self, token):
        with self.import_lock:
            selection = self.import_selection
            if selection is None or token != selection[0] or monotonic() > selection[2]:
                raise VoiceError("Select the recordings again to import them.")
            self.import_selection = None
            return selection[1]

class WorkspaceHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *_):
        pass

    def send(self, code, body, mime):
        try:
            self.send_response(code)
            self.send_header("Content-Type", f"{mime}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if self.path == "/bases_map_frame.html":
                policy = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                          "img-src data: blob: https:; connect-src https:; worker-src blob:; "
                          "frame-ancestors 'self'; base-uri 'none'; sandbox allow-scripts")
            else:
                policy = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                          "img-src 'self' data: https: http:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
                          + (f"; frame-src 'self' {FRAME_SOURCES}" if mime == "text/html" else ""))
            self.send_header("Content-Security-Policy", policy)
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def json(self, code, data):
        self.send(code, json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode(), "application/json")

    def local(self):
        return (self.headers.get_all("Host") == [f"127.0.0.1:{self.server.server_port}"]
                and self.headers.get_all("Origin") in (None, [self.server.origin]))

    def authorized(self):
        authorization = self.headers.get_all("Authorization")
        return (self.local() and authorization is not None and len(authorization) == 1
                and compare_digest(authorization[0].encode("latin-1"), f"Bearer {self.server.token}".encode()))

    def do_GET(self):
        if not self.local():
            return self.json(403, {"error": "This workspace requires a local connection."})
        if self.path in ASSETS:
            path, mime = ASSETS[self.path]
            return self.send(200, (WEB / path).read_bytes(), mime)
        if self.path.startswith("/api/codex/"):
            if not self.authorized():
                return self.json(403, {"error": "Open the workspace from the Monitor launcher."})
            return self.server.codex.relay(self)
        if self.path == "/api/ocr" or self.path.startswith("/api/ocr/"):
            if not self.authorized():
                return self.json(403, {"error": "Open the workspace from the Monitor launcher."})
            try:
                if self.path == "/api/ocr":
                    return self.json(200, self.server.ocr.current())
                job, extension = self.path.removeprefix("/api/ocr/").split("/")
                return self.json(200, self.server.ocr.result(job, extension))
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
            except ValueError:
                return self.json(400, {"error": "Invalid OCR result request."})
            except OSError:
                return self.json(500, {"error": "Could not read the local OCR result."})
        if self.path == "/api/supernote" or self.path.startswith("/api/supernote/page/"):
            if not self.authorized():
                return self.json(403, {"error": "Open the workspace from the Monitor launcher."})
            try:
                if self.path == "/api/supernote":
                    return self.json(200, self.server.supernote.current())
                note, revision, index = self.path.removeprefix("/api/supernote/page/").split("/")
                return self.json(200, self.server.supernote.page(note, revision, int(index)))
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
            except ValueError:
                return self.json(400, {"error": "Invalid Supernote page request."})
            except (OSError, sqlite3.Error):
                return self.json(500, {"error": "Could not read the local Supernote inbox."})
        image_request = self.path.startswith("/api/workspace-images/")
        if not image_request and self.path not in ("/api/state", "/api/layout", "/api/workspaces", "/api/host", "/api/operator",
                             "/api/prompt-file", "/api/ui-settings", "/api/explorer", "/api/navigation",
                             "/api/navigation/dock", "/api/module-catalog", "/api/tasks", "/api/hannah-tasks", "/api/code-graph",
                             "/api/web-viewer", "/api/processes", "/api/music-player"):
            return self.json(404, {"error": "Unknown workspace path."})
        if not self.authorized():
            return self.json(403, {"error": "Open the workspace from the Monitor launcher."})
        if image_request:
            try:
                return self.json(200, self.server.images.read(self.path.removeprefix("/api/workspace-images/")))
            except (FileNotFoundError, ValueError):
                return self.json(404, {"error": "The saved image is unavailable."})
            except OSError:
                return self.json(500, {"error": "Could not read the saved image."})
        if self.path == "/api/music-player":
            return self.music_request()
        if self.path == "/api/processes":
            return self.json(200, self.server.processes.read())
        if self.path == "/api/code-graph":
            try:
                return self.json(200, self.server.code_graph.current())
            except (OSError, sqlite3.Error):
                return self.json(503, {"error": "Could not read the local code graph index."})
        if self.path == "/api/tasks":
            try:
                self.server.tasks.prepare()
                return self.json(200, self.server.tasks.snapshot(summary=True))
            except (OSError, sqlite3.Error, VoiceError):
                return self.json(503, {"error": "The task store is unavailable. Try again shortly."})
        if self.path == "/api/hannah-tasks":
            try:
                tasks = HannahTasksRemote.configured(self.server.root / "var" / "hannah-tasks-remote.json",
                                                     self.server.hannah_tasks)
                return self.json(200, tasks.snapshot())
            except VoiceError as exc:
                return self.json(503, {"error": str(exc)})
            except (OSError, sqlite3.Error):
                return self.json(503, {"error": "Hannah Tasks is unavailable."})
        if self.path == "/api/module-catalog":
            try:
                return self.json(200, self.server.navigation.catalog())
            except (OSError, ValueError):
                return self.json(500, {"error": "Could not load the Modules catalog."})
        if self.path in ("/api/navigation", "/api/navigation/dock"):
            try:
                navigation = self.server.navigation
                return self.json(200, navigation.read_dock() if self.path.endswith("/dock") else navigation.read())
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
            except OSError:
                return self.json(500, {"error": "Could not read the saved sidebar navigation."})
        if self.path == "/api/explorer":
            try:
                return self.json(200, self.server.explorer.current())
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
        if self.path == "/api/ui-settings":
            try:
                return self.json(200, self.server.preferences.read())
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
            except OSError:
                return self.json(500, {"error": "Could not read the Monitor settings."})
        if self.path == "/api/web-viewer":
            try:
                return self.json(200, self.server.websites.read())
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
            except OSError:
                return self.json(500, {"error": "Could not read the saved Web Viewer shortcuts."})
        if self.path in ("/api/layout", "/api/workspaces"):
            try:
                workspaces = self.server.layouts.read()
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
            except OSError:
                return self.json(500, {"error": "Could not read the saved workspaces."})
            return self.json(200, {"layout": workspaces["layout"]} if self.path == "/api/layout" else workspaces)
        if self.path == "/api/host":
            return self.json(200, {"host": self.server.host.status()})
        if self.path == "/api/operator":
            return self.exchange("operator_state")
        if self.path == "/api/prompt-file":
            try:
                return self.json(200, self.server.read_prompt_file())
            except VoiceError as exc:
                return self.json(409, {"error": str(exc)})
        return self.exchange("snapshot")

    def do_PUT(self):
        if not self.authorized():
            return self.json(403, {"error": "Open the workspace from the Monitor launcher."})
        voice = self.path.removeprefix("/api/voice/") if self.path.startswith("/api/voice/") else None
        operator = self.path.removeprefix("/api/operator/") if self.path.startswith("/api/operator/") else None
        layout_request = self.path == "/api/workspaces"
        codex_request = self.path.startswith("/api/codex/")
        if (not layout_request and not codex_request
                and self.path not in ("/api/host", "/api/ui-settings", "/api/explorer", "/api/editor", "/api/navigation",
                                      "/api/tasks", "/api/hannah-tasks", "/api/supernote", "/api/workspace-images", "/api/code-graph", "/api/bases",
                                      "/api/web-viewer", "/api/music-player", "/api/ocr")
                and self.path not in COMMANDS
                and voice not in VOICE_COMMANDS and operator not in OPERATOR_COMMANDS):
            return self.json(404, {"error": "Unknown workspace path."})
        limit = REQUEST_LIMIT if layout_request else MAX_REQUEST if operator else 64 * 1024
        if codex_request and self.path.endswith("/send-media"):
            limit = MEDIA_BODY_LIMIT
        if self.path == "/api/editor":
            limit = EDITOR_REQUEST_LIMIT
        elif self.path == "/api/navigation":
            limit = NAVIGATION_LIMIT
        elif self.path == "/api/workspace-images":
            limit = IMAGE_REQUEST_LIMIT
        elif self.path == "/api/bases":
            limit = 6 * bases_edit.YAML_LIMIT + 1024
        try:
            lengths = self.headers.get_all("Content-Length") or []
            if (self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding")
                    or len(lengths) != 1 or not 0 < (size := int(lengths[0])) <= limit):
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if codex_request:
                if not isinstance(data, dict):
                    raise ValueError
                return self.server.codex.relay(self, data)
            if self.path == "/api/workspaces":
                return self.json(200, self.server.layouts.change(data))
            if self.path == "/api/ui-settings":
                return self.json(200, self.server.preferences.change(data))
            if self.path == "/api/navigation":
                return self.json(200, self.server.navigation.save(data))
            if self.path == "/api/web-viewer":
                return self.json(200, self.server.websites.change(data))
            if self.path == "/api/music-player":
                return self.music_request(change=True, data=data)
            if self.path == "/api/workspace-images":
                return self.json(200, self.server.images.save(data))
            if self.path == "/api/explorer":
                return self.json(200, self.server.explorer.change(data))
            if self.path == "/api/code-graph":
                if not isinstance(data, dict):
                    raise ValueError
                graph = self.server.code_graph
                action = data.get("action")
                if action == "start":
                    return self.json(202, graph.start(data.get("revision")))
                if action == "cancel":
                    return self.json(200, graph.cancel())
                if action == "explorer":
                    root, parts = self.server.explorer.file_entry(data.get("entry"))
                    if root != graph.index.root or not parts:
                        raise VoiceError("Select a file in the Monitor checkout to open its code graph.")
                    return self.json(200, {"path": "/".join(parts)})
                return self.json(200, graph.index.query(data))
            if self.path == "/api/tasks":
                return self.task_command(data)
            if self.path == "/api/hannah-tasks":
                tasks = HannahTasksRemote.configured(self.server.root / "var" / "hannah-tasks-remote.json",
                                                     self.server.hannah_tasks)
                return self.json(200, tasks.change(data, source="Marc"))
            if self.path == "/api/ocr":
                result = self.server.ocr.change(data)
                return self.json(202 if data["action"] == "start" else 200, result)
            if self.path == "/api/bases":
                return self.json(200, self.bases_command(data))
            if self.path == "/api/supernote":
                try:
                    return self.json(200, self.server.supernote.change(data))
                except (OSError, sqlite3.Error):
                    return self.json(500, {"error": "Could not update the local Supernote inbox."})
            if self.path == "/api/editor":
                if isinstance(data, dict) and data.get("action") == "follow-codex":
                    root = self.server.codex.local_session_root(data.get("session"))
                    return self.json(200, self.server.documents.open_codex_link(
                        root, data.get("destination"), data.get("wiki")))
                return self.json(200, self.server.documents.change(data))
            if self.path == "/api/host":
                if data not in ("start", "stop"):
                    raise ValueError
                host = self.server.host
                return self.json(200, {"host": host.start() if data == "start" else host.stop()})
            if voice in VOICE_COMMANDS:
                if voice == "import_recordings":
                    data = self.server.take_recordings(data)
                return self.exchange(voice, data)
            if operator in OPERATOR_COMMANDS:
                return self.exchange(operator, data)
            return self.exchange(COMMANDS[self.path], data)
        except DocumentChanged as exc:
            return self.json(409, {"error": str(exc), "code": "file-changed"})
        except NavigationChanged as exc:
            return self.json(409, {"error": str(exc), "code": "navigation-changed"})
        except VoiceError as exc:
            return self.json(409, {"error": str(exc)})
        except (ValueError, RecursionError):
            return self.json(400, {"error": "Invalid workspace request."})
        except (OSError, sqlite3.Error):
            return self.json(500, {"error": "Could not read or save workspace settings."})

    def music_request(self, *, change=False, data=None):
        music = self.server.music
        if music is None:
            return self.json(503, {"error": "The music player is unavailable."})
        try:
            return self.json(200, music.change(data) if change else music.read())
        except (OSError, sqlite3.Error):
            return self.json(500, {"error": "Could not read or save the local playlist."})
        except VoiceError as exc:
            return self.json(409, {"error": str(exc)})

    def bases_command(self, data):
        if not isinstance(data, dict):
            raise ValueError
        store = self.server.bases
        action, root = data.get("action"), data.get("root")
        if root is not None and not isinstance(root, str):
            raise ValueError
        if action == "status":
            return store.status(root)
        if action == "add-root":
            return {"root": store.add(data.get("directory"))}
        if action == "remove-root":
            store.remove(root)
            return {}
        if action in ("query", "results"):
            context = data.get("context")
            if data.get("contextDocument"):
                directory, parts = self.server.documents.entry_for(data["contextDocument"])
                context_root, relative = bases_edit.document_context(store, directory.joinpath(*parts))
                if context_root != root:
                    raise VoiceError("The active document belongs to a different Bases folder.")
                context = relative
            return query_base(store, root, data.get("base"), view=data.get("view", 0),
                              page=data.get("page", 0), sort=data.get("sort"), editing=True,
                              context=context, seed=data.get("seed"), source=data.get("source"),
                              search=data.get("search", ""), export=action == "results")
        if action == "views":
            return {"views": list_views(store, root, data.get("base"))}
        if action == "configuration":
            return bases_edit.configuration(store, root, data.get("base"))
        if action == "change-configuration":
            return bases_edit.change_configuration(store, root, data.get("base"), data, self.server.documents.readonly)
        if action == "create-base":
            if data.get("document"):
                directory, parts = self.server.documents.entry_for(data["document"])
                root, host = bases_edit.document_context(store, directory.joinpath(*parts))
                name = data.get("path")
                if not isinstance(name, str) or any(character in name for character in "/\\[]#|"):
                    raise VoiceError("Use a filename without path or wikilink delimiters.")
                relative = str(PurePosixPath(host).parent / name)
                return bases_edit.create_base(store, root, relative, self.server.documents.readonly)
            return bases_edit.create_base(store, root, data.get("path"), self.server.documents.readonly)
        if action == "create-note":
            return bases_edit.create_note(store, root, data.get("base"), data, self.server.documents.readonly)
        if action == "move-card":
            return bases_edit.move_card(store, root, data.get("base"), data, self.server.documents.readonly)
        if action == "embed-query":
            directory, parts = self.server.documents.entry_for(data.get("document"))
            root, path = bases_edit.document_context(store, directory.joinpath(*parts))
            destination = data.get("destination")
            base, view = bases_edit.embedded_base(store, root, path, destination) if destination else (None, 0)
            return {**query_base(store, root, base, view=data.get("view", view), page=data.get("page", 0),
                                 context=path, source=data.get("source"), seed=data.get("seed"), editing=True),
                    "root": root, "base": base}
        if action == "properties":
            return bases_edit.properties(store, root, data.get("base"), data.get("view"))
        if action == "change-layout":
            return bases_edit.change_layout(store, root, data.get("base"), data.get("view"), data,
                                            self.server.documents.readonly)
        if action == "note-property":
            return bases_edit.note_property(store, root, data.get("path"), data.get("property"))
        if action == "change-note-property" and "value" in data:
            return bases_edit.change_note_property(store, root, data.get("path"), data.get("property"),
                                                   data, self.server.documents.readonly)
        if action == "change-cells":
            return bases_edit.change_cells(store, root, data.get("edits"), self.server.documents.readonly)
        if action == "suggestions":
            return bases_edit.suggestions(store, root, data.get("property"), data.get("kind"), data.get("search"))
        if action == "cover":
            _, _, image = store.entry_path(root, data.get("path"), BASES_IMAGE_TYPES)
            return cover_preview(image)
        if action == "note-preview":
            _, _, path = store.entry_path(root, data.get("path"), MARKDOWN_TYPES)
            with path.open("rb") as stream:
                frontmatter_source(stream)
                return {"text": stream.read(2048).decode("utf-8-sig", errors="replace").strip()}
        if action == "open-note":
            directory, parts, _ = store.entry_path(root, data.get("path"), MARKDOWN_TYPES)
            fragment = data.get("fragment", "")
            if not isinstance(fragment, str) or len(fragment) > 2048:
                raise ValueError
            return {**self.server.documents.open_managed(directory, parts), "fragment": fragment}
        raise ValueError

    def task_command(self, data):
        if not isinstance(data, dict):
            raise ValueError
        store = self.server.tasks
        store.prepare()
        action = data.get("action")
        if action == "open-inbox":
            return self.json(200, self.server.documents.open_managed(store.directory, ("inbox.md",)))
        if action == "detail":
            return self.json(200, store.detail(data.get("id")))
        if action == "prompt-list":
            return self.json(200, store.prompt_choices())
        if action == "open-prompt":
            path = prompt_path(store.prompts, data.get("name"))
            return self.json(200, self.server.documents.open_managed(store.prompts, (path.name,)))
        if action == "activate-prompt":
            return self.json(200, store.activate_prompt(data.get("name"), data.get("revision")))
        if action == "open-task":
            path = publish_documents(store, ident(data.get("id")))
            return self.json(200, self.server.documents.open_managed(store.directory, ("documents", path.name)))
        if action == "process-inbox":
            result = store.process_inbox()
        else:
            result = store.change(data)
        try:
            publish_documents(store)
        except (OSError, sqlite3.Error, VoiceError):
            result["warning"] = " ".join(filter(None, (result.get("warning"),
                "Work was saved. Markdown documents will refresh when opened.")))
        return self.json(200, result)

    def exchange(self, command, argument=None):
        try:
            snapshot = monitor_exchange(self.server.root, command, argument)
        except VoiceError as exc:
            return self.json(409, {"error": str(exc)})
        except OSError:
            return self.json(503, {"error": "Waiting for the local harness."})
        except (ValueError, KeyError, TypeError):
            return self.json(502, {"error": "The local harness returned an invalid response."})
        return self.json(200, {"snapshot": snapshot})


def monitor_qt_args(program, *, software_rendering, windows):
    if software_rendering:
        return [program, "--webEngineArgs", "--disable-gpu"]
    if windows:
        # QTBUG-151620: the Windows texture-sharing path can retain a texture
        # for each frame. Let Chromium send software-composited frames to Qt.
        return [program, "--webEngineArgs", "--disable-gpu-compositing"]
    return [program]


def main():
    parser = argparse.ArgumentParser(description="Open the Voice Harness Monitor workspace.")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Directory used by the running harness")
    parser.add_argument("--assets", type=Path, help="Windows speech bundle for a host started from Monitor")
    parser.add_argument("--software-rendering", action="store_true", help="Render Monitor without Chromium GPU acceleration")
    args = parser.parse_args()
    from PyQt6 import sip
    from PyQt6.QtWidgets import QApplication, QMessageBox

    try:
        from .workspace_window import WorkspaceWindow
    except ImportError:
        app = QApplication([sys.argv[0]])
        QMessageBox.critical(None, "Voice Harness Monitor",
                             "The Monitor window requires Qt WebEngine. Run scripts/setup-monitor.ps1.")
        return 1

    from .workspace_music import WorkspaceMusic

    app = QApplication(monitor_qt_args(sys.argv[0], software_rendering=args.software_rendering,
                                       windows=sys.platform == "win32"))
    app.setApplicationDisplayName("Voice Harness Monitor")
    root = args.root.resolve()
    music = WorkspaceMusic(root)
    with WorkspaceServer(root, args.assets.resolve() if args.assets else None, music=music) as server:
        window = WorkspaceWindow(server.origin, server.token, app, choose_recordings=server.select_recordings,
                                 choose_prompt=server.select_prompt_file, explorer=server.explorer,
                                 codex_directory=server.codex.local_worktree_root,
                                 codex_session_directory=server.codex.local_session_root,
                                 allow_web_frame=server.websites.allows_frame, codex_picker_root=server.root,
                                 choose_music_files=music.select, choose_ocr=server.ocr.select,
                                 ocr_picker_root=server.ocr.picker_root, bases=server.bases)
        listener = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        listener.start()
        try:
            window.show()
            window.load_workspace()
            return app.exec()
        finally:
            sip.delete(window)
            server.shutdown()
            listener.join()
            server.host.close()


if __name__ == "__main__":
    sys.exit(main())
