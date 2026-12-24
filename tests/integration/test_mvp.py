#!/usr/bin/env python3
"""MVP smoke tests for fastmesh1211 (device-binding auth via X-FastMesh-Agent-Id)."""
import json
import os
import time
import urllib.request
import urllib.error
import mimetypes

BASE = os.environ.get("FASTMESH1211_URL") or os.environ.get("MUSE_AGENT_URL", "http://127.0.0.1:8001")
AGENT_ID = os.environ.get("FASTMESH1211_AGENT_ID") or os.environ.get("MUSE_AGENT_ID") or "integration-test"
proxy_url = os.environ.get("FASTMESH1211_PROXY") or os.environ.get("MUSE_AGENT_PROXY")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url} if proxy_url else {}))

def req(method, path, body=None, headers=None, raw=False):
    url = BASE + path
    data = None
    h = {"X-FastMesh-Agent-Id": AGENT_ID}
    if headers:
        h.update(headers)
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with opener.open(r, timeout=30) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

def exec_and_wait(program, args, timeout=30):
    status, body = req("POST", "/exec", {"program": program, "args": args, "cwd": None, "timeout": timeout})
    assert status == 200, (status, body)
    task_id = json.loads(body)["task_id"]
    for _ in range(30):
        status, body = req("GET", f"/tasks/{task_id}")
        assert status == 200, (status, body)
        d = json.loads(body)
        if d["status"] in ("done", "failed"):
            return d
        time.sleep(1)
    raise AssertionError(f"task {task_id} did not finish")

print("== 1 health ==")
s, b = req("GET", "/health")
print(s, b.decode())

print("== 2 exec python chinese ==")
d = exec_and_wait("python", ["-c", "print('你好，世界')"])
print("status:", d["status"], "rc:", d["returncode"], "stdout:", repr(d["stdout"]), "stderr:", repr(d["stderr"]), "err:", d["error"])

print("== 2b exec py chinese (fallback if python stub fails) ==")
d2 = exec_and_wait("py", ["-c", "print('你好，世界')"])
print("status:", d2["status"], "rc:", d2["returncode"], "stdout:", repr(d2["stdout"]))

print("== 3 special chars ==")
d3 = exec_and_wait("py", ["-c", "import sys; print(sys.argv[1])", "测试 & 特殊字符"])
print("status:", d3["status"], "rc:", d3["returncode"], "stdout:", repr(d3["stdout"]))

print("== 4 files ==")
import tempfile
from urllib.parse import quote
test_dir = os.path.join(tempfile.gettempdir(), "fastmesh-it")
os.makedirs(test_dir, exist_ok=True)
dest = os.path.join(test_dir, "你好.txt")
content = "hello 测试文件\n".encode("utf-8")
r = urllib.request.Request(
    BASE + f"/files/upload-raw?path={quote(dest)}", data=content,
    headers={"X-FastMesh-Agent-Id": AGENT_ID,
             "Content-Type": "application/octet-stream"}, method="POST")
with opener.open(r, timeout=30) as resp:
    print("upload:", resp.status, resp.read().decode())
s, b = req("GET", f"/files/list?path={quote(test_dir)}")
print("list:", s, b.decode(errors="replace"))
s, b = req("GET", f"/files/download?path={quote(dest)}")
print("download:", s, b.decode())

print("== 5 long task ==")
status, body = req("POST", "/exec", {"program": "py", "args": ["-c", "import time; time.sleep(10); print('done')"], "timeout": 30})
task_id = json.loads(body)["task_id"]
print("task_id:", task_id)
s, b = req("GET", f"/tasks/{task_id}")
print("immediate:", json.loads(b)["status"])
time.sleep(3)
s, b = req("GET", f"/tasks/{task_id}")
print("after 3s:", json.loads(b)["status"])
for _ in range(15):
    s, b = req("GET", f"/tasks/{task_id}")
    d = json.loads(b)
    if d["status"] in ("done", "failed"):
        print("final:", d["status"], "rc:", d["returncode"], "stdout:", repr(d["stdout"]))
        break
    time.sleep(1)
print("ALL DONE")
