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

print("== health ==", flush=True)
s, b, dt = req("GET", "/health")
print(s, b.decode(), f"{dt:.1f}s", flush=True)

print("== system ==", flush=True)
s, b, dt = req("GET", "/system")
print("status", s, f"{dt:.1f}s", flush=True)
d = json.loads(b)
print("cpu", d["cpu"], flush=True)
print("memory", d["memory"], flush=True)
print("disks", d["disks"], flush=True)
print("process_count", d["process_count"], "top", d["top_processes"][:3], flush=True)

print("== gui/screen ==", flush=True)
s, b, dt = req("GET", "/gui/screen")
print(s, b.decode(), f"{dt:.1f}s", flush=True)

print("== gui/windows ==", flush=True)
s, b, dt = req("GET", "/gui/windows")
print("status", s, f"{dt:.1f}s", flush=True)
d = json.loads(b)
print("count", d["count"], flush=True)
for w in d["windows"][:20]:
    print("  ", w, flush=True)

print("== gui/move 10,10 ==", flush=True)
s, b, dt = req("POST", "/gui/move", {"x": 10, "y": 10})
print(s, b.decode(), f"{dt:.1f}s", flush=True)

print("== screenshot ==", flush=True)
s, b, dt = req("POST", "/screenshot", {})
print("status", s, f"bytes={len(b)} {dt:.1f}s", flush=True)
if s == 200:
    path = os.path.expanduser("/tmp/screenshot-test.png")
    open(path, "wb").write(b)
    print("saved", path, flush=True)
    from PIL import Image
    import io, statistics
    img = Image.open(io.BytesIO(b))
    print("size", img.size, "mode", img.mode, flush=True)
    gray = img.convert("L")
    px = list(gray.getdata())
    print("pixel min/max/mean", min(px), max(px), round(sum(px)/len(px), 1), flush=True)
    # sample variance via extrema of downscaled image
    small = gray.resize((64, 36))
    vals = list(small.getdata())
    print("downscaled std", round(statistics.pstdev(vals), 1), flush=True)
print("PHASE2 DONE", flush=True)
