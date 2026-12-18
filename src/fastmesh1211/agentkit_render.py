"""Render AgentKit zips from the one source (agentkit/SOURCE.md).

Sections are marked <!-- module:common|gui|shell|fs -->. Each
kit is common + the modules the owner granted at binding, so an
agent never reads guidance for tools it does not have. The
panel export (desktop.py) and agentkit/render.py share this.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

MODULES = ("common", "gui", "shell", "fs")

KITS = {
    "gui": {"modules": ("gui",), "label": "GUI 版",
            "tools": "gui",
            "pick": "已有官方工具+SSH、只缺桌面 GUI 的 Agent"},
    "gui-shell": {"modules": ("gui", "shell"), "label": "GUI+Shell 版",
                  "tools": "gui+shell",
                  "pick": "只缺 shell 通道的 Agent"},
    "gui-fs": {"modules": ("gui", "fs"), "label": "GUI+文件 版",
               "tools": "gui+fs",
               "pick": "只缺文件通道的 Agent"},
    "full": {"modules": ("gui", "shell", "fs"), "label": "全量版",
             "tools": "gui+shell+fs",
             "pick": "没有官方工具、全部走 FastMesh 的 Agent"},
}
# Pre-module kit names keep working at the panel/API edge.
ALIASES = {"official": "gui"}

_SECTION = re.compile(
    r"<!-- module:(\w+) -->\n(.*?)\n<!-- /module -->", re.S)


def kit_folder(key: str) -> str:
    return "FastMesh-AgentKit-" + key.replace("-", "+").title() \
        .replace("Gui", "GUI").replace("Fs", "FS")


def parse_source(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {m: [] for m in MODULES}
    for name, body in _SECTION.findall(text):
        if name not in sections:
            raise ValueError(f"unknown module section: {name}")
        sections[name].append(body.strip())
    missing = [m for m in MODULES if not sections[m]]
    if missing:
        raise ValueError(f"SOURCE.md missing sections: {missing}")
    return sections


def render_body(source_text: str, modules) -> str:
    """common + granted modules, in source order of MODULES."""
    sections = parse_source(source_text)
    wanted = ("common",) + tuple(m for m in MODULES[1:]
                                  if m in modules)
    parts = [body for m in wanted for body in sections[m]]
    return "\n\n".join(parts) + "\n"


def render_skill(source_text: str, modules) -> str:
    front = ("---\nname: fastmesh1211\n"
             "description: Operate the owner's Windows PC through "
             "FastMesh1211 (private-network HTTP/MCP). Use for "
             "desktop GUI, screenshots, and the granted modules "
             "in this kit.\n---\n\n")
    return front + render_body(source_text, modules)


def render_start_here(key: str) -> str:
    meta = KITS[key]
    return f"""# Start here — {meta['label']}

1. Read `SKILL.md` (only your granted modules: {meta['tools']}).
2. Env: `FASTMESH1211_URL`, `FASTMESH1211_AGENT_ID` (owner gives
   both; no credential). Join the overlay, register, owner
   approves in panel, then `GET /snapshot` to verify.
3. MCP (optional): `python install.py --config <mcp.json>
   --tools {meta['tools']}`. Tool set is owner-set at binding;
   never widen it yourself.
"""


def render_readme(key: str) -> str:
    meta = KITS[key]
    others = "、".join(f"{KITS[k]['label']} {kit_folder(k)}.zip"
                        for k in KITS if k != key)
    return f"""# FastMesh 接入包：{meta['label']}

给{meta['pick']}。包内无秘密：给 Agent 服务地址（面板概览的
监听地址）和 Agent ID，它进同一内网申请绑定，你在面板
「接入 Agent」批准即可。模块集绑定时由你定，Agent 不自报。

其他版本：{others}。按 Agent 缺什么选，只缺哪条通道加哪个
模块；拿错换一份即可，连接与绑定规矩相同。
"""


def render_manifest(key: str, version: str) -> str:
    meta = KITS[key]
    return json.dumps(
        {"name": kit_folder(key), "kit": key,
         "label": meta["label"], "modules": list(meta["modules"]),
         "mcp_tools": meta["tools"], "version": version,
         "min_service_version": version},
        ensure_ascii=False, indent=1) + "\n"


def render_mcp_template(key: str) -> str:
    return json.dumps(
        {"mcpServers": {"fastmesh1211": {
            "command": "fastmesh1211-mcp",
            "env": {"FASTMESH1211_URL": "http://100.x.y.z:8001",
                    "FASTMESH1211_AGENT_ID":
                        "replace-with-your-agent-id",
                    "FASTMESH1211_MCP_TOOLS": KITS[key]["tools"]}}}},
        ensure_ascii=False, indent=2) + "\n"


def build_kit(key: str, source_text: str, version: str,
              extra_files: dict[str, bytes], out_dir: Path) -> Path:
    """Write one kit zip. extra_files: arcname -> bytes for the
    code files (install.py, client.py, mcp_server.py, and for
    full also docs/API.md)."""
    meta = KITS[key]
    folder = kit_folder(key)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{folder}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{folder}/START-HERE.md", render_start_here(key))
        z.writestr(f"{folder}/SKILL.md",
                   render_skill(source_text, meta["modules"]))
        z.writestr(f"{folder}/README-接入说明.md",
                   render_readme(key))
        z.writestr(f"{folder}/manifest.json",
                   render_manifest(key, version))
        z.writestr(f"{folder}/templates/mcp.json",
                   render_mcp_template(key))
        for arc, raw in sorted(extra_files.items()):
            z.writestr(f"{folder}/{arc}", raw)
    return out
