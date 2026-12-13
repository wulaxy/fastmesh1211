"""Screenshot route and monitor enumeration."""
from __future__ import annotations

import io
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from .core import logger
from .security import require_token

router = APIRouter()

_monitors_cache: tuple[float, list] = (0.0, [])


def _monitors():
    """Monitor list via mss: index 0 = all combined, 1 = primary, 2+ = others.

    Cached for 10s: /gui/state and /gui/screen call this on every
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


@router.post("/screenshot", dependencies=[Depends(require_token)])
def screenshot(format: str = Query(default="jpeg"), quality: int = Query(default=80),
               max_width: int | None = Query(default=None),
               monitor: int = Query(default=1),
               x: int | None = Query(default=None), y: int | None = Query(default=None),
               width: int | None = Query(default=None), height: int | None = Query(default=None)):
    try:
        import mss
        from PIL import Image
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"screenshot libraries unavailable: {e}") from e
    crop = None
    if any(v is not None for v in (x, y, width, height)):
        if any(v is None for v in (x, y, width, height)):
            raise HTTPException(status_code=400, detail="crop requires x, y, width and height together")
        if x < 0 or y < 0 or width <= 0 or height <= 0:
            raise HTTPException(status_code=400, detail="crop x/y must be >= 0 and width/height > 0")
        crop = (x, y, width, height)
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
        if cx + cw > img.width or cy + ch > img.height:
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
    return Response(content=data, media_type=media)


# ---------------------------------------------------------------- phase 3
