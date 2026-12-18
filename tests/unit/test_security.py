from fastmesh1211.security import (
    redact_args, redact_body, redact_query)
from fastmesh1211.util import decode_bytes, truncate


def test_redact_args_masks_secrets():
    out = redact_args(["--token", "abc", "password=xyz", "normal", "A" * 40])
    assert out == ["--token", "<redacted>", "password=<redacted>", "normal", "<redacted>"]


def test_redact_query_masks_secrets():
    assert redact_query("path=/tmp&token=abc") == "?path=/tmp&token=<redacted>"
    assert redact_query("") == ""


def test_decode_and_truncate():
    assert decode_bytes("你好".encode()) == "你好"
    text, truncated = truncate("x" * 100_001)
    assert truncated and len(text) < 5000  # head+tail ~2KB each


def test_redact_body_masks_secrets():
    clean, hit = redact_body("password=hunter2 hello")
    assert hit and "hunter2" not in clean
    clean, hit = redact_body("plain text")
    assert not hit and clean == "plain text"
