from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    assert_brand_access,
    assert_owner_access,
    can_view_all_materials,
    get_db,
    get_user_brand_ids,
    is_super_admin,
    require_any_permission,
    require_permissions,
    apply_brand_scope,
    is_pure_viewer,
    resolve_list_brand_filter,
)
from app.core.rbac import user_has_permissions
from app.models.auth import User
from app.models.packaging import (
    AutoPackagingRule,
    CommentGroup,
    CommentItem,
    CommentReplyTask,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.packaging import (
    MaterialOrderGroupOut,
    PackagingModeOrderItem,
    PackagingOrderBatchCreateRequest,
    PackagingOrderBatchCreateResponse,
    PackagingOrderBatchFailure,
    PackagingOrderComboCreateRequest,
    PackagingOrderComboCreateResponse,
    PackagingOrderComboFailure,
    PackagingOrderCreateRequest,
    PackagingOrderOut,
    PackagingOrderRetryMatchResponse,
    YunyekaGoodsMappingOut,
    YunyekaGoodsMappingUpsertRequest,
)
from app.services import yunyeka as yunyeka_svc
from app.services.packaging import (
    IMAGE_COMMENT_RESERVED_MSG,
    _normalize_group_allocations,
    _serialize_order_out,
    confirm_refined_order,
    create_packaging_order,
    create_packaging_orders_concurrent,
    infer_requires_comments,
    parse_date_range_utc,
    parse_year_month_utc_range,
    retry_failed_comment_order_match,
    run_async_process_reply_task_by_order_id,
    run_async_tag_material_by_id,
    select_comments,
    select_comments_multi,
    sync_yunyeka_orders,
    validate_order_quantity,
)

router = APIRouter(prefix="/packaging", tags=["packaging"])


@router.get("/yunyeka/info")
def get_yunyeka_info(
    current_user: User = Depends(
        require_any_permission(
            "material:read", "order:read", "order:create", "automation:read", "sys_haichuang:read", "sys_goods:read"
        )
    ),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if is_pure_viewer(current_user):
        return {
            "configured": True,
            "id": "demo_001",
            "userName": "星澜演示账户",
            "userBalance": "1288.00",
            "demo_mode": True,
        }
    try:
        info = yunyeka_svc.get_user_info(db)
        return {
            "configured": True,
            "id": info.get("id"),
            "userName": info.get("userName"),
            "userBalance": info.get("userBalance"),
        }
    except Exception as exc:
        return {
            "configured": False,
            "error": str(exc),
        }


@router.get("/yunyeka/goods")
def get_yunyeka_goods(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    goods_name: Optional[str] = Query(default=None),
    goods_id: Optional[int] = Query(default=None),
    _: User = Depends(
        require_any_permission(
            "material:read", "order:read", "order:create", "automation:read", "sys_haichuang:read", "sys_goods:read"
        )
    ),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        if goods_id is not None and not goods_name:
            detail = yunyeka_svc.get_goods_detail(db, goods_id)
            return {"detail": detail, "list": [detail], "total": 1}
        data = yunyeka_svc.list_goods(
            db, page=page, page_size=page_size, goods_name=goods_name, goods_id=goods_id
        )
        return data
    except yunyeka_svc.YunyekaError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"查询嗨创商品失败: {exc}",
        ) from exc


@router.get("/yunyeka/mappings", response_model=list[YunyekaGoodsMappingOut])
def list_yunyeka_mappings(
    _: User = Depends(
        require_any_permission(
            "material:read", "order:read", "order:create", "automation:read", "sys_haichuang:read", "sys_goods:read"
        )
    ),
    db: Session = Depends(get_db),
) -> list[YunyekaGoodsMappingOut]:
    rows = db.scalars(
        select(YunyekaGoodsMapping).order_by(
            YunyekaGoodsMapping.is_default_crude.desc(), YunyekaGoodsMapping.id.asc()
        )
    ).all()
    return [YunyekaGoodsMappingOut.model_validate(r) for r in rows]


@router.put("/yunyeka/mappings", response_model=YunyekaGoodsMappingOut)
def upsert_yunyeka_mapping(
    body: YunyekaGoodsMappingUpsertRequest,
    current_user: User = Depends(require_any_permission("sys_goods:create", "sys_goods:update")),
    db: Session = Depends(get_db),
) -> YunyekaGoodsMappingOut:
    packaging_kind = (body.packaging_kind or "text_comment").strip()
    if "packaging_kind" in body.model_fields_set and not packaging_kind:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="包装方式不能为空"
        )

    rec = db.scalar(
        select(YunyekaGoodsMapping)
        .execution_options(include_deleted=True)
        .where(YunyekaGoodsMapping.goods_id == body.goods_id)
    )
    required_perm = (
        "sys_goods:update"
        if (rec is not None and rec.deleted_at is None)
        else "sys_goods:create"
    )
    if not user_has_permissions(current_user, (required_perm,)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Missing required permission: {required_perm}",
        )

    # Auto-enrich missing goods metadata from Yunyeka detail API if needed
    goods_detail: dict[str, Any] = {}
    if body.goods_name is None or body.goods_min_num is None or body.raw_params is None:
        try:
            goods_detail = yunyeka_svc.get_goods_detail(db, body.goods_id)
        except Exception:
            goods_detail = {}

    goods_name = body.goods_name or str(
        goods_detail.get("goodsName") or f"商品 #{body.goods_id}"
    )

    if "display_name" in body.model_fields_set:
        cleaned_display = (body.display_name or "").strip()
        if not cleaned_display:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="商品备注昵称不能为空"
            )
        display_name = cleaned_display[:200]
    else:
        display_name = (rec.display_name if rec and rec.display_name else goods_name)[:200]

    goods_type = (
        body.goods_type
        if body.goods_type is not None
        else int(goods_detail.get("goodsType") or 0)
    )
    goods_price = (
        body.goods_price
        if body.goods_price is not None
        else Decimal(str(goods_detail.get("goodsPrice") or "0"))
    )
    goods_min_num = (
        body.goods_min_num
        if body.goods_min_num is not None
        else int(goods_detail.get("goodsMinNum") or 1)
    )
    goods_max_num = (
        body.goods_max_num
        if body.goods_max_num is not None
        else int(goods_detail.get("goodsMaxNum") or 1000)
    )
    goods_beishu = (
        body.goods_beishu
        if body.goods_beishu is not None
        else max(1, int(goods_detail.get("goodsBeiShu") or 1))
    )
    goods_refund = (
        body.goods_refund
        if body.goods_refund is not None
        else int(goods_detail.get("goodsRefund") or 0)
    )
    goods_cfxd = (
        body.goods_cfxd
        if body.goods_cfxd is not None
        else int(goods_detail.get("goodsCfxd") or 1)
    )
    raw_params = (
        body.raw_params
        if body.raw_params is not None
        else (goods_detail.get("params") or [])
    )
    field_mapping_dict = {k: v.model_dump() for k, v in body.field_mapping.items()}
    requires_comments = (
        bool(body.requires_comments)
        if body.requires_comments is not None
        else infer_requires_comments(packaging_kind, field_mapping_dict, raw_params)
    )

    if body.is_default_crude:
        others = db.scalars(
            select(YunyekaGoodsMapping).where(
                YunyekaGoodsMapping.goods_id != body.goods_id
            )
        ).all()
        for o in others:
            o.is_default_crude = False

    if rec is None:
        rec = YunyekaGoodsMapping(
            goods_id=body.goods_id,
            goods_name=goods_name,
            display_name=display_name,
            packaging_kind=packaging_kind,
            requires_comments=requires_comments,
            goods_type=goods_type,
            goods_price=goods_price,
            goods_min_num=goods_min_num,
            goods_max_num=goods_max_num,
            goods_beishu=goods_beishu,
            goods_refund=goods_refund,
            goods_cfxd=goods_cfxd,
            raw_params=raw_params,
            field_mapping=field_mapping_dict,
            is_default_crude=body.is_default_crude,
            created_by=current_user.id,
            updated_by=current_user.id,
        )
        db.add(rec)
    else:
        if rec.deleted_at is not None:
            rec.deleted_at = None
            rec.deleted_by = None
            rec.created_by = current_user.id
        rec.goods_name = goods_name
        rec.display_name = display_name
        rec.packaging_kind = packaging_kind
        rec.requires_comments = requires_comments
        rec.goods_type = goods_type
        rec.goods_price = goods_price
        rec.goods_min_num = goods_min_num
        rec.goods_max_num = goods_max_num
        rec.goods_beishu = goods_beishu
        rec.goods_refund = goods_refund
        rec.goods_cfxd = goods_cfxd
        rec.raw_params = raw_params
        rec.field_mapping = field_mapping_dict
        rec.is_default_crude = body.is_default_crude
        rec.updated_by = current_user.id

    db.commit()
    db.refresh(rec)
    return YunyekaGoodsMappingOut.model_validate(rec)


@router.delete("/yunyeka/mappings/{goods_id}", response_model=MessageResponse)
def delete_yunyeka_mapping(
    goods_id: int,
    current_user: User = Depends(require_permissions("sys_goods:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    from app.models.base import mark_soft_deleted

    rec = db.scalar(
        select(YunyekaGoodsMapping).where(YunyekaGoodsMapping.goods_id == goods_id)
    )
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应的嗨创商品配置"
        )
    mark_soft_deleted(rec, current_user.id)
    db.commit()
    return MessageResponse(message="已删除嗨创商品配置")


def _attach_auto_rule_names(
    db: Session, orders_out: list[PackagingOrderOut]
) -> list[PackagingOrderOut]:
    rule_ids = list({int(o.auto_rule_id) for o in orders_out if o.auto_rule_id is not None})
    if not rule_ids:
        return orders_out
    rows = db.execute(
        select(AutoPackagingRule.id, AutoPackagingRule.name).where(
            AutoPackagingRule.id.in_(rule_ids)
        )
    ).all()
    name_map = {int(rid): rname for rid, rname in rows}
    for o in orders_out:
        if o.auto_rule_id is not None:
            o.auto_rule_name = name_map.get(int(o.auto_rule_id))
    return orders_out


@router.get("/orders", response_model=PaginatedResponse[PackagingOrderOut])
def list_packaging_orders(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    material_id: Optional[int] = Query(default=None),
    photo_id: Optional[str] = Query(default=None),
    brand_id: Optional[int] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    package_type: Optional[str] = Query(default=None),
    packaging_kind: Optional[str] = Query(default=None),
    order_source: Optional[str] = Query(default=None),
    order_month: Optional[str] = Query(default=None),
    order_start_date: Optional[str] = Query(default=None),
    order_end_date: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    search_field: Optional[str] = Query(default="all"),
    current_user: User = Depends(require_permissions("order:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PackagingOrderOut]:
    stmt = select(PackagingOrder).options(
        selectinload(PackagingOrder.material),
        selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
    )
    count_stmt = select(func.count(PackagingOrder.id))

    if not can_view_all_materials(current_user):
        stmt = stmt.where(PackagingOrder.created_by == current_user.id)
        count_stmt = count_stmt.where(PackagingOrder.created_by == current_user.id)
    stmt = apply_brand_scope(stmt, PackagingOrder.brand_id, current_user, brand_id, db)
    count_stmt = apply_brand_scope(count_stmt, PackagingOrder.brand_id, current_user, brand_id, db)
    if material_id is not None:
        stmt = stmt.where(PackagingOrder.material_id == material_id)
        count_stmt = count_stmt.where(PackagingOrder.material_id == material_id)
    if photo_id:
        stmt = stmt.where(PackagingOrder.photo_id == photo_id.strip())
        count_stmt = count_stmt.where(PackagingOrder.photo_id == photo_id.strip())
    if status_filter:
        stmt = stmt.where(PackagingOrder.status == status_filter)
        count_stmt = count_stmt.where(PackagingOrder.status == status_filter)
    if package_type:
        stmt = stmt.where(PackagingOrder.package_type == package_type)
        count_stmt = count_stmt.where(PackagingOrder.package_type == package_type)
    if packaging_kind and packaging_kind.strip():
        kind_val = packaging_kind.strip()
        stmt = stmt.where(PackagingOrder.packaging_kind == kind_val)
        count_stmt = count_stmt.where(PackagingOrder.packaging_kind == kind_val)
    if order_source == "auto":
        stmt = stmt.where(PackagingOrder.auto_rule_id.is_not(None))
        count_stmt = count_stmt.where(PackagingOrder.auto_rule_id.is_not(None))
    elif order_source == "manual":
        stmt = stmt.where(PackagingOrder.auto_rule_id.is_(None))
        count_stmt = count_stmt.where(PackagingOrder.auto_rule_id.is_(None))
    if order_month and order_month.strip():
        try:
            start_utc, end_utc = parse_year_month_utc_range(order_month)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        stmt = stmt.where(
            PackagingOrder.created_at >= start_utc,
            PackagingOrder.created_at < end_utc,
        )
        count_stmt = count_stmt.where(
            PackagingOrder.created_at >= start_utc,
            PackagingOrder.created_at < end_utc,
        )
    if (order_start_date and order_start_date.strip()) or (
        order_end_date and order_end_date.strip()
    ):
        try:
            start_utc, end_utc = parse_date_range_utc(order_start_date, order_end_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        if start_utc is not None:
            stmt = stmt.where(PackagingOrder.created_at >= start_utc)
            count_stmt = count_stmt.where(PackagingOrder.created_at >= start_utc)
        if end_utc is not None:
            stmt = stmt.where(PackagingOrder.created_at < end_utc)
            count_stmt = count_stmt.where(PackagingOrder.created_at < end_utc)
    if search and search.strip():
        q = search.strip()
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        prefix_pattern = f"{escaped}%"
        sf = (search_field or "all").strip()
        if sf == "photo_id":
            search_cond = PackagingOrder.photo_id.ilike(prefix_pattern, escape="\\")
            stmt = stmt.where(search_cond)
            count_stmt = count_stmt.where(search_cond)
        elif sf == "photo_name":
            search_cond = Material.photo_name.ilike(pattern, escape="\\")
            stmt = stmt.outerjoin(Material, PackagingOrder.material_id == Material.id).where(
                search_cond
            )
            count_stmt = count_stmt.outerjoin(
                Material, PackagingOrder.material_id == Material.id
            ).where(search_cond)
        elif sf == "order_no":
            search_cond = or_(
                PackagingOrder.yunyeka_order_id.ilike(pattern, escape="\\"),
                PackagingOrder.customer_sn.ilike(pattern, escape="\\"),
            )
            stmt = stmt.where(search_cond)
            count_stmt = count_stmt.where(search_cond)
        else:
            search_cond = or_(
                PackagingOrder.photo_id.ilike(pattern, escape="\\"),
                Material.photo_name.ilike(pattern, escape="\\"),
                PackagingOrder.yunyeka_order_id.ilike(pattern, escape="\\"),
                PackagingOrder.customer_sn.ilike(pattern, escape="\\"),
            )
            stmt = stmt.outerjoin(Material, PackagingOrder.material_id == Material.id).where(
                search_cond
            )
            count_stmt = count_stmt.outerjoin(
                Material, PackagingOrder.material_id == Material.id
            ).where(search_cond)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(PackagingOrder.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items_out = _attach_auto_rule_names(db, [_serialize_order_out(o) for o in rows])
    return PaginatedResponse(
        items=items_out,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/orders/grouped", response_model=PaginatedResponse[MaterialOrderGroupOut])
def list_grouped_packaging_orders(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    brand_id: Optional[int] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    package_type: Optional[str] = Query(default=None),
    packaging_kind: Optional[str] = Query(default=None),
    order_source: Optional[str] = Query(default=None),
    order_month: Optional[str] = Query(default=None),
    order_start_date: Optional[str] = Query(default=None),
    order_end_date: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    search_field: Optional[str] = Query(default="all"),
    current_user: User = Depends(require_permissions("order:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[MaterialOrderGroupOut]:
    filters = []
    if not can_view_all_materials(current_user):
        filters.append(PackagingOrder.created_by == current_user.id)
    if status_filter:
        filters.append(PackagingOrder.status == status_filter)
    if package_type:
        filters.append(PackagingOrder.package_type == package_type)
    if packaging_kind and packaging_kind.strip():
        filters.append(PackagingOrder.packaging_kind == packaging_kind.strip())
    if order_source == "auto":
        filters.append(PackagingOrder.auto_rule_id.is_not(None))
    elif order_source == "manual":
        filters.append(PackagingOrder.auto_rule_id.is_(None))
    if order_month and order_month.strip():
        try:
            start_utc, end_utc = parse_year_month_utc_range(order_month)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        filters.append(PackagingOrder.created_at >= start_utc)
        filters.append(PackagingOrder.created_at < end_utc)
    if (order_start_date and order_start_date.strip()) or (
        order_end_date and order_end_date.strip()
    ):
        try:
            start_utc, end_utc = parse_date_range_utc(order_start_date, order_end_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        if start_utc is not None:
            filters.append(PackagingOrder.created_at >= start_utc)
        if end_utc is not None:
            filters.append(PackagingOrder.created_at < end_utc)

    join_material = False
    if search and search.strip():
        q = search.strip()
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        prefix_pattern = f"{escaped}%"
        sf = (search_field or "all").strip()
        if sf == "photo_id":
            filters.append(PackagingOrder.photo_id.ilike(prefix_pattern, escape="\\"))
        elif sf == "photo_name":
            join_material = True
            filters.append(Material.photo_name.ilike(pattern, escape="\\"))
        elif sf == "order_no":
            filters.append(
                or_(
                    PackagingOrder.yunyeka_order_id.ilike(pattern, escape="\\"),
                    PackagingOrder.customer_sn.ilike(pattern, escape="\\"),
                )
            )
        else:
            join_material = True
            filters.append(
                or_(
                    PackagingOrder.photo_id.ilike(pattern, escape="\\"),
                    Material.photo_name.ilike(pattern, escape="\\"),
                    PackagingOrder.yunyeka_order_id.ilike(pattern, escape="\\"),
                    PackagingOrder.customer_sn.ilike(pattern, escape="\\"),
                )
            )

    grp_stmt = select(
        PackagingOrder.material_id,
        func.max(PackagingOrder.created_at).label("latest_at"),
    )
    if join_material:
        grp_stmt = grp_stmt.outerjoin(Material, PackagingOrder.material_id == Material.id)
    for cond in filters:
        grp_stmt = grp_stmt.where(cond)
    grp_stmt = apply_brand_scope(grp_stmt, PackagingOrder.brand_id, current_user, brand_id, db)
    grp_stmt = grp_stmt.group_by(PackagingOrder.material_id)

    subq = grp_stmt.subquery()
    total = int(db.scalar(select(func.count()).select_from(subq)) or 0)
    if total == 0:
        return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)

    paged_mats = db.execute(
        select(subq.c.material_id, subq.c.latest_at)
        .order_by(subq.c.latest_at.desc(), subq.c.material_id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    mat_ids = [int(r[0]) for r in paged_mats]
    latest_map = {int(r[0]): r[1] for r in paged_mats}

    # Fetch all orders for these paged materials in ONE query (respecting active status/kind/search filters)
    ord_stmt = (
        select(PackagingOrder)
        .options(
            selectinload(PackagingOrder.material),
            selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
        )
        .where(PackagingOrder.material_id.in_(mat_ids))
    )
    if join_material:
        ord_stmt = ord_stmt.outerjoin(Material, PackagingOrder.material_id == Material.id)
    for cond in filters:
        ord_stmt = ord_stmt.where(cond)
    ord_stmt = apply_brand_scope(ord_stmt, PackagingOrder.brand_id, current_user, brand_id, db)
    ord_rows = list(db.scalars(ord_stmt.order_by(PackagingOrder.id.desc())).all())

    orders_by_mat: dict[int, list[PackagingOrder]] = {}
    for o in ord_rows:
        orders_by_mat.setdefault(o.material_id, []).append(o)

    out_groups: list[MaterialOrderGroupOut] = []
    for mid in mat_ids:
        mat_orders = orders_by_mat.get(mid, [])
        if not mat_orders:
            continue
        mat = mat_orders[0].material
        kind_totals: dict[str, int] = {}
        succ = 0
        proc = 0
        fail = 0
        for o in mat_orders:
            if o.status == "completed":
                succ += 1
            elif o.status in ("pending", "processing", "waiting_manual", "refunding"):
                proc += 1
            elif o.status in ("failed", "abnormal"):
                fail += 1
            if o.status not in ("failed", "refunded"):
                k = (o.packaging_kind or "text_comment").strip() or "text_comment"
                kind_totals[k] = kind_totals.get(k, 0) + int(o.order_num or 0)

        out_groups.append(
            MaterialOrderGroupOut(
                material_id=mid,
                photo_id=mat.photo_id if mat else mat_orders[0].photo_id,
                photo_name=mat.photo_name if mat else None,
                brand_name=mat.brand_name if mat else None,
                oauth_account_name=mat.oauth_account_name if mat else None,
                short_url=mat.short_url if mat else mat_orders[0].short_url_snapshot,
                cover_url=mat.cover_url if mat else None,
                video_url=mat.video_url if mat else None,
                rename_status=mat.rename_status if mat else "none",
                rename_tier_used=mat.rename_tier_used if mat else None,
                rename_error=mat.rename_error if mat else None,
                total_orders=len(mat_orders),
                success_count=succ,
                processing_count=proc,
                failed_count=fail,
                packaging_kind_totals=kind_totals,
                latest_order_at=latest_map.get(mid) or mat_orders[0].created_at,
                orders=[_serialize_order_out(o) for o in mat_orders],
            )
        )

    all_child_orders = [o for grp in out_groups for o in grp.orders]
    _attach_auto_rule_names(db, all_child_orders)

    return PaginatedResponse(
        items=out_groups,
        total=total,
        page=page,
        page_size=page_size,
    )


def _resolve_mapping_for_mode(
    db: Session, yunyeka_goods_id: int | None
) -> YunyekaGoodsMapping:
    if yunyeka_goods_id is not None:
        mapping = db.scalar(
            select(YunyekaGoodsMapping).where(
                YunyekaGoodsMapping.goods_id == yunyeka_goods_id
            )
        )
    else:
        mapping = db.scalar(
            select(YunyekaGoodsMapping).where(
                YunyekaGoodsMapping.is_default_crude.is_(True)
            )
        )
        if mapping is None:
            mapping = db.scalar(
                select(YunyekaGoodsMapping).order_by(YunyekaGoodsMapping.id.asc())
            )
    if mapping is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应的嗨创商品配置"
        )
    return mapping


def _validate_mode_groups(
    db: Session,
    current_user: User,
    mode: PackagingModeOrderItem,
    *,
    material: Material | None = None,
) -> tuple[list[tuple[CommentGroup, int]], bool]:
    raw_allocs = [a.model_dump() for a in mode.group_allocations] if mode.group_allocations else None
    normalized = _normalize_group_allocations(raw_allocs)
    has_explicit_allocs = bool(normalized)
    if not normalized:
        if mode.group_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="请选择评论分组"
            )
        normalized = [(int(mode.group_id), int(mode.comment_count or 10))]

    resolved: list[tuple[CommentGroup, int]] = []
    for gid, req_cnt in normalized:
        group = db.scalar(select(CommentGroup).where(CommentGroup.id == gid))
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
            )
        assert_brand_access(current_user, group.brand_id)
        if group.package_type != "crude":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"所选评论分组类型为 {group.package_type}，与下单类型 crude 不一致",
            )
        if (
            material is not None
            and material.brand_id is not None
            and group.brand_id is not None
            and material.brand_id != group.brand_id
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选评论分组所属品牌与素材所属品牌不一致",
            )
        if material is not None and group.spu_id is not None:
            if material.spu_id is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"评论分组「{group.name}」已绑定指定商品，当前素材尚未绑定商品，请先在素材台账设置归属商品或改选通用分组",
                )
            if material.spu_id != group.spu_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="所选评论分组所属商品与素材所属商品不一致",
                )
        resolved.append((group, req_cnt))
    return resolved, has_explicit_allocs


def _schedule_async_tag_materials(
    db: Session,
    background_tasks: BackgroundTasks,
    materials: list[Material],
) -> None:
    """Mark materials as pending tagging immediately and queue background tagging once per material."""
    seen_ids: set[int] = set()
    dirty = False
    for mat in materials:
        if mat.id in seen_ids:
            continue
        seen_ids.add(mat.id)
        if mat.rename_status == "success":
            continue
        if any(str(t).strip() == "已包装" for t in (mat.photo_tag or []) if t is not None):
            mat.rename_status = "success"
            mat.rename_error = None
            dirty = True
            continue
        if mat.rename_status != "pending":
            mat.rename_status = "pending"
            mat.rename_error = None
            dirty = True
        background_tasks.add_task(run_async_tag_material_by_id, mat.id)
    if dirty:
        db.commit()


def _validate_selected_comment_ids_for_groups(
    db: Session,
    selected_comment_ids: list[int],
    allowed_group_ids: set[int],
) -> None:
    if not selected_comment_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="所选评论条目不能为空"
        )
    id_order = [int(cid) for cid in selected_comment_ids]
    unique_ids = set(id_order)
    if len(id_order) != len(unique_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="存在重复的评论 ID"
        )
    found_ids = set(
        db.scalars(
            select(CommentItem.id).where(
                CommentItem.id.in_(unique_ids),
                CommentItem.group_id.in_(allowed_group_ids),
                CommentItem.is_active.is_(True),
            )
        ).all()
    )
    missing_or_invalid = [cid for cid in id_order if cid not in found_ids]
    if missing_or_invalid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"存在无效、已停用或非当前分组的评论 ID: {missing_or_invalid}",
        )


@router.post("/orders/combo", response_model=PackagingOrderComboCreateResponse)
def combo_submit_packaging_orders(
    body: PackagingOrderComboCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> PackagingOrderComboCreateResponse:
    material: Material | None = None
    if body.material_id is not None:
        material = db.scalar(select(Material).where(Material.id == body.material_id))
    elif body.photo_id:
        material = db.scalar(
            select(Material).where(Material.photo_id == body.photo_id.strip())
        )
    if material is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="素材记录不存在"
        )
    assert_brand_access(current_user, material.brand_id)
    assert_owner_access(current_user, material.created_by)
    if not material.short_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该素材尚未获取快手短链，请先查询或刷新短链",
        )

    # Pre-validate ALL modes before dispatching any Yunyeka order
    prepared: list[dict[str, Any]] = []
    for mode in body.modes:
        req_kind = (mode.packaging_kind or "").strip() or None
        if req_kind == "image_comment":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=IMAGE_COMMENT_RESERVED_MSG,
            )

        mapping = _resolve_mapping_for_mode(db, mode.yunyeka_goods_id)
        if mapping.packaging_kind == "image_comment":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=IMAGE_COMMENT_RESERVED_MSG,
            )

        effective_kind = req_kind or mapping.packaging_kind or "text_comment"
        if effective_kind == "image_comment":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=IMAGE_COMMENT_RESERVED_MSG,
            )

        if mapping.requires_comments:
            resolved_groups, has_explicit_allocs = _validate_mode_groups(
                db, current_user, mode, material=material
            )
            allowed_gids = {g.id for g, _ in resolved_groups}
            if mode.selected_comment_ids is not None:
                _validate_selected_comment_ids_for_groups(
                    db, mode.selected_comment_ids, allowed_gids
                )
                prepicked_ids = [int(cid) for cid in mode.selected_comment_ids]
            else:
                if has_explicit_allocs:
                    picked = select_comments_multi(
                        db, allocations=resolved_groups, material_id=material.id
                    )
                else:
                    picked = select_comments(
                        db,
                        group_id=resolved_groups[0][0].id,
                        material_id=material.id,
                        count=mode.comment_count or 10,
                    )
                picked_items = list(picked["items"])
                if not picked_items:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="所选评论分组暂无可用启用评论",
                    )
                prepicked_ids = [c.id for c in picked_items]

            try:
                validate_order_quantity(mapping, len(prepicked_ids))
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc

            prepared.append(
                {
                    "mapping": mapping,
                    "effective_kind": effective_kind,
                    "group_id": mode.group_id if not has_explicit_allocs else None,
                    "group_allocations": (
                        [a.model_dump() for a in mode.group_allocations]
                        if mode.group_allocations
                        else None
                    ),
                    "comment_count": len(prepicked_ids),
                    "selected_comment_ids": prepicked_ids,
                    "order_num": None,
                }
            )
        else:
            raw_num = mode.order_num if mode.order_num is not None else mode.comment_count
            if raw_num is None or int(raw_num) < 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="请输入有效的下单数量"
                )
            resolved_num = int(raw_num)
            try:
                validate_order_quantity(mapping, resolved_num)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc

            prepared.append(
                {
                    "mapping": mapping,
                    "effective_kind": effective_kind,
                    "group_id": None,
                    "group_allocations": None,
                    "comment_count": None,
                    "selected_comment_ids": None,
                    "order_num": resolved_num,
                }
            )

    specs = [
        {
            "material_id": material.id,
            "photo_id": material.photo_id,
            "package_type": "crude",
            "packaging_kind": item["effective_kind"],
            "group_id": item["group_id"],
            "group_allocations": item["group_allocations"],
            "comment_count": item["comment_count"],
            "selected_comment_ids": item["selected_comment_ids"],
            "yunyeka_goods_id": item["mapping"].goods_id,
            "order_num": item["order_num"],
            "explicit_packaging_kind": True,
            "auto_tag": False,
            "auto_reply_enabled": body.auto_reply_enabled,
            "user_id": current_user.id,
        }
        for item in prepared
    ]
    batch_outcomes = create_packaging_orders_concurrent(db, specs)

    created: list[PackagingOrderOut] = []
    failed: list[PackagingOrderComboFailure] = []
    for item, (order, err) in zip(prepared, batch_outcomes):
        mapping = item["mapping"]
        effective_kind = item["effective_kind"]
        if order is None:
            failed.append(
                PackagingOrderComboFailure(
                    yunyeka_goods_id=mapping.goods_id,
                    packaging_kind=effective_kind,
                    goods_display_name=mapping.display_name,
                    error=err or "下单失败",
                )
            )
        elif order.status == "failed":
            failed.append(
                PackagingOrderComboFailure(
                    yunyeka_goods_id=mapping.goods_id,
                    packaging_kind=effective_kind,
                    goods_display_name=mapping.display_name,
                    error=order.error_message or "嗨创下单失败",
                )
            )
        else:
            created.append(_serialize_order_out(order))

    if created:
        _schedule_async_tag_materials(db, background_tasks, [material])

    return PackagingOrderComboCreateResponse(
        created=created,
        failed=failed,
        total_requested=len(prepared),
        created_count=len(created),
        failed_count=len(failed),
    )


@router.post("/orders/batch", response_model=PackagingOrderBatchCreateResponse)
def batch_submit_packaging_orders(
    body: PackagingOrderBatchCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> PackagingOrderBatchCreateResponse:
    clean_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw in body.photo_ids:
        pid = str(raw).strip()
        if pid and pid not in seen_ids:
            seen_ids.add(pid)
            clean_ids.append(pid)
    if not clean_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="photo_ids 不能为空"
        )

    # Branch 1: v2 multi-mode batch
    if body.modes is not None:
        if len(body.modes) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择一种包装方式"
            )

        prepared_modes: list[dict[str, Any]] = []
        for mode in body.modes:
            req_kind = (mode.packaging_kind or "").strip() or None
            if req_kind == "image_comment":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=IMAGE_COMMENT_RESERVED_MSG,
                )
            mapping = _resolve_mapping_for_mode(db, mode.yunyeka_goods_id)
            if mapping.packaging_kind == "image_comment":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=IMAGE_COMMENT_RESERVED_MSG,
                )
            effective_kind = req_kind or mapping.packaging_kind or "text_comment"
            if effective_kind == "image_comment":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=IMAGE_COMMENT_RESERVED_MSG,
                )

            if mapping.requires_comments:
                resolved_groups, has_explicit_allocs = _validate_mode_groups(
                    db, current_user, mode, material=None
                )
                allowed_gids = {g.id for g, _ in resolved_groups}
                if mode.per_material_selected_comment_ids is not None:
                    for pid_key, cids in mode.per_material_selected_comment_ids.items():
                        if pid_key not in seen_ids:
                            continue
                        _validate_selected_comment_ids_for_groups(
                            db, cids, allowed_gids
                        )
                        try:
                            validate_order_quantity(mapping, len(cids))
                        except ValueError as exc:
                            raise HTTPException(
                                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                            ) from exc

                if mode.selected_comment_ids is not None:
                    _validate_selected_comment_ids_for_groups(
                        db, mode.selected_comment_ids, allowed_gids
                    )
                    pickable_total = len(mode.selected_comment_ids)
                else:
                    pickable_total = 0
                    for g, req_cnt in resolved_groups:
                        avail = int(
                            db.scalar(
                                select(func.count(CommentItem.id)).where(
                                    CommentItem.group_id == g.id,
                                    CommentItem.is_active.is_(True),
                                )
                            )
                            or 0
                        )
                        pickable_total += min(req_cnt, avail)

                if pickable_total <= 0:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="所选评论分组暂无可用启用评论",
                    )
                try:
                    validate_order_quantity(mapping, pickable_total)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                    ) from exc

                prepared_modes.append(
                    {
                        "mapping": mapping,
                        "effective_kind": effective_kind,
                        "group_id": mode.group_id if not has_explicit_allocs else None,
                        "group_allocations": (
                            [a.model_dump() for a in mode.group_allocations]
                            if mode.group_allocations
                            else None
                        ),
                        "comment_count": mode.comment_count,
                        "selected_comment_ids": mode.selected_comment_ids,
                        "per_material_selected_comment_ids": mode.per_material_selected_comment_ids,
                        "order_num": None,
                    }
                )
            else:
                raw_num = mode.order_num if mode.order_num is not None else mode.comment_count
                if raw_num is None or int(raw_num) < 1:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="请输入有效的下单数量",
                    )
                resolved_num = int(raw_num)
                try:
                    validate_order_quantity(mapping, resolved_num)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                    ) from exc

                prepared_modes.append(
                    {
                        "mapping": mapping,
                        "effective_kind": effective_kind,
                        "group_id": None,
                        "group_allocations": None,
                        "comment_count": None,
                        "selected_comment_ids": None,
                        "order_num": resolved_num,
                    }
                )

        created_v2: list[PackagingOrderOut] = []
        failed_v2: list[PackagingOrderBatchFailure] = []
        dispatch_entries: list[tuple[Material, str, Any, str, dict[str, Any]]] = []
        materials_by_pid = {
            m.photo_id: m
            for m in db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all()
        }

        for pid in clean_ids:
            material = materials_by_pid.get(pid)
            if material is None:
                for prep in prepared_modes:
                    failed_v2.append(
                        PackagingOrderBatchFailure(
                            photo_id=pid,
                            error="素材记录不存在",
                            yunyeka_goods_id=prep["mapping"].goods_id,
                            packaging_kind=prep["effective_kind"],
                        )
                    )
                continue
            try:
                assert_brand_access(current_user, material.brand_id)
                assert_owner_access(current_user, material.created_by)
            except HTTPException as exc:
                for prep in prepared_modes:
                    failed_v2.append(
                        PackagingOrderBatchFailure(
                            photo_id=pid,
                            error=str(exc.detail),
                            yunyeka_goods_id=prep["mapping"].goods_id,
                            packaging_kind=prep["effective_kind"],
                        )
                    )
                continue

            for prep in prepared_modes:
                mapping = prep["mapping"]
                effective_kind = prep["effective_kind"]
                per_mat_map = prep.get("per_material_selected_comment_ids")
                mat_selected_ids = (
                    per_mat_map.get(pid)
                    if isinstance(per_mat_map, dict) and pid in per_mat_map
                    else prep["selected_comment_ids"]
                )
                dispatch_entries.append(
                    (
                        material,
                        pid,
                        mapping,
                        effective_kind,
                        {
                            "material_id": material.id,
                            "photo_id": pid,
                            "package_type": "crude",
                            "packaging_kind": effective_kind,
                            "group_id": prep["group_id"],
                            "group_allocations": prep["group_allocations"],
                            "comment_count": prep["comment_count"],
                            "selected_comment_ids": mat_selected_ids,
                            "yunyeka_goods_id": mapping.goods_id,
                            "order_num": prep["order_num"],
                            "explicit_packaging_kind": True,
                            "auto_tag": False,
                            "auto_reply_enabled": body.auto_reply_enabled,
                            "user_id": current_user.id,
                        },
                    )
                )

        if dispatch_entries:
            batch_outcomes = create_packaging_orders_concurrent(
                db, [entry[4] for entry in dispatch_entries]
            )
            tagged_mats: list[Material] = []
            for (material, pid, mapping, effective_kind, _), (order, err) in zip(
                dispatch_entries, batch_outcomes
            ):
                if order is None:
                    failed_v2.append(
                        PackagingOrderBatchFailure(
                            photo_id=pid,
                            error=err or "下单失败",
                            yunyeka_goods_id=mapping.goods_id,
                            packaging_kind=effective_kind,
                        )
                    )
                elif order.status == "failed":
                    failed_v2.append(
                        PackagingOrderBatchFailure(
                            photo_id=pid,
                            error=order.error_message or "嗨创下单失败",
                            yunyeka_goods_id=mapping.goods_id,
                            packaging_kind=effective_kind,
                        )
                    )
                else:
                    tagged_mats.append(material)
                    created_v2.append(_serialize_order_out(order))
            if tagged_mats:
                _schedule_async_tag_materials(db, background_tasks, tagged_mats)

        return PackagingOrderBatchCreateResponse(
            created=created_v2,
            failed=failed_v2,
            total_requested=len(clean_ids) * len(prepared_modes),
            created_count=len(created_v2),
            failed_count=len(failed_v2),
        )

    # Branch 2: legacy single-mode batch
    if body.package_type is None or body.group_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="缺少 package_type 或 group_id",
        )

    group = db.scalar(select(CommentGroup).where(CommentGroup.id == body.group_id))
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
        )
    assert_brand_access(current_user, group.brand_id)
    if group.package_type != body.package_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"所选评论分组类型为 {group.package_type}，与下单类型 {body.package_type} 不一致",
        )

    created: list[PackagingOrderOut] = []
    failed: list[PackagingOrderBatchFailure] = []
    legacy_entries: list[tuple[Material, str, dict[str, Any]]] = []
    legacy_materials_by_pid = {
        m.photo_id: m
        for m in db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all()
    }
    for pid in clean_ids:
        material = legacy_materials_by_pid.get(pid)
        if material is None:
            failed.append(PackagingOrderBatchFailure(photo_id=pid, error="素材记录不存在"))
            continue
        try:
            assert_brand_access(current_user, material.brand_id)
            assert_owner_access(current_user, material.created_by)
        except HTTPException as exc:
            failed.append(
                PackagingOrderBatchFailure(photo_id=pid, error=str(exc.detail))
            )
            continue

        legacy_entries.append(
            (
                material,
                pid,
                {
                    "material_id": material.id,
                    "photo_id": pid,
                    "package_type": body.package_type,
                    "group_id": body.group_id,
                    "comment_count": body.comment_count or 10,
                    "selected_comment_ids": None,
                    "yunyeka_goods_id": body.yunyeka_goods_id,
                    "auto_tag": False,
                    "auto_reply_enabled": body.auto_reply_enabled,
                    "user_id": current_user.id,
                },
            )
        )

    if legacy_entries:
        legacy_outcomes = create_packaging_orders_concurrent(
            db, [entry[2] for entry in legacy_entries]
        )
        tagged_legacy_mats: list[Material] = []
        for (material, pid, _), (order, err) in zip(legacy_entries, legacy_outcomes):
            if order is None:
                failed.append(
                    PackagingOrderBatchFailure(photo_id=pid, error=err or "下单失败")
                )
            elif order.status == "failed":
                failed.append(
                    PackagingOrderBatchFailure(
                        photo_id=pid,
                        error=order.error_message or "嗨创下单失败",
                    )
                )
            else:
                created.append(_serialize_order_out(order))
                tagged_legacy_mats.append(material)
        if tagged_legacy_mats:
            _schedule_async_tag_materials(db, background_tasks, tagged_legacy_mats)

    return PackagingOrderBatchCreateResponse(
        created=created,
        failed=failed,
        total_requested=len(clean_ids),
        created_count=len(created),
        failed_count=len(failed),
    )


@router.post(
    "/orders", response_model=PackagingOrderOut, status_code=status.HTTP_201_CREATED
)
def submit_packaging_order(
    body: PackagingOrderCreateRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> PackagingOrderOut:
    material: Material | None = None
    if body.material_id is not None:
        material = db.scalar(select(Material).where(Material.id == body.material_id))
    elif body.photo_id:
        material = db.scalar(
            select(Material).where(Material.photo_id == body.photo_id.strip())
        )
    if material is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="素材记录不存在"
        )
    assert_brand_access(current_user, material.brand_id)
    assert_owner_access(current_user, material.created_by)

    explicit_packaging_kind = "packaging_kind" in body.model_fields_set
    req_kind = (body.packaging_kind or "").strip() or None
    if explicit_packaging_kind and req_kind == "image_comment":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=IMAGE_COMMENT_RESERVED_MSG,
        )

    # Validate groups up front when provided (and check brand access + compatibility)
    allocs = [a.model_dump() for a in body.group_allocations] if body.group_allocations else None
    normalized_allocs = _normalize_group_allocations(allocs)
    if normalized_allocs:
        for gid, _ in normalized_allocs:
            group = db.scalar(select(CommentGroup).where(CommentGroup.id == gid))
            if group is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
                )
            assert_brand_access(current_user, group.brand_id)
            if (
                material.brand_id is not None
                and group.brand_id is not None
                and material.brand_id != group.brand_id
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="所选评论分组所属品牌与素材所属品牌不一致",
                )
            if group.spu_id is not None:
                if material.spu_id is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"评论分组「{group.name}」已绑定指定商品，当前素材尚未绑定商品，请先在素材台账设置归属商品或改选通用分组",
                    )
                if material.spu_id != group.spu_id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="所选评论分组所属商品与素材所属商品不一致",
                    )
    elif body.group_id is not None:
        group = db.scalar(select(CommentGroup).where(CommentGroup.id == body.group_id))
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
            )
        assert_brand_access(current_user, group.brand_id)
        if (
            material.brand_id is not None
            and group.brand_id is not None
            and material.brand_id != group.brand_id
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选评论分组所属品牌与素材所属品牌不一致",
            )
        if group.spu_id is not None:
            if material.spu_id is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"评论分组「{group.name}」已绑定指定商品，当前素材尚未绑定商品，请先在素材台账设置归属商品或改选通用分组",
                )
            if material.spu_id != group.spu_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="所选评论分组所属商品与素材所属商品不一致",
                )
    else:
        # Neither group_id nor group_allocations supplied: only valid for requires_comments=False
        if body.package_type == "refined":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="请选择评论分组"
            )
        check_mapping: YunyekaGoodsMapping | None = None
        if body.yunyeka_goods_id is not None:
            check_mapping = db.scalar(
                select(YunyekaGoodsMapping).where(
                    YunyekaGoodsMapping.goods_id == body.yunyeka_goods_id
                )
            )
            if check_mapping is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应的嗨创商品配置"
                )
        else:
            check_mapping = db.scalar(
                select(YunyekaGoodsMapping).where(
                    YunyekaGoodsMapping.is_default_crude.is_(True)
                )
            ) or db.scalar(select(YunyekaGoodsMapping).order_by(YunyekaGoodsMapping.id.asc()))

        if check_mapping is not None and check_mapping.requires_comments:
            if check_mapping.packaging_kind == "image_comment":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=IMAGE_COMMENT_RESERVED_MSG,
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="请选择评论分组"
            )

    try:
        order = create_packaging_order(
            db,
            material_id=body.material_id,
            photo_id=body.photo_id,
            package_type=body.package_type,
            packaging_kind=body.packaging_kind,
            group_id=body.group_id,
            group_allocations=allocs,
            comment_count=body.comment_count,
            selected_comment_ids=body.selected_comment_ids,
            yunyeka_goods_id=body.yunyeka_goods_id,
            order_num=body.order_num,
            explicit_packaging_kind=explicit_packaging_kind,
            auto_tag=False,
            auto_reply_enabled=body.auto_reply_enabled,
            user_id=current_user.id,
        )
        if order.status == "failed":
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=order.error_message or "嗨创下单失败",
            )
        _schedule_async_tag_materials(db, background_tasks, [material])
        return _serialize_order_out(order)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.post("/orders/{order_id}/reply-task/trigger", response_model=PackagingOrderOut)
def trigger_order_reply_task(
    order_id: int,
    current_user: User = Depends(require_permissions("order:reply")),
    db: Session = Depends(get_db),
) -> PackagingOrderOut:
    from app.services.kuaishou_comment_reply import (
        ensure_comment_poll_task_for_order,
        process_reply_task_once,
    )

    order = db.scalar(
        select(PackagingOrder)
        .options(
            selectinload(PackagingOrder.material),
            selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
        )
        .where(PackagingOrder.id == order_id)
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="包装订单不存在")
    assert_brand_access(current_user, order.brand_id)
    assert_owner_access(current_user, order.created_by)
    if not order.comments_snapshot:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该订单不是文评订单，无需查评",
        )

    has_preset_replies = any(
        isinstance(c, dict) and str(c.get("reply_content") or "").strip()
        for c in (order.comments_snapshot or [])
    )
    task = order.reply_task
    if task is None:
        if has_preset_replies:
            order.auto_reply_enabled = True
            db.commit()
        task = ensure_comment_poll_task_for_order(
            db, order, initial_delay_minutes=0, commit=True
        )
        if task is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="该订单不是文评订单，无需查评",
            )
    elif task.total_count == 0 and has_preset_replies and not order.auto_reply_enabled:
        order.auto_reply_enabled = True
        db.commit()
        task = ensure_comment_poll_task_for_order(
            db, order, initial_delay_minutes=0, commit=True
        )
        assert task is not None

    process_reply_task_once(db, task, count_attempt=False)
    refreshed = db.scalar(
        select(PackagingOrder)
        .options(
            selectinload(PackagingOrder.material),
            selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
        )
        .where(PackagingOrder.id == order_id)
    )
    assert refreshed is not None
    return _serialize_order_out(refreshed)


@router.post("/orders/{order_id}/reply-task/retry", response_model=PackagingOrderOut)
def retry_order_reply_task(
    order_id: int,
    current_user: User = Depends(require_permissions("order:reply")),
    db: Session = Depends(get_db),
) -> PackagingOrderOut:
    from app.services.kuaishou_comment_reply import retry_reply_task

    order = db.scalar(
        select(PackagingOrder)
        .options(
            selectinload(PackagingOrder.material),
            selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
        )
        .where(PackagingOrder.id == order_id)
    )
    if order is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="包装订单不存在")
    assert_brand_access(current_user, order.brand_id)
    assert_owner_access(current_user, order.created_by)
    if order.reply_task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="该订单尚未创建自动回复任务")

    retry_reply_task(db, order.reply_task)
    refreshed = db.scalar(
        select(PackagingOrder)
        .options(
            selectinload(PackagingOrder.material),
            selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
        )
        .where(PackagingOrder.id == order_id)
    )
    assert refreshed is not None
    return _serialize_order_out(refreshed)


@router.post("/orders/{order_id}/confirm-refined", response_model=PackagingOrderOut)
def confirm_refined(
    order_id: int,
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> PackagingOrderOut:
    existing = db.scalar(select(PackagingOrder).where(PackagingOrder.id == order_id))
    if existing is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="包装订单不存在"
        )
    assert_brand_access(current_user, existing.brand_id)
    assert_owner_access(current_user, existing.created_by)

    try:
        order = confirm_refined_order(db, order_id, user_id=current_user.id)
        return _serialize_order_out(order)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc


@router.post("/orders/{order_id}/retry-match", response_model=PackagingOrderRetryMatchResponse)
def retry_failed_order_match(
    order_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> PackagingOrderRetryMatchResponse:
    order = db.scalar(
        select(PackagingOrder)
        .options(
            selectinload(PackagingOrder.material),
            selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
        )
        .where(PackagingOrder.id == order_id)
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="包装订单不存在"
        )
    assert_brand_access(current_user, order.brand_id)
    assert_owner_access(current_user, order.created_by)

    try:
        recovered, matched_count, message = retry_failed_comment_order_match(
            db, order, run_reply_sync=False
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    if recovered and order.material is not None and order.material.rename_status != "done":
        background_tasks.add_task(run_async_tag_material_by_id, order.material_id)

    reloaded = db.scalar(
        select(PackagingOrder)
        .options(
            selectinload(PackagingOrder.material),
            selectinload(PackagingOrder.reply_task).selectinload(CommentReplyTask.items),
        )
        .where(PackagingOrder.id == order_id)
    )
    assert reloaded is not None
    if (
        recovered
        and reloaded.status == "processing"
        and reloaded.reply_task is not None
        and reloaded.reply_task.status in ("pending", "polling")
    ):
        background_tasks.add_task(run_async_process_reply_task_by_order_id, reloaded.id)
    total_count = int(reloaded.order_num or len(reloaded.comments_snapshot or []))
    return PackagingOrderRetryMatchResponse(
        recovered=recovered,
        matched_count=matched_count,
        total_count=total_count,
        message=message,
        order=_serialize_order_out(reloaded),
    )


def _run_async_sync_remaining_orders(
    allowed_brand_ids: list[int] | None,
    exclude_order_ids: list[int],
) -> None:
    import app.database as database_module

    bg_db = database_module.SessionLocal()
    try:
        sync_yunyeka_orders(
            bg_db,
            allowed_brand_ids=allowed_brand_ids,
            exclude_order_ids=exclude_order_ids,
            fast_mode=False,
            force=True,
        )
    except Exception:
        bg_db.rollback()
        logger.exception("Background remaining-orders sync failed")
    finally:
        bg_db.close()


@router.post("/orders/sync")
def sync_orders_now(
    background_tasks: BackgroundTasks,
    body: Optional[dict[str, Any]] = Body(default=None),
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    allowed_brands = None if is_super_admin(current_user) else get_user_brand_ids(current_user)
    raw_ids = (body or {}).get("order_ids") if isinstance(body, dict) else None
    if isinstance(raw_ids, list):
        order_ids = [int(x) for x in raw_ids if str(x).isdigit() and int(x) > 0]
        res = sync_yunyeka_orders(
            db,
            allowed_brand_ids=allowed_brands,
            order_ids=order_ids,
            fast_mode=True,
            force=True,
        )
        background_tasks.add_task(_run_async_sync_remaining_orders, allowed_brands, order_ids)
        return {**res, "background_queued": True}
    res = sync_yunyeka_orders(db, allowed_brand_ids=allowed_brands, force=True)
    return {**res, "background_queued": False}
