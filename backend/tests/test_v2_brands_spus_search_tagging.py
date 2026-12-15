from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.crypto import encrypt_json, encrypt_str
from app.models.auth import Brand, BrandSpu, Permission, Role, User
from app.models.live import FeishuNotificationGroup, FeishuWebhook, LiveRoom
from app.models.packaging import (
    CommentGroup,
    CommentItem,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.models.visibility import CreatorAccount, VisibilityLog
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.kuaishou_rename import PACKAGED_TAG, tag_material_with_fallback


def _create_user_and_headers(
    client: TestClient,
    super_admin_headers: dict[str, str],
    *,
    username: str,
    role_codes: list[str],
    brand_ids: list[int],
    password: str = "UserPass@123",
) -> tuple[int, dict[str, str]]:
    resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": username,
            "display_name": username,
            "password": password,
            "role_codes": role_codes,
            "brand_ids": brand_ids,
        },
    )
    assert resp.status_code == 201, resp.text
    uid = int(resp.json()["id"])
    login = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    return uid, {"Authorization": f"Bearer {token}"}


def _get_seeded_brands(db: Session) -> tuple[Brand, Brand]:
    b1 = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
    b2 = db.scalar(select(Brand).where(Brand.code == "CREATOR"))
    assert b1 is not None and b2 is not None
    return b1, b2


# =====================================================================
# R1: Config & Docs Password Consistency
# =====================================================================


def test_r1_default_admin_password_docs_alignment() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    env_example = (repo_root / ".env.example").read_text(encoding="utf-8")
    readme = (repo_root / "README.md").read_text(encoding="utf-8")

    assert settings.INITIAL_ADMIN_PASSWORD == "Admin@123456"
    assert "INITIAL_ADMIN_PASSWORD=Admin@123456" in env_example
    assert "ChangeMe123!" not in env_example
    assert "Admin@123456" in readme
    assert "ChangeMe123!" not in readme
    assert "已包装" in readme


# =====================================================================
# R2: Materials Search (photo_id exact/prefix, photo_name fuzzy, LIKE escaping)
# =====================================================================


def test_r2_materials_independent_search_and_like_escaping(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    brand_a, brand_b = _get_seeded_brands(db_session)
    spu_a1 = BrandSpu(brand_id=brand_a.id, name="水光精华", sort_order=1, is_active=True)
    spu_a2 = BrandSpu(brand_id=brand_a.id, name="洁面乳", sort_order=2, is_active=True)
    db_session.add_all([spu_a1, spu_a2])
    db_session.flush()

    db_session.add_all(
        [
            Material(
                photo_id="1001",
                photo_name="春季护肤爆款",
                short_url="https://v.kuaishou.com/s1001",
                brand_id=brand_a.id,
                spu_id=spu_a1.id,
            ),
            Material(
                photo_id="100199",
                photo_name="夏季防晒霜",
                short_url="https://v.kuaishou.com/s100199",
                brand_id=brand_a.id,
                spu_id=spu_a2.id,
            ),
            Material(
                photo_id="91001",
                photo_name="包含1001在中间",
                short_url="https://v.kuaishou.com/s91001",
                brand_id=brand_a.id,
                spu_id=spu_a1.id,
            ),
            Material(
                photo_id="100%pct_mat",
                photo_name="100%_纯天然\\配方",
                short_url="https://v.kuaishou.com/pct",
                brand_id=brand_b.id,
            ),
            Material(
                photo_id="100Xpct_mat",
                photo_name="普通配方",
                short_url="https://v.kuaishou.com/xpct",
                brand_id=brand_b.id,
            ),
        ]
    )
    db_session.commit()

    # 1. photo_id exact/prefix match: "1001" matches "1001" and "100199", NOT "91001"
    r_pid = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"photo_id": "1001"},
    )
    assert r_pid.status_code == 200
    pids = {item["photo_id"] for item in r_pid.json()["items"]}
    assert pids == {"1001", "100199"}

    # 2. LIKE wildcard escaping in photo_id ("%" and "_")
    r_esc_id = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"photo_id": "100%"},
    )
    assert r_esc_id.status_code == 200
    assert [x["photo_id"] for x in r_esc_id.json()["items"]] == ["100%pct_mat"]

    # 3. photo_name fuzzy substring match + wildcard escaping
    r_pname = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"photo_name": "防晒"},
    )
    assert r_pname.status_code == 200
    assert [x["photo_id"] for x in r_pname.json()["items"]] == ["100199"]

    r_esc_name = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"photo_name": "100%_"},
    )
    assert r_esc_name.status_code == 200
    assert [x["photo_id"] for x in r_esc_name.json()["items"]] == ["100%pct_mat"]

    # 4. Backward compat `search` still matches substring across photo_id / photo_name / short_url
    r_search = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"search": "s91001"},
    )
    assert r_search.status_code == 200
    assert [x["photo_id"] for x in r_search.json()["items"]] == ["91001"]

    # 5. brand_id + spu_id filtering
    r_spu = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"brand_id": brand_a.id, "spu_id": spu_a1.id},
    )
    assert r_spu.status_code == 200
    assert {x["photo_id"] for x in r_spu.json()["items"]} == {"1001", "91001"}


# =====================================================================
# R3: Two-Tier "已包装" Tagging & RBAC Permission Label
# =====================================================================


def test_r3_tagging_idempotency_two_tier_and_permission_label(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Verify permission label
    perms_resp = client.get("/api/v1/rbac/permissions", headers=super_admin_headers)
    assert perms_resp.status_code == 200
    rename_perm = next(p for p in perms_resp.json() if p["code"] == "rename:execute")
    assert rename_perm["name"] == "执行金牛素材打标"

    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={
            "app_id": 123,
            "secret": "sec",
            "access_token": "tok_r3",
            "advertiser_id": "66001",
        },
        meta={"advertiser_id": "66001"},
    )
    save_encrypted_credential(
        db_session,
        provider="kuaishou_dsp_web",
        payload={"cookie": "dsp_sid=web_tok_r3"},
    )

    op_uid = db_session.scalar(select(User.id).where(User.username == "operator_test"))
    assert op_uid is not None
    m_already = Material(
        photo_id="r3_already",
        photo_name="原名称不可变_already",
        photo_tag=["热卖", " 已包装 "],
        brand_id=default_brand_id,
        created_by=op_uid,
    )
    m_t1 = Material(
        photo_id="r3_tier1",
        photo_name="原名称不可变_t1",
        photo_tag=["原始"],
        brand_id=default_brand_id,
        created_by=op_uid,
    )
    m_t2 = Material(
        photo_id="r3_tier2",
        photo_name="原名称不可变_t2",
        photo_tag=[],
        brand_id=default_brand_id,
        created_by=op_uid,
    )
    db_session.add_all([m_already, m_t1, m_t2])
    db_session.commit()

    # 1. Idempotent skip -> zero API calls
    called: list[str] = []

    def fail_if_called(req: httpx.Request) -> httpx.Response:
        called.append(str(req.url))
        raise AssertionError(f"Unexpected call: {req.url}")

    with httpx.Client(transport=httpx.MockTransport(fail_if_called)) as hc:
        ok, res = tag_material_with_fallback(db_session, m_already, http_client=hc)
    assert ok is True
    assert called == []
    assert res.photo_name == "原名称不可变_already"
    assert res.rename_status == "success"

    # 2. Tier 1 DSP via API endpoint
    tier1_bodies: list[dict[str, Any]] = []
    orig_client = httpx.Client

    def t1_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        tier1_bodies.append(body)
        return httpx.Response(200, json={"code": 0, "message": "OK"})

    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(t1_handler)}),
    )
    r_t1 = client.post(f"/api/v1/materials/{m_t1.photo_id}/rename", headers=operator_headers)
    assert r_t1.status_code == 200
    assert r_t1.json()["rename_tier_used"] == "tier1_photo_tag"
    assert r_t1.json()["material"]["photo_name"] == "原名称不可变_t1"
    assert r_t1.json()["material"]["photo_tag"] == [PACKAGED_TAG]
    assert tier1_bodies[0] == {
        "advertiser_id": 66001,
        "photo_ids": ["r3_tier1"],
        "photo_tag": ["已包装"],
    }
    assert "photo_name" not in tier1_bodies[0]

    # 3. Tier 1 fail -> Tier 2 Web Cookie fallback via API endpoint
    def t2_handler(req: httpx.Request) -> httpx.Response:
        if "v1/file/ad/video/update" in str(req.url):
            return httpx.Response(200, json={"code": 40001, "message": "unsupported"})
        if "creative/photo/updateTag" in str(req.url):
            assert req.headers.get("Cookie") == "dsp_sid=web_tok_r3"
            body = json.loads(req.content.decode("utf-8"))
            assert body["photoTag"] == [PACKAGED_TAG]
            assert "photoName" not in body
            return httpx.Response(200, json={"result": 1})
        return httpx.Response(404)

    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(t2_handler)}),
    )
    r_t2 = client.post(f"/api/v1/materials/{m_t2.photo_id}/rename", headers=operator_headers)
    assert r_t2.status_code == 200
    assert r_t2.json()["rename_tier_used"] == "tier2_web_cookie"
    assert r_t2.json()["material"]["photo_name"] == "原名称不可变_t2"
    assert r_t2.json()["material"]["photo_tag"] == [PACKAGED_TAG]


# =====================================================================
# R6: Seed, Brands/SPUs CRUD, Batch Import, Tree Scoping & SET NULL
# =====================================================================


def test_r6_seed_brand_spu_crud_batch_tree_scoping_and_set_null(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    db_session: Session,
) -> None:
    # 1. Seeded state: ONLY 三资堂 and 造物者, ZERO SPUs, brand:manage exists
    brands = list(db_session.scalars(select(Brand).order_by(Brand.sort_order.asc())).all())
    assert [(b.code, b.name) for b in brands] == [("CENSTO", "三资堂"), ("CREATOR", "造物者")]
    assert int(db_session.scalar(select(func.count(BrandSpu.id))) or 0) == 0
    assert db_session.scalar(select(Permission).where(Permission.code == "brand:read")) is not None

    brand_a, brand_b = brands[0], brands[1]

    # Operator lacks brand:manage -> 403 on admin brand endpoints
    assert client.get("/api/v1/brands", headers=operator_headers).status_code == 403
    assert (
        client.post(
            "/api/v1/brands",
            headers=operator_headers,
            json={"code": "unauth", "name": "无权品牌"},
        ).status_code
        == 403
    )

    # 2. Brand CRUD + conflict + delete guard
    b3_resp = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"code": "brand_c", "name": "测试新品牌", "logo_text": "新", "accent_color": "#10b981", "sort_order": 3},
    )
    assert b3_resp.status_code == 201
    b3_id = b3_resp.json()["id"]

    # Duplicate code or name -> 409
    assert (
        client.post(
            "/api/v1/brands",
            headers=super_admin_headers,
            json={"code": "brand_c", "name": "另一名称"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/v1/brands",
            headers=super_admin_headers,
            json={"code": "brand_c2", "name": "测试新品牌"},
        ).status_code
        == 409
    )

    # Attach material to brand_c -> DELETE must return 409
    linked_mat = Material(photo_id="mat_linked_c", brand_id=b3_id)
    db_session.add(linked_mat)
    db_session.commit()
    assert (
        client.delete(f"/api/v1/brands/{b3_id}", headers=super_admin_headers).status_code
        == 409
    )
    db_session.delete(linked_mat)
    db_session.commit()
    assert (
        client.delete(f"/api/v1/brands/{b3_id}", headers=super_admin_headers).status_code
        == 200
    )

    # 3. SPU CRUD + multiline batch import + unique (brand_id, name)
    spu1_resp = client.post(
        f"/api/v1/brands/{brand_a.id}/spus",
        headers=super_admin_headers,
        json={"name": "抗皱面霜", "code": "SPU01", "description": "主推款", "sort_order": 1},
    )
    assert spu1_resp.status_code == 201
    spu1_id = spu1_resp.json()["id"]

    # Duplicate within same brand -> 409; same name on Brand B -> 201
    assert (
        client.post(
            f"/api/v1/brands/{brand_a.id}/spus",
            headers=super_admin_headers,
            json={"name": "抗皱面霜"},
        ).status_code
        == 409
    )
    spu_b_resp = client.post(
        f"/api/v1/brands/{brand_b.id}/spus",
        headers=super_admin_headers,
        json={"name": "抗皱面霜", "is_active": True},
    )
    assert spu_b_resp.status_code == 201

    # Batch import with text + duplicate skip
    batch_resp = client.post(
        f"/api/v1/brands/{brand_a.id}/spus/batch",
        headers=super_admin_headers,
        json={
            "text": "抗皱面霜\n防晒喷雾 | SPU02 | 夏季户外\n眼霜 | SPU03 | 淡化细纹\n防晒喷雾"
        },
    )
    assert batch_resp.status_code == 200
    bdata = batch_resp.json()
    assert [s["name"] for s in bdata["created"]] == ["防晒喷雾", "眼霜"]
    assert bdata["created"][0]["code"] == "SPU02"
    assert bdata["created"][0]["description"] == "夏季户外"
    assert bdata["skipped"] == ["抗皱面霜", "防晒喷雾"]
    spu2_id = bdata["created"][0]["id"]

    # Create inactive SPU -> hidden from /tree & default /spus, visible when include_inactive=true
    spu_inact = client.post(
        f"/api/v1/brands/{brand_a.id}/spus",
        headers=super_admin_headers,
        json={"name": "停用款", "is_active": False},
    )
    assert spu_inact.status_code == 201

    # 4. GET /brands/tree strict scoping: non-super_admin WITH brand:manage still ONLY sees assigned brands
    brand_mgr_role = Role(code="brand_mgr_a", name="品牌A管理员", is_system=False)
    bm_perms = list(
        db_session.scalars(
            select(Permission).where(
                Permission.code.in_(["brand:read", "brand:create", "brand:update", "brand:delete"])
            )
        ).all()
    )
    assert len(bm_perms) == 4
    brand_mgr_role.permissions = bm_perms
    db_session.add(brand_mgr_role)
    db_session.commit()

    _, mgr_a_headers = _create_user_and_headers(
        client,
        super_admin_headers,
        username="brand_mgr_user_a",
        role_codes=["brand_mgr_a"],
        brand_ids=[brand_a.id],
    )

    tree_super = client.get("/api/v1/brands/tree", headers=super_admin_headers)
    assert tree_super.status_code == 200
    assert {b["code"] for b in tree_super.json()} == {"CENSTO", "CREATOR"}
    brand_a_tree = next(b for b in tree_super.json() if b["id"] == brand_a.id)
    assert "停用款" not in [s["name"] for s in brand_a_tree["spus"]]

    tree_mgr_a = client.get("/api/v1/brands/tree", headers=mgr_a_headers)
    assert tree_mgr_a.status_code == 200
    assert [b["id"] for b in tree_mgr_a.json()] == [brand_a.id]

    # GET /brands/{id}/spus authorization & include_inactive rules
    assert (
        client.get(f"/api/v1/brands/{brand_b.id}/spus", headers=operator_headers).status_code
        == 403
    )
    op_spus = client.get(
        f"/api/v1/brands/{brand_a.id}/spus?include_inactive=true",
        headers=operator_headers,
    )
    assert op_spus.status_code == 200
    assert "停用款" not in [s["name"] for s in op_spus.json()]  # ignored for non-manager

    mgr_spus = client.get(
        f"/api/v1/brands/{brand_a.id}/spus?include_inactive=true",
        headers=mgr_a_headers,
    )
    assert mgr_spus.status_code == 200
    assert "停用款" in [s["name"] for s in mgr_spus.json()]

    # 5. DELETE /brands/spus/{spu_id} triggers ondelete=SET NULL on materials and comment_groups
    mat_spu = Material(photo_id="mat_set_null_1", brand_id=brand_a.id, spu_id=spu1_id)
    grp_spu = CommentGroup(
        name="SPU关联组", package_type="crude", brand_id=brand_a.id, spu_id=spu1_id
    )
    db_session.add_all([mat_spu, grp_spu])
    db_session.commit()
    mat_id, grp_id = mat_spu.id, grp_spu.id

    del_spu = client.delete(f"/api/v1/brands/spus/{spu1_id}", headers=super_admin_headers)
    assert del_spu.status_code == 200

    db_session.expire_all()
    mat_after = db_session.scalar(select(Material).where(Material.id == mat_id))
    grp_after = db_session.scalar(select(CommentGroup).where(CommentGroup.id == grp_id))
    assert mat_after is not None and mat_after.spu_id is None
    assert grp_after is not None and grp_after.spu_id is None

    # Update SPU works
    upd_spu = client.patch(
        f"/api/v1/brands/spus/{spu2_id}",
        headers=super_admin_headers,
        json={"name": "防晒喷雾PRO", "description": None},
    )
    assert upd_spu.status_code == 200
    assert upd_spu.json()["name"] == "防晒喷雾PRO"
    assert upd_spu.json()["description"] is None


# =====================================================================
# R5: Multi-Brand RBAC Isolation Matrix Across All 7 Business Modules
# =====================================================================


def test_r5_cross_brand_isolation_all_7_tables_and_upfront_checks(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    brand_a, brand_b = _get_seeded_brands(db_session)
    spu_a = BrandSpu(brand_id=brand_a.id, name="A品牌SPU", is_active=True)
    spu_b = BrandSpu(brand_id=brand_b.id, name="B品牌SPU", is_active=True)
    db_session.add_all([spu_a, spu_b])
    db_session.commit()

    save_encrypted_credential(
        db_session,
        provider="sandbase",
        payload={"api_key": "sk-sb-isolation"},
    )
    save_encrypted_credential(
        db_session,
        provider="yunyeka",
        payload={"tokenId": "28001", "tokenKey": "yk-iso-key"},
    )
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={"app_id": 123, "secret": "s", "access_token": "tok", "advertiser_id": "111"},
        meta={"advertiser_id": "111"},
    )
    db_session.add(
        YunyekaGoodsMapping(
            goods_id=501,
            goods_name="隔离测试商品",
            goods_type=0,
            goods_price=Decimal("0.5"),
            goods_min_num=1,
            goods_max_num=20,
            goods_beishu=1,
            field_mapping={"input_url": {"source": "short_url"}, "textarea_c": {"source": "comments"}},
            is_default_crude=True,
        )
    )
    db_session.commit()

    # Create users with different brand assignments
    op_a_uid, op_a = _create_user_and_headers(
        client, super_admin_headers, username="op_brand_a", role_codes=["operation_specialist"], brand_ids=[brand_a.id]
    )
    op_b_uid, op_b = _create_user_and_headers(
        client, super_admin_headers, username="op_brand_b", role_codes=["operation_specialist"], brand_ids=[brand_b.id]
    )
    read_all_role = Role(code="op_read_all_r5", name="多品牌管理员", is_system=False)
    op_spec_role = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    read_all_perm = db_session.scalar(select(Permission).where(Permission.code == "material:read_all"))
    assert op_spec_role is not None and read_all_perm is not None
    read_all_role.permissions = list(op_spec_role.permissions) + [read_all_perm]
    db_session.add(read_all_role)
    db_session.commit()

    _, op_ab = _create_user_and_headers(
        client,
        super_admin_headers,
        username="op_brand_ab",
        role_codes=["op_read_all_r5"],
        brand_ids=[brand_a.id, brand_b.id],
    )
    _, op_none = _create_user_and_headers(
        client, super_admin_headers, username="op_brand_none", role_codes=["operation_specialist"], brand_ids=[]
    )

    # Verify /auth/me brand_ids & brands, and invalid brand_ids rejected on /rbac/users
    me_ab = client.get("/api/v1/auth/me", headers=op_ab)
    assert me_ab.status_code == 200
    assert me_ab.json()["brand_ids"] == sorted([brand_a.id, brand_b.id])
    assert len(me_ab.json()["brands"]) == 2

    bad_user_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "bad_brand_u",
            "display_name": "Bad",
            "password": "UserPass@123",
            "role_codes": ["viewer"],
            "brand_ids": [999999],
        },
    )
    assert bad_user_resp.status_code == 400

    # Single-brand auto-select vs multi-brand 400 vs zero-brand 403
    assert (
        client.post(
            "/api/v1/comments/groups",
            headers=op_ab,
            json={"name": "未选品牌组", "package_type": "crude"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/comments/groups",
            headers=op_none,
            json={"name": "零品牌组", "package_type": "crude"},
        ).status_code
        == 403
    )

    # Seed Brand A & Brand B business entities
    mat_a = Material(
        photo_id="iso_mat_a",
        photo_name="A品牌素材",
        short_url="https://v.kuaishou.com/isoa",
        brand_id=brand_a.id,
        spu_id=spu_a.id,
        created_by=op_a_uid,
    )
    mat_b = Material(
        photo_id="iso_mat_b",
        photo_name="B品牌素材",
        short_url="https://v.kuaishou.com/isob",
        brand_id=brand_b.id,
        spu_id=spu_b.id,
        created_by=op_b_uid,
    )
    grp_a = CommentGroup(name="共用组名", package_type="crude", brand_id=brand_a.id, spu_id=spu_a.id)
    grp_b = CommentGroup(name="共用组名", package_type="refined", brand_id=brand_b.id, spu_id=spu_b.id)
    fgrp_a = FeishuNotificationGroup(name="共用飞书组", brand_id=brand_a.id, is_active=True)
    fgrp_b = FeishuNotificationGroup(name="共用飞书组", brand_id=brand_b.id, is_active=True)
    db_session.add_all([mat_a, mat_b, grp_a, grp_b, fgrp_a, fgrp_b])
    db_session.flush()

    wh_b = FeishuWebhook(
        group_id=fgrp_b.id,
        name="B群Bot",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/b-hook"),
        is_active=True,
    )
    room_b = LiveRoom(
        input_raw="iso_live_b",
        input_type="kuaishou_id",
        kuaishou_id="iso_live_b",
        user_id="iso_live_b",
        anchor_name="B主播",
        live_url="https://live.kuaishou.com/u/iso_live_b",
        source_type="public_web",
        feishu_group_id=fgrp_b.id,
        brand_id=brand_b.id,
    )
    c_item_a = CommentItem(group_id=grp_a.id, package_type="crude", content="A评论")
    c_item_b = CommentItem(
        group_id=grp_b.id,
        package_type="refined",
        content="B图评",
        image_path="brand_b_secret.png",
    )
    acc_a = CreatorAccount(
        label="A创作者",
        kuaishou_uid="u_a",
        encrypted_cookies=encrypt_json([{"name": "passToken", "value": "pt_a"}]),
        status="active",
        brand_id=brand_a.id,
    )
    acc_b = CreatorAccount(
        label="B创作者",
        kuaishou_uid="u_b",
        encrypted_cookies=encrypt_json([{"name": "passToken", "value": "pt_b"}]),
        status="active",
        brand_id=brand_b.id,
    )
    ord_a = PackagingOrder(
        material_id=mat_a.id,
        photo_id=mat_a.photo_id,
        short_url_snapshot=mat_a.short_url or "",
        package_type="crude",
        comment_count=1,
        selected_comment_ids=[],
        comments_snapshot=[],
        yunyeka_order_id="YK_ISO_A",
        customer_sn="sn_iso_a",
        order_num=1,
        status="processing",
        brand_id=brand_a.id,
        created_by=op_a_uid,
    )
    ord_b = PackagingOrder(
        material_id=mat_b.id,
        photo_id=mat_b.photo_id,
        short_url_snapshot=mat_b.short_url or "",
        package_type="refined",
        comment_count=1,
        selected_comment_ids=[],
        comments_snapshot=[],
        customer_sn="sn_iso_b",
        order_num=1,
        status="waiting_manual",
        brand_id=brand_b.id,
        created_by=op_b_uid,
    )
    ord_b_crude = PackagingOrder(
        material_id=mat_b.id,
        photo_id=mat_b.photo_id,
        short_url_snapshot=mat_b.short_url or "",
        package_type="crude",
        comment_count=1,
        selected_comment_ids=[],
        comments_snapshot=[],
        yunyeka_order_id="YK_ISO_B",
        customer_sn="sn_iso_b_crude",
        order_num=1,
        status="processing",
        brand_id=brand_b.id,
        created_by=op_b_uid,
    )
    db_session.add_all([wh_b, room_b, c_item_a, c_item_b, acc_a, acc_b, ord_a, ord_b, ord_b_crude])
    db_session.flush()
    db_session.add_all(
        [
            VisibilityLog(
                material_id=mat_a.id,
                photo_id=mat_a.photo_id,
                creator_account_id=acc_a.id,
                action="hide",
                result_status="success",
                brand_id=brand_a.id,
            ),
            VisibilityLog(
                material_id=mat_b.id,
                photo_id=mat_b.photo_id,
                creator_account_id=acc_b.id,
                action="hide",
                result_status="success",
                brand_id=brand_b.id,
            ),
        ]
    )
    db_session.commit()

    # Write fake image file in upload_path for Brand B image isolation test
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    (settings.upload_path / "brand_b_secret.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

    # 1. List endpoints: scoped to Brand A for op_a, 403 on ?brand_id=brand_b.id, global for super_admin
    list_paths = [
        "/api/v1/materials",
        "/api/v1/packaging/orders",
        "/api/v1/comments/groups",
        "/api/v1/comments/items",
        "/api/v1/live/rooms",
        "/api/v1/feishu/groups",
        "/api/v1/visibility/accounts",
        "/api/v1/visibility/logs",
    ]
    for path in list_paths:
        assert client.get(path, headers=op_a, params={"brand_id": brand_b.id}).status_code == 403, path
        assert client.get(path, headers=op_none).status_code == 200, path
        empty_body = client.get(path, headers=op_none).json()
        if isinstance(empty_body, dict):
            assert empty_body["items"] == []
        else:
            assert empty_body == []

    assert {m["photo_id"] for m in client.get("/api/v1/materials", headers=op_a).json()["items"]} == {
        "iso_mat_a"
    }
    assert {
        m["photo_id"] for m in client.get("/api/v1/materials", headers=super_admin_headers).json()["items"]
    } == {"iso_mat_a", "iso_mat_b"}
    assert {
        m["photo_id"]
        for m in client.get(
            "/api/v1/materials", headers=super_admin_headers, params={"brand_id": brand_b.id}
        ).json()["items"]
    } == {"iso_mat_b"}

    # 2. Materials upfront checks & PATCH isolation
    sandbase_calls = 0
    orig_client = httpx.Client

    def count_sb(req: httpx.Request) -> httpx.Response:
        nonlocal sandbase_calls
        sandbase_calls += 1
        return httpx.Response(200, json={"outputs": []})

    monkeypatch.setattr(
        "app.services.sandbase.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(count_sb)}),
    )

    # batch-lookup upfront 403 before SandBase when including Brand B material
    assert (
        client.post(
            "/api/v1/materials/batch-lookup",
            headers=op_a,
            json={"photo_ids": ["new_a_only", "iso_mat_b"]},
        ).status_code
        == 403
    )
    # Multi-brand user specifying brand_id=A on existing Brand B material -> upfront 403
    assert (
        client.post(
            "/api/v1/materials/batch-lookup",
            headers=op_ab,
            json={"photo_ids": ["iso_mat_b"], "brand_id": brand_a.id},
        ).status_code
        == 403
    )
    # refresh-short-url upfront 403 before SandBase on Brand B material
    assert (
        client.post(
            f"/api/v1/materials/{mat_b.photo_id}/refresh-short-url",
            headers=op_a,
        ).status_code
        == 403
    )
    assert sandbase_calls == 0

    # rename, orders, PATCH cross-brand -> 403
    assert client.post(f"/api/v1/materials/{mat_b.photo_id}/rename", headers=op_a).status_code == 403
    assert client.get(f"/api/v1/materials/{mat_b.photo_id}/orders", headers=op_a).status_code == 403
    assert (
        client.patch(
            f"/api/v1/materials/{mat_b.photo_id}",
            headers=op_a,
            json={"spu_id": None},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/materials/{mat_a.photo_id}",
            headers=op_a,
            json={"brand_id": brand_b.id},
        ).status_code
        == 403
    )
    # SPU mismatch -> 400
    assert (
        client.patch(
            f"/api/v1/materials/{mat_a.photo_id}",
            headers=op_a,
            json={"spu_id": spu_b.id},
        ).status_code
        == 400
    )
    # Explicit spu_id: null clears SPU; changing brand_id clears incompatible spu_id
    clr = client.patch(
        f"/api/v1/materials/{mat_a.photo_id}",
        headers=op_a,
        json={"spu_id": None},
    )
    assert clr.status_code == 200 and clr.json()["spu_id"] is None
    assert (
        client.patch(
            f"/api/v1/materials/{mat_a.photo_id}",
            headers=op_ab,
            json={"spu_id": spu_a.id},
        ).status_code
        == 200
    )
    chg = client.patch(
        f"/api/v1/materials/{mat_a.photo_id}",
        headers=op_ab,
        json={"brand_id": brand_b.id},
    )
    assert chg.status_code == 200
    assert chg.json()["brand_id"] == brand_b.id and chg.json()["spu_id"] is None
    # Restore mat_a back to brand_a
    client.patch(
        f"/api/v1/materials/{mat_a.photo_id}",
        headers=op_ab,
        json={"brand_id": brand_a.id, "spu_id": spu_a.id},
    )

    # 3. Packaging isolation & scoped sync
    assert (
        client.post(
            "/api/v1/packaging/orders",
            headers=op_a,
            json={"material_id": mat_b.id, "package_type": "refined", "group_id": grp_b.id},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/packaging/orders",
            headers=op_ab,
            json={
                "material_id": mat_a.id,
                "package_type": "refined",
                "group_id": grp_b.id,
                "selected_comment_ids": [c_item_b.id],
            },
        ).status_code
        == 400
    )
    assert (
        client.post(f"/api/v1/packaging/orders/{ord_b.id}/confirm-refined", headers=op_a).status_code
        == 403
    )

    # Scoped sync: op_a only syncs YK_ISO_A, leaving YK_ISO_B untouched!
    queried_yids: list[str] = []

    def yk_sync_handler(req: httpx.Request) -> httpx.Response:
        if "order/query" in str(req.url):
            from urllib.parse import parse_qs

            parsed = parse_qs(req.content.decode("utf-8"))
            queried_yids.extend(parsed.get("orderId", []))
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "data": [
                        {"orderId": "YK_ISO_A", "orderCode": 92, "orderStartNum": 0, "orderEndNum": 1},
                        {"orderId": "YK_ISO_B", "orderCode": 92, "orderStartNum": 0, "orderEndNum": 1},
                    ],
                },
            )
        return httpx.Response(200, json={"code": 0, "message": "OK"})

    monkeypatch.setattr(
        "app.services.yunyeka.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(yk_sync_handler)}),
    )
    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(yk_sync_handler)}),
    )
    sync_a = client.post("/api/v1/packaging/orders/sync", headers=op_a)
    assert sync_a.status_code == 200
    assert sync_a.json()["completed"] == 1
    assert queried_yids == []
    db_session.expire_all()
    assert db_session.scalar(select(PackagingOrder).where(PackagingOrder.id == ord_a.id)).status == "completed"  # type: ignore[union-attr]
    assert db_session.scalar(select(PackagingOrder).where(PackagingOrder.id == ord_b_crude.id)).status == "processing"  # type: ignore[union-attr]

    # 4. Comments & Comment Image isolation
    assert (
        client.patch(
            f"/api/v1/comments/groups/{grp_b.id}", headers=op_a, json={"name": "hack"}
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/comments/groups/{grp_b.id}", headers=op_a).status_code == 403
    assert (
        client.get("/api/v1/comments/items", headers=op_a, params={"group_id": grp_b.id}).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/comments/items",
            headers=op_a,
            json={"group_id": grp_b.id, "package_type": "refined", "content": "hack"},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/comments/items/{c_item_b.id}", headers=op_a).status_code == 403
    assert (
        client.post(
            "/api/v1/comments/pick-preview",
            headers=op_a,
            json={"group_id": grp_b.id, "material_id": mat_a.id},
        ).status_code
        == 403
    )
    # Cross-brand image fetch -> 403; same-brand -> 200
    assert (
        client.get("/api/v1/comments/images/brand_b_secret.png", headers=op_a).status_code == 403
    )
    assert (
        client.get("/api/v1/comments/images/brand_b_secret.png", headers=op_b).status_code == 200
    )

    # 5. Live & Feishu isolation
    assert (
        client.patch(f"/api/v1/feishu/groups/{fgrp_b.id}", headers=op_a, json={"name": "x"}).status_code
        == 403
    )
    assert client.delete(f"/api/v1/feishu/groups/{fgrp_b.id}", headers=op_a).status_code == 403
    assert client.post(f"/api/v1/feishu/webhooks/{wh_b.id}/test", headers=op_a).status_code == 403
    assert (
        client.post(
            "/api/v1/live/rooms",
            headers=op_a,
            json={"input_raw": "1234567", "feishu_group_id": fgrp_b.id},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/live/rooms",
            headers=op_ab,
            json={"input_raw": "1234567", "brand_id": brand_a.id, "feishu_group_id": fgrp_b.id},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/v1/live/rooms/{room_b.id}", headers=op_a, json={"anchor_name": "hack"}
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/live/rooms/{room_b.id}", headers=op_a).status_code == 403
    assert client.post(f"/api/v1/live/rooms/{room_b.id}/check-now", headers=op_a).status_code == 403
    assert client.get(f"/api/v1/live/rooms/{room_b.id}/logs", headers=op_a).status_code == 403

    # 6. Visibility isolation: accounts, QR session polling, upfront batch-update check
    assert client.delete(f"/api/v1/visibility/accounts/{acc_b.id}", headers=op_a).status_code == 403
    assert (
        client.post(f"/api/v1/visibility/accounts/{acc_b.id}/check", headers=op_a).status_code == 403
    )

    import app.services.creator_visibility as vis_svc

    def fake_qr_worker(
        session_id: str, label: str, created_by: int | None, ready_event: Any
    ) -> None:
        with vis_svc._QR_SESSIONS_LOCK:
            vis_svc._QR_SESSIONS[session_id]["qr_base64"] = "ZmFrZQ=="
        ready_event.set()

    monkeypatch.setattr(vis_svc, "_capture_cp_qr_and_wait", fake_qr_worker)
    sys_create_perm = db_session.scalar(select(Permission).where(Permission.code == "sys_creator:create"))
    op_spec_r = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    if sys_create_perm is not None and op_spec_r is not None and sys_create_perm not in op_spec_r.permissions:
        op_spec_r.permissions.append(sys_create_perm)
        db_session.commit()
    qr_start = client.post(
        "/api/v1/visibility/accounts/qr-session",
        headers=op_a,
        json={"label": "A扫码号"},
    )
    assert qr_start.status_code == 200
    qr_sid = qr_start.json()["session_id"]
    assert (
        client.get(f"/api/v1/visibility/accounts/qr-session/{qr_sid}", headers=op_b).status_code
        == 403
    )
    assert (
        client.get(f"/api/v1/visibility/accounts/qr-session/{qr_sid}", headers=op_a).status_code
        == 200
    )

    # Upfront batch-update check: must 403 BEFORE updating ANY item (even brand_a item first!)
    vis_http_calls = 0

    def vis_handler(req: httpx.Request) -> httpx.Response:
        nonlocal vis_http_calls
        vis_http_calls += 1
        return httpx.Response(200, json={"result": 1})

    monkeypatch.setattr(
        "app.services.creator_visibility.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(vis_handler)}),
    )
    assert (
        client.post(
            "/api/v1/visibility/batch-delete",
            headers=op_a,
            json={
                "creator_account_id": acc_a.id,
                "photo_ids": [mat_a.photo_id, mat_b.photo_id],
                "confirm_count": 2,
            },
        ).status_code
        == 403
    )
    assert vis_http_calls == 0
