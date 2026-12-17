from __future__ import annotations

from typing import Callable

from fastapi import Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.rbac import (
    DEMO_BRAND_CODE,
    apply_brand_scope,
    assert_brand_access,
    assert_not_pure_viewer,
    assert_owner_access,
    can_view_all_materials,
    get_demo_brand_ids,
    get_user_brand_ids,
    is_admin_or_super,
    is_pure_viewer,
    is_super_admin,
    resolve_list_brand_filter,
    resolve_target_brand_id,
    user_has_permissions,
)
from app.core.security import decode_access_token
from app.database import get_db
from app.models.auth import Role, User

bearer_scheme = HTTPBearer(auto_error=False)


def _load_active_user_from_token(token: str, db: Session) -> User:
    try:
        claims = decode_access_token(token)
        user_id = int(claims["sub"])
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = db.scalar(
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.brands),
        )
        .where(User.id == user_id)
    )
    if user is None or not user.is_active or user.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if is_pure_viewer(user):
        setattr(user, "_demo_brand_ids", get_demo_brand_ids(db))
    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _load_active_user_from_token(credentials.credentials, db)


def get_current_user_with_query_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> User:
    raw_token = credentials.credentials if credentials and credentials.credentials else token
    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication credentials were not provided.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _load_active_user_from_token(raw_token, db)


def require_permissions(*required_perms: str) -> Callable[..., User]:
    def _dependency(current_user: User = Depends(get_current_user)) -> User:
        if not user_has_permissions(current_user, required_perms):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission(s): {', '.join(required_perms)}",
            )
        return current_user

    return _dependency


def require_any_permission(*allowed_perms: str) -> Callable[..., User]:
    def _dependency(current_user: User = Depends(get_current_user)) -> User:
        if not allowed_perms:
            return current_user
        if any(user_has_permissions(current_user, (perm,)) for perm in allowed_perms):
            return current_user
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Requires one of permission(s): {', '.join(allowed_perms)}",
        )

    return _dependency


__all__ = [
    "bearer_scheme",
    "get_db",
    "get_current_user",
    "get_current_user_with_query_token",
    "require_permissions",
    "require_any_permission",
    "is_admin_or_super",
    "is_pure_viewer",
    "is_super_admin",
    "can_view_all_materials",
    "assert_not_pure_viewer",
    "assert_owner_access",
    "get_user_brand_ids",
    "resolve_list_brand_filter",
    "assert_brand_access",
    "apply_brand_scope",
    "get_demo_brand_ids",
    "DEMO_BRAND_CODE",
    "resolve_target_brand_id",
]
