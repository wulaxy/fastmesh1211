"""Panel human redesign: device binding is the only access
path (no credential copy/reset UI); nav is 7 pages with badges;
overview answers 需要你处理/谁在做什么."""
from fastmesh1211.desktop import PANEL_HTML, dedupe_events, human_event


def test_no_credential_ui_device_binding_only():
    for gone in ("复制 Token", "重置 Token", "copyAgentToken",
                 "askResetAgent", "copyLegacyToken",
                 "askResetLegacy", "token-once", "旧 Token"):
        assert gone not in PANEL_HTML
    for text in ("设备绑定", "已绑定设备", "解除绑定",
                 "还没有绑定设备"):
        assert text in PANEL_HTML


def test_nav_seven_pages_with_badges():
    assert PANEL_HTML.count("data-page=") == 7
    for page in ("home", "agents", "timeline",
                 "listeners", "settings", "logs", "about"):
        assert f'data-page="{page}"' in PANEL_HTML
    assert 'id="badge-timeline"' in PANEL_HTML
    assert 'data-page="mailbox"' not in PANEL_HTML
    assert 'data-page="agent"' not in PANEL_HTML
    # 关于 is its own page (0.11.0), not inside 设置.
    assert 'id="page-about"' in PANEL_HTML
    assert "接入 Agent" in PANEL_HTML
    assert "Agent 与接入" not in PANEL_HTML
    assert 'id="logo-ver"' in PANEL_HTML


def test_overview_one_screen_sections():
    for text in ("需要你处理", "谁在做什么", "最近事件",
                 "没有需要你处理的事"):
        assert text in PANEL_HTML


def test_no_manual_agent_add_active_register_only():
    for gone in ("建身份</div>", "创建身份", "createAgent",
                 "new-agent-id", "wizardTier"):
        assert gone not in PANEL_HTML
    for text in ("接入新 Agent", "导出 GUI 版", "导出全量版",
                 "FastMesh-AgentKit-GUI.zip",
                 "FastMesh-AgentKit-Full.zip",
                 "设备绑定申请", "新建 Agent", "绑定已有 Agent",
                 "新建并绑定", "绑定到这个 Agent", "approve-grid"):
        assert text in PANEL_HTML


def test_timeline_humanized_filters():
    for text in ("全部", "失败", "待批准", "已折叠", "详情"):
        assert text in PANEL_HTML
    for gone in ("待核对", "需要你核对", "确认生效", "作废"):
        assert gone not in PANEL_HTML
    # Raw stats dump is gone from the timeline.
    assert "服务端统计" not in PANEL_HTML


def test_settings_single_network_save():
    assert PANEL_HTML.count("保存网络设置") == 1
    # 0.11.12: switches save instantly and toast 已保存; the
    # heading no longer repeats it.
    assert "气泡与接管" in PANEL_HTML
    # 关于 moved out of 设置 (0.11.0).
    settings = PANEL_HTML.split('id="page-settings"')[1] \
        .split('id="page-logs"')[0]
    assert "about-ver" not in settings


def test_human_event_no_raw_type_or_path():
    row = human_event({"type": "trae.task_stop",
                       "cwd": "D:\\A\\FastMesh1211", "payload": {}})
    assert row["label"] == "Trae 任务完成"
    assert row["folder"] == "FastMesh1211"
    row = human_event({"type": "claude.notification", "cwd": "",
                       "payload": {
                           "notification_type": "permission_prompt"}})
    assert row["label"] == "Claude 通知 · 等待批准"
    row = human_event({"type": "weird.thing", "cwd": "",
                       "payload": {}})
    assert "weird.thing" not in row["label"]


def test_dedupe_events_collapses_repeats():
    rows = dedupe_events([
        {"label": "Trae 任务完成", "folder": "x"},
        {"label": "Trae 任务完成", "folder": "x"},
        {"label": "Claude 通知", "folder": "x"},
    ])
    assert len(rows) == 2
    assert rows[0]["count"] == 2
