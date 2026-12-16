"""sshkeys: OpenSSH public-key parsing, fingerprint, tagged
import/list/remove against a tmp authorized_keys file."""
import base64
import struct

import pytest

from fastmesh1211 import sshkeys

# Real keys generated with ssh-keygen; fingerprints are its output.
ED25519 = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINdrrDHlIpUEb18g+yEl3vWG5VoYyQdkUbhI+FrR6Gtn test@example'
ED25519_FP = 'SHA256:9jVqzfTJpEtsvydYHlOZpUhw7NMRPkycmh01QAyusqM'
RSA = 'ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQClB9I8T7Rpk5nGlZcE1yknVtfnt8sqB57s4E4W3X9CtfWRd9H1cekYqCbaV64oLre22L+66soBKAcmphi7//4A41rWDCpSeIK97K3ECJLsW5ngI8V1XiSEhHZPTtYsqXkohjUe7lb4UG4yS9QaVKARc9KIxmG/CtJR3qgo9b0E02ugJlWWi0qMDLMkIctLiTyGlwZYt4Uq7w9FyeOP/ltmKHN+oi74DFvqHXqNz3S/vcJJuDB7cxZxXEmopG/D48pbpzoZLwqO+BKzpH8A2QXSNonuTcsivWItQNpJQaQ8z3xTYzXUYVwzbqsra/Hi9NIr6XI0tiVEq9DSj2Zfjevmi7Ai0vTFHxgdL9weLhbuvxCVMz2Em3DZH/iv7lX2l1dDoYSAWu+EVEz5iQeeEOHwuwwyAA1Y8UT/aZEKzPDCb3q6hsACd7vzEC//Y7PAQZnaT1PM6c6Pkv/m6/VvQyb5e+9/HUjUNVD62xFWv3UWFhHk9EAnhsEi7qvObxG/HKs= test@example'
RSA_FP = 'SHA256:mh+Z9olbnwZR5SK301F0XjB2Qlg7f+zm+asCjdA7fGE'
ECDSA = {
    256: ('ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBDpItuVnq8ngS7awyo37kV23ZrmLdi1na0SymOeCwFaijWx3Xlk23yvpwuktihcbzoU9lGpHc3y0goil6fN7zWM= test@example', 'SHA256:7EClmvNdDVA/X8AwRBTsEEX/9iGlCQDJqsWf6vUveF0'),
    384: ('ecdsa-sha2-nistp384 AAAAE2VjZHNhLXNoYTItbmlzdHAzODQAAAAIbmlzdHAzODQAAABhBDBhVWRIhrn+xuA9y6Y+6fssx2U79R9YxZsJrTyU1hpkUE0dQeqQ7DrLJ340Rk11cdC1LywKDGmVbKGQJSdTq8ahCtMn6tpTP7tSc5P0a7fcLXch7Bl1+fScJOmglkG0MA== test@example', 'SHA256:Y6DgvxhCjrsAyyQL02ean9s63WTQSPOwNbxl6oBQGxQ'),
    521: ('ecdsa-sha2-nistp521 AAAAE2VjZHNhLXNoYTItbmlzdHA1MjEAAAAIbmlzdHA1MjEAAACFBAFxVdWme4JXj3bfooeRmIyvdy4vo9Lp7Et/WkU45xodd2LGvgpklQWqnWauNxiX8yb/MAZac8Slhk8Eab8gs3yZ7wBoV0Tt6nxWnvR4hD/WKni1WQ1LHcZa+5srvT9uUv/csUw2Jd5Kv74FRsGlf0z/05kDA6SGMTXOWHLoxaH0nYziCw== test@example', 'SHA256:QHNBgZZL+4OpxBUD16MIFx7BzREPV6R+BF6puNjVnas'),
}


def _field(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _line(key_type: str, *fields: bytes, comment: str = "") -> str:
    blob = _field(key_type.encode()) + b"".join(_field(f) for f in fields)
    line = f"{key_type} {base64.b64encode(blob).decode()}"
    return f"{line} {comment}" if comment else line


def _ed25519(seed: int, comment: str = "") -> str:
    return _line("ssh-ed25519", bytes([seed]) * 32, comment=comment)


@pytest.fixture()
def auth_file(tmp_path, monkeypatch):
    path = tmp_path / "ssh" / "administrators_authorized_keys"
    monkeypatch.setenv(sshkeys.ENV_AUTHORIZED_KEYS, str(path))
    return path


# ------------------------------------------------------------------ paths

def test_default_path_and_env_override(tmp_path, monkeypatch):
    monkeypatch.delenv(sshkeys.ENV_AUTHORIZED_KEYS, raising=False)
    assert str(sshkeys.authorized_keys_path()) == \
        r"C:\ProgramData\ssh\administrators_authorized_keys"
    target = tmp_path / "custom_keys"
    monkeypatch.setenv(sshkeys.ENV_AUTHORIZED_KEYS, str(target))
    assert sshkeys.authorized_keys_path() == target


# ---------------------------------------------------------------- parsing

def test_parse_real_keys_and_fingerprints():
    parsed = sshkeys.parse_public_key(ED25519)
    assert parsed["type"] == "ssh-ed25519"
    assert parsed["fingerprint"] == ED25519_FP
    assert parsed["comment"] == "test@example"
    assert "=" not in parsed["fingerprint"].removeprefix("SHA256:")

    assert sshkeys.parse_public_key(RSA)["fingerprint"] == RSA_FP
    for line, fingerprint in ECDSA.values():
        assert sshkeys.parse_public_key(line)["fingerprint"] == fingerprint


def test_parse_security_key_types():
    sk_ed = _line("sk-ssh-ed25519@openssh.com", b"\x01" * 32, b"ssh:")
    assert sshkeys.parse_public_key(sk_ed)["type"] == \
        "sk-ssh-ed25519@openssh.com"

    ecdsa_blob = base64.b64decode(ECDSA[256][0].split()[1])
    # Reuse the real nistp256 point: strip type+curve fields.
    offset = 0
    fields = []
    for _ in range(3):
        (size,) = struct.unpack_from(">I", ecdsa_blob, offset)
        offset += 4
        fields.append(ecdsa_blob[offset:offset + size])
        offset += size
    sk_ec = _line("sk-ecdsa-sha2-nistp256@openssh.com",
                  b"nistp256", fields[2], b"ssh:")
    assert sshkeys.parse_public_key(sk_ec)["type"] == \
        "sk-ecdsa-sha2-nistp256@openssh.com"


@pytest.mark.parametrize("text", [
    "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----",
    "-----BEGIN RSA PRIVATE KEY-----\nabc",
    ED25519 + "\n" + RSA,                       # multi-line
    "restrict " + ED25519,                      # options prefix
    'command="echo hi" ' + ED25519,
    "from=192.168.1.0/24,no-pty " + ED25519,
    "ssh-dss AAAAB3NzaC1kc3MAAACB test@example",  # unsupported type
    "ssh-ed25519-cert-v01@openssh.com AAAAI test@example",
    "ssh-ed25519 !!!not-base64!!! test@example",
    "ssh-ed25519 AAA",                          # bad padding
    "ssh-ed25519",                              # no key body
    "",
    "   ",
])
def test_parse_rejects_bad_input(text):
    with pytest.raises(ValueError, match=r"[一-鿿]"):
        sshkeys.parse_public_key(text)


def test_parse_rejects_inner_type_mismatch():
    # ed25519 blob relabelled as rsa, and vice versa.
    ed_blob = ED25519.split()[1]
    with pytest.raises(ValueError, match="类型对不上"):
        sshkeys.parse_public_key(f"ssh-rsa {ed_blob} test@example")
    # ecdsa curve field disagreeing with the declared type.
    line = _line("ecdsa-sha2-nistp384", b"nistp256", b"\x04" + b"\x00" * 96)
    with pytest.raises(ValueError, match="类型对不上"):
        sshkeys.parse_public_key(line)


def test_parse_rejects_too_short_and_truncated():
    with pytest.raises(ValueError, match="太短"):
        sshkeys.parse_public_key(_line("ssh-ed25519", b"\x01" * 16))
    with pytest.raises(ValueError, match="太短"):
        sshkeys.parse_public_key(
            _line("ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\xc0" * 64))
    blob = base64.b64decode(ED25519.split()[1])[:-5]  # truncated field
    line = "ssh-ed25519 " + base64.b64encode(blob).decode()
    with pytest.raises(ValueError, match="太短|不完整"):
        sshkeys.parse_public_key(line)


def test_parse_rejects_trailing_garbage_and_off_curve_point():
    blob = base64.b64decode(ED25519.split()[1]) + b"\x00"
    line = "ssh-ed25519 " + base64.b64encode(blob).decode()
    with pytest.raises(ValueError, match="多余"):
        sshkeys.parse_public_key(line)

    blob = bytearray(base64.b64decode(ECDSA[256][0].split()[1]))
    blob[-1] ^= 0x01  # move the point off the curve
    line = "ecdsa-sha2-nistp256 " + base64.b64encode(bytes(blob)).decode()
    with pytest.raises(ValueError, match="不在曲线上"):
        sshkeys.parse_public_key(line)


@pytest.mark.parametrize("agent_id", [
    "", " ", "-leading", "_leading", "has space", "a/b", "a\\b",
    "a:b", "a.b", "选项", "x" * 65, "a\nb", None, 42,
])
def test_validate_agent_id_rejects_unsafe(agent_id):
    with pytest.raises(ValueError, match=r"[一-鿿]"):
        sshkeys.validate_agent_id(agent_id)


def test_validate_agent_id_accepts_slug():
    assert sshkeys.validate_agent_id("muse-xueqing") == "muse-xueqing"
    assert sshkeys.validate_agent_id("Agent_1") == "Agent_1"


# ------------------------------------------------------------ import/list

def test_import_creates_dirs_file_and_tags(auth_file):
    result = sshkeys.import_key("agent-a", ED25519)
    assert result == {
        "agent_id": "agent-a",
        "type": "ssh-ed25519",
        "fingerprint": ED25519_FP,
        "comment": "fastmesh-agent:agent-a",
    }
    # Pasted comment replaced by the tag; exactly one line written.
    assert auth_file.read_text(encoding="utf-8") == (
        f"ssh-ed25519 {ED25519.split()[1]} fastmesh-agent:agent-a\n")
    assert sshkeys.list_keys() == [result]
    assert sshkeys.list_keys("agent-a") == [result]
    assert sshkeys.list_keys("agent-b") == []


def test_import_preserves_other_lines(auth_file):
    auth_file.parent.mkdir(parents=True)
    original = ("# owner's note\n"
                "\n"
                + _ed25519(7, "manual@pc") + "\n"
                + "restrict " + _ed25519(8, "locked-down") + "\n"
                + "garbage line that is not a key")  # no trailing newline
    auth_file.write_text(original, encoding="utf-8")

    sshkeys.import_key("agent-a", ED25519)
    text = auth_file.read_text(encoding="utf-8")
    assert text.startswith(original + "\n")
    assert text.endswith("fastmesh-agent:agent-a\n")
    # Untagged / options lines are not listed as imported.
    assert [k["agent_id"] for k in sshkeys.list_keys()] == ["agent-a"]


def test_import_dedupes_by_fingerprint_anywhere(auth_file):
    sshkeys.import_key("agent-a", ED25519)
    with pytest.raises(ValueError, match="已经导入过"):
        sshkeys.import_key("agent-a", ED25519)
    with pytest.raises(ValueError, match="已经导入过"):
        sshkeys.import_key("agent-b", ED25519)  # same key, other agent

    # Untagged pre-existing line with the same key also blocks import.
    auth_file.write_text(_ed25519(9, "manual") + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="已经导入过"):
        sshkeys.import_key("agent-a", _ed25519(9, "other-comment"))
    # ... including when that line carries an options prefix.
    auth_file.write_text("restrict " + _ed25519(9) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="已经导入过"):
        sshkeys.import_key("agent-a", _ed25519(9))


def test_list_missing_file_and_ignores_foreign_lines(auth_file):
    assert sshkeys.list_keys() == []
    assert not auth_file.exists()  # listing creates nothing

    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(
        "# comment\n\n"
        + _ed25519(1, "someone@else") + "\n"
        + "ssh-ed25519 not-base64!! fastmesh-agent:agent-a\n"
        + _ed25519(2, "fastmesh-agent:agent-a extra-note") + "\n",
        encoding="utf-8")
    keys = sshkeys.list_keys()
    assert len(keys) == 1
    assert keys[0]["agent_id"] == "agent-a"
    assert keys[0]["comment"] == "fastmesh-agent:agent-a extra-note"


# ----------------------------------------------------------------- remove

def test_remove_only_own_tagged_key(auth_file):
    mine = sshkeys.import_key("agent-a", ED25519)
    other = sshkeys.import_key("agent-b", _ed25519(3))
    with auth_file.open("a", encoding="utf-8") as handle:
        handle.write(_ed25519(4, "manual@pc") + "\n")
    before = auth_file.read_text(encoding="utf-8")

    # Another agent's key and an untagged key are never removed.
    assert sshkeys.remove_key("agent-a", other["fingerprint"]) is False
    untagged_fp = sshkeys.parse_public_key(_ed25519(4))["fingerprint"]
    assert sshkeys.remove_key("agent-a", untagged_fp) is False
    assert auth_file.read_text(encoding="utf-8") == before

    # Own key: bare fingerprint (no SHA256: prefix) also accepted.
    bare = mine["fingerprint"].removeprefix("SHA256:")
    assert sshkeys.remove_key("agent-a", bare) is True
    assert [k["agent_id"] for k in sshkeys.list_keys()] == ["agent-b"]
    assert _ed25519(4, "manual@pc") in auth_file.read_text(encoding="utf-8")
    # Second removal is a no-op False.
    assert sshkeys.remove_key("agent-a", mine["fingerprint"]) is False


def test_remove_missing_file_and_bad_fingerprint(auth_file):
    assert sshkeys.remove_key("agent-a", ED25519_FP) is False
    assert not auth_file.exists()
    for bad in ["", "SHA256:short", "not a fingerprint!!", None]:
        with pytest.raises(ValueError, match=r"[一-鿿]"):
            sshkeys.remove_key("agent-a", bad)


def test_import_rejects_bad_agent_and_key_without_writing(auth_file):
    with pytest.raises(ValueError):
        sshkeys.import_key("bad id!", ED25519)
    with pytest.raises(ValueError, match="私钥"):
        sshkeys.import_key("agent-a", "-----BEGIN OPENSSH PRIVATE KEY-----")
    assert not auth_file.exists()
