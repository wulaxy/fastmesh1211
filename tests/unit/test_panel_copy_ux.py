"""Panel human redesign (0.10.41): 复制 Token and 重置 Token are
separate actions; pre-sealing tokens say 先重置一次，之后可复制;
nav is 7 pages with badges; overview answers 需要你处理/谁在做什么."""
from fastmesh1211.desktop import PANEL_HTML, dedupe_events, human_event


def test_copy_and_reset_are_separate():
    assert "复制 Token" in PANEL_HTML
    assert "重置 Token" in PANEL_HTML
    assert "copyAgentToken" in PANEL_HTML
    assert "askResetAgent" in PANEL_HTML
    assert "copyLegacyToken" in PANEL_HTML
    assert "askResetLegacy" in PANEL_HTML
    # The old merged reissue-and-copy wording is gone.
    assert "发新 Token 并复制" not in PANEL_HTML
    assert "现有 Token 的原文无法查看或复制" not in PANEL_HTML


def test_pre_sealing_token_says_reset_once():
    assert "先重置一次，之后可复制" in PANEL_HTML


def test_reset_confirm_and_new_token_dialog():
    assert "重置后旧 Token 立即失效" in PANEL_HTML
    assert "新 Token 已自动复制到剪贴板" in PANEL_HTML
    assert "token-once" in PANEL_HTML
    assert "user-select:text" in PANEL_HTML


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


def test_wizard_three_steps():
    for text in ("接入新 Agent", "建身份", "勾能力",
                 "导出接入包 + 发 Token", "创建身份并发 Token"):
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
