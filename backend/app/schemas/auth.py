from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.brand import BrandBrief


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class UserProfile(BaseModel):
    clip_lab_dev: bool = False
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str
    avatar_path: Optional[str] = None
    avatar_url: Optional[str] = None
    is_active: bool
    must_change_password: bool = False
    is_deleted: bool = False
    roles: list[str] = Field(default_factory=list)
    role_ids: list[int] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    brand_ids: list[int] = Field(default_factory=list)
    brands: list[BrandBrief] = Field(default_factory=list)
    last_login_at: Optional[datetime] = None
    created_at: datetime


class UserSelfUpdateRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=64)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: datetime
    user: UserProfile


class ChangePasswordRequest(BaseModel):
    new_password: str = Field(min_length=1, max_length=128)
    old_password: Optional[str] = Field(default=None, max_length=128)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=1, max_length=100)
    password: Optional[str] = Field(default=None, min_length=6, max_length=128)
    is_active: bool = True
    role_ids: Optional[list[int]] = None
    role_codes: Optional[list[str]] = None
    brand_ids: Optional[list[int]] = None

    @field_validator("password", mode="before")
    @classmethod
    def normalize_blank_password(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return v


class UserUpdateRequest(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    is_active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=6, max_length=128)
    role_ids: Optional[list[int]] = None
    role_codes: Optional[list[str]] = None
    brand_ids: Optional[list[int]] = None

    @field_validator("password", mode="before")
    @classmethod
    def normalize_blank_password(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return v


class PermissionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    module: str


class RoleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    description: Optional[str] = None
    is_system: bool
    permissions: list[str] = Field(default_factory=list)
    permission_ids: list[int] = Field(default_factory=list)
    created_at: datetime


class RoleCreateRequest(BaseModel):
    code: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=255)
    permission_codes: Optional[list[str]] = None
    permission_ids: Optional[list[int]] = None


class RoleUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = Field(default=None, max_length=255)
    permission_codes: Optional[list[str]] = None
    permission_ids: Optional[list[int]] = None


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: Optional[int] = None
    username: Optional[str] = None
    display_name: Optional[str] = None
    operator_role: Optional[str] = None
    action: str
    action_label: str = ""
    action_description: str = ""
    resource_type: str
    resource_label: str = ""
    resource_id: Optional[str] = None
    method: str
    path: str
    ip_address: Optional[str] = None
    status_code: int
    request_summary: dict[str, Any] = Field(default_factory=dict)
    response_summary: Optional[dict[str, Any]] = None
    created_at: datetime
