"""Agent activity overlay: top bubble with halo + input hooks.

One per-pixel-alpha Win32 layered window (UpdateLayeredWindow from
PIL RGBA images rendered at 4x and downscaled, so edges are properly
antialiased): a rounded-rect bubble at top centre (not a capsule),
hidden when idle.  Body text is only "who · task"; following the
notched-outline / readout-pill pattern (Material floating label,
fieldset legend), the border line itself is broken at top centre
where the elapsed time sits astride the line, and broken again at
bottom centre for the current operation -- no recessed well.  Dot, border and background are
two independent channels: the left dot is the TASK status (green
running, blue waiting, red blocked/failed/needs-reconciliation,
gray stale) and the border/background is the APP status (blue
normal, green recovered/available, red paused/error/takeover-
locked).  The canvas has padding around
the bubble for a glow halo:

* Agent mouse/keyboard takeover — blue halo breathing;
* user-takeover lock — steady halo matching the red border, and only then is the pill
  clickable (click = let the Agent continue).  The halo padding is
  click-through via WM_NCHITTEST, so it never blocks the user's
  clicks;
* failed / unauthorized — short halo matching the border;
* idle and other operations — no halo.

There is deliberately no screen-edge ring: a full-screen layered
window forces DWM to composite the whole desktop every breathing
frame (measured ~10% of a core in dwm.exe at 1920x1080), while the
bubble canvas is ~1% of those pixels.  The loop is event-driven
(MsgWaitForMultipleObjectsEx + wake messages on state change); it
only wakes on a timer for the breathing animation, the dot blink,
display-hold expiry, and a 30s topmost/metrics check.

Always-on-top, never activates, excluded from screen capture
(WDA_EXCLUDEFROMCAPTURE) so Agent screenshots stay clean.

The same thread installs WH_MOUSE_LL / WH_KEYBOARD_LL hooks and
feeds physical (non-injected) input into the activity manager, which
decides whether the user is grabbing control.  The Agent's own
SendInput carries the injected flag and is ignored here.
"""
from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes

GLOW = (37, 99, 235)
GLOW_SOFT = (147, 197, 253)
AMBER = (245, 158, 11)
AMBER_SOFT = (252, 211, 77)
RED = (239, 68, 68)
RED_SOFT = (252, 165, 165)
DOT_BLUE = (59, 130, 246)
WHITE = (255, 255, 255)

# Halo padding around the bubble inside the badge canvas.
PAD_X = 22
PAD_Y = 14
# Bubble geometry: pill body whose border is broken at top centre
# (duration astride the line) and bottom centre (current operation),
# the notched-outline pattern.  BODY_Y is the overhang above/below
# the body so the astride labels are never clipped.
BODY_H = 36
BODY_Y = 9
BUBBLE_H = BODY_Y * 2 + BODY_H
BODY_RADIUS = 18
GAP_PAD = 6       # clear space each side of an astride label
LABEL_H = 15      # backing patch height behind an astride label
PILL_H = BUBBLE_H  # legacy name: badge image height

# Two independent colour channels (never conflated):
#   DOT_COLORS[task_status]     green running | blue waiting |
#                               red blocked | gray stale
#   APP_COLORS[app_status]      blue normal | green recovered |
#                               red paused/error/locked
# APP_COLORS values: (border, background, label tint, body text,
# label text).  Light tinted body, saturated border.
DOT_COLORS = {
    "running": (34, 197, 94),
    "waiting": (59, 130, 246),
    "blocked": (239, 68, 68),
    "stale": (148, 163, 184),
}
APP_COLORS = {
    "normal": ((37, 99, 235), (242, 247, 255), (219, 234, 254),
               (30, 58, 138), (29, 78, 216)),
    "recovered": ((22, 163, 74), (243, 253, 246), (220, 252, 231),
                  (20, 83, 45), (21, 128, 61)),
    "paused": ((220, 38, 38), (255, 245, 245), (254, 226, 226),
               (127, 29, 29), (185, 28, 28)),
    "error": ((220, 38, 38), (255, 245, 245), (254, 226, 226),
              (127, 29, 29), (185, 28, 28)),
}
# Legacy single-status names -> (task_status, app_status).
_LEGACY_STATUS = {"blue": ("running", "normal"),
                  "orange": ("waiting", "normal"),
                  "red": ("blocked", "normal"),
                  "gray": ("stale", "normal"),
                  "grey": ("stale", "normal")}

_WS_POPUP = 0x80000000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TOPMOST = 0x00000008
_WS_EX_NOACTIVATE = 0x08000000
_GWL_EXSTYLE = -20
_SW_HIDE = 0
_SW_SHOWNA = 8
_WM_LBUTTONUP = 0x0202
_WM_NCHITTEST = 0x0084
_HTTRANSPARENT = -1
_WM_WAKE = 0x8001  # WM_APP + 1: state/settings/stop wake-up
_QS_ALLINPUT = 0x04FF
_MWMO_INPUTAVAILABLE = 0x0004
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_RBUTTONDOWN = 0x0204
_WM_MBUTTONDOWN = 0x0207
_WM_MOUSEWHEEL = 0x020A
_WM_XBUTTONDOWN = 0x020B
_WM_MOUSEHWHEEL = 0x020E
_WM_KEYDOWN = 0x0100
_WM_SYSKEYDOWN = 0x0104
_WH_MOUSE_LL = 14
_WH_KEYBOARD_LL = 13
_LLMHF_INJECTED = 0x00000001
_LLMHF_LOWER_IL_INJECTED = 0x00000002
_LLKHF_LOWER_IL_INJECTED = 0x00000002
_LLKHF_INJECTED = 0x00000010

_HALO_COLORS = {
    "blue": (GLOW, GLOW_SOFT),
    "amber": (AMBER, AMBER_SOFT),
    "red": (RED, RED_SOFT),
}


def halo_colors_for(app_status: str):
    """Halo always matches the bubble border (app status), never the
    task dot: a blue normal bubble must not wear a red halo just
    because the task is blocked (red dot already says that), and a
    red paused bubble gets a red halo, not amber.  Legacy halo names
    only decide presence/breathing, not hue."""
    border, _bg, tint, _fg, _label = APP_COLORS.get(
        app_status, APP_COLORS["normal"])
    return border, tint

_font_cache: dict = {}


_FONT_FILES = {"bold": "C:/Windows/Fonts/msyhbd.ttc",
               "regular": "C:/Windows/Fonts/msyh.ttc",
               "mono": "C:/Windows/Fonts/consolab.ttf"}


def _font(size: int, weight: str = "bold"):
    key = (size, weight)
    if key not in _font_cache:
        from PIL import ImageFont

        try:
            _font_cache[key] = ImageFont.truetype(
                _FONT_FILES.get(weight, _FONT_FILES["bold"]), size)
        except Exception:
            try:  # Pillow>=10: sized default font (Linux tests)
                _font_cache[key] = ImageFont.load_default(size=size)
            except Exception:
                _font_cache[key] = ImageFont.load_default()
    return _font_cache[key]




def _text_w(draw, text: str, font) -> float:
    if not text:
        return 0.0
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0]


def _ellipsize(draw, text: str, font, max_w: float) -> str:
    if _text_w(draw, text, font) <= max_w:
        return text
    while text and _text_w(draw, text + "…", font) > max_w:
        text = text[:-1]
    return text + "…"


def _bubble_geometry(body_w: int, duration: str, operation: str,
                     draw, label_font, scale: int = 1):
    """(top gap (x0,x1), bottom gap (x0,x1)) in final pixels: the
    stretches where the border line is broken for the astride
    label.  Empty label = no break (None).  Gaps are centred, sized
    to their text, and always leave the rounded ends intact."""
    def gap(text):
        if not text:
            return None
        w = int(_text_w(draw, text, label_font) / scale
                + 2 * GAP_PAD)
        w = min(w, max(40, body_w - 72))
        x0 = (body_w - w) // 2
        return x0, x0 + w

    return gap(duration), gap(operation)


def render_bubble(text: str, *, task_status: str = "running",
                  app_status: str = "normal",
                  duration: str = "", operation: str = "",
                  idle: bool = False):
    """Broken-border bubble image sized to the body text, 4x
    supersampled then downscaled (antialiased edges).  The border
    is drawn as segments that stop either side of the top/bottom
    labels, which sit astride the line in the transparent break
    with a soft same-tint halo so they stay readable over any
    desktop (the readout-pill / notched-outline treatment)."""
    from PIL import Image, ImageDraw, ImageFilter

    border, bg, tint, fg, label_fg = APP_COLORS.get(
        app_status, APP_COLORS["normal"])
    dot = DOT_COLORS.get(task_status, DOT_COLORS["running"])
    scale = 6  # supersample harder: smoother pill/border edges
    font = _font(13 * scale)
    label_font = _font(11 * scale)
    mono_font = _font(11 * scale, "mono")
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    text = _ellipsize(probe, text, font, 300 * scale)
    who0, sep0, rest0 = text.partition(" · ")
    reg0 = _font(13 * scale, "regular")
    text_w = ((_text_w(probe, who0, font)
               + _text_w(probe, sep0 + rest0, reg0)) / scale
              if sep0 else _text_w(probe, text, font) / scale)
    # Body text centred on the whole bubble; width leaves the
    # dot clear on the left at that centred position.
    tw = max(164, int(text_w + 64))
    top_gap, bottom_gap = _bubble_geometry(
        tw, duration, operation, probe, label_font, scale)
    img = Image.new("RGBA", (tw * scale, BUBBLE_H * scale),
                    (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = scale
    alpha = 88 if idle else 118  # translucent body: desktop shows through
    y0, y1 = BODY_Y * s, (BODY_Y + BODY_H) * s
    # Soft drop shadow under the body only (clipped to the lower
    # half so the top border break stays fully transparent).
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [2 * s, y0 + 3 * s, tw * s - 2 * s, y1 + 3 * s],
        radius=BODY_RADIUS * s, fill=(15, 23, 42, 22))
    shadow = shadow.filter(ImageFilter.GaussianBlur(3 * s))
    shadow.paste((0, 0, 0, 0),
                 (0, 0, tw * s, y0 + BODY_H * s // 2))
    img.alpha_composite(shadow)
    d = ImageDraw.Draw(img)
    # Body fill: a barely-there vertical tint (lighter at top),
    # clipped to the pill so the breaks stay transparent and the
    # desktop shows through around the astride labels.
    grad = Image.new("RGBA", (tw * s, BODY_H * s), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    top = bg
    for i in range(BODY_H * s):
        t = i / max(1, BODY_H * s - 1)
        gd.line([0, i, tw * s, i], fill=tuple(
            round(top[k] + (bg[k] - top[k]) * t)
            for k in range(3)) + (alpha,))
    mask = Image.new("L", grad.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [s, 0, tw * s - s, BODY_H * s],
        radius=BODY_RADIUS * s, fill=255)
    img.paste(grad, (0, y0), mask)
    d = ImageDraw.Draw(img)
    # Border segments: rounded ends plus top/bottom lines that stop
    # at the gaps, with round caps on the broken ends.
    lw = max(2, int(1.6 * s))
    col = border + (255 if not idle else 200,)
    r = BODY_RADIUS * s
    for box, a0, a1 in (
            ([s, y0, s + 2 * r, y0 + 2 * r], 180, 270),
            ([tw * s - s - 2 * r, y0, tw * s - s, y0 + 2 * r],
             270, 360),
            ([tw * s - s - 2 * r, y1 - 2 * r, tw * s - s, y1],
             0, 90),
            ([s, y1 - 2 * r, s + 2 * r, y1], 90, 180)):
        d.arc(box, a0, a1, fill=col, width=lw)
    d.line([s, y0 + r, s, y1 - r], fill=col, width=lw)
    d.line([tw * s - s, y0 + r, tw * s - s, y1 - r],
           fill=col, width=lw)
    for gap, gy in ((top_gap, y0), (bottom_gap, y1)):
        if gap is None:
            d.line([s + r, gy, tw * s - s - r, gy],
                   fill=col, width=lw)
        else:
            d.line([s + r, gy, gap[0] * s, gy], fill=col, width=lw)
            d.line([gap[1] * s, gy, tw * s - s - r, gy],
                   fill=col, width=lw)
            cap = lw // 2
            for gx in gap:
                d.ellipse([gx * s - cap, gy - cap,
                           gx * s + cap, gy + cap], fill=col)
    # Status dot, body text, astride labels.
    cy = (BODY_Y + BODY_H // 2) * s
    text_alpha = 225 if idle else 255
    # Dot with a soft same-tint ring (task channel) + highlight.
    d.ellipse([12 * s, cy - 6 * s, 24 * s, cy + 6 * s],
              fill=tint + (text_alpha,))
    d.ellipse([14 * s, cy - 4 * s, 22 * s, cy + 4 * s],
              fill=dot + (text_alpha,))
    tx = (tw - text_w) / 2 * s  # centred on whole bubble
    who, sep, rest = text.partition(" · ")
    if sep:
        reg = _font(13 * scale, "regular")
        d.text((tx, cy), who, anchor="lm",
               fill=fg + (text_alpha,), font=font,
               stroke_width=max(2, s // 2),
               stroke_fill=(255, 255, 255, 170))
        wx = tx + _text_w(d, who, font)
        d.text((wx, cy), sep + rest, anchor="lm",
               fill=fg + (text_alpha,), font=reg,
               stroke_width=max(2, s // 2),
               stroke_fill=(255, 255, 255, 170))
    else:
        d.text((tx, cy), text, anchor="lm",
               fill=fg + (text_alpha,), font=font,
               stroke_width=max(2, s // 2),
               stroke_fill=(255, 255, 255, 170))
    # Astride labels: wide soft tint halo first (readable over any
    # desktop), then the tighter body-tint stroke that visually
    # cuts the border line.
    for label, ly, lf in ((duration, y0, mono_font),
                          (operation, y1, label_font)):
        if not label:
            continue
        d.text((tw * s // 2, ly), label, anchor="mm",
               fill=label_fg + (text_alpha,), font=lf,
               stroke_width=max(3, s),
               stroke_fill=(255, 255, 255, 200 if not idle else 150))
    return img.resize((tw, BUBBLE_H), Image.LANCZOS)


def _render_badge(text: str, dot_rgb=None, *, idle: bool = False,
                  outline=None, status: str = "blue",
                  duration: str = "", operation: str = ""):
    """Compatibility wrapper (selftest/older callers)."""
    task_status, app_status = _LEGACY_STATUS.get(
        status, ("running", "normal"))
    return render_bubble(text, task_status=task_status,
                         app_status=app_status, duration=duration,
                         operation=operation, idle=idle)


def _render_halo(pill_w: int, pill_h: int, color, soft):
    """Glow layer for the full badge canvas (pill + padding): a soft
    blurred outline hugging the pill plus a brighter core edge.
    Alpha is scaled per breathing frame at compose time."""
    from PIL import Image, ImageDraw, ImageFilter

    w, h = pill_w + 2 * PAD_X, pill_h + 2 * PAD_Y
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle(
        [PAD_X - 4, PAD_Y + BODY_Y - 4, PAD_X + pill_w + 3,
         PAD_Y + pill_h - BODY_Y + 3],
        radius=BODY_RADIUS + 4, outline=soft + (255,), width=11)
    img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(6)))
    core = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(core)
    d.rounded_rectangle(
        [PAD_X - 2, PAD_Y + BODY_Y - 2, PAD_X + pill_w + 1,
         PAD_Y + pill_h - BODY_Y + 1],
        radius=BODY_RADIUS + 2, outline=color + (255,), width=4)
    img.alpha_composite(core.filter(ImageFilter.GaussianBlur(2)))
    return img


def _compose_badge(pill, halo, halo_alpha: int) -> bytes:
    """One badge frame as premultiplied BGRA bytes for
    UpdateLayeredWindow.  ``halo`` is the pre-rendered glow layer or
    None; its alpha is scaled by ``halo_alpha`` (0-255)."""
    from PIL import Image, ImageChops

    w = pill.size[0] + 2 * PAD_X
    h = pill.size[1] + 2 * PAD_Y
    if halo is not None and halo_alpha > 0:
        if halo_alpha >= 255:
            img = halo.copy()
        else:
            lut = [i * halo_alpha // 255 for i in range(256)]
            img = halo.copy()
            img.putalpha(halo.getchannel("A").point(lut))
    else:
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    img.alpha_composite(pill, (PAD_X, PAD_Y))
    # UpdateLayeredWindow expects premultiplied alpha; raw RGBA
    # gives bright fringes on antialiased edges.
    r, g, b, a = img.split()
    img = Image.merge("RGBA", (
        ImageChops.multiply(r, a), ImageChops.multiply(g, a),
        ImageChops.multiply(b, a), a))
    return img.tobytes("raw", "BGRA")


# Resume-request dialog geometry (window coords).
DIALOG_W = 430
DIALOG_H = 168
DIALOG_ALLOW = (226, 112, 184, 40)   # x, y, w, h
DIALOG_DENY = (20, 112, 184, 40)
DIALOG_CLOSE = (DIALOG_W - 40, 8, 32, 32)


def _in_rect(x: int, y: int, rect) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def dialog_action_at(x: int, y: int) -> str | None:
    """Pure hit test for the resume-request dialog buttons."""
    if _in_rect(x, y, DIALOG_ALLOW):
        return "allow"
    if _in_rect(x, y, DIALOG_DENY):
        return "deny"
    if _in_rect(x, y, DIALOG_CLOSE):
        return "dismiss"
    return None


def _wrap_text(draw, text: str, font, max_w: int, max_lines: int = 2):
    lines, cur = [], ""
    for ch in text:
        if draw.textbbox((0, 0), cur + ch, font=font)[2] > max_w and cur:
            lines.append(cur)
            cur = ch
            if len(lines) == max_lines:
                break
        else:
            cur += ch
    else:
        if cur:
            lines.append(cur)
    if lines and len(lines) == max_lines and cur \
            and lines[-1] != cur:
        lines[-1] = lines[-1][:-1] + "…"
    return lines[:max_lines]


def _render_dialog(reason: str) -> bytes:
    """Resume-request card as premultiplied BGRA.  Blue-white,
    4x supersampled for smooth edges like the bubble.  Reason is
    drawn as plain text (already sanitized/capped upstream)."""
    from PIL import Image, ImageChops, ImageDraw

    scale = 6
    w, h = DIALOG_W, DIALOG_H
    img = Image.new("RGBA", (w * scale, h * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = scale
    # Card + soft shadow edge.
    d.rounded_rectangle([2 * s, 2 * s, (w - 2) * s, (h - 2) * s],
                        radius=18 * s, fill=(255, 255, 255, 250),
                        outline=(191, 219, 254, 255),
                        width=max(2, int(1.2 * s)))
    d.ellipse([22 * s, 24 * s, 34 * s, 36 * s], fill=AMBER + (255,))
    d.text((44 * s, 30 * s), "Agent 请求继续操作", anchor="lm",
           font=_font(16 * s), fill=(15, 23, 42, 255))
    # Close X.
    cx, cy = (DIALOG_CLOSE[0] + 16) * s, (DIALOG_CLOSE[1] + 16) * s
    r = 7 * s
    d.line([cx - r, cy - r, cx + r, cy + r], fill=(100, 116, 139, 255),
           width=2 * s)
    d.line([cx - r, cy + r, cx + r, cy - r], fill=(100, 116, 139, 255),
           width=2 * s)
    body = reason or "你接管桌面期间 Agent 已暂停。允许它继续操作吗？"
    lines = _wrap_text(d, body, _font(13 * s), (w - 44) * s)
    for i, line in enumerate(lines):
        d.text((22 * s, (62 + i * 22) * s), line, anchor="lm",
               font=_font(13 * s), fill=(71, 85, 105, 255))
    for rect, label, fill, fg in (
            (DIALOG_DENY, "暂不允许", (241, 245, 249, 255),
             (51, 65, 85, 255)),
            (DIALOG_ALLOW, "允许继续", (37, 99, 235, 255),
             (255, 255, 255, 255))):
        x, y, bw, bh = rect
        d.rounded_rectangle([x * s, y * s, (x + bw) * s, (y + bh) * s],
                            radius=12 * s, fill=fill)
        d.text(((x + bw / 2) * s, (y + bh / 2) * s), label,
               anchor="mm", font=_font(14 * s), fill=fg)
    img = img.resize((w, h), Image.LANCZOS)
    r, g, b, a = img.split()
    img = Image.merge("RGBA", (
        ImageChops.multiply(r, a), ImageChops.multiply(g, a),
        ImageChops.multiply(b, a), a))
    return img.tobytes("raw", "BGRA")


def _halo_alpha(now: float, period: float) -> int:
    """Breathing alpha, quantized to steps of 8 so composed frames
    repeat and can be cached across cycles."""
    period = max(0.4, period)
    phase = (now % period) / period
    alpha = int(100 + 155 * (0.5 - 0.5 * math.cos(phase * 2 * math.pi)))
    return alpha // 8 * 8


def _wait_timeout_ms(*, halo: str, dot: str, now: float,
                     deadline: float | None, last_raise: float) -> int:
    """How long the overlay loop may sleep in MsgWait.  Breathing
    needs ~60fps; everything else wakes on messages (state change,
    click, hook input) and only needs timers for the dot blink,
    display-hold expiry, and the 30s topmost/metrics check."""
    if halo == "blue":
        return 16
    waits = [30.0 - (now - last_raise)]
    if deadline is not None:
        waits.append(deadline - now)
    if dot == "white_red":
        waits.append(0.45 - (now % 0.45))
    return max(1, min(30_000, int(min(waits) * 1000)))


def _point_in_pill(x: int, y: int, rect) -> bool:
    """Rounded-rect hit test in window coordinates; the halo
    padding around the bubble must stay click-through.  The body
    sits BODY_Y inside the badge image; astride labels count as part
    of the bubble (clicking anywhere on it resumes)."""
    rx, ry, rw, rh = rect
    if not (rx <= x < rx + rw and ry <= y < ry + rh):
        return False
    by, bh = ry + BODY_Y, rh - 2 * BODY_Y
    if not (by <= y < by + bh):
        # Overhang rows: only the centred label strip is bubble.
        return rx + rw // 4 <= x < rx + 3 * rw // 4
    r = BODY_RADIUS
    cx = min(max(x, rx + r), rx + rw - r)
    cy = min(max(y, by + r), by + bh - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


class _BlendFunction(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte),
                ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_ubyte)]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _MsllHookStruct(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


class _KbdllHookStruct(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


# WINFUNCTYPE only exists on Windows; fall back so the module stays
# importable on Linux (unit tests).
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_HOOKPROC = _FUNCTYPE(ctypes.c_longlong, ctypes.c_int,
                      wintypes.WPARAM, wintypes.LPARAM)


def _setup_prototypes(user32, gdi32, kernel32) -> None:
    """64-bit-safe signatures.  Without argtypes, ctypes passes
    Python ints as C int and a full 64-bit HINSTANCE/HWND overflows
    ("argument 11: int too long to convert" on CreateWindowExW)."""
    vp = ctypes.c_void_p
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = vp
    user32.RegisterClassW.argtypes = [vp]
    user32.RegisterClassW.restype = wintypes.UINT
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, vp, vp, vp, vp]
    user32.CreateWindowExW.restype = vp
    user32.DefWindowProcW.argtypes = [vp, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_longlong
    user32.ShowWindow.argtypes = [vp, ctypes.c_int]
    user32.DestroyWindow.argtypes = [vp]
    user32.SetWindowDisplayAffinity.argtypes = [vp, wintypes.DWORD]
    user32.GetDC.argtypes = [vp]
    user32.GetDC.restype = vp
    user32.ReleaseDC.argtypes = [vp, vp]
    user32.UpdateLayeredWindow.argtypes = [
        vp, vp, ctypes.POINTER(wintypes.POINT),
        ctypes.POINTER(wintypes.SIZE), vp,
        ctypes.POINTER(wintypes.POINT), wintypes.DWORD,
        ctypes.POINTER(_BlendFunction), wintypes.DWORD]
    user32.SetWindowPos.argtypes = [vp, vp, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int,
                                    wintypes.UINT]
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), vp,
                                    wintypes.UINT, wintypes.UINT,
                                    wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_longlong
    user32.PostMessageW.argtypes = [vp, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
    user32.MsgWaitForMultipleObjectsEx.argtypes = [
        wintypes.DWORD, vp, wintypes.DWORD, wintypes.DWORD,
        wintypes.DWORD]
    user32.MsgWaitForMultipleObjectsEx.restype = wintypes.DWORD
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, vp,
                                         wintypes.DWORD]
    user32.SetWindowsHookExW.restype = vp
    user32.CallNextHookEx.argtypes = [vp, ctypes.c_int,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_longlong
    user32.UnhookWindowsHookEx.argtypes = [vp]
    for name in ("SetWindowLongPtrW", "GetWindowLongPtrW",
                 "SetWindowLongW", "GetWindowLongW"):
        fn = getattr(user32, name, None)
        if fn is not None:
            fn.argtypes = [vp, ctypes.c_int, ctypes.c_longlong] \
                if name.startswith("Set") else [vp, ctypes.c_int]
            fn.restype = ctypes.c_longlong
    gdi32.CreateCompatibleDC.argtypes = [vp]
    gdi32.CreateCompatibleDC.restype = vp
    gdi32.CreateDIBSection.argtypes = [
        vp, vp, wintypes.UINT, ctypes.POINTER(vp), vp, wintypes.DWORD]
    gdi32.CreateDIBSection.restype = vp
    gdi32.SelectObject.argtypes = [vp, vp]
    gdi32.SelectObject.restype = vp
    gdi32.DeleteObject.argtypes = [vp]
    gdi32.DeleteDC.argtypes = [vp]


class _LayeredWindow:
    """One layered, topmost, capture-excluded window with a cached
    DIB: same-size frames reuse the bitmap (memmove + present), so
    halo breathing never reallocates GDI objects per frame."""

    def __init__(self, user32, gdi32, kernel32, class_name: str,
                 x: int, y: int, w: int, h: int, on_click=None,
                 capture_excluded: bool = True, clickable: bool = False):
        # capture_excluded=False for the resume-request dialog: it
        # MUST be visible in screen capture (UU remote etc.), unlike
        # the bubble.  clickable=True starts without WS_EX_TRANSPARENT.
        self.user32, self.gdi32 = user32, gdi32
        self.x, self.y, self.w, self.h = x, y, w, h
        self.visible = False
        self.clickable = False
        self.hit_rect = None  # (x, y, w, h) pill area, window coords
        self._mem_dc = None
        self._bmp = None
        self._old = None
        self._bits = None
        self._on_click = on_click

        wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_longlong, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == _WM_LBUTTONUP and self._on_click is not None:
                cx = ctypes.c_short(lparam & 0xFFFF).value
                cy = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                try:
                    self._on_click(cx, cy)
                except TypeError:
                    try:
                        self._on_click()
                    except Exception:
                        pass
                except Exception:
                    pass
                return 0
            if msg == _WM_NCHITTEST and self.hit_rect is not None:
                # lparam is screen coords in signed 16-bit halves.
                sx = ctypes.c_short(lparam & 0xFFFF).value
                sy = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                if not _point_in_pill(sx - self.x, sy - self.y,
                                      self.hit_rect):
                    return _HTTRANSPARENT
            if msg == _WM_WAKE:
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc = wndproc_type(wndproc)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT),
                        ("lpfnWndProc", ctypes.c_void_p),
                        ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE),
                        ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE),
                        ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR),
                        ("lpszClassName", wintypes.LPCWSTR)]

        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASS(0, ctypes.cast(self._proc, ctypes.c_void_p), 0, 0,
                      hinst, None, None, None, None, class_name)
        user32.RegisterClassW(ctypes.byref(wc))  # may already exist
        ex_style = (_WS_EX_LAYERED | _WS_EX_TOOLWINDOW
                    | _WS_EX_TOPMOST | _WS_EX_NOACTIVATE)
        if not clickable:
            ex_style |= _WS_EX_TRANSPARENT
        self.clickable = clickable
        self.hwnd = user32.CreateWindowExW(
            ex_style, class_name, class_name, _WS_POPUP,
            x, y, w, h, None, None, hinst, None)
        if self.hwnd and capture_excluded:
            # WDA_EXCLUDEFROMCAPTURE: Agent screenshots stay clean.
            user32.SetWindowDisplayAffinity(self.hwnd, 0x11)

    def set_frame(self, data: bytes, w: int, h: int,
                  x: int, y: int) -> None:
        """Present one premultiplied-BGRA frame, reusing the DIB
        when the size is unchanged."""
        self.x, self.y = x, y
        if (w, h) != (self.w, self.h) or not self._mem_dc:
            self.w, self.h = w, h
            self._release_dib()
            screen_dc = self.user32.GetDC(None)
            self._mem_dc = self.gdi32.CreateCompatibleDC(screen_dc)
            bmi = _BitmapInfoHeader(
                ctypes.sizeof(_BitmapInfoHeader), w, -h, 1, 32, 0,
                len(data), 0, 0, 0, 0)
            bits = ctypes.c_void_p()
            self._bmp = self.gdi32.CreateDIBSection(
                self._mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits),
                None, 0)
            self._bits = bits
            self._old = self.gdi32.SelectObject(self._mem_dc, self._bmp)
            self.user32.ReleaseDC(None, screen_dc)
        ctypes.memmove(self._bits, data, len(data))
        self._present()

    def _present(self) -> None:
        if not self.hwnd or not self._mem_dc:
            return
        screen_dc = self.user32.GetDC(None)
        blend = _BlendFunction(0, 0, 255, 1)  # AC_SRC_OVER/ALPHA
        pt_dst = wintypes.POINT(self.x, self.y)
        size = wintypes.SIZE(self.w, self.h)
        pt_src = wintypes.POINT(0, 0)
        self.user32.UpdateLayeredWindow(
            self.hwnd, screen_dc, ctypes.byref(pt_dst),
            ctypes.byref(size), self._mem_dc, ctypes.byref(pt_src),
            0, ctypes.byref(blend), 2)  # ULW_ALPHA
        self.user32.ReleaseDC(None, screen_dc)

    def _release_dib(self) -> None:
        if self._mem_dc:
            if self._old:
                self.gdi32.SelectObject(self._mem_dc, self._old)
            if self._bmp:
                self.gdi32.DeleteObject(self._bmp)
            self.gdi32.DeleteDC(self._mem_dc)
        self._mem_dc = self._bmp = self._old = self._bits = None

    def show(self) -> None:
        if self.hwnd and not self.visible:
            self.user32.ShowWindow(self.hwnd, _SW_SHOWNA)
            self.visible = True

    def hide(self) -> None:
        if self.hwnd and self.visible:
            self.user32.ShowWindow(self.hwnd, _SW_HIDE)
            self.visible = False

    def set_clickable(self, clickable: bool) -> None:
        """Mouse-through normally; clickable only for the resume
        bubble so it never blocks the user's clicks otherwise.
        Even then WM_NCHITTEST keeps the halo padding click-through."""
        if not self.hwnd or clickable == self.clickable:
            return
        self.clickable = clickable
        user32 = self.user32
        get_long = getattr(user32, "GetWindowLongPtrW",
                           user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW",
                           user32.SetWindowLongW)
        style = get_long(self.hwnd, _GWL_EXSTYLE)
        if clickable:
            style &= ~_WS_EX_TRANSPARENT
        else:
            style |= _WS_EX_TRANSPARENT
        set_long(self.hwnd, _GWL_EXSTYLE, style)
        # SWP_NOMOVE|NOSIZE|NOZORDER|NOACTIVATE|FRAMECHANGED
        user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0,
                            0x0002 | 0x0001 | 0x0004 | 0x0010 | 0x0020)

    def raise_topmost(self) -> None:
        if self.hwnd and self.visible:
            # HWND_TOPMOST, SWP_NOMOVE|NOSIZE|NOACTIVATE
            self.user32.SetWindowPos(
                self.hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0,
                0x0002 | 0x0001 | 0x0010)

    def destroy(self) -> None:
        self._release_dib()
        if self.hwnd:
            self.user32.DestroyWindow(self.hwnd)
            self.hwnd = None


class Overlay:
    """Bubble + halo + physical-input hooks, driven by the activity
    manager.  ``settings_getter()`` returns (glow, badge) booleans so
    panel toggles apply without restarting the service; call
    ``wake()`` after changing them so the sleeping loop re-reads."""

    def __init__(self, manager=None, settings_getter=None,
                 log=None) -> None:
        if manager is None:
            from .activity import manager as default_manager

            manager = default_manager
        self.manager = manager
        self._settings_getter = settings_getter or (lambda: (True, True))
        self._log = log or (lambda *a: None)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._override: tuple[bool, bool] | None = None
        self._user32 = None
        self._hwnd = None

    # ---------------------------------------------------------- lifecycle
    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="fastmesh-overlay", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.wake()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def wake(self) -> None:
        """Interrupt the loop's MsgWait (state/settings/stop)."""
        if self._user32 is not None and self._hwnd:
            try:
                self._user32.PostMessageW(self._hwnd, _WM_WAKE, 0, 0)
            except Exception:
                pass

    # Legacy show/hide (pre-redesign API): override visibility.
    def show(self, glow: bool = True, badge: bool = True) -> None:
        self._override = (bool(glow), bool(badge))
        self.start()
        self.wake()

    def hide(self) -> None:
        self._override = (False, False)
        self.wake()

    def _settings(self) -> tuple[bool, bool]:
        if self._override is not None:
            return self._override
        try:
            glow, badge = self._settings_getter()
            return bool(glow), bool(badge)
        except Exception:
            return True, True

    # ---------------------------------------------------------- hooks
    def _install_hooks(self, user32, kernel32):
        hookproc_type = _HOOKPROC
        manager = self.manager
        mouse_events = {
            _WM_MOUSEMOVE: "move",
            _WM_LBUTTONDOWN: "click",
            _WM_RBUTTONDOWN: "click",
            _WM_MBUTTONDOWN: "click",
            _WM_XBUTTONDOWN: "click",
            _WM_MOUSEWHEEL: "scroll",
            _WM_MOUSEHWHEEL: "scroll",
        }

        # Mouse-move arrives at up to ~1000Hz on gaming mice; the
        # takeover check only needs cumulative distance, so forward
        # moves at most every 25ms (or after 6px) and keep the hook
        # callback itself near-free.  Clicks/scroll/keys always pass.
        move_state = {"at": 0.0, "x": 0.0, "y": 0.0}

        def mouse_proc(n_code, wparam, lparam):
            if n_code >= 0:
                event = mouse_events.get(int(wparam))
                if event is not None:
                    info = ctypes.cast(
                        lparam, ctypes.POINTER(_MsllHookStruct)).contents
                    if event == "move":
                        now = time.monotonic()
                        dx = info.pt.x - move_state["x"]
                        dy = info.pt.y - move_state["y"]
                        if now - move_state["at"] < 0.025 \
                                and dx * dx + dy * dy < 36:
                            return user32.CallNextHookEx(
                                None, n_code, wparam, lparam)
                        move_state.update(at=now, x=float(info.pt.x),
                                          y=float(info.pt.y))
                    injected = bool(info.flags & (
                        _LLMHF_INJECTED | _LLMHF_LOWER_IL_INJECTED))
                    manager.note_physical_input(
                        event, injected=injected,
                        x=float(info.pt.x), y=float(info.pt.y))
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        def keyboard_proc(n_code, wparam, lparam):
            if n_code >= 0 and int(wparam) in (_WM_KEYDOWN,
                                               _WM_SYSKEYDOWN):
                info = ctypes.cast(
                    lparam, ctypes.POINTER(_KbdllHookStruct)).contents
                injected = bool(info.flags & (
                    _LLKHF_INJECTED | _LLKHF_LOWER_IL_INJECTED))
                if (not injected and int(info.vkCode) == 0x1B
                        and manager.resume_request_snapshot()["state"]
                        == "pending"):
                    manager.resolve_resume_request("dismiss")
                manager.note_physical_input("key", injected=injected)
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        # Keep callback references alive for the thread's lifetime.
        self._mouse_proc = hookproc_type(mouse_proc)
        self._keyboard_proc = hookproc_type(keyboard_proc)
        hinst = kernel32.GetModuleHandleW(None)
        hooks = []
        for kind, proc in ((_WH_MOUSE_LL, self._mouse_proc),
                           (_WH_KEYBOARD_LL, self._keyboard_proc)):
            hook = user32.SetWindowsHookExW(kind, proc, hinst, 0)
            if hook:
                hooks.append(hook)
            else:
                self._log("overlay: failed to install hook %d", kind)
        return hooks

    # ---------------------------------------------------------- main loop
    def _run(self) -> None:
        try:
            self._run_inner()
        except Exception:
            import traceback

            self._log("overlay thread failed:\n%s",
                      traceback.format_exc())

    def _run_inner(self) -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32
        _setup_prototypes(user32, gdi32, kernel32)
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)

        badge = _LayeredWindow(
            user32, gdi32, kernel32, "FastMeshOverlayBadge",
            (sw - 168 - 2 * PAD_X) // 2, 0,
            168 + 2 * PAD_X, PILL_H + 2 * PAD_Y,
            on_click=self.manager.request_resume)
        if not badge.hwnd:
            self._log("overlay: window creation failed")
            return

        def _dialog_click(cx, cy):
            action = dialog_action_at(cx, cy)
            if action:
                self.manager.resolve_resume_request(action)

        # NOT capture-excluded and clickable from birth: visible and
        # usable in UU remote / screenshots, unlike the bubble.
        dialog = _LayeredWindow(
            user32, gdi32, kernel32, "FastMeshResumeDialog",
            (sw - DIALOG_W) // 2, 84, DIALOG_W, DIALOG_H,
            on_click=_dialog_click, capture_excluded=False,
            clickable=True)
        dialog_key = None
        self._user32 = user32
        self._hwnd = badge.hwnd
        # Any activity-manager state change wakes the loop at once;
        # the message queued by PostMessage also guarantees no lost
        # wakeup if the change lands between render and wait.
        if hasattr(self.manager, "add_listener"):
            self.manager.add_listener(lambda _m: self.wake())
        hooks = self._install_hooks(user32, kernel32)
        self._log("overlay: bubble+halo+hooks running (%dx%d)", sw, sh)

        badge_key = None
        frame_key = None
        pill = None
        halo_img = None
        frame_cache: dict = {}
        # Bubble+halo renders are a few ms (4x supersample +
        # Gaussian blur) and the astride duration flips the key every
        # second; cache by key so repeated states are free.
        render_cache: dict = {}
        last_raise = time.monotonic()
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), None,
                                          0, 0, 1):  # PM_REMOVE
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                now = time.monotonic()
                glow_on, badge_on = self._settings()
                display = self.manager.display()
                changed = getattr(self.manager, "changed", None)
                if changed is not None:
                    changed.clear()

                halo_name = display.halo if glow_on else "none"
                if badge_on and not getattr(display, "hidden",
                                            False):
                    task_status = getattr(display, "task_status",
                                          "running")
                    app_status = getattr(display, "app_status",
                                         "normal")
                    duration = getattr(display, "duration_text", "")
                    operation = getattr(display, "operation", "")
                    key = (display.text, task_status, app_status,
                           duration, operation,
                           display.idle, halo_name, sw)
                    if key != badge_key:
                        badge_key = key
                        cached = render_cache.get(key)
                        if cached is None:
                            if len(render_cache) > 32:
                                render_cache = {}
                            pill = render_bubble(
                                display.text,
                                task_status=task_status,
                                app_status=app_status,
                                duration=duration,
                                operation=operation,
                                idle=display.idle)
                            halo_img = None
                            if halo_name in _HALO_COLORS:
                                color, soft = halo_colors_for(
                                    app_status)
                                halo_img = _render_halo(
                                    pill.size[0], pill.size[1],
                                    color, soft)
                            render_cache[key] = (pill, halo_img)
                        else:
                            pill, halo_img = cached
                        badge.hit_rect = (PAD_X, PAD_Y,
                                          pill.size[0], pill.size[1])
                        badge.raise_topmost()
                        last_raise = now
                    if halo_name == "blue":
                        alpha = _halo_alpha(
                            now, self.manager.breath_seconds)
                    elif halo_name in ("amber", "red"):
                        alpha = 232  # steady: composed once, then cached
                    else:
                        alpha = 0
                    fkey = (badge_key, alpha)
                    if fkey != frame_key:
                        frame_key = fkey
                        data = frame_cache.get(fkey)
                        if data is None:
                            if len(frame_cache) > 160:
                                frame_cache = {}
                            data = _compose_badge(pill, halo_img, alpha)
                            frame_cache[fkey] = data
                        canvas_w = pill.size[0] + 2 * PAD_X
                        canvas_h = pill.size[1] + 2 * PAD_Y
                        badge.set_frame(data, canvas_w, canvas_h,
                                        (sw - canvas_w) // 2, 0)
                    badge.set_clickable(display.clickable)
                    badge.show()
                else:
                    badge.set_clickable(False)
                    badge.hide()
                    badge_key = None
                    frame_key = None

                # --- resume-request dialog
                snap = self.manager.resume_request_snapshot(now)
                if snap["state"] == "pending":
                    if dialog_key != snap["reason"]:
                        dialog_key = snap["reason"]
                        dialog.set_frame(
                            _render_dialog(snap["reason"]),
                            DIALOG_W, DIALOG_H,
                            (sw - DIALOG_W) // 2, 84)
                        dialog.raise_topmost()
                    dialog.show()
                else:
                    dialog.hide()
                    dialog_key = None

                if now - last_raise >= 29.5:
                    last_raise = now
                    badge.raise_topmost()
                    new_sw = user32.GetSystemMetrics(0)
                    new_sh = user32.GetSystemMetrics(1)
                    if (new_sw, new_sh) != (sw, sh):
                        sw, sh = new_sw, new_sh
                        badge_key = None
                        frame_key = None

                deadline = None
                if hasattr(self.manager, "next_display_deadline"):
                    deadline = self.manager.next_display_deadline(now)
                timeout = _wait_timeout_ms(
                    halo=halo_name if badge_on else "none",
                    dot=display.dot, now=now, deadline=deadline,
                    last_raise=last_raise)
                # Sleep until a message arrives (click, hook input,
                # wake post) or the computed timer expires.  Idle
                # bubble: one wakeup per 30s topmost check.
                user32.MsgWaitForMultipleObjectsEx(
                    0, None, timeout, _QS_ALLINPUT,
                    _MWMO_INPUTAVAILABLE)
        finally:
            for hook in hooks:
                user32.UnhookWindowsHookEx(hook)
            badge.destroy()
            dialog.destroy()
            self._hwnd = None
