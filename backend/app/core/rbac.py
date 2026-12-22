from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.auth import Brand, User

DEMO_BRAND_CODE = "demo_showcase"

# Canonical permissions for each module
PERMISSION_DEFINITIONS: list[tuple[str, str, str]] = [
    # 直播间监控
    ("live:read", "查看直播监控", "live"),
    ("live:create", "新增/导入直播间", "live"),
    ("live:update", "编辑直播间与监控设置", "live"),
    ("live:delete", "删除直播间", "live"),
    ("live:probe", "手动探测直播状态", "live"),
    # 飞书通知组
    ("feishu:read", "查看飞书通知组与日志", "feishu"),
    ("feishu:create", "新增飞书通知组", "feishu"),
    ("feishu:update", "编辑飞书通知组", "feishu"),
    ("feishu:delete", "删除飞书通知组", "feishu"),
    ("feishu:test", "测试推送Webhook", "feishu"),
    # 素材台账
    ("material:read", "查看个人素材台账", "material"),
    ("material:read_all", "查看全部用户台账与订单", "material"),
    ("material:create", "录入素材与查短链", "material"),
    ("material:update", "编辑素材与刷新短链", "material"),
    ("material:delete", "删除素材", "material"),
    ("rename:execute", "执行金牛素材打标", "material"),
    ("material:recover_tag", "确认补跑素材打标", "material"),
    ("clip_lab:read", "查看共享成片和处理进度", "clip_lab"),
    ("clip_lab:import", "导入成片与重试分析", "clip_lab"),
    ("clip_lab:annotate", "开发者标注与切点确认", "clip_lab"),
    ("clip_lab:export", "导出镜头片段", "clip_lab"),
    # 包装订单
    ("order:read", "查看包装订单与明细", "order"),
    ("order:create", "发起包装下单与同步", "order"),
    ("order:reply", "触发与重试评论回复", "order"),
    # 自动化规则
    ("automation:read", "查看自动化规则与日志", "automation"),
    ("automation:create", "新建自动化规则", "automation"),
    ("automation:update", "编辑与启停自动化规则", "automation"),
    ("automation:delete", "删除自动化规则", "automation"),
    ("automation:run", "试运行与立即执行规则", "automation"),
    # 包装内容库
    ("comment:read", "查看包装内容库", "comment"),
    ("comment:read_all", "查看全部用户评论分组", "comment"),
    ("comment:create", "新增分组与文案/导入", "comment"),
    ("comment:update", "编辑分组、文案与状态", "comment"),
    ("comment:delete", "删除分组与文案", "comment"),
    # 视频可见性管理
    ("visibility:read", "查看金牛视频与删除日志", "visibility"),
    ("visibility:read_all", "查看全部用户视频删除记录", "visibility"),
    ("visibility:delete", "执行同步主页并删除视频", "visibility"),
    ("visibility:recover_delete", "确认补跑视频删除", "visibility"),
    # 品牌与商品
    ("brand:read", "查看品牌与商品", "brand"),
    ("brand:create", "新增品牌与商品", "brand"),
    ("brand:update", "编辑与排序品牌/商品", "brand"),
    ("brand:delete", "删除品牌与商品", "brand"),
    # 用户与角色
    ("rbac:read", "查看用户、角色与权限", "rbac"),
    ("rbac:create", "新增用户与角色", "rbac"),
    ("rbac:update", "编辑用户、启停与配置权限", "rbac"),
    ("rbac:delete", "删除用户", "rbac"),
    # 系统与配置（按7个功能模块细分）
    # 1. 磁力引擎开放平台
    ("sys_oauth:read", "查看磁力引擎开放平台配置与授权账户", "sys_oauth"),
    ("sys_oauth:create", "新增/绑定磁力金牛OAuth授权账户", "sys_oauth"),
    ("sys_oauth:update", "编辑开放平台凭据/同步广告主/刷新Token", "sys_oauth"),
    ("sys_oauth:delete", "删除开放平台凭据或授权账户", "sys_oauth"),
    # 2. SandBase 短链池
    ("sys_sandbase:read", "查看SandBase短链Key池", "sys_sandbase"),
    ("sys_sandbase:create", "新增SandBase短链Key", "sys_sandbase"),
    ("sys_sandbase:update", "编辑/测试SandBase短链Key", "sys_sandbase"),
    ("sys_sandbase:delete", "删除SandBase短链Key", "sys_sandbase"),
    # 3. 嗨创凭据池
    ("sys_haichuang:read", "查看嗨创账号凭据池", "sys_haichuang"),
    ("sys_haichuang:create", "新增嗨创账号凭据", "sys_haichuang"),
    ("sys_haichuang:update", "编辑/探测嗨创账号凭据", "sys_haichuang"),
    ("sys_haichuang:delete", "删除嗨创账号凭据", "sys_haichuang"),
    # 4. 嗨创商品配置
    ("sys_goods:read", "查看嗨创包装商品映射", "sys_goods"),
    ("sys_goods:create", "新增嗨创包装商品映射", "sys_goods"),
    ("sys_goods:update", "编辑嗨创包装商品映射", "sys_goods"),
    ("sys_goods:delete", "删除嗨创包装商品映射", "sys_goods"),
    # 5. 金牛网页后台账号
    ("sys_dsp_web:read", "查看磁力金牛网页后台账号", "sys_dsp_web"),
    ("sys_dsp_web:create", "扫码/手动新增金牛网页后台账号", "sys_dsp_web"),
    ("sys_dsp_web:update", "编辑/校验金牛网页后台账号", "sys_dsp_web"),
    ("sys_dsp_web:relogin", "重新扫码续登金牛网页账号", "sys_dsp_web"),
    ("sys_dsp_web:delete", "删除金牛网页后台账号", "sys_dsp_web"),
    # 6. 快手创作者账号
    ("sys_creator:read", "查看快手创作者账号", "sys_creator"),
    ("sys_creator:create", "扫码/手动新增快手创作者账号", "sys_creator"),
    ("sys_creator:update", "编辑/校验快手创作者账号", "sys_creator"),
    ("sys_creator:relogin", "重新扫码续登创作者账号", "sys_creator"),
    ("sys_creator:delete", "删除快手创作者账号", "sys_creator"),
    # 7. 全局系统参数
    ("sys_params:read", "查看全局系统参数与余额告警配置", "sys_params"),
    ("sys_params:update", "修改全局系统参数与余额告警配置", "sys_params"),
    # 8. 账号失效告警
    ("sys_session_alert:read", "查看账号登录失效飞书告警", "sys_session_alert"),
    ("sys_session_alert:update", "修改账号登录失效飞书告警", "sys_session_alert"),
    # 站内公告与更新日志
    ("announcement:read", "查看站内公告与更新日志", "announcement"),
    ("announcement:create", "发布站内公告与更新日志", "announcement"),
    ("announcement:update", "编辑站内公告与更新日志", "announcement"),
    ("announcement:delete", "删除站内公告与更新日志", "announcement"),
    # 审计日志
    ("audit:read", "查看操作审计日志", "audit"),
]

ALL_PERMISSION_CODES: list[str] = [code for code, _, _ in PERMISSION_DEFINITIONS]

SYS_ALL_READ_PERMS: tuple[str, ...] = (
    "sys_oauth:read",
    "sys_sandbase:read",
    "sys_haichuang:read",
    "sys_goods:read",
    "sys_dsp_web:read",
    "sys_creator:read",
    "sys_params:read",
    "sys_session_alert:read",
)

SYS_ALL_CREATE_PERMS: tuple[str, ...] = (
    "sys_oauth:create",
    "sys_sandbase:create",
    "sys_haichuang:create",
    "sys_goods:create",
    "sys_dsp_web:create",
    "sys_creator:create",
)

SYS_ALL_UPDATE_PERMS: tuple[str, ...] = (
    "sys_oauth:update",
    "sys_sandbase:update",
    "sys_haichuang:update",
    "sys_goods:update",
    "sys_dsp_web:update",
    "sys_creator:update",
    "sys_params:update",
    "sys_session_alert:update",
)

SYS_ALL_DELETE_PERMS: tuple[str, ...] = (
    "sys_oauth:delete",
    "sys_sandbase:delete",
    "sys_haichuang:delete",
    "sys_goods:delete",
    "sys_dsp_web:delete",
    "sys_creator:delete",
)

PROVIDER_PERMISSION_MODULE: dict[str, str] = {
    "kuaishou_open": "sys_oauth",
    "sandbase": "sys_sandbase",
    "yunyeka": "sys_haichuang",
    "kuaishou_dsp_web": "sys_dsp_web",
}

# One-time migration mapping from legacy coarse-grained permissions to fine-grained CRUD permissions
LEGACY_PERMISSION_MIGRATION_MAP: dict[str, list[str]] = {
    "live:write": ["live:create", "live:update", "live:delete", "live:probe"],
    "feishu:write": ["feishu:read", "feishu:create", "feishu:update", "feishu:delete", "feishu:test"],
    "material:read": ["material:read", "order:read", "automation:read", "comment:read", "visibility:read"],
    "material:write": ["material:create", "material:update", "material:delete"],
    "comment:write": ["comment:read", "comment:create", "comment:update", "comment:delete"],
    "order:create": [
        "order:read",
        "order:create",
        "order:reply",
        "automation:read",
        "automation:create",
        "automation:update",
        "automation:delete",
        "automation:run",
    ],
    "order:refund": [],
    "visibility:write": ["visibility:read", "visibility:delete"],
    "brand:manage": ["brand:read", "brand:create", "brand:update", "brand:delete"],
    "rbac:manage": ["rbac:read", "rbac:create", "rbac:update", "rbac:delete"],
    "system:read": list(SYS_ALL_READ_PERMS),
    "system:create": list(SYS_ALL_CREATE_PERMS),
    "system:update": list(SYS_ALL_UPDATE_PERMS),
    "system:delete": list(SYS_ALL_DELETE_PERMS),
    "system:config": [
        *SYS_ALL_READ_PERMS,
        *SYS_ALL_CREATE_PERMS,
        *SYS_ALL_UPDATE_PERMS,
        *SYS_ALL_DELETE_PERMS,
    ],
}

PRESET_ROLES: dict[str, dict[str, object]] = {
    "super_admin": {
        "name": "超级管理员",
        "description": "拥有系统全部权限，可管理用户角色、外部凭据、全部台账与审计日志",
        "is_system": True,
        "permissions": ALL_PERMISSION_CODES,
    },
    "operation_specialist": {
        "name": "运营专员",
        "description": "拥有直播监控、飞书通知、个人素材台账、包装下单、自动化规则、内容库与视频删除等业务操作权限",
        "is_system": True,
        "permissions": [
            "live:read",
            "live:create",
            "live:update",
            "live:delete",
            "live:probe",
            "feishu:read",
            "feishu:create",
            "feishu:update",
            "feishu:delete",
            "feishu:test",
            "material:read",
            "material:create",
            "material:update",
            "material:delete",
            "rename:execute",
            "material:recover_tag",
            "order:read",
            "order:create",
            "order:reply",
            "automation:read",
            "automation:create",
            "automation:update",
            "automation:delete",
            "automation:run",
            "comment:read",
            "comment:create",
            "comment:update",
            "comment:delete",
            "visibility:read",
            "visibility:delete",
            "visibility:recover_delete",
            "announcement:read",
        ],
    },
    "viewer": {
        "name": "只读访客",
        "description": "仅具备业务页面只读查看权限",
        "is_system": True,
        "permissions": [
            "live:read",
            "feishu:read",
            "material:read",
            "order:read",
            "automation:read",
            "comment:read",
            "visibility:read",
            "brand:read",
        ],
    },
}


def get_user_role_codes(user: User) -> list[str]:
    return sorted({role.code for role in user.roles})


def get_user_permissions(user: User) -> list[str]:
    perms: set[str] = set()
    for role in user.roles:
        for perm in role.permissions:
            perms.add(perm.code)
    return sorted(perms)


def user_has_permissions(user: User, required: tuple[str, ...] | list[str]) -> bool:
    if not required:
        return True
    role_codes = {role.code for role in user.roles}
    if "super_admin" in role_codes:
        return True
    user_perms = set(get_user_permissions(user))
    return all(perm in user_perms for perm in required)


def is_super_admin(user: User) -> bool:
    return "super_admin" in {r.code for r in user.roles}


def is_admin_or_super(user: User) -> bool:
    return bool({"super_admin", "admin"} & {r.code for r in user.roles})


def is_pure_viewer(user: User) -> bool:
    roles = get_user_role_codes(user)
    return bool(roles) and all(r == "viewer" for r in roles)


def assert_not_pure_viewer(
    user: User,
    detail: str = "访客账号为只读演示账号，不允许执行此操作",
) -> None:
    if is_pure_viewer(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
        )


def get_demo_brand_ids(db: Session) -> list[int]:
    return [
        int(bid)
        for bid in db.scalars(
            select(Brand.id).where(Brand.code == DEMO_BRAND_CODE)
        ).all()
    ]


def can_view_all_materials(user: User) -> bool:
    return (
        is_super_admin(user)
        or is_pure_viewer(user)
        or user_has_permissions(user, ("material:read_all",))
    )


def can_view_all_comments(user: User) -> bool:
    return (
        is_super_admin(user)
        or is_pure_viewer(user)
        or user_has_permissions(user, ("comment:read_all",))
    )


def can_view_all_visibility_logs(user: User) -> bool:
    return (
        is_super_admin(user)
        or is_pure_viewer(user)
        or user_has_permissions(user, ("visibility:read_all",))
    )


def assert_comment_group_access(user: User, owner_id: int | None) -> None:
    if can_view_all_comments(user):
        return
    if owner_id is None or owner_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权查看或操作其他用户创建的评论分组",
        )


def assert_owner_access(user: User, owner_id: int | None) -> None:
    if can_view_all_materials(user):
        return
    if owner_id is None or owner_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权查看或操作其他用户创建的内容",
        )


def get_user_brand_ids(user: User) -> list[int]:
    if is_pure_viewer(user):
        cached_demo_ids = getattr(user, "_demo_brand_ids", None)
        if cached_demo_ids is not None:
            return sorted({int(x) for x in cached_demo_ids})
        return sorted({b.id for b in user.brands if b.code == DEMO_BRAND_CODE})
    return sorted({b.id for b in user.brands if b.code != DEMO_BRAND_CODE})


def apply_brand_scope(
    stmt,
    brand_col,
    user: User,
    requested_brand_id: int | None,
    db: Session,
):
    """Enforce strict bidirectional isolation between pure viewers and real business data."""
    demo_ids = get_demo_brand_ids(db)
    if is_pure_viewer(user):
        if not demo_ids:
            return stmt.where(brand_col == -1)
        if requested_brand_id is not None and requested_brand_id not in demo_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="无权访问该品牌数据",
            )
        target_ids = [requested_brand_id] if requested_brand_id is not None else demo_ids
        return stmt.where(brand_col.in_(target_ids))

    if is_super_admin(user):
        if requested_brand_id is not None:
            if requested_brand_id in demo_ids:
                return stmt.where(brand_col == -1)
            return stmt.where(brand_col == requested_brand_id)
        if demo_ids:
            return stmt.where(or_(brand_col.is_(None), brand_col.notin_(demo_ids)))
        return stmt

    allowed = get_user_brand_ids(user)
    if requested_brand_id is not None:
        if requested_brand_id not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="无权访问该品牌数据",
            )
        return stmt.where(brand_col == requested_brand_id)
    if not allowed:
        return stmt.where(brand_col == -1)
    return stmt.where(brand_col.in_(allowed))


def resolve_list_brand_filter(
    user: User, requested_brand_id: int | None
) -> list[int] | None:
    if is_super_admin(user):
        return [requested_brand_id] if requested_brand_id is not None else None
    allowed = get_user_brand_ids(user)
    if requested_brand_id is not None:
        if requested_brand_id not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="无权访问该品牌数据",
            )
        return [requested_brand_id]
    return allowed


def assert_brand_access(user: User, resource_brand_id: int | None) -> None:
    if is_super_admin(user):
        return
    if resource_brand_id is None or resource_brand_id not in get_user_brand_ids(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权访问或操作跨品牌数据",
        )


def resolve_target_brand_id(
    db: Session, user: User, requested_brand_id: int | None
) -> int:
    if requested_brand_id is not None:
        brand = db.scalar(select(Brand).where(Brand.id == requested_brand_id))
        if brand is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="所属品牌不存在",
            )
        assert_brand_access(user, requested_brand_id)
        return requested_brand_id

    if is_super_admin(user):
        brand = db.scalar(
            select(Brand)
            .where(Brand.is_active.is_(True), Brand.code != DEMO_BRAND_CODE)
            .order_by(Brand.sort_order.asc(), Brand.id.asc())
        )
        if brand is None:
            brand = db.scalar(
                select(Brand)
                .where(Brand.code != DEMO_BRAND_CODE)
                .order_by(Brand.sort_order.asc(), Brand.id.asc())
            )
        if brand is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="系统尚未配置可用品牌，请先创建品牌",
            )
        return brand.id

    allowed = get_user_brand_ids(user)
    if len(allowed) == 1:
        return allowed[0]
    if len(allowed) == 0:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前账号未分配所属品牌权限",
        )
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="当前账号归属多个品牌，请选择所属品牌",
    )
