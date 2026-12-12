---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-09
---

# ADR-069 Convert local documents in Monitor's OCR panel

Marc requested a test panel for the newly installed Granite Docling V2 model.
The operator selects one local PDF or image in a native picker. A separate
Run OCR action authorizes conversion of that selection. Monitor claims one job
per checkout and keeps the job's identity, checkpoint revision, and status
with its latest exports. The authenticated loopback API carries status and
results to the Trellis view.

Monitor starts the pinned Granite Docling V2 500M checkpoint in the installed
Docling environment and runs it offline. The child uses the shared GPU lease
also used by local completion and review. Admission checks available system RAM
and NVIDIA memory with an allowance for voice. Those checks use estimates.
Operators can select CPU in the local Docling installation. CPU conversion
uses the same RAM check and process supervision. CUDA retains the GPU lease
and NVIDIA memory check.
The Windows process group lets Monitor cancel and release the child. After a
restart an abandoned claim is shown as interrupted.

One conversion produces Markdown, structured JSON, and HTML in the checkout's
private runtime directory. The panel loads the selected export on demand.
The HTML preview renders an allowlist of document elements and embedded raster
images. The exact HTML remains available as source and in the saved file.

See [Trellis workspace](030-trellis-workspace.md),
[GPU admission](022-node-model-discovery.md), and
[OCR steps and verification](../operations.md#ocr-a-pdf-or-image).
