from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.api.deps import assert_not_pure_viewer, get_current_user, get_db, is_admin_or_super
from app.models.auth import User
from app.models.base import utcnow_naive
from app.models.notification import InAppNotification
from app.schemas.common import MessageResponse
from app.schemas.notification import (
    InAppNotificationListResponse,
    InAppNotificationOut,
    UnreadCountResponse,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _visibility_filter(current_user: User):
    if is_admin_or_super(current_user):
        return None
    return InAppNotification.user_id == current_user.id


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
    stmt = select(InAppNotification)
    count_stmt = select(func.count(InAppNotification.id))
    unread_stmt = select(func.count(InAppNotification.id)).where(
        InAppNotification.is_read.is_(False)
    )
    if vis is not None:
        stmt = stmt.where(vis)
        count_stmt = count_stmt.where(vis)
        unread_stmt = unread_stmt.where(vis)

    rs_norm = (read_status or "").strip().lower()
    if unread_only or rs_norm == "unread":
        stmt = stmt.where(InAppNotification.is_read.is_(False))
        count_stmt = count_stmt.where(InAppNotification.is_read.is_(False))
    elif rs_norm == "read":
        stmt = stmt.where(InAppNotification.is_read.is_(True))
        count_stmt = count_stmt.where(InAppNotification.is_read.is_(True))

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
    return InAppNotificationListResponse(
        items=[InAppNotificationOut.model_validate(r) for r in rows],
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
    vis = _visibility_filter(current_user)
    stmt = select(func.count(InAppNotification.id)).where(
        InAppNotification.is_read.is_(False)
    )
    if vis is not None:
        stmt = stmt.where(vis)
    return UnreadCountResponse(unread_count=int(db.scalar(stmt) or 0))


@router.post("/{notification_id}/read", response_model=InAppNotificationOut)
def mark_notification_read(
    notification_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> InAppNotificationOut:
    assert_not_pure_viewer(current_user, "访客账号无权操作站内通知")
    vis = _visibility_filter(current_user)
    stmt = select(InAppNotification).where(InAppNotification.id == notification_id)
    if vis is not None:
        stmt = stmt.where(vis)
    item = db.scalar(stmt)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="站内通知不存在")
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
    vis = _visibility_filter(current_user)
    stmt = (
        update(InAppNotification)
        .where(InAppNotification.is_read.is_(False))
        .values(is_read=True, read_at=utcnow_naive())
    )
    if vis is not None:
        stmt = stmt.where(vis)
    db.execute(stmt)
    db.commit()
    return MessageResponse(message="已将全部通知标记为已读")
