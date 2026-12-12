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
from .adapters import router as adapters_router
from .core import logger, settings
from .errors import error_body
from .events import router as events_router
from .files import router as files_router
from .gui import router as gui_router
from .screenshot import router as screenshot_router
from .security import redact_query
from .system import router as system_router
from .tasks import router as tasks_router
from .uia import router as uia_router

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


def create_app() -> FastAPI:
    app = FastAPI(
        title="FastMesh1211",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024,
                       compresslevel=6)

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

    @app.middleware("http")
    async def audit_and_allowlist(request: Request, call_next):
        client = request.client.host if request.client else ""
        t0 = time.time()
        # Event ingest comes from hook scripts on this same machine,
        # which may source from the bind address itself (not in the
        # allowlist). It carries its own ingest token + rate limit.
        if (settings.allowed_ips and client not in settings.allowed_ips
                and request.url.path != "/events/ingest"):
            # /health is probed by the desktop shell every few seconds
            # from the same machine (not in the allowlist); logging
            # each denial would flood the audit log.
            if request.url.path != "/health":
                logger.warning(
                    "audit deny ip=%s method=%s path=%s",
                    client, request.method, request.url.path)
            return JSONResponse(status_code=403,
                                content=error_body(403, "forbidden"))
        response = await call_next(request)
        if request.url.path == "/health":
            return response
        logger.info(
            "audit ip=%s method=%s path=%s%s status=%d ms=%d",
            client,
            request.method,
            request.url.path,
            redact_query(request.url.query),
            response.status_code,
            int((time.time() - t0) * 1000),
        )
        return response

    # Outermost: sees allowlist 403s too, and tracks each request
    # until its response body has fully streamed (bubble state).
    app.add_middleware(ActivityMiddleware)

    @app.get("/health")
    def health():
        """Minimal unauthenticated probe: no version/service disclosure."""
        return {"status": "ok"}

    app.include_router(tasks_router)
    app.include_router(files_router)
    app.include_router(system_router)
    app.include_router(screenshot_router)
    app.include_router(gui_router)
    app.include_router(uia_router)
    app.include_router(events_router)
    app.include_router(adapters_router)
    return app


app = create_app()
