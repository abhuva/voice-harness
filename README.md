# Voice Harness

[Read the Voice Harness documentation](https://abhuva.github.io/voice-harness/)

A Windows harness for durable text and voice sessions with local and cloud models.
It can transcribe speech and synthesize replies on the call host or an approved
Tailnet worker. Desktop text, desktop voice, and phone calls over private Tailscale Serve can continue the same saved session.

## Start on Windows

1. Keep the existing Windows speech bundle in the sibling `kindroid/var` directory
   or restore it in this repository's `var` directory. Double-click
   **Start Voice Harness.bat**, or run `.\scripts\start.ps1 -Assets 'D:\voice-bundle'`
   to specify a different bundle. In Monitor, click the red **Stopped** status
   in the top bar to start the harness.
   On a new installation, run `.\scripts\setup-monitor.ps1` first.
   See [setup and operation](docs/operations.md) for the expected layout.
2. Open the workspace sidebar with the button at the top left. Save a profile
   in **Chat → Local Model** or **Chat → Cloud Model**. The
   built-in Kindroid profile uses `KINDROID_AI_ID` and `KINDROID_API_KEY` from
   the host’s local `.env`. Open **Chat → Profile** to select a conversation or
   create one using a model profile and optional prompt profile. Open
   **Chat → Sessions** for the conversation and call controls.
3. Type a message and click **Send**, or click **Call** and speak when the status
   shows **Listening**. Pause to send the turn. The session saves both kinds of turns.
   The microphone stays open, and speech recognition loads on demand by default. During a
   reply, about three seconds of sustained speech interrupts Kindroid and keeps audio from
   the start of your utterance. If a dropout drops the current draft, pause and
   speak again in the same call. **Stop** ends the call.
   If the app asks you to check delivery, review the outcome with the provider used
   for that turn and click **I checked delivery** to enable a new call.

Open **Chat → Sound Control** for live speed and EQ controls and mute for the
next call. **Save playback settings** keeps those choices across restarts.
**Chat → dB Meters** shows microphone and output levels. In Monitor, open **Voice → SST**,
clear **Load recognizer on demand and unload after silence** to load at call
startup and keep the model warm after **Stop**. The tab also controls pause timing
and interruption. Click **Save SST settings** to use the selected recognizer and
timing for the next call and across restarts.
On first run the window uses the
existing bundle's saved chat settings when available. Run
`.\scripts\setup-barge-in.ps1` once for speaker echo cancellation with the portable
Windows bundle. The **SST** tab can turn interruptions off or require
estimated RAM checks before speech work starts.

Fluid Speech Pro also offers **CPU** and **GPU (Vulkan)** in **SST → Recognition
device**. The GPU option uses the optional local Windows Vulkan bundle.
See [Fluid Speech Pro on Vulkan](docs/operations.md#fluid-speech-pro-on-vulkan).

In Monitor's **Voice → TTS**, choose Pocket TTS 18M REFL, Pocket TTS 7M REFL, or Silencio-2 English, a compatible voice,
and a **Synthesis device**. **Speak preview** uses the current selection. Click
**Save TTS settings** to use it for calls and across restarts. The tab shows
the saved call voice and device alongside any unsaved changes. When TTS is
routed to an approved worker, the worker synthesizes the preview and the host
plays the audio. The tab shows the worker’s installed voices and settings. See
[model routing](docs/operations.md#model-routing) and the
[CUDA setup and per-model readings](docs/operations.md#pocket-tts-on-cuda).
In Monitor's **Voice → Voice cloning**, import recordings, choose one to eight clips, and click
**Clone and save new preset**. Cloning runs locally, and your clone appears in the 18M voice list.
See [setup and operation](docs/operations.md) for the recording formats and storage paths.

Open **Start Voice Harness.bat** or **Start Monitor.bat**.
The Trellis workspace opens in its own Windows window and connects to the
running host. For first-time setup, run `.\scripts\setup-monitor.ps1`.
Click the green **Connected** status in the top bar and choose **Yes** to stop
the headless host.
Open **Workspace Map** in the bottom status bar to arrange and enter your
saved workspaces. Use **Save workspace** in the workspace name menu to keep
an arrangement or **Save map** to keep your tile layout.
Dock **Nodes**, **Timeline**, and **Log** beside each other or zoom into one.
**Diagnostics** shows recent jobs, model readings, and call timings.
**Routing** assigns SST, TTS,
Jevos, and text completion to this machine, an approved worker on Tailscale, or
**Automatic**.
With a named worker selected, the SST, TTS, and Jevos tabs show its available
choices and let authorized clients edit its defaults.
In **JevOS**, set the yes/no questions and choose
**CPU (OpenVINO)** or **GPU (Vulkan)**. **Save Jevos settings** applies the
**Enable Jevos decision scoring** switch. The JevOS heatmap shows up to 100 scored
samples from three-message windows. See [Monitor](docs/operations.md#monitor)
and [model routing](docs/operations.md#model-routing).

Open **Codex → New Codex panel** in Monitor for an independent coding session.
Monitor starts the local Codex service on demand.
Open the panel again to run multiple sessions or reconnect to a saved one.
See [Codex sessions](docs/operations.md#codex-sessions) for local and Office PC setup.

Open **Settings** in the Monitor workspace for phone links and playback settings.
The phone can use **Push to talk** or **Hands-free · WebRTC**. The laptop hosts
the gateway and coordinates the call. Approved workers process SST or TTS when
those workloads are routed to them. The host can run without windows using
`.\scripts\start.ps1 -Headless`. Add `-Phone` to enable the optional phone gateway.
See [Phone calls](docs/operations.md#phone-calls).

**Routing** in Monitor shows installed models and their availability on approved workers.
After saving the destination there, open **Chat → Local Model** to choose an
advertised model, edit its generation settings, and send a test prompt.
See [Local model testing](docs/operations.md#text-completion)
and [Sessions and profiles](docs/operations.md#reply-profiles).
Office Pi review accepts selected committed files through its own job contract.
See [Office Pi review](docs/operations.md#office-pi-review).

## Develop

Read [AGENTS.md](AGENTS.md) and the [documentation map](docs/README.md). From PowerShell,
run `.\scripts\test.ps1` for the offline tests. Add `-LocalModels` to also run synthetic
inputs through the installed Parakeet, Pocket TTS, and Jevos adapters. The tests use an
offscreen Qt window and a loopback fixture for the Kindroid transport.

Standalone STT experiments, MP3 export, Archive, and Relay remain in the original
Kindroid tools repository.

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
