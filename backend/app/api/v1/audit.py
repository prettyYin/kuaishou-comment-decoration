from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_db, require_permissions
from app.core.audit import (
    RESOURCE_TYPE_LABELS,
    extract_audit_target_name,
    resolve_audit_action_label,
)
from app.models.auth import AuditLog, User
from app.schemas.auth import AuditLogResponse
from app.schemas.common import PaginatedResponse

router = APIRouter(prefix="/audit", tags=["audit"])

_ROLE_PRIORITY = {
    "super_admin": 0,
    "operation_specialist": 1,
    "operator": 2,
    "viewer": 3,
}


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _resolve_operator_role_name(user: User | None) -> str:
    if user is None or not user.roles:
        return ""
    best_role = min(
        user.roles,
        key=lambda r: (_ROLE_PRIORITY.get(r.code, 999), r.id),
    )
    return best_role.name


def _build_action_filter(raw_action: str):
    act = raw_action.strip()
    if act == "login":
        return AuditLog.path == "/api/v1/auth/login"
    if act == "change_password":
        return AuditLog.path == "/api/v1/auth/change-password"
    if act == "create":
        return (AuditLog.method == "POST") & (
            AuditLog.path.in_(
                [
                    "/api/v1/rbac/users",
                    "/api/v1/rbac/roles",
                    "/api/v1/brands",
                    "/api/v1/live/rooms",
                    "/api/v1/live/rooms/batch-import-dsp",
                    "/api/v1/feishu/groups",
                    "/api/v1/comments/groups",
                    "/api/v1/comments/items",
                    "/api/v1/visibility/accounts",
                    "/api/v1/system/kuaishou-accounts/bind",
                    "/api/v1/automation/rules",
                    "/api/v1/announcements",
                ]
            )
            | AuditLog.path.like("/api/v1/brands/%/spus")
            | AuditLog.path.like("/api/v1/brands/%/spus/batch")
            | AuditLog.path.like("/api/v1/system/credential-pool/%")
        )
    if act == "update":
        return AuditLog.method.in_(["PUT", "PATCH"]) & ~AuditLog.path.like("%/reorder")
    if act == "delete":
        return AuditLog.method == "DELETE"
    if act == "reorder":
        return AuditLog.path.like("%/reorder")
    if act == "probe_test":
        return (AuditLog.method == "POST") & (
            AuditLog.path.like("%/check-now")
            | (AuditLog.path == "/api/v1/live/rooms/check-all")
            | AuditLog.path.like("%/check")
            | AuditLog.path.like("%/test")
            | AuditLog.path.like("%/sync")
            | AuditLog.path.like("%/sync-advertisers")
            | AuditLog.path.like("%/refresh")
            | AuditLog.path.like("%/refresh-short-url")
            | (AuditLog.path == "/api/v1/materials/batch-lookup")
            | (AuditLog.path == "/api/v1/comments/pick-preview")
            | (AuditLog.path == "/api/v1/visibility/accounts/qr-session")
            | AuditLog.path.like("/api/v1/system/web-login/%")
            | AuditLog.path.like("/api/v1/system/kuaishou-oauth/%")
            | AuditLog.path.like("/api/v1/automation/rules/%/dry-run")
        )
    if act == "business_exec":
        return (AuditLog.method == "POST") & (
            (AuditLog.path == "/api/v1/packaging/orders")
            | (AuditLog.path == "/api/v1/packaging/orders/combo")
            | (AuditLog.path == "/api/v1/packaging/orders/batch")
            | AuditLog.path.like("%/confirm-refined")
            | AuditLog.path.like("%/refund")
            | AuditLog.path.like("%/rename")
            | (AuditLog.path == "/api/v1/visibility/batch-update")
            | AuditLog.path.like("/api/v1/automation/rules/%/run-now")
        )
    return AuditLog.action.ilike(f"%{_escape_like(act)}%", escape="\\")


@router.get("/logs", response_model=PaginatedResponse[AuditLogResponse])
def list_audit_logs(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    action: str | None = Query(default=None),
    username: str | None = Query(default=None),
    resource_type: str | None = Query(default=None),
    status_code: int | None = Query(default=None),
    start_at: datetime | None = Query(default=None),
    end_at: datetime | None = Query(default=None),
    _: User = Depends(require_permissions("audit:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AuditLogResponse]:
    stmt = select(AuditLog)
    count_stmt = select(func.count()).select_from(AuditLog)

    if action and action.strip():
        cond = _build_action_filter(action)
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if username and username.strip():
        kw = f"%{_escape_like(username.strip())}%"
        matching_ids_sq = select(User.id).where(
            User.username.ilike(kw, escape="\\")
            | User.display_name.ilike(kw, escape="\\")
        )
        matching_usernames_sq = select(User.username).where(
            User.display_name.ilike(kw, escape="\\")
        )
        cond = or_(
            AuditLog.username.ilike(kw, escape="\\"),
            AuditLog.user_id.in_(matching_ids_sq),
            AuditLog.username.in_(matching_usernames_sq),
        )
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if resource_type and resource_type.strip():
        cond = AuditLog.resource_type == resource_type.strip()
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if status_code is not None:
        cond = AuditLog.status_code == status_code
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)
    if start_at is not None:
        stmt = stmt.where(AuditLog.created_at >= start_at)
        count_stmt = count_stmt.where(AuditLog.created_at >= start_at)
    if end_at is not None:
        stmt = stmt.where(AuditLog.created_at <= end_at)
        count_stmt = count_stmt.where(AuditLog.created_at <= end_at)

    total = db.scalar(count_stmt) or 0
    rows = list(
        db.scalars(
            stmt.order_by(AuditLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )

    user_ids = {r.user_id for r in rows if r.user_id is not None}
    usernames = {r.username for r in rows if r.username}
    users_by_id: dict[int, User] = {}
    users_by_username: dict[str, User] = {}
    if user_ids or usernames:
        user_filters = []
        if user_ids:
            user_filters.append(User.id.in_(user_ids))
        if usernames:
            user_filters.append(User.username.in_(usernames))
        loaded_users = db.scalars(
            select(User)
            .options(selectinload(User.roles))
            .where(or_(*user_filters))
        ).all()
        for u in loaded_users:
            users_by_id[u.id] = u
            users_by_username[u.username] = u

    items: list[AuditLogResponse] = []
    for row in rows:
        matched_user = (
            users_by_id.get(row.user_id) if row.user_id is not None else None
        )
        if matched_user is None and row.username:
            matched_user = users_by_username.get(row.username)

        display_name = matched_user.display_name if matched_user is not None else row.username
        if display_name == "超级管理admin":
            display_name = "超级管理员"
        operator_role = _resolve_operator_role_name(matched_user)
        action_label = resolve_audit_action_label(
            row.method, row.path, row.action, row.request_summary
        )
        resource_label = RESOURCE_TYPE_LABELS.get(row.resource_type, row.resource_type)
        actor_name = row.username or "匿名用户"
        if display_name and operator_role and operator_role == display_name:
            actor_label = display_name
        else:
            actor_label = f"{operator_role}{actor_name}"
        if row.path in ("/api/v1/auth/login", "/api/v1/auth/change-password"):
            target_name = None
        else:
            target_name = extract_audit_target_name(row.request_summary, row.response_summary)
            if target_name in (actor_name, display_name):
                target_name = None
        if target_name and target_name not in action_label:
            action_description = f"{action_label}「{target_name}」"
        else:
            action_description = action_label

        item = AuditLogResponse.model_validate(row)
        item.display_name = display_name
        item.operator_role = operator_role
        item.action_label = action_label
        item.action_description = action_description
        item.resource_label = resource_label
        items.append(item)

    return PaginatedResponse[AuditLogResponse](
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )
