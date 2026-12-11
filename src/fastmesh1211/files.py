"""File upload, download and listing routes."""
from __future__ import annotations

import os
import tempfile
import zipfile
import zlib
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from .core import logger, settings
from .security import require_token

router = APIRouter()

@router.post("/files/upload", dependencies=[Depends(require_token)])
async def upload_file(path: str = Query(...), gzip: int = Query(default=0), file: UploadFile = File(...)):
    dest = Path(path)
    if dest.is_dir() or path.endswith(("\\", "/")):
        dest = dest / file.filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    size=0; wire=0
    decomp = zlib.decompressobj(31) if gzip else None
    with open(dest, "wb") as out:
        while True:
            chunk = await file.read(1024*1024)
            if not chunk: break
            wire += len(chunk)
            data = decomp.decompress(chunk) if decomp else chunk
            out.write(data); size += len(data)
        if decomp:
            data = decomp.flush(); out.write(data); size += len(data)
    logger.info("upload path=%s size=%d wire=%d gzip=%d", str(dest), size, wire, gzip)
    return {"path": str(dest), "size": size, "wire_size": wire, "gzip": bool(gzip)}


@router.post("/files/upload-raw", dependencies=[Depends(require_token)])
async def upload_raw(request: Request, path: str = Query(...), gzip: int = Query(default=0)):
    """Raw body upload (no multipart). Body is file bytes, optionally gzip."""
    if request.headers.get("content-encoding","").lower() == "gzip":
        gzip = 1
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    size=0; wire=0
    decomp = zlib.decompressobj(31) if gzip else None
    with open(dest, "wb") as out:
        async for chunk in request.stream():
            if not chunk: continue
            wire += len(chunk)
            data = decomp.decompress(chunk) if decomp else chunk
            out.write(data); size += len(data)
        if decomp:
            data = decomp.flush(); out.write(data); size += len(data)
    logger.info("upload-raw path=%s size=%d wire=%d gzip=%d", str(dest), size, wire, gzip)
    return {"path": str(dest), "size": size, "wire_size": wire, "gzip": bool(gzip)}


@router.post("/files/upload-archive", dependencies=[Depends(require_token)])
async def upload_archive(request: Request, path: str = Query(...)):
    """Upload a zip (raw body) and extract it under path. Zip-slip safe."""
    dest_dir = Path(path).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp = None; wire=0
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".zip", dir=str(settings.data_dir)) as tf:
            tmp = tf.name
            async for chunk in request.stream():
                if chunk:
                    tf.write(chunk); wire += len(chunk)
        extracted=[]; total=0
        with zipfile.ZipFile(tmp) as zf:
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                if not name or name.endswith("/"):
                    continue
                target = (dest_dir / name).resolve()
                if dest_dir != target and dest_dir not in target.parents:
                    raise HTTPException(status_code=400, detail=f"zip entry escapes destination: {info.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(1024*1024)
                        if not chunk: break
                        out.write(chunk); total += len(chunk)
                extracted.append({"name": name, "size": info.file_size})
        logger.info("upload-archive dest=%s files=%d size=%d wire=%d", str(dest_dir), len(extracted), total, wire)
        return {"path": str(dest_dir), "files": extracted, "count": len(extracted), "size": total, "wire_size": wire}
    finally:
        if tmp:
            try: os.unlink(tmp)
            except OSError: pass


@router.get("/files/download-archive", dependencies=[Depends(require_token)])
def download_archive(path: str = Query(...)):
    """Download a directory as a deflated zip (built to a temp file)."""
    src = Path(path)
    if not src.is_dir():
        raise HTTPException(status_code=404, detail="directory not found")
    src_resolved = src.resolve()
    fd, tmp = tempfile.mkstemp(suffix=".zip", dir=str(settings.data_dir))
    os.close(fd)
    count=0; total=0
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for root, dirs, files in os.walk(src_resolved):
                dirs.sort()
                for fn in sorted(files):
                    full = Path(root) / fn
                    arc = full.relative_to(src_resolved).as_posix()
                    zf.write(full, arc); count += 1; total += full.stat().st_size
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise
    logger.info("download-archive path=%s files=%d size=%d zip=%d", str(src), count, total, os.path.getsize(tmp))
    return FileResponse(tmp, filename=(src_resolved.name or "archive") + ".zip",
                        media_type="application/zip",
                        headers={"X-File-Count": str(count), "X-Original-Size": str(total)},
                        background=BackgroundTask(lambda: os.path.exists(tmp) and os.unlink(tmp)))


@router.get("/files/download", dependencies=[Depends(require_token)])
def download_file(path: str = Query(...), gzip: int = Query(default=0)):
    p = Path(path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not gzip:
        return FileResponse(str(p), filename=p.name)
    original_size = p.stat().st_size
    def gen():
        comp = zlib.compressobj(6, zlib.DEFLATED, 31)
        with open(p, "rb") as f:
            while True:
                chunk = f.read(1024*1024)
                if not chunk: break
                out = comp.compress(chunk)
                if out: yield out
        tail = comp.flush()
        if tail: yield tail
    logger.info("download gzip path=%s size=%d", str(p), original_size)
    return StreamingResponse(gen(), media_type="application/octet-stream",
        headers={"Content-Encoding": "gzip", "X-Original-Size": str(original_size),
                 "Content-Disposition": f'attachment; filename="{p.name}"'})


@router.get("/files/list", dependencies=[Depends(require_token)])
def list_files(path: str = Query(...)):
    p = Path(path)
    if not p.is_dir():
        raise HTTPException(status_code=404, detail="directory not found")
    entries = []
    for e in sorted(p.iterdir(), key=lambda x: x.name):
        try:
            st = e.stat()
            entries.append({"name": e.name, "is_dir": e.is_dir(),
                            "size": st.st_size, "mtime": st.st_mtime})
        except OSError:
            entries.append({"name": e.name, "is_dir": e.is_dir(), "size": None, "mtime": None})
    return {"path": str(p), "entries": entries}

