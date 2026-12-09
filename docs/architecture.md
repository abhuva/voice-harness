---
kind: reference
scope: voice-harness
status: current
reviewed: 2026-12-02
---

# Voice runtime

This page describes the shipped Windows implementation. See the
[Harness design](harness/README.md) for the intended architecture and the
[implementation review](harness/review.md) for the gaps.

The call keeps one capture stream open while the selected provider replies.
The call owns one foreground slot through shutdown. Within it, one capture
worker can collect the next draft while the previous turn receives text or plays
audio. Desktop and phone calls share that slot and the turn sequence.

| Module | Contract |
|---|---|
| `application.py`, `call_runtime.py` | Accept desktop or phone commands, compose the saved adapters, and run the operation on a Python worker thread. Own the foreground job's connection bindings and the handoff to scoring. |
| `workspace_window.py`, `workspace_app.py`, `workspace_web/` | Host the Trellis views in a Qt WebEngine window. Relay explicit operator commands and present saved settings, live stages, and transcript pages. Own focus, unsaved edits, and layout. |
| `monitor_ipc.py`, `monitor_service.py`, `monitor_operator.py` | Publish same-user host observations and apply operator commands through the host. Keep voice admission, saved sessions, playback, and delivery recovery with the controller. |
| `harness.py`, `work_store.py`, `events.py` | Admit, claim, cancel, and finish durable jobs. Fan out scoped lifecycle notifications. |
| `admission.py`, `profiler.py`, `resources.py` | Reserve call memory, assess worker estimates, and sample and persist process measurements. |
| `residency.py` | Own the app's resident STT, TTS, and decision slots, grant exclusive model access, expire idle STT leases, and publish model lifecycle events. |
| `telemetry.py`, `hardware.py`, `monitor_inventory.py` | Collect text-free call and module timings, sample host utilization, and refresh Tailnet inventory. |
| `decisions.py`, `jevos.py`, `jevos_vulkan.py` | Collect complete-message snapshots, submit scoring work, run or delegate the scorer, and store completed scores. The JevOS view presents scores and settings. |
| `placement.py`, `node_inventory.py` | Identify the installed node, discover approved worker offers, and select a compatible location for a capability. |
| `node_protocol.py`, `node_adapters.py`, `node_worker.py` | Carry bounded model jobs over a private authenticated connection. The execution node reserves resources, loads models, returns scoped results, and isolates a capability whose native cleanup failed. |
| `completion.py`, `completion_http.py`, `lfm3_prompt.py` | Validate text requests, check context, run cancellable loopback HTTP, and decode streamed text and thinking. This path runs without a Qt event loop. |
| `completion_work.py`, `completion_runtime.py` | Route a completion job, keep playground defaults and test context, and run a selected model offer. Both the application and the node worker use the same inference contract. |
| `session_profiles.py`, `session_store.py` | Validate reusable model and prompt profiles and store session snapshots, text, and turn outcomes in the host’s session database. |
| `session_runtime.py`, `exchange.py` | Prepare a provider from the session snapshot, select bounded context, and use the same delivery and reply contract for typed and voice turns. |
| `model_discovery.py`, `local_llama.py`, `strata_runtime.py` | Discover configured models and loopback endpoints. Supervise managed llama.cpp and Strata processes and share an account-scoped GPU lock with Pi review. |
| `review.py`, `review_server.py`, `review_runtime.py` | Submit a read-only review from a committed snapshot, supervise Pi on the Office node, and return an artifact with the job and revision. The Office review service keeps its own durable receipts. |
| `catalog.py` | Record versioned snapshots or external source revisions. Resolve the inputs granted to an active job. |
| `call.py` | Advance capture, reply, interruption, and playback through the shared exchange and audio contracts. |
| `microphone.py`, `render_device.py` | Capture and play timestamped 10 ms frames on the Windows audio devices. Bound both queues. Report missing capture blocks from queue sequence and flagged driver overflow. |
| `echo.py`, `speech_input.py` | Align the actual post-EQ and post-speed render frames with capture time, enhance the microphone signal, confirm incoming speech with a separate interruption threshold, and retain a two-second mic pre-roll. |
| `recognizer.py`, `dictation.py` | Group enhanced 16 kHz mono audio into pause-delimited chunks and decode with one local recognizer. |
| `provider.py`, `llm.py` | Translate provider requests into explicit delivery, text, and terminal events. Kindroid uses provider-side persona history. Compatible APIs receive bounded context from the session. |
| `reply.py`, `segments.py` | Coordinate typed reply events and bounded synthesis segments. |
| `synthesis.py`, `engine.py` | Prepare Pocket TTS or Silencio-2, manage the resident child and return sample-rate-tagged PCM. The Pocket CPU path uses the native engine. CUDA Pocket and CPU or CUDA Silencio use the Python worker. |
| `speaker.py`, `playback.py` | Buffer rendered call audio ahead of the output. The playback adapter owns tuning, levels, drain, and device teardown. |
| `phone_server.py`, `phone_audio.py`, `phone_rtc.py`, `receiver.py` | Authorize browser clients at the loopback gateway and adapt push-to-talk PCM or WebRTC to the call's audio contracts. A connected receiver can play replies separately from the microphone. |
| `tailnet.py`, `nodes.py` | Read Tailscale presence without widgets. The Nodes view displays connected phones, playback endpoints, and approved worker capabilities. |
| `monitor_voice.py`, `voice_jobs.py` | Validate voice settings and selections and submit import, clone, and preview operations through the foreground gate. Publish progress and saved preset IDs. |
| `recordings.py`, `cloning.py`, `encoder.py`, `presets.py` | Prepare bounded local references, export with the native Pocket TTS process, and publish and resolve model-compatible voice profiles. |
| `state.py`, `settings.py` | Store versioned local runtime state, per-turn delivery claims with provider labels, and operator preferences. Resolve named credential references from the host environment file. |

## Operator workspace

Monitor runs separately from the headless voice host. Its loopback HTTP
adapter relays snapshots and commands through the same-user Monitor socket.
The host owns the voice and phone gateway, model placement, session database,
and Hermes gateway adapter. Closing Monitor leaves host-owned work running.
Local Codex startup and remote Codex connections use their own service
boundary. [Codex runtime](codex-runtime.md)

The local adapter stores the working layout, named snapshots, and Workspace
Map in `var/workspace-layout.json`. Palette, color overrides, and quick theme
choices are shared across layouts in `var/monitor-settings.json`.
The map uses saved docked panel geometry. Layout and navigation changes
affect the client and leave runtime work with its owner. [Monitor operator guide](operations.md#monitor)

## Events, streams and results

The application controller publishes operation starts, stages, message updates,
and terminal outcomes. Monitor renders snapshots derived from those events.
The phone gateway attaches to the same operation through the controller.
Turn and reply IDs
keep incremental text in the same bubble. Pending dictation is capped at 32 chunks
during capture, plus the final flush. Each decode chunk is at most eight seconds.
The dictation worker borrows STT on acoustic activity and keeps recording
through model preparation. A new hands-free turn that begins while listening stays
provisional until STT finds three words in one phrase. The same decoded chunks
carry the qualifying phrase and its continuation into the draft.
[Desktop turn confirmation](adr/044-desktop-turn-confirmation.md)
Hands-free dictation measures the finish pause from the last credible speech
in the active turn. Recognized words use supporting audio, and a short voiced
sound can extend the pause by itself. Uncertain activity can add a bounded
grace period. Capture supplies bounded chunks and keeps reading while
recognition checks the finish point. Local Fluid Speech Pro on Vulkan supplies
word end times. Text-only recognizers use the audio in the captured chunk.
[Shared hands-free turns](adr/060-shared-hands-free-turns.md) ·
[Speech evidence for finish](adr/070-finish-after-last-speech.md)
Capture buffers overlap audio until the speaking span
has enough sustained speech to interrupt, or the reply ends with speech still active.
Hands-free capture fills brief losses with silence within a rolling budget.
A larger gap sets a phrase boundary, marks a confirmed draft with `[...]`, and
starts a fresh finish window on the same turn. The finish clock measures
received frames. Any prior delivery retains its original claim and
confirmation path.
Live replies are limited to 512 KiB at the provider boundary and eight queued
text segments of at most 480 characters. The speech worker renders independently
of playback and aims to start with 0.8 seconds of playable audio. If playback
catches up to synthesis, it aims to refill 0.5 seconds before resuming. Queued
PCM and text both apply backpressure upstream. The playback worker owns render-ahead
while the microphone stays open. The call advances after the previous exchange
settles, including playback completion or interruption. After Stop, the harness holds admission until the active job actually settles.
Playback interruption cancels local synthesis and queued PCM independently of
the provider stream. The Windows render adapter fades to silence in one 10 ms frame.
Already submitted device buffers drain, so audible stop time depends on the
device. The next draft stays local while the older send awaits confirmation.
On confirmation the previous reply stream can close and the next complete turn
can claim delivery. A desktop call stops on an uncertain send and keeps any
draft visible. A phone call can continue after a recoverable exchange failure
and submit a new turn once the earlier exchange settles. If a completed draft
waited for delivery, stale mic frames are discarded before collecting the
following turn.

SQLite in WAL mode stores desktop status, reply and background claims, measurements,
and artifact metadata. The delivery claim is committed before a connector's POST.
The shipped adapters confirm when they receive the first valid reply text. A
definite rejection releases its own claim as not sent. At most one claim can be
in the sending state. Uncertain claims retain their turn ID and provider label
across restart. They gate new desktop calls until the operator reviews them.
Phone calls surface an earlier uncertain claim as an issue and can still start.
The separate SQLite session database stores session creation and last activity,
profile IDs, typed text, submitted transcripts, completed replies, and the
profile snapshot for each turn. The user turn is
committed before dispatch. The model reply and terminal text outcome commit
together. Recovery reconciles pending session turns with the runtime delivery
ledger by turn ID. Opening the desktop or phone host reads history from the
session database. PCM is held in bounded live streams and in the handset’s
active-call replay cache.

A turn publishes its workflow, turn, and job IDs to the bounded event dispatcher.
A subscriber can submit a distinct follow-up job. The harness grants that job to
one eligible worker and attaches exact input versions. A completed result remains
in the local catalog. The headless fixture exercises an opted-in connector
that uses earlier results from its own call and consumes them on confirmation.
Session connectors receive the operator’s turn and any bounded conversation
context the selected backend supports. Local completion workers receive the
request through the existing authenticated node boundary.

The controller forwards confirmed user turns and completed replies for scoring.
Its scoring context resets when the active session changes or its profile is
explicitly switched. Jevos submits scoped work with the originating operation
and message IDs. Its RAM-only input can expire while waiting for resources
or on shutdown.
Local scoring owns a resident process and checks local resources. A remote
score runs after a worker accepts the claim and makes no local model
allocation. The worker can keep a slot until native inference settles. The
laptop's claim controls whether a score becomes visible. The decision store
retains 100 completed samples with timestamps, questions and probabilities.
The heatmap reads those scores independently of the call. See [ADR-006](adr/006-local-conversation-scoring.md)
and [ADR-017](adr/017-tailnet-model-placement.md).

Import and reference preparation publish file counts. Native encoding publishes
its active stage. Preview reports segments queued for playback, with completion
after the device drains. Presets become discoverable when their complete profile
and recipe directory is renamed into place. Preset IDs and source recording names
link saved output to its input recipe. The call reads a new selection after the
operator explicitly saves it.

## Deployment and resources

The phone gateway serves loopback HTTP and WebSocket traffic through the private
HTTPS proxy. Push-to-talk uses that connection for audio. WebRTC negotiates
through it and uses a separate UDP audio path. The call host owns provider
credentials and delivery claims. The handset can replay a recent complete clip
from the host's bounded in-memory cache using a key scoped to its active call.
A saved route selects the current machine,
an approved worker, or automatic placement. A headless worker exposes its own
models over Tailscale. The call host sends bounded SST chunks and TTS text
segments and receives transcripts or PCM. The headless host runs the controller
with a Qt core event loop for network adapters and the Monitor socket. The
standalone Monitor connects to that socket for observations and settings.
The host can enable the phone gateway at launch. See [Monitor](operations.md#monitor),
[phone calls](operations.md#phone-calls),
[model routing](operations.md#model-routing), and [ADR-016](adr/016-headless-application.md).

Text completion uses the foreground slot and approved worker placement. The
execution node discovers installed weights and configured loopback servers.
It starts a private llama.cpp or Strata process for a managed offer and releases
the process when the job settles. Registered loopback endpoints have their own
lifecycle. The application receives the context budget, reply and thinking text,
and a terminal result. The editable generation timeout starts after prompt
budgeting. Startup and the worker exchange have separate limits. The standalone
Qt window uses the same generation engine. See [Text completion](operations.md#text-completion).

Pi review uses a separate background contract for authorized Git snapshots and
versioned reports. It shares an account-scoped lock with accelerated completion
on Office PC. The lock covers completion and review. Speech workers use their
own admission checks, and the managed runtimes check free memory before launch.
See [Office Pi review](operations.md#office-pi-review) and the
[resource findings](harness/review.md#2-separate-reserved-memory-from-observed-use).

The foreground slot covers the call, typed session replies, local import, preview,
encoding, and playground completion.
A background capability can claim work when the declared memory and CPU demand
fit the budget. An awaiting foreground claim blocks additional background work.
Background admission compares job demand with current system RAM available
after accounting for active reservations. With no call active, it keeps
256 MiB of headroom. [ADR-064](adr/064-live-memory-admission.md) records the
policy. Call estimates use recent profiles matching the selected recognizer,
thread count, recognition residency mode, and TTS class. The app borrows TTS
for a call. In dynamic mode it borrows STT for each spoken turn and keeps the
released model warm until its silence deadline. Cold STT can yield preemptible
background work and receives its own admission check. In warm mode the app
borrows STT at call startup, includes it in call admission, and retains the
released model without a silence deadline. Warm
working-set estimates remain part of admission. Available host memory already reflects loaded models,
so the harness credits their measured footprint against the next job's resident
estimate. For a sole foreground job, measurements from previous runs are advisory
by default. Operators can opt into stricter admission in SST. Cold
configurations with unknown memory demand run alone until the audio pipeline is
ready. Admission then holds a transient call reserve based on the current
working sets, available calibration and a 256 MiB floor. New foreground work
can cancel the preemptible Jevos job and release its idle slot. The background
worker path supports explicit catalog grants and optional request and cost
budgets for cloud work. Named reply profiles use the foreground call claim and
their explicitly configured endpoint and credentials.

An independent sampler records startup, idle and active working sets, sampled
peaks, time to ready, and CPU and elapsed time. The Python working set includes
the application and the CPU recognizer. The sampler measures the native TTS and
Vulkan STT workers separately as children and aggregates their host memory for
call admission. The Monitor reports dedicated NVIDIA VRAM separately. Local
Vulkan Jevos checks available VRAM as well as host RAM before claiming a score.
Remote readings are displayed separately from local admission. Runtime CPU
throttling and accelerator allocation remain platform-specific concerns.

The node worker separately samples memory for ready processes owned by its
active jobs. It subtracts that observation from the job estimate before
comparing the remaining reservation with free memory. Unknown allocations
keep the estimate. The caller and worker retry failed completion inventory
refreshes and keep the last published catalogue marked stale until recovery.

The workflow tests replace the microphone, recognizer, provider and speaker with
fixtures and check barge-in, one-shot delivery, and consumption of a durable
background result on a later turn. Synthetic audio tests check reference
alignment, echo suppression, and fade. The [implementation review](harness/review.md)
records the boundaries and remaining platform acceptance.

See [ADR-001](adr/001-single-host-call.md) for runtime boundaries and
[ADR-002](adr/002-local-voice-presets.md) for local voice presets. See
[ADR-003](adr/003-barge-in.md) for interruption and delivery decisions, and
[ADR-004](adr/004-scoped-work.md) for scoped job admission and delayed results.
See [ADR-005](adr/005-warm-speech-models.md), [ADR-007](adr/007-on-demand-recognition.md),
[ADR-008](adr/008-fluid-vulkan.md), and the [architecture diagrams](harness/diagrams.md)
for model lifetimes.
