"""Recoverable token storage, encrypted at rest (0.10.41).

Owner requirement: the panel must offer 复制 Token (copy the
CURRENT token) separately from 重置 Token (reset). Hash-only
storage cannot copy, so newly issued/reset tokens are ALSO sealed
with Windows DPAPI (CryptProtectData, current-user scope: only
this Windows user on this machine can unseal) and the ciphertext
lives next to the hash in agents.json. Authentication still
compares SHA-256 hashes only; the sealed copy is read exclusively
by the local owner panel bridge (desktop.PanelApi) to put the
token on the clipboard. No HTTP route returns a token, sealed or
plain, and the public agent view never carries the ciphertext.

Tokens issued before 0.10.41 have no sealed copy: copy is
impossible until the owner resets once (panel says so). On
non-Windows there is no DPAPI, so sealing is unavailable and
copy stays disabled — never fall back to plaintext at rest.
"""
from __future__ import annotations

import base64
import sys

# Entropy binds the blob to this app/purpose so a blob copied into
# another DPAPI consumer does not unseal there.
_ENTROPY = b"FastMesh1211 token vault v1"
_PREFIX = "dpapi1:"


def available() -> bool:
    return sys.platform == "win32"


def seal(plaintext: str) -> str | None:
    """Encrypt for storage; None when DPAPI is unavailable/fails
    (caller then keeps hash-only and copy stays disabled)."""
    if not plaintext or not available():
        return None
    try:
        blob = _crypt(True, plaintext.encode("utf-8"))
    except Exception:
        return None
    return _PREFIX + base64.b64encode(blob).decode("ascii")


def unseal(sealed: str | None) -> str | None:
    """Decrypt a sealed token; None for missing/foreign/corrupt
    blobs or a different Windows user/machine."""
    if not sealed or not str(sealed).startswith(_PREFIX) \
            or not available():
        return None
    try:
        raw = base64.b64decode(str(sealed)[len(_PREFIX):])
        return _crypt(False, raw).decode("utf-8")
    except Exception:
        return None


def _crypt(protect: bool, data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(raw: bytes) -> Blob:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return Blob(len(raw),
                    ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob = _blob(data)
    entropy = _blob(_ENTROPY)
    out_blob = Blob()
    fn = crypt32.CryptProtectData if protect \
        else crypt32.CryptUnprotectData
    # CRYPTPROTECT_UI_FORBIDDEN: never pop a DPAPI prompt.
    ok = fn(ctypes.byref(in_blob), None, ctypes.byref(entropy),
            None, None, 0x1, ctypes.byref(out_blob))
    if not ok:
        raise OSError(f"DPAPI {'protect' if protect else 'unprotect'}"
                      f" failed: {ctypes.GetLastError()}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)
