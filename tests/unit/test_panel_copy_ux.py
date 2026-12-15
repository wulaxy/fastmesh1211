"""Panel token-copy UX: existing tokens are hash-only, so the panel
must say so and offer reissue-and-copy instead of a dead copy path."""
from fastmesh1211.desktop import PANEL_HTML


def test_agent_row_offers_reissue_and_copy():
    assert "发新 Token 并复制" in PANEL_HTML
    assert "askRotateAgent" in PANEL_HTML
    assert "现有 Token 的原文无法查看或复制" in PANEL_HTML
    assert "轮换 Token" not in PANEL_HTML


def test_new_token_auto_copies_and_is_selectable():
    assert "Token 已自动复制到剪贴板" in PANEL_HTML
    assert "token-once" in PANEL_HTML
    assert "user-select:text" in PANEL_HTML


def test_legacy_copy_disabled_with_reason():
    assert "原文已删除，不可复制" in PANEL_HTML
