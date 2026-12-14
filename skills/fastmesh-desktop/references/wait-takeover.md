# Wait & takeover
Wait with `wait_for` long-poll, never polling loops. USER_TAKEOVER
(423): stop GUI input, `wait_resume`; after a while may
`request_resume` once. Denied = cooldown, keep waiting. After
resume, re-observe; never reuse old coordinates.
