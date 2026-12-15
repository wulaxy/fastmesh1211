import os, sys, time
sys.path.insert(0, "src")
from fastmesh1211.tasks import ExecRequest, TaskInfo, progress_summary, TASKS, TASKS_LOCK

def test_command_alias():
    r = ExecRequest(command="echo hi")
    assert r.program in ("powershell", "sh")
    assert r.args[-1] == "echo hi"

def test_program_still_works():
    r = ExecRequest(program="python", args=["-c", "pass"])
    assert r.program == "python"

def test_progress_fields_and_stuck():
    t = TaskInfo("t048", "x", [], None, 300)
    t.status = "running"; t.stdout = "hello\n"
    t.started_mono = time.monotonic() - 120
    t.last_activity_mono = time.monotonic() - 90
    p = t.progress()
    assert p["elapsed_seconds"] >= 119
    assert p["last_activity_age_seconds"] >= 89
    assert p["stuck_suspected"] is True
    assert p["stdout_tail"] == "hello\n"
    assert "poll_hint" in p

def test_progress_summary_shape():
    s = progress_summary()
    assert set(s) == {"running", "running_count", "recent_finished"}
