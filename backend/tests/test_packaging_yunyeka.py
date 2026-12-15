from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.auth import User
from app.models.packaging import CommentGroup, CommentItem, Material, PackagingOrder, YunyekaGoodsMapping
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.packaging import select_comments, sync_yunyeka_orders


def _seed_external_creds(db: Session) -> None:
    save_encrypted_credential(
        db,
        provider="sandbase",
        payload={"api_key": "sk-test-sandbase"},
    )
    save_encrypted_credential(
        db,
        provider="kuaishou_open",
        payload={
            "app_id": 123456,
            "secret": "sec",
            "access_token": "tok_open_123",
            "advertiser_id": "88001",
        },
        meta={"advertiser_id": "88001"},
    )
    save_encrypted_credential(
        db,
        provider="yunyeka",
        payload={"tokenId": "28999", "tokenKey": "yk-secret-key"},
    )


def test_batch_lookup_cache_and_refresh_short_url(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_external_creds(db_session)

    sandbase_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "photo/v2/list" in url:
            body = json.loads(request.content.decode("utf-8"))
            pids = (
                body.get("photo_id_list")
                or body.get("photo_ids")
                or ([body["photo_id"]] if body.get("photo_id") else [])
            )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "photo_list": [
                            {
                                "photo_id": pid,
                                "photo_name": f"测试素材_{pid}",
                                "photo_tag": ["美妆"],
                            }
                            for pid in pids
                        ]
                    },
                },
            )
        if "generate-share-short-url" in url:
            body = json.loads(request.content.decode("utf-8"))
            pid = body["photo_id"]
            sandbase_calls.append(pid)
            seq = len(sandbase_calls)
            return httpx.Response(
                200,
                json={
                    "outputs": [
                        {
                            "data": {
                                "shareUrl": f"https://v.kuaishou.com/short_{pid}_{seq}",
                                "shareText": f"快手分享 https://v.kuaishou.com/short_{pid}_{seq}",
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.sandbase.httpx.Client", mocked_client)
    monkeypatch.setattr("app.services.kuaishou_rename.httpx.Client", mocked_client)

    # First lookup -> fetches SandBase
    r1 = client.post(
        "/api/v1/materials/batch-lookup",
        headers=operator_headers,
        json={"photo_ids": ["p_101", "p_102"]},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["fetched_count"] == 2
    assert d1["cached_count"] == 0
    assert len(sandbase_calls) == 2
    assert d1["items"][0]["photo_name"] in ("测试素材_p_101", "测试素材_p_102")

    # Second lookup -> uses local DB cache (zero new SandBase calls!)
    r2 = client.post(
        "/api/v1/materials/batch-lookup",
        headers=operator_headers,
        json={"photo_ids": ["p_101", "p_102"]},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["cached_count"] == 2
    assert d2["fetched_count"] == 0
    assert len(sandbase_calls) == 2

    # Manual refresh short URL
    ref_resp = client.post(
        "/api/v1/materials/p_101/refresh-short-url",
        headers=operator_headers,
    )
    assert ref_resp.status_code == 200
    assert len(sandbase_calls) == 3
    assert "short_p_101_3" in ref_resp.json()["short_url"]


def test_comment_library_crude_import_and_refined_image_upload(
    client: TestClient,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
) -> None:
    # Create crude group & batch multiline import
    cg_crude = client.post(
        "/api/v1/comments/groups",
        headers=operator_headers,
        json={"name": "粗包默认组", "package_type": "crude"},
    )
    assert cg_crude.status_code == 201
    crude_gid = cg_crude.json()["id"]

    batch_resp = client.post(
        "/api/v1/comments/items",
        headers=operator_headers,
        json={
            "group_id": crude_gid,
            "package_type": "crude",
            "content": "评论一：太好用了\n\n评论二：已下单\n评论三：性价比高",
        },
    )
    assert batch_resp.status_code == 201
    assert len(batch_resp.json()) == 3

    # Create refined group & test multipart image upload
    cg_ref = client.post(
        "/api/v1/comments/groups",
        headers=operator_headers,
        json={"name": "精包图评组", "package_type": "refined"},
    )
    assert cg_ref.status_code == 201
    ref_gid = cg_ref.json()["id"]

    # Reject .exe
    bad_ext = client.post(
        "/api/v1/comments/items",
        headers=operator_headers,
        data={"group_id": str(ref_gid), "package_type": "refined", "content": "bad"},
        files={"image": ("evil.exe", b"MZ-binary", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # Reject oversize > 5MB
    oversize = client.post(
        "/api/v1/comments/items",
        headers=operator_headers,
        data={"group_id": str(ref_gid), "package_type": "refined", "content": "big"},
        files={"image": ("big.png", b"x" * (5 * 1024 * 1024 + 10), "image/png")},
    )
    assert oversize.status_code == 400

    # Accept valid .png
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png-content"
    ok_upload = client.post(
        "/api/v1/comments/items",
        headers=operator_headers,
        data={"group_id": str(ref_gid), "package_type": "refined", "content": "晒单好评"},
        files={"image": ("review.png", png_bytes, "image/png")},
    )
    assert ok_upload.status_code == 201
    filename = ok_upload.json()[0]["image_path"]
    assert filename and filename.endswith(".png")

    # Serve uploaded image safely
    img_resp = client.get(f"/api/v1/comments/images/{filename}", headers=viewer_headers)
    assert img_resp.status_code == 200
    assert img_resp.content == png_bytes

    # Path traversal rejected
    trav1 = client.get("/api/v1/comments/images/..%5Cpyproject.toml", headers=viewer_headers)
    assert trav1.status_code in (400, 404)
    trav2 = client.get("/api/v1/comments/images/..%2F..%2Fpyproject.toml", headers=viewer_headers)
    assert trav2.status_code in (400, 404)


def test_select_comments_history_avoidance_backfill_and_reshuffle(
    db_session: Session,
) -> None:
    mat = Material(photo_id="mat_pick_1", short_url="https://v.kuaishou.com/pick1", created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")))
    grp = CommentGroup(name="抽评测试组", package_type="crude")
    db_session.add_all([mat, grp])
    db_session.flush()

    items = [
        CommentItem(group_id=grp.id, package_type="crude", content=f"话术_{i}")
        for i in range(1, 13)  # 12 items total
    ]
    db_session.add_all(items)
    db_session.flush()

    # Prior completed order used first 8 comments; failed order used item[8], refunded used item[9]
    ord_ok = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        comment_count=8,
        selected_comment_ids=[c.id for c in items[:8]],
        comments_snapshot=[],
        customer_sn="sn_ok",
        order_num=8,
        status="completed",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    ord_failed = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        comment_count=1,
        selected_comment_ids=[items[8].id],
        comments_snapshot=[],
        customer_sn="sn_failed",
        order_num=1,
        status="failed",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    ord_refunded = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        comment_count=1,
        selected_comment_ids=[items[9].id],
        comments_snapshot=[],
        customer_sn="sn_refunded",
        order_num=1,
        status="refunded",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([ord_ok, ord_failed, ord_refunded])
    db_session.commit()

    # Fresh pool = items[8..11] (4 items, since failed/refunded do NOT burn comments)
    res = select_comments(db_session, group_id=grp.id, material_id=mat.id, count=10)
    assert len(res["items"]) == 10
    assert res["fresh_count"] == 4
    assert res["reused_count"] == 6
    assert res["exhausted_fresh"] is True
    picked_ids = {c.id for c in res["items"]}
    # All 4 fresh items MUST be prioritized
    assert {c.id for c in items[8:12]}.issubset(picked_ids)

    # Request count larger than total pool (20 > 12) -> safe min(20, 12) == 12
    res_all = select_comments(db_session, group_id=grp.id, material_id=mat.id, count=20)
    assert len(res_all["items"]) == 12

    # exclude_ids reshuffle prefers non-excluded items
    reshuffle = select_comments(
        db_session,
        group_id=grp.id,
        material_id=mat.id,
        count=4,
        exclude_ids=[items[8].id, items[9].id],
    )
    assert len(reshuffle["items"]) == 4
    assert {c.id for c in reshuffle["items"]}  # non-empty


def test_yunyeka_crude_order_repeat_snapshot_polling_refund_and_rename(
    client: TestClient,
    operator_headers: dict[str, str],
    super_admin_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_external_creds(db_session)

    mat = Material(
        photo_id="photo_yk_01",
        advertiser_id="88001",
        photo_name="原始素材名称",
        short_url="https://v.kuaishou.com/yk01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    grp = CommentGroup(name="云夜卡测试组", package_type="crude", brand_id=default_brand_id)
    db_session.add_all([mat, grp])
    db_session.flush()

    comments = [
        CommentItem(group_id=grp.id, package_type="crude", content=f"{i}. 真实评论_{i}")
        for i in range(1, 11)
    ]
    db_session.add_all(comments)
    db_session.commit()

    # Save dynamic goodsModel mapping via API (as super_admin)
    map_resp = client.put(
        "/api/v1/packaging/yunyeka/mappings",
        headers=super_admin_headers,
        json={
            "goods_id": 77,
            "goods_name": "磁力-KS专用",
            "goods_type": 0,
            "goods_price": "0.600000",
            "goods_min_num": 5,
            "goods_max_num": 15,
            "goods_beishu": 1,
            "goods_refund": 1,
            "goods_cfxd": 1,
            "raw_params": [
                {"name": "作品链接", "model": "input_input_作品链接"},
                {"name": "评论内容", "model": "textarea_1737638648000_11279"},
            ],
            "field_mapping": {
                "input_input_作品链接": {"source": "short_url"},
                "textarea_1737638648000_11279": {"source": "comments", "separator": "\n"},
            },
            "is_default_crude": True,
        },
    )
    assert map_resp.status_code == 200

    yk_requests: list[tuple[str, dict[str, str]]] = []
    order_seq = {"n": 0}
    fail_next_order = {"flag": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "9879852.top" in url:
            assert "application/x-www-form-urlencoded" in (
                request.headers.get("Content-Type") or ""
            )
            parsed = {
                k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()
            }
            assert parsed.get("tokenId") == "28999"
            assert parsed.get("tokenKey") == "yk-secret-key"
            yk_requests.append((request.url.path, parsed))

            if request.url.path == "/api/order/":
                if fail_next_order["flag"]:
                    return httpx.Response(200, json={"status": 0, "message": "余额不足"})
                order_seq["n"] += 1
                return httpx.Response(
                    200,
                    json={"status": 1, "id": f"YK_ORD_{order_seq['n']}", "message": "下单成功"},
                )
            if request.url.path == "/api/order/query":
                assert parsed.get("type") == "1"
                return httpx.Response(
                    200,
                    json={
                        "status": 1,
                        "data": [
                            {
                                "orderId": "YK_ORD_1",
                                "orderStartNum": 0,
                                "orderEndNum": 5,
                                "orderCode": 92,
                            },
                            {
                                "orderId": "YK_ORD_2",
                                "orderStartNum": 2,
                                "orderEndNum": 5,
                                "orderCode": 1,
                            },
                        ],
                    },
                )
            if request.url.path == "/api/order/refund":
                return httpx.Response(200, json={"status": 1, "message": "申请成功:请等待处理"})
        if "v1/file/ad/video/update" in url:
            body = json.loads(request.content.decode("utf-8"))
            assert "photo_name" not in body
            assert body["photo_tag"] == ["已包装"]
            return httpx.Response(200, json={"code": 0, "message": "OK"})
        return httpx.Response(404)

    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.yunyeka.httpx.Client", mocked_client)
    monkeypatch.setattr("app.services.kuaishou_rename.httpx.Client", mocked_client)

    # Validation failure: 3 < goods_min_num (5) -> 400
    too_few = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp.id,
            "selected_comment_ids": [c.id for c in comments[:3]],
        },
    )
    assert too_few.status_code == 400

    # Order #1 (5 comments)
    first_ids = [c.id for c in comments[:5]]
    ord1_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp.id,
            "selected_comment_ids": first_ids,
        },
    )
    assert ord1_resp.status_code == 201
    ord1 = ord1_resp.json()
    assert ord1["yunyeka_order_id"] == "YK_ORD_1"
    assert ord1["status"] == "processing"

    # Verify goodsModel sent to Yunyeka stripped numbering prefix and mapped dynamic keys
    _, ord1_form = yk_requests[-1]
    sent_model = json.loads(ord1_form["goodsModel"])
    assert sent_model["input_input_作品链接"] == "https://v.kuaishou.com/yk01"
    assert "真实评论_1" in sent_model["textarea_1737638648000_11279"]
    assert "1. " not in sent_model["textarea_1737638648000_11279"]

    # Repeat Order #2 on the SAME material_id -> allowed!
    second_ids = [c.id for c in comments[5:10]]
    ord2_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp.id,
            "selected_comment_ids": second_ids,
        },
    )
    assert ord2_resp.status_code == 201
    ord2 = ord2_resp.json()
    assert ord2["yunyeka_order_id"] == "YK_ORD_2"

    # Yunyeka order failure -> status="failed" and DOES NOT burn use_count
    fail_next_order["flag"] = True
    fail_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp.id,
            "selected_comment_ids": first_ids,
        },
    )
    assert fail_resp.status_code == 502
    fail_next_order["flag"] = False

    db_session.expire_all()
    for c in comments[:5]:
        db_session.refresh(c)
        assert c.use_count == 1  # Not burned by failed attempt!

    # Mutate/delete original CommentItem -> order's immutable comments_snapshot must stay intact!
    target_comment = db_session.scalar(select(CommentItem).where(CommentItem.id == first_ids[0]))
    assert target_comment is not None
    target_comment.content = "已被篡改的新文案"
    db_session.commit()

    # Sync orders -> ord1 (text_comment) ensures CommentReplyTask; finalize completes ord1 idempotently
    from app.services.kuaishou_comment_reply import finalize_packaging_order_completed

    sync_resp = client.post("/api/v1/packaging/orders/sync", headers=operator_headers)
    assert sync_resp.status_code == 200
    assert sync_resp.json()["polled"] == 2

    db_session.expire_all()
    ord1_row = db_session.get(PackagingOrder, ord1["id"])
    assert ord1_row is not None
    ord1_row.order_end_num = 5
    finalize_packaging_order_completed(
        db_session, ord1_row, reason="all_matched", notify=False, commit=True
    )
    db_session.expire_all()
    db_session.refresh(mat)
    # Tagging runs on order creation/completion
    from app.services.packaging import _tag_material_once_if_needed

    _tag_material_once_if_needed(db_session, mat)

    db_session.expire_all()
    db_session.refresh(mat)
    assert mat.is_packaged is True
    assert mat.package_count == 1
    assert mat.rename_status == "success"
    assert mat.rename_tier_used == "tier1_photo_tag"
    assert mat.photo_tag == ["已包装"]
    assert mat.photo_name == "原始素材名称"

    # Idempotent guard: calling sync_yunyeka_orders again must NOT double-increment package_count
    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        sync_yunyeka_orders(db_session, http_client=hc)
    db_session.refresh(mat)
    assert mat.package_count == 1

    # Verify immutable snapshot via ledger drawer API
    history_resp = client.get(f"/api/v1/materials/{mat.photo_id}/orders", headers=operator_headers)
    assert history_resp.status_code == 200
    history = history_resp.json()
    ord1_hist = next(o for o in history if o["id"] == ord1["id"])
    assert ord1_hist["status"] == "completed"
    assert ord1_hist["order_start_num"] == 0
    assert ord1_hist["order_end_num"] == 5
    assert ord1_hist["comments_snapshot"][0]["content"] == "1. 真实评论_1"

    # Refund endpoint has been removed
    refund_resp = client.post(
        f"/api/v1/packaging/orders/{ord2['id']}/refund",
        headers=operator_headers,
    )
    assert refund_resp.status_code == 404


def test_refined_packaging_manual_confirmation_and_rename(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_external_creds(db_session)

    mat = Material(
        photo_id="photo_ref_01",
        advertiser_id="88001",
        photo_name="精包素材A",
        short_url="https://v.kuaishou.com/ref01",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    grp = CommentGroup(name="精包确认测试组", package_type="refined", brand_id=default_brand_id)
    db_session.add_all([mat, grp])
    db_session.flush()

    c1 = CommentItem(
        group_id=grp.id,
        package_type="refined",
        content="精包图评1",
        image_path="demo_ref_1.png",
    )
    db_session.add(c1)
    db_session.commit()

    def rename_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 0, "message": "OK"})

    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(rename_handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.kuaishou_rename.httpx.Client", mocked_client)

    ord_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "refined",
            "group_id": grp.id,
            "selected_comment_ids": [c1.id],
        },
    )
    assert ord_resp.status_code == 201
    ord_data = ord_resp.json()
    assert ord_data["status"] == "waiting_manual"
    assert ord_data["comments_snapshot"][0]["image_path"] == "demo_ref_1.png"

    conf_resp = client.post(
        f"/api/v1/packaging/orders/{ord_data['id']}/confirm-refined",
        headers=operator_headers,
    )
    assert conf_resp.status_code == 200
    conf_data = conf_resp.json()
    assert conf_data["status"] == "completed"
    assert conf_data["confirmed_at"] is not None
    assert conf_data["completed_at"] is not None

    db_session.refresh(mat)
    assert mat.is_packaged is True
    assert mat.package_count == 1
    assert mat.rename_status == "success"
    assert mat.rename_tier_used == "tier1_photo_tag"
    assert mat.photo_tag == ["已包装"]
    assert mat.photo_name == "精包素材A"
