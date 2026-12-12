---
kind: index
scope: voice-harness
status: current
reviewed: 2026-12-02
---

# Architecture decisions

| Record | Status |
|---|---|
| [ADR-001 Single-host voice call with local capability workers](001-single-host-call.md) | Accepted |
| [ADR-002 Local voice presets in the installed speech bundle](002-local-voice-presets.md) | Accepted |
| [ADR-003 Voice interruption during a Kindroid reply](003-barge-in.md) | Accepted |
| [ADR-004 Scoped work alongside the foreground call](004-scoped-work.md) | Accepted |
| [ADR-005 App-owned speech model residency](005-warm-speech-models.md) | Accepted |
| [ADR-006 Local conversation scoring with Jevos](006-local-conversation-scoring.md) | Accepted |
| [ADR-007 On-demand recognition with timed residency](007-on-demand-recognition.md) | Accepted |
| [ADR-008 Selectable Vulkan backend for Fluid Speech Pro](008-fluid-vulkan.md) | Accepted |
| [ADR-009 Selectable CUDA synthesis with model resource readings](009-pocket-tts-cuda.md) | Accepted |
| [ADR-010 Scoped saves for speech settings](010-scoped-speech-settings.md) | Accepted |
| [ADR-011 Selectable Vulkan backend for Jevos](011-jevos-vulkan.md) | Accepted |
| [ADR-012 Phone audio over a private connection](012-phone-audio.md) | Accepted |
| [ADR-013 Tailnet presence and routed reply playback](013-tailnet-routing.md) | Accepted |
| [ADR-014 Named LLM reply profiles](014-llm-profiles.md) | Superseded by ADR-024 |
| [ADR-015 Office-only Jevos scoring](015-office-jevos.md) | Accepted |
| [ADR-016 Headless application commands](016-headless-application.md) | Accepted |
| [ADR-017 Model placement on approved Tailnet workers](017-tailnet-model-placement.md) | Accepted |
| [ADR-018 Routed model choices and worker defaults](018-routed-tts-settings.md) | Accepted |
| [ADR-019 Office Pi review worker](019-office-pi-review.md) | Accepted |
| [ADR-020 Phone turn recovery and replay](020-phone-delivery-and-replay.md) | Accepted |
| [ADR-021 Routed text completion](021-routed-text-completion.md) | Accepted |
| [ADR-022 Node model discovery and shared GPU admission](022-node-model-discovery.md) | Accepted |
| [ADR-023 Long-context completion with a managed Strata backend](023-context-and-strata.md) | Accepted |
| [ADR-024 Host-owned SQLite chat sessions](024-sqlite-chat-sessions.md) | Accepted |
| [ADR-025 Authorize browser clients with Tailscale Serve identity](025-phone-serve-identity.md) | Accepted |
| [ADR-026 Local Hermes chat runs](026-hermes-chat-runs.md) | Accepted |
| [ADR-029 Standalone Monitor client](029-standalone-monitor.md) | Accepted |
| [ADR-030 Trellis workspace](030-trellis-workspace.md) | Accepted |
| [ADR-031 Embed the Monitor workspace in a Windows window](031-embedded-monitor-window.md) | Accepted |
| [ADR-032 Manage the headless host and voice settings from Monitor](032-monitor-voice-and-lifecycle.md) | Accepted |
| [ADR-033 Move the remaining desktop workflows to Trellis](033-trellis-operator-workspace.md) | Accepted |
| [ADR-034 Save and switch named workspaces](034-named-workspaces.md) | Accepted. The original save policy is superseded by ADR-036. |
| [ADR-035 Spatial navigation between workspaces](035-workspace-map.md) | Accepted. The zoom transition is superseded by ADR-057. |
| [ADR-036 Save workspace layouts explicitly](036-explicit-workspace-saves.md) | Accepted. The restart policy is superseded by ADR-057. |
| [ADR-037 Run Codex sessions on the selected machine](037-headless-codex-sessions.md) | Accepted |
| [ADR-038 Browse local files through Monitor](038-local-workspace-file-explorer.md) | Accepted |
| [ADR-039 Discover local folders in the background](039-background-explorer-discovery.md) | Accepted |
| [ADR-040 Autosave edits to local text files](040-workspace-text-editors.md) | Accepted |
| [ADR-041 Shared Monitor sidebar with explicit saves](041-shared-monitor-navigation.md) | Accepted |
| [ADR-042 Give isolated Codex tasks their own Git worktree](042-codex-task-worktrees.md) | Accepted |
| [ADR-043 Pilot Eclipse Enclave at the Codex App Server boundary](043-pilot-enclave-codex.md) | Proposed |
| [ADR-044 Confirm desktop turn starts with a recognized phrase](044-desktop-turn-confirmation.md) | Accepted |
| [ADR-045 Continue hands-free phone dictation after audio loss](045-phone-audio-gap-recovery.md) | Accepted |
| [ADR-046 Keep Hannah calls in an Android foreground service](046-android-call-service.md) | Accepted |
| [ADR-047 Share Android reply playback between calls and replay](047-android-reply-playout.md) | Accepted |
| [ADR-048 Give sidebar shortcuts independent identities](048-sidebar-shortcut-identity.md) | Accepted |
| [ADR-049 Verify local services and worker job owners](049-authenticated-local-services.md) | Accepted |
| [ADR-050 Preserve provider confirmation and phone submission receipts](050-durable-session-receipts.md) | Accepted |
| [ADR-051 Manage local Codex worktree retirement explicitly](051-codex-worktree-retirement.md) | Accepted |
| [ADR-052 Import Supernote notebooks into Monitor](052-supernote-import.md) | Accepted |
| [ADR-053 Capture work in Markdown and track execution in the harness](053-markdown-inbox-and-task-orchestration.md) | Accepted |
| [ADR-054 Finish desktop turns using recognized speech](054-desktop-turn-finish.md) | Accepted |
| [ADR-055 Route task planning over approved completion workers](055-routed-task-planning.md) | Accepted |
| [ADR-056 Activate versioned Markdown planning prompts](056-markdown-planning-prompts.md) | Accepted |
| [ADR-057 Resume the working Monitor layout](057-resume-monitor-layout.md) | Accepted |
| [ADR-058 Save desktop presentation at the workspace and Monitor boundaries](058-workspace-presentation.md) | Accepted |
| [ADR-059 Use the Trellis stage for the Monitor desktop](059-workspace-desktop-stage.md) | Accepted |
| [ADR-060 Share hands-free turn handling across Windows and phone](060-shared-hands-free-turns.md) | Accepted |
| [ADR-061 Index committed source for Code Graph](061-committed-code-graph.md) | Accepted |
| [ADR-062 Open local websites in Trellis panels](062-monitor-web-viewer.md) | Accepted |
| [ADR-063 Index Markdown frontmatter for Bases](063-headless-markdown-bases.md) | Accepted |
| [ADR-064 Admit idle background work using live available RAM](064-live-memory-admission.md) | Accepted |
| [ADR-065 Observe owned local processes from Monitor](065-local-process-observation.md) | Accepted |
| [ADR-066 Save explicitly refreshed Kindroid history](066-kindroid-history-refresh.md) | Accepted |
| [ADR-067 Use word times for hands-free finish when available](067-use-word-times-for-hands-free-finish.md) | Accepted |
| [ADR-068 Play local MP3s through a headless playlist module](068-local-mp3-player.md) | Accepted |
| [ADR-069 Convert local documents in Monitor's OCR panel](069-local-monitor-ocr.md) | Accepted |
| [ADR-070 Measure the hands-free finish pause from the last credible speech](070-finish-after-last-speech.md) | Accepted |
| [ADR-071 Buffer playable audio for live call replies](071-buffer-live-call-replies.md) | Accepted |
| [ADR-072 Edit Bases source files from Monitor](072-edit-bases-source-files.md) | Accepted |
| [ADR-073 Evaluate typed Bases expressions over the index](073-typed-bases-expressions.md) | Accepted |
| [ADR-074 Share Bases queries across views and embeds](074-bases-view-compatibility.md) | Accepted |
| [ADR-075 Keep Hannah Tasks in a local store](075-local-hannah-tasks.md) | Accepted |
| [ADR-076 Keep Hannah alarm schedules on the phone](076-phone-owned-hannah-alarms.md) | Accepted |
| [ADR-077 Route Nextcloud OCR to Office PC](077-route-ocr-to-office-pc.md) | Accepted |
