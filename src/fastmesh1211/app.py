"""FastAPI application factory and audit/allowlist middleware."""
from __future__ import annotations

import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__
from .core import logger, settings
from .files import router as files_router
from .gui import router as gui_router
from .screenshot import router as screenshot_router
from .security import redact_query
from .system import router as system_router
from .tasks import router as tasks_router
from .uia import router as uia_router


def create_app() -> FastAPI:
    app = FastAPI(
        title="FastMesh1211",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def audit_and_allowlist(request: Request, call_next):
        client = request.client.host if request.client else ""
        t0 = time.time()
        if settings.allowed_ips and client not in settings.allowed_ips:
            logger.warning(
                "audit deny ip=%s method=%s path=%s", client, request.method, request.url.path
            )
            return JSONResponse(status_code=403, content={"detail": "forbidden"})
        response = await call_next(request)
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
    return app


app = create_app()
