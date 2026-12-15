"""0.10.33 copy fix: panel token copy truncated the 64-bit
clipboard handle (undeclared ctypes signatures), emptied the
clipboard and always reported failure. These tests pin the shared
clipboard path: build-before-empty, open retry, verified copy,
no paste on unverified clipboard, scan codes on chords."""
import ctypes
from types import SimpleNamespace

import pytest

from fastmesh1211 import clipboard, desktop, win_input
from fastmesh1211.intent import _restore_clipboard


class FakeWin32:
    """Minimal in-memory clipboard with real buffers for memmove."""

    def __init__(self):
        self.storage = None          # bytes of CF_UNICODETEXT
        self.empty_calls = 0
        self.open_failures = 0       # transient contention
        self.alloc_fails = False
        self.set_fails = False
        self._buf = None
        self.user = SimpleNamespace(
            OpenClipboard=self._open,
            CloseClipboard=lambda: True,
            EmptyClipboard=self._empty,
            SetClipboardData=self._set,
            GetClipboardData=self._get,
            IsClipboardFormatAvailable=lambda f: self.storage is not None,
            CountClipboardFormats=lambda: 1 if self.storage else 0,
            GetClipboardSequenceNumber=lambda: 7,
        )
        self.kernel = SimpleNamespace(
            GlobalAlloc=self._alloc,
            GlobalLock=lambda h: h,
            GlobalUnlock=lambda h: True,
            GlobalFree=lambda h: None,
            GlobalSize=lambda h: len(self.storage or b""),
        )

    def _open(self, hwnd):
        if self.open_failures:
            self.open_failures -= 1
            return False
        return True

    def _empty(self):
        self.empty_calls += 1
        self.storage = None
        return True

    def _alloc(self, flags, size):
        if self.alloc_fails:
            return None
        self._buf = ctypes.create_string_buffer(size)
        self._size = size
        return ctypes.addressof(self._buf)

    def _set(self, fmt, handle):
        if self.set_fails:
            return None
        self.storage = ctypes.string_at(handle, self._size)
        return handle

    def _get(self, fmt):
        if self.storage is None:
            return None
        self._buf = ctypes.create_string_buffer(self.storage,
                                                len(self.storage))
        return ctypes.addressof(self._buf)


@pytest.fixture
def fake(monkeypatch):
    win = FakeWin32()
    monkeypatch.setattr(clipboard, "_apis", lambda: (win.user, win.kernel))
    monkeypatch.setattr(clipboard, "_OPEN_DELAY", 0)
    return win


def test_set_and_copy_text_verified(fake):
    assert clipboard.set_text("hello") is True
    assert clipboard.get_text() == "hello"
    assert clipboard.copy_text("world") is True
    assert clipboard.get_text() == "world"
    assert clipboard.set_text(None) is True
    assert clipboard.get_text() is None


def test_alloc_failure_leaves_previous_clipboard(fake):
    clipboard.set_text("owner content")
    fake.alloc_fails = True
    assert clipboard.set_text("new") is False
    assert fake.empty_calls == 1  # only the first, successful set
    assert clipboard.get_text() == "owner content"


def test_open_contention_retries(fake):
    fake.open_failures = 3
    assert clipboard.set_text("retry me") is True
    assert clipboard.get_text() == "retry me"


def test_set_failure_reported(fake):
    fake.set_fails = True
    assert clipboard.set_text("nope") is False
    assert clipboard.copy_text("nope") is False


def test_type_via_clipboard_refuses_unverified_paste(monkeypatch):
    pressed = []
    restored = []
    monkeypatch.setattr(clipboard, "get_text", lambda: "previous")
    monkeypatch.setattr(clipboard, "format_count", lambda: 1)
    monkeypatch.setattr(clipboard, "copy_text", lambda t: False)
    monkeypatch.setattr(clipboard, "set_text",
                        lambda t: restored.append(t) or True)
    monkeypatch.setattr(win_input, "press_keys",
                        lambda keys: pressed.append(keys))
    with pytest.raises(RuntimeError):
        clipboard.type_via_clipboard("typed text")
    assert pressed == []               # never pasted owner's content
    assert restored == ["previous"]


def test_panel_copy_token_uses_verified_clipboard(monkeypatch,
                                                   tmp_path):
    # 0.10.41: copy goes through the sealed-copy path; a surviving
    # plaintext legacy token still copies via verified clipboard.
    seen = []
    monkeypatch.setattr(desktop.clipboard, "copy_text",
                        lambda t: seen.append(t) or True)
    monkeypatch.setattr(desktop, "settings", SimpleNamespace(
        token="tok-123", data_dir=tmp_path,
        legacy_token_mode="", token_file=None,
        config_path=tmp_path / "config.json"))
    api = desktop.PanelApi.__new__(desktop.PanelApi)
    assert api.copy_token() == {"ok": True}
    assert seen == ["tok-123"]
    monkeypatch.setattr(desktop.clipboard, "copy_text",
                        lambda t: False)
    result = api.copy_token()
    assert result["ok"] is False


def test_restore_clipboard_reports_set_failure():
    ok, note = _restore_clipboard(
        "previous", "copied", 10,
        lambda: 10, lambda: "copied", lambda t: False)
    assert not ok and "restore failed" in note


def test_press_keys_carries_scan_codes(monkeypatch):
    sent = []
    monkeypatch.setattr(win_input, "_send",
                        lambda *inputs: sent.extend(inputs))
    monkeypatch.setattr(win_input, "_scan_code",
                        lambda vk: {0x11: 0x1D, 0x43: 0x2E}[vk])
    win_input.press_keys(["ctrl", "c"])
    assert [(i.u.ki.wVk, i.u.ki.wScan) for i in sent] == [
        (0x11, 0x1D), (0x43, 0x2E), (0x43, 0x2E), (0x11, 0x1D)]
