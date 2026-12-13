"""Panel update check against GitHub Releases.

Imported lazily by the desktop panel only (never at GUI startup):
urllib.request costs ~80ms to import and the panel open time was
measured and trimmed in 0.10.22-0.10.24, so keep it that way.

Trust rules, all enforced here rather than in JS:
- Only the hardcoded repo's "latest release" endpoint is queried.
- The installer asset must be named FastMesh-<version>-setup.exe
  and its download URL must live under that repo's releases path.
- The SHA-256 digest from the GitHub API is required; a missing
  digest or a hash mismatch aborts and deletes the download.
- Nothing downloads or installs without an explicit user click in
  the panel; the installer then runs normally (not silent).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

REPO = "wulaxy/fastmesh1211"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
STATE_NAME = "update-state.json"
CHECK_THROTTLE_SECONDS = 6 * 3600
NOTES_MAX_CHARS = 240

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = _VERSION_RE.match((text or "").strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)),
            int(match.group(3)))


def format_version(parts: tuple[int, int, int]) -> str:
    return ".".join(str(p) for p in parts)


def notes_excerpt(body: str | None) -> str:
    """Release notes -> one short plain-text paragraph for the banner.

    Markdown structure is stripped, not rendered: the banner shows
    textContent only, so nothing from the release body can inject
    markup into the panel.
    """
    lines = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        if not line or line.startswith(("```", "![", "|", "---")):
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^[-*+]\s+", "", line)
        line = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
        line = line.replace("`", "").replace("**", "").replace("__", "")
        if line:
            lines.append(line)
    text = " ".join(lines)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > NOTES_MAX_CHARS:
        text = text[:NOTES_MAX_CHARS].rstrip() + "…"
    return text


def select_asset(release: dict, version: str) -> dict | None:
    """The installer asset for `version`, or None if the release
    does not carry a trustworthy one (wrong name, foreign URL, or
    no SHA-256 digest to verify against)."""
    want = f"FastMesh-{version}-setup.exe"
    for asset in release.get("assets") or []:
        if asset.get("name") != want:
            continue
        url = asset.get("browser_download_url") or ""
        if not url.startswith(DOWNLOAD_PREFIX):
            return None
        digest = _DIGEST_RE.match(asset.get("digest") or "")
        if not digest:
            return None
        return {"name": want, "url": url,
                "sha256": digest.group(1).lower(),
                "size": int(asset.get("size") or 0)}
    return None


def state_path(data_dir: Path) -> Path:
    return Path(data_dir) / STATE_NAME


def load_state(data_dir: Path) -> dict:
    try:
        raw = json.loads(state_path(data_dir).read_text(
            encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(data_dir: Path, state: dict) -> None:
    path = state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def _result(current: str, state: dict, *, ok: bool,
            from_cache: bool, error: str | None = None) -> dict:
    latest = state.get("latest_version") or ""
    cur, lat = parse_version(current), parse_version(latest)
    available = bool(cur and lat and lat > cur)
    return {
        "ok": ok,
        "current": current,
        "latest": latest,
        "update_available": available,
        "skipped": bool(available
                        and state.get("skipped_version") == latest),
        "notes": state.get("notes") or "",
        "checked_at": state.get("last_check"),
        "from_cache": from_cache,
        "error": error,
    }


def _fetch_latest(opener) -> dict:
    import urllib.request  # lazy: see module docstring

    request = urllib.request.Request(API_URL, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "FastMesh-update-check",
    })
    open_url = opener or urllib.request.urlopen
    with open_url(request, timeout=8) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("GitHub 返回了无法识别的数据")
    return payload


def check(current: str, data_dir: Path, *, force: bool = False,
          now: float | None = None, opener=None) -> dict:
    """Latest-release check with a 6h cache.

    Automatic checks pass force=False and stay silent on failure
    (the panel decides); a manual click passes force=True and the
    error is surfaced.  A failed check keeps the previous cache so
    a known update does not vanish on a network blip, but the
    throttle timestamp is not refreshed, so the next panel open
    retries instead of waiting out the 6h window.
    """
    now = time.time() if now is None else now
    state = load_state(data_dir)
    last = state.get("last_check")
    if not force and isinstance(last, (int, float)) \
            and now - last < CHECK_THROTTLE_SECONDS \
            and state.get("latest_version"):
        return _result(current, state, ok=True, from_cache=True)
    try:
        release = _fetch_latest(opener)
        if release.get("draft") or release.get("prerelease"):
            raise ValueError("最新发布是草稿或预发布，已忽略")
        parts = parse_version(release.get("tag_name") or "")
        if parts is None:
            raise ValueError("无法识别最新版本号")
        latest = format_version(parts)
        asset = select_asset(release, latest)
        cur = parse_version(current)
        if cur and parts > cur and asset is None:
            raise ValueError(
                "新版本没有可校验的安装包（缺失或无 SHA-256），已中止")
        state = {
            "last_check": now,
            "latest_version": latest,
            "notes": notes_excerpt(release.get("body")),
            "asset": asset,
            "skipped_version": state.get("skipped_version") or "",
        }
        save_state(data_dir, state)
        return _result(current, state, ok=True, from_cache=False)
    except Exception as exc:
        return _result(current, state, ok=False, from_cache=False,
                       error=str(exc) or exc.__class__.__name__)


def skip(data_dir: Path, version: str) -> dict:
    state = load_state(data_dir)
    state["skipped_version"] = version
    save_state(data_dir, state)
    return state


def download_installer(data_dir: Path, dest_dir: Path, *,
                       opener=None, progress=None) -> Path:
    """Download the cached release's installer and verify SHA-256.

    Raises ValueError with a user-readable message on any trust
    failure; the partial/mismatched file is always deleted.
    `progress(done_bytes, total_bytes)` is called per chunk.
    """
    import urllib.request  # lazy: see module docstring

    state = load_state(data_dir)
    asset = state.get("asset") or {}
    latest = state.get("latest_version") or ""
    # Re-validate the cached asset exactly like a fresh one: the
    # state file is local, but never download on its word alone.
    checked = select_asset({"assets": [{
        "name": asset.get("name"),
        "browser_download_url": asset.get("url"),
        "digest": f"sha256:{asset.get('sha256') or ''}",
        "size": asset.get("size"),
    }]}, latest) if latest else None
    if checked is None:
        raise ValueError("没有可下载的更新包，请先检查更新")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / checked["name"]
    part = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(checked["url"], headers={
        "User-Agent": "FastMesh-update-check"})
    open_url = opener or urllib.request.urlopen
    digest = hashlib.sha256()
    done = 0
    total = checked["size"]
    try:
        with open_url(request, timeout=30) as response, \
                part.open("wb") as fh:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
        if digest.hexdigest() != checked["sha256"]:
            raise ValueError("安装包校验失败（SHA-256 不一致），已删除，"
                             "请重新下载")
        part.replace(dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return dest
