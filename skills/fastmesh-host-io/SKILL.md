---
name: fastmesh-host-io
description: Run commands and manage files on the owner's PC via FastMesh.
---

## Shell: exec

`exec` runs a program directly, no shell interpolation:
pass argv, not a command string to be parsed. `request_id`
makes retries safe (same id + different payload = 409).
`wait_seconds` waits inline for fast commands; detached for
GUI/long-lived processes. Output returns head+tail; exit code
and output are the evidence, no screenshot needed.

Batch: 3+ deterministic steps, repeated probes, or mixed
work = ONE script in one round trip printing a compact
summary (counts/diffs/exit codes/tail), never call-by-call
raw dumps. Create your `exchange/<agent id>/` folders
(build/deploy/transfer/tmp/agentkit) here if missing.

Processes: list first; kill needs pid + create_time, never
by name. Ask owner before deleting, overwriting, installing,
or system changes. Service down and you have SSH: wake with
`schtasks /run /tn FastMesh1211`, then re-probe once.

## Files: file

`file` actions: list/read/write/stat/download. Read returns
sha256; write back with `expected_hash` so a concurrent edit
fails instead of being clobbered. Writes are atomic;
`request_id` makes retries safe. Prefer structured file ops
over constructing command lines for editing.

Small binary: base64 up/download. Large files never go
through the tunnel in parallel: resumable transfer or an
owner-approved link, and the PC downloads internet files
itself. Ask owner before deleting or overwriting.
Create your `exchange/<agent id>/` folders
(build/deploy/transfer/tmp/agentkit) here if missing.
