import os, time, json, urllib.request, urllib.error
BASE = os.environ.get("FASTMESH1211_URL") or os.environ.get("MUSE_AGENT_URL", "http://127.0.0.1:8001")
TOKEN = open(os.environ.get("FASTMESH1211_TOKEN_FILE") or os.environ.get("MUSE_AGENT_TOKEN_FILE", os.path.expanduser("~/.config/fastmesh1211/token.txt"))).read().strip()
proxy_url = os.environ.get("FASTMESH1211_PROXY") or os.environ.get("MUSE_AGENT_PROXY")
opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url} if proxy_url else {}))

def req(method, path, body=None, timeout=120):
    h = {"X-FastMesh-Token": TOKEN}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with opener.open(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

print("== regression: health ==", flush=True)
s, b = req("GET", "/health")
print(s, b.decode(), flush=True)
print("== regression: exec chinese ==", flush=True)
s, b = req("POST", "/exec", {"program": "python", "args": ["-c", "print('你好，世界')"], "timeout": 30})
tid = json.loads(b)["task_id"]
for _ in range(20):
    s2, b2 = req("GET", f"/tasks/{tid}")
    d = json.loads(b2)
    if d["status"] in ("done", "failed"):
        print("chinese exec:", d["status"], "rc:", d["returncode"], "stdout:", repr(d["stdout"]), flush=True)
        break
    time.sleep(1)
print("== regression: special chars ==", flush=True)
s, b = req("POST", "/exec", {"program": "py", "args": ["-c", "import sys; print(sys.argv[1])", "测试 & 特殊字符"], "timeout": 30})
tid = json.loads(b)["task_id"]
for _ in range(20):
    s2, b2 = req("GET", f"/tasks/{tid}")
    d = json.loads(b2)
    if d["status"] in ("done", "failed"):
        print("special chars:", d["status"], "rc:", d["returncode"], "stdout:", repr(d["stdout"]), flush=True)
        break
    time.sleep(1)
print("== desktop screenshot now ==", flush=True)
s, b = req("POST", "/screenshot", {})
open(os.path.expanduser("/tmp/screenshot-desktop-after.png"), "wb").write(b)
print("saved desktop-after, bytes", len(b), flush=True)
print("REGRESSION DONE", flush=True)
