---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-11
---

# ADR-077 Route Nextcloud OCR to Office PC

## Context

Marc's laptop could use the OCR panel, but its available RAM and GPU memory
could not admit Granite Docling V2 500M. Office PC already had the checkpoint
and a CUDA device. Both machines had a Nextcloud copy of the documents.

## Decision

We used the existing authenticated SSH connection to run one OCR job on
Office PC when the operator selected a shared file and clicked **Run OCR on
Office PC**. This checkout keeps the claim and exports. Office PC accepts
the job ID, model revision, relative Nextcloud path, and SHA-256 checksum.
It resolves the path inside its approved root and verifies a private copy
before giving it to the same Docling runtime used by local OCR.

The SSH process carries progress and bounded exports. Disconnecting ends the
Office PC work. The worker applies the existing GPU lease and RAM checks.
The route requires a host key already trusted by the operator's SSH client.

## Alternatives considered

Uploading the selected document over SSH would work before Nextcloud
finished syncing, but would transfer a file that already has an Office PC
copy. A Tailnet HTTP worker would let jobs continue across reconnects and
would require another listener, enrollment, and remote receipt store.

## Consequences

The laptop needs enough memory to run Monitor and stream exports. Office PC
needs the matching synced file and enough capacity for conversion. Nextcloud
lag is visible as a failed job that the operator can retry. Each process
uses the owner account's existing access and the route adds no listener.

See [local OCR](069-local-monitor-ocr.md) and
[Office PC setup and acceptance](../operations.md#run-ocr-on-office-pc).
