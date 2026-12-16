"""0.11.12: one panel control system; timeline toolbar regrouped
into two rows; dense aligned ledger rows."""
from fastmesh1211.desktop import PANEL_HTML


def test_one_control_box():
    # Single height/radius tokens drive buttons, selects, inputs,
    # segmented filters; no second "small" button tier.
    assert "--ctl-h:32px" in PANEL_HTML
    assert "--ctl-r:7px" in PANEL_HTML
    assert "height:var(--ctl-h)" in PANEL_HTML
    assert "btn ghost small" not in PANEL_HTML
    assert "btn primary small" not in PANEL_HTML
    assert "btn small" not in PANEL_HTML
    # Custom select chevron, one focus ring, reduced motion.
    assert "appearance:none" in PANEL_HTML
    assert ":focus-visible{outline:2px solid var(--blue)" in PANEL_HTML
    assert "prefers-reduced-motion" in PANEL_HTML


def test_timeline_toolbar_two_rows():
    tools = PANEL_HTML[PANEL_HTML.index('class="tl-tools"'):
                       PANEL_HTML.index('id="timeline-attention"')]
    assert tools.count('class="toolbar"') == 2
    row1, row2 = tools.split('class="toolbar"')[1:]
    # Status segmented + agent/kind selects together.
    for needle in ('id="tl-filter"', 'id="tl-agent"', 'id="tl-kind"'):
        assert needle in row1, needle
    # Selection + cleanup actions grouped on the second row.
    for needle in ('id="tl-count"', 'id="tl-del-sel"',
                   'id="tl-clean-age"', "删除旧记录", "清空全部"):
        assert needle in row2, needle


def test_dense_ledger_rows():
    assert "grid-template-columns:16px 82px 96px 1fr" in PANEL_HTML
    # Kind + duration ride in the row, not only in the detail fold.
    assert "tl-meta" in PANEL_HTML
    # Home events are read-only: no per-row delete there.
    assert "r.events.map(e=>evRow(e,false))" in PANEL_HTML
