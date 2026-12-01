---
title: Overview
description: Set up Voice Harness and see how Windows audio, reply connectors, and decision workers fit together.
kind: index
scope: voice-harness
status: current
reviewed: 2026-11-30
---

# Voice Harness

Voice Harness runs saved text and voice sessions on Windows. It can place
speech recognition, synthesis, Jevos scoring, and text completion on the host
or an approved Tailnet worker. Local models, Kindroid, and compatible APIs share
the session workflow. Office Pi review handles selected committed files separately.

## Get started

- [Install and make a call](operations.md#windows-bundle) with the Windows speech bundle.
- [Find the workspace panels and their controls](operations.md#desktop-window).
- [Connect and monitor Hermes chat](operations.md#hermes-chat).
- [Run Codex sessions on this machine or Office PC](operations.md#codex-sessions).
- [Choose a TTS model or clone a voice](operations.md#tts-and-voice-cloning) using local recordings.
- [Adjust voice interruption](operations.md#during-a-call) or recover an uncertain delivery.
- [Monitor nodes, resources, and live work](operations.md#monitor) or [configure Jevos](operations.md#jevos).
- [Use a phone over Tailscale](operations.md#phone-calls).
- [Create sessions and model profiles](operations.md#reply-profiles) or [place models on another node](operations.md#model-routing).
- [Run text completion](operations.md#text-completion) on this machine or an approved Tailnet worker.
- [Review committed code and documentation on Office PC](operations.md#office-pi-review).

## How it works

- [Harness design](harness/README.md) explains how modules, workflows, resources,
  and saved results fit together. The [architecture diagrams](harness/diagrams.md)
  show the voice workflow and speech model lifetimes. The [implementation review](harness/review.md)
  compares that design with the desktop, phone, and worker implementations.
- [Voice runtime](architecture.md) describes the call workflow, audio adapters,
  and how the harness tracks work and delivery.
- [Decision records](adr/README.md) document how the runtime, phone audio,
  reply connectors, and Office Jevos routes evolved.

See [verification](operations.md#verification) for the offline checks and physical
device acceptance steps.
