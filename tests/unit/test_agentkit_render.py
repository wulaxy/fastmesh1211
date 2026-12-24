"""AgentKit one-source rendering: module isolation + budget."""
import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "agentkit/SOURCE.md").read_text(encoding="utf-8")


def test_render_module_isolation():
    from fastmesh1211.agentkit_render import render_body
    gui = render_body(SOURCE, ("gui",))
    for banned in ("`exec`", "## Shell", "## Files", "expected_hash",
                   "schtasks"):
        assert banned not in gui, banned
    assert "observe" in gui and "device/register" in gui
    shell = render_body(SOURCE, ("gui", "shell"))
    assert "## Shell" in shell and "## Files" not in shell
    fs = render_body(SOURCE, ("gui", "fs"))
    assert "## Files" in fs and "## Shell" not in fs
    full = render_body(SOURCE, ("gui", "shell", "fs"))
    assert "## Shell" in full and "## Files" in full
    assert "module:" not in full


def test_render_unknown_module_rejected():
    from fastmesh1211.agentkit_render import parse_source
    with pytest.raises(ValueError):
        parse_source("<!-- module:nope -->\nx\n<!-- /module -->")


def test_gui_kit_budget_and_contents(tmp_path):
    from fastmesh1211 import __version__
    from fastmesh1211.agentkit_render import build_kit
    out = build_kit("gui", SOURCE, __version__,
                    {"install.py": b"# x"}, tmp_path)
    assert out.name == "FastMesh-AgentKit-GUI.zip"
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        start = z.read("FastMesh-AgentKit-GUI/START-HERE.md")
        skill = z.read("FastMesh-AgentKit-GUI/SKILL.md")
        manifest = json.loads(
            z.read("FastMesh-AgentKit-GUI/manifest.json"))
    assert len(start) + len(skill) <= 4096
    assert manifest["modules"] == ["gui"]
    assert manifest["version"] == __version__
    assert not any("VARIANT" in n or "mailbox" in n.lower()
                   for n in names)


def test_manifest_version_aligned():
    from fastmesh1211 import __version__
    manifest = json.loads(
        (ROOT / "agentkit/manifest.json").read_text())
    assert manifest["version"] == __version__
    assert manifest["kits"] == ["gui", "gui-shell", "gui-fs",
                                 "full"]


def test_resolve_kit_alias_and_manifest_version_guard(tmp_path):
    from fastmesh1211 import __version__
    from fastmesh1211.agentkit_render import build_kit, resolve_kit
    assert resolve_kit("official") == "gui"
    assert resolve_kit("GUI") == "gui"
    assert resolve_kit("nope") is None
    out = build_kit("official", SOURCE, __version__,
                    {"install.py": b"# x"}, tmp_path)
    assert out.name == "FastMesh-AgentKit-GUI.zip"
    manifest = json.loads(zipfile.ZipFile(out).read(
        "FastMesh-AgentKit-GUI/manifest.json"))
    assert manifest["version"] == __version__
    with pytest.raises(ValueError, match="__version__"):
        build_kit("full", SOURCE, "0.11.26", {}, tmp_path)


def test_top_skill_is_router_and_start_here_quickstart(tmp_path):
    from fastmesh1211 import __version__
    from fastmesh1211.agentkit_render import build_kit
    top = (ROOT / "skills/SKILL.md").read_text(encoding="utf-8")
    assert len(top.encode()) < 1200
    assert "fastmesh-setup" in top and "fastmesh-desktop" in top
    assert "fastmesh-host-io" in top
    assert "GET /events/wait" in top
    out = build_kit("gui", SOURCE, __version__, {}, tmp_path)
    with zipfile.ZipFile(out) as z:
        start = z.read("FastMesh-AgentKit-GUI/START-HERE.md").decode()
        skill = z.read("FastMesh-AgentKit-GUI/SKILL.md").decode()
    assert "POST /device/register" in start
    assert "GET /snapshot" in start and "observe" in start
    assert "HTTP/MCP/SDK" in start
    assert len(start.encode()) + len(skill.encode()) <= 4096


def test_repo_skills_match_source():
    """skills/ is rendered, not hand-written: regenerate in
    memory and compare."""
    import subprocess
    import sys
    before = {p: p.read_bytes()
              for p in (ROOT / "skills").rglob("SKILL.md")}
    subprocess.run([sys.executable, str(ROOT / "agentkit/render.py"),
                    "--write-skills"], check=True,
                   capture_output=True)
    for p, raw in before.items():
        assert p.read_bytes() == raw, p
