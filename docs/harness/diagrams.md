---
title: Architecture diagrams
description: The voice workflow, Monitor views, independent jobs, and warm speech models.
kind: reference
scope: harness
status: current
reviewed: 2026-12-02
---

# Architecture diagrams

## Voice workflow

The harness admits and tracks work. The call owns turn order. Speech and audio
workers handle their own inputs and outputs. The reply connector reports
delivery, streamed text, and a terminal outcome.

```mermaid
flowchart TB
    UI["Monitor"]
    PH["Phone gateway"]
    A["Application commands"]
    H["Harness"]
    C["Call orchestrator"]
    S["App-owned STT and TTS"]
    I["Desktop or phone capture"]
    R["Reply connector"]
    K["Kindroid or saved compatible endpoint"]
    P["Windows output, phone or paired receiver"]
    D[("Local state and artifacts")]

    UI -->|"Operator commands"| A
    PH -->|"Start and disconnect"| A
    A -->|"Submits and cancels"| H
    A -->|"State and observations"| UI
    H -->|"Admits foreground job"| C
    H <-->|"Durable claims and outcomes"| D
    C -->|"Borrows TTS for the call and STT by residency mode"| S
    I -->|"Speech chunks"| S
    S -->|"Recognized text"| C
    C -->|"Requests a reply claim"| H
    C -->|"Submits the claimed turn"| R
    R <-->|"One submitted turn and streamed reply"| K
    R -->|"Delivery, text and completion"| C
    C -->|"Text segments"| S
    S -->|"PCM"| P
    P -.->|"Local render reference when available"| I
```

The caller records delivery before contacting a provider. Uncertain sends
remain available for desktop reconciliation. Phone capture can continue
with a new turn after a recoverable exchange failure, and the handset can
request recent completed audio from its active call.

## Recognition after a long pause

In dynamic mode the microphone opens independently of STT. A call acquires the
selected synthesis model when unmuted and borrows recognition for spoken turns.
Warm mode borrows STT before opening the microphone and releases it after the
call with no silence deadline.

```mermaid
sequenceDiagram
    participant C as Call and capture
    participant H as Harness admission
    participant M as STT residency

    C->>C: Listen and keep two seconds of cleaned audio
    C->>M: Borrow on confirmed speech
    M->>H: Request priority if a cold load is needed
    C->>C: Continue capturing during model load
    M-->>C: Ready to decode saved and incoming chunks
    C->>M: Release after the final decode settles
    Note over M: Keep warm until the silence deadline
    M->>M: Unload after the deadline while idle
    C->>M: Borrow again when speech resumes
```

Loading, readiness, reuse, failure, and unloading produce lifecycle events.
Those notifications describe completed transitions. The model owners handle
the explicit acquire and release operations.

## Work that finishes later

The headless fixture exercises a background capability with a local connector.
The connector can use the saved result on a later turn in the same call.

```mermaid
flowchart TB
    T["Call completes an operator turn"]
    E["Event dispatcher · turn ready"]
    O["Observer · subscribes to turn-ready events"]
    F["Configured connector streams the normal reply"]
    Q["Durable background work queue"]
    W["Eligible background worker"]
    A[("Versioned result in catalog")]
    L["Later turn · opted-in local connector"]

    T --> E
    E --> O
    T -->|"Claims the foreground reply job"| F
    O -->|"Submits follow-up work"| Q
    Q -->|"One owner claims the job"| W
    W -->|"Saves with job and input provenance"| A
    W -->|"Announces the saved reference"| E
    A -->|"Scoped to the originating call"| L
```

## Scoring and monitoring

```mermaid
flowchart LR
    C["Call orchestrator"]
    A["Application message handoff"]
    O["Complete-message observer"]
    H["Harness admission and claims"]
    J["Local OpenVINO or Vulkan scorer"]
    OJ["Approved Tailnet worker"]
    JW["Worker-owned Jevos process"]
    D[("Rolling SQLite scores")]
    V["JevOS panel heatmap"]
    M["Timeline, Log, and Diagnostics"]
    T["Module activity and call timings"]
    R["Host and model readings"]
    N["Nodes panel"]

    C -->|"Confirmed operator message or complete provider reply"| A
    A -->|"Completed messages and explicit history seed"| O
    O -->|"Three full messages in memory"| H
    H -->|"Admitted local claim"| J
    H -->|"Bounded scoring job after remote admission"| OJ
    OJ <-->|"Native or Vulkan scoring"| JW
    J -->|"Question probabilities and provenance"| D
    OJ -->|"Question probabilities and provenance"| D
    OJ -->|"Readiness and available resources"| N
    D -->|"Completed scores"| V
    H -->|"Job state"| M
    C --> T
    T --> M
    R --> M
```

## Text completion and Office review

Completion uses one foreground job and reports live progress. Office review
uses its own background job and publishes a saved report. On Office PC, the
managed inference runtimes share a GPU lock within the Windows account that
runs the services.

```mermaid
flowchart LR
    D["Monitor Local Model panel"]
    A["Application commands"]
    H["Harness admission and claims"]
    C["Completion on execution node"]
    W["Approved model worker"]
    R["Managed llama.cpp or Strata"]
    S["Granted Git snapshot"]
    P["Office Pi review worker"]
    O[("Versioned review report")]

    D --> A
    A --> H
    H -->|"Local completion"| C
    H -->|"Routed completion claim"| W
    W --> C
    C <-->|"Private loopback"| R
    C -->|"Budget, text, and terminal result"| A
    S -->|"Authorized input"| H
    H -->|"Review job and lineage"| P
    P -->|"Report and provenance"| O
```

See the [voice runtime](../architecture.md) for current adapters and the
[harness design](README.md) for the intended extension points. The
[Codex runtime diagram](../codex-runtime.md) shows the separate coding
session service.
