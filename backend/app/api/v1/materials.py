from __future__ import annotations

from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    assert_brand_access,
    assert_owner_access,
    can_view_all_materials,
    get_db,
    is_super_admin,
    require_any_permission,
    require_permissions,
    apply_brand_scope,
    get_user_brand_ids,
    is_pure_viewer,
    resolve_list_brand_filter,
    resolve_target_brand_id,
)
from app.models.auth import Brand, BrandSpu, User
from app.models.packaging import Material, PackagingOrder
from app.models.system import KuaishouOAuthAccount
from app.schemas.common import PaginatedResponse
from app.schemas.packaging import (
    ConfirmTagRecoveryItemResult,
    ConfirmTagRecoveryRequest,
    ConfirmTagRecoveryResponse,
    EspAdvertiserOption,
    EspVideoLibraryResponse,
    MaterialBatchDeleteRequest,
    MaterialBatchLookupRequest,
    MaterialBatchLookupResponse,
    MaterialBatchMetaRequest,
    MaterialBatchRefreshRequest,
    MaterialBatchRefreshResponse,
    MaterialDeleteResponse,
    MaterialOut,
    MaterialPreviewLookupRequest,
    MaterialPreviewLookupResponse,
    MaterialRenameResponse,
    MaterialUpdateRequest,
    OAuthAccountOption,
    PackagingOrderOut,
    PendingTagRecoveryItem,
    PendingTagRecoveryResponse,
)
from app.services.credential_pool import select_dsp_web_pool_item
from app.services.session_guard import (
    RECOVERY_DISMISSED_TAG,
    RECOVERY_LOOKBACK_DAYS,
    is_auth_expired_error_text,
)
from app.models.base import mark_soft_deleted, utcnow_naive
from app.services.kuaishou_rename import (
    browse_esp_video_library,
    fetch_photo_metadata,
    list_brand_oauth_accounts,
    list_esp_authorized_advertisers,
    tag_material_with_fallback,
)
from app.services.packaging import (
    batch_lookup_materials,
    batch_refresh_material_short_urls,
    parse_date_range_utc,
    parse_year_month_utc_range,
    preview_lookup_materials,
    refresh_material_short_url,
)

router = APIRouter(prefix="/materials", tags=["materials"])


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _attach_material_order_stats(
    db: Session,
    materials: list[Material],
    *,
    owner_user_id: int | None = None,
) -> list[MaterialOut]:
    if not materials:
        return []
    mat_ids = [m.id for m in materials]
    stmt = select(
        PackagingOrder.material_id,
        PackagingOrder.status,
        PackagingOrder.packaging_kind,
        PackagingOrder.order_num,
        PackagingOrder.order_start_num,
        PackagingOrder.order_end_num,
        PackagingOrder.package_type,
        PackagingOrder.order_code,
    ).where(PackagingOrder.material_id.in_(mat_ids))
    if owner_user_id is not None:
        stmt = stmt.where(PackagingOrder.created_by == owner_user_id)
    rows = db.execute(stmt).all()

    stats_by_mat: dict[int, dict[str, object]] = {}
    for mid, st, kind, onum, start_num, end_num, pkg_type, order_code in rows:
        bucket = stats_by_mat.setdefault(
            int(mid),
            {
                "total": 0,
                "success": 0,
                "processing": 0,
                "failed": 0,
                "kinds": {},
                "completed_kinds": {},
            },
        )
        bucket["total"] = int(bucket["total"]) + 1  # type: ignore[arg-type]
        if st == "completed":
            bucket["success"] = int(bucket["success"]) + 1  # type: ignore[arg-type]
        elif st in ("pending", "processing", "waiting_manual"):
            bucket["processing"] = int(bucket["processing"]) + 1  # type: ignore[arg-type]
        elif st in ("failed", "abnormal"):
            bucket["failed"] = int(bucket["failed"]) + 1  # type: ignore[arg-type]

        k = (kind or "text_comment").strip() or "text_comment"
        if st not in ("failed", "refunded"):
            kinds_map: dict[str, int] = bucket["kinds"]  # type: ignore[assignment]
            kinds_map[k] = kinds_map.get(k, 0) + int(onum or 0)

        if st == "completed":
            ck_map: dict[str, int] = bucket["completed_kinds"]  # type: ignore[assignment]
            if k == "text_comment" and pkg_type == "crude":
                landed = max(
                    0,
                    min(int(onum or 0), int(end_num or 0) - int(start_num or 0)),
                )
                ck_map[k] = ck_map.get(k, 0) + landed
            elif (
                k == "like"
                and pkg_type == "crude"
                and (order_code is None or int(start_num or 0) > 0 or int(end_num or 0) > 0)
            ):
                landed = max(
                    0,
                    min(int(onum or 0), int(end_num or 0) - int(start_num or 0)),
                )
                ck_map[k] = ck_map.get(k, 0) + landed
            else:
                qty = max(0, int(onum or 0))
                if qty > 0:
                    ck_map[k] = ck_map.get(k, 0) + qty

    out: list[MaterialOut] = []
    for m in materials:
        dto = MaterialOut.model_validate(m)
        b = stats_by_mat.get(m.id)
        if b is not None:
            dto.order_total_count = int(b["total"])  # type: ignore[arg-type]
            dto.order_success_count = int(b["success"])  # type: ignore[arg-type]
            dto.order_processing_count = int(b["processing"])  # type: ignore[arg-type]
            dto.order_failed_count = int(b["failed"])  # type: ignore[arg-type]
            dto.packaging_kind_totals = dict(b["kinds"])  # type: ignore[arg-type]
            dto.completed_kind_totals = dict(b["completed_kinds"])  # type: ignore[arg-type]
        out.append(dto)
    return out


@router.get("", response_model=PaginatedResponse[MaterialOut])
def list_materials(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    photo_id: Optional[str] = Query(default=None),
    photo_name: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    brand_id: Optional[int] = Query(default=None),
    spu_id: Optional[int] = Query(default=None),
    oauth_account_id: Optional[int] = Query(default=None),
    is_packaged: Optional[bool] = Query(default=None),
    packaging_status: Optional[str] = Query(default=None),
    rename_status: Optional[str] = Query(default=None),
    visibility_status: Optional[str] = Query(default=None),
    import_month: Optional[str] = Query(default=None),
    import_start_date: Optional[str] = Query(default=None),
    import_end_date: Optional[str] = Query(default=None),
    current_user: User = Depends(require_permissions("material:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[MaterialOut]:
    stmt = select(Material).options(
        selectinload(Material.brand),
        selectinload(Material.spu),
        selectinload(Material.oauth_account),
    )
    count_stmt = select(func.count(Material.id))

    filters = []
    view_all = can_view_all_materials(current_user)
    if not view_all:
        filters.append(Material.created_by == current_user.id)
    stmt = apply_brand_scope(stmt, Material.brand_id, current_user, brand_id, db)
    count_stmt = apply_brand_scope(count_stmt, Material.brand_id, current_user, brand_id, db)
    if spu_id is not None:
        filters.append(Material.spu_id == spu_id)
    if oauth_account_id is not None:
        filters.append(Material.oauth_account_id == oauth_account_id)
    if photo_id and photo_id.strip():
        pid = photo_id.strip()
        filters.append(Material.photo_id.like(f"{_escape_like(pid)}%", escape="\\"))
    if photo_name and photo_name.strip():
        pname = photo_name.strip()
        filters.append(Material.photo_name.ilike(f"%{_escape_like(pname)}%", escape="\\"))
    if search and search.strip():
        like_term = f"%{_escape_like(search.strip())}%"
        filters.append(
            or_(
                Material.photo_id.ilike(like_term, escape="\\"),
                Material.photo_name.ilike(like_term, escape="\\"),
                Material.short_url.ilike(like_term, escape="\\"),
            )
        )
    if packaging_status:
        active_mat_stmt = select(PackagingOrder.material_id).where(
            PackagingOrder.status.in_(("pending", "processing", "waiting_manual"))
        )
        if not view_all:
            active_mat_stmt = active_mat_stmt.where(
                PackagingOrder.created_by == current_user.id
            )
        active_mat_subq = active_mat_stmt.distinct()
        if packaging_status == "packaging":
            filters.append(Material.id.in_(active_mat_subq))
        elif packaging_status == "packaged":
            filters.append(Material.id.notin_(active_mat_subq))
            filters.append(Material.is_packaged.is_(True))
        elif packaging_status == "unpackaged":
            filters.append(Material.id.notin_(active_mat_subq))
            filters.append(Material.is_packaged.is_(False))
    elif is_packaged is not None:
        filters.append(Material.is_packaged.is_(is_packaged))
    if rename_status:
        filters.append(Material.rename_status == rename_status)
    if visibility_status:
        filters.append(Material.visibility_status == visibility_status)
    if import_month and import_month.strip():
        try:
            start_utc, end_utc = parse_year_month_utc_range(import_month)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        filters.append(Material.created_at >= start_utc)
        filters.append(Material.created_at < end_utc)
    if (import_start_date and import_start_date.strip()) or (
        import_end_date and import_end_date.strip()
    ):
        try:
            start_utc, end_utc = parse_date_range_utc(import_start_date, import_end_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
            ) from exc
        if start_utc is not None:
            filters.append(Material.created_at >= start_utc)
        if end_utc is not None:
            filters.append(Material.created_at < end_utc)

    for cond in filters:
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(Material.updated_at.desc(), Material.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return PaginatedResponse(
        items=_attach_material_order_stats(
            db,
            list(rows),
            owner_user_id=None if view_all else current_user.id,
        ),
        total=total,
        page=page,
        page_size=page_size,
    )


def _get_user_pending_tag_recovery_materials(
    db: Session,
    current_user: User,
) -> list[Material]:
    cutoff = utcnow_naive() - timedelta(days=RECOVERY_LOOKBACK_DAYS)
    rows = list(
        db.scalars(
            select(Material)
            .options(selectinload(Material.brand))
            .where(
                Material.rename_status == "failed",
                Material.updated_at >= cutoff,
            )
            .order_by(Material.updated_at.desc(), Material.id.desc())
        ).all()
    )
    expired_rows = [m for m in rows if is_auth_expired_error_text(m.rename_error)]
    if not expired_rows:
        return []

    mat_ids = [m.id for m in expired_rows]
    user_order_mat_ids = set(
        db.scalars(
            select(PackagingOrder.material_id).where(
                PackagingOrder.material_id.in_(mat_ids),
                PackagingOrder.created_by == current_user.id,
            )
        ).all()
    )
    return [
        m
        for m in expired_rows
        if m.created_by == current_user.id or m.id in user_order_mat_ids
    ]


@router.get("/pending-tag-recovery", response_model=PendingTagRecoveryResponse)
def list_pending_tag_recovery(
    current_user: User = Depends(require_permissions("material:recover_tag")),
    db: Session = Depends(get_db),
) -> PendingTagRecoveryResponse:
    mats = _get_user_pending_tag_recovery_materials(db, current_user)
    dsp_item = select_dsp_web_pool_item(db, brand_id=None)
    dsp_active = bool(dsp_item is not None and dsp_item.status == "active")
    items = [
        PendingTagRecoveryItem(
            material_id=m.id,
            photo_id=m.photo_id,
            photo_name=m.photo_name,
            brand_id=m.brand_id,
            brand_name=m.brand_name,
            rename_error=m.rename_error,
            updated_at=m.updated_at,
        )
        for m in mats
    ]
    return PendingTagRecoveryResponse(
        total=len(items),
        dsp_web_active=dsp_active,
        items=items,
    )


@router.post("/confirm-tag-recovery", response_model=ConfirmTagRecoveryResponse)
def confirm_tag_recovery(
    request_body: ConfirmTagRecoveryRequest,
    current_user: User = Depends(require_permissions("material:recover_tag")),
    db: Session = Depends(get_db),
) -> ConfirmTagRecoveryResponse:
    unique_ids = list(dict.fromkeys(int(mid) for mid in request_body.material_ids))
    mats = list(
        db.scalars(select(Material).where(Material.id.in_(unique_ids))).all()
    )
    if not mats:
        return ConfirmTagRecoveryResponse(total=0, success_count=0, failed_count=0, results=[])

    mat_ids = [m.id for m in mats]
    user_order_mat_ids = set(
        db.scalars(
            select(PackagingOrder.material_id).where(
                PackagingOrder.material_id.in_(mat_ids),
                PackagingOrder.created_by == current_user.id,
            )
        ).all()
    )
    is_admin = is_super_admin(current_user) or any(
        r.code == "admin" for r in (current_user.roles or [])
    )

    authorized_mats: list[Material] = []
    for m in mats:
        if is_admin or m.created_by == current_user.id or m.id in user_order_mat_ids:
            authorized_mats.append(m)

    if not authorized_mats:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="仅可由素材或订单创建者本人确认补跑",
        )

    results: list[ConfirmTagRecoveryItemResult] = []
    success_count = 0
    failed_count = 0

    if request_body.dismiss:
        for m in authorized_mats:
            old_err = str(m.rename_error or "").strip()
            if not old_err.startswith(RECOVERY_DISMISSED_TAG):
                m.rename_error = f"{RECOVERY_DISMISSED_TAG} {old_err}"[:2000]
            m.updated_by = current_user.id
            success_count += 1
            results.append(
                ConfirmTagRecoveryItemResult(
                    material_id=m.id,
                    photo_id=m.photo_id,
                    success=True,
                    error=None,
                )
            )
        db.commit()
        return ConfirmTagRecoveryResponse(
            total=len(authorized_mats),
            success_count=success_count,
            failed_count=0,
            results=results,
        )

    for m in authorized_mats:
        ok, updated = tag_material_with_fallback(db, m)
        updated.updated_by = current_user.id
        db.commit()
        if ok:
            success_count += 1
        else:
            failed_count += 1
        results.append(
            ConfirmTagRecoveryItemResult(
                material_id=updated.id,
                photo_id=updated.photo_id,
                success=ok,
                error=None if ok else updated.rename_error,
            )
        )

    return ConfirmTagRecoveryResponse(
        total=len(authorized_mats),
        success_count=success_count,
        failed_count=failed_count,
        results=results,
    )


@router.post("/batch-lookup", response_model=MaterialBatchLookupResponse)
def batch_lookup(
    body: MaterialBatchLookupRequest,
    current_user: User = Depends(require_permissions("material:create")),
    db: Session = Depends(get_db),
) -> MaterialBatchLookupResponse:
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in body.photo_ids:
        pid = str(raw).strip()
        if pid and pid not in seen:
            seen.add(pid)
            clean_ids.append(pid)

    owner_errors: dict[str, str] = {}
    view_all = can_view_all_materials(current_user)
    if clean_ids:
        existing_mats = list(
            db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all()
        )
        blocked_pids: set[str] = set()
        for mat in existing_mats:
            assert_brand_access(current_user, mat.brand_id)
            if (
                not is_super_admin(current_user)
                and body.brand_id is not None
                and mat.brand_id is not None
                and mat.brand_id != body.brand_id
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="无权访问或操作跨品牌数据",
                )
            if not view_all and mat.created_by != current_user.id:
                blocked_pids.add(mat.photo_id)
                owner_errors[mat.photo_id] = "该素材已由其他用户录入，无权重复操作"
                continue
        if blocked_pids:
            clean_ids = [pid for pid in clean_ids if pid not in blocked_pids]

    target_brand_id = resolve_target_brand_id(db, current_user, body.brand_id)
    if body.spu_id is not None:
        spu = db.scalar(select(BrandSpu).where(BrandSpu.id == body.spu_id))
        if spu is None or spu.brand_id != target_brand_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选商品不存在或不属于目标品牌",
            )
    if body.oauth_account_id is not None:
        acc = db.scalar(
            select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == body.oauth_account_id)
        )
        if acc is None or (acc.brand_id is not None and acc.brand_id != target_brand_id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选关联账户不存在或不属于目标品牌",
            )

    if not clean_ids:
        return MaterialBatchLookupResponse(
            items=[],
            total=0,
            cached_count=0,
            fetched_count=0,
            errors=owner_errors,
        )

    result = batch_lookup_materials(
        db,
        clean_ids,
        advertiser_id=body.advertiser_id,
        force_refresh=body.force_refresh,
        brand_id=target_brand_id,
        spu_id=body.spu_id,
        oauth_account_id=body.oauth_account_id,
        created_by=current_user.id,
    )
    merged_errors = {**owner_errors, **(result.get("errors") or {})}
    return MaterialBatchLookupResponse(
        items=[MaterialOut.model_validate(m) for m in result["items"]],
        total=result["total"],
        cached_count=result["cached_count"],
        fetched_count=result["fetched_count"],
        errors=merged_errors,
    )


@router.get("/oauth-accounts", response_model=list[OAuthAccountOption])
def get_material_oauth_accounts(
    brand_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_permissions("material:read")),
    db: Session = Depends(get_db),
) -> list[OAuthAccountOption]:
    if is_pure_viewer(current_user):
        demo_bids = get_user_brand_ids(current_user)
        return [
            OAuthAccountOption(
                id=999001,
                account_name="星澜美妆演示户",
                brand_id=demo_bids[0] if demo_bids else None,
                brand_name="星澜美妆（演示）",
                primary_advertiser_id="88001234",
                advertiser_count=2,
                status="valid",
            )
        ]
    allowed_brands = resolve_list_brand_filter(current_user, brand_id)
    rows = list_brand_oauth_accounts(
        db,
        brand_id=brand_id,
        allowed_brand_ids=allowed_brands,
    )
    return [OAuthAccountOption.model_validate(r) for r in rows]


@router.post("/preview-lookup", response_model=MaterialPreviewLookupResponse)
def preview_lookup(
    body: MaterialPreviewLookupRequest,
    current_user: User = Depends(require_permissions("material:create")),
    db: Session = Depends(get_db),
) -> MaterialPreviewLookupResponse:
    assert_brand_access(current_user, body.brand_id)
    brand = db.scalar(select(Brand).where(Brand.id == body.brand_id))
    if brand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="所属品牌不存在")

    acc = db.scalar(
        select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == body.oauth_account_id)
    )
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="所选关联账户不存在")
    if acc.brand_id is not None and acc.brand_id != body.brand_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="所选关联账户不属于当前品牌",
        )
    if acc.status == "expired":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"授权账户「{acc.account_name}」令牌已过期，请先在「系统与接口配置」中续期或重新授权",
        )

    try:
        res = preview_lookup_materials(
            db,
            body.photo_ids,
            brand_id=body.brand_id,
            oauth_account_id=body.oauth_account_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return MaterialPreviewLookupResponse.model_validate(res)


@router.post("/batch-refresh-media", response_model=list[MaterialOut])
def batch_refresh_material_media(
    body: MaterialBatchRefreshRequest,
    current_user: User = Depends(require_permissions("material:read")),
    db: Session = Depends(get_db),
) -> list[MaterialOut]:
    clean_ids = list(dict.fromkeys(str(p).strip() for p in body.photo_ids if str(p).strip()))
    if not clean_ids:
        return []
    mats = list(db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all())
    view_all = can_view_all_materials(current_user)
    for mat in mats:
        assert_brand_access(current_user, mat.brand_id)
        assert_owner_access(current_user, mat.created_by)

    # Group by (oauth_account_id, brand_id) so each account does 1 batched ESP query
    groups: dict[tuple[int | None, int | None], list[Material]] = {}
    for mat in mats:
        groups.setdefault((mat.oauth_account_id, mat.brand_id), []).append(mat)

    for (acc_id, b_id), grp_mats in groups.items():
        pids = [m.photo_id for m in grp_mats]
        meta_map = fetch_photo_metadata(
            db,
            pids,
            brand_id=b_id,
            oauth_account_id=acc_id,
        )
        for mat in grp_mats:
            meta = meta_map.get(mat.photo_id)
            if not meta:
                continue
            if meta.get("cover_url"):
                mat.cover_url = meta["cover_url"]
            if meta.get("video_url"):
                mat.video_url = meta["video_url"]
            if meta.get("photo_name") and not mat.photo_name:
                mat.photo_name = str(meta["photo_name"])[:255]
            mat.updated_by = current_user.id
    db.commit()
    for m in mats:
        db.refresh(m)
    return _attach_material_order_stats(
        db,
        mats,
        owner_user_id=None if view_all else current_user.id,
    )


@router.get("/esp-advertisers", response_model=list[EspAdvertiserOption])
def get_esp_advertisers(
    brand_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_permissions("material:read")),
    db: Session = Depends(get_db),
) -> list[EspAdvertiserOption]:
    allowed_brands = resolve_list_brand_filter(current_user, brand_id)
    rows = list_esp_authorized_advertisers(
        db,
        brand_id=brand_id,
        allowed_brand_ids=allowed_brands,
    )
    return [EspAdvertiserOption.model_validate(r) for r in rows]


@router.get("/esp-library", response_model=EspVideoLibraryResponse)
def get_esp_library(
    oauth_account_id: Optional[int] = Query(default=None),
    advertiser_id: Optional[str] = Query(default=None),
    brand_id: Optional[int] = Query(default=None),
    query_value: Optional[str] = Query(default=None),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    days: int = Query(default=30, ge=1, le=90),
    page_num: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(require_permissions("material:read")),
    db: Session = Depends(get_db),
) -> EspVideoLibraryResponse:
    if brand_id is not None:
        assert_brand_access(current_user, brand_id)
    if oauth_account_id is None and not (advertiser_id and advertiser_id.strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="请选择关联账户"
        )
    try:
        res = browse_esp_video_library(
            db,
            oauth_account_id=oauth_account_id,
            advertiser_id=advertiser_id,
            brand_id=brand_id,
            query_value=query_value,
            start_date=start_date,
            end_date=end_date,
            days=days,
            page_num=page_num,
            page_size=page_size,
        )
        return EspVideoLibraryResponse.model_validate(res)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"查询金牛视频库失败: {exc}",
        ) from exc


@router.patch("/batch-meta", response_model=list[MaterialOut])
def batch_update_material_meta(
    body: MaterialBatchMetaRequest,
    current_user: User = Depends(require_permissions("material:update")),
    db: Session = Depends(get_db),
) -> list[MaterialOut]:
    clean_ids = list(dict.fromkeys(str(p).strip() for p in body.photo_ids if str(p).strip()))
    if not clean_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择一条素材")

    mats = list(db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all())
    if not mats:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应素材")
    for mat in mats:
        assert_brand_access(current_user, mat.brand_id)
        assert_owner_access(current_user, mat.created_by)

    fields_set = body.model_fields_set
    if "brand_id" in fields_set:
        if body.brand_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="所属品牌不能为空"
            )
        brand = db.scalar(select(Brand).where(Brand.id == body.brand_id))
        if brand is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="所属品牌不存在"
            )
        assert_brand_access(current_user, body.brand_id)

    spu_obj: BrandSpu | None = None
    if "spu_id" in fields_set and body.spu_id is not None:
        spu_obj = db.scalar(select(BrandSpu).where(BrandSpu.id == body.spu_id))
        if spu_obj is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="所选商品不存在"
            )

    acc_obj: KuaishouOAuthAccount | None = None
    if "oauth_account_id" in fields_set and body.oauth_account_id is not None:
        acc_obj = db.scalar(
            select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == body.oauth_account_id)
        )
        if acc_obj is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="所选关联账户不存在"
            )

    for mat in mats:
        target_brand_id = body.brand_id if ("brand_id" in fields_set and body.brand_id is not None) else mat.brand_id
        if "brand_id" in fields_set and body.brand_id is not None:
            mat.brand_id = body.brand_id

        if "spu_id" in fields_set:
            if body.spu_id is None:
                mat.spu_id = None
            else:
                assert spu_obj is not None
                if spu_obj.brand_id != target_brand_id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="所选商品不属于目标品牌",
                    )
                mat.spu_id = spu_obj.id
        elif "brand_id" in fields_set and mat.spu_id is not None:
            existing_spu = db.scalar(select(BrandSpu).where(BrandSpu.id == mat.spu_id))
            if existing_spu is None or existing_spu.brand_id != target_brand_id:
                mat.spu_id = None

        if "oauth_account_id" in fields_set:
            if body.oauth_account_id is None:
                mat.oauth_account_id = None
            else:
                assert acc_obj is not None
                if acc_obj.brand_id is not None and acc_obj.brand_id != target_brand_id:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="所选关联账户不属于目标品牌",
                    )
                mat.oauth_account_id = acc_obj.id
        elif "brand_id" in fields_set and mat.oauth_account_id is not None:
            existing_acc = db.scalar(
                select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == mat.oauth_account_id)
            )
            if existing_acc is None or (
                existing_acc.brand_id is not None and existing_acc.brand_id != target_brand_id
            ):
                mat.oauth_account_id = None
        mat.updated_by = current_user.id

    db.commit()
    for mat in mats:
        db.refresh(mat)
    return [MaterialOut.model_validate(m) for m in mats]


@router.post("/batch-refresh-short-url", response_model=MaterialBatchRefreshResponse)
def batch_refresh_short_url(
    body: MaterialBatchRefreshRequest,
    current_user: User = Depends(require_permissions("material:update")),
    db: Session = Depends(get_db),
) -> MaterialBatchRefreshResponse:
    clean_ids = list(dict.fromkeys(str(p).strip() for p in body.photo_ids if str(p).strip()))
    if not clean_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择一条素材")

    mats = list(db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all())
    if not mats:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应素材")
    for mat in mats:
        assert_brand_access(current_user, mat.brand_id)
        assert_owner_access(current_user, mat.created_by)

    res = batch_refresh_material_short_urls(db, mats, updated_by=current_user.id)
    return MaterialBatchRefreshResponse(
        items=[MaterialOut.model_validate(m) for m in res["items"]],
        refreshed_count=res["refreshed_count"],
        errors=res["errors"],
    )


def _count_materials_with_orders(db: Session, mats: list[Material]) -> int:
    if not mats:
        return 0
    mat_ids = [m.id for m in mats]
    order_mat_ids = set(
        db.scalars(
            select(PackagingOrder.material_id).where(PackagingOrder.material_id.in_(mat_ids))
        ).all()
    )
    return sum(1 for m in mats if m.package_count > 0 or m.id in order_mat_ids)


@router.post("/batch-delete", response_model=MaterialDeleteResponse)
def batch_delete_materials(
    body: MaterialBatchDeleteRequest,
    current_user: User = Depends(require_permissions("material:delete")),
    db: Session = Depends(get_db),
) -> MaterialDeleteResponse:
    clean_ids = list(dict.fromkeys(str(p).strip() for p in body.photo_ids if str(p).strip()))
    if not clean_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请至少选择一条素材")

    mats = list(db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all())
    if not mats:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应素材")
    for mat in mats:
        assert_brand_access(current_user, mat.brand_id)
        assert_owner_access(current_user, mat.created_by)

    with_orders = _count_materials_with_orders(db, mats)
    if with_orders > 0 and not body.confirm_with_orders:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"所选素材中有 {with_orders} 条关联了历史包装订单，删除后相关订单明细将一并清除，请确认后继续。",
        )

    deleted_ids = [m.photo_id for m in mats]
    mat_ids = [m.id for m in mats]
    now = utcnow_naive()
    linked_orders = db.scalars(
        select(PackagingOrder).where(PackagingOrder.material_id.in_(mat_ids))
    ).all()
    for order in linked_orders:
        mark_soft_deleted(order, current_user.id, now)
    for mat in mats:
        mark_soft_deleted(mat, current_user.id, now)
    db.commit()
    return MaterialDeleteResponse(
        deleted_count=len(deleted_ids),
        deleted_photo_ids=deleted_ids,
        message=f"已删除 {len(deleted_ids)} 条素材",
    )


@router.patch("/{photo_id}", response_model=MaterialOut)
def update_material(
    photo_id: str,
    body: MaterialUpdateRequest,
    current_user: User = Depends(require_permissions("material:update")),
    db: Session = Depends(get_db),
) -> MaterialOut:
    mat = db.scalar(select(Material).where(Material.photo_id == photo_id.strip()))
    if mat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="素材不存在")

    assert_brand_access(current_user, mat.brand_id)
    assert_owner_access(current_user, mat.created_by)

    updates = body.model_dump(exclude_unset=True)
    target_brand_id = mat.brand_id

    if "brand_id" in updates:
        if updates["brand_id"] is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所属品牌不能为空",
            )
        new_brand_id = int(updates["brand_id"])
        brand = db.scalar(select(Brand).where(Brand.id == new_brand_id))
        if brand is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="所属品牌不存在",
            )
        assert_brand_access(current_user, new_brand_id)
        target_brand_id = new_brand_id
        mat.brand_id = new_brand_id

    if "spu_id" in updates:
        new_spu_id = updates["spu_id"]
        if new_spu_id is None:
            mat.spu_id = None
        else:
            spu = db.scalar(select(BrandSpu).where(BrandSpu.id == int(new_spu_id)))
            if spu is None or spu.brand_id != target_brand_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="所选商品不存在或不属于当前品牌",
                )
            mat.spu_id = spu.id
    elif "brand_id" in updates and mat.spu_id is not None:
        existing_spu = db.scalar(select(BrandSpu).where(BrandSpu.id == mat.spu_id))
        if existing_spu is None or existing_spu.brand_id != target_brand_id:
            mat.spu_id = None

    if "oauth_account_id" in updates:
        new_acc_id = updates["oauth_account_id"]
        if new_acc_id is None:
            mat.oauth_account_id = None
        else:
            acc = db.scalar(
                select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == int(new_acc_id))
            )
            if acc is None or (acc.brand_id is not None and acc.brand_id != target_brand_id):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="所选关联账户不存在或不属于当前品牌",
                )
            mat.oauth_account_id = acc.id
    elif "brand_id" in updates and mat.oauth_account_id is not None:
        existing_acc = db.scalar(
            select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == mat.oauth_account_id)
        )
        if existing_acc is None or (
            existing_acc.brand_id is not None and existing_acc.brand_id != target_brand_id
        ):
            mat.oauth_account_id = None

    mat.updated_by = current_user.id
    db.commit()
    db.refresh(mat)
    return MaterialOut.model_validate(mat)


@router.post("/{photo_id}/refresh-short-url", response_model=MaterialOut)
def refresh_short_url(
    photo_id: str,
    brand_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_permissions("material:update")),
    db: Session = Depends(get_db),
) -> MaterialOut:
    pid = photo_id.strip()
    existing = db.scalar(select(Material).where(Material.photo_id == pid))
    if existing is not None:
        assert_brand_access(current_user, existing.brand_id)
        assert_owner_access(current_user, existing.created_by)
        target_brand_id = existing.brand_id
    else:
        target_brand_id = resolve_target_brand_id(db, current_user, brand_id)

    try:
        mat = refresh_material_short_url(
            db, pid, brand_id=target_brand_id, created_by=current_user.id
        )
        return MaterialOut.model_validate(mat)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"刷新短链失败: {exc}",
        ) from exc


@router.post("/{photo_id}/rename", response_model=MaterialRenameResponse)
def rename_material(
    photo_id: str,
    current_user: User = Depends(require_permissions("rename:execute")),
    db: Session = Depends(get_db),
) -> MaterialRenameResponse:
    mat = db.scalar(select(Material).where(Material.photo_id == photo_id.strip()))
    if mat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="素材不存在")

    assert_brand_access(current_user, mat.brand_id)
    assert_owner_access(current_user, mat.created_by)

    ok, updated = tag_material_with_fallback(db, mat)
    updated.updated_by = current_user.id
    db.commit()
    db.refresh(updated)
    return MaterialRenameResponse(
        material=MaterialOut.model_validate(updated),
        success=ok,
        rename_status=updated.rename_status,
        rename_tier_used=updated.rename_tier_used,
        rename_error=updated.rename_error,
    )


@router.delete("/{photo_id}", response_model=MaterialDeleteResponse)
def delete_material(
    photo_id: str,
    confirm_with_orders: bool = Query(default=False),
    current_user: User = Depends(require_permissions("material:delete")),
    db: Session = Depends(get_db),
) -> MaterialDeleteResponse:
    mat = db.scalar(select(Material).where(Material.photo_id == photo_id.strip()))
    if mat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="素材不存在")

    assert_brand_access(current_user, mat.brand_id)
    assert_owner_access(current_user, mat.created_by)

    with_orders = _count_materials_with_orders(db, [mat])
    if with_orders > 0 and not confirm_with_orders:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该素材已关联历史包装订单，删除后相关订单明细将一并清除，请确认后继续。",
        )

    deleted_pid = mat.photo_id
    now = utcnow_naive()
    linked_orders = db.scalars(
        select(PackagingOrder).where(PackagingOrder.material_id == mat.id)
    ).all()
    for order in linked_orders:
        mark_soft_deleted(order, current_user.id, now)
    mark_soft_deleted(mat, current_user.id, now)
    db.commit()
    return MaterialDeleteResponse(
        deleted_count=1,
        deleted_photo_ids=[deleted_pid],
        message="已删除素材记录",
    )


@router.get("/{photo_id}/orders", response_model=list[PackagingOrderOut])
def get_material_orders(
    photo_id: str,
    current_user: User = Depends(require_any_permission("material:read", "order:read")),
    db: Session = Depends(get_db),
) -> list[PackagingOrderOut]:
    mat = db.scalar(select(Material).where(Material.photo_id == photo_id.strip()))
    if mat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="素材不存在")

    assert_brand_access(current_user, mat.brand_id)
    assert_owner_access(current_user, mat.created_by)

    stmt = select(PackagingOrder).where(PackagingOrder.material_id == mat.id)
    if not can_view_all_materials(current_user):
        stmt = stmt.where(PackagingOrder.created_by == current_user.id)
    orders = db.scalars(stmt.order_by(PackagingOrder.id.desc())).all()
    return [PackagingOrderOut.model_validate(o) for o in orders]
