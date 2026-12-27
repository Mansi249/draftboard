"""Opaque sessions scoped to this PostgreSQL database, stored in Redis DB 2."""
import hashlib
from ipaddress import ip_address
import secrets
from threading import BoundedSemaphore
from typing import Annotated
from uuid import UUID

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from redis import Redis
from redis.retry import Retry
from redis.backoff import NoBackoff
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, undefer

import database
from config import settings
from models import User

ORIGINS = [settings.app_origin] if settings.app_origin else ["http://localhost:5173", "http://127.0.0.1:5173"]
COOKIE = "review_sid"
BROWSER = "review_browser"
BROWSER_TTL = 30 * 86400
router = APIRouter(prefix="/auth", tags=["Accounts"])
hasher = PasswordHasher(type=Type.ID)
# Bound simultaneous memory-hard operations in each API process.
hash_slots = BoundedSemaphore(2)
sessions = Redis(host=settings.redis_host, port=settings.session_redis_port or settings.redis_port,
                 password=settings.redis_password.get_secret_value(), db=2, decode_responses=True,
                 socket_timeout=2, socket_connect_timeout=2, retry=Retry(NoBackoff(), 0))


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    email: str = Field(max_length=254)
    password: str = Field(min_length=12, max_length=256)

    @field_validator("email")
    @classmethod
    def normalize(cls, value):
        import re
        if not re.fullmatch(r"[^@\s\x00]+@[^@\s\x00]+\.[^@\s\x00]+", value.strip()):
            raise ValueError("Enter a valid email")
        return value.strip().lower()


class Registration(Credentials):
    name: str = Field(min_length=1, max_length=60)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError("Enter a display name")
        return value.strip()


class Identity(BaseModel):
    id: UUID
    name: str


class Account(Identity):
    email: str
    csrf: str
    email_verified: bool


def key(kind: str, value: str):
    """Namespace Redis keys by database and purpose without embedding raw session tokens."""
    digest = hashlib.sha256(value.encode()).hexdigest()
    return f"review:{database.engine.url.database}:{kind}:{digest}"


def session_id(token: str | None) -> UUID | None:
    """Read the server-side identity without renewing its absolute expiry."""
    value = sessions.get(key("session", token)) if token else None
    try:
        return UUID(value) if value else None
    except ValueError:
        return None


def csrf(token: str):
    """Derive a browser-readable proof that changes when the HttpOnly session rotates."""
    return hashlib.sha256(("csrf:" + token).encode()).hexdigest()


def check_write(request: Request, expected: str):
    """Require an allowed browser origin as well as the expected custom header."""
    supplied = request.headers.get("x-review-csrf", "")
    if (request.headers.get("origin") not in ORIGINS or not supplied.isascii()
            or not secrets.compare_digest(supplied, expected)):
        raise HTTPException(403, "Invalid request origin or CSRF token")


def current(request: Request) -> UUID:
    """Resolve the caller once per request. Document permissions are checked separately."""
    token = request.cookies.get(COOKIE)
    uid = session_id(token)
    if not uid:
        raise HTTPException(401, "Sign in to continue")
    if request.method not in ("GET", "HEAD"):
        check_write(request, csrf(token))
    return uid


Current = Annotated[UUID, Depends(current)]
DB = Annotated[Session, Depends(database.get_db)]


def profile(user: User, token: str):
    return Account(id=user.id, email=user.email, name=user.name, csrf=csrf(token),
                   email_verified=user.email_verified)


def start(user: User, request: Request, response: Response):
    """Replace the presented session in Redis before sending a fresh cookie to the browser."""
    token = secrets.token_urlsafe(32)
    # A random, email-bound marker gives returning browsers an independent
    # attempt budget. It confers no session, identity or password exemption.
    browser = secrets.token_urlsafe(32)
    previous = request.cookies.get(COOKIE)
    with sessions.pipeline() as pipe:
        if previous:
            pipe.delete(key("session", previous))
        pipe.set(key("browser", browser), key("email", user.email), ex=BROWSER_TTL)
        pipe.set(key("session", token), str(user.id), ex=settings.session_seconds)
        pipe.execute()
    # The browser attaches the cookie automatically. React receives only the CSRF
    # proof in the profile. Secure is configurable for local HTTP development.
    response.set_cookie(BROWSER, browser, httponly=True, secure=settings.cookie_secure,
                        samesite="strict", max_age=BROWSER_TTL, path="/")
    response.set_cookie(COOKIE, token, httponly=True, secure=settings.cookie_secure,
                        samesite="strict", max_age=settings.session_seconds)
    response.headers["Cache-Control"] = "no-store"
    return profile(user, token)


# One Redis round trip per decision. Stop at the first exhausted layer so
# repeatedly hitting a local limit cannot drain the distributed account budget.
_WINDOW = """
for i, name in ipairs(KEYS) do
    local count = redis.call('INCR', name)
    if count == 1 then redis.call('EXPIRE', name, 60) end
    if count > tonumber(ARGV[i]) then return redis.call('TTL', name) + 1 end
end
return 0
"""


def enforce(*limits: tuple[str, int]):
    counters, maxima = zip(*limits)
    retry = sessions.eval(_WINDOW, len(counters), *counters, *maxima)
    if retry:
        raise HTTPException(429, "Too many requests. Try again shortly.",
                            headers={"Retry-After": str(min(60, retry))})


def usage(uid: UUID, action: str, maximum: int):
    enforce((key(action, str(uid)), maximum))


def client_address(request: Request):
    peer = request.client.host
    if settings.trusted_proxy_ip and peer == settings.trusted_proxy_ip:
        try:
            return str(ip_address(request.headers.get("x-real-ip", "")))
        except ValueError:
            pass
    return peer


def limit(request: Request, email: str, *, registration=False):
    """Bound hashing work across processes while reserving capacity for returning browsers."""
    check_write(request, "sign-in")
    address = client_address(request)
    if registration:
        enforce((key("signup", address), 60), (key("signup-pair", address + ":" + email), 5))
        return
    marker = request.cookies.get(BROWSER)
    known = marker and sessions.get(key("browser", marker)) == key("email", email)
    lane = "returning" if known else "login"
    enforce((key(lane + "-ip", address), 60),
            (key(lane + "-pair", address + ":" + email), 8 if known else 5),
            (key(lane, email), 8))


@router.post("/register", status_code=202)
def register(body: Registration, request: Request, db: DB):
    limit(request, body.email, registration=True)
    # Hash both paths. A conflict must neither replace credentials nor mint
    # a cookie that would disclose whether the insertion succeeded.
    with hash_slots:
        password_hash = hasher.hash(body.password)
    db.execute(insert(User).values(email=body.email, name=body.name, password_hash=password_hash)
               .on_conflict_do_nothing(index_elements=[User.email]))
    db.commit()
    return {"message": "Registration request received. Log in with your account credentials."}


@router.post("/login")
def login(body: Credentials, request: Request, response: Response, db: DB) -> Account:
    limit(request, body.email)
    user = db.scalar(select(User).options(undefer(User.password_hash)).where(User.email == body.email))
    # Neither Argon2 nor session creation needs a checked-out SQL connection.
    if user:
        db.expunge(user)
    db.close()
    try:
        with hash_slots:
            if user:
                hasher.verify(user.password_hash, body.password)
            else:
                # Do comparable work for an unknown address before returning the same error.
                hasher.hash(body.password)
    except VerifyMismatchError:
        raise HTTPException(401, "Invalid email or password") from None
    if not user:
        raise HTTPException(401, "Invalid email or password")
    return start(user, request, response)


@router.get("/me")
def me(uid: Current, request: Request, response: Response, db: DB) -> Account:
    user = db.get(User, uid)
    if not user:
        raise HTTPException(401, "Account unavailable")
    response.headers["Cache-Control"] = "no-store"
    return profile(user, request.cookies[COOKIE])


@router.post("/logout", status_code=204)
def logout(uid: Current, request: Request, response: Response):
    # Expiring a cookie alone would leave the server session and open sockets valid.
    sessions.delete(key("session", request.cookies[COOKIE]))
    response.delete_cookie(COOKIE, httponly=True, secure=settings.cookie_secure, samesite="strict")


def issue_challenge(uid: UUID) -> str:
    """Operator only. A replacement invalidates the previous code."""
    code = secrets.token_urlsafe(24)
    sessions.set(key("verify", str(uid)), hashlib.sha256(code.encode()).hexdigest(), ex=900)
    return code


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, str_strip_whitespace=True)
    code: str = Field(min_length=1, max_length=128)


@router.post("/verify-email")
def verify_email(body: Verification, uid: Current, request: Request, db: DB, response: Response) -> Account:
    # Consume on any attempt. Neither a different account nor a replay can redeem it.
    digest = sessions.getdel(key("verify", str(uid)))
    if not digest or not secrets.compare_digest(digest, hashlib.sha256(body.code.encode()).hexdigest()):
        raise HTTPException(400, "Invalid or expired code. Request a fresh code.")
    user = db.get(User, uid)
    if not user:
        raise HTTPException(401, "Account unavailable")
    user.email_verified = True
    result = profile(user, request.cookies[COOKIE])
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result
