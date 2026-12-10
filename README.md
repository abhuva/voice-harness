# Voice Harness

[Read the Voice Harness documentation](https://abhuva.github.io/voice-harness/)

A Windows harness for saved text and voice conversations, with a Trellis workspace
for operation and monitoring. The voice host and Codex session service run
independently of Monitor. Approved Tailnet workers can run speech recognition,
synthesis, JevOS scoring, and local text completion.

## Start on Windows

1. Open **Start Voice Harness.bat** or **Start Monitor.bat**. When the Monitor
   runtime is missing, the launcher sets it up with `uv`.
   [Monitor setup](docs/operations.md#monitor)
2. To run the voice host, install the speech bundle under `var` or the sibling
   `kindroid/var`. Use `-Assets` on `scripts/start.ps1` to select another
   bundle. For voice and chat, click the red **Stopped** status in the top bar.
   The green **Connected** status opens the shutdown confirmation for a
   headless host. [Monitor controls](docs/operations.md#monitor)
3. Use **Chat → Profile** to open or create a conversation and **Chat → Kindroid Hannah**
   to send a message or start a call. Desktop text, desktop voice, and phone
   calls can continue the same session. [Sessions and profiles](docs/operations.md#reply-profiles) · [Android app](docs/operations.md#use-kindroid-hannah-on-android) · [Browser phone calls](docs/operations.md#browser-phone-calls)

## In Monitor

- **Workspace.** Open panels from the sidebar, then dock, stack, or group
  them. Monitor resumes your working layout when you reopen it. Use
  **Save workspace** to update a named layout and **Save map** to keep the
  Workspace Map arrangement. [Workspace layouts and themes](docs/operations.md#named-workspaces)
- **Code Graph.** Index a Git commit to explore Python imports, calls, and
  architecture findings. [Code Graph](docs/operations.md#code-graph)
- **Bases.** Open and edit saved `.base` views over files and Markdown frontmatter in approved local
  folders. [Bases](docs/operations.md#bases)
- **Web Viewer.** Open a local website in a dockable panel and switch between
  saved sites from the **Bookmarks** menu. [Web Viewer](docs/operations.md#web-viewer)
- **Music Player.** Add several local MP3s at once and play them from a saved playlist.
  [Music Player](docs/operations.md#music-player)
- **Voice and monitoring.** Set speech models under **Voice** and review
  resources, live stages, and saved routes in **Nodes**, **Timeline**, **Log**,
  **Diagnostics**, and **Routing**. [Speech and voice cloning](docs/operations.md#tts-and-voice-cloning) · [Nodes and activity](docs/operations.md#nodes-and-activity)
- **Processes.** Inspect the local Voice Harness services, Codex sessions, and
  model workers with their PIDs and resource readings. [Processes](docs/operations.md#processes)
- **Agent sessions.** **Codex → New Codex panel** creates a session on this
  machine or a configured Office PC. Use **Codex → Session Manager** to reopen
  sessions and review local worktree cleanup. **Codex → Agent Skills** shows
  discovered skills and their instructions. **Hermes → Hermes Chat** connects
  to a configured Hermes gateway. [Codex sessions](docs/operations.md#codex-sessions) · [Hermes chat](docs/operations.md#hermes-chat)
- **Planning.** Write ideas and requests in **Planning → Inbox**. Open **Tasks**
  to manage priorities, dependencies, and results. Use **Task Settings** to choose
  a planning model and prompt, and enable background work for a scoped project.
  [Task planning](docs/operations.md#task-planning)
- **Local models and Office review.** Test prompts in **Chat → Local Model**
  or use a saved profile in **Kindroid Hannah**. Office Pi review runs a separate
  job over selected committed files. [Text completion](docs/operations.md#text-completion) · [Office Pi review](docs/operations.md#office-pi-review)

## Develop

Read [AGENTS.md](AGENTS.md) and the [documentation map](docs/README.md).
Use `.\scripts\test.ps1` for offline tests. The verification guide lists
full-suite batches, installed model checks, and native client acceptance.
[Verification](docs/operations.md#verification)

## Build the documentation

The Markdown under [docs/](docs/README.md) is the source for the Zensical site.
From PowerShell, create a documentation environment and build the site.

```powershell
py -3.13 -m venv var/docs-venv
.\var\docs-venv\Scripts\python.exe -m pip install -r requirements-docs.txt
.\var\docs-venv\Scripts\zensical.exe build --clean
```

Run `zensical serve` from that environment for a local preview at
`http://127.0.0.1:8767/`. The GitHub Actions workflow builds and deploys the
site on pushes to `main`.
