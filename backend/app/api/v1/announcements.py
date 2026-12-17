from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permissions
from app.database import get_active
from app.models.auth import User
from app.models.base import mark_soft_deleted, utcnow_naive
from app.models.notification import Announcement, AnnouncementRead
from app.schemas.announcement import (
    AnnouncementCreateRequest,
    AnnouncementListResponse,
    AnnouncementOut,
    AnnouncementUnreadResponse,
    AnnouncementUpdateRequest,
)
from app.schemas.common import MessageResponse

router = APIRouter(prefix="/announcements", tags=["announcements"])


@router.get("", response_model=AnnouncementListResponse)
def list_announcements(
    category: Optional[str] = Query(default=None),
    current_user: User = Depends(require_permissions("announcement:read")),
    db: Session = Depends(get_db),
) -> AnnouncementListResponse:
    stmt = select(Announcement).order_by(
        Announcement.is_pinned.desc(),
        Announcement.created_at.desc(),
        Announcement.id.desc(),
    )
    if category in ("announcement", "changelog"):
        stmt = stmt.where(Announcement.category == category)
    rows = db.scalars(stmt).all()

    read_ids = set(
        db.scalars(
            select(AnnouncementRead.announcement_id)
            .join(Announcement, Announcement.id == AnnouncementRead.announcement_id)
            .where(AnnouncementRead.user_id == current_user.id)
        ).all()
    )
    total_all = int(db.scalar(select(func.count(Announcement.id))) or 0)
    unread_count = max(0, total_all - len(read_ids))

    items: list[AnnouncementOut] = []
    for r in rows:
        out = AnnouncementOut.model_validate(r)
        out.is_read = r.id in read_ids
        items.append(out)
    return AnnouncementListResponse(items=items, total=len(items), unread_count=unread_count)


@router.get("/unread-count", response_model=AnnouncementUnreadResponse)
def get_announcement_unread_count(
    current_user: User = Depends(require_permissions("announcement:read")),
    db: Session = Depends(get_db),
) -> AnnouncementUnreadResponse:
    total = int(db.scalar(select(func.count(Announcement.id))) or 0)
    read_cnt = int(
        db.scalar(
            select(func.count(AnnouncementRead.id))
            .join(Announcement, Announcement.id == AnnouncementRead.announcement_id)
            .where(AnnouncementRead.user_id == current_user.id)
        )
        or 0
    )
    return AnnouncementUnreadResponse(unread_count=max(0, total - read_cnt))


@router.post("", response_model=AnnouncementOut, status_code=status.HTTP_201_CREATED)
def create_announcement(
    body: AnnouncementCreateRequest,
    current_user: User = Depends(require_permissions("announcement:create")),
    db: Session = Depends(get_db),
) -> AnnouncementOut:
    item = Announcement(
        title=body.title.strip(),
        content=body.content.strip(),
        category=body.category,
        version=body.version.strip() if body.version and body.version.strip() else None,
        is_pinned=body.is_pinned,
        created_by=current_user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    # Mark read for the creator automatically
    db.add(AnnouncementRead(announcement_id=item.id, user_id=current_user.id))
    db.commit()
    out = AnnouncementOut.model_validate(item)
    out.is_read = True
    return out


@router.put("/{announcement_id}", response_model=AnnouncementOut)
def update_announcement(
    announcement_id: int,
    body: AnnouncementUpdateRequest,
    current_user: User = Depends(require_permissions("announcement:update")),
    db: Session = Depends(get_db),
) -> AnnouncementOut:
    item = get_active(db, Announcement, announcement_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="公告不存在")
    if body.title is not None:
        item.title = body.title.strip()
    if body.content is not None:
        item.content = body.content.strip()
    if body.category is not None:
        item.category = body.category
    if body.version is not None:
        item.version = body.version.strip() or None
    if body.is_pinned is not None:
        item.is_pinned = body.is_pinned
    item.updated_by = current_user.id
    item.updated_at = utcnow_naive()
    db.commit()
    db.refresh(item)
    out = AnnouncementOut.model_validate(item)
    out.is_read = True
    return out


@router.delete("/{announcement_id}", response_model=MessageResponse)
def delete_announcement(
    announcement_id: int,
    current_user: User = Depends(require_permissions("announcement:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    item = get_active(db, Announcement, announcement_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="公告不存在")
    mark_soft_deleted(item, current_user.id)
    db.commit()
    return MessageResponse(message="已删除公告")


@router.post("/{announcement_id}/read", response_model=MessageResponse)
def mark_announcement_read(
    announcement_id: int,
    current_user: User = Depends(require_permissions("announcement:read")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    item = get_active(db, Announcement, announcement_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="公告不存在")
    exists = db.scalar(
        select(AnnouncementRead).where(
            AnnouncementRead.announcement_id == announcement_id,
            AnnouncementRead.user_id == current_user.id,
        )
    )
    if exists is None:
        db.add(AnnouncementRead(announcement_id=announcement_id, user_id=current_user.id))
        db.commit()
    return MessageResponse(message="已标记为已读")


@router.post("/read-all", response_model=MessageResponse)
def mark_all_announcements_read(
    current_user: User = Depends(require_permissions("announcement:read")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    all_ids = db.scalars(select(Announcement.id)).all()
    read_ids = set(
        db.scalars(
            select(AnnouncementRead.announcement_id)
            .join(Announcement, Announcement.id == AnnouncementRead.announcement_id)
            .where(AnnouncementRead.user_id == current_user.id)
        ).all()
    )
    for aid in all_ids:
        if aid not in read_ids:
            db.add(AnnouncementRead(announcement_id=aid, user_id=current_user.id))
    db.commit()
    return MessageResponse(message="已全部标记为已读")
