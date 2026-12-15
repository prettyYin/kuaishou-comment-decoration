from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models.auth import Brand, Role, User
from app.models.packaging import (
    CommentGroup,
    CommentItem,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)


def _setup_two_brands(db: Session, login_user) -> tuple[Brand, Brand, str]:
    b1 = db.scalar(select(Brand).order_by(Brand.id.asc()))
    assert b1 is not None
    b2 = Brand(
        code="BRAND_CHAL_TWO",
        name="挑战二号品牌",
        logo_text="二",
        accent_color="#10b981",
        sort_order=99,
    )
    db.add(b2)
    db.flush()

    op_role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
    assert op_role is not None
    u_b1 = User(
        username="op_b1_chal_v2",
        display_name="品牌1专员",
        password_hash=hash_password("Pass@123456"),
        is_active=True,
    )
    u_b1.roles = [op_role]
    u_b1.brands = [b1]
    db.add(u_b1)
    db.commit()
    token = login_user("op_b1_chal_v2", "Pass@123456")
    return b1, b2, token


def test_alembic_mysql8_offline_sql_manual_packaging_v2() -> None:
    """f2a3b4c5d6e7 must emit valid MySQL 8.0 offline SQL with backfills and no inspector crashes."""
    backend_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["DATABASE_URL"] = "mysql+pymysql://user:pass@localhost:3306/db"
    proc = subprocess.run(
        ["uv", "run", "--python", "3.12", "alembic", "upgrade", "e1f2a3b4c5d6:f2a3b4c5d6e7", "--sql"],
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Offline SQL failed:\n{proc.stdout}\n{proc.stderr}"
    sql_out = proc.stdout
    assert "ALTER TABLE yunyeka_goods_mappings ADD COLUMN display_name" in sql_out
    assert "UPDATE yunyeka_goods_mappings SET display_name = goods_name" in sql_out
    assert "ALTER TABLE packaging_orders ADD COLUMN packaging_kind" in sql_out
    assert "UPDATE packaging_orders SET packaging_kind = 'image_comment' WHERE package_type = 'refined'" in sql_out
    assert "ALTER TABLE comment_items ADD COLUMN reply_content" in sql_out


def test_shortage_combo_and_batch_validated_before_yunyeka(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grp = CommentGroup(name="不足校验组", package_type="crude", brand_id=default_brand_id)
    mat = Material(
        photo_id="p_short_chal",
        photo_name="不足校验素材",
        short_url="https://v.kuaishou.com/shortchal",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_beishu2 = YunyekaGoodsMapping(
        goods_id=9101,
        goods_name="倍数2文评",
        display_name="倍数2文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_price="0.1",
        goods_min_num=2,
        goods_max_num=100,
        goods_beishu=2,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments"}},
    )
    db_session.add_all([grp, mat, m_beishu2])
    db_session.flush()
    db_session.add_all(
        [
            CommentItem(group_id=grp.id, package_type="crude", content="可用1"),
            CommentItem(group_id=grp.id, package_type="crude", content="可用2"),
            CommentItem(group_id=grp.id, package_type="crude", content="停用3", is_active=False),
        ]
    )
    db_session.commit()

    called = 0

    def fake_create(*args, **kwargs):
        nonlocal called
        called += 1
        return ({"yunyeka_order_id": f"Y_SH_{called}"}, None)

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover", fake_create
    )

    # Requested=5 > available=2, available=2 satisfies min_num=2 & beishu=2 -> succeeds with 2
    r_ok = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "modes": [
                {
                    "yunyeka_goods_id": 9101,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 5}],
                }
            ],
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["created"][0]["order_num"] == 2
    assert called == 1

    # Add 1 active item -> available=3 (fails beishu=2)
    db_session.add(CommentItem(group_id=grp.id, package_type="crude", content="可用3"))
    db_session.commit()

    # Both combo & batch must reject 400 BEFORE calling Yunyeka
    r_fail_combo = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "modes": [
                {
                    "yunyeka_goods_id": 9101,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 4}],
                }
            ],
        },
    )
    assert r_fail_combo.status_code == 400
    assert called == 1

    r_fail_batch = client.post(
        "/api/v1/packaging/orders/batch",
        headers=operator_headers,
        json={
            "photo_ids": ["p_short_chal"],
            "modes": [
                {
                    "yunyeka_goods_id": 9101,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 4}],
                }
            ],
        },
    )
    assert r_fail_batch.status_code == 400
    assert called == 1


def test_combo_partial_yunyeka_failure_preserves_db_integrity(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grp = CommentGroup(name="部分失败组", package_type="crude", brand_id=default_brand_id)
    mat = Material(
        photo_id="p_part_fail_chal",
        photo_name="部分失败素材",
        short_url="https://v.kuaishou.com/partchal",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_txt = YunyekaGoodsMapping(
        goods_id=9201,
        goods_name="模式1文评",
        display_name="模式1文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_price="0.1",
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments"}},
    )
    m_like = YunyekaGoodsMapping(
        goods_id=9202,
        goods_name="模式2点赞",
        display_name="模式2点赞",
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
    c1 = CommentItem(group_id=grp.id, package_type="crude", content="评论A")
    db_session.add(c1)
    db_session.commit()
    db_session.refresh(c1)

    def fake_failover(db, *, goods_id: int, **kwargs):
        if goods_id == 9201:
            return ({"yunyeka_order_id": "Y_PARTIAL_OK"}, None)
        raise RuntimeError("嗨创余额不足")

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover", fake_failover
    )

    resp = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "modes": [
                {
                    "yunyeka_goods_id": 9201,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 1}],
                },
                {
                    "yunyeka_goods_id": 9202,
                    "packaging_kind": "like",
                    "order_num": 10,
                },
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["total_requested"] == 2
    assert data["created_count"] == 1
    assert data["failed_count"] == 1
    assert data["created"][0]["yunyeka_goods_id"] == 9201
    assert data["failed"][0]["yunyeka_goods_id"] == 9202
    assert "余额不足" in data["failed"][0]["error"]

    db_session.expire_all()
    orders = db_session.scalars(
        select(PackagingOrder)
        .where(PackagingOrder.material_id == mat.id)
        .order_by(PackagingOrder.id.asc())
    ).all()
    assert len(orders) == 2
    assert orders[0].status == "processing"
    assert orders[1].status == "failed"
    assert "余额不足" in (orders[1].error_message or "")
    refreshed_c1 = db_session.get(CommentItem, c1.id)
    assert refreshed_c1 is not None and refreshed_c1.use_count == 1


def test_selected_comment_ids_rejects_duplicates_inactive_and_cross_group_or_brand(
    client: TestClient,
    db_session: Session,
    login_user,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b1, b2, b1_token = _setup_two_brands(db_session, login_user)
    b1_headers = {"Authorization": f"Bearer {b1_token}"}
    b1_uid = client.get("/api/v1/auth/me", headers=b1_headers).json()["id"]

    grp_b1_a = CommentGroup(name="B1组A", package_type="crude", brand_id=b1.id)
    grp_b1_b = CommentGroup(name="B1组B", package_type="crude", brand_id=b1.id)
    grp_b2 = CommentGroup(name="B2组", package_type="crude", brand_id=b2.id)
    mat_b1 = Material(
        photo_id="p_sel_ids_chal",
        photo_name="ID校验素材",
        short_url="https://v.kuaishou.com/selids",
        brand_id=b1.id,
        created_by=b1_uid,
    )
    m_min2 = YunyekaGoodsMapping(
        goods_id=9301,
        goods_name="最低2条文评",
        display_name="最低2条文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_price="0.1",
        goods_min_num=2,
        goods_max_num=100,
        goods_beishu=2,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments"}},
    )
    db_session.add_all([grp_b1_a, grp_b1_b, grp_b2, mat_b1, m_min2])
    db_session.flush()
    c_a1 = CommentItem(group_id=grp_b1_a.id, package_type="crude", content="A1")
    c_a_inactive = CommentItem(
        group_id=grp_b1_a.id, package_type="crude", content="A停用", is_active=False
    )
    c_b1 = CommentItem(group_id=grp_b1_b.id, package_type="crude", content="B1")
    c_b2 = CommentItem(group_id=grp_b2.id, package_type="crude", content="Brand2")
    db_session.add_all([c_a1, c_a_inactive, c_b1, c_b2])
    db_session.commit()

    called = 0

    def fake_create(*args, **kwargs):
        nonlocal called
        called += 1
        return ({"yunyeka_order_id": "Y_DUP"}, None)

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover", fake_create
    )

    # Inactive / outside group_allocations / cross-brand IDs -> 400
    for bad_ids in (
        [c_a1.id, c_a_inactive.id],
        [c_a1.id, c_b1.id],
        [c_a1.id, c_b2.id],
    ):
        resp = client.post(
            "/api/v1/packaging/orders/combo",
            headers=b1_headers,
            json={
                "material_id": mat_b1.id,
                "modes": [
                    {
                        "yunyeka_goods_id": 9301,
                        "group_allocations": [{"group_id": grp_b1_a.id, "count": 2}],
                        "selected_comment_ids": bad_ids,
                    }
                ],
            },
        )
        assert resp.status_code == 400

    # Regression: duplicate selected_comment_ids must NOT bypass min_num/beishu or double-use comments
    r_dup_combo = client.post(
        "/api/v1/packaging/orders/combo",
        headers=b1_headers,
        json={
            "material_id": mat_b1.id,
            "modes": [
                {
                    "yunyeka_goods_id": 9301,
                    "group_allocations": [{"group_id": grp_b1_a.id, "count": 2}],
                    "selected_comment_ids": [c_a1.id, c_a1.id],
                }
            ],
        },
    )
    assert r_dup_combo.status_code == 400, f"Duplicate IDs accepted in combo: {r_dup_combo.text}"

    r_dup_single = client.post(
        "/api/v1/packaging/orders",
        headers=b1_headers,
        json={
            "material_id": mat_b1.id,
            "yunyeka_goods_id": 9301,
            "group_allocations": [{"group_id": grp_b1_a.id, "count": 2}],
            "selected_comment_ids": [c_a1.id, c_a1.id],
        },
    )
    assert r_dup_single.status_code == 400, f"Duplicate IDs accepted in single order: {r_dup_single.text}"

    r_dup_batch = client.post(
        "/api/v1/packaging/orders/batch",
        headers=b1_headers,
        json={
            "photo_ids": ["p_sel_ids_chal"],
            "modes": [
                {
                    "yunyeka_goods_id": 9301,
                    "group_allocations": [{"group_id": grp_b1_a.id, "count": 2}],
                    "selected_comment_ids": [c_a1.id, c_a1.id],
                }
            ],
        },
    )
    assert r_dup_batch.status_code == 400, f"Duplicate IDs accepted in batch: {r_dup_batch.text}"

    # Empty selected_comment_ids=[] -> 400 across combo & batch
    assert (
        client.post(
            "/api/v1/packaging/orders/combo",
            headers=b1_headers,
            json={
                "material_id": mat_b1.id,
                "modes": [
                    {
                        "yunyeka_goods_id": 9301,
                        "group_allocations": [{"group_id": grp_b1_a.id, "count": 2}],
                        "selected_comment_ids": [],
                    }
                ],
            },
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/packaging/orders/batch",
            headers=b1_headers,
            json={
                "photo_ids": ["p_sel_ids_chal"],
                "modes": [
                    {
                        "yunyeka_goods_id": 9301,
                        "group_allocations": [{"group_id": grp_b1_a.id, "count": 2}],
                        "selected_comment_ids": [],
                    }
                ],
            },
        ).status_code
        == 400
    )

    # Legacy refined flow with duplicate selected_comment_ids -> 400
    grp_ref = CommentGroup(name="B1精包组", package_type="refined", brand_id=b1.id)
    db_session.add(grp_ref)
    db_session.flush()
    c_ref = CommentItem(group_id=grp_ref.id, package_type="refined", content="图评1")
    db_session.add(c_ref)
    db_session.commit()
    assert (
        client.post(
            "/api/v1/packaging/orders",
            headers=b1_headers,
            json={
                "material_id": mat_b1.id,
                "package_type": "refined",
                "group_id": grp_ref.id,
                "selected_comment_ids": [c_ref.id, c_ref.id],
            },
        ).status_code
        == 400
    )
    assert called == 0


def test_pick_preview_and_mappings_boundary_cases(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    login_user,
) -> None:
    b1, b2, b1_token = _setup_two_brands(db_session, login_user)
    b1_headers = {"Authorization": f"Bearer {b1_token}"}

    grp_zero = CommentGroup(name="零可用组", package_type="crude", brand_id=b1.id)
    grp_two = CommentGroup(name="两条组", package_type="crude", brand_id=b1.id)
    grp_other = CommentGroup(name="跨品牌组", package_type="crude", brand_id=b2.id)
    db_session.add_all([grp_zero, grp_two, grp_other])
    db_session.flush()
    db_session.add(
        CommentItem(group_id=grp_zero.id, package_type="crude", content="停用", is_active=False)
    )
    c1 = CommentItem(group_id=grp_two.id, package_type="crude", content="活1")
    c2 = CommentItem(group_id=grp_two.id, package_type="crude", content="活2")
    db_session.add_all([c1, c2])
    db_session.commit()

    # 0 active items -> 200 with empty items + shortage report
    r_zero = client.post(
        "/api/v1/comments/pick-preview",
        headers=b1_headers,
        json={"group_allocations": [{"group_id": grp_zero.id, "count": 3}]},
    )
    assert r_zero.status_code == 200
    assert r_zero.json()["items"] == []
    assert r_zero.json()["group_shortages"][0]["available"] == 0

    # exclude_ids exhausting active pool falls back
    r_ex = client.post(
        "/api/v1/comments/pick-preview",
        headers=b1_headers,
        json={
            "group_allocations": [{"group_id": grp_two.id, "count": 2}],
            "exclude_ids": [c1.id, c2.id],
        },
    )
    assert r_ex.status_code == 200
    assert len(r_ex.json()["items"]) == 2

    # Cross-brand group access -> 403
    r_403 = client.post(
        "/api/v1/comments/pick-preview",
        headers=b1_headers,
        json={"group_allocations": [{"group_id": grp_other.id, "count": 1}]},
    )
    assert r_403.status_code == 403

    # PUT /mappings edge cases
    assert (
        client.put(
            "/api/v1/packaging/yunyeka/mappings",
            headers=super_admin_headers,
            json={"goods_id": 9401, "goods_name": "原名", "display_name": "   "},
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/api/v1/packaging/yunyeka/mappings",
            headers=super_admin_headers,
            json={"goods_id": 9401, "goods_name": "原名", "display_name": "a" * 201},
        ).status_code
        == 422
    )
    r_custom = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 9402,
            "goods_name": "自定义商品",
            "display_name": "自定义昵称",
            "packaging_kind": "  置顶 好评  ",
            "field_mapping": {
                "url": {"source": "short_url"},
                "txt": {"source": "comments"},
            },
        },
    )
    assert r_custom.status_code == 200
    assert r_custom.json()["packaging_kind"] == "置顶 好评"
    assert r_custom.json()["requires_comments"] is True

    # Update field_mapping from comment-based to quantity-only with requires_comments=None
    r_auto_qty = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 9402,
            "goods_name": "自定义商品",
            "display_name": "自定义昵称",
            "packaging_kind": "置顶 好评",
            "requires_comments": None,
            "field_mapping": {"url": {"source": "short_url"}},
        },
    )
    assert r_auto_qty.status_code == 200
    assert r_auto_qty.json()["requires_comments"] is False
