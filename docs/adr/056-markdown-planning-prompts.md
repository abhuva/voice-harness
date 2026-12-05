---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-05
---

# ADR-056 Activate versioned Markdown planning prompts

## Context

On 2026-12-05 Marc asked to move the task planning prompt out of the worker and
make the Markdown file selectable, viewable, and editable in Task Settings.
Task planning can run with Monitor closed, and the Monitor editor autosaves
while the operator is still editing.

## Decision

We bundled the default prompt as Markdown and gave the task store a local
prompt folder. The source declares its purpose in YAML frontmatter. Task
Settings uses the existing Markdown editor to save the source. The operator
activates a saved revision, and the task store records a snapshot of its
body. A planning attempt pins that snapshot and records its source filename
and revision alongside the job claim. The worker receives the prompt body
and original note under the existing job grant.

We considered rereading the selected file on each job. With autosave, that
would expose unfinished edits to the headless planner. We also considered
storing only the prompt body in SQLite. A Markdown source is easier for an
operator to edit, compare, and move between machines.

## Consequences

Existing installations start with the bundled prompt. Operators can edit
different prompt files and activate a saved revision for future jobs.
The active snapshot survives file edits or removal, and jobs already selected
retain the prompt they were assigned.

Related [ADR-040](040-workspace-text-editors.md),
[ADR-053](053-markdown-inbox-and-task-orchestration.md), and
[ADR-055](055-routed-task-planning.md).
