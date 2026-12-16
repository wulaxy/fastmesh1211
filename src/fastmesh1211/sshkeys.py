"""SSH public-key import into the Windows OpenSSH authorized_keys file.

Lets the owner panel grant an agent SSH access to this PC by pasting
the agent's OpenSSH *public* key. Imported lines are tagged with the
comment ``fastmesh-agent:<agent_id>`` so they can be listed and
removed per agent without ever touching lines the owner (or another
tool) put there by hand.

File location: ``C:\\ProgramData\\ssh\\administrators_authorized_keys``
(the file Windows OpenSSH reads for administrator accounts), unless
the ``FASTMESH_SSH_AUTHORIZED_KEYS`` environment variable points
elsewhere (tests, non-standard installs). The variable is read on
every call, never cached.

Only plain public-key lines are accepted on import: no private keys,
no multi-line pastes, no authorized_keys options prefix
(``command=...``, ``restrict``, ...), and the base64 blob must parse
as the declared key type with a plausible key body. Existing file
content is parsed leniently (options prefixes and foreign comments
are recognised for de-duplication) and preserved byte-for-byte apart
from the line being added or removed.

All validation failures raise ``ValueError`` with a Chinese,
human-readable message the panel can show as-is.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import shutil
import struct
import tempfile
import threading
from pathlib import Path

ENV_AUTHORIZED_KEYS = "FASTMESH_SSH_AUTHORIZED_KEYS"
DEFAULT_AUTHORIZED_KEYS = r"C:\ProgramData\ssh\administrators_authorized_keys"
COMMENT_PREFIX = "fastmesh-agent:"

SUPPORTED_KEY_TYPES = (
    "ssh-ed25519",
    "ssh-rsa",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
)

# Same charset the agent registry allows (agents._AGENT_ID_RE), plus
# uppercase so a display-cased id never breaks the comment tag. No
# spaces or punctuation that could smuggle a second comment token or
# an options prefix into the written line.
_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# authorized_keys option names (sshd(8)); a line starting with one of
# these — or with anything containing "=" or "," — carries an options
# prefix, which import rejects (options change what the key may do;
# the owner can add them by hand afterwards if really wanted).
_OPTION_NAMES = frozenset({
    "cert-authority", "clear", "command", "environment", "expiry-time",
    "from", "no-agent-forwarding", "no-port-forwarding", "no-pty",
    "no-touch-required", "no-user-rc", "no-X11-forwarding",
    "permitlisten", "permitopen", "principals", "restrict",
    "tunnel", "verify-required",
})

# NIST curves for ecdsa-sha2-*: (prime p, coefficient b, coordinate
# size in bytes). a = p - 3 for all three.
_CURVES = {
    "nistp256": (
        int("ffffffff00000001000000000000000000000000ffffffffffffffffffffffff", 16),
        int("5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b", 16),
        32,
    ),
    "nistp384": (
        int("fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffe"
            "ffffffff0000000000000000ffffffff", 16),
        int("b3312fa7e23ee7e4988e056be3f82d19181d9c6efe8141120314088f5013875ac"
            "656398d8a2ed19d2a85c8edd3ec2aef", 16),
        48,
    ),
    "nistp521": (
        (1 << 521) - 1,
        int("0051953eb9618e1c9a1f929a21a0b68540eea2da725b99b315f3b8b489918ef109"
            "e156193951ec7e937b1652c0bd3bb1bf073573df883d2c34f1ef451fd46b503f00", 16),
        66,
    ),
}

_lock = threading.Lock()


# ---------------------------------------------------------------- paths

def authorized_keys_path() -> Path:
    """Where imported keys live (env override wins over the default)."""
    override = os.environ.get(ENV_AUTHORIZED_KEYS, "").strip()
    if override:
        return Path(os.path.expandvars(override)).expanduser()
    return Path(DEFAULT_AUTHORIZED_KEYS)


# ------------------------------------------------------------ validation

def validate_agent_id(agent_id: str) -> str:
    """Return the stripped agent id, or raise ValueError (Chinese)."""
    if not isinstance(agent_id, str) or not _AGENT_ID_RE.match(agent_id.strip()):
        raise ValueError(
            "Agent 标识不合法：只能用字母、数字、连字符和下划线，"
            "且必须以字母或数字开头，最长 64 个字符。")
    return agent_id.strip()


def fingerprint_sha256(blob: bytes) -> str:
    """ssh-keygen style fingerprint: ``SHA256:<base64, no padding>``."""
    digest = hashlib.sha256(blob).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def _read_field(blob: bytes, offset: int) -> tuple[bytes, int]:
    """Read one length-prefixed string from an OpenSSH key blob."""
    if offset + 4 > len(blob):
        raise ValueError("公钥内容太短或已损坏：数据不完整。")
    (size,) = struct.unpack_from(">I", blob, offset)
    offset += 4
    if size > len(blob) - offset:
        raise ValueError("公钥内容太短或已损坏：数据不完整。")
    return blob[offset:offset + size], offset + size


def _check_ec_point(curve: str, point: bytes) -> None:
    p, b, coord = _CURVES[curve]
    if len(point) != 1 + 2 * coord or point[0] != 0x04:
        raise ValueError("公钥内容不完整：椭圆曲线公钥长度不对。")
    x = int.from_bytes(point[1:1 + coord], "big")
    y = int.from_bytes(point[1 + coord:], "big")
    if x >= p or y >= p or (y * y - (x * x * x - 3 * x + b)) % p != 0:
        raise ValueError("公钥内容不合法：椭圆曲线公钥不在曲线上。")


def _check_mpint(raw: bytes, what: str) -> int:
    if not raw:
        raise ValueError(f"公钥内容太短：RSA {what}为空。")
    if raw[0] & 0x80:
        raise ValueError(f"公钥内容不合法：RSA {what}编码错误。")
    value = int.from_bytes(raw, "big")
    if value <= 0:
        raise ValueError(f"公钥内容太短：RSA {what}为空。")
    return value


def _validate_blob(key_type: str, blob: bytes) -> None:
    """Structural check of the decoded blob against its declared type."""
    inner, offset = _read_field(blob, 0)
    try:
        inner_type = inner.decode("ascii")
    except UnicodeDecodeError:
        inner_type = ""
    if inner_type != key_type:
        raise ValueError(
            "公钥类型对不上：行首声明的类型与公钥内容里的类型不一致，"
            "请重新复制完整的公钥行。")

    def field() -> bytes:
        nonlocal offset
        value, offset = _read_field(blob, offset)
        return value

    if key_type == "ssh-ed25519":
        if len(field()) != 32:
            raise ValueError("公钥内容太短：Ed25519 公钥应为 32 字节。")
    elif key_type == "sk-ssh-ed25519@openssh.com":
        if len(field()) != 32:
            raise ValueError("公钥内容太短：Ed25519 公钥应为 32 字节。")
        if not field():  # application, normally "ssh:"
            raise ValueError("公钥内容不完整：缺少安全密钥的应用标识。")
    elif key_type == "ssh-rsa":
        exponent = _check_mpint(field(), "指数")
        modulus = _check_mpint(field(), "模数")
        if exponent < 3 or exponent % 2 == 0:
            raise ValueError("公钥内容不合法：RSA 指数不对。")
        if modulus.bit_length() < 1024:
            raise ValueError("公钥太短：RSA 密钥至少要 1024 位，建议 3072 位以上。")
    elif key_type.startswith("ecdsa-sha2-"):
        curve = key_type.removeprefix("ecdsa-sha2-")
        if field() != curve.encode("ascii"):
            raise ValueError("公钥类型对不上：曲线名称与声明的类型不一致。")
        _check_ec_point(curve, field())
    elif key_type == "sk-ecdsa-sha2-nistp256@openssh.com":
        if field() != b"nistp256":
            raise ValueError("公钥类型对不上：曲线名称与声明的类型不一致。")
        _check_ec_point("nistp256", field())
        if not field():  # application, normally "ssh:"
            raise ValueError("公钥内容不完整：缺少安全密钥的应用标识。")

    if offset != len(blob):
        raise ValueError("公钥内容不合法：公钥后面有多余的数据。")


def parse_public_key(pubkey_text: str) -> dict:
    """Validate one OpenSSH public-key line.

    Returns ``{"type", "key_base64", "fingerprint", "comment"}``
    (comment may be ""). Raises ValueError with a Chinese message for
    private keys, multi-line input, options prefixes, unsupported
    types, bad base64, inner/outer type mismatch or truncated keys.
    """
    if not isinstance(pubkey_text, str) or not pubkey_text.strip():
        raise ValueError("公钥是空的：请粘贴一整行 OpenSSH 公钥。")
    text = pubkey_text.strip()
    if "PRIVATE KEY" in text or text.startswith("-----BEGIN"):
        raise ValueError(
            "这是私钥，不能导入：请粘贴对应的公钥（.pub 文件里那一行），"
            "私钥不要发给任何人。")
    if "\n" in text or "\r" in text:
        raise ValueError("公钥只能是一行：请只粘贴一行公钥，不要带多行内容。")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError("公钥里有不可见的控制字符，请重新复制。")

    parts = text.split(None, 2)
    key_type = parts[0]
    if key_type not in SUPPORTED_KEY_TYPES:
        first_option = key_type.split("=", 1)[0].split(",", 1)[0]
        if first_option in _OPTION_NAMES or "=" in key_type or "," in key_type:
            raise ValueError(
                "公钥前面带了 authorized_keys 选项（如 command=、restrict），"
                "不能直接导入：请去掉选项，只粘贴「类型 公钥内容」部分。")
        raise ValueError(
            f"不支持的公钥类型「{key_type}」：只支持 "
            + "、".join(SUPPORTED_KEY_TYPES) + "。")
    if len(parts) < 2:
        raise ValueError("公钥不完整：只有类型，缺少公钥内容。")

    key_base64 = parts[1]
    try:
        blob = base64.b64decode(key_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("公钥内容不是合法的 Base64，请重新复制完整的公钥行。") from None
    if base64.b64encode(blob).decode("ascii") != key_base64:
        raise ValueError("公钥内容不是合法的 Base64，请重新复制完整的公钥行。")
    _validate_blob(key_type, blob)

    return {
        "type": key_type,
        "key_base64": key_base64,
        "fingerprint": fingerprint_sha256(blob),
        "comment": parts[2].strip() if len(parts) > 2 else "",
    }


# ------------------------------------------------------- existing file

def _tagged_agent_id(comment: str) -> str | None:
    """Agent id from a ``fastmesh-agent:<id>`` comment token, if any."""
    for token in comment.split():
        if token.startswith(COMMENT_PREFIX):
            candidate = token.removeprefix(COMMENT_PREFIX)
            if _AGENT_ID_RE.match(candidate):
                return candidate
    return None


def _parse_existing_line(line: str) -> dict | None:
    """Lenient parse of a line already in authorized_keys.

    Recognises plain key lines and lines with an options prefix (the
    key type is the first supported-type token), so de-duplication
    and listing see keys the owner annotated by hand. Returns None
    for blanks, comments and anything unparseable — those lines are
    preserved verbatim and otherwise ignored.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    tokens = stripped.split()
    for index, token in enumerate(tokens):
        if token in SUPPORTED_KEY_TYPES and index + 1 < len(tokens):
            try:
                parsed = parse_public_key(" ".join(tokens[index:]))
            except ValueError:
                return None
            parsed["agent_id"] = _tagged_agent_id(parsed["comment"])
            return parsed
    return None


def _read_lines(path: Path) -> list[str]:
    """File lines with endings kept; [] when the file does not exist.

    surrogateescape keeps foreign bytes (e.g. a non-UTF-8 comment the
    owner wrote) intact across a read/write round-trip.
    """
    try:
        with path.open(encoding="utf-8", errors="surrogateescape",
                       newline="") as handle:
            text = handle.read()
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ValueError(f"读不了 authorized_keys 文件（{path}）：{exc}") from exc
    return text.splitlines(keepends=True)


def _write_lines(path: Path, lines: list[str]) -> None:
    """Atomic-ish replace: temp file in the same dir, fsync, replace."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8",
                           errors="surrogateescape", newline="") as handle:
                handle.write("".join(lines))
                handle.flush()
                os.fsync(handle.fileno())
            if path.exists():
                # Keep the old file's mode bits; on Windows the ACL is
                # inherited from the ssh directory either way.
                shutil.copystat(path, tmp)
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ValueError(
            f"写不了 authorized_keys 文件（{path}）：{exc}。"
            "Windows 上这个文件通常需要管理员权限。") from exc


# ------------------------------------------------------------------ API

def list_keys(agent_id: str | None = None) -> list[dict]:
    """Imported (fastmesh-agent tagged) keys, in file order.

    Each entry: ``{"agent_id", "type", "fingerprint", "comment"}``.
    With ``agent_id``, only that agent's keys. Missing file -> [].
    """
    wanted = validate_agent_id(agent_id) if agent_id is not None else None
    with _lock:
        lines = _read_lines(authorized_keys_path())
    keys = []
    for line in lines:
        parsed = _parse_existing_line(line)
        if parsed is None or parsed["agent_id"] is None:
            continue
        if wanted is not None and parsed["agent_id"] != wanted:
            continue
        keys.append({
            "agent_id": parsed["agent_id"],
            "type": parsed["type"],
            "fingerprint": parsed["fingerprint"],
            "comment": parsed["comment"],
        })
    return keys


def import_key(agent_id: str, pubkey_text: str) -> dict:
    """Validate and append ``pubkey_text`` tagged for ``agent_id``.

    The pasted comment is replaced by ``fastmesh-agent:<agent_id>``.
    Raises ValueError if the key is invalid or its fingerprint is
    already in the file (tagged or not, any agent). Creates the
    directory and file when missing; other lines are preserved.
    Returns ``{"agent_id", "type", "fingerprint", "comment"}``.
    """
    agent_id = validate_agent_id(agent_id)
    parsed = parse_public_key(pubkey_text)
    comment = COMMENT_PREFIX + agent_id
    new_line = f"{parsed['type']} {parsed['key_base64']} {comment}\n"

    with _lock:
        path = authorized_keys_path()
        lines = _read_lines(path)
        for line in lines:
            existing = _parse_existing_line(line)
            if existing and existing["fingerprint"] == parsed["fingerprint"]:
                owner = (f"（已绑定 Agent「{existing['agent_id']}」）"
                         if existing["agent_id"] else "（文件里已有一行相同的）")
                raise ValueError(
                    f"这把公钥已经导入过了{owner}，指纹 {parsed['fingerprint']}，"
                    "不能重复导入。")
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += "\n"
        lines.append(new_line)
        _write_lines(path, lines)

    return {
        "agent_id": agent_id,
        "type": parsed["type"],
        "fingerprint": parsed["fingerprint"],
        "comment": comment,
    }


def remove_key(agent_id: str, fingerprint: str) -> bool:
    """Remove ``fingerprint`` only if tagged for ``agent_id``.

    Accepts the fingerprint with or without the ``SHA256:`` prefix.
    Returns True when a line was removed, False when no line tagged
    for this agent carries that fingerprint (including when the key
    belongs to another agent or is untagged — those are never
    touched). Other lines are preserved verbatim.
    """
    agent_id = validate_agent_id(agent_id)
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        raise ValueError("指纹是空的：请提供要删除的公钥指纹。")
    wanted = fingerprint.strip()
    if not wanted.startswith("SHA256:"):
        wanted = "SHA256:" + wanted
    body = wanted.removeprefix("SHA256:").rstrip("=")
    if not re.fullmatch(r"[A-Za-z0-9+/]{43}", body):
        raise ValueError(
            "指纹格式不对：应为 SHA256: 后跟 43 个 Base64 字符"
            "（ssh-keygen 显示的那种）。")
    wanted = "SHA256:" + body

    with _lock:
        path = authorized_keys_path()
        lines = _read_lines(path)
        kept = []
        removed = False
        for line in lines:
            parsed = _parse_existing_line(line)
            if (parsed is not None
                    and parsed["agent_id"] == agent_id
                    and parsed["fingerprint"] == wanted):
                removed = True
                continue
            kept.append(line)
        if removed:
            _write_lines(path, kept)
    return removed
