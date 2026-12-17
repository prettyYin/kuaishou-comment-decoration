from __future__ import annotations

import json

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import (
    assert_brand_access,
    assert_owner_access,
    can_view_all_materials,
    get_db,
    require_permissions,
    apply_brand_scope,
    resolve_list_brand_filter,
)
from app.models.auth import Brand, BrandSpu, User
from app.models.base import mark_soft_deleted, utcnow_naive
from app.models.live import FeishuNotificationGroup
from app.models.packaging import (
    AutoPackagingQueueItem,
    AutoPackagingRule,
    AutoPackagingRun,
    CommentGroup,
    YunyekaGoodsMapping,
)
from app.models.system import KuaishouOAuthAccount
from app.schemas.automation import (
    AutoPackagingDryRunResponse,
    AutoPackagingRuleOut,
    AutoPackagingRuleToggleRequest,
    AutoPackagingRuleUpsertRequest,
    AutoPackagingRunOut,
)
from app.schemas.common import MessageResponse, PaginatedResponse
from app.services.auto_packaging import (
    build_run_details_from_queue_items,
    dry_run_auto_rule,
    execute_auto_rule,
    get_rule_today_ordered_count,
    get_rule_total_ordered_count,
)
from app.services.kuaishou_report import normalize_metric_filters
from app.services.packaging import validate_order_quantity

router = APIRouter(prefix="/automation", tags=["automation"])


def _serialize_rule(db: Session, rule: AutoPackagingRule) -> AutoPackagingRuleOut:
    out = AutoPackagingRuleOut.model_validate(rule)
    out.metric_date_mode = rule.metric_date_mode or "recent_7d"
    out.metric_filters = normalize_metric_filters(rule.metric_filters)
    out.metric_sort_by = rule.metric_sort_by or "cost_desc"
    if rule.brand_id is not None:
        out.brand_name = db.scalar(select(Brand.name).where(Brand.id == rule.brand_id))
    if getattr(rule, "spu_id", None) is not None:
        out.spu_name = db.scalar(select(BrandSpu.name).where(BrandSpu.id == rule.spu_id))
    feishu_ids: list[int] = []
    if getattr(rule, "feishu_group_ids_json", None):
        try:
            parsed_f = json.loads(rule.feishu_group_ids_json)
            if isinstance(parsed_f, list):
                feishu_ids = [int(x) for x in parsed_f if int(x) > 0]
        except Exception:
            feishu_ids = []
    if rule.feishu_group_id is not None and rule.feishu_group_id not in feishu_ids:
        feishu_ids.insert(0, rule.feishu_group_id)
    out.feishu_group_ids = feishu_ids
    out.feishu_group_id = feishu_ids[0] if feishu_ids else rule.feishu_group_id
    if feishu_ids:
        fg_rows = db.scalars(
            select(FeishuNotificationGroup).where(FeishuNotificationGroup.id.in_(feishu_ids))
        ).all()
        fg_map = {g.id: g.name for g in fg_rows}
        fg_names = [fg_map[gid] for gid in feishu_ids if gid in fg_map]
        out.feishu_group_name = "、".join(fg_names) if fg_names else None
    out.today_ordered_count = get_rule_today_ordered_count(db, rule.id)
    out.total_ordered_count = get_rule_total_ordered_count(db, rule.id)
    out.pending_queue_count = int(
        db.scalar(
            select(func.count())
            .select_from(AutoPackagingQueueItem)
            .where(
                AutoPackagingQueueItem.rule_id == rule.id,
                AutoPackagingQueueItem.status.in_(("pending", "processing")),
            )
        )
        or 0
    )
    out.paused_queue_count = int(
        db.scalar(
            select(func.count())
            .select_from(AutoPackagingQueueItem)
            .where(
                AutoPackagingQueueItem.rule_id == rule.id,
                AutoPackagingQueueItem.status == "paused_balance",
            )
        )
        or 0
    )
    return out


def _validate_rule_payload(
    db: Session, current_user: User, body: AutoPackagingRuleUpsertRequest
) -> list[dict]:
    assert_brand_access(current_user, body.brand_id)
    brand = db.scalar(select(Brand).where(Brand.id == body.brand_id))
    if brand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="所属品牌不存在")

    if body.spu_id is not None:
        spu = db.scalar(select(BrandSpu).where(BrandSpu.id == body.spu_id))
        if spu is None or spu.brand_id != body.brand_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选归属商品不存在或不属于当前品牌",
            )

    clean_acc_ids = list(dict.fromkeys(int(aid) for aid in body.oauth_account_ids))
    accounts = list(
        db.scalars(
            select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id.in_(clean_acc_ids))
        ).all()
    )
    if len(accounts) != len(clean_acc_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="存在无效的磁力金牛账户 ID"
        )
    for acc in accounts:
        if acc.brand_id is not None and acc.brand_id != body.brand_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"账户「{acc.account_name}」不属于当前所选品牌",
            )

    if body.date_mode == "fixed_range":
        if not body.fixed_start_date or not body.fixed_end_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="固定日期模式需填写起止日期"
            )
        try:
            sd = datetime.strptime(body.fixed_start_date.strip(), "%Y-%m-%d")
            ed = datetime.strptime(body.fixed_end_date.strip(), "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="固定日期格式无效，请使用 YYYY-MM-DD",
            ) from exc
        if sd > ed:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="开始日期不能晚于结束日期"
            )
        if (ed - sd).days > 31:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="固定日期范围跨度不能超过 31 天",
            )

    if body.feishu_group_id is not None:
        fg = db.scalar(
            select(FeishuNotificationGroup).where(
                FeishuNotificationGroup.id == body.feishu_group_id
            )
        )
        if fg is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="飞书通知群组不存在"
            )

    serialized_modes: list[dict] = []
    for mode in body.modes_config:
        if mode.yunyeka_goods_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="包装方式必须关联嗨创商品"
            )
        mapping = db.scalar(
            select(YunyekaGoodsMapping).where(
                YunyekaGoodsMapping.goods_id == mode.yunyeka_goods_id
            )
        )
        if mapping is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"嗨创商品配置 {mode.yunyeka_goods_id} 不存在",
            )
        effective_kind = (mode.packaging_kind or mapping.packaging_kind or "text_comment").strip()
        if effective_kind == "image_comment":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="图评下单接口预留中，暂不支持用于自动化包装",
            )
        if mapping.requires_comments:
            allocs = [a.model_dump() for a in (mode.group_allocations or []) if a.count > 0]
            if not allocs and not mode.group_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"「{mapping.display_name}」需至少选择一个评论分组",
                )
            if body.spu_id is not None:
                check_gids = [int(a["group_id"]) for a in allocs] if allocs else [int(mode.group_id)]
                for gid in check_gids:
                    grp = db.scalar(select(CommentGroup).where(CommentGroup.id == gid))
                    if grp is None:
                        raise HTTPException(
                            status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"评论分组 {gid} 不存在",
                        )
                    if grp.brand_id is not None and grp.brand_id != body.brand_id:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"评论分组「{grp.name}」不属于当前所选品牌",
                        )
                    if grp.spu_id is not None and grp.spu_id != body.spu_id:
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail=f"评论分组「{grp.name}」不属于当前所选归属商品",
                        )
            total_qty = (
                sum(int(a["count"]) for a in allocs)
                if allocs
                else int(mode.comment_count or 10)
            )
            try:
                validate_order_quantity(mapping, total_qty)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
        else:
            qty = int(mode.order_num or mode.comment_count or 0)
            try:
                validate_order_quantity(mapping, qty)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc

        serialized_modes.append(
            {
                "yunyeka_goods_id": mapping.goods_id,
                "packaging_kind": effective_kind,
                "goods_display_name": mapping.display_name or mapping.goods_name,
                "group_id": mode.group_id,
                "group_allocations": [a.model_dump() for a in mode.group_allocations]
                if mode.group_allocations
                else None,
                "comment_count": mode.comment_count,
                "order_num": mode.order_num,
            }
        )
    return serialized_modes


@router.get("/rules", response_model=PaginatedResponse[AutoPackagingRuleOut])
def list_auto_rules(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    brand_id: Optional[int] = Query(default=None),
    enabled: Optional[bool] = Query(default=None),
    current_user: User = Depends(require_permissions("automation:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AutoPackagingRuleOut]:
    stmt = select(AutoPackagingRule)
    count_stmt = select(func.count(AutoPackagingRule.id))
    if not can_view_all_materials(current_user):
        stmt = stmt.where(AutoPackagingRule.created_by == current_user.id)
        count_stmt = count_stmt.where(AutoPackagingRule.created_by == current_user.id)
    stmt = apply_brand_scope(stmt, AutoPackagingRule.brand_id, current_user, brand_id, db)
    count_stmt = apply_brand_scope(count_stmt, AutoPackagingRule.brand_id, current_user, brand_id, db)
    if enabled is not None:
        stmt = stmt.where(AutoPackagingRule.enabled.is_(enabled))
        count_stmt = count_stmt.where(AutoPackagingRule.enabled.is_(enabled))

    total = int(db.scalar(count_stmt) or 0)
    rows = list(
        db.scalars(
            stmt.order_by(AutoPackagingRule.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return PaginatedResponse(
        items=[_serialize_rule(db, r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/rules", response_model=AutoPackagingRuleOut, status_code=status.HTTP_201_CREATED)
def create_auto_rule(
    body: AutoPackagingRuleUpsertRequest,
    current_user: User = Depends(require_permissions("automation:create")),
    db: Session = Depends(get_db),
) -> AutoPackagingRuleOut:
    serialized_modes = _validate_rule_payload(db, current_user, body)
    rule = AutoPackagingRule(
        name=body.name.strip(),
        brand_id=body.brand_id,
        spu_id=body.spu_id,
        oauth_account_ids=list(dict.fromkeys(int(aid) for aid in body.oauth_account_ids)),
        include_keywords=[w.strip() for w in body.include_keywords if w.strip()],
        exclude_keywords=[w.strip() for w in body.exclude_keywords if w.strip()],
        date_mode=body.date_mode,
        recent_days=body.recent_days,
        fixed_start_date=body.fixed_start_date if body.date_mode == "fixed_range" else None,
        fixed_end_date=body.fixed_end_date if body.date_mode == "fixed_range" else None,
        metric_date_mode=body.metric_date_mode,
        metric_filters=normalize_metric_filters(body.metric_filters.model_dump(exclude_none=True)),
        metric_sort_by=body.metric_sort_by,
        modes_config=serialized_modes,
        auto_reply_enabled=body.auto_reply_enabled,
        enabled=False,
        interval_minutes=body.interval_minutes,
        max_materials_per_run=body.max_materials_per_run if body.max_materials_per_run is not None else 0,
        max_materials_per_day=body.max_materials_per_day if body.max_materials_per_day is not None else 0,
        min_balance_guard=body.min_balance_guard,
        feishu_group_id=(body.feishu_group_ids[0] if body.feishu_group_ids else body.feishu_group_id),
        feishu_group_ids_json=json.dumps(
            list(dict.fromkeys(([int(x) for x in (body.feishu_group_ids or []) if int(x) > 0] + ([body.feishu_group_id] if body.feishu_group_id else []))))
        ) if (body.feishu_group_ids or body.feishu_group_id) else None,
        created_by=current_user.id,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return _serialize_rule(db, rule)


@router.put("/rules/{rule_id}", response_model=AutoPackagingRuleOut)
def update_auto_rule(
    rule_id: int,
    body: AutoPackagingRuleUpsertRequest,
    current_user: User = Depends(require_permissions("automation:update")),
    db: Session = Depends(get_db),
) -> AutoPackagingRuleOut:
    rule = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rule_id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="自动化规则不存在")
    assert_brand_access(current_user, rule.brand_id)
    assert_owner_access(current_user, rule.created_by)
    serialized_modes = _validate_rule_payload(db, current_user, body)

    rule.name = body.name.strip()
    rule.brand_id = body.brand_id
    rule.spu_id = body.spu_id
    rule.oauth_account_ids = list(dict.fromkeys(int(aid) for aid in body.oauth_account_ids))
    rule.include_keywords = [w.strip() for w in body.include_keywords if w.strip()]
    rule.exclude_keywords = [w.strip() for w in body.exclude_keywords if w.strip()]
    rule.date_mode = body.date_mode
    rule.recent_days = body.recent_days
    rule.fixed_start_date = body.fixed_start_date if body.date_mode == "fixed_range" else None
    rule.fixed_end_date = body.fixed_end_date if body.date_mode == "fixed_range" else None
    rule.metric_date_mode = body.metric_date_mode
    rule.metric_filters = normalize_metric_filters(body.metric_filters.model_dump(exclude_none=True))
    rule.metric_sort_by = body.metric_sort_by
    rule.modes_config = serialized_modes
    rule.auto_reply_enabled = body.auto_reply_enabled
    rule.interval_minutes = body.interval_minutes
    if body.max_materials_per_run is not None:
        rule.max_materials_per_run = body.max_materials_per_run
    if body.max_materials_per_day is not None:
        rule.max_materials_per_day = body.max_materials_per_day
    rule.min_balance_guard = body.min_balance_guard
    merged_fids = list(dict.fromkeys(([int(x) for x in (body.feishu_group_ids or []) if int(x) > 0] + ([body.feishu_group_id] if body.feishu_group_id else []))))
    rule.feishu_group_id = merged_fids[0] if merged_fids else None
    rule.feishu_group_ids_json = json.dumps(merged_fids) if merged_fids else None
    rule.updated_by = current_user.id
    db.commit()
    db.refresh(rule)
    return _serialize_rule(db, rule)


@router.patch("/rules/{rule_id}/toggle", response_model=AutoPackagingRuleOut)
def toggle_auto_rule(
    rule_id: int,
    body: AutoPackagingRuleToggleRequest,
    current_user: User = Depends(require_permissions("automation:update")),
    db: Session = Depends(get_db),
) -> AutoPackagingRuleOut:
    rule = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rule_id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="自动化规则不存在")
    assert_brand_access(current_user, rule.brand_id)
    assert_owner_access(current_user, rule.created_by)

    rule.enabled = body.enabled
    if body.enabled:
        rule.next_run_at = utcnow_naive()
        if rule.last_run_status == "paused_balance":
            rule.last_run_status = "idle"
            rule.last_error = None
    else:
        rule.next_run_at = None
        now = utcnow_naive()
        active_items = list(
            db.scalars(
                select(AutoPackagingQueueItem).where(
                    AutoPackagingQueueItem.rule_id == rule.id,
                    AutoPackagingQueueItem.status.in_(("pending", "paused_balance")),
                )
            ).all()
        )
        for q_item in active_items:
            q_item.status = "cancelled"
            q_item.error_message = "规则已手动停用"
            q_item.processed_at = now
    rule.updated_by = current_user.id
    db.commit()
    db.refresh(rule)
    return _serialize_rule(db, rule)


@router.delete("/rules/{rule_id}", response_model=MessageResponse)
def delete_auto_rule(
    rule_id: int,
    current_user: User = Depends(require_permissions("automation:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    rule = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rule_id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="自动化规则不存在")
    assert_brand_access(current_user, rule.brand_id)
    assert_owner_access(current_user, rule.created_by)
    mark_soft_deleted(rule, current_user.id)
    db.commit()
    return MessageResponse(message="已删除自动化规则")


@router.post("/rules/{rule_id}/dry-run", response_model=AutoPackagingDryRunResponse)
def dry_run_rule(
    rule_id: int,
    current_user: User = Depends(require_permissions("automation:run")),
    db: Session = Depends(get_db),
) -> AutoPackagingDryRunResponse:
    rule = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rule_id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="自动化规则不存在")
    assert_brand_access(current_user, rule.brand_id)
    assert_owner_access(current_user, rule.created_by)
    res = dry_run_auto_rule(db, rule)
    return AutoPackagingDryRunResponse.model_validate(res)


@router.post("/rules/{rule_id}/run-now", response_model=AutoPackagingRunOut)
def run_rule_now(
    rule_id: int,
    current_user: User = Depends(require_permissions("automation:run")),
    db: Session = Depends(get_db),
) -> AutoPackagingRunOut:
    rule = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rule_id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="自动化规则不存在")
    assert_brand_access(current_user, rule.brand_id)
    assert_owner_access(current_user, rule.created_by)
    run_entry = execute_auto_rule(db, rule, trigger_type="manual", async_queue=True)
    return AutoPackagingRunOut.model_validate(run_entry)


@router.get("/rules/{rule_id}/runs", response_model=PaginatedResponse[AutoPackagingRunOut])
def list_rule_runs(
    rule_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(require_permissions("automation:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AutoPackagingRunOut]:
    rule = db.scalar(select(AutoPackagingRule).where(AutoPackagingRule.id == rule_id))
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="自动化规则不存在")
    assert_brand_access(current_user, rule.brand_id)
    assert_owner_access(current_user, rule.created_by)

    total = int(
        db.scalar(select(func.count(AutoPackagingRun.id)).where(AutoPackagingRun.rule_id == rule_id))
        or 0
    )
    rows = list(
        db.scalars(
            select(AutoPackagingRun)
            .where(AutoPackagingRun.rule_id == rule_id)
            .order_by(AutoPackagingRun.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    need_hydrate_ids = [
        r.id
        for r in rows
        if r.trigger_type != "dry_run"
        and (
            not r.details
            or not isinstance(r.details, list)
            or not isinstance(r.details[0], dict)
            or "orders" not in r.details[0]
        )
    ]
    hydrated_details_map: dict[int, list[dict]] = {}
    if need_hydrate_ids:
        q_rows = list(
            db.scalars(
                select(AutoPackagingQueueItem)
                .where(AutoPackagingQueueItem.run_id.in_(need_hydrate_ids))
                .order_by(AutoPackagingQueueItem.sort_order.asc(), AutoPackagingQueueItem.id.asc())
            ).all()
        )
        by_run: dict[int, list[AutoPackagingQueueItem]] = {}
        for qi in q_rows:
            if qi.run_id is not None:
                by_run.setdefault(qi.run_id, []).append(qi)
        for rid, q_list in by_run.items():
            hydrated_details_map[rid], _ = build_run_details_from_queue_items(q_list)

    items_out: list[AutoPackagingRunOut] = []
    for r in rows:
        out = AutoPackagingRunOut.model_validate(r)
        if r.id in hydrated_details_map:
            out.details = hydrated_details_map[r.id]
        items_out.append(out)

    return PaginatedResponse(
        items=items_out,
        total=total,
        page=page,
        page_size=page_size,
    )
