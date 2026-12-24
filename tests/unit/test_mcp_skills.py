"""0.10.29 batch4: MCP budget, skill tool references, installer."""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_core_budget_and_new_tools():
    from fastmesh1211.mcp_server import (
        CORE_SCHEMA_BUDGET,
        CORE_TOOLS,
        TOOL_DESCRIPTIONS,
        tool_list_size,
    )
    assert tool_list_size("core") <= CORE_SCHEMA_BUDGET
    # 0.10.38: protocol_task is optional ceremony, out of core.
    # 0.10.45 verbs: file subsumes text_* in core.
    for name in ("observe", "act", "act_sequence", "intent",
                 "exec", "file"):
        assert name in CORE_TOOLS
    for name in ("protocol_task", "window_close", "processes",
                 "process_kill", "operations"):
        assert name in TOOL_DESCRIPTIONS and name not in CORE_TOOLS
    assert "reconcile" not in TOOL_DESCRIPTIONS


def test_skill_referenced_tools_exist():
    from fastmesh1211.mcp_server import TOOL_DESCRIPTIONS
    text = ""
    for f in (ROOT / "skills").rglob("*.md"):
        if f.parent == ROOT / "skills":
            continue  # top SKILL.md is the mandatory core, not a sub-skill
        text += f.read_text(encoding="utf-8")
    text += (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for name in re.findall(r"`([a-z_]+)`", text):
        if "_" in name and name not in (
                "fastmesh_setup", "fastmesh_desktop",
                "fastmesh_host_io", "expected_epoch", "expected_hash",
                "expected_pid", "effect_status", "not_confirmed",
                "not_requested", "window_exists", "window_gone",
                "window_title", "element_exists",
                "element_value_contains", "text_present",
                "file_hash", "process_exists", "create_time", "request_id", "wait_seconds",
                    "verification_category", "exchange_dir", "stopped_at",
                    "result_id", "elapsed_seconds"):
            assert name in TOOL_DESCRIPTIONS, name


def test_launcher_and_uninstall_safety():
    launcher = (ROOT / "scripts/launcher.py").read_text(encoding="utf-8")
    run_bat = (ROOT / "scripts/run.bat").read_text(encoding="utf-8")
    uninstall = (ROOT / "installer/uninstall-task.ps1").read_text(
        encoding="utf-8")
    assert "launcher.py" in run_bat
    assert "settings.log_dir" in launcher
    assert "BASE / \"logs\"" not in launcher
    assert "muse-agent" not in uninstall
    assert 'Get-Process -Name "FastMesh"' not in uninstall
    assert "Resolve-Path" in uninstall and "ExecutablePath" in uninstall


def test_installer_merge_check_uninstall(tmp_path):
    cfg = tmp_path / "mcp.json"
    cfg.write_text(json.dumps(
        {"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    script = str(ROOT / "agentkit" / "install.py")
    subprocess.run([sys.executable, script, "--config", str(cfg)],
                   check=True, capture_output=True)
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert "other" in data["mcpServers"]
    assert "fastmesh1211" in data["mcpServers"]
    r = subprocess.run([sys.executable, script, "--config", str(cfg),
                        "--check"], capture_output=True)
    assert r.returncode == 0
    subprocess.run([sys.executable, script, "--config", str(cfg),
                    "--uninstall"], check=True, capture_output=True)
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert "fastmesh1211" not in data["mcpServers"]
    assert "other" in data["mcpServers"]
