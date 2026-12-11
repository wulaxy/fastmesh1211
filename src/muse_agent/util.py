"""Small shared helpers."""
from __future__ import annotations

MAX_OUTPUT = 100_000


def decode_bytes(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("gbk", errors="replace")


def truncate(text: str):
    if len(text) <= MAX_OUTPUT:
        return text, False
    return text[:MAX_OUTPUT] + f"\n...[truncated, total {len(text)} chars]", True
