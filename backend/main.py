"""Assemble FastAPI routes and translate infrastructure failures at the HTTP boundary."""

import logging
import json
import time
from uuid import uuid4
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

import auth
import database
import storage
from config import settings
import live
from redis.exceptions import RedisError
from maintenance import MaintenanceBusy, guard
from routers import annotations, documents, sharing
from storage import STORAGE_ERRORS
from uploads import RequestSizeLimit

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Hold a shared maintenance lock for the lifetime of this API process."""
    with guard():
        yield


class RequestLog:
    """Log only route templates. Original URLs, bodies and headers can contain private data."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = time.monotonic()
        identifier = uuid4().hex
        status = 500

        async def respond(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", []).append((b"x-request-id", identifier.encode()))
            await send(message)

        try:
            await self.app(scope, receive, respond)
        finally:
            logging.getLogger("uvicorn.error").info(json.dumps({
                "event": "request", "request_id": identifier, "method": scope["method"],
                "route": getattr(scope.get("route"), "path", "unmatched"), "status": status,
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
            }))


app = FastAPI(
    title="DraftBoard",
    description="Real-Time Collaborative Document Review Platform",
    lifespan=lifespan,
    openapi_url=None if settings.app_env == "production" else "/openapi.json",
)
# Starlette wraps the last middleware around earlier ones. Even an early 413
# needs CORS headers so the browser can read the rejection.
app.add_middleware(RequestSizeLimit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=live.ORIGINS,
    allow_credentials=True,
    expose_headers=["X-Next-Cursor", "Retry-After"],
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
    allow_headers=["Content-Type", "X-Review-CSRF"],
)
app.add_middleware(RequestLog)
app.include_router(auth.router)
app.include_router(sharing.router)
app.include_router(documents.router)
app.include_router(annotations.router)
app.include_router(live.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # Echoing raw invalid inputs such as NaN makes the 422 response itself invalid JSON.
    errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)


async def unavailable(request: Request, exc: Exception):
    """Log the route template and error class without copying driver messages into responses."""
    route = getattr(request.scope.get("route"), "path", "unknown")
    logging.getLogger(__name__).error("%s %s: %s", request.method, route, type(exc).__name__)
    return JSONResponse({"detail": "Document service unavailable"}, status_code=503)


for error in (RedisError, SQLAlchemyError, MaintenanceBusy, *STORAGE_ERRORS):
    app.add_exception_handler(error, unavailable)


# This probe checks process liveness. It deliberately avoids the database and Redis.
@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    # Run blocking calls on FastAPI's sync thread pool. A worker outage only delays
    # previews, so it has its own probe and does not take the reader out of service.
    with database.engine.connect() as connection:
        connection.exec_driver_sql("SELECT email_verified FROM users LIMIT 0")
    auth.sessions.ping()
    storage.s3_client().head_bucket(Bucket=settings.s3_bucket)
    return {"status": "ready"}
