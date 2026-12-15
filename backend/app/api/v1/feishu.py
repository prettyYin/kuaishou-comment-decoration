from __future__ import annotations

import re

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    assert_brand_access,
    get_db,
    require_any_permission,
    require_permissions,
    resolve_list_brand_filter,
    resolve_target_brand_id,
)
from app.core.crypto import decrypt_str, encrypt_str, mask_secret
from app.models.auth import User
from app.models.base import mark_soft_deleted, tombstone_unique_value, utcnow_naive
from app.models.live import FeishuNotificationGroup, FeishuSendLog, FeishuWebhook, LiveRoom
from app.schemas.common import MessageResponse
from app.schemas.live import (
    FeishuGroupCreateRequest,
    FeishuGroupOut,
    FeishuGroupUpdateRequest,
    FeishuSendLogOut,
    FeishuWebhookOut,
    FeishuWebhookTestResponse,
)
from app.services.feishu import test_single_webhook

router = APIRouter(prefix="/feishu", tags=["feishu"])

_FEISHU_WEBHOOK_MASK_RE = re.compile(r"/bot/v2/hook/[^\s'\"<>]+", re.IGNORECASE)


def _mask_feishu_response_text(text: str | None) -> str | None:
    if text is None:
        return None
    return _FEISHU_WEBHOOK_MASK_RE.sub("/bot/v2/hook/***", text)


def _serialize_webhook(wh: FeishuWebhook) -> FeishuWebhookOut:
    masked = ""
    try:
        raw_url = decrypt_str(wh.webhook_url_encrypted)
        masked = mask_secret(raw_url, keep_prefix=36, keep_suffix=6)
    except Exception:
        masked = "***"
    return FeishuWebhookOut(
        id=wh.id,
        group_id=wh.group_id,
        name=wh.name,
        webhook_url_masked=masked,
        has_secret=bool(wh.secret_encrypted),
        is_active=wh.is_active,
        last_test_at=wh.last_test_at,
        last_test_status=wh.last_test_status,
        created_at=wh.created_at,
    )


def _serialize_group(group: FeishuNotificationGroup) -> FeishuGroupOut:
    return FeishuGroupOut(
        id=group.id,
        name=group.name,
        description=group.description,
        is_active=group.is_active,
        brand_id=group.brand_id,
        brand_name=group.brand_name,
        webhooks=[_serialize_webhook(wh) for wh in group.webhooks],
        created_at=group.created_at,
        updated_at=group.updated_at,
    )


@router.get("/groups", response_model=list[FeishuGroupOut])
def list_feishu_groups(
    brand_id: int | None = Query(default=None),
    current_user: User = Depends(
        require_any_permission(
            "feishu:read",
            "live:read",
            "automation:read",
            "sys_params:read",
            "sys_session_alert:read",
        )
    ),
    db: Session = Depends(get_db),
) -> list[FeishuGroupOut]:
    allowed_brand_ids = resolve_list_brand_filter(current_user, brand_id)
    stmt = (
        select(FeishuNotificationGroup)
        .options(
            selectinload(FeishuNotificationGroup.brand),
            selectinload(FeishuNotificationGroup.webhooks),
        )
    )
    if allowed_brand_ids is not None:
        stmt = stmt.where(FeishuNotificationGroup.brand_id.in_(allowed_brand_ids))
    groups = db.scalars(stmt.order_by(FeishuNotificationGroup.id.asc())).all()
    return [_serialize_group(g) for g in groups]


@router.post(
    "/groups", response_model=FeishuGroupOut, status_code=status.HTTP_201_CREATED
)
def create_feishu_group(
    body: FeishuGroupCreateRequest,
    current_user: User = Depends(require_permissions("feishu:create")),
    db: Session = Depends(get_db),
) -> FeishuGroupOut:
    target_brand_id = resolve_target_brand_id(db, current_user, body.brand_id)
    name = body.name.strip()
    existing = db.scalar(
        select(FeishuNotificationGroup).where(
            FeishuNotificationGroup.brand_id == target_brand_id,
            FeishuNotificationGroup.name == name,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="飞书通知组名称已存在",
        )

    group = FeishuNotificationGroup(
        name=name,
        description=body.description,
        is_active=body.is_active,
        brand_id=target_brand_id,
        created_by=current_user.id,
    )
    db.add(group)
    db.flush()

    for wh_in in body.webhooks:
        if not wh_in.webhook_url or not wh_in.webhook_url.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Webhook「{wh_in.name}」的 URL 不能为空",
            )
        wh = FeishuWebhook(
            group_id=group.id,
            name=wh_in.name.strip(),
            webhook_url_encrypted=encrypt_str(wh_in.webhook_url.strip()),
            secret_encrypted=(
                encrypt_str(wh_in.secret.strip())
                if wh_in.secret and wh_in.secret.strip()
                else None
            ),
            is_active=wh_in.is_active,
            created_by=current_user.id,
        )
        db.add(wh)

    db.commit()
    db.refresh(group)
    return _serialize_group(group)


@router.patch("/groups/{group_id}", response_model=FeishuGroupOut)
def update_feishu_group(
    group_id: int,
    body: FeishuGroupUpdateRequest,
    current_user: User = Depends(require_permissions("feishu:update")),
    db: Session = Depends(get_db),
) -> FeishuGroupOut:
    group = db.scalar(
        select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == group_id)
    )
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知组不存在")
    assert_brand_access(current_user, group.brand_id)

    if body.name is not None:
        new_name = body.name.strip()
        dup = db.scalar(
            select(FeishuNotificationGroup).where(
                FeishuNotificationGroup.brand_id == group.brand_id,
                FeishuNotificationGroup.name == new_name,
                FeishuNotificationGroup.id != group_id,
            )
        )
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="飞书通知组名称已存在",
            )
        group.name = new_name

    if body.description is not None:
        group.description = body.description
    if body.is_active is not None:
        group.is_active = body.is_active
    group.updated_by = current_user.id

    if body.webhooks is not None:
        existing_map = {wh.id: wh for wh in group.webhooks if wh.deleted_at is None}
        keep_ids: set[int] = set()
        for wh_in in body.webhooks:
            if wh_in.id and wh_in.id in existing_map:
                wh = existing_map[wh_in.id]
                keep_ids.add(wh.id)
                wh.name = wh_in.name.strip()
                wh.is_active = wh_in.is_active
                wh.updated_by = current_user.id
                if wh_in.webhook_url and wh_in.webhook_url.strip():
                    wh.webhook_url_encrypted = encrypt_str(wh_in.webhook_url.strip())
                if wh_in.secret is not None and wh_in.secret.strip():
                    wh.secret_encrypted = encrypt_str(wh_in.secret.strip())
            else:
                if not wh_in.webhook_url or not wh_in.webhook_url.strip():
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"新增 Webhook「{wh_in.name}」必须填写 URL",
                    )
                new_wh = FeishuWebhook(
                    group_id=group.id,
                    name=wh_in.name.strip(),
                    webhook_url_encrypted=encrypt_str(wh_in.webhook_url.strip()),
                    secret_encrypted=(
                        encrypt_str(wh_in.secret.strip())
                        if wh_in.secret and wh_in.secret.strip()
                        else None
                    ),
                    is_active=wh_in.is_active,
                    created_by=current_user.id,
                )
                db.add(new_wh)
                db.flush()
                keep_ids.add(new_wh.id)

        now = utcnow_naive()
        for wh_id, old_wh in list(existing_map.items()):
            if wh_id not in keep_ids:
                mark_soft_deleted(old_wh, current_user.id, now)

    db.commit()
    db.refresh(group)
    return _serialize_group(group)


@router.delete("/groups/{group_id}", response_model=MessageResponse)
def delete_feishu_group(
    group_id: int,
    current_user: User = Depends(require_permissions("feishu:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    group = db.scalar(
        select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == group_id)
    )
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知组不存在")
    assert_brand_access(current_user, group.brand_id)
    now = utcnow_naive()
    for wh in group.webhooks:
        if wh.deleted_at is None:
            mark_soft_deleted(wh, current_user.id, now)
    group.name = tombstone_unique_value(group.name, group.id, 100)
    mark_soft_deleted(group, current_user.id, now)
    db.commit()
    return MessageResponse(message="已删除飞书通知组")


@router.post("/groups/batch-test")
def batch_test_feishu_groups(
    body: dict = Body(...),
    current_user: User = Depends(require_permissions("feishu:test")),
    db: Session = Depends(get_db),
) -> dict:
    from app.services.feishu import send_group_text_notification

    raw_ids = body.get("group_ids") or []
    group_ids = [int(x) for x in raw_ids if str(x).isdigit() and int(x) > 0]
    if not group_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择一个飞书通知组")
    title = str(body.get("title") or "红脉工坊 · 多群组通知测试").strip()
    message = str(body.get("message") or "这是一条来自红脉工坊的多选飞书群组测试通知。").strip()
    groups = db.scalars(select(FeishuNotificationGroup).where(FeishuNotificationGroup.id.in_(group_ids))).all()
    for g in groups:
        assert_brand_access(current_user, g.brand_id)
    sent_count = 0
    for gid in group_ids:
        if send_group_text_notification(db, gid, title=title, lines=[message]):
            sent_count += 1
    return {"ok": sent_count > 0, "requested": len(group_ids), "sent": sent_count}


@router.post("/webhooks/{webhook_id}/test", response_model=FeishuWebhookTestResponse)
def test_webhook(
    webhook_id: int,
    current_user: User = Depends(require_permissions("feishu:test")),
    db: Session = Depends(get_db),
) -> FeishuWebhookTestResponse:
    wh = db.scalar(select(FeishuWebhook).where(FeishuWebhook.id == webhook_id))
    if wh is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Webhook 不存在")
    grp = db.scalar(
        select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == wh.group_id)
    )
    assert_brand_access(current_user, grp.brand_id if grp is not None else None)

    ok, resp_text = test_single_webhook(db, wh)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"飞书测试推送失败: {resp_text}",
        )
    return FeishuWebhookTestResponse(
        success=ok,
        webhook_id=wh.id,
        status=wh.last_test_status or "success",
        response_text=resp_text,
    )


@router.get("/groups/{group_id}/logs", response_model=list[FeishuSendLogOut])
def get_feishu_group_logs(
    group_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_any_permission("feishu:read", "live:read", "automation:read", "sys_params:read")),
    db: Session = Depends(get_db),
) -> list[FeishuSendLogOut]:
    group = db.scalar(
        select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == group_id)
    )
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="通知组不存在")
    assert_brand_access(current_user, group.brand_id)

    logs = db.scalars(
        select(FeishuSendLog)
        .where(FeishuSendLog.group_id == group_id)
        .order_by(FeishuSendLog.id.desc())
        .limit(limit)
    ).all()

    webhook_ids = {log.webhook_id for log in logs if log.webhook_id is not None}
    room_ids = {log.room_id for log in logs if log.room_id is not None}

    webhook_name_map: dict[int, str] = {}
    if webhook_ids:
        for wh in db.scalars(
            select(FeishuWebhook).where(FeishuWebhook.id.in_(webhook_ids))
        ).all():
            webhook_name_map[wh.id] = wh.name

    room_name_map: dict[int, str] = {}
    if room_ids:
        for rm in db.scalars(select(LiveRoom).where(LiveRoom.id.in_(room_ids))).all():
            room_name_map[rm.id] = rm.anchor_name

    return [
        FeishuSendLogOut(
            id=log.id,
            group_id=log.group_id,
            group_name=group.name,
            webhook_id=log.webhook_id,
            webhook_name=(
                webhook_name_map.get(log.webhook_id)
                if log.webhook_id is not None
                else None
            ),
            room_id=log.room_id,
            anchor_name=(
                room_name_map.get(log.room_id) if log.room_id is not None else None
            ),
            event_type=log.event_type,
            success=log.success,
            response_text=_mask_feishu_response_text(log.response_text),
            created_at=log.created_at,
        )
        for log in logs
    ]
