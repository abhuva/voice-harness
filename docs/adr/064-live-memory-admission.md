---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-07
---

# ADR-064 Admit idle background work using live available RAM

## Context

On 2026-12-07 Marc found that the Bases index stayed queued on an idle
laptop. Its estimated demand was 24 MiB. The harness held more than
3 GiB of headroom based on the largest recent call peak plus 25 percent.
That policy could defer a small batch indefinitely on a host that had
enough available memory to run it.

## Decision

We decided to use live available system RAM for each background admission
decision. A memory-allocating job must fit alongside any active job
reservations. When no call is admitted, the harness keeps 256 MiB of
headroom. An admitted call contributes its own reservation. Foreground
startup and cold recognition still take priority over preemptible work.
Between turns, an on-demand call retains the larger of its calibrated
transient RAM estimate and the known local recognizer cold-load estimate.

We considered keeping the historical call reserve and reducing its padding.
That would still tie present background admission to a previous call's memory
footprint. We chose a fixed margin to give the host room for short-term changes
in available RAM.

## Consequences

Small jobs can run on a host with limited RAM whenever the job and headroom
fit. The fixed margin can leave less RAM available at the instant a new call
arrives, so foreground admission can wait for competing work to yield.
RAM wait messages show the current system reading, the job's usable budget,
and any headroom or active reservations that reduced it.

Related [ADR-004 Scoped work](004-scoped-work.md) and
[ADR-063 Markdown Bases](063-headless-markdown-bases.md).
