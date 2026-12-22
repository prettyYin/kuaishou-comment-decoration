from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    assert_not_pure_viewer,
    get_current_user,
    get_current_user_with_query_token,
    get_db,
    get_demo_brand_ids,
    is_pure_viewer,
)
from app.config import settings
from app.core.rbac import DEMO_BRAND_CODE, get_user_permissions, get_user_role_codes, user_has_permissions
from app.core.security import (
    create_access_token,
    evaluate_password_strength,
    hash_password,
    verify_password,
)
from app.models.auth import Role, User
from app.models.base import utcnow_naive
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    UserProfile,
    UserSelfUpdateRequest,
)
from app.schemas.brand import BrandBrief

router = APIRouter(prefix="/auth", tags=["auth"])

AVATAR_ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
AVATAR_MAX_BYTES = 2 * 1024 * 1024


def _avatar_dir() -> Path:
    d = (settings.upload_path / "avatars").resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_delete_avatar(avatar_path: str | None) -> None:
    if not avatar_path:
        return
    if "/" in avatar_path or "\\" in avatar_path or ".." in avatar_path:
        return
    try:
        target = (_avatar_dir() / avatar_path).resolve()
        if target.parent == _avatar_dir() and target.is_file():
            target.unlink()
    except OSError:
        pass


def build_user_profile(user: User) -> UserProfile:
    pure_viewer = is_pure_viewer(user)
    if pure_viewer:
        sorted_brands = [b for b in sorted(user.brands, key=lambda b: (b.sort_order, b.id)) if b.code == DEMO_BRAND_CODE]
        brand_ids = sorted({int(x) for x in (getattr(user, "_demo_brand_ids", None) or [b.id for b in sorted_brands])})
    else:
        sorted_brands = [b for b in sorted(user.brands, key=lambda b: (b.sort_order, b.id)) if b.code != DEMO_BRAND_CODE]
        brand_ids = sorted({b.id for b in sorted_brands})
    avatar_url = f"/api/v1/auth/avatars/{user.avatar_path}" if user.avatar_path else None
    return UserProfile(
        clip_lab_dev=settings.CLIP_LAB_DEV and user_has_permissions(user, ("clip_lab:read", "clip_lab:annotate")),
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        avatar_path=user.avatar_path,
        avatar_url=avatar_url,
        is_active=user.is_active,
        must_change_password=False if pure_viewer else user.must_change_password,
        is_deleted=user.is_deleted,
        roles=get_user_role_codes(user),
        role_ids=sorted(r.id for r in user.roles),
        permissions=get_user_permissions(user),
        brand_ids=brand_ids,
        brands=[BrandBrief.model_validate(b) for b in sorted_brands],
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> LoginResponse:
    user = db.scalar(
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.brands),
        )
        .where(User.username == payload.username.strip())
    )
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )
    if user.is_deleted:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="账号已被删除，无法登录",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="账号已被禁用，请联系管理员",
        )

    user.last_login_at = utcnow_naive()
    db.commit()
    db.refresh(user)
    if is_pure_viewer(user):
        setattr(user, "_demo_brand_ids", get_demo_brand_ids(db))

    role_codes = get_user_role_codes(user)
    token, expires_at = create_access_token(
        subject=user.id,
        username=user.username,
        roles=role_codes,
    )
    return LoginResponse(
        access_token=token,
        token_type="bearer",
        expires_at=expires_at,
        user=build_user_profile(user),
    )


@router.post("/change-password", response_model=UserProfile)
def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    assert_not_pure_viewer(current_user, "访客账号为只读演示账号，不允许修改密码")
    if not current_user.must_change_password:
        if not payload.old_password or not verify_password(
            payload.old_password, current_user.password_hash
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="当前密码不正确",
            )
    elif payload.old_password is not None:
        if not verify_password(payload.old_password, current_user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="当前密码不正确",
            )

    if evaluate_password_strength(payload.new_password) == "weak":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="密码强度过低，需达到「中等」及以上（至少8位且包含大小写字母、数字、特殊字符中的两类）",
        )

    if verify_password(payload.new_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="新密码不能与当前密码相同",
        )

    current_user.password_hash = hash_password(payload.new_password)
    current_user.must_change_password = False
    current_user.updated_by = current_user.id
    db.commit()
    db.refresh(current_user)
    return build_user_profile(current_user)


@router.get("/me", response_model=UserProfile)
def get_me(current_user: User = Depends(get_current_user)) -> UserProfile:
    return build_user_profile(current_user)


@router.patch("/me", response_model=UserProfile)
def update_me(
    payload: UserSelfUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    assert_not_pure_viewer(current_user, "访客账号为只读演示账号，不允许修改个人资料")
    cleaned_name = payload.display_name.strip()
    if not cleaned_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="昵称不能为空",
        )
    current_user.display_name = cleaned_name
    current_user.updated_by = current_user.id
    db.commit()
    db.refresh(current_user)
    return build_user_profile(current_user)


@router.post("/me/avatar", response_model=UserProfile)
async def upload_my_avatar(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    assert_not_pure_viewer(current_user, "访客账号为只读演示账号，不允许上传头像")
    raw_name = (file.filename or "").strip()
    ext = Path(raw_name).suffix.lower()
    if ext not in AVATAR_ALLOWED_EXTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="仅支持 PNG、JPG、JPEG、WEBP 格式的头像图片",
        )
    if file.content_type and not file.content_type.lower().startswith("image/"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="上传文件必须为图片格式",
        )
    data = await file.read()
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="上传的头像文件为空",
        )
    if len(data) > AVATAR_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="头像文件大小不能超过 2MB",
        )

    filename = f"avatar_{current_user.id}_{uuid.uuid4().hex[:12]}{ext}"
    target = _avatar_dir() / filename
    target.write_bytes(data)

    old_avatar = current_user.avatar_path
    current_user.avatar_path = filename
    current_user.updated_by = current_user.id
    db.commit()
    db.refresh(current_user)
    if old_avatar and old_avatar != filename:
        _safe_delete_avatar(old_avatar)
    return build_user_profile(current_user)


@router.delete("/me/avatar", response_model=UserProfile)
def delete_my_avatar(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    assert_not_pure_viewer(current_user, "访客账号为只读演示账号，不允许删除头像")
    old_avatar = current_user.avatar_path
    current_user.avatar_path = None
    current_user.updated_by = current_user.id
    db.commit()
    db.refresh(current_user)
    _safe_delete_avatar(old_avatar)
    return build_user_profile(current_user)


@router.get("/avatars/{filename}")
def get_avatar_file(
    filename: str,
    _: User = Depends(get_current_user_with_query_token),
) -> FileResponse:
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="头像不存在")
    avatar_root = _avatar_dir()
    target = (avatar_root / filename).resolve()
    if target.parent != avatar_root or not target.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="头像不存在")
    return FileResponse(target, headers={"Cache-Control": "private, max-age=86400"})


@router.post("/dismiss-password-reset", response_model=UserProfile)
def dismiss_password_reset(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfile:
    assert_not_pure_viewer(current_user)
    if current_user.must_change_password:
        current_user.must_change_password = False
        db.commit()
        db.refresh(current_user)
    return build_user_profile(current_user)
