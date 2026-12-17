from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    DEMO_BRAND_CODE,
    get_current_user,
    get_db,
    get_user_brand_ids,
    is_pure_viewer,
    is_super_admin,
    require_any_permission,
    require_permissions,
    user_has_permissions,
)
from app.core.pinyin_utils import generate_unique_brand_code
from app.models.auth import Brand, BrandSpu, User
from app.models.base import mark_soft_deleted, tombstone_unique_value, utcnow_naive
from app.models.live import FeishuNotificationGroup, LiveRoom
from app.models.packaging import CommentGroup, Material, PackagingOrder
from app.models.visibility import CreatorAccount, VisibilityLog
from app.schemas.brand import (
    BrandCreateRequest,
    BrandOut,
    BrandReorderRequest,
    BrandSpuBatchImportRequest,
    BrandSpuBatchImportResponse,
    BrandSpuCreateRequest,
    BrandSpuOut,
    BrandSpuReorderRequest,
    BrandSpuUpdateRequest,
    BrandTreeOut,
    BrandUpdateRequest,
)
from app.schemas.common import MessageResponse

router = APIRouter(prefix="/brands", tags=["brands"])


@router.get("/tree", response_model=list[BrandTreeOut])
def get_brand_tree(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[BrandTreeOut]:
    brand_stmt = select(Brand).where(Brand.is_active.is_(True))
    if is_pure_viewer(current_user):
        brand_stmt = brand_stmt.where(Brand.code == DEMO_BRAND_CODE)
    elif not is_super_admin(current_user):
        allowed = get_user_brand_ids(current_user)
        if not allowed:
            return []
        brand_stmt = brand_stmt.where(Brand.id.in_(allowed), Brand.code != DEMO_BRAND_CODE)
    else:
        brand_stmt = brand_stmt.where(Brand.code != DEMO_BRAND_CODE)

    brands = list(
        db.scalars(brand_stmt.order_by(Brand.sort_order.asc(), Brand.id.asc())).all()
    )
    if not brands:
        return []

    brand_ids = [b.id for b in brands]
    spus = list(
        db.scalars(
            select(BrandSpu)
            .where(BrandSpu.brand_id.in_(brand_ids), BrandSpu.is_active.is_(True))
            .order_by(BrandSpu.sort_order.asc(), BrandSpu.id.asc())
        ).all()
    )
    spus_by_brand: dict[int, list[BrandSpuOut]] = {bid: [] for bid in brand_ids}
    for spu in spus:
        spus_by_brand.setdefault(spu.brand_id, []).append(BrandSpuOut.model_validate(spu))

    result: list[BrandTreeOut] = []
    for brand in brands:
        item = BrandTreeOut.model_validate(brand)
        item.spus = spus_by_brand.get(brand.id, [])
        result.append(item)
    return result


@router.get("", response_model=list[BrandOut])
def list_brands(
    current_user: User = Depends(
        require_any_permission(
            "brand:read",
            "rbac:read",
            "sys_oauth:read",
            "sys_creator:read",
        )
    ),
    db: Session = Depends(get_db),
) -> list[BrandOut]:
    stmt = select(Brand)
    if is_pure_viewer(current_user):
        stmt = stmt.where(Brand.code == DEMO_BRAND_CODE)
    else:
        stmt = stmt.where(Brand.code != DEMO_BRAND_CODE)
    rows = db.scalars(stmt.order_by(Brand.sort_order.asc(), Brand.id.asc())).all()
    return [BrandOut.model_validate(b) for b in rows]


@router.post("", response_model=BrandOut, status_code=status.HTTP_201_CREATED)
def create_brand(
    body: BrandCreateRequest,
    current_user: User = Depends(require_permissions("brand:create")),
    db: Session = Depends(get_db),
) -> BrandOut:
    name = body.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="品牌名称不能为空",
        )

    dup_name = db.scalar(select(Brand).where(Brand.name == name))
    if dup_name is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"品牌名称 '{name}' 已存在",
        )

    raw_code = body.code.strip() if body.code is not None else ""
    auto_generated_code = not bool(raw_code)
    if not auto_generated_code:
        dup_code = db.scalar(
            select(Brand).where(func.lower(Brand.code) == raw_code.lower())
        )
        if dup_code is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"品牌英文名 '{raw_code}' 已存在",
            )

    if body.sort_order is not None:
        sort_order = body.sort_order
    else:
        max_sort = db.scalar(select(func.max(Brand.sort_order)))
        sort_order = (max_sort + 1) if max_sort is not None else 1

    logo_text = body.logo_text.strip() if body.logo_text and body.logo_text.strip() else None
    accent_color = (
        body.accent_color.strip()
        if body.accent_color and body.accent_color.strip()
        else None
    )

    max_attempts = 10 if auto_generated_code else 1
    brand: Brand | None = None
    for _ in range(max_attempts):
        code = generate_unique_brand_code(db, name) if auto_generated_code else raw_code
        brand = Brand(
            code=code,
            name=name,
            logo_text=logo_text,
            accent_color=accent_color,
            sort_order=sort_order,
            is_active=body.is_active,
            created_by=current_user.id,
        )
        db.add(brand)
        try:
            db.commit()
            db.refresh(brand)
            return BrandOut.model_validate(brand)
        except IntegrityError as exc:
            db.rollback()
            if db.scalar(select(Brand).where(Brand.name == name)) is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"品牌名称 '{name}' 已存在",
                ) from exc
            if not auto_generated_code:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"品牌英文名 '{raw_code}' 已存在",
                ) from exc

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="品牌英文名生成冲突，请重试",
    )


@router.put("/reorder", response_model=list[BrandOut])
def reorder_brands(
    body: BrandReorderRequest,
    current_user: User = Depends(require_permissions("brand:update")),
    db: Session = Depends(get_db),
) -> list[BrandOut]:
    if len(body.brand_ids) != len(set(body.brand_ids)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="存在重复的品牌 ID",
        )

    existing_brands = list(
        db.scalars(select(Brand).order_by(Brand.sort_order.asc(), Brand.id.asc())).all()
    )
    brand_map = {b.id: b for b in existing_brands}
    if any(bid not in brand_map for bid in body.brand_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="包含不存在的品牌 ID",
        )

    seen_ids = set(body.brand_ids)
    ordered_brands = [brand_map[bid] for bid in body.brand_ids] + [
        b for b in existing_brands if b.id not in seen_ids
    ]
    for idx, brand in enumerate(ordered_brands, start=1):
        brand.sort_order = idx
        brand.updated_by = current_user.id

    db.commit()
    rows = db.scalars(
        select(Brand).order_by(Brand.sort_order.asc(), Brand.id.asc())
    ).all()
    return [BrandOut.model_validate(b) for b in rows]


@router.patch("/spus/{spu_id}", response_model=BrandSpuOut)
def update_brand_spu(
    spu_id: int,
    body: BrandSpuUpdateRequest,
    current_user: User = Depends(require_permissions("brand:update")),
    db: Session = Depends(get_db),
) -> BrandSpuOut:
    spu = db.scalar(select(BrandSpu).where(BrandSpu.id == spu_id))
    if spu is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="商品不存在")

    updates = body.model_dump(exclude_unset=True)
    if "name" in updates:
        raw_name = updates["name"]
        if raw_name is None or not str(raw_name).strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="商品名称不能为空"
            )
        new_name = str(raw_name).strip()
        dup = db.scalar(
            select(BrandSpu).where(
                BrandSpu.brand_id == spu.brand_id,
                BrandSpu.name == new_name,
                BrandSpu.id != spu.id,
            )
        )
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"该品牌下已存在商品 '{new_name}'",
            )
        spu.name = new_name

    if "code" in updates:
        raw_code = updates["code"]
        spu.code = raw_code.strip() if isinstance(raw_code, str) and raw_code.strip() else None
    if "description" in updates:
        raw_desc = updates["description"]
        spu.description = (
            raw_desc.strip() if isinstance(raw_desc, str) and raw_desc.strip() else None
        )
    if "sort_order" in updates and updates["sort_order"] is not None:
        spu.sort_order = int(updates["sort_order"])
    if "is_active" in updates and updates["is_active"] is not None:
        spu.is_active = bool(updates["is_active"])
    spu.updated_by = current_user.id

    db.commit()
    db.refresh(spu)
    return BrandSpuOut.model_validate(spu)


@router.delete("/spus/{spu_id}", response_model=MessageResponse)
def delete_brand_spu(
    spu_id: int,
    current_user: User = Depends(require_permissions("brand:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    spu = db.scalar(select(BrandSpu).where(BrandSpu.id == spu_id))
    if spu is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="商品不存在")
    db.execute(update(Material).where(Material.spu_id == spu.id).values(spu_id=None))
    db.execute(update(CommentGroup).where(CommentGroup.spu_id == spu.id).values(spu_id=None))
    spu.name = tombstone_unique_value(spu.name, spu.id, 100)
    mark_soft_deleted(spu, current_user.id)
    db.commit()
    return MessageResponse(message="已删除商品")


@router.patch("/{brand_id}", response_model=BrandOut)
def update_brand(
    brand_id: int,
    body: BrandUpdateRequest,
    current_user: User = Depends(require_permissions("brand:update")),
    db: Session = Depends(get_db),
) -> BrandOut:
    updates = body.model_dump(exclude_unset=True)
    new_name: str | None = None
    if "name" in updates:
        raw_name = updates["name"]
        if raw_name is None or not str(raw_name).strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="品牌名称不能为空"
            )
        new_name = str(raw_name).strip()

    has_code_update = "code" in updates
    cleaned_code = (
        updates["code"].strip()
        if has_code_update and isinstance(updates["code"], str)
        else ""
    )
    auto_generated_code = has_code_update and not cleaned_code

    max_attempts = 10 if auto_generated_code else 1
    for _ in range(max_attempts):
        brand = db.scalar(select(Brand).where(Brand.id == brand_id))
        if brand is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="品牌不存在")

        if new_name is not None:
            dup = db.scalar(
                select(Brand).where(Brand.name == new_name, Brand.id != brand.id)
            )
            if dup is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"品牌名称 '{new_name}' 已存在",
                )
            brand.name = new_name

        if has_code_update:
            if not auto_generated_code:
                dup_code = db.scalar(
                    select(Brand).where(
                        func.lower(Brand.code) == cleaned_code.lower(),
                        Brand.id != brand.id,
                    )
                )
                if dup_code is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"品牌英文名 '{cleaned_code}' 已存在",
                    )
                brand.code = cleaned_code
            else:
                brand.code = generate_unique_brand_code(
                    db, brand.name, exclude_brand_id=brand.id
                )

        if "logo_text" in updates:
            raw_logo = updates["logo_text"]
            brand.logo_text = (
                raw_logo.strip() if isinstance(raw_logo, str) and raw_logo.strip() else None
            )
        if "accent_color" in updates:
            raw_color = updates["accent_color"]
            brand.accent_color = (
                raw_color.strip() if isinstance(raw_color, str) and raw_color.strip() else None
            )
        if "sort_order" in updates and updates["sort_order"] is not None:
            brand.sort_order = int(updates["sort_order"])
        if "is_active" in updates and updates["is_active"] is not None:
            brand.is_active = bool(updates["is_active"])
        brand.updated_by = current_user.id

        try:
            db.commit()
            db.refresh(brand)
            return BrandOut.model_validate(brand)
        except IntegrityError as exc:
            db.rollback()
            if (
                new_name is not None
                and db.scalar(
                    select(Brand).where(Brand.name == new_name, Brand.id != brand_id)
                )
                is not None
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"品牌名称 '{new_name}' 已存在",
                ) from exc
            if not auto_generated_code:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"品牌英文名 '{cleaned_code}' 已存在",
                ) from exc

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="品牌英文名生成冲突，请重试",
    )


@router.delete("/{brand_id}", response_model=MessageResponse)
def delete_brand(
    brand_id: int,
    current_user: User = Depends(require_permissions("brand:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    brand = db.scalar(select(Brand).where(Brand.id == brand_id))
    if brand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="品牌不存在")

    linked_models = (
        Material,
        PackagingOrder,
        CommentGroup,
        LiveRoom,
        FeishuNotificationGroup,
        CreatorAccount,
        VisibilityLog,
    )
    for model in linked_models:
        linked_id = db.scalar(select(model.id).where(model.brand_id == brand_id).limit(1))
        if linked_id is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该品牌下已有关联业务数据，无法删除，请改为停用",
            )

    now = utcnow_naive()
    child_spus = db.scalars(select(BrandSpu).where(BrandSpu.brand_id == brand.id)).all()
    for spu in child_spus:
        db.execute(update(Material).where(Material.spu_id == spu.id).values(spu_id=None))
        db.execute(update(CommentGroup).where(CommentGroup.spu_id == spu.id).values(spu_id=None))
        spu.name = tombstone_unique_value(spu.name, spu.id, 100)
        mark_soft_deleted(spu, current_user.id, now)
    brand.code = tombstone_unique_value(brand.code, brand.id, 64)
    brand.name = tombstone_unique_value(brand.name, brand.id, 100)
    mark_soft_deleted(brand, current_user.id, now)
    db.commit()
    return MessageResponse(message="已删除品牌")


@router.get("/{brand_id}/spus", response_model=list[BrandSpuOut])
def list_brand_spus(
    brand_id: int,
    include_inactive: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[BrandSpuOut]:
    can_manage = is_super_admin(current_user) or any(
        user_has_permissions(current_user, (perm,))
        for perm in ("brand:read", "brand:create", "brand:update", "brand:delete")
    )
    if not can_manage and brand_id not in get_user_brand_ids(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权访问该品牌的商品",
        )

    brand = db.scalar(select(Brand).where(Brand.id == brand_id))
    if brand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="品牌不存在")

    stmt = select(BrandSpu).where(BrandSpu.brand_id == brand_id)
    if not (include_inactive and can_manage):
        stmt = stmt.where(BrandSpu.is_active.is_(True))

    rows = db.scalars(
        stmt.order_by(BrandSpu.sort_order.asc(), BrandSpu.id.asc())
    ).all()
    return [BrandSpuOut.model_validate(s) for s in rows]


@router.post(
    "/{brand_id}/spus",
    response_model=BrandSpuOut,
    status_code=status.HTTP_201_CREATED,
)
def create_brand_spu(
    brand_id: int,
    body: BrandSpuCreateRequest,
    current_user: User = Depends(require_permissions("brand:create")),
    db: Session = Depends(get_db),
) -> BrandSpuOut:
    brand = db.scalar(select(Brand).where(Brand.id == brand_id))
    if brand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="品牌不存在")

    name = body.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="商品名称不能为空"
        )

    dup = db.scalar(
        select(BrandSpu).where(BrandSpu.brand_id == brand_id, BrandSpu.name == name)
    )
    if dup is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"该品牌下已存在商品 '{name}'",
        )

    if body.sort_order is not None:
        sort_order = body.sort_order
    else:
        max_sort = db.scalar(
            select(func.max(BrandSpu.sort_order)).where(BrandSpu.brand_id == brand_id)
        )
        sort_order = (max_sort + 1) if max_sort is not None else 1

    spu = BrandSpu(
        brand_id=brand_id,
        name=name,
        code=body.code.strip() if body.code and body.code.strip() else None,
        description=(
            body.description.strip()
            if body.description and body.description.strip()
            else None
        ),
        sort_order=sort_order,
        is_active=body.is_active,
        created_by=current_user.id,
    )
    db.add(spu)
    db.commit()
    db.refresh(spu)
    return BrandSpuOut.model_validate(spu)


@router.put("/{brand_id}/spus/reorder", response_model=list[BrandSpuOut])
def reorder_brand_spus(
    brand_id: int,
    body: BrandSpuReorderRequest,
    current_user: User = Depends(require_permissions("brand:update")),
    db: Session = Depends(get_db),
) -> list[BrandSpuOut]:
    brand = db.scalar(select(Brand).where(Brand.id == brand_id))
    if brand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="品牌不存在")

    if len(body.spu_ids) != len(set(body.spu_ids)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="存在重复的商品 ID",
        )

    existing_spus = list(
        db.scalars(
            select(BrandSpu)
            .where(BrandSpu.brand_id == brand_id)
            .order_by(BrandSpu.sort_order.asc(), BrandSpu.id.asc())
        ).all()
    )
    spu_map = {s.id: s for s in existing_spus}
    if any(sid not in spu_map for sid in body.spu_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="包含不属于该品牌的商品 ID",
        )

    seen_ids = set(body.spu_ids)
    ordered_spus = [spu_map[sid] for sid in body.spu_ids] + [
        s for s in existing_spus if s.id not in seen_ids
    ]
    for idx, spu in enumerate(ordered_spus, start=1):
        spu.sort_order = idx
        spu.updated_by = current_user.id

    db.commit()
    rows = db.scalars(
        select(BrandSpu)
        .where(BrandSpu.brand_id == brand_id)
        .order_by(BrandSpu.sort_order.asc(), BrandSpu.id.asc())
    ).all()
    return [BrandSpuOut.model_validate(s) for s in rows]


@router.post("/{brand_id}/spus/batch", response_model=BrandSpuBatchImportResponse)
def batch_import_brand_spus(
    brand_id: int,
    body: BrandSpuBatchImportRequest,
    current_user: User = Depends(require_permissions("brand:create")),
    db: Session = Depends(get_db),
) -> BrandSpuBatchImportResponse:
    brand = db.scalar(select(Brand).where(Brand.id == brand_id))
    if brand is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="品牌不存在")

    raw_lines: list[str] = []
    if body.lines:
        raw_lines.extend(str(line) for line in body.lines)
    if body.text:
        raw_lines.extend(body.text.splitlines())

    existing_names = set(
        db.scalars(select(BrandSpu.name).where(BrandSpu.brand_id == brand_id)).all()
    )
    max_sort = db.scalar(
        select(func.max(BrandSpu.sort_order)).where(BrandSpu.brand_id == brand_id)
    )
    next_sort = (max_sort + 1) if max_sort is not None else 1

    created: list[BrandSpu] = []
    skipped: list[str] = []

    for raw in raw_lines:
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split("|", 2)]
        name = parts[0][:100].strip()
        if not name:
            continue
        raw_code = parts[1][:64].strip() if len(parts) >= 2 and parts[1] else ""
        code = raw_code or None
        raw_desc = parts[2][:255].strip() if len(parts) >= 3 and parts[2] else ""
        description = raw_desc or None

        if name in existing_names:
            skipped.append(name)
            continue

        spu = BrandSpu(
            brand_id=brand_id,
            name=name,
            code=code,
            description=description,
            sort_order=next_sort,
            is_active=True,
            created_by=current_user.id,
        )
        next_sort += 1
        db.add(spu)
        created.append(spu)
        existing_names.add(name)

    if created:
        db.commit()
        for spu in created:
            db.refresh(spu)

    return BrandSpuBatchImportResponse(
        created=[BrandSpuOut.model_validate(s) for s in created],
        skipped=skipped,
    )
