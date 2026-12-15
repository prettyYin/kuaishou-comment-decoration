from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models.notification import InAppNotification


def create_in_app_notification(
    db: Session,
    *,
    category: str,
    level: str = "info",
    title: str,
    content: str,
    brand_id: int | None = None,
    user_id: int | None = None,
    rule_id: int | None = None,
    target_path: str | None = None,
    meta: dict[str, Any] | None = None,
    commit: bool = True,
) -> InAppNotification:
    item = InAppNotification(
        category=category[:40],
        level=level[:20],
        title=title[:200],
        content=content,
        brand_id=brand_id,
        user_id=user_id,
        rule_id=rule_id,
        target_path=target_path[:255] if target_path else None,
        meta=meta,
        is_read=False,
    )
    db.add(item)
    if commit:
        db.commit()
        db.refresh(item)
    else:
        db.flush()
    return item
