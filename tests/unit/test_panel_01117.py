"""0.11.17: panel + bubble visual polish, no feature change.

Panel: quiet white section surfaces, soft tinted status pills,
segmented track with raised choice, one focus ring, dashed empty
states, row hover — controls stay the one 32px box.
Bubble: notched broken border kept; dot ring, soft shadow under
the body only, top break stays transparent.
"""
from fastmesh1211 import __version__
from fastmesh1211.desktop import PANEL_HTML


def test_version_01117():
    assert tuple(int(x) for x in __version__.split(".")) >= (0, 11, 17)


def test_panel_surfaces_and_pills():
    assert "--paper:#f4f7fb" in PANEL_HTML
    assert "--ring:0 0 0 3px rgba(37,99,235,.16)" in PANEL_HTML
    assert "box-shadow:var(--ring)" in PANEL_HTML
    # Sections are quiet white surfaces; rows hover inside them.
    assert ".sect{margin-bottom:16px;background:var(--surface)" \
        in PANEL_HTML
    assert "border-radius:14px" in PANEL_HTML
    assert ".row:hover{background:var(--hover)}" in PANEL_HTML
    # Status pills: soft tints, green ok, pill radius.
    assert "border-radius:999px" in PANEL_HTML
    assert ".chip.ok{background:var(--green-soft)" in PANEL_HTML
    # Segmented: recessed track, raised white choice.
    assert "background:#e9eff7" in PANEL_HTML
    assert ".seg button.active{background:var(--surface)" \
        in PANEL_HTML
    # Empty states read as empty, not as a stray line of text.
    assert "border:1px dashed var(--line)" in PANEL_HTML
    # One control box unchanged.
    assert "--ctl-h:32px" in PANEL_HTML
    assert "--ctl-r:7px" in PANEL_HTML


def test_bubble_polish_keeps_notch():
    from fastmesh1211.overlay import APP_COLORS, BODY_Y, DOT_COLORS, render_bubble
    img = render_bubble("Muse · 子代理·界面打磨",
                        task_status="running", app_status="normal",
                        duration="12:34", operation="执行命令")
    cy = BODY_Y + 18
    # Dot centre is still the exact task colour.
    assert img.getpixel((18, cy))[:3] == DOT_COLORS["running"]
    # Ring around the dot is the app tint, not the border blue.
    ring = img.getpixel((12, cy))[:3]
    tint = APP_COLORS["normal"][2]
    assert all(abs(a - b) < 45 for a, b in zip(ring, tint, strict=True))
    # Top break stays transparent beside the astride label.
    cx = img.size[0] // 2
    assert img.getpixel((cx - 20, BODY_Y - 4))[3] < 40
    assert img.getpixel((2, 2))[3] == 0
    # Body is translucent: desktop shows through, not opaque.
    assert 60 < img.getpixel((cx, cy + 12))[3] < 200
