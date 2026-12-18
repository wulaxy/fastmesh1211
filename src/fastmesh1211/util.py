"""Small shared helpers."""
from __future__ import annotations

# Exec output returned inline is head+tail only (~2KB each side);
# the full text stays in the per-task output file on disk.
OUTPUT_HEAD_CHARS = 2048
OUTPUT_TAIL_CHARS = 2048
MAX_OUTPUT = OUTPUT_HEAD_CHARS + OUTPUT_TAIL_CHARS


def decode_bytes(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")


def line_count(text: str) -> int:
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def truncate(text: str, head: int = OUTPUT_HEAD_CHARS,
             tail: int = OUTPUT_TAIL_CHARS):
    """(text, truncated): head+tail with an explicit omission
    marker carrying total chars/lines, so a clipped middle is
    never mistaken for the whole output."""
    if len(text) <= head + tail:
        return text, False
    omitted = len(text) - head - tail
    marker = (f"\n...[truncated {omitted} chars; "
              f"total {len(text)} chars, {line_count(text)} lines; "
              f"full output in stdout_file/stderr_file]...\n")
    return text[:head] + marker + text[-tail:], True
