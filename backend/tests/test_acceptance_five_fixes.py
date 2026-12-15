from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import resolve_audit_action_label
from app.core.crypto import encrypt_json, encrypt_str
from app.models.auth import Brand, User
from app.models.packaging import CommentGroup, CommentItem, Material, YunyekaGoodsMapping
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount, SystemConfig
from app.seed import DEFAULT_SYSTEM_CONFIGS
from app.services.credential_pool import (
    create_pool_item,
    detect_web_account_profile,
    update_pool_item,
)
from app.services.credential_pool import test_pool_item as check_pool_item


# ---------------------------------------------------------------------------
# R1: Revert comment_style business logic & keep single-group ordering + 文评/图评
# ---------------------------------------------------------------------------


def test_r1_comment_style_endpoints_and_seed_removed(
    client: TestClient,
    operator_headers: dict[str, str],
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    assert client.get("/api/v1/comments/styles", headers=operator_headers).status_code in (404, 405)
    assert (
        client.post(
            "/api/v1/comments/styles",
            headers=operator_headers,
            json={"name": "新形式"},
        ).status_code
        in (404, 405)
    )
    assert (
        client.delete("/api/v1/comments/styles/种草安利", headers=operator_headers).status_code
        in (404, 405)
    )
    assert (
        client.post(
            "/api/v1/comments/items/batch-style",
            headers=operator_headers,
            json={"item_ids": [1], "comment_style": "种草安利"},
        ).status_code
        in (404, 405)
    )

    assert "packaging_comment_styles" not in DEFAULT_SYSTEM_CONFIGS
    assert (
        db_session.scalar(
            select(SystemConfig).where(SystemConfig.key == "packaging_comment_styles")
        )
        is None
    )

    cfg_resp = client.get("/api/v1/system/configs", headers=super_admin_headers)
    assert cfg_resp.status_code == 200
    cfg_keys = {row["key"] for row in cfg_resp.json()}
    assert "packaging_comment_styles" not in cfg_keys


def test_r1_single_group_flow_and_preserved_terminology(
    client: TestClient,
    operator_headers: dict[str, str],
    super_admin_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Configure yunyeka credential pool + goods mapping for crude single-group order
    pool_resp = client.post(
        "/api/v1/system/credential-pool/yunyeka",
        headers=super_admin_headers,
        json={
            "label": "R1嗨创账号",
            "payload": {"tokenId": "9001", "tokenKey": "secret_9001"},
            "meta": {"balance": "100.00"},
        },
    )
    assert pool_resp.status_code == 200

    mapping = YunyekaGoodsMapping(
        goods_id=777,
        goods_name="快手文评测试商品",
        goods_type=0,
        goods_price=Decimal("1.00"),
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        goods_refund=1,
        goods_cfxd=1,
        raw_params=[],
        field_mapping={
            "input_url": {"source": "short_url"},
            "input_comments": {"source": "comments", "separator": "\n"},
        },
        is_default_crude=True,
    )
    mat = Material(
        photo_id="r1_photo_01",
        photo_name="R1测试视频",
        short_url="https://v.kuaishou.com/R1TEST",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([mapping, mat])
    db_session.commit()
    db_session.refresh(mat)

    # Create crude group & import items
    grp_resp = client.post(
        "/api/v1/comments/groups",
        headers=operator_headers,
        json={
            "name": "R1文评分组",
            "package_type": "crude",
            "brand_id": default_brand_id,
        },
    )
    assert grp_resp.status_code == 201
    grp_data = grp_resp.json()
    assert "style_counts" not in grp_data

    groups_resp = client.get("/api/v1/comments/groups", headers=operator_headers)
    assert groups_resp.status_code == 200
    assert all("style_counts" not in g for g in groups_resp.json())

    imp_resp = client.post(
        "/api/v1/comments/items/batch-import",
        headers=operator_headers,
        json={
            "group_id": grp_data["id"],
            "package_type": "crude",
            "contents": ["1. 上脸很服帖", "2. 遮瑕不错", "3. 回购多次了"],
        },
    )
    assert imp_resp.status_code == 201
    assert all("comment_style" not in it for it in imp_resp.json()["items"])

    items_resp = client.get(
        "/api/v1/comments/items",
        headers=operator_headers,
        params={"group_id": grp_data["id"]},
    )
    assert items_resp.status_code == 200
    assert items_resp.json()["total"] == 3
    assert all("comment_style" not in it for it in items_resp.json()["items"])

    # Single-group pick preview without comment_style / style_counts
    preview_resp = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "group_id": grp_data["id"],
            "count": 2,
            "exclude_ids": [],
        },
    )
    assert preview_resp.status_code == 200
    preview = preview_resp.json()
    assert "style_shortages" not in preview
    assert len(preview["items"]) == 2
    assert all("comment_style" not in it for it in preview["items"])

    # Mock Yunyeka HTTP call for single-group crude order creation
    orig_client = httpx.Client

    def yunyeka_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": 1, "id": "hc_r1_order_1", "message": "下单成功"},
        )

    monkeypatch.setattr(
        "app.services.yunyeka.httpx.Client",
        lambda *a, **kw: orig_client(*a, transport=httpx.MockTransport(yunyeka_handler), **kw),
    )

    order_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp_data["id"],
            "comment_count": 2,
            "yunyeka_goods_id": 777,
        },
    )
    assert order_resp.status_code == 201
    order_data = order_resp.json()
    assert order_data["status"] == "processing"
    assert order_data["comment_count"] == 2
    assert len(order_data["comments_snapshot"]) == 2
    assert all("comment_style" not in snap for snap in order_data["comments_snapshot"])

    # Batch crude order with group_id + comment_count
    batch_resp = client.post(
        "/api/v1/packaging/orders/batch",
        headers=operator_headers,
        json={
            "photo_ids": ["r1_photo_01"],
            "package_type": "crude",
            "group_id": grp_data["id"],
            "comment_count": 2,
            "yunyeka_goods_id": 777,
        },
    )
    assert batch_resp.status_code == 200
    assert batch_resp.json()["created_count"] == 1

    # Preserved refined (图评) order creation & 文评/图评 audit labels
    ref_grp_resp = client.post(
        "/api/v1/comments/groups",
        headers=operator_headers,
        json={
            "name": "R1图评分组",
            "package_type": "refined",
            "brand_id": default_brand_id,
        },
    )
    assert ref_grp_resp.status_code == 201
    ref_grp_id = ref_grp_resp.json()["id"]

    ref_item_resp = client.post(
        "/api/v1/comments/items",
        headers=operator_headers,
        json={
            "group_id": ref_grp_id,
            "package_type": "refined",
            "content": "图评测试文案",
        },
    )
    assert ref_item_resp.status_code == 201
    assert all("comment_style" not in it for it in ref_item_resp.json())

    ref_order_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "refined",
            "group_id": ref_grp_id,
            "comment_count": 1,
        },
    )
    assert ref_order_resp.status_code == 201
    ref_order = ref_order_resp.json()
    assert ref_order["package_type"] == "refined"
    assert ref_order["status"] == "waiting_manual"
    assert all("comment_style" not in snap for snap in ref_order["comments_snapshot"])

    assert (
        resolve_audit_action_label(
            "POST", "/api/v1/comments/items/batch-import", "post:comments/items/batch-import"
        )
        == "批量导入文评评论"
    )
    assert (
        resolve_audit_action_label(
            "POST",
            "/api/v1/packaging/orders/1/confirm-refined",
            "post:packaging/orders/1/confirm-refined",
        )
        == "确认图评完成"
    )
    assert (
        resolve_audit_action_label(
            "PUT",
            "/api/v1/packaging/yunyeka/mappings",
            "put:packaging/yunyeka/mappings",
        )
        == "配置嗨创文评商品"
    )


# ---------------------------------------------------------------------------
# R2: Separate 文评 (crude) and 图评 (refined) group name uniqueness
# ---------------------------------------------------------------------------


def test_r2_group_name_uniqueness_scoped_by_package_type(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    brands = list(db_session.scalars(select(Brand).order_by(Brand.id.asc())).all())
    assert len(brands) >= 2
    brand_a, brand_b = brands[0], brands[1]

    # 1. Same brand, different package_type, identical name -> 201
    r_crude = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "双类型共享组", "package_type": "crude", "brand_id": brand_a.id},
    )
    assert r_crude.status_code == 201
    crude_id = r_crude.json()["id"]

    r_refined = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "双类型共享组", "package_type": "refined", "brand_id": brand_a.id},
    )
    assert r_refined.status_code == 201
    refined_id = r_refined.json()["id"]

    # 2. Same brand, same package_type, identical name -> 409
    r_dup_crude = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "双类型共享组", "package_type": "crude", "brand_id": brand_a.id},
    )
    assert r_dup_crude.status_code == 409

    r_dup_refined = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "双类型共享组", "package_type": "refined", "brand_id": brand_a.id},
    )
    assert r_dup_refined.status_code == 409

    # 3. Different brand, same package_type, identical name -> 201
    r_other_brand = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "双类型共享组", "package_type": "crude", "brand_id": brand_b.id},
    )
    assert r_other_brand.status_code == 201

    # 4. PATCH update to match opposite package_type's name -> 200
    r_refined_only = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "仅图评已占名称", "package_type": "refined", "brand_id": brand_a.id},
    )
    assert r_refined_only.status_code == 201

    r_patch_cross = client.patch(
        f"/api/v1/comments/groups/{crude_id}",
        headers=super_admin_headers,
        json={"name": "仅图评已占名称"},
    )
    assert r_patch_cross.status_code == 200
    assert r_patch_cross.json()["name"] == "仅图评已占名称"

    # 5. PATCH update to match same package_type's name -> 409
    r_crude_second = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "文评第二组", "package_type": "crude", "brand_id": brand_a.id},
    )
    assert r_crude_second.status_code == 201

    r_patch_same_dup = client.patch(
        f"/api/v1/comments/groups/{r_crude_second.json()['id']}",
        headers=super_admin_headers,
        json={"name": "仅图评已占名称"},
    )
    assert r_patch_same_dup.status_code == 409

    r_patch_refined_dup = client.patch(
        f"/api/v1/comments/groups/{refined_id}",
        headers=super_admin_headers,
        json={"name": "仅图评已占名称"},
    )
    assert r_patch_refined_dup.status_code == 409

    # 6. DB-level UniqueConstraint check
    db_session.add(
        CommentGroup(name="DB约束测试", package_type="crude", brand_id=brand_a.id)
    )
    db_session.add(
        CommentGroup(name="DB约束测试", package_type="refined", brand_id=brand_a.id)
    )
    db_session.commit()

    db_session.add(
        CommentGroup(name="DB约束测试", package_type="crude", brand_id=brand_a.id)
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# ---------------------------------------------------------------------------
# R4: Display all authorized accounts in Materials & Packaging Ledger
# ---------------------------------------------------------------------------


def test_r4_oauth_accounts_returns_all_brands_universal_and_expired(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
) -> None:
    other_brand = db_session.scalar(
        select(Brand).where(Brand.id != default_brand_id).order_by(Brand.id.asc())
    )
    assert other_brand is not None

    def _make_acc(
        name: str,
        brand_id: int | None,
        adv_id: str,
        status: str = "valid",
    ) -> KuaishouOAuthAccount:
        return KuaishouOAuthAccount(
            brand_id=brand_id,
            account_name=name,
            encrypted_access_token=encrypt_str(f"tok_{adv_id}"),
            encrypted_refresh_token=encrypt_str(f"ref_{adv_id}"),
            advertiser_ids=[adv_id],
            primary_advertiser_id=adv_id,
            status=status,
        )

    accounts = [
        _make_acc("品牌1有效户A", default_brand_id, "10001", "valid"),
        _make_acc("品牌1临期户B", default_brand_id, "10002", "expiring"),
        _make_acc("品牌1过期户C", default_brand_id, "10003", "expired"),
        _make_acc("品牌2有效户D", other_brand.id, "20001", "valid"),
        _make_acc("通用不限品牌户E", None, "30001", "valid"),
        _make_acc("通用已过期户F", None, "30002", "expired"),
    ]
    db_session.add_all(accounts)
    db_session.commit()

    # 1. Super admin without brand_id receives ALL 6 accounts (no 3-account limit, includes expired & universal)
    r_all = client.get("/api/v1/materials/oauth-accounts", headers=super_admin_headers)
    assert r_all.status_code == 200
    all_rows = r_all.json()
    assert len(all_rows) == 6
    names_all = {row["account_name"]: row for row in all_rows}
    assert set(names_all.keys()) == {
        "品牌1有效户A",
        "品牌1临期户B",
        "品牌1过期户C",
        "品牌2有效户D",
        "通用不限品牌户E",
        "通用已过期户F",
    }
    assert names_all["品牌1过期户C"]["status"] == "expired"
    assert names_all["通用不限品牌户E"]["brand_id"] is None
    assert names_all["通用已过期户F"]["status"] == "expired"

    # 2. Brand filter returns brand-specific + universal accounts (including expired)
    r_b1 = client.get(
        "/api/v1/materials/oauth-accounts",
        headers=super_admin_headers,
        params={"brand_id": default_brand_id},
    )
    assert r_b1.status_code == 200
    b1_names = {row["account_name"] for row in r_b1.json()}
    assert b1_names == {
        "品牌1有效户A",
        "品牌1临期户B",
        "品牌1过期户C",
        "通用不限品牌户E",
        "通用已过期户F",
    }
    assert "品牌2有效户D" not in b1_names

    r_b2 = client.get(
        "/api/v1/materials/oauth-accounts",
        headers=super_admin_headers,
        params={"brand_id": other_brand.id},
    )
    assert r_b2.status_code == 200
    b2_names = {row["account_name"] for row in r_b2.json()}
    assert b2_names == {"品牌2有效户D", "通用不限品牌户E", "通用已过期户F"}

    # 3. Brand-scoped operator (bound to default_brand_id) also receives brand 1 + universal accounts
    r_op = client.get("/api/v1/materials/oauth-accounts", headers=operator_headers)
    assert r_op.status_code == 200
    op_names = {row["account_name"] for row in r_op.json()}
    assert op_names == {
        "品牌1有效户A",
        "品牌1临期户B",
        "品牌1过期户C",
        "通用不限品牌户E",
        "通用已过期户F",
    }


# ---------------------------------------------------------------------------
# R5: Display Kuaishou user nickname for kuaishou_dsp_web accounts
# ---------------------------------------------------------------------------


def test_r5_detect_web_account_profile_and_reject_advertiser_name() -> None:
    cookies = [
        {"name": "kuaishou.ad.esp_st", "value": "esp_st_demo"},
        {"name": "kuaishou.ad.esp_ph", "value": "esp_ph_demo"},
        {"name": "passToken", "value": "pass_demo"},
    ]

    captured_requests: list[tuple[str, str, dict[str, str]]] = []

    def handler_niu(request: httpx.Request) -> httpx.Response:
        captured_requests.append((request.method, str(request.url), dict(request.headers)))
        if (
            request.method == "POST"
            and "niu.e.kuaishou.com/rest/ad/user/info/v2" in str(request.url)
        ):
            assert "kuaishou.ad.esp_ph=esp_ph_demo" in str(request.url)
            return httpx.Response(
                200,
                json={
                    "status": 200,
                    "result": 200,
                    "data": {
                        "userId": 4165694045,
                        "userName": "三资堂彩妆旗舰店",
                        "advertiserName": "派艺芽-睫毛膏-移动端（锦测）",
                    },
                },
            )
        return httpx.Response(404, json={})

    with httpx.Client(transport=httpx.MockTransport(handler_niu)) as hc:
        profile = detect_web_account_profile("kuaishou_dsp_web", cookies, http_client=hc)

    assert profile["display_name"] == "三资堂彩妆旗舰店"
    assert profile["account_id"] == "4165694045"
    assert any(
        m == "POST" and "https://niu.e.kuaishou.com/rest/ad/user/info/v2" in u
        for m, u, _ in captured_requests
    )

    # Advertiser-only responses must never be accepted as user nickname
    def handler_adv_only(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": 200,
                "result": 200,
                "data": {
                    "advertiserId": 999888,
                    "advertiserName": "派艺芽-睫毛膏-移动端（锦测）",
                    "corpName": "某广告主公司",
                    "companyName": "某企业主体",
                },
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler_adv_only)) as hc:
        adv_profile = detect_web_account_profile("kuaishou_dsp_web", cookies, http_client=hc)

    assert adv_profile["display_name"] is None

    # Secondary probe on ad.e.kuaishou.com/rest/ad/user/info/v2 when niu returns 404
    dsp_cookies = [
        {"name": "kuaishou.ad.dsp_st", "value": "dsp_st_demo"},
        {"name": "kuaishou.ad.dsp_ph", "value": "dsp_ph_demo"},
    ]

    def handler_ad_fallback(request: httpx.Request) -> httpx.Response:
        if (
            request.method == "POST"
            and "ad.e.kuaishou.com/rest/ad/user/info/v2" in str(request.url)
        ):
            assert "kuaishou.ad.dsp_ph=dsp_ph_demo" in str(request.url)
            return httpx.Response(
                200,
                json={
                    "status": 200,
                    "result": 200,
                    "data": {"userId": 12345678, "userName": "金牛备用用户昵称"},
                },
            )
        return httpx.Response(404, json={})

    with httpx.Client(transport=httpx.MockTransport(handler_ad_fallback)) as hc:
        ad_profile = detect_web_account_profile("kuaishou_dsp_web", dsp_cookies, http_client=hc)

    assert ad_profile["display_name"] == "金牛备用用户昵称"
    assert ad_profile["account_id"] == "12345678"


def test_r5_test_pool_item_refreshes_qr_label_and_preserves_custom_label(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Existing QR-scanned record (pre-fix shape: custom_label unset, label == detected_name == advertiser name)
    qr_item = CredentialPoolItem(
        provider="kuaishou_dsp_web",
        label="派艺芽-睫毛膏-移动端（锦测）",
        public_identifier="4165694045",
        encrypted_payload=encrypt_json(
            {
                "cookies": [
                    {"name": "kuaishou.ad.esp_st", "value": "esp_st_1"},
                    {"name": "kuaishou.ad.esp_ph", "value": "esp_ph_1"},
                    {"name": "passToken", "value": "pt_1"},
                    {"name": "userId", "value": "4165694045"},
                ]
            }
        ),
        meta={
            "login_method": "qr_scan",
            "detected_name": "派艺芽-睫毛膏-移动端（锦测）",
        },
        sort_order=0,
        is_active=True,
        status="active",
    )
    db_session.add(qr_item)
    db_session.commit()
    db_session.refresh(qr_item)

    # User-customized label record must keep its custom label
    custom_item = create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="派艺芽-睫毛膏-移动端（锦测）",
        public_identifier="4165694045",
        payload={
            "cookies": [
                {"name": "kuaishou.ad.esp_st", "value": "esp_st_2"},
                {"name": "kuaishou.ad.esp_ph", "value": "esp_ph_2"},
                {"name": "passToken", "value": "pt_2"},
                {"name": "userId", "value": "4165694045"},
            ]
        },
        meta={"login_method": "qr_scan", "detected_name": "派艺芽-睫毛膏-移动端（锦测）"},
    )
    custom_item = update_pool_item(
        db_session,
        custom_item,
        label="自定义金牛主号",
    )
    assert custom_item.meta.get("custom_label") is True

    def pool_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and url.startswith("https://ad.e.kuaishou.com/"):
            return httpx.Response(200, text="<html>ok</html>")
        if (
            request.method == "POST"
            and "niu.e.kuaishou.com/rest/ad/user/info/v2" in url
        ):
            return httpx.Response(
                200,
                json={
                    "status": 200,
                    "result": 200,
                    "data": {
                        "userId": 4165694045,
                        "userName": "三资堂彩妆旗舰店",
                        "advertiserName": "派艺芽-睫毛膏-移动端（锦测）",
                    },
                },
            )
        return httpx.Response(404, json={})

    orig_client = httpx.Client
    monkeypatch.setattr(
        "app.services.credential_pool.httpx.Client",
        lambda *a, **kw: orig_client(*a, transport=httpx.MockTransport(pool_handler), **kw),
    )

    # Test via HTTP API endpoint POST /api/v1/system/credential-pool/{id}/test
    resp_qr = client.post(
        f"/api/v1/system/credential-pool/{qr_item.id}/test",
        headers=super_admin_headers,
    )
    assert resp_qr.status_code == 200
    qr_out = resp_qr.json()
    assert qr_out["status"] == "active"
    assert qr_out["label"] == "三资堂彩妆旗舰店"
    assert qr_out["public_identifier"] == "4165694045"
    assert qr_out["meta"]["detected_name"] == "三资堂彩妆旗舰店"

    # Also verify service-level test_pool_item preserves custom_label=True
    with orig_client(transport=httpx.MockTransport(pool_handler)) as hc:
        tested_custom = check_pool_item(db_session, custom_item, http_client=hc)

    assert tested_custom.status == "active"
    assert tested_custom.label == "自定义金牛主号"
    assert tested_custom.public_identifier == "4165694045"
    assert tested_custom.meta.get("detected_name") == "三资堂彩妆旗舰店"
