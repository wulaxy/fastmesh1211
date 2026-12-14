# Interaction
element_click > click coordinates. Deterministic runs: one
`sequence` (validated upfront, request_id idempotent). Verify with
postconditions: window_exists/gone/title, element_exists,
element_value_contains/text_present, file_hash, process_exists.
Evidence four-state; unconfirmed != done.
