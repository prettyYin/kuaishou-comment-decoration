from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.rbac import ALL_PERMISSION_CODES
from app.core.security import DEFAULT_USER_PASSWORD
from app.models.auth import Brand, Permission, Role, User
from app.models.packaging import (
    AutoPackagingRule,
    CommentGroup,
    CommentItem,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.services.packaging import build_goods_model


def _create_role_and_user(
    client: TestClient,
    super_admin_headers: dict[str, str],
    *,
    role_code: str,
    role_name: str,
    permission_codes: list[str],
    username: str,
    brand_ids: list[int],
) -> tuple[int, dict[str, str]]:
    r_role = client.post(
        "/api/v1/rbac/roles",
        headers=super_admin_headers,
        json={
            "code": role_code,
            "name": role_name,
            "permission_codes": permission_codes,
        },
    )
    assert r_role.status_code == 201, r_role.text

    r_user = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": username,
            "display_name": username,
            "password": "Password@123",
            "role_codes": [role_code],
            "brand_ids": brand_ids,
        },
    )
    assert r_user.status_code == 201, r_user.text
    uid = int(r_user.json()["id"])

    r_login = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "Password@123"},
    )
    assert r_login.status_code == 200, r_login.text
    token = r_login.json()["access_token"]
    return uid, {"Authorization": f"Bearer {token}"}


def test_order_refund_removed_and_crud_permissions_granularity(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    assert "order:refund" not in ALL_PERMISSION_CODES
    perms_resp = client.get("/api/v1/rbac/permissions", headers=super_admin_headers)
    assert perms_resp.status_code == 200
    perm_codes = {p["code"] for p in perms_resp.json()}
    assert "order:refund" not in perm_codes
    assert "material:read_all" in perm_codes
    assert {"live:read", "live:create", "live:update", "live:delete", "live:probe"} <= perm_codes

    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None

    # User with live:read + live:create ONLY (no live:delete / live:update / live:probe)
    _, creator_headers = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="live_creator_only",
        role_name="仅新建直播间",
        permission_codes=["live:read", "live:create"],
        username="live_creator_u1",
        brand_ids=[brand.id],
    )

    r_create = client.post(
        "/api/v1/live/rooms",
        headers=creator_headers,
        json={"input_raw": "3xtestroom001", "anchor_name": "测试主播", "brand_id": brand.id},
    )
    assert r_create.status_code == 201, r_create.text
    room_id = r_create.json()["id"]

    # Lacks live:update, live:probe, live:delete -> 403
    assert (
        client.patch(
            f"/api/v1/live/rooms/{room_id}",
            headers=creator_headers,
            json={"anchor_name": "新名字"},
        ).status_code
        == 403
    )
    assert (
        client.post(f"/api/v1/live/rooms/{room_id}/check-now", headers=creator_headers).status_code
        == 403
    )
    assert client.delete(f"/api/v1/live/rooms/{room_id}", headers=creator_headers).status_code == 403


def test_super_admin_singleton_constraints(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None
    super_user = db_session.scalar(
        select(User).join(User.roles).where(Role.code == "super_admin")
    )
    assert super_user is not None

    # 1. Cannot create new user with super_admin role
    r_new_super = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "second_super_attempt",
            "display_name": "SecondSuper",
            "password": "Password@123",
            "role_codes": ["super_admin"],
            "brand_ids": [brand.id],
        },
    )
    assert r_new_super.status_code == 400
    assert "唯一" in r_new_super.json()["detail"]

    # 2. Cannot create role with code super_admin
    r_dup_role = client.post(
        "/api/v1/rbac/roles",
        headers=super_admin_headers,
        json={"code": "super_admin", "name": "FakeSuper", "permission_codes": ["rbac:read"]},
    )
    assert r_dup_role.status_code in (400, 409)

    # 3. Create normal user, then attempt to escalate to super_admin -> 400
    uid, _ = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="normal_op_role",
        role_name="普通运营",
        permission_codes=["material:read"],
        username="normal_op_u1",
        brand_ids=[brand.id],
    )
    r_escalate = client.patch(
        f"/api/v1/rbac/users/{uid}",
        headers=super_admin_headers,
        json={"role_codes": ["super_admin"]},
    )
    assert r_escalate.status_code == 400

    # 4. Cannot remove super_admin role from sole super_admin, deactivate, or delete
    r_strip = client.patch(
        f"/api/v1/rbac/users/{super_user.id}",
        headers=super_admin_headers,
        json={"role_codes": ["operation_specialist"]},
    )
    assert r_strip.status_code == 400

    r_delete_super = client.delete(
        f"/api/v1/rbac/users/{super_user.id}",
        headers=super_admin_headers,
    )
    assert r_delete_super.status_code == 400


def test_materials_orders_automation_personal_isolation_and_read_all(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None

    u1_id, u1_headers = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="op_iso_role_1",
        role_name="个人隔离运营1",
        permission_codes=[
            "material:read",
            "material:create",
            "material:update",
            "material:delete",
            "order:read",
            "order:create",
            "automation:read",
            "automation:create",
            "automation:update",
            "automation:delete",
        ],
        username="iso_user_1",
        brand_ids=[brand.id],
    )
    u2_id, u2_headers = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="op_iso_role_2",
        role_name="个人隔离运营2",
        permission_codes=[
            "material:read",
            "material:create",
            "material:update",
            "material:delete",
            "order:read",
            "order:create",
            "automation:read",
            "automation:create",
            "automation:update",
            "automation:delete",
        ],
        username="iso_user_2",
        brand_ids=[brand.id],
    )
    _, mgr_headers = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="mgr_read_all",
        role_name="管理员看全部",
        permission_codes=["material:read", "material:read_all", "order:read", "automation:read"],
        username="iso_mgr_1",
        brand_ids=[brand.id],
    )

    mat1 = Material(
        photo_id="iso_photo_1",
        photo_name="用户1素材",
        short_url="https://v.kuaishou.com/iso1",
        brand_id=brand.id,
        created_by=u1_id,
    )
    mat2 = Material(
        photo_id="iso_photo_2",
        photo_name="用户2素材",
        short_url="https://v.kuaishou.com/iso2",
        brand_id=brand.id,
        created_by=u2_id,
    )
    db_session.add_all([mat1, mat2])
    db_session.flush()

    ord1 = PackagingOrder(
        material_id=mat1.id,
        photo_id=mat1.photo_id,
        short_url_snapshot=mat1.short_url or "",
        package_type="crude",
        packaging_kind="like",
        comment_count=0,
        customer_sn="iso_sn_1",
        order_num=10,
        status="completed",
        brand_id=brand.id,
        created_by=u1_id,
    )
    ord2 = PackagingOrder(
        material_id=mat2.id,
        photo_id=mat2.photo_id,
        short_url_snapshot=mat2.short_url or "",
        package_type="crude",
        packaging_kind="like",
        comment_count=0,
        customer_sn="iso_sn_2",
        order_num=10,
        status="completed",
        brand_id=brand.id,
        created_by=u2_id,
    )
    rule1 = AutoPackagingRule(
        name="规则1",
        brand_id=brand.id,
        oauth_account_ids=[1],
        modes_config=[],
        created_by=u1_id,
    )
    rule2 = AutoPackagingRule(
        name="规则2",
        brand_id=brand.id,
        oauth_account_ids=[1],
        modes_config=[],
        created_by=u2_id,
    )
    db_session.add_all([ord1, ord2, rule1, rule2])
    db_session.commit()

    # User 1 only sees mat1, ord1, rule1
    m_list_1 = client.get("/api/v1/materials", headers=u1_headers)
    assert m_list_1.status_code == 200
    assert [m["photo_id"] for m in m_list_1.json()["items"]] == ["iso_photo_1"]

    o_list_1 = client.get("/api/v1/packaging/orders", headers=u1_headers)
    assert o_list_1.status_code == 200
    assert [o["photo_id"] for o in o_list_1.json()["items"]] == ["iso_photo_1"]

    g_list_1 = client.get("/api/v1/packaging/orders/grouped", headers=u1_headers)
    assert g_list_1.status_code == 200
    assert [g["photo_id"] for g in g_list_1.json()["items"]] == ["iso_photo_1"]

    r_list_1 = client.get("/api/v1/automation/rules", headers=u1_headers)
    assert r_list_1.status_code == 200
    assert [r["name"] for r in r_list_1.json()["items"]] == ["规则1"]

    # User 1 cannot mutate or delete User 2's material or automation rule -> 403
    assert (
        client.patch(
            f"/api/v1/materials/{mat2.photo_id}",
            headers=u1_headers,
            json={"brand_id": brand.id},
        ).status_code
        == 403
    )
    assert (
        client.delete(f"/api/v1/materials/{mat2.photo_id}", headers=u1_headers).status_code
        == 403
    )
    assert (
        client.delete(f"/api/v1/automation/rules/{rule2.id}", headers=u1_headers).status_code
        == 403
    )

    # Manager with material:read_all sees both
    m_list_mgr = client.get("/api/v1/materials", headers=mgr_headers)
    assert m_list_mgr.status_code == 200
    assert {m["photo_id"] for m in m_list_mgr.json()["items"]} >= {"iso_photo_1", "iso_photo_2"}

    o_list_mgr = client.get("/api/v1/packaging/orders", headers=mgr_headers)
    assert o_list_mgr.status_code == 200
    assert {o["photo_id"] for o in o_list_mgr.json()["items"]} >= {"iso_photo_1", "iso_photo_2"}

    r_list_mgr = client.get("/api/v1/automation/rules", headers=mgr_headers)
    assert r_list_mgr.status_code == 200
    assert {r["name"] for r in r_list_mgr.json()["items"]} >= {"规则1", "规则2"}


def test_build_goods_model_always_uses_hash_separator() -> None:
    mapping = YunyekaGoodsMapping(
        goods_id=77,
        goods_name="快手文评",
        packaging_kind="text_comment",
        requires_comments=True,
        field_mapping={
            "input_url": {"source": "short_url"},
            "textarea_comments": {"source": "comments", "separator": "\n"},
        },
    )
    c1 = CommentItem(group_id=1, package_type="crude", content="卸妆选什么好？")
    c2 = CommentItem(group_id=1, package_type="crude", content="油皮#自带晕染\n效果")
    c3 = CommentItem(group_id=1, package_type="crude", content="新手能入吗")

    model = build_goods_model(mapping, "https://v.kuaishou.com/JFqvYbT5", [c1, c2, c3])
    assert model["input_url"] == "https://v.kuaishou.com/JFqvYbT5"
    assert model["textarea_comments"] == "卸妆选什么好？#油皮 自带晕染 效果#新手能入吗"



def test_system_7_modules_permission_isolation(
    client: TestClient,
    super_admin_headers: dict[str, str],
) -> None:
    # 1. Create role with ONLY sys_goods:read
    u_goods_id, goods_headers = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="goods_viewer_only",
        role_name="商品配置只读",
        permission_codes=["sys_goods:read"],
        username="u_goods_only",
        brand_ids=[],
    )

    assert client.get("/api/v1/packaging/yunyeka/mappings", headers=goods_headers).status_code == 200
    assert client.get("/api/v1/system/credential-pool/sandbase", headers=goods_headers).status_code == 403
    assert client.get("/api/v1/system/kuaishou-accounts", headers=goods_headers).status_code == 403
    assert client.get("/api/v1/system/configs", headers=goods_headers).status_code == 403
    assert client.get("/api/v1/visibility/accounts", headers=goods_headers).status_code == 403
    assert (
        client.delete("/api/v1/packaging/yunyeka/mappings/999", headers=goods_headers).status_code
        == 403
    )

    # 2. Create role with ONLY sys_sandbase:read -> GET /credentials filters to sandbase only
    _, sb_headers = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="sb_viewer_only",
        role_name="短链池只读",
        permission_codes=["sys_sandbase:read"],
        username="u_sb_only",
        brand_ids=[],
    )

    cred_res = client.get("/api/v1/system/credentials", headers=sb_headers)
    assert cred_res.status_code == 200
    providers = [item["provider"] for item in cred_res.json()]
    assert providers == ["sandbase"]
    assert (
        client.put(
            "/api/v1/system/credentials/sandbase",
            headers=sb_headers,
            json={"payload": {"api_key": "sk-test"}},
        ).status_code
        == 403
    )

    # 3. Create role with ONLY sys_params:read + sys_params:update
    _, params_headers = _create_role_and_user(
        client,
        super_admin_headers,
        role_code="params_editor_only",
        role_name="全局参数管理",
        permission_codes=["sys_params:read", "sys_params:update"],
        username="u_params_only",
        brand_ids=[],
    )

    assert client.get("/api/v1/system/configs", headers=params_headers).status_code == 200
    assert (
        client.put(
            "/api/v1/system/configs",
            headers=params_headers,
            json={"configs": {"default_comment_pick_count": 12}},
        ).status_code
        == 200
    )
    assert client.get("/api/v1/system/credential-pool/yunyeka", headers=params_headers).status_code == 403
    assert u_goods_id > 0


def test_user_profile_avatar_dismiss_reset_and_viewer_exemption(
    client: TestClient,
    super_admin_headers: dict[str, str],
) -> None:
    # 1. Pure viewer created -> must_change_password is False
    viewer_res = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "pure_viewer_u1",
            "display_name": "纯访客用户",
            "role_codes": ["viewer"],
        },
    )
    assert viewer_res.status_code == 201, viewer_res.text
    assert viewer_res.json()["must_change_password"] is False

    # 2. Normal operation_specialist created -> must_change_password is True
    spec_res = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "spec_u_profile",
            "display_name": "测试运营",
            "role_codes": ["operation_specialist"],
        },
    )
    assert spec_res.status_code == 201, spec_res.text
    assert spec_res.json()["must_change_password"] is True

    # Login as spec_u_profile and dismiss password reset
    login_res = client.post(
        "/api/v1/auth/login",
        json={"username": "spec_u_profile", "password": DEFAULT_USER_PASSWORD},
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]
    u_headers = {"Authorization": f"Bearer {token}"}
    assert login_res.json()["user"]["must_change_password"] is True

    dismiss_res = client.post("/api/v1/auth/dismiss-password-reset", headers=u_headers)
    assert dismiss_res.status_code == 200
    assert dismiss_res.json()["must_change_password"] is False

    # Re-login verifies persistence
    relogin = client.post(
        "/api/v1/auth/login",
        json={"username": "spec_u_profile", "password": DEFAULT_USER_PASSWORD},
    )
    assert relogin.status_code == 200
    assert relogin.json()["user"]["must_change_password"] is False

    # 3. Update display_name via PATCH /api/v1/auth/me
    patch_res = client.patch(
        "/api/v1/auth/me",
        headers=u_headers,
        json={"display_name": "红脉运营之星"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["display_name"] == "红脉运营之星"

    # 4. Avatar upload, serve, validation, delete
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00"
        b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    up_res = client.post(
        "/api/v1/auth/me/avatar",
        headers=u_headers,
        files={"file": ("avatar.png", png_bytes, "image/png")},
    )
    assert up_res.status_code == 200, up_res.text
    avatar_url = up_res.json()["avatar_url"]
    assert avatar_url and avatar_url.startswith("/api/v1/auth/avatars/")

    fetch_res = client.get(f"{avatar_url}?token={token}")
    assert fetch_res.status_code == 200
    assert fetch_res.content == png_bytes

    # Reject invalid extension
    bad_ext = client.post(
        "/api/v1/auth/me/avatar",
        headers=u_headers,
        files={"file": ("evil.txt", b"hello", "text/plain")},
    )
    assert bad_ext.status_code == 400

    # Reject oversized file (>2MB)
    big_res = client.post(
        "/api/v1/auth/me/avatar",
        headers=u_headers,
        files={"file": ("big.png", b"x" * (2 * 1024 * 1024 + 1), "image/png")},
    )
    assert big_res.status_code == 400

    # Delete avatar
    del_res = client.delete("/api/v1/auth/me/avatar", headers=u_headers)
    assert del_res.status_code == 200
    assert del_res.json()["avatar_url"] is None
    assert client.get(f"{avatar_url}?token={token}").status_code == 404
