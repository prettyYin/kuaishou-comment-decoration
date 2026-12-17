from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import assert_not_pure_viewer, get_current_user, get_db
from app.models.auth import User
from app.models.base import utcnow_naive
from app.models.notification import InAppNotification, InAppNotificationRead
from app.schemas.common import MessageResponse
from app.schemas.notification import (
    InAppNotificationListResponse,
    InAppNotificationOut,
    UnreadCountResponse,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _visibility_filter(current_user: User):
    return or_(
        InAppNotification.user_id == current_user.id,
        InAppNotification.user_id.is_(None),
    )


def _broadcast_read_exists(current_user: User):
    return exists(
        select(1).where(
            InAppNotificationRead.notification_id == InAppNotification.id,
            InAppNotificationRead.user_id == current_user.id,
        )
    )


def _is_read_expr(current_user: User):
    return or_(
        InAppNotification.is_read.is_(True),
        and_(
            InAppNotification.user_id.is_(None),
            _broadcast_read_exists(current_user),
        ),
    )


def _is_unread_expr(current_user: User):
    return and_(
        InAppNotification.is_read.is_(False),
        or_(
            InAppNotification.user_id.is_not(None),
            ~_broadcast_read_exists(current_user),
        ),
    )


@router.get("", response_model=InAppNotificationListResponse)
def list_notifications(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    unread_only: bool = Query(default=False),
    read_status: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None, max_length=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InAppNotificationListResponse:
    assert_not_pure_viewer(current_user, "访客账号无权查看站内通知")
    vis = _visibility_filter(current_user)
    unread_expr = _is_unread_expr(current_user)
    read_expr = _is_read_expr(current_user)

    stmt = select(InAppNotification).where(vis)
    count_stmt = select(func.count(InAppNotification.id)).where(vis)
    unread_stmt = select(func.count(InAppNotification.id)).where(vis, unread_expr)

    rs_norm = (read_status or "").strip().lower()
    if unread_only or rs_norm == "unread":
        stmt = stmt.where(unread_expr)
        count_stmt = count_stmt.where(unread_expr)
    elif rs_norm == "read":
        stmt = stmt.where(read_expr)
        count_stmt = count_stmt.where(read_expr)

    if category and category.strip():
        cat = category.strip()
        stmt = stmt.where(InAppNotification.category == cat)
        count_stmt = count_stmt.where(InAppNotification.category == cat)

    if keyword and keyword.strip():
        kw_like = f"%{keyword.strip()}%"
        kw_cond = or_(
            InAppNotification.title.ilike(kw_like),
            InAppNotification.content.ilike(kw_like),
        )
        stmt = stmt.where(kw_cond)
        count_stmt = count_stmt.where(kw_cond)

    total = int(db.scalar(count_stmt) or 0)
    unread_count = int(db.scalar(unread_stmt) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(InAppNotification.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )

    broadcast_ids = [r.id for r in rows if r.user_id is None]
    broadcast_read_map: dict[int, datetime] = {}
    if broadcast_ids:
        read_rows = db.scalars(
            select(InAppNotificationRead).where(
                InAppNotificationRead.user_id == current_user.id,
                InAppNotificationRead.notification_id.in_(broadcast_ids),
            )
        ).all()
        broadcast_read_map = {rr.notification_id: rr.read_at for rr in read_rows}

    items: list[InAppNotificationOut] = []
    for r in rows:
        out = InAppNotificationOut.model_validate(r)
        if r.user_id is None and r.id in broadcast_read_map:
            out.is_read = True
            out.read_at = broadcast_read_map[r.id]
        items.append(out)

    return InAppNotificationListResponse(
        items=items,
        total=total,
        unread_count=unread_count,
        page=page,
        page_size=page_size,
    )


@router.get("/unread-count", response_model=UnreadCountResponse)
def get_unread_notification_count(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UnreadCountResponse:
    assert_not_pure_viewer(current_user, "访客账号无权查看站内通知")
    stmt = select(func.count(InAppNotification.id)).where(
        _visibility_filter(current_user),
        _is_unread_expr(current_user),
    )
    return UnreadCountResponse(unread_count=int(db.scalar(stmt) or 0))


@router.post("/{notification_id}/read", response_model=InAppNotificationOut)
def mark_notification_read(
    notification_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InAppNotificationOut:
    assert_not_pure_viewer(current_user, "访客账号无权操作站内通知")
    stmt = select(InAppNotification).where(
        InAppNotification.id == notification_id,
        _visibility_filter(current_user),
    )
    item = db.scalar(stmt)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="站内通知不存在")

    if item.user_id is None:
        existing = db.scalar(
            select(InAppNotificationRead).where(
                InAppNotificationRead.notification_id == item.id,
                InAppNotificationRead.user_id == current_user.id,
            )
        )
        if existing is None and not item.is_read:
            existing = InAppNotificationRead(
                notification_id=item.id,
                user_id=current_user.id,
                read_at=utcnow_naive(),
            )
            db.add(existing)
            try:
                db.commit()
                db.refresh(existing)
            except IntegrityError:
                db.rollback()
                existing = db.scalar(
                    select(InAppNotificationRead).where(
                        InAppNotificationRead.notification_id == item.id,
                        InAppNotificationRead.user_id == current_user.id,
                    )
                )
        out = InAppNotificationOut.model_validate(item)
        out.is_read = True
        out.read_at = existing.read_at if existing is not None else item.read_at
        return out

    if not item.is_read:
        item.is_read = True
        item.read_at = utcnow_naive()
        db.commit()
        db.refresh(item)
    return InAppNotificationOut.model_validate(item)


@router.post("/read-all", response_model=MessageResponse)
def mark_all_notifications_read(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    assert_not_pure_viewer(current_user, "访客账号无权操作站内通知")
    now = utcnow_naive()
    personal_stmt = (
        update(InAppNotification)
        .where(
            InAppNotification.user_id == current_user.id,
            InAppNotification.is_read.is_(False),
        )
        .values(is_read=True, read_at=now)
    )
    db.execute(personal_stmt)

    unread_broadcast_ids = list(
        db.scalars(
            select(InAppNotification.id).where(
                InAppNotification.user_id.is_(None),
                InAppNotification.is_read.is_(False),
                ~_broadcast_read_exists(current_user),
            )
        ).all()
    )
    for nid in unread_broadcast_ids:
        db.add(
            InAppNotificationRead(
                notification_id=nid,
                user_id=current_user.id,
                read_at=now,
            )
        )

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        db.execute(personal_stmt)
        for nid in unread_broadcast_ids:
            exists_row = db.scalar(
                select(InAppNotificationRead.id).where(
                    InAppNotificationRead.notification_id == nid,
                    InAppNotificationRead.user_id == current_user.id,
                )
            )
            if exists_row is None:
                db.add(
                    InAppNotificationRead(
                        notification_id=nid,
                        user_id=current_user.id,
                        read_at=now,
                    )
                )
        db.commit()
    return MessageResponse(message="已将全部通知标记为已读")
