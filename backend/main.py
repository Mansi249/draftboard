import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from routers.documents import router
from storage import STORAGE_ERRORS
from uploads import RequestSizeLimit

app = FastAPI()
app.add_middleware(RequestSizeLimit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
app.include_router(router)


async def unavailable(request: Request, exc: Exception):
    logging.getLogger(__name__).error("%s %s: %s", request.method, request.url.path, type(exc).__name__)
    return JSONResponse({"detail": "Document service unavailable"}, status_code=503)


for error in (SQLAlchemyError, *STORAGE_ERRORS):
    app.add_exception_handler(error, unavailable)


@app.get("/health")
def health():
    return {"status": "ok"}
