"""Authentication: bcrypt password hashes, signed JWTs, per-user ownership.

The token travels in an HttpOnly, SameSite=Lax cookie (not readable by page
scripts, sent with downloads and the SSE stream) or as `Authorization: Bearer`
for API clients. With AUTH_REQUIRED=false (local development/tests) every request
runs as a built-in local user.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import get_db
from app.models import User

COOKIE = "docgen_token"
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LOCAL_USER_EMAIL = "local@docgen.dev"


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], hashed.encode())
    except ValueError:
        return False


def create_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": user.id, "iat": now, "exp": now + timedelta(hours=settings.jwt_hours)}
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def set_auth_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, httponly=True, samesite="lax", secure=settings.environment == "production",
                        max_age=settings.jwt_hours * 3600, path="/")


def validate_credentials(email: str, password: str) -> str:
    email = (email or "").strip().lower()
    if not _EMAIL.match(email) or len(email) > 255:
        raise HTTPException(400, "Enter a valid email address.")
    if len(password or "") < 8:
        raise HTTPException(400, "Password must be at least 8 characters.")
    return email


def verify_google_credential(credential: str) -> dict:
    """Check a Google Identity Services ID token (signature, audience = our client id, expiry,
    issuer) and return its claims. Only verified Google emails are accepted."""
    if not settings.google_client_id:
        raise HTTPException(404, "Google sign-in is not configured.")
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    try:
        claims = id_token.verify_oauth2_token(credential, google_requests.Request(), settings.google_client_id)
    except ValueError:
        raise HTTPException(401, "Google sign-in failed. Please try again.")
    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com") or not claims.get("email_verified"):
        raise HTTPException(401, "Your Google email address is not verified.")
    return claims


def _token_from(request: Request) -> Optional[str]:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get(COOKIE)


def _local_user(db: Session) -> User:
    user = db.scalar(select(User).where(User.email == LOCAL_USER_EMAIL))
    if user is None:
        user = User(email=LOCAL_USER_EMAIL, name="Local user", password_hash="!")
        db.add(user)
        db.commit()
    return user


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = _token_from(request)
    if token:
        try:
            payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        except jwt.PyJWTError:
            raise HTTPException(401, "Your session has expired. Please sign in again.")
        user = db.get(User, payload.get("sub"))
        if user is None:
            raise HTTPException(401, "Account not found.")
        return user
    if not settings.auth_required:
        return _local_user(db)
    raise HTTPException(401, "Please sign in.")


def check_production_settings() -> None:
    if settings.environment == "production":
        if len(settings.jwt_secret) < 32 or settings.jwt_secret.startswith("change-me"):
            raise RuntimeError("Set a strong JWT_SECRET (32+ random characters) in production.")
        if not settings.auth_required:
            raise RuntimeError("AUTH_REQUIRED must be true in production.")
