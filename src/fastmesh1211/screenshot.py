"""Screenshot route and monitor enumeration."""
from __future__ import annotations

import io
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from .core import logger
from .security import identity_from_request, require_auth

router = APIRouter()

# Dual tier (0.10.39): the tunnel is bandwidth-bound, so the
# default ("standard") shot is 960px wide at JPEG q60. Upgrade
# on demand with detail=high (full resolution, q85) or explicit
# max_width/quality — explicit parameters always win over the
# tier. A crop is unchanged: no default resize/quality change
# is applied to an explicitly cropped region.
STANDARD_MAX_WIDTH = 960
STANDARD_QUALITY = 60
LOW_MAX_WIDTH = 640
LOW_QUALITY = 50
HIGH_QUALITY = 85
CROP_QUALITY = 80


def resolve_screenshot_params(detail: str | None = None,
                              quality: int | None = None,
                              max_width: int | None = None,
                              crop: bool = False
                              ) -> tuple[int, int | None]:
    """(quality, max_width) for a tier; explicit params win."""
    tier = (detail or "standard").strip().lower()
    if tier not in ("low", "standard", "high"):
        raise HTTPException(
            status_code=400,
            detail="detail must be low, standard or high")
    if crop:
        default_quality, default_width = CROP_QUALITY, None
    elif tier == "low":
        default_quality, default_width = LOW_QUALITY, LOW_MAX_WIDTH
    elif tier == "high":
        default_quality, default_width = HIGH_QUALITY, None
    else:
        default_quality = STANDARD_QUALITY
        default_width = STANDARD_MAX_WIDTH
    return (default_quality if quality is None else quality,
            default_width if max_width is None else max_width)


_monitors_cache: tuple[float, list] = (0.0, [])


def _monitors():
    """Monitor list via mss: index 0 = all combined, 1 = primary, 2+ = others.

    Cached for 10s: /snapshot and /gui/screen call this on every
    request and monitor topology rarely changes.
    """
    global _monitors_cache
    now = time.monotonic()
    if _monitors_cache[1] and now - _monitors_cache[0] < 10:
        return _monitors_cache[1]
    try:
        import mss
        with mss.MSS() as sct:
            result = [{"index": i, "left": int(m["left"]),
                       "top": int(m["top"]),
                       "width": int(m["width"]),
                       "height": int(m["height"]),
                       "primary": i == 1}
                      for i, m in enumerate(sct.monitors)]
    except Exception:
        return []
    _monitors_cache = (now, result)
    return result


@router.post("/screenshot", dependencies=[Depends(require_auth)])
def screenshot(format: str = Query(default="jpeg"),
               detail: str | None = Query(default=None),
               quality: int | None = Query(default=None),
               max_width: int | None = Query(default=None),
               monitor: int = Query(default=1),
               x: int | None = Query(default=None), y: int | None = Query(default=None),
               width: int | None = Query(default=None), height: int | None = Query(default=None),
               roi: str | None = Query(default=None),
               roi_pad: int = Query(default=24, ge=0, le=400),
               brief: bool = Query(default=False),
               request: Request = None):
    """Standard tier by default (max_width=960, quality=60);
    detail=high upgrades to full resolution q85. Explicit
    quality/max_width always win. Crop geometry is unchanged
    (no default resize on a cropped region). brief=true stores
    the image server-side (10 min) and returns a small JSON
    summary + result_id; fetch bytes via GET /results/{id}."""
    try:
        import mss
        from PIL import Image
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"screenshot libraries unavailable: {e}") from e
    crop = None
    if isinstance(roi, str) and roi:
        # roi="x,y,w,h" region-of-interest crop (0.10.44), padded
        # and clamped to the captured frame below.
        try:
            rx, ry, rw, rh = (int(v) for v in roi.split(","))
        except Exception:
            raise HTTPException(status_code=400,
                                detail="roi must be x,y,width,height")
        if rw <= 0 or rh <= 0:
            raise HTTPException(status_code=400,
                                detail="roi width/height must be > 0")
        x = max(0, rx - roi_pad); y = max(0, ry - roi_pad)
        width = rw + 2 * roi_pad; height = rh + 2 * roi_pad
    if any(v is not None for v in (x, y, width, height)):
        if any(v is None for v in (x, y, width, height)):
            raise HTTPException(status_code=400, detail="crop requires x, y, width and height together")
        if x < 0 or y < 0 or width <= 0 or height <= 0:
            raise HTTPException(status_code=400, detail="crop x/y must be >= 0 and width/height > 0")
        crop = (x, y, width, height)
    quality, max_width = resolve_screenshot_params(
        detail, quality, max_width, crop=crop is not None)
    try:
        with mss.MSS() as sct:
            if len(sct.monitors) < 2:
                raise RuntimeError("no monitor found")
            if not (0 <= monitor < len(sct.monitors)):
                raise HTTPException(status_code=400,
                                    detail=f"monitor {monitor} out of range 0..{len(sct.monitors) - 1}")
            shot = sct.grab(sct.monitors[monitor])
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("screenshot failed: %s", e)
        raise HTTPException(status_code=500, detail=f"screenshot failed: {e}") from e
    if crop is not None:
        cx, cy, cw, ch = crop
        if isinstance(roi, str) and roi:
            cw = min(cw, img.width - cx); ch = min(ch, img.height - cy)
            if cw <= 0 or ch <= 0:
                raise HTTPException(status_code=400,
                                    detail="roi outside captured frame")
        elif cx + cw > img.width or cy + ch > img.height:
            raise HTTPException(status_code=400,
                                detail=f"crop ({cx},{cy},{cw}x{ch}) outside captured {img.width}x{img.height}")
        img = img.crop((cx, cy, cx + cw, cy + ch))
    # Refuse to return a blank image as if it were a real screenshot.
    # Downsample first: extrema on a thumbnail is enough and much
    # cheaper than converting the full frame.
    thumb = img.convert("L")
    thumb.thumbnail((160, 160))
    lo, hi = thumb.getextrema()
    if hi - lo < 3:
        logger.error("screenshot is blank (extrema %s-%s), desktop probably locked/unavailable", lo, hi)
        raise HTTPException(status_code=500, detail="screenshot is blank; desktop may be locked or unavailable")
    fmt=(format or "jpeg").lower()
    if fmt not in ("png","jpeg","jpg"):
        raise HTTPException(status_code=400, detail="format must be png or jpeg")
    if max_width and max_width>0 and img.width>max_width:
        from PIL import Image as _Image
        img=img.resize((max_width, int(img.height*max_width/img.width)),
                       _Image.LANCZOS)
    buf = io.BytesIO()
    if fmt in ("jpeg","jpg"):
        q=max(10,min(95,int(quality)))
        # optimize=True costs ~6ms extra encode but saves ~4%
        # bytes; over the tunnel the byte saving wins, keep it.
        img.save(buf, format="JPEG", quality=q, optimize=True)
        media="image/jpeg"
    else:
        # Level 3 vs 6 measured on the target PC: 48ms vs 64ms
        # encode for +1.2% bytes; PNG is lossless either way, so
        # text readability is identical.
        img.save(buf, format="PNG", optimize=False, compress_level=3)
        media="image/png"
    data = buf.getvalue()
    logger.info("screenshot %dx%d format=%s size=%d monitor=%d crop=%s",
                img.width, img.height, fmt, len(data), monitor, crop)
    if brief:
        from .results import put_result
        ident = identity_from_request(request) if request is not None \
            else None
        stored = put_result("screenshot", data, content_type=media,
                            agent_id=ident.agent_id if ident else None)
        return {
            "ok": True, "brief": True,
            "result_id": stored["result_id"],
            "result_bytes": stored["bytes"],
            "result_type": media,
            "sha256": stored["sha256"],
            "format": fmt, "width": img.width, "height": img.height,
            "recovery": f"image bytes: GET /results/{stored['result_id']}",
        }
    return Response(content=data, media_type=media)


# ---------------------------------------------------------------- phase 3
