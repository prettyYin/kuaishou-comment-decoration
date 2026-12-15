from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_db, require_permissions
from app.api.v1.auth import build_user_profile
from app.core.security import DEFAULT_USER_PASSWORD, hash_password
from app.models.auth import Brand, Permission, Role, User
from app.models.base import utcnow_naive
from app.schemas.auth import (
    PermissionResponse,
    RoleCreateRequest,
    RoleResponse,
    RoleUpdateRequest,
    UserCreateRequest,
    UserProfile,
    UserUpdateRequest,
)
from app.schemas.common import MessageResponse, PaginatedResponse

router = APIRouter(prefix="/rbac", tags=["rbac"])


def _build_role_response(role: Role) -> RoleResponse:
    return RoleResponse(
        id=role.id,
        code=role.code,
        name=role.name,
        description=role.description,
        is_system=role.is_system,
        permissions=sorted(p.code for p in role.permissions),
        permission_ids=sorted(p.id for p in role.permissions),
        created_at=role.created_at,
    )


def _resolve_roles(
    db: Session, role_ids: list[int] | None, role_codes: list[str] | None
) -> list[Role]:
    if role_ids is not None:
        if not role_ids:
            return []
        roles = list(
            db.scalars(
                select(Role)
                .options(selectinload(Role.permissions))
                .where(Role.id.in_(role_ids))
            ).all()
        )
        if len(roles) != len(set(role_ids)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="One or more role_ids do not exist.",
            )
        return roles

    if role_codes is not None:
        if not role_codes:
            return []
        roles = list(
            db.scalars(
                select(Role)
                .options(selectinload(Role.permissions))
                .where(Role.code.in_(role_codes))
            ).all()
        )
        if len(roles) != len(set(role_codes)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="One or more role_codes do not exist.",
            )
        return roles

    return []


def _resolve_permissions(
    db: Session,
    permission_ids: list[int] | None,
    permission_codes: list[str] | None,
) -> list[Permission]:
    if permission_ids is not None:
        if not permission_ids:
            return []
        perms = list(
            db.scalars(select(Permission).where(Permission.id.in_(permission_ids))).all()
        )
        if len(perms) != len(set(permission_ids)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="One or more permission_ids do not exist.",
            )
        return perms

    if permission_codes is not None:
        if not permission_codes:
            return []
        perms = list(
            db.scalars(select(Permission).where(Permission.code.in_(permission_codes))).all()
        )
        if len(perms) != len(set(permission_codes)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="One or more permission_codes do not exist.",
            )
        return perms

    return []


def _resolve_brands(db: Session, brand_ids: list[int] | None) -> list[Brand]:
    if brand_ids is None:
        return []
    if not brand_ids:
        return []
    brands = list(db.scalars(select(Brand).where(Brand.id.in_(brand_ids))).all())
    if len(brands) != len(set(brand_ids)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="One or more brand_ids do not exist.",
        )
    return brands


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/users", response_model=PaginatedResponse[UserProfile])
def list_users(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    search: str | None = Query(default=None),
    _: User = Depends(require_permissions("rbac:read")),
    db: Session = Depends(get_db),
) -> PaginatedResponse[UserProfile]:
    stmt = (
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.brands),
        )
        .where(User.is_deleted.is_(False))
    )
    count_stmt = select(func.count()).select_from(User).where(User.is_deleted.is_(False))

    if search and search.strip():
        kw = f"%{_escape_like(search.strip())}%"
        cond = User.username.ilike(kw, escape="\\") | User.display_name.ilike(kw, escape="\\")
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    total = db.scalar(count_stmt) or 0
    users = db.scalars(
        stmt.order_by(User.id.desc()).offset((page - 1) * page_size).limit(page_size)
    ).all()
    return PaginatedResponse[UserProfile](
        items=[build_user_profile(u) for u in users],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/users", response_model=UserProfile, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    current_user: User = Depends(require_permissions("rbac:create")),
    db: Session = Depends(get_db),
) -> UserProfile:
    username = payload.username.strip()
    exists = db.scalar(select(User).where(User.username == username))
    if exists is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{username}' already exists.",
        )

    roles = _resolve_roles(db, payload.role_ids, payload.role_codes)
    if any(r.code == "super_admin" for r in roles):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="超级管理员仅限唯一账号，不可分配给新用户",
        )
    brands = _resolve_brands(db, payload.brand_ids)
    raw_password = payload.password if payload.password is not None else DEFAULT_USER_PASSWORD
    is_pure_viewer = bool(roles) and all(r.code == "viewer" for r in roles)
    user = User(
        username=username,
        display_name=payload.display_name.strip(),
        password_hash=hash_password(raw_password),
        is_active=payload.is_active,
        must_change_password=False if is_pure_viewer else True,
        is_deleted=False,
        created_by=current_user.id,
    )
    user.roles = roles
    user.brands = brands
    db.add(user)
    db.commit()

    created = db.scalar(
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.brands),
        )
        .where(User.id == user.id)
    )
    assert created is not None
    return build_user_profile(created)


@router.patch("/users/{user_id}", response_model=UserProfile)
def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    current_user: User = Depends(require_permissions("rbac:update")),
    db: Session = Depends(get_db),
) -> UserProfile:
    user = db.scalar(
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.brands),
        )
        .where(User.id == user_id)
    )
    if user is None or user.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

    was_super = any(r.code == "super_admin" for r in user.roles)

    if payload.display_name is not None:
        user.display_name = payload.display_name.strip()
    if payload.is_active is not None:
        if user.id == current_user.id and not payload.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot deactivate your own active session account.",
            )
        if was_super and not payload.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="不可停用系统唯一超级管理员账号",
            )
        user.is_active = payload.is_active
    if payload.password is not None:
        user.password_hash = hash_password(payload.password)
        user.must_change_password = True
    if payload.role_ids is not None or payload.role_codes is not None:
        new_roles = _resolve_roles(db, payload.role_ids, payload.role_codes)
        will_be_super = any(r.code == "super_admin" for r in new_roles)
        if not was_super and will_be_super:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="超级管理员仅限唯一账号，不可分配给其他用户",
            )
        if was_super and not will_be_super:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="不可移除系统唯一超级管理员的超管角色",
            )
        user.roles = new_roles
        if bool(new_roles) and all(r.code == "viewer" for r in new_roles):
            user.must_change_password = False
    if payload.brand_ids is not None:
        user.brands = _resolve_brands(db, payload.brand_ids)

    user.updated_by = current_user.id
    db.commit()
    db.refresh(user)
    reloaded = db.scalar(
        select(User)
        .options(
            selectinload(User.roles).selectinload(Role.permissions),
            selectinload(User.brands),
        )
        .where(User.id == user.id)
    )
    assert reloaded is not None
    return build_user_profile(reloaded)


@router.delete("/users/{user_id}", response_model=MessageResponse)
def delete_user(
    user_id: int,
    current_user: User = Depends(require_permissions("rbac:delete")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    user = db.scalar(
        select(User).options(selectinload(User.roles)).where(User.id == user_id)
    )
    if user is None or user.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    if any(r.code == "super_admin" for r in user.roles):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不可删除系统超级管理员账号",
        )
    if user.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能删除当前登录账号",
        )
    if user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请先停用该用户后再执行删除",
        )

    user.is_deleted = True
    user.is_active = False
    user.deleted_at = utcnow_naive()
    user.deleted_by = current_user.id
    user.updated_by = current_user.id
    db.commit()
    return MessageResponse(message="用户已删除")


@router.get("/roles", response_model=list[RoleResponse])
def list_roles(
    _: User = Depends(require_permissions("rbac:read")),
    db: Session = Depends(get_db),
) -> list[RoleResponse]:
    roles = db.scalars(
        select(Role).options(selectinload(Role.permissions)).order_by(Role.id.asc())
    ).all()
    return [_build_role_response(r) for r in roles]


@router.post("/roles", response_model=RoleResponse, status_code=status.HTTP_201_CREATED)
def create_role(
    payload: RoleCreateRequest,
    current_user: User = Depends(require_permissions("rbac:create")),
    db: Session = Depends(get_db),
) -> RoleResponse:
    code = payload.code.strip()
    if code == "super_admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="super_admin 为系统唯一保留角色编码",
        )
    exists = db.scalar(select(Role).where(Role.code == code))
    if exists is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Role code '{code}' already exists.",
        )

    perms = _resolve_permissions(db, payload.permission_ids, payload.permission_codes)
    role = Role(
        code=code,
        name=payload.name.strip(),
        description=payload.description,
        is_system=False,
        created_by=current_user.id,
    )
    role.permissions = perms
    db.add(role)
    db.commit()
    db.refresh(role)
    return _build_role_response(role)


@router.patch("/roles/{role_id}", response_model=RoleResponse)
def update_role(
    role_id: int,
    payload: RoleUpdateRequest,
    current_user: User = Depends(require_permissions("rbac:update")),
    db: Session = Depends(get_db),
) -> RoleResponse:
    role = db.scalar(
        select(Role).options(selectinload(Role.permissions)).where(Role.id == role_id)
    )
    if role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found.")

    if payload.name is not None:
        role.name = payload.name.strip()
    if payload.description is not None:
        role.description = payload.description
    if payload.permission_ids is not None or payload.permission_codes is not None:
        if role.code == "super_admin":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot strip permissions from built-in super_admin role.",
            )
        role.permissions = _resolve_permissions(
            db, payload.permission_ids, payload.permission_codes
        )

    role.updated_by = current_user.id
    db.commit()
    db.refresh(role)
    return _build_role_response(role)


@router.get("/permissions", response_model=list[PermissionResponse])
def list_permissions(
    _: User = Depends(require_permissions("rbac:read")),
    db: Session = Depends(get_db),
) -> list[PermissionResponse]:
    perms = db.scalars(select(Permission).order_by(Permission.id.asc())).all()
    return [PermissionResponse.model_validate(p) for p in perms]
