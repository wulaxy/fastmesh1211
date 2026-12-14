"""File upload, download and listing routes.

Upload paths (0.10.28 removed the multipart /files/upload — raw
body does the same job with less parsing and no filename guessing):
upload-raw (small), upload-archive (zip batch), upload-session/*
(resumable chunks for medium files)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile
import zlib
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .activity import manager as activity
from .core import logger, settings
from .lifecycle import run_idempotent
from .security import require_token

router = APIRouter()


def _show_progress(request: Request, action: str, name: str,
                   done: int, total: int | None) -> None:
    """Bubble progress, only where the server really knows both
    numbers — never a fabricated percent."""
    op = getattr(request.state, "fastmesh_activity_op", None)
    if op is None or not total:
        return
    pct = max(0, min(100, round(done * 100 / total)))
    if len(name) > 28:
        name = name[:25] + "…"
    label = f"Agent 操作文件 · {action} {name} {pct}%".strip()
    activity.update_label(op, label)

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
            total = request.headers.get("content-length")
            _show_progress(request, "上传", dest.name, wire,
                           int(total) if total and total.isdigit() else None)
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
                    total = request.headers.get("content-length")
                    _show_progress(
                        request, "上传", dest_dir.name, wire,
                        int(total) if total and total.isdigit() else None)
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



def _parse_range(header: str, size: int) -> tuple[int, int]:
    """Parse a single ``Range: bytes=start-end`` header (inclusive end)."""
    import re as _re
    m = _re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not m or (not m.group(1) and not m.group(2)):
        raise HTTPException(status_code=416, detail="invalid Range header",
                            headers={"Content-Range": f"bytes */{size}"})
    if size == 0:
        raise HTTPException(status_code=416, detail="range not satisfiable",
                            headers={"Content-Range": "bytes */0"})
    if not m.group(1):  # suffix range: last N bytes
        count = int(m.group(2))
        if count <= 0:
            raise HTTPException(status_code=416,
                                detail="range not satisfiable",
                                headers={"Content-Range": f"bytes */{size}"})
        return max(0, size - count), size - 1
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else size - 1
    if start >= size or end < start:
        raise HTTPException(status_code=416, detail="range not satisfiable",
                            headers={"Content-Range": f"bytes */{size}"})
    return start, min(end, size - 1)


@router.get("/files/download", dependencies=[Depends(require_token)])
def download_file(request: Request, path: str = Query(...),
                  gzip: int = Query(default=0)):
    """Download a file. Without gzip, a single HTTP Range is honoured
    (206 + Content-Range) so interrupted downloads can resume."""
    p = Path(path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail="file not found")
    if not gzip:
        size = p.stat().st_size
        range_header = request.headers.get("range", "").strip()
        if range_header:
            start, end = _parse_range(range_header, size)
            def ranged():
                with open(p, "rb") as fh:
                    fh.seek(start)
                    remaining = end - start + 1
                    while remaining > 0:
                        chunk = fh.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk
            logger.info("download range path=%s %d-%d/%d",
                        str(p), start, end, size)
            return StreamingResponse(
                ranged(), status_code=206,
                media_type="application/octet-stream",
                headers={
                    "Content-Range": f"bytes {start}-{end}/{size}",
                    "Content-Length": str(end - start + 1),
                    "Accept-Ranges": "bytes",
                    "Content-Disposition":
                        f'attachment; filename="{p.name}"',
                })
        return FileResponse(str(p), filename=p.name,
                            headers={"Accept-Ranges": "bytes"})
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
    # scandir: DirEntry caches type/stat from the directory read,
    # so one stat per entry instead of is_dir()+stat() round-trips.
    with os.scandir(p) as it:
        dir_entries = sorted(it, key=lambda x: x.name)
    for e in dir_entries:
        try:
            st = e.stat()
            entries.append({"name": e.name,
                            "is_dir": e.is_dir(follow_symlinks=True),
                            "size": st.st_size, "mtime": st.st_mtime})
        except OSError:
            try:
                is_dir = e.is_dir(follow_symlinks=True)
            except OSError:
                is_dir = False
            entries.append({"name": e.name, "is_dir": is_dir,
                            "size": None, "mtime": None})
    return {"path": str(p), "entries": entries}



# ------------------------------------------------------- resumable upload
#
# Chunked upload sessions for slow/unreliable tunnels. A session is
# identified by (destination path, size, sha256): re-running init with
# the same triple returns the existing session and the chunks already
# received, so a client that died mid-upload simply skips them.
# Chunks live under <data_dir>/upload-sessions/<id>/ until complete
# merges them (verifying size + SHA256) or the session expires.

DEFAULT_CHUNK_SIZE = 256 * 1024
MIN_CHUNK_SIZE = 16 * 1024
MAX_CHUNK_SIZE = 4 * 1024 * 1024
SESSION_TTL_SECONDS = 7 * 24 * 3600
_SESSION_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class UploadInit(BaseModel):
    path: str
    size: int = Field(ge=0)
    sha256: str
    chunk_size: int = DEFAULT_CHUNK_SIZE


def _sessions_dir() -> Path:
    d = settings.data_dir / "upload-sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _session_dir(session_id: str) -> Path:
    if not _SESSION_ID_RE.match(session_id or ""):
        raise HTTPException(status_code=404, detail="upload session not found")
    return _sessions_dir() / session_id


def _load_meta(session_id: str) -> dict:
    meta_file = _session_dir(session_id) / "meta.json"
    if not meta_file.is_file():
        raise HTTPException(status_code=404, detail="upload session not found")
    return json.loads(meta_file.read_text(encoding="utf-8"))


def _save_meta(meta: dict) -> None:
    meta["updated_at"] = time.time()
    meta_file = _session_dir(meta["session_id"]) / "meta.json"
    tmp = meta_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    tmp.replace(meta_file)


def _received_chunks(meta: dict) -> list[int]:
    chunk_dir = _session_dir(meta["session_id"]) / "chunks"
    received = []
    for index in range(meta["total_chunks"]):
        part = chunk_dir / f"{index:08d}.part"
        if part.is_file() and part.stat().st_size == _chunk_len(meta, index):
            received.append(index)
    return received


def _chunk_len(meta: dict, index: int) -> int:
    start = index * meta["chunk_size"]
    return max(0, min(meta["chunk_size"], meta["size"] - start))


def _session_status(meta: dict) -> dict:
    received = _received_chunks(meta)
    return {
        "session_id": meta["session_id"],
        "path": meta["path"],
        "size": meta["size"],
        "sha256": meta["sha256"],
        "chunk_size": meta["chunk_size"],
        "total_chunks": meta["total_chunks"],
        "received_chunks": received,
        "received_bytes": sum(_chunk_len(meta, i) for i in received),
        "complete": len(received) == meta["total_chunks"],
    }


def _cleanup_expired_sessions() -> None:
    now = time.time()
    for entry in _sessions_dir().iterdir():
        meta_file = entry / "meta.json"
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            if now - float(meta.get("updated_at", 0)) > SESSION_TTL_SECONDS:
                shutil.rmtree(entry, ignore_errors=True)
                logger.info("upload session expired id=%s", entry.name)
        except Exception:
            continue


@router.post("/files/upload-session/init", dependencies=[Depends(require_token)])
def upload_session_init(req: UploadInit):
    sha = req.sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise HTTPException(status_code=400,
                            detail="sha256 must be 64 hex characters")
    chunk_size = max(MIN_CHUNK_SIZE, min(MAX_CHUNK_SIZE, int(req.chunk_size)))
    _cleanup_expired_sessions()
    # Resume: same destination + content returns the existing session.
    for entry in _sessions_dir().iterdir():
        try:
            meta = json.loads((entry / "meta.json").read_text(
                encoding="utf-8"))
        except Exception:
            continue
        if (meta.get("path") == req.path and meta.get("size") == req.size
                and meta.get("sha256") == sha):
            logger.info("upload session resumed id=%s received=%d/%d",
                        meta["session_id"],
                        len(_received_chunks(meta)), meta["total_chunks"])
            return _session_status(meta)
    session_id = uuid.uuid4().hex
    total_chunks = (req.size + chunk_size - 1) // chunk_size if req.size else 0
    meta = {
        "session_id": session_id, "path": req.path, "size": req.size,
        "sha256": sha, "chunk_size": chunk_size,
        "total_chunks": total_chunks,
        "created_at": time.time(), "updated_at": time.time(),
    }
    (_session_dir(session_id) / "chunks").mkdir(parents=True, exist_ok=True)
    _save_meta(meta)
    logger.info("upload session init id=%s size=%d chunks=%d chunk_size=%d",
                session_id, req.size, total_chunks, chunk_size)
    return _session_status(meta)


@router.get("/files/upload-session/{session_id}",
            dependencies=[Depends(require_token)])
def upload_session_status(session_id: str):
    return _session_status(_load_meta(session_id))


@router.post("/files/upload-session/{session_id}/chunks/{index}",
             dependencies=[Depends(require_token)])
async def upload_session_chunk(session_id: str, index: int, request: Request):
    meta = _load_meta(session_id)
    _show_progress(request, "上传", Path(meta["path"]).name,
                   _session_status(meta)["received_bytes"], meta["size"])
    if not 0 <= index < meta["total_chunks"]:
        raise HTTPException(status_code=400, detail="chunk index out of range")
    expected = _chunk_len(meta, index)
    body = await request.body()
    if len(body) != expected:
        raise HTTPException(
            status_code=400,
            detail=f"chunk {index} must be {expected} bytes, got {len(body)}")
    declared = request.headers.get("x-chunk-sha256", "").strip().lower()
    if declared and hashlib.sha256(body).hexdigest() != declared:
        raise HTTPException(status_code=400, detail="chunk sha256 mismatch")
    part = _session_dir(session_id) / "chunks" / f"{index:08d}.part"
    tmp = part.with_suffix(".part.tmp")
    tmp.write_bytes(body)
    tmp.replace(part)
    _save_meta(meta)  # refresh expiry
    status = _session_status(meta)
    _show_progress(request, "上传", Path(meta["path"]).name,
                   status["received_bytes"], meta["size"])
    logger.info("upload chunk id=%s index=%d received=%d/%d",
                session_id, index, len(status["received_chunks"]),
                meta["total_chunks"])
    return status


@router.post("/files/upload-session/{session_id}/complete",
             dependencies=[Depends(require_token)])
def upload_session_complete(session_id: str):
    meta = _load_meta(session_id)
    received = _received_chunks(meta)
    if len(received) != meta["total_chunks"]:
        missing = [i for i in range(meta["total_chunks"])
                   if i not in set(received)]
        raise HTTPException(status_code=409, detail={
            "message": "upload incomplete", "missing_chunks": missing})
    dest = Path(meta["path"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent),
                                     prefix=".fastmesh-upload-")
    digest = hashlib.sha256()
    total = 0
    try:
        with os.fdopen(fd, "wb") as out:
            chunk_dir = _session_dir(session_id) / "chunks"
            for index in range(meta["total_chunks"]):
                data = (chunk_dir / f"{index:08d}.part").read_bytes()
                digest.update(data)
                out.write(data)
                total += len(data)
        if total != meta["size"] or digest.hexdigest() != meta["sha256"]:
            raise HTTPException(
                status_code=422,
                detail="merged file failed size/sha256 verification; "
                       "session kept for re-upload of bad chunks")
        os.replace(tmp_name, dest)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    shutil.rmtree(_session_dir(session_id), ignore_errors=True)
    logger.info("upload session complete id=%s path=%s size=%d",
                session_id, str(dest), total)
    return {"path": str(dest), "size": total, "sha256": meta["sha256"],
            "session_id": session_id}


@router.delete("/files/upload-session/{session_id}",
               dependencies=[Depends(require_token)])
def upload_session_delete(session_id: str):
    _load_meta(session_id)  # 404 if unknown
    shutil.rmtree(_session_dir(session_id), ignore_errors=True)
    logger.info("upload session deleted id=%s", session_id)
    return {"session_id": session_id, "deleted": True}


@router.get("/files/stat", dependencies=[Depends(require_token)])
def file_stat(path: str = Query(...), sha256: int = Query(default=0)):
    p = Path(path)
    if not p.exists():
        raise HTTPException(status_code=404, detail="path not found")
    st = p.stat()
    out = {"path": str(p), "is_dir": p.is_dir(),
           "size": st.st_size if p.is_file() else None,
           "mtime": st.st_mtime}
    if sha256 and p.is_file():
        digest = hashlib.sha256()
        with open(p, "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
        out["sha256"] = digest.hexdigest()
    return out


TEXT_MAX_BYTES = 1024 * 1024


class TextWrite(BaseModel):
    path: str
    text: str
    expected_hash: str | None = None
    create_dirs: bool = True
    request_id: str | None = None


@router.get("/files/text-read", dependencies=[Depends(require_token)])
def text_read(path: str = Query(...),
              max_bytes: int = Query(default=TEXT_MAX_BYTES)):
    """Read a UTF-8 text file (capped); returns text + sha256."""
    p = Path(path)
    if not p.is_file():
        raise HTTPException(404, "file not found")
    cap = max(1, min(TEXT_MAX_BYTES, int(max_bytes)))
    data = p.read_bytes()
    truncated = len(data) > cap
    return {"path": str(p), "text": data[:cap].decode("utf-8", "replace"),
            "size": len(data), "truncated": truncated,
            "sha256": hashlib.sha256(data).hexdigest()}


@router.post("/files/text-write", dependencies=[Depends(require_token)])
def text_write(req: TextWrite):
    return run_idempotent(
        "text-write", req.request_id,
        {"path": req.path,
         "text_sha256": hashlib.sha256(
             req.text.encode("utf-8")).hexdigest(),
         "expected_hash": req.expected_hash},
        lambda: _text_write(req))


def _text_write(req: TextWrite):
    """Atomic UTF-8 write; expected_hash guards against overwrite
    races (409 when the file changed since it was read)."""
    data = req.text.encode("utf-8")
    if len(data) > TEXT_MAX_BYTES:
        raise HTTPException(413, "text exceeds 1MB cap")
    p = Path(req.path)
    if req.expected_hash is not None:
        current = hashlib.sha256(p.read_bytes()).hexdigest() \
            if p.is_file() else None
        if current != req.expected_hash.lower():
            raise HTTPException(409, detail={
                "ok": False, "code": "HASH_MISMATCH",
                "message": "file changed since read; re-read first",
                "current_sha256": current})
    if req.create_dirs:
        p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".fastmesh-tmp")
    tmp.write_bytes(data)
    tmp.replace(p)
    digest = hashlib.sha256(data).hexdigest()
    return {"path": str(p), "size": len(data), "sha256": digest,
            "evidence": {"effect_status": "confirmed",
                         "condition": {"kind": "file_hash",
                                       "path": str(p),
                                       "sha256": digest},
                         "observed": {"path": str(p),
                                      "sha256": digest},
                         "source": "file",
                         "freshness": "just_observed"}}
