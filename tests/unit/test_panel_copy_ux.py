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
    for page in ("home", "agents", "timeline", "mailbox",
                 "listeners", "settings", "logs"):
        assert f'data-page="{page}"' in PANEL_HTML
    assert 'id="badge-timeline"' in PANEL_HTML
    assert 'id="badge-mailbox"' in PANEL_HTML
    # Agent+接入 merged; 关于 folded into 设置.
    assert 'data-page="agent"' not in PANEL_HTML
    assert 'data-page="about"' not in PANEL_HTML


def test_overview_one_screen_sections():
    for text in ("需要你处理", "谁在做什么", "最近事件",
                 "没有需要你处理的事"):
        assert text in PANEL_HTML


def test_no_manual_agent_add_active_register_only():
    for gone in ("建身份</div>", "创建身份", "createAgent",
                 "new-agent-id", "wizardTier"):
        assert gone not in PANEL_HTML
    for text in ("接入新 Agent", "导出接入包到桌面",
                 "设备绑定申请", "新建身份并绑定",
                 "绑定到这个 Agent"):
        assert text in PANEL_HTML


def test_timeline_humanized_filters():
    for text in ("全部", "失败与待核对", "待批准", "待核对",
                 "已折叠", "详情"):
        assert text in PANEL_HTML
    # Raw stats dump is gone from the timeline.
    assert "服务端统计" not in PANEL_HTML


def test_settings_single_network_save_and_danger_zone():
    assert PANEL_HTML.count("保存网络设置") == 1
    assert "危险区" in PANEL_HTML
    assert "开关即时保存" in PANEL_HTML


def test_mailbox_chinese_states():
    for text in ("未读", "已读", "已解决", "委派等待接受",
                 "委派已接受", "委派已拒绝"):
        assert text in PANEL_HTML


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
