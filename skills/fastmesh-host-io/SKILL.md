---
name: fastmesh-host-io
description: Run commands and manage files/processes on the owner's PC via FastMesh. Use for exec, text/binary files, transfers, and process management.
---

# FastMesh Host I/O

- Register task first (`protocol_task` start) — strict admission
  rejects unregistered writes before execution (428). Read
  `result{transport,execution,verification,task}`: HTTP 200 with
  nonzero exit is execution failed. Complete/cancel at the end;
  completion is blocked while reconciliation is pending or
  child subtasks are open. Delegating: pass your task_id down;
  the child starts a subtask (parent_task_id+claimed_actor_id).
- `exec`: no shell; `request_id` safe retry; `wait_seconds` inline
  for fast commands; detached for GUI/long-lived. Exit code and
  output are the evidence; no screenshot needed.
- Text: `text_read` (sha256) → edit → `text_write` with
  `expected_hash`. Binary small: file_upload/download base64;
  large: resumable client upload or owner-approved link, never
  parallel tunnel transfers.
- Processes: `processes` list; `process_kill` needs pid +
  create_time, never by name. Destructive: confirm with owner.
- Ask before deleting/overwriting/installing/system changes.
