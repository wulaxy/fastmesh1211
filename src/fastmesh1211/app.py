"""FastAPI application factory and audit/allowlist middleware."""
from __future__ import annotations

import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from . import __version__
from .activity import ActivityMiddleware
from .adapters import make_router as make_adapters_router
from .core import logger, settings
from .device import router as device_router
from .errors import error_body
from .events import make_router as make_events_router
from .files import router as files_router
from .gui import router as gui_router
from .intent import router as intent_router
from .mailbox import router as mailbox_router
from .protocol import ProtocolMiddleware
from .protocol import router as protocol_router
from .screenshot import router as screenshot_router
from .security import redact_query
from .snapshot import router as snapshot_router
from .system import router as system_router
from .tasks import router as tasks_router
from .uia import router as uia_router
from .vclipboard import router as vclipboard_router
from .waitcond import router as wait_router

# Responses that must not be gzip-buffered: the NDJSON stream (would
# delay heartbeat/output), screenshots (already compressed) and file
# downloads (Range semantics + already-binary payloads).
_NO_GZIP_PREFIXES = ("/exec/stream", "/screenshot", "/files/download")


class SelectiveGZipMiddleware(GZipMiddleware):
    """GZip for JSON-ish responses; tunnel bandwidth is the bottleneck,
    element/window lists compress ~9x. Streaming/binary paths pass
    through untouched."""

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path", "").startswith(
                _NO_GZIP_PREFIXES):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


class AuditAllowlistMiddleware:
    """IP allowlist + audit log, pure ASGI.

    This used to be @app.middleware("http") (Starlette
    BaseHTTPMiddleware), which spawns a task + memory streams per
    request and buffers response bodies — measurable overhead on
    every call and a known stall risk for streaming responses.
    Pure ASGI passes messages straight through.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        client = scope["client"][0] if scope.get("client") else ""
        path = scope.get("path", "")
        method = scope.get("method", "")
        # Event ingest comes from hook scripts on this same
        # machine, which may source from the bind address itself
        # (not in the allowlist); the route itself only accepts
        # local sources (loopback / bind address) + rate limit.
        # /device/* is how an unknown overlay device asks for
        # approval (rate-limited, overlay sources only, no access
        # beyond the request), and an owner-bound device is
        # allowlisted by the binding itself.
        device_path = path in ("/device/register", "/device/status")
        bound_device = False
        if not device_path and settings.allowed_ips \
                and client not in settings.allowed_ips:
            try:
                from .agents import agent_store
                bound_device = agent_store.authenticate_device(
                    client) is not None
            except Exception:
                bound_device = False
        if (settings.allowed_ips and client not in settings.allowed_ips
                and path != "/events/ingest"
                and not device_path and not bound_device):
            # /health is probed by the desktop shell every few seconds
            # from the same machine (not in the allowlist); logging
            # each denial would flood the audit log.
            if path != "/health":
                logger.warning("audit deny ip=%s method=%s path=%s",
                               client, method, path)
            response = JSONResponse(status_code=403,
                                    content=error_body(403, "forbidden"))
            await response(scope, receive, send)
            return
        t0 = time.time()
        query = scope.get("query_string", b"").decode("utf-8", "replace")

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                # Server-side processing time, so tunnel latency can
                # be decomposed client-side (total - processing =
                # network).  Cheap: one header, no body buffering.
                ms = (time.time() - t0) * 1000
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in
                           (b"server-timing",
                            b"x-fastmesh-processing-ms")]
                headers.append((b"server-timing",
                                f"app;dur={ms:.1f}".encode()))
                headers.append((b"x-fastmesh-processing-ms",
                                f"{ms:.1f}".encode()))
                # Piggyback mailbox unread (0.10.39) on
                # authenticated responses: cached count, so
                # any call doubles as an inbox check and no
                # separate poll round trip is needed.
                try:
                    from .mailbox import store as _mb
                    from .security import identity_from_headers
                    _hdrs = {k.decode("latin-1").lower():
                             v.decode("latin-1")
                             for k, v in scope.get("headers", [])}
                    _ident = identity_from_headers(
                        _hdrs, client_ip=client)
                    if _ident is not None:
                        headers.append((
                            b"x-fastmesh-mailbox-unread",
                            str(_mb.unread_count(
                                _ident.agent_id)).encode()))
                except Exception:
                    pass
                message = {**message, "headers": headers}
                if path != "/health":
                    logger.info(
                        "audit ip=%s method=%s path=%s%s status=%d ms=%d",
                        client, method, path, redact_query(query),
                        message["status"], int(ms))
            await send(message)

        await self.app(scope, receive, send_wrapper)


def create_app() -> FastAPI:
    app = FastAPI(
        title="FastMesh1211",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return JSONResponse(status_code=exc.status_code,
                            content=error_body(exc.status_code, exc.detail),
                            headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request,
                               exc: RequestValidationError):
        detail = [{"loc": list(e["loc"]), "msg": e["msg"],
                   "type": e["type"]} for e in exc.errors()]
        body = error_body(422, "request validation failed")
        body["detail"] = detail
        body["errors"] = detail
        return JSONResponse(status_code=422, content=body)

    app.add_middleware(AuditAllowlistMiddleware)

    # Outermost: sees allowlist 403s too, and tracks each request
    # until its response body has fully streamed (bubble state).
    app.add_middleware(ProtocolMiddleware)
    app.add_middleware(ActivityMiddleware)
    # GZip OUTERMOST (0.10.39): ProtocolMiddleware must see the
    # plain JSON body to inject operation_id/result — with gzip
    # inside, bodies over the threshold arrived compressed,
    # parsing failed, and the injection was silently lost.
    # Streaming/screenshot/download paths stay excluded.
    app.add_middleware(SelectiveGZipMiddleware, minimum_size=512,
                       compresslevel=6)

    @app.get("/health")
    def health(request: Request):
        """Local probe for the desktop shell: loopback, the bind
        address itself, or an owner-bound source. Unknown
        devices get nothing here either (the panel probe counts
        403 as "service up"). No version/service disclosure."""
        from .agents import agent_store
        from .security import is_loopback_ip
        ip = request.client.host if request.client else ""
        if (is_loopback_ip(ip) or ip == settings.host
                or agent_store.authenticate_device(ip) is not None):
            return {"status": "ok"}
        return JSONResponse(status_code=403,
                            content=error_body(403, "forbidden"))

    app.include_router(device_router)
    app.include_router(tasks_router)
    app.include_router(files_router)
    app.include_router(system_router)
    app.include_router(screenshot_router)
    app.include_router(snapshot_router)
    app.include_router(gui_router)
    app.include_router(uia_router)
    app.include_router(wait_router)
    app.include_router(protocol_router)
    app.include_router(intent_router)
    app.include_router(mailbox_router)
    app.include_router(vclipboard_router)
    app.include_router(make_events_router())
    app.include_router(make_adapters_router())
    return app


app = create_app()
