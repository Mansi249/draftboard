import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from maintenance import MaintenanceBusy, guard
from routers import annotations, documents
from storage import STORAGE_ERRORS
from uploads import RequestSizeLimit

@asynccontextmanager
async def lifespan(app: FastAPI):
    with guard():
        yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(RequestSizeLimit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(documents.router)
app.include_router(annotations.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    if request.scope.get("endpoint") is not annotations.create_annotation:
        return await request_validation_exception_handler(request, exc)
    # Echoing raw invalid inputs such as NaN makes the 422 response itself invalid JSON.
    errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)


async def unavailable(request: Request, exc: Exception):
    logging.getLogger(__name__).error("%s %s: %s", request.method, request.url.path, type(exc).__name__)
    return JSONResponse({"detail": "Document service unavailable"}, status_code=503)


for error in (SQLAlchemyError, MaintenanceBusy, *STORAGE_ERRORS):
    app.add_exception_handler(error, unavailable)


@app.get("/health")
def health():
    return {"status": "ok"}
