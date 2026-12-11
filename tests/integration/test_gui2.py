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
    t0 = time.time()
    try:
        with opener.open(r, timeout=timeout) as resp:
            return resp.status, resp.read(), time.time() - t0
    except urllib.error.HTTPError as e:
        return e.code, e.read(), time.time() - t0

def exec_and_wait(program, args, timeout=30):
    s, b, _ = req("POST", "/exec", {"program": program, "args": args, "timeout": timeout})
    task_id = json.loads(b)["task_id"]
    for _ in range(35):
        s, b, _ = req("GET", f"/tasks/{task_id}")
        d = json.loads(b)
        if d["status"] in ("done", "failed"):
            return d
        time.sleep(1)
    return {"status": "timeout-waiting", "task_id": task_id}

def notepads():
    s, b, _ = req("GET", "/gui/windows")
    d = json.loads(b)
    return [w for w in d["windows"] if w["process"].lower() == "notepad.exe"]

print("== notepad count before ==", flush=True)
n = notepads()
print("notepad windows before:", len(n), flush=True)
assert len(n) == 0

print("== open notepad with fresh file arg ==", flush=True)
d = exec_and_wait("cmd", ["/c", "start", "", "notepad.exe", r"D:\fastmesh1211\test\gui-test.txt"], timeout=15)
print("open task:", d["status"], "rc:", d.get("returncode"), flush=True)
time.sleep(3)
n = notepads()
print("notepad windows after open:", len(n), n, flush=True)
assert len(n) == 1
pid = n[0]["pid"]
print("active title:", n[0]["title"], flush=True)

print("== click center + type ==", flush=True)
s, b, dt = req("POST", "/gui/click", {"x": 960, "y": 540, "button": "left", "clicks": 1})
print("click:", s, b.decode(), f"{dt:.1f}s", flush=True)
time.sleep(1)
s, b, dt = req("POST", "/gui/type", {"text": "fastmesh1211 GUI test 你好"})
print("type:", s, b.decode(), f"{dt:.1f}s", flush=True)
s, b, dt = req("POST", "/gui/key", {"key": "enter"})
print("enter:", s, b.decode(), f"{dt:.1f}s", flush=True)
s, b, dt = req("POST", "/gui/type", {"text": "second line 123"})
print("type2:", s, b.decode(), f"{dt:.1f}s", flush=True)

print("== screenshot ==", flush=True)
s, b, dt = req("POST", "/screenshot", {})
print("status", s, f"bytes={len(b)} {dt:.1f}s", flush=True)
path = os.path.expanduser("/tmp/screenshot-notepad.png")
open(path, "wb").write(b)
print("saved", path, flush=True)

print("== kill only this notepad by PID ==", flush=True)
n = notepads()
print("now:", len(n), n, flush=True)
assert len(n) == 1 and n[0]["pid"] == pid
d = exec_and_wait("taskkill", ["/PID", str(pid), "/F"], timeout=15)
print("kill:", d["status"], "rc:", d.get("returncode"), flush=True)
time.sleep(2)
print("after kill:", len(notepads()), flush=True)
print("GUI TEST 2 DONE", flush=True)
