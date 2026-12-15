from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    assert_brand_access,
    get_current_user_with_query_token,
    get_db,
    is_admin_or_super,
    require_any_permission,
    require_permissions,
    resolve_list_brand_filter,
    resolve_target_brand_id,
)
from app.config import settings
from app.core.rbac import (
    assert_comment_group_access,
    can_view_all_comments,
    user_has_permissions,
)
from app.models.auth import Brand, BrandSpu, User
from app.models.base import mark_soft_deleted, utcnow_naive
from app.models.packaging import CommentGroup, CommentItem, Material
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.packaging import (
    BatchCommentPickPreviewRequest,
    BatchCommentPickPreviewResponse,
    CommentGroupCreateRequest,
    CommentGroupOut,
    CommentGroupUpdateRequest,
    CommentItemBatchCreateRequest,
    CommentItemBatchIdsRequest,
    CommentItemBatchImportResponse,
    CommentItemBatchStatusRequest,
    CommentItemOut,
    CommentItemUpdateRequest,
    CommentPickPreviewRequest,
    CommentPickPreviewResponse,
    GroupShortageItem,
    MaterialCommentPickPreviewItem,
)
from app.services.packaging import (
    PREFIX_NUM_PATTERN,
    _normalize_group_allocations,
    select_comments_multi,
)

router = APIRouter(prefix="/comments", tags=["comments"])

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/groups", response_model=list[CommentGroupOut])
def list_comment_groups(
    package_type: Optional[str] = Query(default=None),
    brand_id: Optional[int] = Query(default=None),
    spu_id: Optional[int] = Query(default=None),
    current_user: User = Depends(require_any_permission("comment:read", "material:read", "order:create", "automation:create", "automation:update")),
    db: Session = Depends(get_db),
) -> list[CommentGroupOut]:
    allowed_brands = resolve_list_brand_filter(current_user, brand_id)

    stmt = select(CommentGroup).order_by(CommentGroup.id.asc())
    if not can_view_all_comments(current_user):
        stmt = stmt.where(CommentGroup.created_by == current_user.id)
    if allowed_brands is not None:
        stmt = stmt.where(CommentGroup.brand_id.in_(allowed_brands))
    if spu_id is not None:
        stmt = stmt.where(CommentGroup.spu_id == spu_id)
    if package_type:
        stmt = stmt.where(CommentGroup.package_type == package_type)
    groups = db.scalars(stmt).all()

    counts = dict(
        db.execute(
            select(CommentItem.group_id, func.count(CommentItem.id)).group_by(
                CommentItem.group_id
            )
        ).all()
    )
    active_counts = dict(
        db.execute(
            select(CommentItem.group_id, func.count(CommentItem.id))
            .where(CommentItem.is_active.is_(True))
            .group_by(CommentItem.group_id)
        ).all()
    )

    out: list[CommentGroupOut] = []
    for g in groups:
        item = CommentGroupOut.model_validate(g)
        item.item_count = int(counts.get(g.id, 0))
        item.active_item_count = int(active_counts.get(g.id, 0))
        out.append(item)
    return out


@router.post(
    "/groups", response_model=CommentGroupOut, status_code=status.HTTP_201_CREATED
)
def create_comment_group(
    body: CommentGroupCreateRequest,
    current_user: User = Depends(require_permissions("comment:create")),
    db: Session = Depends(get_db),
) -> CommentGroupOut:
    name = body.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="评论分组名称不能为空"
        )

    target_brand_id = resolve_target_brand_id(db, current_user, body.brand_id)
    if body.spu_id is not None:
        spu = db.scalar(select(BrandSpu).where(BrandSpu.id == body.spu_id))
        if spu is None or spu.brand_id != target_brand_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选商品不存在或不属于当前品牌",
            )

    existing = db.scalar(
        select(CommentGroup).where(
            CommentGroup.brand_id == target_brand_id,
            CommentGroup.package_type == body.package_type,
            CommentGroup.created_by == current_user.id,
            CommentGroup.name == name,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="该品牌下同类型评论分组名称已存在"
        )
    group = CommentGroup(
        name=name,
        package_type=body.package_type,
        description=body.description,
        brand_id=target_brand_id,
        spu_id=body.spu_id,
        created_by=current_user.id,
    )
    db.add(group)
    group.updated_by = current_user.id
    group.updated_at = utcnow_naive()
    db.commit()
    db.refresh(group)
    out = CommentGroupOut.model_validate(group)
    out.item_count = 0
    out.active_item_count = 0
    return out


@router.patch("/groups/{group_id}", response_model=CommentGroupOut)
def update_comment_group(
    group_id: int,
    body: CommentGroupUpdateRequest,
    current_user: User = Depends(require_permissions("comment:update")),
    db: Session = Depends(get_db),
) -> CommentGroupOut:
    group = db.scalar(select(CommentGroup).where(CommentGroup.id == group_id))
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在")

    assert_brand_access(current_user, group.brand_id)
    assert_comment_group_access(current_user, group.created_by)

    updates = body.model_dump(exclude_unset=True)
    target_brand_id = group.brand_id

    if "brand_id" in updates:
        if updates["brand_id"] is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="所属品牌不能为空"
            )
        new_brand_id = int(updates["brand_id"])
        brand = db.scalar(select(Brand).where(Brand.id == new_brand_id))
        if brand is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="所属品牌不存在"
            )
        assert_brand_access(current_user, new_brand_id)
        target_brand_id = new_brand_id
        group.brand_id = new_brand_id

    target_name = group.name
    if "name" in updates:
        raw_name = updates["name"]
        if raw_name is None or not str(raw_name).strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="评论分组名称不能为空"
            )
        target_name = str(raw_name).strip()

    if "name" in updates or "brand_id" in updates:
        dup = db.scalar(
            select(CommentGroup).where(
                CommentGroup.brand_id == target_brand_id,
                CommentGroup.package_type == group.package_type,
                CommentGroup.created_by == group.created_by,
                CommentGroup.name == target_name,
                CommentGroup.id != group.id,
            )
        )
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="该品牌下同类型评论分组名称已存在"
            )
        group.name = target_name

    if "description" in updates:
        desc = updates["description"]
        group.description = (
            desc.strip() if isinstance(desc, str) and desc.strip() else None
        )

    if "spu_id" in updates:
        new_spu_id = updates["spu_id"]
        if new_spu_id is None:
            group.spu_id = None
        else:
            spu = db.scalar(select(BrandSpu).where(BrandSpu.id == int(new_spu_id)))
            if spu is None or spu.brand_id != target_brand_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="所选商品不存在或不属于当前品牌",
                )
            group.spu_id = spu.id
    elif "brand_id" in updates and group.spu_id is not None:
        existing_spu = db.scalar(select(BrandSpu).where(BrandSpu.id == group.spu_id))
        if existing_spu is None or existing_spu.brand_id != target_brand_id:
            group.spu_id = None

    group.updated_by = current_user.id
    group.updated_at = utcnow_naive()
    db.commit()
    db.refresh(group)
    item_count = int(
        db.scalar(
            select(func.count(CommentItem.id)).where(CommentItem.group_id == group.id)
        )
        or 0
    )
    active_item_count = int(
        db.scalar(
            select(func.count(CommentItem.id)).where(
                CommentItem.group_id == group.id, CommentItem.is_active.is_(True)
            )
        )
        or 0
    )
    out = CommentGroupOut.model_validate(group)
    out.item_count = item_count
    out.active_item_count = active_item_count
    return out


@router.delete("/groups/{group_id}", response_model=MessageResponse)
def delete_comment_group(
    group_id: int,
    current_user: User = Depends(require_permissions("comment:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    group = db.scalar(select(CommentGroup).where(CommentGroup.id == group_id))
    if group is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在")
    assert_brand_access(current_user, group.brand_id)
    assert_comment_group_access(current_user, group.created_by)
    now = utcnow_naive()
    child_items = db.scalars(select(CommentItem).where(CommentItem.group_id == group.id)).all()
    for child in child_items:
        mark_soft_deleted(child, current_user.id, now)
    mark_soft_deleted(group, current_user.id, now)
    db.commit()
    return MessageResponse(message="已删除评论分组")


@router.get("/items", response_model=PaginatedResponse[CommentItemOut])
def list_comment_items(
    group_id: Optional[int] = Query(default=None),
    brand_id: Optional[int] = Query(default=None),
    package_type: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
    current_user: User = Depends(require_any_permission("comment:read", "material:read", "order:create", "automation:create", "automation:update")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[CommentItemOut]:
    allowed_brands = resolve_list_brand_filter(current_user, brand_id)

    stmt = select(CommentItem).options(selectinload(CommentItem.group))
    count_stmt = select(func.count(CommentItem.id))

    if group_id is not None:
        group = db.scalar(select(CommentGroup).where(CommentGroup.id == group_id))
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
            )
        assert_brand_access(current_user, group.brand_id)
        assert_comment_group_access(current_user, group.created_by)
        if allowed_brands is not None and group.brand_id not in allowed_brands:
            return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)
        stmt = stmt.where(CommentItem.group_id == group_id)
        count_stmt = count_stmt.where(CommentItem.group_id == group_id)
    elif allowed_brands is not None or not can_view_all_comments(current_user):
        stmt = stmt.join(CommentGroup, CommentItem.group_id == CommentGroup.id)
        count_stmt = count_stmt.join(CommentGroup, CommentItem.group_id == CommentGroup.id)
        if allowed_brands is not None:
            stmt = stmt.where(CommentGroup.brand_id.in_(allowed_brands))
            count_stmt = count_stmt.where(CommentGroup.brand_id.in_(allowed_brands))
        if not can_view_all_comments(current_user):
            stmt = stmt.where(CommentGroup.created_by == current_user.id)
            count_stmt = count_stmt.where(CommentGroup.created_by == current_user.id)

    if package_type:
        stmt = stmt.where(CommentItem.package_type == package_type)
        count_stmt = count_stmt.where(CommentItem.package_type == package_type)

    if search and search.strip():
        like_term = f"%{_escape_like(search.strip())}%"
        stmt = stmt.where(CommentItem.content.ilike(like_term, escape="\\"))
        count_stmt = count_stmt.where(CommentItem.content.ilike(like_term, escape="\\"))

    if is_active is not None:
        stmt = stmt.where(CommentItem.is_active.is_(is_active))
        count_stmt = count_stmt.where(CommentItem.is_active.is_(is_active))

    total = int(db.scalar(count_stmt) or 0)
    rows = db.scalars(
        stmt.order_by(CommentItem.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return PaginatedResponse(
        items=[CommentItemOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/items",
    response_model=list[CommentItemOut],
    status_code=status.HTTP_201_CREATED,
)
async def create_comment_items(
    request: Request,
    current_user: User = Depends(require_permissions("comment:create")),
    db: Session = Depends(get_db),
) -> list[CommentItemOut]:
    content_type = (request.headers.get("content-type") or "").lower()

    if "multipart/form-data" in content_type:
        form = await request.form()
        raw_group_id = form.get("group_id")
        if not raw_group_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="缺少 group_id"
            )
        try:
            group_id = int(str(raw_group_id))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="group_id 格式错误"
            ) from exc

        group = db.scalar(select(CommentGroup).where(CommentGroup.id == group_id))
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
            )
        assert_brand_access(current_user, group.brand_id)
        assert_comment_group_access(current_user, group.created_by)

        package_type = str(form.get("package_type") or group.package_type).strip()
        if package_type != group.package_type:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"评论类型 {package_type} 与分组类型 {group.package_type} 不一致",
            )

        text_content = str(form.get("content") or "").strip()
        reply_content = str(form.get("reply_content") or "").strip() or None
        upload_file = form.get("image")
        saved_filename: str | None = None

        if upload_file is not None and hasattr(upload_file, "read"):
            orig_name = getattr(upload_file, "filename", "") or ""
            ext = Path(orig_name).suffix.lower()
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="仅支持 .png / .jpg / .jpeg / .webp 格式配图",
                )
            data = await upload_file.read()
            if len(data) > MAX_IMAGE_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="配图文件大小不能超过 5MB",
                )
            if not data:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="上传图片为空文件"
                )
            saved_filename = f"{uuid.uuid4().hex}{ext}"
            dest = settings.upload_path / saved_filename
            dest.write_bytes(data)

        if not text_content and not saved_filename:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="请填写评论内容或上传配图",
            )

        item = CommentItem(
            group_id=group.id,
            package_type=package_type,
            content=text_content or "[图片评论]",
            reply_content=reply_content,
            image_path=saved_filename,
            is_active=True,
            created_by=current_user.id,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        _ = item.group
        return [CommentItemOut.model_validate(item)]

    # JSON batch/single import
    try:
        raw_json = await request.json()
        body = CommentItemBatchCreateRequest.model_validate(raw_json)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"请求参数错误: {exc}"
        ) from exc

    group = db.scalar(select(CommentGroup).where(CommentGroup.id == body.group_id))
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
        )
    assert_brand_access(current_user, group.brand_id)
    assert_comment_group_access(current_user, group.created_by)

    if body.package_type != group.package_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"评论类型 {body.package_type} 与分组类型 {group.package_type} 不一致",
        )

    lines: list[str] = []
    if body.contents:
        for line in body.contents:
            cleaned = str(line).strip()
            if cleaned:
                lines.append(cleaned)
    if body.content:
        for line in body.content.splitlines():
            cleaned = line.strip()
            if cleaned:
                lines.append(cleaned)

    if not lines:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="请至少提供一条有效评论"
        )

    reply_content = (
        (body.reply_content.strip() or None)
        if isinstance(body.reply_content, str)
        else None
    )
    created: list[CommentItem] = []
    for line in lines:
        item = CommentItem(
            group_id=group.id,
            package_type=group.package_type,
            content=line,
            reply_content=reply_content,
            is_active=True,
            created_by=current_user.id,
        )
        db.add(item)
        created.append(item)

    db.commit()
    for item in created:
        db.refresh(item)
        _ = item.group
    return [CommentItemOut.model_validate(item) for item in created]


@router.post(
    "/items/batch-import",
    response_model=CommentItemBatchImportResponse,
    status_code=status.HTTP_201_CREATED,
)
def batch_import_crude_comments(
    body: CommentItemBatchCreateRequest,
    current_user: User = Depends(require_permissions("comment:create")),
    db: Session = Depends(get_db),
) -> CommentItemBatchImportResponse:
    group = db.scalar(select(CommentGroup).where(CommentGroup.id == body.group_id))
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
        )
    assert_brand_access(current_user, group.brand_id)
    assert_comment_group_access(current_user, group.created_by)

    if group.package_type != "crude":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="仅文评纯文本分组支持批量文本导入",
        )

    raw_lines: list[str] = []
    if body.contents:
        raw_lines.extend(str(line) for line in body.contents)
    if body.content:
        raw_lines.extend(body.content.splitlines())

    existing_contents = {
        c.strip()
        for c in db.scalars(
            select(CommentItem.content).where(CommentItem.group_id == group.id)
        ).all()
        if isinstance(c, str) and c.strip()
    }

    seen_in_batch: set[str] = set()
    to_insert: list[str] = []
    skipped_dup = 0
    for raw in raw_lines:
        cleaned = PREFIX_NUM_PATTERN.sub("", str(raw).strip()).strip()
        if not cleaned:
            continue
        if cleaned in existing_contents or cleaned in seen_in_batch:
            skipped_dup += 1
            continue
        seen_in_batch.add(cleaned)
        to_insert.append(cleaned)

    if not to_insert and skipped_dup == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="请至少提供一条有效评论"
        )

    reply_content = (
        (body.reply_content.strip() or None)
        if isinstance(body.reply_content, str)
        else None
    )
    created: list[CommentItem] = []
    for line in to_insert:
        item = CommentItem(
            group_id=group.id,
            package_type="crude",
            content=line,
            reply_content=reply_content,
            is_active=True,
            created_by=current_user.id,
        )
        db.add(item)
        created.append(item)

    db.commit()
    for item in created:
        db.refresh(item)
        _ = item.group
    return CommentItemBatchImportResponse(
        items=[CommentItemOut.model_validate(item) for item in created],
        imported_count=len(created),
        skipped_duplicate_count=skipped_dup,
    )


@router.post("/items/batch-delete", response_model=MessageResponse)
def batch_delete_comment_items(
    body: CommentItemBatchIdsRequest,
    current_user: User = Depends(require_permissions("comment:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    ids = list(dict.fromkeys(int(i) for i in body.item_ids))
    items = list(
        db.scalars(
            select(CommentItem)
            .options(selectinload(CommentItem.group))
            .where(CommentItem.id.in_(ids))
        ).all()
    )
    if not items:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应评论条目")
    for item in items:
        assert_brand_access(current_user, item.group.brand_id if item.group else None)
        assert_comment_group_access(current_user, item.group.created_by if item.group else None)
    now = utcnow_naive()
    for item in items:
        mark_soft_deleted(item, current_user.id, now)
    db.commit()
    return MessageResponse(message=f"已批量删除 {len(items)} 条评论")


@router.post("/items/batch-status", response_model=MessageResponse)
def batch_update_comment_items_status(
    body: CommentItemBatchStatusRequest,
    current_user: User = Depends(require_permissions("comment:update")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    ids = list(dict.fromkeys(int(i) for i in body.item_ids))
    items = list(
        db.scalars(
            select(CommentItem)
            .options(selectinload(CommentItem.group))
            .where(CommentItem.id.in_(ids))
        ).all()
    )
    if not items:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到对应评论条目")
    for item in items:
        assert_brand_access(current_user, item.group.brand_id if item.group else None)
        assert_comment_group_access(current_user, item.group.created_by if item.group else None)
    now = utcnow_naive()
    for item in items:
        item.is_active = body.is_active
        item.updated_by = current_user.id
        item.updated_at = now
    db.commit()
    action_txt = "启用" if body.is_active else "停用"
    return MessageResponse(message=f"已批量{action_txt} {len(items)} 条评论")


@router.patch("/items/{item_id}", response_model=CommentItemOut)
async def update_comment_item(
    item_id: int,
    request: Request,
    current_user: User = Depends(require_permissions("comment:update")),
    db: Session = Depends(get_db),
) -> CommentItemOut:
    item = db.scalar(
        select(CommentItem)
        .options(selectinload(CommentItem.group))
        .where(CommentItem.id == item_id)
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="评论条目不存在")
    assert_brand_access(current_user, item.group.brand_id if item.group else None)
    assert_comment_group_access(current_user, item.group.created_by if item.group else None)

    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        if "content" in form:
            text_val = str(form.get("content") or "").strip()
            if not text_val and not item.image_path and "image" not in form:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="评论内容不能为空"
                )
            if text_val:
                item.content = text_val
        if "reply_content" in form:
            item.reply_content = str(form.get("reply_content") or "").strip() or None
        if "is_active" in form:
            raw_active = str(form.get("is_active") or "").strip().lower()
            item.is_active = raw_active in ("true", "1", "yes")
        if str(form.get("remove_image") or "").strip().lower() in ("true", "1"):
            item.image_path = None
        upload_file = form.get("image")
        if upload_file is not None and hasattr(upload_file, "read"):
            orig_name = getattr(upload_file, "filename", "") or ""
            ext = Path(orig_name).suffix.lower()
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="仅支持 .png / .jpg / .jpeg / .webp 格式配图",
                )
            data = await upload_file.read()
            if len(data) > MAX_IMAGE_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="配图文件大小不能超过 5MB",
                )
            if not data:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="上传图片为空文件"
                )
            saved_filename = f"{uuid.uuid4().hex}{ext}"
            dest = settings.upload_path / saved_filename
            dest.write_bytes(data)
            item.image_path = saved_filename
    else:
        try:
            raw_json = await request.json()
            body = CommentItemUpdateRequest.model_validate(raw_json)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=f"请求参数错误: {exc}"
            ) from exc
        if body.content is not None:
            cleaned = body.content.strip()
            if not cleaned and not item.image_path:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail="评论内容不能为空"
                )
            if cleaned:
                item.content = cleaned
        if "reply_content" in body.model_fields_set:
            item.reply_content = (
                (body.reply_content.strip() or None)
                if isinstance(body.reply_content, str)
                else None
            )
        if body.is_active is not None:
            item.is_active = body.is_active
        if body.remove_image:
            item.image_path = None

    item.updated_by = current_user.id
    item.updated_at = utcnow_naive()
    db.commit()
    db.refresh(item)
    _ = item.group
    return CommentItemOut.model_validate(item)


@router.delete("/items/{item_id}", response_model=MessageResponse)
def delete_comment_item(
    item_id: int,
    current_user: User = Depends(require_permissions("comment:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    item = db.scalar(
        select(CommentItem)
        .options(selectinload(CommentItem.group))
        .where(CommentItem.id == item_id)
    )
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="评论条目不存在")
    assert_brand_access(current_user, item.group.brand_id if item.group else None)
    assert_comment_group_access(current_user, item.group.created_by if item.group else None)
    mark_soft_deleted(item, current_user.id)
    db.commit()
    return MessageResponse(message="已删除评论条目")


@router.get("/images/{filename}")
def get_comment_image(
    filename: str,
    current_user: User = Depends(get_current_user_with_query_token),
    db: Session = Depends(get_db),
) -> FileResponse:
    if not user_has_permissions(current_user, ("material:read",)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Missing required permission(s): material:read",
        )

    # Strict filename & path-traversal validation (reject null bytes and non-safe chars before touching Path)
    if (
        not filename
        or "\x00" in filename
        or filename in (".", "..")
        or not re.fullmatch(r"[A-Za-z0-9._-]+", filename)
        or os.path.basename(filename) != filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="非法文件名"
        )

    owner = db.scalar(
        select(CommentItem)
        .options(selectinload(CommentItem.group))
        .where(CommentItem.image_path == filename)
    )
    if owner is not None and owner.group is not None:
        assert_brand_access(current_user, owner.group.brand_id)

    upload_root = settings.upload_path.resolve()
    target_path = (upload_root / filename).resolve()
    if target_path.parent != upload_root or not target_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="图片不存在")

    return FileResponse(
        path=target_path,
        headers={"Cache-Control": "private, max-age=604800, immutable"},
    )


@router.post("/pick-preview", response_model=CommentPickPreviewResponse)
def pick_preview_comments(
    body: CommentPickPreviewRequest,
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> CommentPickPreviewResponse:
    raw_allocs = (
        [a.model_dump() for a in body.group_allocations]
        if body.group_allocations
        else None
    )
    normalized_allocs = _normalize_group_allocations(raw_allocs)
    if not normalized_allocs:
        if body.group_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="请选择至少一个评论分组"
            )
        normalized_allocs = [(int(body.group_id), int(body.count))]

    total_requested = sum(cnt for _, cnt in normalized_allocs)
    if total_requested > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="单次抽评总条数不能超过 200 条",
        )

    resolved_allocations: list[tuple[CommentGroup, int]] = []
    for gid, cnt in normalized_allocs:
        group = db.scalar(select(CommentGroup).where(CommentGroup.id == gid))
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
            )
        assert_brand_access(current_user, group.brand_id)
        assert_comment_group_access(current_user, group.created_by)
        resolved_allocations.append((group, cnt))

    mat: Material | None = None
    if body.material_id is not None:
        mat = db.scalar(select(Material).where(Material.id == body.material_id))
    elif body.photo_id:
        mat = db.scalar(select(Material).where(Material.photo_id == body.photo_id.strip()))
    if mat is not None:
        assert_brand_access(current_user, mat.brand_id)

    result = select_comments_multi(
        db,
        allocations=resolved_allocations,
        material_id=body.material_id,
        photo_id=body.photo_id,
        exclude_ids=body.exclude_ids,
    )
    return CommentPickPreviewResponse(
        material_id=result["material_id"],
        items=[CommentItemOut.model_validate(c) for c in result["items"]],
        fresh_count=result["fresh_count"],
        reused_count=result["reused_count"],
        exhausted_fresh=result["exhausted_fresh"],
        group_shortages=[
            GroupShortageItem.model_validate(s) for s in result["group_shortages"]
        ],
    )


@router.post("/batch-pick-preview", response_model=BatchCommentPickPreviewResponse)
def batch_pick_preview_comments(
    body: BatchCommentPickPreviewRequest,
    current_user: User = Depends(require_permissions("order:create")),
    db: Session = Depends(get_db),
) -> BatchCommentPickPreviewResponse:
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

    raw_allocs = (
        [a.model_dump() for a in body.group_allocations]
        if body.group_allocations
        else None
    )
    normalized_allocs = _normalize_group_allocations(raw_allocs)
    if not normalized_allocs:
        if body.group_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="请选择至少一个评论分组"
            )
        normalized_allocs = [(int(body.group_id), int(body.count))]

    total_requested = sum(cnt for _, cnt in normalized_allocs)
    if total_requested > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="单次抽评总条数不能超过 200 条",
        )

    resolved_allocations: list[tuple[CommentGroup, int]] = []
    for gid, cnt in normalized_allocs:
        group = db.scalar(select(CommentGroup).where(CommentGroup.id == gid))
        if group is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="评论分组不存在"
            )
        assert_brand_access(current_user, group.brand_id)
        assert_comment_group_access(current_user, group.created_by)
        resolved_allocations.append((group, cnt))

    mat_rows = list(
        db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all()
    )
    mat_map = {m.photo_id: m for m in mat_rows}
    for mat in mat_rows:
        assert_brand_access(current_user, mat.brand_id)

    results: dict[str, MaterialCommentPickPreviewItem] = {}
    for pid in clean_ids:
        mat = mat_map.get(pid)
        picked = select_comments_multi(
            db,
            allocations=resolved_allocations,
            material_id=mat.id if mat is not None else None,
            photo_id=pid,
            exclude_ids=body.exclude_ids_by_photo.get(pid) or None,
        )
        results[pid] = MaterialCommentPickPreviewItem(
            photo_id=pid,
            material_id=picked["material_id"],
            items=[CommentItemOut.model_validate(c) for c in picked["items"]],
            fresh_count=picked["fresh_count"],
            reused_count=picked["reused_count"],
            exhausted_fresh=picked["exhausted_fresh"],
            group_shortages=[
                GroupShortageItem.model_validate(s) for s in picked["group_shortages"]
            ],
        )

    return BatchCommentPickPreviewResponse(results=results)
