"""0.10.29 batch3: effect verification + missing basics."""
import hashlib
import subprocess
import sys

from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.verify import verify

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))


def test_verify_file_conditions(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("hello", encoding="utf-8")
    digest = hashlib.sha256(b"hello").hexdigest()
    ev = verify({"kind": "file_hash", "path": str(f),
                 "sha256": digest}, timeout=0)
    assert ev["effect_status"] == "confirmed"
    ev = verify({"kind": "file_hash", "path": str(f),
                 "sha256": "0" * 64}, timeout=0)
    assert ev["effect_status"] == "violated"
    ev = verify({"kind": "file_exists", "path": str(tmp_path / "no")},
                timeout=0)
    assert ev["effect_status"] == "not_confirmed"
    assert verify(None)["effect_status"] == "not_requested"


def test_text_read_write_hash_guard(tmp_path):
    path = str(tmp_path / "sub" / "note.txt")
    r = client.post("/files/text-write",
                    json={"path": path, "text": "你好"}, headers=H)
    assert r.status_code == 200
    assert r.json()["evidence"]["effect_status"] == "confirmed"
    digest = r.json()["sha256"]
    got = client.get("/files/text-read", params={"path": path},
                     headers=H).json()
    assert got["text"] == "你好" and got["sha256"] == digest
    r = client.post("/files/text-write",
                    json={"path": path, "text": "x",
                          "expected_hash": "0" * 64}, headers=H)
    assert r.status_code == 409
    r = client.post("/files/text-write",
                    json={"path": path, "text": "好",
                          "expected_hash": digest}, headers=H)
    assert r.status_code == 200


def test_process_list_and_kill_guard():
    proc = subprocess.Popen([sys.executable, "-c",
                             "import time; time.sleep(30)"])
    try:
        rows = client.get("/system/processes",
                          params={"limit": 500},
                          headers=H).json()["processes"]
        mine = [r for r in rows if r["pid"] == proc.pid]
        assert mine and mine[0]["create_time"]
        r = client.post("/system/process-kill",
                        json={"pid": proc.pid,
                              "create_time": mine[0]["create_time"] + 999},
                        headers=H)
        assert r.status_code == 409
        r = client.post("/system/process-kill",
                        json={"pid": proc.pid,
                              "create_time": mine[0]["create_time"]},
                        headers=H)
        assert r.status_code == 200
        assert r.json()["evidence"]["effect_status"] == "confirmed"
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
