from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import bcrypt
import jwt

from app.config import settings

DEFAULT_USER_PASSWORD = "paohong@666888"


def evaluate_password_strength(password: str) -> Literal["weak", "medium", "strong"]:
    classes = sum(
        bool(pattern.search(password))
        for pattern in (
            re.compile(r"[a-z]"),
            re.compile(r"[A-Z]"),
            re.compile(r"[0-9]"),
            re.compile(r"[^A-Za-z0-9]"),
        )
    )
    if len(password) < 8 or classes <= 1:
        return "weak"
    if len(password) >= 10 and classes >= 3:
        return "strong"
    return "medium"


def hash_password(password: str) -> str:
    pw_bytes = password.encode("utf-8")
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(pw_bytes, salt).decode("ascii")


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            password_hash.encode("ascii"),
        )
    except Exception:
        return False


def create_access_token(
    subject: str | int,
    username: str,
    roles: list[str],
    expires_delta: timedelta | None = None,
) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    expire = now + (expires_delta or timedelta(minutes=settings.JWT_EXPIRE_MINUTES))
    payload: dict[str, Any] = {
        "sub": str(subject),
        "username": username,
        "roles": roles,
        "iat": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    token = jwt.encode(
        payload,
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    return token, expire


def decode_access_token(token: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        settings.JWT_SECRET_KEY,
        algorithms=[settings.JWT_ALGORITHM],
    )


def maybe_refresh_access_token(
    token: str, refresh_threshold_minutes: int = 240
) -> str | None:
    """Issue a fresh 12h JWT if the current valid token has less than threshold remaining."""
    try:
        payload = decode_access_token(token)
    except Exception:
        return None
    exp = payload.get("exp")
    sub = payload.get("sub")
    username = payload.get("username")
    if not exp or not sub or not username:
        return None
    remaining = float(exp) - datetime.now(timezone.utc).timestamp()
    if 0 < remaining < float(refresh_threshold_minutes) * 60.0:
        new_token, _ = create_access_token(
            subject=str(sub),
            username=str(username),
            roles=list(payload.get("roles") or []),
        )
        return new_token
    return None
