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

def exec_and_wait(program, args, timeout=15):
    s, b, _ = req("POST", "/exec", {"program": program, "args": args, "timeout": timeout})
    try:
        task_id = json.loads(b)["task_id"]
    except Exception:
        return {"status": "bad-exec-response", "body": b.decode(errors="replace")}
    for _ in range(20):
        s, b, _ = req("GET", f"/tasks/{task_id}")
        d = json.loads(b)
        if d["status"] in ("done", "failed"):
            return d
        time.sleep(1)
    return {"status": "still-running-after-poll", "task_id": task_id}

def notepads():
    s, b, _ = req("GET", "/gui/windows")
    d = json.loads(b)
    return [w for w in d["windows"] if w["process"].lower() == "notepad.exe"]

print("== desktop now (check for stray text) ==", flush=True)
s, b, dt = req("POST", "/screenshot", {})
open(os.path.expanduser("/tmp/screenshot-desktop-now.png"), "wb").write(b)
print("saved desktop-now, bytes", len(b), flush=True)

print("== notepad count before ==", flush=True)
print(len(notepads()), flush=True)
print("== open notepad gui-test2.txt ==", flush=True)
d = exec_and_wait("cmd", ["/c", "start", "", "notepad.exe", r"D:\fastmesh1211\test\gui-test2.txt"], timeout=15)
print("open task:", d.get("status"), flush=True)
time.sleep(6)
n = notepads()
print("notepad:", len(n), n, flush=True)
pid = n[0]["pid"]
print("== click, wait 2s, type chinese line only ==", flush=True)
s, b, dt = req("POST", "/gui/click", {"x": 960, "y": 540, "button": "left", "clicks": 1})
print("click:", s, b.decode(), flush=True)
time.sleep(2)
s, b, dt = req("POST", "/gui/type", {"text": "fastmesh1211 GUI test 你好"})
print("type:", s, b.decode(), flush=True)
time.sleep(1)
print("== screenshot ==", flush=True)
s, b, dt = req("POST", "/screenshot", {})
open(os.path.expanduser("/tmp/screenshot-notepad.png"), "wb").write(b)
print("saved, bytes", len(b), flush=True)
print("== kill by PID ==", flush=True)
n = notepads()
print("now:", len(n), flush=True)
d = exec_and_wait("taskkill", ["/PID", str(pid), "/F"], timeout=15)
print("kill:", d.get("status"), d.get("returncode"), flush=True)
time.sleep(2)
print("after kill:", len(notepads()), flush=True)
print("GUI TEST 3 DONE", flush=True)
