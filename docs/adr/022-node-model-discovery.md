---
kind: decision
scope: harness
status: accepted
reviewed: 2026-11-29
---

# ADR-022 Node model discovery and shared GPU admission

## Context

Office PC has the bundled LFM3 model and a separately installed Bonsai 2.5
model for Pi. The Pi runner uses a private server for the lifetime of a
review. The completion inventory had a fixed list of bundled aliases or one
configured server. Marc requested access to discovered models on each node.

## Decision

Read a node-owned inventory from built-in model locations, configured
directories, and configured loopback model listings. Report installed or
served models and the reason an installed model lacks an executable offer.
Only an installed launch profile or a configured reachable model server can
produce a completion offer. Existing typed offers drive placement. Inventory
status carries names and capacity estimates. Files and runtime paths stay
on the worker. The authenticated status endpoint refreshes completion
inventory throughout the worker's lifetime.

Expose the pinned Bonsai runtime as a text completion offer and share the
local llama.cpp process supervisor with Pi. The two workloads keep their
job contracts and authorization. Use an OS lock for accelerated completion
and Pi review under the same Windows account. On-demand loading checks free
RAM and VRAM, with reserved VRAM for interactive speech when loading large
models. In the integrated workflow, end the owned model process when the
request ends so the next model can use its memory.

Allow an operator to grant extra capabilities by an already enrolled
worker UUID using a file that contains no credentials.

## Alternatives considered

Port probing would miss idle models. A whole-drive scan would find
unrelated data and could neither infer a compatible quantization runtime nor
prove it can be loaded. Coupling plain completion to the Pi service would
mix prompt inference with snapshot authorization and review receipts. A
separate inventory service would add another process and network contract.

## Consequences

New GGUF files become visible when the inventory refreshes. An operator can
register a compatible runtime profile for a discovered file. Each on-demand
request pays cold startup time. The OS lock covers the participating
workloads under one account. Other GPU applications affect the available
memory readings. Pi status and review receipts still come from its own
worker, and Routing shows the model's supported abilities.

See [Text completion](../operations.md#text-completion),
[ADR-019](019-office-pi-review.md), and [ADR-021](021-routed-text-completion.md).
