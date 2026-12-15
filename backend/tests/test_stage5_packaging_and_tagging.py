from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import resolve_audit_action_label
from app.models.auth import User
from app.models.packaging import CommentGroup, CommentItem, Material, PackagingOrder
from app.services.credential_pool import create_pool_item
from app.services.credential_pool import test_pool_item as check_pool_item
from app.services.kuaishou_rename import (
    ESP_WEB_ADD_TAG_URL,
    PACKAGED_TAG,
    _extract_cookie_value,
    tag_material_with_fallback,
)


def test_extract_cookie_value_and_pool_item_esp_check(db_session: Session) -> None:
    assert _extract_cookie_value(
        {"cookie": "a=1; kuaishou.ad.esp_ph=ph_val_123; b=2"}, "kuaishou.ad.esp_ph"
    ) == "ph_val_123"
    assert _extract_cookie_value(
        {"cookies": [{"name": "kuaishou.ad.esp_ph", "value": "ph_list_456"}]},
        "kuaishou.ad.esp_ph",
    ) == "ph_list_456"
    assert _extract_cookie_value({"cookie": "a=1"}, "kuaishou.ad.esp_ph") is None

    item_with_esp = create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="金牛含ESP",
        payload={
            "cookies": [
                {"name": "kuaishou.ad.dsp_st", "value": "dsp1"},
                {"name": "kuaishou.ad.esp_ph", "value": "esp_ph_ok"},
            ]
        },
    )
    item_without_esp = create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="金牛缺ESP",
        payload={"cookies": [{"name": "kuaishou.ad.dsp_st", "value": "dsp2"}]},
    )

    with httpx.Client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"result": 1}))
    ) as hc:
        tested_ok = check_pool_item(db_session, item_with_esp, http_client=hc)
        tested_missing = check_pool_item(db_session, item_without_esp, http_client=hc)

    assert tested_ok.meta.get("has_esp_tag_cookie") is True
    assert tested_ok.meta.get("esp_tag_message") == "已包含磁力金牛打标凭据"
    assert tested_ok.last_error is None

    assert tested_missing.meta.get("has_esp_tag_cookie") is False
    assert (
        tested_missing.meta.get("esp_tag_message")
        == "缺少磁力金牛(niu.e.kuaishou.com)登录态，请重新扫码以启用自动打标"
    )
    assert (
        tested_missing.last_error
        == "缺少磁力金牛(niu.e.kuaishou.com)登录态，请重新扫码以启用自动打标"
    )


def test_esp_web_add_tag_success_and_tag_merge(db_session: Session, default_brand_id: int) -> None:
    create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="金牛ESP主号",
        payload={
            "cookies": [
                {"name": "kuaishou.ad.esp_st", "value": "esp_st_secret"},
                {"name": "kuaishou.ad.esp_ph", "value": "esp_ph_token_99"},
            ]
        },
    )

    mat = Material(
        photo_id="photo_esp_1",
        photo_name="ESP测试素材",
        photo_tag=["美妆", "美妆", "爆款"],
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(mat)
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        assert url.startswith(f"{ESP_WEB_ADD_TAG_URL}?kuaishou.ad.esp_ph=esp_ph_token_99")
        assert request.headers.get("Origin") == "https://niu.e.kuaishou.com"
        assert request.headers.get("Referer") == "https://niu.e.kuaishou.com/"
        assert "kuaishou.ad.esp_ph=esp_ph_token_99" in (request.headers.get("Cookie") or "")
        body = json.loads(request.content.decode("utf-8"))
        assert body == {"photoIds": ["photo_esp_1"], "photoTags": [PACKAGED_TAG]}
        return httpx.Response(
            200,
            json={"result": 1, "data": {"successCount": 1, "failedCount": 0}},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        ok, updated = tag_material_with_fallback(db_session, mat, http_client=hc)

    assert ok is True
    assert updated.rename_status == "success"
    assert updated.rename_tier_used == "esp_web_add_tag"
    assert updated.rename_error is None
    assert updated.photo_tag == ["美妆", "爆款", PACKAGED_TAG]


def test_batch_create_orders_and_search_enriched(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
) -> None:
    group = CommentGroup(
        name="精包测试组",
        package_type="refined",
        brand_id=default_brand_id,
    )
    db_session.add(group)
    db_session.flush()

    items = [
        CommentItem(group_id=group.id, package_type="refined", content=f"精包评论{i}")
        for i in range(1, 6)
    ]
    mat_ok = Material(
        photo_id="p_batch_ok",
        photo_name="100%_测试视频",
        short_url="https://v.kuaishou.com/ok123",
        brand_id=default_brand_id,
        rename_status="success",
        rename_tier_used="esp_web_add_tag",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat_no_url = Material(
        photo_id="p_batch_no_url",
        photo_name="无短链素材",
        short_url=None,
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([*items, mat_ok, mat_no_url])
    db_session.commit()

    resp = client.post(
        "/api/v1/packaging/orders/batch",
        headers=operator_headers,
        json={
            "photo_ids": ["p_batch_ok", "p_batch_ok", "p_batch_no_url", "p_missing"],
            "package_type": "refined",
            "group_id": group.id,
            "comment_count": 3,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_requested"] == 3
    assert data["created_count"] == 1
    assert data["failed_count"] == 2
    created_order = data["created"][0]
    assert created_order["photo_id"] == "p_batch_ok"
    assert created_order["photo_name"] == "100%_测试视频"
    assert created_order["rename_status"] == "success"
    assert created_order["rename_tier_used"] == "esp_web_add_tag"
    assert created_order["comment_count"] == 3

    failed_map = {f["photo_id"]: f["error"] for f in data["failed"]}
    assert "p_batch_no_url" in failed_map
    assert "p_missing" in failed_map

    # Search by escaped %_ in photo_name
    list_resp = client.get(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        params={"search": "100%_"},
    )
    assert list_resp.status_code == 200
    listed = list_resp.json()
    assert listed["total"] == 1
    assert listed["items"][0]["photo_id"] == "p_batch_ok"
    assert listed["items"][0]["photo_name"] == "100%_测试视频"

    # Search by customer_sn
    sn = created_order["customer_sn"]
    sn_resp = client.get(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        params={"search": sn[:10]},
    )
    assert sn_resp.status_code == 200
    assert sn_resp.json()["total"] == 1

    # Audit label check
    assert (
        resolve_audit_action_label("POST", "/api/v1/packaging/orders/batch", "post:packaging/orders/batch")
        == "批量发起包装下单"
    )


def test_r5_extract_name_from_json_priority() -> None:
    from app.services.credential_pool import _extract_name_from_json

    # User nickname priority in QR profile extraction (must NOT return advertiserName/corpName)
    name_only_adv, _ = _extract_name_from_json(
        {"advertiserName": "派艺芽-睫毛膏-移动端（锦测）", "corpName": "跑红"}
    )
    assert name_only_adv is None
    nick, uid = _extract_name_from_json(
        {
            "advertiserName": "派艺芽-睫毛膏-移动端（锦测）",
            "userName": "快手运营主号",
            "userId": "889900",
        }
    )
    assert nick == "快手运营主号"
    assert uid == "889900"


def test_r1_comment_style_removed_and_single_group_ordering(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import YunyekaGoodsMapping

    # 1. Removed comment_style endpoints return 404/405
    assert client.get("/api/v1/comments/styles", headers=operator_headers).status_code in (404, 405)
    assert (
        client.post(
            "/api/v1/comments/styles",
            headers=operator_headers,
            json={"name": "种草安利"},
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

    # 2. Preserve 文评/图评 audit labels
    assert (
        resolve_audit_action_label("POST", "/api/v1/comments/items/batch-import", "post:comments/items/batch-import")
        == "批量导入文评评论"
    )
    assert (
        resolve_audit_action_label("PUT", "/api/v1/packaging/yunyeka/mappings", "put:packaging/yunyeka/mappings")
        == "配置嗨创文评商品"
    )
    assert (
        resolve_audit_action_label("POST", "/api/v1/packaging/orders/1/confirm-refined", "post:packaging/orders/1/confirm-refined")
        == "确认图评完成"
    )

    # 3. Single-group import, pick-preview, and order creation without comment_style
    grp = CommentGroup(
        name="单组文评测试",
        package_type="crude",
        brand_id=default_brand_id,
    )
    mat = Material(
        photo_id="p_single_group_01",
        photo_name="单组下单素材",
        short_url="https://v.kuaishou.com/single01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mapping = YunyekaGoodsMapping(
        goods_id=777,
        goods_name="文评测试商品",
        goods_type=0,
        goods_price="0.1",
        goods_min_num=1,
        goods_max_num=200,
        goods_beishu=1,
        goods_refund=0,
        goods_cfxd=1,
        raw_params=[],
        field_mapping={},
        is_default_crude=True,
    )
    db_session.add_all([grp, mat, mapping])
    db_session.commit()
    db_session.refresh(grp)

    imp = client.post(
        "/api/v1/comments/items/batch-import",
        headers=operator_headers,
        json={
            "group_id": grp.id,
            "package_type": "crude",
            "contents": ["1. 真的很好用", "2. 回购第三次了", "3. 质地很清爽"],
        },
    )
    assert imp.status_code == 201, imp.text
    imp_data = imp.json()
    assert imp_data["imported_count"] == 3
    assert "comment_style" not in imp_data["items"][0]

    g_resp = client.get("/api/v1/comments/groups", headers=operator_headers)
    assert g_resp.status_code == 200
    target_grp = [g for g in g_resp.json() if g["id"] == grp.id][0]
    assert target_grp["item_count"] == 3
    assert "style_counts" not in target_grp

    p_resp = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={"material_id": mat.id, "group_id": grp.id, "count": 2},
    )
    assert p_resp.status_code == 200, p_resp.text
    pdata = p_resp.json()
    assert len(pdata["items"]) == 2
    assert "style_shortages" not in pdata
    assert "comment_style" not in pdata["items"][0]

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        lambda *a, **kw: ({"yunyeka_order_id": "Y_SINGLE_01"}, None),
    )
    ord_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp.id,
            "comment_count": 2,
            "selected_comment_ids": [it["id"] for it in pdata["items"]],
        },
    )
    assert ord_resp.status_code == 201, ord_resp.text
    ord_data = ord_resp.json()
    assert ord_data["comment_count"] == 2
    assert ord_data["status"] == "processing"
    assert all("comment_style" not in snap for snap in ord_data["comments_snapshot"])


def test_r2_comment_group_name_uniqueness_by_package_type(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    default_brand_id: int,
) -> None:
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError
    from app.models.auth import Brand, User

    other_brand = db_session.scalar(select(Brand).where(Brand.id != default_brand_id))
    assert other_brand is not None

    # 1. Same brand, crude + refined with the same name -> both succeed
    r_crude = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "同名测试组", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r_crude.status_code == 201, r_crude.text

    r_refined = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "同名测试组", "package_type": "refined", "brand_id": default_brand_id},
    )
    assert r_refined.status_code == 201, r_refined.text

    # 2. Same brand, same package_type, same name -> 409 Conflict
    r_dup_crude = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "同名测试组", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r_dup_crude.status_code == 409
    assert r_dup_crude.json()["detail"] == "该品牌下同类型评论分组名称已存在"

    r_dup_refined = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "同名测试组", "package_type": "refined", "brand_id": default_brand_id},
    )
    assert r_dup_refined.status_code == 409
    assert r_dup_refined.json()["detail"] == "该品牌下同类型评论分组名称已存在"

    # 3. Different brand, same package_type, same name -> succeeds
    r_other_brand = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "同名测试组", "package_type": "crude", "brand_id": other_brand.id},
    )
    assert r_other_brand.status_code == 201, r_other_brand.text

    # 4. PATCH update: allowed to rename refined group to match another crude group's name, rejected on same package_type
    r_crude2 = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "文评第二组", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r_crude2.status_code == 201
    crude2_id = r_crude2.json()["id"]

    r_refined2 = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "图评第二组", "package_type": "refined", "brand_id": default_brand_id},
    )
    assert r_refined2.status_code == 201
    refined2_id = r_refined2.json()["id"]

    # Renaming refined2 to "文评第二组" (which only exists in crude) succeeds
    p_cross = client.patch(
        f"/api/v1/comments/groups/{refined2_id}",
        headers=super_admin_headers,
        json={"name": "文评第二组"},
    )
    assert p_cross.status_code == 200, p_cross.text

    # Renaming crude2 to "同名测试组" (which exists in crude) fails with 409
    p_dup = client.patch(
        f"/api/v1/comments/groups/{crude2_id}",
        headers=super_admin_headers,
        json={"name": "同名测试组"},
    )
    assert p_dup.status_code == 409
    assert p_dup.json()["detail"] == "该品牌下同类型评论分组名称已存在"

    # 5. DB-level unique constraint check
    db_session.add(
        CommentGroup(name="同名测试组", package_type="crude", brand_id=default_brand_id)
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


# ---------------------------------------------------------------------------
# Manual Packaging v2 (Milestone 4) Acceptance & Regression Tests
# ---------------------------------------------------------------------------


def test_v2_alembic_e1f2_to_f2a3_backfill_downgrade_reupgrade_and_check(
    tmp_path: "Path",
) -> None:
    import os
    import sqlite3
    import subprocess
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[1]
    db_file = tmp_path / "manual_packaging_v2_migration.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_file.as_posix()}"

    def run_alembic(*args: str) -> str:
        proc = subprocess.run(
            ["uv", "run", "--python", "3.12", "alembic", *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert (
            proc.returncode == 0
        ), f"alembic {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
        return proc.stdout + proc.stderr

    # Upgrade to previous head e1f2a3b4c5d6 and seed pre-v2 rows
    run_alembic("upgrade", "e1f2a3b4c5d6")
    now = "2026-12-08 12:00:00"
    conn = sqlite3.connect(str(db_file))
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO yunyeka_goods_mappings (
                goods_id, goods_name, goods_type, goods_price,
                goods_min_num, goods_max_num, goods_beishu, goods_refund, goods_cfxd,
                raw_params, field_mapping, is_default_crude, updated_at
            ) VALUES (
                9101, '老文评商品原名', 0, '0.150000',
                5, 100, 1, 0, 1,
                '[]', '{}', 1, ?
            )
            """,
            (now,),
        )
        cur.execute(
            """
            INSERT INTO materials (
                photo_id, photo_name, short_url, is_packaged, package_count,
                rename_status, visibility_status, created_at, updated_at
            ) VALUES ('mig_p1', '迁移测试视频', 'https://v.kuaishou.com/mig1', 0, 0, 'none', 'unknown', ?, ?)
            """,
            (now, now),
        )
        mat_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO packaging_orders (
                material_id, photo_id, short_url_snapshot, package_type,
                comment_count, selected_comment_ids, comments_snapshot,
                customer_sn, order_start_num, order_end_num, order_num,
                status, created_at, updated_at
            ) VALUES (?, 'mig_p1', 'https://v.kuaishou.com/mig1', 'crude', 5, '[]', '[]', 'sn_mig_crude', 0, 0, 5, 'processing', ?, ?)
            """,
            (mat_id, now, now),
        )
        cur.execute(
            """
            INSERT INTO packaging_orders (
                material_id, photo_id, short_url_snapshot, package_type,
                comment_count, selected_comment_ids, comments_snapshot,
                customer_sn, order_start_num, order_end_num, order_num,
                status, created_at, updated_at
            ) VALUES (?, 'mig_p1', 'https://v.kuaishou.com/mig1', 'refined', 3, '[]', '[]', 'sn_mig_refined', 0, 0, 3, 'waiting_manual', ?, ?)
            """,
            (mat_id, now, now),
        )
        conn.commit()
    finally:
        conn.close()

    # Upgrade to f2a3b4c5d6e7 and verify schema + backfills
    run_alembic("upgrade", "f2a3b4c5d6e7")
    out_curr = run_alembic("current")
    assert "f2a3b4c5d6e7" in out_curr

    conn = sqlite3.connect(str(db_file))
    try:
        cur = conn.cursor()
        mapping_cols = [
            r[1] for r in cur.execute("PRAGMA table_info(yunyeka_goods_mappings)").fetchall()
        ]
        assert {"display_name", "packaging_kind", "requires_comments"} <= set(mapping_cols)

        order_cols = [
            r[1] for r in cur.execute("PRAGMA table_info(packaging_orders)").fetchall()
        ]
        assert {"packaging_kind", "goods_display_name", "group_allocations"} <= set(order_cols)

        item_cols = [
            r[1] for r in cur.execute("PRAGMA table_info(comment_items)").fetchall()
        ]
        assert "reply_content" in item_cols

        m_row = cur.execute(
            "SELECT goods_name, display_name, packaging_kind, requires_comments FROM yunyeka_goods_mappings WHERE goods_id = 9101"
        ).fetchone()
        assert m_row == ("老文评商品原名", "老文评商品原名", "text_comment", 1)

        crude_row = cur.execute(
            "SELECT package_type, packaging_kind FROM packaging_orders WHERE customer_sn = 'sn_mig_crude'"
        ).fetchone()
        assert crude_row == ("crude", "text_comment")

        refined_row = cur.execute(
            "SELECT package_type, packaging_kind FROM packaging_orders WHERE customer_sn = 'sn_mig_refined'"
        ).fetchone()
        assert refined_row == ("refined", "image_comment")
    finally:
        conn.close()

    # Downgrade back to e1f2a3b4c5d6, verify columns dropped, then re-upgrade & alembic check
    run_alembic("downgrade", "e1f2a3b4c5d6")
    out_down = run_alembic("current")
    assert "e1f2a3b4c5d6" in out_down

    conn = sqlite3.connect(str(db_file))
    try:
        cur = conn.cursor()
        mapping_cols_down = [
            r[1] for r in cur.execute("PRAGMA table_info(yunyeka_goods_mappings)").fetchall()
        ]
        assert "display_name" not in mapping_cols_down
        assert "packaging_kind" not in mapping_cols_down
        assert "requires_comments" not in mapping_cols_down

        order_cols_down = [
            r[1] for r in cur.execute("PRAGMA table_info(packaging_orders)").fetchall()
        ]
        assert "packaging_kind" not in order_cols_down
        assert "goods_display_name" not in order_cols_down
        assert "group_allocations" not in order_cols_down

        item_cols_down = [
            r[1] for r in cur.execute("PRAGMA table_info(comment_items)").fetchall()
        ]
        assert "reply_content" not in item_cols_down
    finally:
        conn.close()

    run_alembic("upgrade", "head")
    run_alembic("check")
    assert "f8a9b0c1d2e3" in run_alembic("current")


def test_v2_yunyeka_mappings_display_name_kinds_requires_comments_edit_and_delete(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
) -> None:
    # 1. Legacy PUT without display_name/packaging_kind/requires_comments -> falls back to goods_name
    r_legacy = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2001,
            "goods_name": "嗨创原名文评商品",
            "goods_type": 0,
            "goods_price": "0.10",
            "goods_min_num": 5,
            "goods_max_num": 200,
            "goods_beishu": 1,
            "field_mapping": {
                "url": {"source": "short_url"},
                "txt": {"source": "comments", "separator": "\n"},
            },
        },
    )
    assert r_legacy.status_code == 200, r_legacy.text
    d_legacy = r_legacy.json()
    assert d_legacy["display_name"] == "嗨创原名文评商品"
    assert d_legacy["packaging_kind"] == "text_comment"
    assert d_legacy["requires_comments"] is True

    # 2. Explicit empty / whitespace / null display_name -> HTTP 400
    for bad_val in ("", "   ", None):
        r_bad = client.put(
            "/api/v1/packaging/yunyeka/mappings",
            headers=super_admin_headers,
            json={
                "goods_id": 2002,
                "goods_name": "点赞商品",
                "display_name": bad_val,
                "packaging_kind": "like",
                "goods_min_num": 10,
                "goods_max_num": 500,
            },
        )
        assert r_bad.status_code == 400
        assert r_bad.json()["detail"] == "商品备注昵称不能为空"

    # Empty packaging_kind when explicitly provided -> HTTP 400
    r_bad_kind = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2002,
            "goods_name": "点赞商品",
            "display_name": "点赞昵称",
            "packaging_kind": "   ",
            "goods_min_num": 10,
            "goods_max_num": 500,
        },
    )
    assert r_bad_kind.status_code == 400
    assert r_bad_kind.json()["detail"] == "包装方式不能为空"

    # 3. Built-in packaging kinds auto-detect requires_comments
    for kind, expected_req in [
        ("text_comment", True),
        ("image_comment", True),
        ("like", False),
        ("favorite", False),
        ("share", False),
        ("view", False),
    ]:
        gid = 2100 + ["text_comment", "image_comment", "like", "favorite", "share", "view"].index(kind)
        resp = client.put(
            "/api/v1/packaging/yunyeka/mappings",
            headers=super_admin_headers,
            json={
                "goods_id": gid,
                "goods_name": f"原生_{kind}",
                "display_name": f"昵称_{kind}",
                "packaging_kind": kind,
                "goods_min_num": 1,
                "goods_max_num": 1000,
                "goods_beishu": 1,
                "field_mapping": {"link": {"source": "short_url"}},
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["requires_comments"] is expected_req

    # 4. Custom kind auto-detection from field_mapping and raw_params + explicit override
    r_custom_fm_comments = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2201,
            "goods_name": "自定义带评论",
            "display_name": "定制互动文评",
            "packaging_kind": "定制互动",
            "goods_min_num": 5,
            "goods_max_num": 100,
            "field_mapping": {
                "url": {"source": "short_url"},
                "msg": {"source": "comments", "separator": "\n"},
            },
        },
    )
    assert r_custom_fm_comments.status_code == 200
    assert r_custom_fm_comments.json()["requires_comments"] is True

    r_custom_raw_comments = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2202,
            "goods_name": "自定义raw_params话术",
            "display_name": "定制弹幕",
            "packaging_kind": "弹幕互动",
            "goods_min_num": 5,
            "goods_max_num": 100,
            "raw_params": [{"name": "话术列表", "model": "textarea1"}],
            "field_mapping": {},
        },
    )
    assert r_custom_raw_comments.status_code == 200
    assert r_custom_raw_comments.json()["requires_comments"] is True

    r_custom_qty = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2203,
            "goods_name": "自定义纯数量",
            "display_name": "定制完播",
            "packaging_kind": "完播率",
            "goods_min_num": 100,
            "goods_max_num": 5000,
            "raw_params": [{"name": "作品链接", "model": "input1"}],
            "field_mapping": {"input1": {"source": "short_url"}},
        },
    )
    assert r_custom_qty.status_code == 200
    assert r_custom_qty.json()["requires_comments"] is False

    # Explicit override requires_comments=False on custom kind with raw_params
    r_custom_override = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2204,
            "goods_name": "自定义覆写",
            "display_name": "定制关注",
            "packaging_kind": "关注",
            "requires_comments": False,
            "goods_min_num": 10,
            "goods_max_num": 100,
            "raw_params": [{"name": "评论备注", "model": "textarea"}],
            "field_mapping": {},
        },
    )
    assert r_custom_override.status_code == 200
    assert r_custom_override.json()["requires_comments"] is False

    # 5. Edit existing mapping (PUT) preserves/updates display_name and packaging_kind
    r_edit = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2203,
            "goods_name": "自定义纯数量",
            "display_name": "定制完播-改名",
            "packaging_kind": "view",
            "goods_min_num": 200,
            "goods_max_num": 5000,
            "goods_beishu": 100,
            "field_mapping": {"input1": {"source": "short_url"}},
        },
    )
    assert r_edit.status_code == 200
    assert r_edit.json()["display_name"] == "定制完播-改名"
    assert r_edit.json()["packaging_kind"] == "view"
    assert r_edit.json()["goods_beishu"] == 100

    # Legacy update omitting display_name keeps existing display_name ("定制完播-改名")
    r_edit_legacy = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 2203,
            "goods_name": "自定义纯数量",
            "goods_min_num": 200,
            "goods_max_num": 5000,
            "goods_beishu": 100,
        },
    )
    assert r_edit_legacy.status_code == 200
    assert r_edit_legacy.json()["display_name"] == "定制完播-改名"

    # Operator (lacking system:config) cannot DELETE
    r_del_forbidden = client.delete(
        "/api/v1/packaging/yunyeka/mappings/2203", headers=operator_headers
    )
    assert r_del_forbidden.status_code == 403

    # 6. DELETE mapping succeeds and subsequent DELETE returns 404
    r_del = client.delete(
        "/api/v1/packaging/yunyeka/mappings/2203", headers=super_admin_headers
    )
    assert r_del.status_code == 200
    assert r_del.json()["message"] == "已删除嗨创商品配置"

    listed = client.get("/api/v1/packaging/yunyeka/mappings", headers=operator_headers)
    assert listed.status_code == 200
    assert all(m["goods_id"] != 2203 for m in listed.json())

    r_del_404 = client.delete(
        "/api/v1/packaging/yunyeka/mappings/2203", headers=super_admin_headers
    )
    assert r_del_404.status_code == 404
    assert r_del_404.json()["detail"] == "未找到对应的嗨创商品配置"


def test_v2_multi_group_pick_preview_shortages_replace_and_active_counts(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
) -> None:
    grp_a = CommentGroup(name="好评种草组", package_type="crude", brand_id=default_brand_id)
    grp_b = CommentGroup(name="功效问答组", package_type="crude", brand_id=default_brand_id)
    mat = Material(
        photo_id="p_multi_pick_01",
        photo_name="多组抽评测试素材",
        short_url="https://v.kuaishou.com/mp01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([grp_a, grp_b, mat])
    db_session.flush()

    a_items = [
        CommentItem(
            group_id=grp_a.id,
            package_type="crude",
            content=f"种草评论A{i}",
            reply_content=f"回复A{i}" if i == 1 else None,
            is_active=True,
        )
        for i in range(1, 5)
    ]
    # Include 1 inactive item in grp_b (total=3, active=2)
    b_items = [
        CommentItem(
            group_id=grp_b.id,
            package_type="crude",
            content="问答评论B1",
            reply_content="回复B1",
            is_active=True,
        ),
        CommentItem(
            group_id=grp_b.id,
            package_type="crude",
            content="问答评论B2",
            is_active=True,
        ),
        CommentItem(
            group_id=grp_b.id,
            package_type="crude",
            content="已停用B3",
            is_active=False,
        ),
    ]
    db_session.add_all([*a_items, *b_items])
    db_session.commit()

    # Check item_count vs active_item_count on groups list
    g_resp = client.get("/api/v1/comments/groups", headers=operator_headers)
    assert g_resp.status_code == 200
    g_map = {g["id"]: g for g in g_resp.json()}
    assert g_map[grp_a.id]["item_count"] == 4
    assert g_map[grp_a.id]["active_item_count"] == 4
    assert g_map[grp_b.id]["item_count"] == 3
    assert g_map[grp_b.id]["active_item_count"] == 2

    # 1. Empty allocations and no group_id -> 400
    r_empty = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={"material_id": mat.id, "group_allocations": []},
    )
    assert r_empty.status_code == 400

    # 2. Exceeding 200 total requested -> 400
    r_over = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "group_allocations": [
                {"group_id": grp_a.id, "count": 120},
                {"group_id": grp_b.id, "count": 81},
            ],
        },
    )
    assert r_over.status_code == 400
    assert r_over.json()["detail"] == "单次抽评总条数不能超过 200 条"

    # 3. Multi-group allocation with duplicate group_id merge + shortage on grp_b
    # grp_a: 1 + 2 = 3 requested (4 available -> no shortage)
    # grp_b: 5 requested (2 active available -> shortage!)
    r_multi = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "group_allocations": [
                {"group_id": grp_a.id, "count": 1},
                {"group_id": grp_b.id, "count": 5},
                {"group_id": grp_a.id, "count": 2},
            ],
        },
    )
    assert r_multi.status_code == 200, r_multi.text
    mdata = r_multi.json()
    assert len(mdata["items"]) == 5  # 3 from A + 2 active from B
    assert all(it["content"] != "已停用B3" for it in mdata["items"])
    assert all(it["group_name"] in ("好评种草组", "功效问答组") for it in mdata["items"])
    b1_hits = [it for it in mdata["items"] if it["content"] == "问答评论B1"]
    assert len(b1_hits) == 1
    assert b1_hits[0]["reply_content"] == "回复B1"

    assert len(mdata["group_shortages"]) == 1
    shortage = mdata["group_shortages"][0]
    assert shortage == {
        "group_id": grp_b.id,
        "group_name": "功效问答组",
        "requested": 5,
        "available": 2,
        "picked": 2,
    }

    # 4. Same-group_id replacement via exclude_ids on grp_a (4 items total, exclude 3 -> gets the 4th)
    picked_a_ids = [it["id"] for it in mdata["items"] if it["group_id"] == grp_a.id]
    assert len(picked_a_ids) == 3
    r_replace = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "group_id": grp_a.id,
            "count": 1,
            "exclude_ids": picked_a_ids,
        },
    )
    assert r_replace.status_code == 200
    rep_items = r_replace.json()["items"]
    assert len(rep_items) == 1
    assert rep_items[0]["group_id"] == grp_a.id
    assert rep_items[0]["group_name"] == "好评种草组"
    assert rep_items[0]["id"] not in picked_a_ids

    # 5. Backward-compatible single group_id + count
    r_compat = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={"photo_id": mat.photo_id, "group_id": grp_b.id, "count": 2},
    )
    assert r_compat.status_code == 200
    assert len(r_compat.json()["items"]) == 2
    assert r_compat.json()["group_shortages"] == []


def test_v2_quantity_only_combo_batch_and_sync_tagging(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import YunyekaGoodsMapping
    from app.services.packaging import sync_yunyeka_orders

    grp1 = CommentGroup(name="组合组1", package_type="crude", brand_id=default_brand_id)
    grp2 = CommentGroup(name="组合组2", package_type="crude", brand_id=default_brand_id)
    mat1 = Material(
        photo_id="p_combo_01",
        photo_name="组合测试素材1",
        short_url="https://v.kuaishou.com/combo01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat2 = Material(
        photo_id="p_combo_02",
        photo_name="组合测试素材2",
        short_url="https://v.kuaishou.com/combo02",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat_no_url = Material(
        photo_id="p_combo_nourl",
        photo_name="无短链组合素材",
        short_url=None,
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_text = YunyekaGoodsMapping(
        goods_id=3001,
        goods_name="标准文评",
        display_name="高转化文评套餐",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=0,
        goods_price="0.20",
        goods_min_num=2,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={
            "url": {"source": "short_url"},
            "txt": {"source": "comments", "separator": "\n"},
        },
    )
    m_like = YunyekaGoodsMapping(
        goods_id=3002,
        goods_name="快手点赞包",
        display_name="极速点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price="0.05",
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=10,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    m_view = YunyekaGoodsMapping(
        goods_id=3003,
        goods_name="快手播放包",
        display_name="千次播放",
        packaging_kind="view",
        requires_comments=False,
        goods_type=0,
        goods_price="0.01",
        goods_min_num=100,
        goods_max_num=5000,
        goods_beishu=100,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    db_session.add_all([grp1, grp2, mat1, mat2, mat_no_url, m_text, m_like, m_view])
    db_session.flush()

    c1 = CommentItem(group_id=grp1.id, package_type="crude", content="文评一", reply_content="答复一")
    c2 = CommentItem(group_id=grp2.id, package_type="crude", content="文评二")
    c3 = CommentItem(group_id=grp2.id, package_type="crude", content="文评三")
    db_session.add_all([c1, c2, c3])
    db_session.commit()

    dispatched_calls: list[dict] = []

    def fake_create_order(db, **kwargs):
        idx = len(dispatched_calls) + 1
        dispatched_calls.append(kwargs)
        return ({"yunyeka_order_id": f"Y_V2_{idx}"}, None)

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        fake_create_order,
    )

    # 1. Single quantity-only order (like) without group_id
    r_single_like = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat1.id,
            "yunyeka_goods_id": 3002,
            "packaging_kind": "like",
            "order_num": 50,
        },
    )
    assert r_single_like.status_code == 201, r_single_like.text
    like_ord = r_single_like.json()
    assert like_ord["package_type"] == "crude"
    assert like_ord["packaging_kind"] == "like"
    assert like_ord["goods_display_name"] == "极速点赞"
    assert like_ord["order_num"] == 50
    assert like_ord["comment_count"] == 0
    assert like_ord["selected_comment_ids"] == []
    assert like_ord["comments_snapshot"] == []
    assert like_ord["group_allocations"] is None
    assert dispatched_calls[-1]["order_num"] == 50
    assert dispatched_calls[-1]["goods_model"] == {"url": "https://v.kuaishou.com/combo01"}

    # 2. Combo order: text_comment (multi-group) + like + view -> 3 independent PackagingOrder rows
    r_combo = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat1.id,
            "modes": [
                {
                    "yunyeka_goods_id": 3001,
                    "packaging_kind": "text_comment",
                    "group_allocations": [
                        {"group_id": grp1.id, "count": 1},
                        {"group_id": grp2.id, "count": 2},
                    ],
                },
                {
                    "yunyeka_goods_id": 3002,
                    "packaging_kind": "like",
                    "order_num": 30,
                },
                {
                    "yunyeka_goods_id": 3003,
                    "packaging_kind": "view",
                    "order_num": 200,
                },
            ],
        },
    )
    assert r_combo.status_code == 200, r_combo.text
    cdata = r_combo.json()
    assert cdata["total_requested"] == 3
    assert cdata["created_count"] == 3
    assert cdata["failed_count"] == 0
    created_kinds = [o["packaging_kind"] for o in cdata["created"]]
    assert created_kinds == ["text_comment", "like", "view"]

    text_ord = cdata["created"][0]
    assert text_ord["goods_display_name"] == "高转化文评套餐"
    assert text_ord["comment_count"] == 3
    assert text_ord["order_num"] == 3
    assert text_ord["group_allocations"] == [
        {"group_id": grp1.id, "group_name": "组合组1", "count": 1},
        {"group_id": grp2.id, "group_name": "组合组2", "count": 2},
    ]
    assert len(text_ord["comments_snapshot"]) == 3

    # Filter orders by packaging_kind
    r_filter_view = client.get(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        params={"packaging_kind": "view"},
    )
    assert r_filter_view.status_code == 200
    assert r_filter_view.json()["total"] == 1
    assert r_filter_view.json()["items"][0]["goods_display_name"] == "千次播放"

    # 3. Multi-mode batch order across [mat1, mat2, mat2(dup), mat_no_url, missing] x [text_comment, like]
    r_batch = client.post(
        "/api/v1/packaging/orders/batch",
        headers=operator_headers,
        json={
            "photo_ids": ["p_combo_01", "p_combo_02", "p_combo_02", "p_combo_nourl", "p_combo_missing"],
            "modes": [
                {
                    "yunyeka_goods_id": 3001,
                    "packaging_kind": "text_comment",
                    "group_allocations": [
                        {"group_id": grp1.id, "count": 1},
                        {"group_id": grp2.id, "count": 1},
                    ],
                },
                {
                    "yunyeka_goods_id": 3002,
                    "packaging_kind": "like",
                    "order_num": 20,
                },
            ],
        },
    )
    assert r_batch.status_code == 200, r_batch.text
    bdata = r_batch.json()
    # 4 unique photo_ids * 2 modes = 8
    assert bdata["total_requested"] == 8
    assert bdata["created_count"] == 4
    assert bdata["failed_count"] == 4
    assert {(f["photo_id"], f["packaging_kind"]) for f in bdata["failed"]} == {
        ("p_combo_nourl", "text_comment"),
        ("p_combo_nourl", "like"),
        ("p_combo_missing", "text_comment"),
        ("p_combo_missing", "like"),
    }

    # 4. sync_yunyeka_orders completes quantity-only order WITHOUT re-triggering 已包装 tagging
    # (tagging is triggered asynchronously right after order submission, not on completion)
    create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="金牛打标号",
        payload={
            "cookies": [
                {"name": "kuaishou.ad.esp_st", "value": "st_sync"},
                {"name": "kuaishou.ad.esp_ph", "value": "ph_sync"},
            ]
        },
    )

    like_row = db_session.get(PackagingOrder, like_ord["id"])
    assert like_row is not None
    like_row.order_start_num = 100
    like_row.order_end_num = 100
    db_session.commit()

    tag_requests: list[dict] = []

    def esp_tag_handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "v.kuaishou.com" in url:
            return httpx.Response(200, text='<html>"likeCount":150</html>')
        if ESP_WEB_ADD_TAG_URL in url:
            tag_requests.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={"result": 1, "data": {"successCount": 1}})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(esp_tag_handler)) as hc:
        sync_res = sync_yunyeka_orders(db_session, http_client=hc, force=True)

    assert sync_res["completed"] == 1
    db_session.expire_all()
    refreshed_like = db_session.get(PackagingOrder, like_ord["id"])
    assert refreshed_like is not None
    assert refreshed_like.status == "completed"
    assert refreshed_like.order_end_num == 150
    refreshed_mat1 = db_session.get(Material, mat1.id)
    assert refreshed_mat1 is not None
    assert refreshed_mat1.is_packaged is True
    assert refreshed_mat1.package_count >= 1
    assert tag_requests == []


def test_v2_yunyeka_min_max_beishu_validation_before_http_call(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import YunyekaGoodsMapping

    grp = CommentGroup(name="限制校验组", package_type="crude", brand_id=default_brand_id)
    mat = Material(
        photo_id="p_limit_01",
        photo_name="限制校验素材",
        short_url="https://v.kuaishou.com/limit01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_txt = YunyekaGoodsMapping(
        goods_id=4001,
        goods_name="倍数文评",
        display_name="倍数文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_price="0.1",
        goods_min_num=4,
        goods_max_num=10,
        goods_beishu=2,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments"}},
    )
    m_like = YunyekaGoodsMapping(
        goods_id=4002,
        goods_name="倍数点赞",
        display_name="倍数点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_price="0.05",
        goods_min_num=10,
        goods_max_num=100,
        goods_beishu=10,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    db_session.add_all([grp, mat, m_txt, m_like])
    db_session.flush()
    items = [
        CommentItem(group_id=grp.id, package_type="crude", content=f"限校{i}")
        for i in range(1, 7)
    ]
    db_session.add_all(items)
    db_session.commit()

    called = 0

    def fail_if_called(*args, **kwargs):
        nonlocal called
        called += 1
        raise AssertionError("Yunyeka HTTP must not be called when quantity validation fails")

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover", fail_if_called
    )

    # Single order: below min (2 < 4)
    r1 = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "yunyeka_goods_id": 4001,
            "group_id": grp.id,
            "comment_count": 2,
        },
    )
    assert r1.status_code == 400
    assert "[4, 10]" in r1.json()["detail"]

    # Single order: non-multiple (5 % 2 != 0)
    r2 = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "yunyeka_goods_id": 4001,
            "group_id": grp.id,
            "comment_count": 5,
        },
    )
    assert r2.status_code == 400
    assert "倍数 2" in r2.json()["detail"]

    # Single quantity-only order: above max (200 > 100) and non-multiple (15 % 10 != 0)
    r3 = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "yunyeka_goods_id": 4002,
            "packaging_kind": "like",
            "order_num": 200,
        },
    )
    assert r3.status_code == 400
    assert "[10, 100]" in r3.json()["detail"]

    r4 = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "yunyeka_goods_id": 4002,
            "packaging_kind": "like",
            "order_num": 15,
        },
    )
    assert r4.status_code == 400
    assert "倍数 10" in r4.json()["detail"]

    # Combo: mode 1 is valid (4 comments), mode 2 is invalid (15 not multiple of 10)
    # -> Must reject BEFORE mode 1 dispatches Yunyeka!
    r5 = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "modes": [
                {
                    "yunyeka_goods_id": 4001,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 4}],
                },
                {
                    "yunyeka_goods_id": 4002,
                    "packaging_kind": "like",
                    "order_num": 15,
                },
            ],
        },
    )
    assert r5.status_code == 400
    assert "倍数 10" in r5.json()["detail"]

    # Batch v2: requested 6 comments but group only has 6, check non-multiple 5 -> 400 before Yunyeka
    r6 = client.post(
        "/api/v1/packaging/orders/batch",
        headers=operator_headers,
        json={
            "photo_ids": ["p_limit_01"],
            "modes": [
                {
                    "yunyeka_goods_id": 4001,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 5}],
                }
            ],
        },
    )
    assert r6.status_code == 400
    assert "倍数 2" in r6.json()["detail"]
    assert called == 0


def test_v2_image_comment_reserved_guard_and_legacy_refined_compat(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import YunyekaGoodsMapping

    expected_msg = "图评下单接口预留中，当前下单渠道暂未启用"

    grp_crude = CommentGroup(name="预留测试文评组", package_type="crude", brand_id=default_brand_id)
    grp_refined = CommentGroup(name="预留测试图评组", package_type="refined", brand_id=default_brand_id)
    mat = Material(
        photo_id="p_reserved_01",
        photo_name="图评预留测试素材",
        short_url="https://v.kuaishou.com/res01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_text = YunyekaGoodsMapping(
        goods_id=5001,
        goods_name="正常文评",
        display_name="正常文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_price="0.1",
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments"}},
    )
    m_img = YunyekaGoodsMapping(
        goods_id=5002,
        goods_name="预留图评商品",
        display_name="预留图评商品",
        packaging_kind="image_comment",
        requires_comments=True,
        goods_price="0.5",
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={},
    )
    db_session.add_all([grp_crude, grp_refined, mat, m_text, m_img])
    db_session.flush()
    db_session.add_all(
        [
            CommentItem(group_id=grp_crude.id, package_type="crude", content="文评可用1"),
            CommentItem(group_id=grp_refined.id, package_type="refined", content="图评可用1"),
        ]
    )
    db_session.commit()

    called = 0

    def fake_yunyeka(*args, **kwargs):
        nonlocal called
        called += 1
        return ({"yunyeka_order_id": "Y_RES_01"}, None)

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover", fake_yunyeka
    )

    # 1. Explicit packaging_kind="image_comment" on single POST /orders -> 400
    r_single_explicit = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "packaging_kind": "image_comment",
            "group_id": grp_crude.id,
            "comment_count": 1,
        },
    )
    assert r_single_explicit.status_code == 400
    assert r_single_explicit.json()["detail"] == expected_msg

    # Mapping with packaging_kind="image_comment" on single POST /orders -> 400
    r_single_map = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "yunyeka_goods_id": 5002,
            "group_id": grp_crude.id,
            "comment_count": 1,
        },
    )
    assert r_single_map.status_code == 400
    assert r_single_map.json()["detail"] == expected_msg

    # 2. Combo with image_comment mixed with valid mode -> 400 before dispatching valid mode
    r_combo_guard = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "modes": [
                {
                    "yunyeka_goods_id": 5001,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp_crude.id, "count": 1}],
                },
                {
                    "yunyeka_goods_id": 5002,
                    "packaging_kind": "image_comment",
                    "group_allocations": [{"group_id": grp_crude.id, "count": 1}],
                },
            ],
        },
    )
    assert r_combo_guard.status_code == 400
    assert r_combo_guard.json()["detail"] == expected_msg

    # 3. Batch v2 modes with image_comment -> 400
    r_batch_guard = client.post(
        "/api/v1/packaging/orders/batch",
        headers=operator_headers,
        json={
            "photo_ids": ["p_reserved_01"],
            "modes": [
                {
                    "packaging_kind": "image_comment",
                    "group_id": grp_crude.id,
                    "comment_count": 1,
                }
            ],
        },
    )
    assert r_batch_guard.status_code == 400
    assert r_batch_guard.json()["detail"] == expected_msg
    assert called == 0

    # 4. Legacy package_type="refined" (without explicit packaging_kind) still succeeds
    r_legacy_refined = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "refined",
            "group_id": grp_refined.id,
            "comment_count": 1,
        },
    )
    assert r_legacy_refined.status_code == 201, r_legacy_refined.text
    ref_ord = r_legacy_refined.json()
    assert ref_ord["package_type"] == "refined"
    assert ref_ord["packaging_kind"] == "image_comment"
    assert ref_ord["status"] == "waiting_manual"


def test_v2_reply_content_crud_and_immutable_comments_snapshot(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import YunyekaGoodsMapping

    grp_crude = CommentGroup(name="原始文评组", package_type="crude", brand_id=default_brand_id)
    grp_refined = CommentGroup(name="原始图评组", package_type="refined", brand_id=default_brand_id)
    mat = Material(
        photo_id="p_reply_snap_01",
        photo_name="回复快照测试素材",
        short_url="https://v.kuaishou.com/snap01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mapping = YunyekaGoodsMapping(
        goods_id=6001,
        goods_name="快照文评商品",
        display_name="快照文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_price="0.1",
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments"}},
    )
    db_session.add_all([grp_crude, grp_refined, mat, mapping])
    db_session.commit()
    db_session.refresh(grp_crude)
    db_session.refresh(grp_refined)

    # 1. JSON POST /api/v1/comments/items with reply_content
    r_json_create = client.post(
        "/api/v1/comments/items",
        headers=operator_headers,
        json={
            "group_id": grp_crude.id,
            "package_type": "crude",
            "content": "JSON评论正文",
            "reply_content": "  感谢关注，看主页置顶！ ",
        },
    )
    assert r_json_create.status_code == 201, r_json_create.text
    c_json = r_json_create.json()[0]
    assert c_json["reply_content"] == "感谢关注，看主页置顶！"
    assert c_json["group_name"] == "原始文评组"

    # 2. Multipart POST /api/v1/comments/items with reply_content + image
    fake_png = b"\x89PNG\r\n\x1a\nfake_png_bytes"
    r_mp_create = client.post(
        "/api/v1/comments/items",
        headers=operator_headers,
        data={
            "group_id": str(grp_refined.id),
            "package_type": "refined",
            "content": "图评正文",
            "reply_content": "图评预设回复",
        },
        files={"image": ("reply.png", fake_png, "image/png")},
    )
    assert r_mp_create.status_code == 201, r_mp_create.text
    c_mp = r_mp_create.json()[0]
    assert c_mp["reply_content"] == "图评预设回复"
    assert c_mp["group_name"] == "原始图评组"

    # 3. Multipart PATCH & JSON PATCH on reply_content
    r_mp_patch = client.patch(
        f"/api/v1/comments/items/{c_mp['id']}",
        headers=operator_headers,
        data={"reply_content": "图评回复已更新"},
        files={"image": ("reply2.png", fake_png, "image/png")},
    )
    assert r_mp_patch.status_code == 200
    assert r_mp_patch.json()["reply_content"] == "图评回复已更新"

    r_json_patch = client.patch(
        f"/api/v1/comments/items/{c_json['id']}",
        headers=operator_headers,
        json={"reply_content": "JSON回复已更新"},
    )
    assert r_json_patch.status_code == 200
    assert r_json_patch.json()["reply_content"] == "JSON回复已更新"

    # 4. List & pick-preview expose group_name + reply_content
    r_list = client.get(
        "/api/v1/comments/items",
        headers=operator_headers,
        params={"group_id": grp_crude.id},
    )
    assert r_list.status_code == 200
    listed_item = r_list.json()["items"][0]
    assert listed_item["group_name"] == "原始文评组"
    assert listed_item["reply_content"] == "JSON回复已更新"

    r_prev = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "group_allocations": [{"group_id": grp_crude.id, "count": 1}],
        },
    )
    assert r_prev.status_code == 200
    prev_item = r_prev.json()["items"][0]
    assert prev_item["group_name"] == "原始文评组"
    assert prev_item["reply_content"] == "JSON回复已更新"

    # 5. Create order -> snapshot captures group_name + reply_content; subsequent mutations do NOT alter snapshot
    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        lambda *a, **kw: ({"yunyeka_order_id": "Y_SNAP_01"}, None),
    )
    r_ord = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "modes": [
                {
                    "yunyeka_goods_id": 6001,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp_crude.id, "count": 1}],
                    "selected_comment_ids": [c_json["id"]],
                }
            ],
        },
    )
    assert r_ord.status_code == 200
    ord_id = r_ord.json()["created"][0]["id"]

    # Mutate group name, comment content, and clear reply_content
    assert (
        client.patch(
            f"/api/v1/comments/groups/{grp_crude.id}",
            headers=operator_headers,
            json={"name": "改名后文评组"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/comments/items/{c_json['id']}",
            headers=operator_headers,
            json={"content": "修改后正文", "reply_content": ""},
        ).status_code
        == 200
    )

    r_ord_list = client.get(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        params={"material_id": mat.id},
    )
    assert r_ord_list.status_code == 200
    saved_ord = [o for o in r_ord_list.json()["items"] if o["id"] == ord_id][0]
    assert saved_ord["comments_snapshot"] == [
        {
            "id": c_json["id"],
            "group_id": grp_crude.id,
            "group_name": "原始文评组",
            "content": "JSON评论正文",
            "reply_content": "JSON回复已更新",
            "image_path": None,
        }
    ]
    assert saved_ord["group_allocations"] == [
        {"group_id": grp_crude.id, "group_name": "原始文评组", "count": 1}
    ]


def test_v2_audit_labels_and_business_exec_filter(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import YunyekaGoodsMapping

    assert (
        resolve_audit_action_label(
            "PUT",
            "/api/v1/packaging/yunyeka/mappings",
            "put:packaging/yunyeka/mappings",
            None,
        )
        == "配置嗨创文评商品"
    )
    assert (
        resolve_audit_action_label(
            "PUT",
            "/api/v1/packaging/yunyeka/mappings",
            "put:packaging/yunyeka/mappings",
            {"body": {"packaging_kind": "text_comment"}},
        )
        == "配置嗨创文评商品"
    )
    assert (
        resolve_audit_action_label(
            "PUT",
            "/api/v1/packaging/yunyeka/mappings",
            "put:packaging/yunyeka/mappings",
            {"body": {"packaging_kind": "like"}},
        )
        == "配置嗨创商品"
    )
    assert (
        resolve_audit_action_label(
            "DELETE",
            "/api/v1/packaging/yunyeka/mappings/123",
            "delete:packaging/yunyeka/mappings/123",
        )
        == "删除嗨创商品配置"
    )
    assert (
        resolve_audit_action_label(
            "POST",
            "/api/v1/packaging/orders/combo",
            "post:packaging/orders/combo",
        )
        == "组合发起包装下单"
    )

    # End-to-end AuditMiddleware + audit logs API check for combo, PUT, DELETE
    mat = Material(
        photo_id="p_audit_v2",
        photo_name="审计测试素材",
        short_url="https://v.kuaishou.com/auditv2",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_like = YunyekaGoodsMapping(
        goods_id=7001,
        goods_name="审计点赞",
        display_name="审计点赞昵称",
        packaging_kind="like",
        requires_comments=False,
        goods_price="0.05",
        goods_min_num=10,
        goods_max_num=100,
        goods_beishu=10,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    db_session.add_all([mat, m_like])
    db_session.commit()

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        lambda *a, **kw: ({"yunyeka_order_id": "Y_AUD_1"}, None),
    )

    assert (
        client.post(
            "/api/v1/packaging/orders/combo",
            headers=super_admin_headers,
            json={
                "material_id": mat.id,
                "modes": [{"yunyeka_goods_id": 7001, "packaging_kind": "like", "order_num": 10}],
            },
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/v1/packaging/yunyeka/mappings",
            headers=super_admin_headers,
            json={
                "goods_id": 7001,
                "goods_name": "审计点赞",
                "display_name": "审计点赞改名",
                "packaging_kind": "like",
                "goods_min_num": 10,
                "goods_max_num": 100,
            },
        ).status_code
        == 200
    )
    assert (
        client.delete(
            "/api/v1/packaging/yunyeka/mappings/7001",
            headers=super_admin_headers,
        ).status_code
        == 200
    )

    r_exec = client.get(
        "/api/v1/audit/logs",
        headers=super_admin_headers,
        params={"action": "business_exec"},
    )
    assert r_exec.status_code == 200
    exec_labels = {it["action_label"] for it in r_exec.json()["items"]}
    assert "组合发起包装下单" in exec_labels

    r_all = client.get(
        "/api/v1/audit/logs",
        headers=super_admin_headers,
        params={"resource_type": "packaging"},
    )
    assert r_all.status_code == 200
    all_labels = {it["action_label"] for it in r_all.json()["items"]}
    assert "配置嗨创商品" in all_labels
    assert "删除嗨创商品配置" in all_labels


def test_nine_refinements_auth_error_stats_grouped_and_single_tagging(
    client, db_session, operator_headers, default_brand_id, monkeypatch
):
    from datetime import datetime, timedelta
    from decimal import Decimal
    from app.core.crypto import encrypt_str
    from app.models.packaging import Material, PackagingOrder, YunyekaGoodsMapping
    from app.models.system import KuaishouOAuthAccount
    from app.services import packaging as pkg_svc

    # 1. Expired OAuth account -> preview-lookup returns clear 400 error
    exp_acc = KuaishouOAuthAccount(
        account_name="已过期测试账户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("exp_tok"),
        encrypted_refresh_token=encrypt_str("exp_ref"),
        access_token_expires_at=datetime.utcnow() - timedelta(days=1),
        refresh_token_expires_at=datetime.utcnow() - timedelta(days=1),
        advertiser_ids=["123456"],
        primary_advertiser_id="123456",
        status="expired",
    )
    db_session.add(exp_acc)
    db_session.commit()
    db_session.refresh(exp_acc)

    r_exp = client.post(
        "/api/v1/materials/preview-lookup",
        headers=operator_headers,
        json={
            "photo_ids": ["999000111"],
            "brand_id": default_brand_id,
            "oauth_account_id": exp_acc.id,
        },
    )
    assert r_exp.status_code == 400
    assert "已过期" in r_exp.json()["detail"]

    # 2. Immediate single-tagging dedup on combo/order + sync
    tag_calls: list[str] = []

    def fake_tag(db, material, *, http_client=None):
        tag_calls.append(material.photo_id)
        material.rename_status = "success"
        material.rename_tier_used = "esp_web_add_tag"
        db.commit()
        return {"success": True}

    monkeypatch.setattr(pkg_svc, "tag_material_with_fallback", fake_tag)
    monkeypatch.setattr(
        pkg_svc.yunyeka_svc,
        "create_order_with_failover",
        lambda *a, **kw: ({"yunyeka_order_id": f"yk_{len(tag_calls)}_{kw.get('customer_sn')}"}, None),
    )

    mat = Material(
        photo_id="p_ref9_001",
        photo_name="视频九项测试素材名称非常长用于测试截取悬停",
        short_url="https://v.kuaishou.com/ref9",
        cover_url="https://cdn.example.com/c1.jpg",
        video_url="https://cdn.example.com/v1.mp4",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    gm_like = YunyekaGoodsMapping(
        goods_id=8801,
        goods_name="快手点赞",
        display_name="快手点赞-测试",
        packaging_kind="like",
        requires_comments=False,
        goods_type=1,
        goods_price=Decimal("0.01"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=1,
        goods_refund=1,
        goods_cfxd=1,
        raw_params=[],
        field_mapping={},
    )
    gm_share = YunyekaGoodsMapping(
        goods_id=8802,
        goods_name="快手分享",
        display_name="快手分享-测试",
        packaging_kind="share",
        requires_comments=False,
        goods_type=1,
        goods_price=Decimal("0.01"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=1,
        goods_refund=1,
        goods_cfxd=1,
        raw_params=[],
        field_mapping={},
    )
    db_session.add_all([mat, gm_like, gm_share])
    db_session.commit()
    db_session.refresh(mat)

    r_combo = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "modes": [
                {"yunyeka_goods_id": 8801, "packaging_kind": "like", "order_num": 20},
                {"yunyeka_goods_id": 8802, "packaging_kind": "share", "order_num": 15},
            ],
        },
    )
    assert r_combo.status_code == 200
    assert r_combo.json()["created_count"] == 2
    assert len(tag_calls) == 1  # Tagged ONLY ONCE across 2 combo orders

    # Subsequent order for same material must NOT re-tag
    r_single = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "packaging_kind": "like",
            "yunyeka_goods_id": 8801,
            "order_num": 30,
        },
    )
    assert r_single.status_code == 201
    assert len(tag_calls) == 1

    # 3. GET /materials real-time order stats + media urls
    r_mats = client.get(
        "/api/v1/materials",
        headers=operator_headers,
        params={"photo_id": "p_ref9_001"},
    )
    assert r_mats.status_code == 200
    m_row = r_mats.json()["items"][0]
    assert m_row["cover_url"] == "https://cdn.example.com/c1.jpg"
    assert m_row["video_url"] == "https://cdn.example.com/v1.mp4"
    assert m_row["order_total_count"] == 3
    assert m_row["order_processing_count"] == 2
    assert m_row["order_success_count"] == 1
    assert m_row["packaging_kind_totals"] == {"like": 50, "share": 15}

    # 4. GET /packaging/orders/grouped + search_field
    r_grp = client.get(
        "/api/v1/packaging/orders/grouped",
        headers=operator_headers,
        params={"search": "p_ref9", "search_field": "photo_id"},
    )
    assert r_grp.status_code == 200
    grp_data = r_grp.json()
    assert grp_data["total"] == 1
    assert grp_data["items"][0]["total_orders"] == 3
    assert grp_data["items"][0]["packaging_kind_totals"] == {"like": 50, "share": 15}
    assert len(grp_data["items"][0]["orders"]) == 3


def test_esp_add_tag_209_account_id_retry(
    db_session: Session,
    default_brand_id: int,
) -> None:
    from app.services.kuaishou_rename import tag_material_with_fallback

    create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="多户金牛Cookie",
        payload={
            "cookies": [
                {"name": "kuaishou.ad.esp_st", "value": "st_209"},
                {"name": "kuaishou.ad.esp_ph", "value": "ph_209"},
            ]
        },
    )
    mat = Material(
        photo_id="p_esp_209",
        photo_name="多户打标测试素材",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(mat)
    db_session.commit()
    db_session.refresh(mat)

    seen_account_ids: list[str | None] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if ESP_WEB_ADD_TAG_URL in str(req.url):
            aid = req.headers.get("account-id")
            seen_account_ids.append(aid)
            if not aid:
                return httpx.Response(
                    200,
                    json={
                        "result": 209,
                        "accountId": 0,
                        "accountInfos": [
                            {"userId": 4165694045, "accountId": 90973547, "accountName": "测试户"}
                        ],
                    },
                )
            if aid == "90973547":
                return httpx.Response(200, json={"result": 1, "data": {"successCount": 1}})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        ok, updated = tag_material_with_fallback(db_session, mat, http_client=hc)

    assert ok is True
    assert seen_account_ids == [None, "90973547"]
    assert updated.rename_status == "success"
    assert updated.rename_tier_used == "esp_web_add_tag"
    assert PACKAGED_TAG in (updated.photo_tag or [])


def test_batch_pick_preview_and_per_material_selected_order_submit(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import YunyekaGoodsMapping

    grp1 = CommentGroup(name="批量抽评组A", package_type="crude", brand_id=default_brand_id)
    grp2 = CommentGroup(name="批量抽评组B", package_type="crude", brand_id=default_brand_id)
    mat1 = Material(
        photo_id="p_batch_prev_1",
        photo_name="批量抽评素材1",
        short_url="https://v.kuaishou.com/bp1",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat2 = Material(
        photo_id="p_batch_prev_2",
        photo_name="批量抽评素材2",
        short_url="https://v.kuaishou.com/bp2",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    goods = YunyekaGoodsMapping(
        goods_id=8901,
        goods_name="批量抽评文评",
        display_name="批量抽评文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=0,
        goods_price="0.20",
        goods_min_num=2,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={
            "url": {"source": "short_url"},
            "txt": {"source": "comments", "separator": "\n"},
        },
    )
    db_session.add_all([grp1, grp2, mat1, mat2, goods])
    db_session.flush()

    items_a = [
        CommentItem(group_id=grp1.id, package_type="crude", content=f"A评论{i}")
        for i in range(1, 5)
    ]
    items_b = [
        CommentItem(group_id=grp2.id, package_type="crude", content=f"B评论{i}")
        for i in range(1, 5)
    ]
    db_session.add_all(items_a + items_b)
    db_session.commit()

    # 1. Batch pick preview returns per-material picks matching allocations & exclude_ids_by_photo
    excl_id = items_a[0].id
    r_prev = client.post(
        "/api/v1/comments/batch-pick-preview",
        headers=operator_headers,
        json={
            "photo_ids": ["p_batch_prev_1", "p_batch_prev_2"],
            "group_allocations": [
                {"group_id": grp1.id, "count": 2},
                {"group_id": grp2.id, "count": 1},
            ],
            "exclude_ids_by_photo": {"p_batch_prev_1": [excl_id]},
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    results = r_prev.json()["results"]
    assert set(results.keys()) == {"p_batch_prev_1", "p_batch_prev_2"}
    ids_m1 = [it["id"] for it in results["p_batch_prev_1"]["items"]]
    ids_m2 = [it["id"] for it in results["p_batch_prev_2"]["items"]]
    assert len(ids_m1) == 3
    assert len(ids_m2) == 3
    assert excl_id not in ids_m1

    # 2. Batch order submission honors per_material_selected_comment_ids
    counter = {"n": 0}

    def fake_create_order(db, **kwargs):
        counter["n"] += 1
        return ({"yunyeka_order_id": f"Y_BP_{counter['n']}"}, None)

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        fake_create_order,
    )
    monkeypatch.setattr(
        "app.api.v1.packaging.run_async_tag_material_by_id",
        lambda mid: None,
    )

    r_batch = client.post(
        "/api/v1/packaging/orders/batch",
        headers=operator_headers,
        json={
            "photo_ids": ["p_batch_prev_1", "p_batch_prev_2"],
            "modes": [
                {
                    "yunyeka_goods_id": 8901,
                    "packaging_kind": "text_comment",
                    "group_allocations": [
                        {"group_id": grp1.id, "count": 2},
                        {"group_id": grp2.id, "count": 1},
                    ],
                    "per_material_selected_comment_ids": {
                        "p_batch_prev_1": ids_m1,
                        "p_batch_prev_2": ids_m2,
                    },
                }
            ],
        },
    )
    assert r_batch.status_code == 200, r_batch.text
    bdata = r_batch.json()
    assert bdata["created_count"] == 2
    assert bdata["failed_count"] == 0
    by_pid = {ord_row["photo_id"]: ord_row for ord_row in bdata["created"]}
    assert by_pid["p_batch_prev_1"]["selected_comment_ids"] == ids_m1
    assert by_pid["p_batch_prev_2"]["selected_comment_ids"] == ids_m2
    assert len(by_pid["p_batch_prev_1"]["comments_snapshot"]) == 3
    assert len(by_pid["p_batch_prev_2"]["comments_snapshot"]) == 3




