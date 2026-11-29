import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from starlette.middleware.base import BaseHTTPMiddleware

from fastapi.staticfiles import StaticFiles

from app.api.v1.approvals import router as approvals_router
from app.api.v1.events import router as events_router
from app.api.v1.health import router as health_router
from app.api.v1.runs import router as runs_router
from app.core.config import settings
from app.core.errors import ARAAError, araa_exception_handler
from app.core.logging import get_logger, setup_logging

logger = get_logger("araa.main")


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Assigns or propagates an X-Request-ID header to every request."""

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup and shutdown lifecycle management."""
    setup_logging(debug=settings.DEBUG)
    logger.info("araa_startup", env=settings.APP_ENV, provider=settings.LLM_PROVIDER)
    yield
    logger.info("araa_shutdown")


def create_app() -> FastAPI:
    """Factory function creating the configured FastAPI application instance."""
    app = FastAPI(
        title=settings.APP_NAME,
        version="0.1.0",
        description="Autonomous Research & Analysis Agent (ARAA) API",
        lifespan=lifespan,
    )

    # Middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(RequestIdMiddleware)

    # Exception Handlers
    app.add_exception_handler(ARAAError, araa_exception_handler)

    # Routers
    app.include_router(health_router)
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(approvals_router, prefix="/api/v1")
    app.include_router(events_router, prefix="/api/v1")
    app.include_router(runs_router, prefix="/api/v1")

    # Interactive Frontend & Static Assets
    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_frontend():
        static_file = static_dir / "index.html"
        if static_file.exists():
            return FileResponse(static_file)
        return HTMLResponse("<h1>ARAA API is running.</h1>")

    @app.get("/tokens.css", include_in_schema=False)
    async def serve_tokens():
        file = static_dir / "tokens.css"
        if file.exists():
            return FileResponse(file, media_type="text/css")
        return HTMLResponse("Not Found", status_code=404)

    @app.get("/base.css", include_in_schema=False)
    async def serve_base():
        file = static_dir / "base.css"
        if file.exists():
            return FileResponse(file, media_type="text/css")
        return HTMLResponse("Not Found", status_code=404)

    @app.get("/logo.png", include_in_schema=False)
    @app.get("/favicon.ico", include_in_schema=False)
    async def serve_logo():
        file = static_dir / "logo.png"
        if file.exists():
            return FileResponse(file, media_type="image/png")
        return HTMLResponse("Not Found", status_code=404)

    return app


app = create_app()
