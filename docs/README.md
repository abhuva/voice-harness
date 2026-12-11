---
title: Overview
description: Set up Monitor and see how voice, model workers, and coding sessions fit together.
kind: index
scope: voice-harness
status: current
reviewed: 2026-12-02
---

# Voice Harness

Voice Harness runs saved text and voice sessions on Windows. It can place
speech recognition, synthesis, Jevos scoring, and text completion on the host
or an approved Tailnet worker. Local models, Kindroid, and compatible APIs share
the session workflow. Monitor brings the controls into a Trellis workspace.
Codex sessions can run independently on this machine or a configured Office PC.
Office Pi review handles selected committed files through its own job contract.

## Get started

- [Install and make a call](operations.md#windows-bundle) with the Windows speech bundle.
- [Find the workspace panels and their controls](operations.md#desktop-window).
- [Browse folders and files in Monitor](operations.md#file-explorer).
- [OCR a PDF or image in Monitor](operations.md#ocr-a-pdf-or-image).
- [Query Markdown frontmatter with Bases](operations.md#bases).
- [Compare Bases behavior with Obsidian](bases-parity.md).
- [Explore a committed code graph](operations.md#code-graph).
- [Capture ideas and manage tasks in Monitor](operations.md#task-planning).
- [Collect and review personal tasks in Hannah Tasks](operations.md#hannah-tasks).
- [Set and manage phone alarms with Hannah](operations.md#hannah-alarms).
- [Pull and read Supernote notebooks in Monitor](operations.md#import-a-supernote-notebook).
- [Save workspaces, navigate the map, and customize themes](operations.md#named-workspaces).
- [Connect and monitor Hermes chat](operations.md#hermes-chat).
- [Run Codex sessions on this machine or Office PC](operations.md#codex-sessions).
- [Browse discovered Agent Skills](operations.md#agent-skills).
- [Choose a TTS model or clone a voice](operations.md#tts-and-voice-cloning) using local recordings.
- [Adjust voice interruption](operations.md#during-a-call) or recover an uncertain delivery.
- [Monitor nodes, resources, and live work](operations.md#monitor) or [configure Jevos](operations.md#jevos).
- [Inspect local harness processes and their resource readings](operations.md#processes).
- [Use a phone over Tailscale](operations.md#phone-calls).
- [Create sessions and model profiles](operations.md#reply-profiles) or [place models on another node](operations.md#model-routing).
- [Run text completion](operations.md#text-completion) on this machine or an approved Tailnet worker.
- [Review committed code and documentation on Office PC](operations.md#office-pi-review).

## How it works

- [Harness design](harness/README.md) explains how modules, workflows, resources,
  and saved results fit together. The [architecture diagrams](harness/diagrams.md)
  show the voice workflow and speech model lifetimes. The [implementation review](harness/review.md)
  compares that design with the desktop, phone, and worker implementations.
- [Verification practices](harness/verification-practices.md) summarizes Lauren
  Tan's talk and compares its techniques with the harness's current checks.
- [Safety practices for unattended agents](harness/agent-safety-practices.md)
  compares Lydia Hallie's talk with the harness's authority and isolation controls.
- [Safety and verification roadmap](harness/verification-roadmap.md) gives the
  recommended order and pass criteria for both tracks.
- [Voice runtime](architecture.md) describes the call workflow, Monitor
  contract, audio adapters, and delivery tracking.
- [Codex runtime](codex-runtime.md) describes session ownership, restart
  behavior, and the local and remote service boundaries.
- [Decision records](adr/README.md) explain the architecture choices.

See [verification](operations.md#verification) for the offline checks and physical
device acceptance steps.
