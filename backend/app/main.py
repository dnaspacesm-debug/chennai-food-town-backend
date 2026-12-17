
import os
from contextlib import asynccontextmanager
import logging
import time
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config.settings import BACKEND_DIR, settings
from .database.connection import (
    DatabaseConnectionError,
    close_mongo_connection,
    connect_to_mongo,
    get_database,
    ping_mongo,
)
from .models.common import parse_object_id
from .routes import api_v1_router
from .routes.auth_routes import router as auth_router
from .routes.eb_routes import router as eb_router
from .services.auth_service import USERS_COLLECTION, decode_access_token
from .services.exceptions import (
    ConflictError,
    ExcelParsingError,
    ResourceNotFoundError,
    ValidationError,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Initialize MongoDB connection on startup and close it cleanly on shutdown."""
    try:
        connect_to_mongo()
    except DatabaseConnectionError as exc:
        logger.error("Startup MongoDB check failed: %s", exc)
    try:
        yield
    finally:
        close_mongo_connection()


app = FastAPI(
    title="Property Management System API",
    description="Backend API for managing shops, agreements, rent and financial calculations.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

_allowed_origins = [
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:5500",
    "http://localhost:5500",
    "https://property-management-system-zeta.vercel.app",
]
_extra_origins = (settings.FRONTEND_ORIGIN or os.getenv("FRONTEND_ORIGIN", "")).strip()
for _origin in _extra_origins.split(","):
    _cleaned_origin = _origin.strip().rstrip("/")
    if _cleaned_origin and _cleaned_origin not in _allowed_origins:
        _allowed_origins.append(_cleaned_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Preview-Role"],
)
app.add_middleware(GZipMiddleware, minimum_size=500)


@app.middleware("http")
async def security_and_auth_middleware(request: Request, call_next: Any) -> Any:
    start_time = time.perf_counter()
    path = request.url.path
    method = request.method.upper()

    is_public_api = (
        method == "OPTIONS"
        or (path == "/api/auth/login" and method == "POST")
        or (path == "/api/health" and method == "GET")
    )

    if path.startswith("/api/") and not is_public_api:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            resp = JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "Authentication required"},
            )
        else:
            token = auth_header[7:].strip()
            payload = decode_access_token(token)
            if payload is None:
                resp = JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": "Authentication required"},
                )
            else:
                try:
                    db_provider = app.dependency_overrides.get(get_database, get_database)
                    db = db_provider()
                    oid = parse_object_id(str(payload.get("sub") or ""))
                    user_doc = db[USERS_COLLECTION].find_one({"_id": oid})
                    token_ver = int(payload.get("ver", 0))
                    doc_ver = int(user_doc.get("token_version", 0)) if user_doc else -1
                    if not user_doc or not user_doc.get("is_active", True) or token_ver != doc_ver:
                        resp = JSONResponse(
                            status_code=status.HTTP_401_UNAUTHORIZED,
                            content={"detail": "Authentication required"},
                        )
                    else:
                        resp = await call_next(request)
                except Exception:
                    resp = JSONResponse(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        content={"detail": "Authentication required"},
                    )
    else:
        resp = await call_next(request)

    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    resp.headers["X-Process-Time-Ms"] = f"{(time.perf_counter() - start_time) * 1000:.2f}"
    return resp


@app.exception_handler(ResourceNotFoundError)
def not_found_handler(_: Request, exc: ResourceNotFoundError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": str(exc)},
    )


@app.exception_handler(ConflictError)
def conflict_handler(_: Request, exc: ConflictError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_409_CONFLICT,
        content={"detail": str(exc)},
    )


@app.exception_handler(ValidationError)
@app.exception_handler(ExcelParsingError)
def bad_request_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"detail": str(exc)},
    )


@app.exception_handler(DatabaseConnectionError)
def database_error_handler(_: Request, exc: DatabaseConnectionError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": str(exc)},
    )


app.include_router(api_v1_router)
app.include_router(auth_router, prefix="/api")
app.include_router(eb_router, prefix="/api")

FRONTEND_DIR = BACKEND_DIR.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount(
        "/app",
        StaticFiles(directory=str(FRONTEND_DIR), html=True),
        name="frontend",
    )


@app.get("/")
def home() -> RedirectResponse:
    return RedirectResponse(url="/app/")


@app.get("/api/health")
def api_health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health")
def health_check() -> dict[str, str]:
    return {
        "status": "healthy",
        "application": "Property Management System",
    }


@app.get("/health/db", response_model=None)
def database_health_check() -> dict[str, Any] | JSONResponse:
    """Verify MongoDB connectivity via ping."""
    try:
        ping_mongo()
        return {
            "status": "healthy",
            "database": settings.DATABASE_NAME,
            "connected": True,
        }
    except DatabaseConnectionError as exc:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unhealthy",
                "database": settings.DATABASE_NAME,
                "connected": False,
                "detail": str(exc),
            },
        )
