from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_str
from app.models.auth import User
from app.models.live import FeishuNotificationGroup, FeishuWebhook
from app.models.packaging import (
    AutoPackagingRule,
    CommentGroup,
    CommentItem,
    CommentReplyItem,
    CommentReplyTask,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.models.system import KuaishouOAuthAccount, SystemConfig
from app.services.auto_packaging import execute_auto_rule
from app.services.kuaishou_comment_reply import (
    process_reply_task_once,
    retry_reply_task,
)
from app.services.packaging import sync_yunyeka_orders


def test_auto_packaging_rule_crud_dry_run_execute_and_balance_guard(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acc = KuaishouOAuthAccount(
        account_name="自动化金牛测试户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_auto"),
        encrypted_refresh_token=encrypt_str("ref_auto"),
        primary_advertiser_id="88001122",
        advertiser_ids=["88001122"],
        status="valid",
    )
    grp = CommentGroup(name="自动种草分组", package_type="crude", brand_id=default_brand_id)
    goods_comment = YunyekaGoodsMapping(
        goods_id=9501,
        goods_name="自动文评",
        display_name="自动文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=0,
        goods_price=Decimal("0.20"),
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={
            "url": {"source": "short_url"},
            "txt": {"source": "comments", "separator": "\n"},
        },
    )
    goods_like = YunyekaGoodsMapping(
        goods_id=9502,
        goods_name="自动点赞",
        display_name="自动点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price=Decimal("0.05"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=10,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    fg = FeishuNotificationGroup(name="自动化告警群", is_active=True)
    db_session.add_all([acc, grp, goods_comment, goods_like, fg])
    db_session.flush()

    db_session.add(
        FeishuWebhook(
            group_id=fg.id,
            name="测试Webhook",
            webhook_url_encrypted=encrypt_str("https://open.feishu.cn/mock/webhook"),
            is_active=True,
        )
    )
    c1 = CommentItem(
        group_id=grp.id,
        package_type="crude",
        content="这个睫毛打底真的好用",
        reply_content="姐妹在哪里买的呀",
    )
    c2 = CommentItem(
        group_id=grp.id,
        package_type="crude",
        content="完全不晕染",
        reply_content="官方旗舰店就有",
    )
    # Already packaged material should be skipped
    existing_pkg_mat = Material(
        photo_id="p_auto_skip_01",
        photo_name="小蛮腰-已有包装",
        short_url="https://v.kuaishou.com/skip1",
        brand_id=default_brand_id,
        is_packaged=True,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([c1, c2, existing_pkg_mat])
    db_session.commit()

    # 1. Create rule (defaults to enabled=False)
    r_create = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "小蛮腰自动规则",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "include_keywords": ["小蛮腰"],
            "exclude_keywords": ["测试废片"],
            "date_mode": "recent_days",
            "recent_days": 7,
            "modes_config": [
                {
                    "yunyeka_goods_id": 9501,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 2}],
                },
                {
                    "yunyeka_goods_id": 9502,
                    "packaging_kind": "like",
                    "order_num": 20,
                },
            ],
            "auto_reply_enabled": True,
            "interval_minutes": 30,
            "min_balance_guard": "30.00",
            "feishu_group_id": fg.id,
        },
    )
    assert r_create.status_code == 201, r_create.text
    rule_data = r_create.json()
    rule_id = rule_data["id"]
    assert rule_data["enabled"] is False
    assert rule_data["brand_name"] is not None

    # Mock ESP library, balance, Sandbase lookup, Yunyeka create_order, async tag, and Feishu post
    def fake_browse(db, **kwargs):
        return {
            "items": [
                {
                    "photo_id": "p_auto_skip_01",
                    "photo_name": "小蛮腰-已有包装",
                    "photo_tag": [],
                    "advertiser_id": "88001122",
                },
                {
                    "photo_id": "p_auto_skip_tag",
                    "photo_name": "小蛮腰-金牛已打标",
                    "photo_tag": ["已包装"],
                    "advertiser_id": "88001122",
                },
                {
                    "photo_id": "p_auto_exclude",
                    "photo_name": "小蛮腰-测试废片",
                    "photo_tag": [],
                    "advertiser_id": "88001122",
                },
                {
                    "photo_id": "p_auto_hit_1",
                    "photo_name": "261209-小蛮腰爆款1",
                    "photo_tag": [],
                    "advertiser_id": "88001122",
                },
                {
                    "photo_id": "p_auto_hit_2",
                    "photo_name": "261209-小蛮腰爆款2",
                    "photo_tag": [],
                    "advertiser_id": "88001122",
                },
            ],
            "total": 5,
        }

    bal_state = {"val": "120.00"}
    monkeypatch.setattr("app.services.auto_packaging.browse_esp_video_library", fake_browse)
    monkeypatch.setattr(
        "app.services.auto_packaging.fetch_account_photo_metrics",
        lambda db, acc_id, **kwargs: {
            "metrics_by_photo_id": {},
            "start_date": "2026-12-10",
            "end_date": "2026-12-16",
            "warnings": [],
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.yunyeka_svc.get_user_info",
        lambda db, **kwargs: {"userBalance": bal_state["val"]},
    )

    # 2. Dry run matches 2 materials and skips 2 packaged/tagged + 1 excluded
    r_dry = client.post(f"/api/v1/automation/rules/{rule_id}/dry-run", headers=operator_headers)
    assert r_dry.status_code == 200, r_dry.text
    dry = r_dry.json()
    assert dry["scanned_count"] == 5
    assert dry["skipped_packaged_count"] == 2
    assert dry["matched_count"] == 2
    assert [it["photo_id"] for it in dry["items"]] == ["p_auto_hit_1", "p_auto_hit_2"]
    assert Decimal(str(dry["estimated_cost_per_material"])) == Decimal("1.40")
    assert Decimal(str(dry["total_estimated_cost"])) == Decimal("2.80")

    # 3. Toggle ON & Run Now (per-run cap = 1 => only p_auto_hit_1 is ordered)
    r_toggle = client.patch(
        f"/api/v1/automation/rules/{rule_id}/toggle",
        headers=operator_headers,
        json={"enabled": True},
    )
    assert r_toggle.status_code == 200
    assert r_toggle.json()["enabled"] is True

    def fake_batch_lookup(db, pids, **kwargs):
        mats = []
        for pid in pids:
            m = Material(
                photo_id=pid,
                photo_name=f"素材_{pid}",
                short_url=f"https://v.kuaishou.com/{pid}",
                advertiser_id="88001122",
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            )
            db.add(m)
            mats.append(m)
        db.commit()
        for m in mats:
            db.refresh(m)
        return {"items": mats, "total": len(mats), "cached_count": 0, "fetched_count": len(mats), "errors": {}}

    order_seq = {"n": 0}

    def fake_create_order(db, **kwargs):
        order_seq["n"] += 1
        return ({"yunyeka_order_id": f"Y_AUTO_{order_seq['n']}"}, None)

    tagged_mat_ids: list[int] = []
    feishu_calls: list[dict] = []

    monkeypatch.setattr("app.services.auto_packaging.batch_lookup_materials", fake_batch_lookup)
    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        fake_create_order,
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.run_async_tag_material_by_id",
        lambda mid: tagged_mat_ids.append(mid),
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.send_group_text_notification",
        lambda db, gid, **kwargs: feishu_calls.append({"gid": gid, **kwargs}) or [],
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.trigger_queue_worker_async",
        lambda: True,
    )

    # 3. Run Now enqueues both matched materials (no per-run/per-day cap), then serial queue processes them
    r_run = client.post(f"/api/v1/automation/rules/{rule_id}/run-now", headers=operator_headers)
    assert r_run.status_code == 200, r_run.text
    run_data = r_run.json()
    assert run_data["status"] == "running"

    from app.models.packaging import AutoPackagingRun
    from app.services.auto_packaging import process_auto_packaging_queue

    sleep_delays: list[float] = []
    q_res = process_auto_packaging_queue(db_session, sleep_fn=sleep_delays.append)
    assert q_res["succeeded"] == 4
    # 4 queued orders => 3 inter-order sleeps between 5s and 10s
    assert len(sleep_delays) == 3
    assert all(5.0 <= d <= 10.0 for d in sleep_delays)

    db_session.expire_all()
    run_obj = db_session.get(AutoPackagingRun, run_data["id"])
    assert run_obj is not None
    assert run_obj.status == "success"
    assert run_obj.ordered_material_count == 2
    assert run_obj.created_order_count == 4
    assert len(tagged_mat_ids) == 2
    # Normal execution goes to in-app notifications, NOT Feishu group
    assert len(feishu_calls) == 0

    # 4. Global balance alert config pauses rule & sends Feishu alert + in-app notification
    db_session.add_all(
        [
            SystemConfig(key="yunyeka_balance_alert_enabled", value=True),
            SystemConfig(key="yunyeka_balance_alert_threshold", value="30.00"),
            SystemConfig(key="yunyeka_balance_alert_feishu_group_ids", value=[fg.id]),
        ]
    )
    db_session.commit()
    bal_state["val"] = "12.50"
    rule_obj = db_session.get(AutoPackagingRule, rule_id)
    assert rule_obj is not None
    run_guard = execute_auto_rule(
        db_session, rule_obj, trigger_type="scheduled", async_queue=False, sleep_fn=lambda _: None
    )
    assert run_guard.status == "paused_balance"
    db_session.refresh(rule_obj)
    assert rule_obj.last_run_status == "paused_balance"
    assert len(feishu_calls) == 1
    assert "余额不足" in feishu_calls[0]["title"]

    r_unread = client.get("/api/v1/notifications/unread-count", headers=operator_headers)
    assert r_unread.status_code == 200
    assert r_unread.json()["unread_count"] >= 1

    first_nid = client.get("/api/v1/notifications", headers=operator_headers).json()["items"][0]["id"]
    assert client.post(f"/api/v1/notifications/{first_nid}/read", headers=operator_headers).status_code == 200
    assert client.get("/api/v1/notifications/unread-count", headers=operator_headers).json()["unread_count"] == 0
    assert client.post("/api/v1/notifications/read-all", headers=operator_headers).status_code == 200
    assert client.get("/api/v1/notifications/unread-count", headers=operator_headers).json()["unread_count"] == 0


def test_completed_comment_order_auto_reply_polling_hidden_and_retry(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acc = KuaishouOAuthAccount(
        account_name="回复测试金牛户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_reply"),
        encrypted_refresh_token=encrypt_str("ref_reply"),
        primary_advertiser_id="770011",
        advertiser_ids=["770011"],
        status="valid",
    )
    mat = Material(
        photo_id="p_reply_01",
        photo_name="回复测试素材",
        short_url="https://v.kuaishou.com/rep01",
        advertiser_id="770011",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([acc, mat])
    db_session.flush()

    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        packaging_kind="text_comment",
        comment_count=3,
        selected_comment_ids=[1, 2, 3],
        comments_snapshot=[
            {"id": 1, "content": "1. 这个打底膏会晕吗", "reply_content": "不会晕的哦"},
            {"id": 2, "content": "油皮能用吗", "reply_content": "油皮亲妈放心冲"},
            {"id": 3, "content": "第三条先隐身", "reply_content": "晚点回复这条"},
        ],
        yunyeka_goods_id=9501,
        yunyeka_order_id="Y_REP_01",
        customer_sn="sn_rep_01",
        order_num=3,
        status="processing",
        auto_reply_enabled=True,
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(order)
    db_session.commit()

    # 1. sync_yunyeka_orders creates CommentReplyTask for processing comment order (without Yunyeka query_orders)
    sync_res = sync_yunyeka_orders(db_session)
    assert sync_res["polled"] == 1

    task = db_session.query(CommentReplyTask).filter_by(order_id=order.id).one()
    assert task.total_count == 3
    assert task.max_poll_attempts == 7
    assert task.poll_interval_minutes == 10

    # Configure OpenAPI preference + mock HTTP transport
    db_session.add(SystemConfig(key="kuaishou_comment_reply_channel", value="openapi"))
    db_session.commit()
    monkeypatch.setattr(
        "app.services.kuaishou_comment_reply.get_valid_access_token_for_brand",
        lambda db, **kwargs: ("tok_test", acc),
    )

    poll_round = {"n": 0}
    sent_replies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "comment/list" in url:
            poll_round["n"] += 1
            if poll_round["n"] == 1:
                # Item 1 normal, Item 2 confirmed hidden by platform shield_status=1, Item 3 missing
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "comment_detail_view_list": [
                                {
                                    "comment_id": "1001",
                                    "comment_content": "这个打底膏会晕吗",
                                    "comment_author_id": "501",
                                    "photo_author_id": "601",
                                    "shield_status": 1,
                                    "shield_type": 0,
                                },
                                {
                                    "comment_id": "1002",
                                    "comment_content": "油皮能用吗",
                                    "comment_author_id": "502",
                                    "photo_author_id": "601",
                                    "shield_status": 2,
                                    "shield_type": 4,
                                },
                            ]
                        },
                    },
                )
            # In later rounds before retry, Item 3 is still not visible
            if poll_round["n"] <= 7:
                return httpx.Response(200, json={"code": 0, "data": {"list": []}})
            # After manual retry, Item 3 appears!
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "comment_detail_view_list": [
                            {
                                "comment_id": "1003",
                                "comment_content": "第三条先隐身",
                                "comment_author_id": "503",
                                "photo_author_id": "601",
                                "shield_status": 1,
                                "shield_type": 0,
                            }
                        ]
                    },
                },
            )
        if "comment/reply" in url:
            payload = json.loads(req.content.decode("utf-8"))
            sent_replies.append(payload)
            first = (payload.get("reply_comment_view_list") or [{}])[0]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "OK",
                    "data": {
                        "error_msg": "",
                        "reply_result_view_list": [
                            {
                                "reply_to_comment_id": first.get("reply_to_comment_id"),
                                "reply_result": 1,
                                "reply_generate_comment_id": 999001,
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        # Poll 1: item 1 replied, item 2 confirmed_hidden, item 3 still pending -> status=polling
        process_reply_task_once(db_session, task, http_client=hc)
        assert task.replied_count == 1
        assert task.confirmed_hidden_count == 1
        assert task.status == "polling"
        assert task.poll_attempts == 1
        assert len(sent_replies) == 1
        assert sent_replies[0]["advertiser_id"] == 770011
        reply_item = sent_replies[0]["reply_comment_view_list"][0]
        assert reply_item["photo_id"] == "p_reply_01"
        assert reply_item["photo_author_id"] == 601
        assert reply_item["reply_from_user_id"] == 601
        assert reply_item["reply_to_comment_id"] == 1001
        assert reply_item["reply_to_user_id"] == 501
        assert reply_item["reply_content"] == "不会晕的哦"

        # Polls 2..7: item 3 stays missing -> after 7th poll, marked suspected_hidden & polling stops
        for _ in range(6):
            process_reply_task_once(db_session, task, http_client=hc)
        assert task.poll_attempts == 7
        assert task.suspected_hidden_count == 1
        assert task.status == "partial_hidden"
        assert task.next_poll_at is None

        # Manual retry finds Item 3 and completes all items!
        retry_reply_task(db_session, task, http_client=hc)
        assert task.replied_count == 2
        assert task.confirmed_hidden_count == 1
        assert task.suspected_hidden_count == 0
        assert task.status == "partial_hidden"
        assert task.poll_attempts == 1  # Early exit!

    # 2. Verify PackagingOrderOut includes reply_task in API response
    r_orders = client.get(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        params={"photo_id": "p_reply_01"},
    )
    assert r_orders.status_code == 200
    ord_out = r_orders.json()["items"][0]
    assert ord_out["reply_task"] is not None
    assert ord_out["reply_task"]["replied_count"] == 2
    assert ord_out["reply_task"]["confirmed_hidden_count"] == 1
    assert len(ord_out["reply_task"]["items"]) == 3


def test_comment_snapshot_progress_excludes_organic_and_three_state_material_filter(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
) -> None:
    from app.services.kuaishou_comment_reply import count_matched_snapshot_comments

    snapshot = [
        {"id": 1, "content": "1. 这个睫毛膏真自然"},
        {"id": 2, "content": "油皮会晕染吗"},
        {"id": 3, "content": "第三条还没落地"},
    ]
    remote_comments = [
        {"comment_id": "c_org_1", "content": "路人随机评论：多少钱？", "is_hidden": False},
        {"comment_id": "c_org_2", "content": "路人随机评论：怎么买", "is_hidden": False},
        {"comment_id": "c_pkg_1", "content": "这个睫毛膏真自然", "is_hidden": False},
        {"comment_id": "c_pkg_2", "content": "油皮会晕染吗", "is_hidden": True},
    ]
    matched_total, matched_hidden = count_matched_snapshot_comments(snapshot, remote_comments)
    assert matched_total == 2
    assert matched_hidden == 1

    # 3-state mutually exclusive packaging_status filter: packaging / packaged / unpackaged
    m_packaging = Material(
        photo_id="p_3state_packaging",
        photo_name="包装中素材",
        brand_id=default_brand_id,
        is_packaged=True,  # even if previously packaged, active order puts it in "packaging",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_packaged = Material(
        photo_id="p_3state_packaged",
        photo_name="已包装素材",
        brand_id=default_brand_id,
        is_packaged=True,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_unpackaged = Material(
        photo_id="p_3state_unpackaged",
        photo_name="未包装素材",
        brand_id=default_brand_id,
        is_packaged=False,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([m_packaging, m_packaged, m_unpackaged])
    db_session.flush()

    db_session.add_all(
        [
            PackagingOrder(
                material_id=m_packaging.id,
                photo_id=m_packaging.photo_id,
                short_url_snapshot="https://v.kuaishou.com/3s1",
                package_type="crude",
                packaging_kind="like",
                comment_count=0,
                customer_sn="sn_3s1",
                order_num=10,
                status="processing",
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            ),
            PackagingOrder(
                material_id=m_packaged.id,
                photo_id=m_packaged.photo_id,
                short_url_snapshot="https://v.kuaishou.com/3s2",
                package_type="crude",
                packaging_kind="like",
                comment_count=0,
                customer_sn="sn_3s2",
                order_num=10,
                status="completed",
                order_code=92,
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            ),
        ]
    )
    db_session.commit()

    r_pkg_ing = client.get(
        "/api/v1/materials",
        headers=operator_headers,
        params={"packaging_status": "packaging"},
    )
    r_pkg_ed = client.get(
        "/api/v1/materials",
        headers=operator_headers,
        params={"packaging_status": "packaged"},
    )
    r_unpkg = client.get(
        "/api/v1/materials",
        headers=operator_headers,
        params={"packaging_status": "unpackaged"},
    )
    assert [x["photo_id"] for x in r_pkg_ing.json()["items"]] == ["p_3state_packaging"]
    assert [x["photo_id"] for x in r_pkg_ed.json()["items"]] == ["p_3state_packaged"]
    assert [x["photo_id"] for x in r_unpkg.json()["items"]] == ["p_3state_unpackaged"]


def test_five_ux_fixes_spu_scoping_swap_concurrency_and_pending_rename(
    client, db_session, operator_headers, default_brand_id, monkeypatch
):
    import time
    from decimal import Decimal
    from app.models.auth import BrandSpu, User
    from app.models.packaging import (
        CommentGroup,
        CommentItem,
        Material,
        YunyekaGoodsMapping,
    )
    from app.services import packaging as pkg_svc
    from app.services import yunyeka as yunyeka_svc
    from app.services.credential_pool import create_pool_item

    spu_a = BrandSpu(brand_id=default_brand_id, name="SPU-A", sort_order=1)
    spu_b = BrandSpu(brand_id=default_brand_id, name="SPU-B", sort_order=2)
    db_session.add_all([spu_a, spu_b])
    db_session.flush()

    mapping_comment = YunyekaGoodsMapping(
        goods_id=9901,
        goods_name="文评测试",
        display_name="文评测试",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=1,
        goods_price=Decimal("0.10"),
        goods_min_num=1,
        goods_max_num=200,
        goods_beishu=1,
        goods_refund=0,
        goods_cfxd=1,
        raw_params=[],
        field_mapping={},
        is_default_crude=True,
    )
    mapping_like = YunyekaGoodsMapping(
        goods_id=9902,
        goods_name="点赞测试",
        display_name="点赞测试",
        packaging_kind="like",
        requires_comments=False,
        goods_type=1,
        goods_price=Decimal("0.01"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=1,
        goods_refund=0,
        goods_cfxd=1,
        raw_params=[],
        field_mapping={},
        is_default_crude=False,
    )
    db_session.add_all([mapping_comment, mapping_like])

    grp_spu_a = CommentGroup(
        name="SPU-A分组",
        package_type="crude",
        brand_id=default_brand_id,
        spu_id=spu_a.id,
    )
    grp_spu_b = CommentGroup(
        name="SPU-B分组",
        package_type="crude",
        brand_id=default_brand_id,
        spu_id=spu_b.id,
    )
    grp_brand_gen = CommentGroup(
        name="品牌通用分组",
        package_type="crude",
        brand_id=default_brand_id,
        spu_id=None,
    )
    grp_global_gen = CommentGroup(
        name="全品牌通用分组",
        package_type="crude",
        brand_id=None,
        spu_id=None,
    )
    db_session.add_all([grp_spu_a, grp_spu_b, grp_brand_gen, grp_global_gen])
    db_session.flush()

    c_a1 = CommentItem(group_id=grp_spu_a.id, package_type="crude", content="A1", is_active=True)
    c_a2 = CommentItem(group_id=grp_spu_a.id, package_type="crude", content="A2", is_active=True)
    c_b1 = CommentItem(group_id=grp_spu_b.id, package_type="crude", content="B1", is_active=True)
    c_bg = CommentItem(group_id=grp_brand_gen.id, package_type="crude", content="BG1", is_active=True)
    c_gg = CommentItem(group_id=grp_global_gen.id, package_type="crude", content="GG1", is_active=True)
    db_session.add_all([c_a1, c_a2, c_b1, c_bg, c_gg])

    mat_a = Material(
        photo_id="p_spu_a_1",
        photo_name="SPU-A素材",
        short_url="https://v.kuaishou.com/spu_a",
        brand_id=default_brand_id,
        spu_id=spu_a.id,
        rename_status="none",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat_none = Material(
        photo_id="p_spu_none_1",
        photo_name="无SPU素材",
        short_url="https://v.kuaishou.com/spu_none",
        brand_id=default_brand_id,
        spu_id=None,
        rename_status="none",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([mat_a, mat_none])
    create_pool_item(
        db_session,
        provider="yunyeka",
        label="test-cred",
        payload={"tokenId": "tid_test", "tokenKey": "tkey_test"},
    )
    db_session.commit()

    # 1. Single-comment "换一条" stays strictly in target group
    r_swap = client.post(
        "/api/v1/comments/pick-preview",
        headers=operator_headers,
        json={
            "material_id": mat_a.id,
            "photo_id": mat_a.photo_id,
            "group_id": grp_spu_a.id,
            "count": 1,
            "group_allocations": [{"group_id": grp_spu_a.id, "count": 1}],
            "exclude_ids": [c_a1.id],
        },
    )
    assert r_swap.status_code == 200
    swap_items = r_swap.json()["items"]
    assert len(swap_items) == 1
    assert swap_items[0]["group_id"] == grp_spu_a.id
    assert swap_items[0]["id"] == c_a2.id

    # 2. Strict SPU validation: mat_a rejects grp_spu_b; mat_none rejects grp_spu_a
    r_mismatch = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat_a.id,
            "modes": [
                {
                    "yunyeka_goods_id": mapping_comment.goods_id,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp_spu_b.id, "count": 1}],
                    "selected_comment_ids": [c_b1.id],
                }
            ],
        },
    )
    assert r_mismatch.status_code == 400
    assert "商品" in r_mismatch.json()["detail"]

    r_unset_spu = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat_none.id,
            "modes": [
                {
                    "yunyeka_goods_id": mapping_comment.goods_id,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp_spu_a.id, "count": 1}],
                    "selected_comment_ids": [c_a1.id],
                }
            ],
        },
    )
    assert r_unset_spu.status_code == 400
    assert "尚未绑定商品" in r_unset_spu.json()["detail"]

    # 3. Concurrent order creation + immediate rename_status="pending"
    import threading
    worker_threads: set[int] = set()

    def fake_post_form_with_creds(token_id, token_key, path, extra_fields=None, *, http_client=None):
        worker_threads.add(threading.get_ident())
        time.sleep(0.25)
        return {
            "status": 1,
            "id": f"yk_{extra_fields.get('customerSn', '0')}",
            "message": "下单成功",
        }

    monkeypatch.setattr(yunyeka_svc, "_post_form_with_creds", fake_post_form_with_creds)
    monkeypatch.setattr("app.api.v1.packaging.run_async_tag_material_by_id", lambda mid: None)

    outcomes = pkg_svc.create_packaging_orders_concurrent(
        db_session,
        [
            {
                "material_id": mat_a.id,
                "photo_id": mat_a.photo_id,
                "package_type": "crude",
                "packaging_kind": "text_comment",
                "group_allocations": [{"group_id": grp_spu_a.id, "count": 1}],
                "selected_comment_ids": [c_a1.id],
                "yunyeka_goods_id": mapping_comment.goods_id,
                "auto_tag": False,
            },
            {
                "material_id": mat_a.id,
                "photo_id": mat_a.photo_id,
                "package_type": "crude",
                "packaging_kind": "like",
                "order_num": 10,
                "yunyeka_goods_id": mapping_like.goods_id,
                "auto_tag": False,
            },
            {
                "material_id": mat_none.id,
                "photo_id": mat_none.photo_id,
                "package_type": "crude",
                "packaging_kind": "text_comment",
                "group_allocations": [
                    {"group_id": grp_brand_gen.id, "count": 1},
                    {"group_id": grp_global_gen.id, "count": 1},
                ],
                "selected_comment_ids": [c_bg.id, c_gg.id],
                "yunyeka_goods_id": mapping_comment.goods_id,
                "auto_tag": False,
            },
            {
                "material_id": mat_none.id,
                "photo_id": mat_none.photo_id,
                "package_type": "crude",
                "packaging_kind": "like",
                "order_num": 10,
                "yunyeka_goods_id": mapping_like.goods_id,
                "auto_tag": False,
            },
        ],
    )
    assert len(outcomes) == 4
    assert all(ord_obj is not None and ord_obj.status == "processing" for ord_obj, err in outcomes)
    assert len(worker_threads) >= 2

    db_session.refresh(c_a1)
    db_session.refresh(c_bg)
    db_session.refresh(c_gg)
    assert c_a1.use_count == 1
    assert c_bg.use_count == 1
    assert c_gg.use_count == 1

    # 4. Combo endpoint sets rename_status = "pending" immediately before BackgroundTasks runs
    r_combo = client.post(
        "/api/v1/packaging/orders/combo",
        headers=operator_headers,
        json={
            "material_id": mat_a.id,
            "modes": [
                {
                    "yunyeka_goods_id": mapping_like.goods_id,
                    "packaging_kind": "like",
                    "order_num": 10,
                }
            ],
        },
    )
    assert r_combo.status_code == 200
    assert r_combo.json()["created_count"] == 1
    db_session.refresh(mat_a)
    assert mat_a.rename_status == "pending"


def test_progressive_comment_poll_fallback_separator_and_non_comment_timeout(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    from app.models.base import utcnow_naive
    from app.core.crypto import encrypt_json
    from app.models.notification import InAppNotification
    from app.services.kuaishou_comment_reply import COMMENT_POLL_INTERVALS_MINUTES
    from app.services.packaging import build_goods_model, create_packaging_order

    acc = KuaishouOAuthAccount(
        account_name="渐进轮询测试户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_prog"),
        encrypted_refresh_token=encrypt_str("ref_prog"),
        primary_advertiser_id="660011",
        advertiser_ids=["660011"],
        status="valid",
    )
    grp = CommentGroup(name="渐进轮询分组", package_type="crude", brand_id=default_brand_id)
    goods_hash = YunyekaGoodsMapping(
        goods_id=9777,
        goods_name="井号分隔文评",
        display_name="井号分隔文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=0,
        goods_price=Decimal("0.60"),
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={
            "url": {"source": "short_url"},
            "txt": {"source": "comments", "separator": "#"},
        },
    )
    goods_like = YunyekaGoodsMapping(
        goods_id=9778,
        goods_name="兜底点赞",
        display_name="兜底点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price=Decimal("0.01"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=1,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    mat_fb = Material(
        photo_id="p_prog_fb",
        photo_name="渐进轮询测试素材",
        short_url="https://v.kuaishou.com/prog_fb",
        advertiser_id="660011",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    mat_early = Material(
        photo_id="p_prog_early",
        photo_name="提前完结素材",
        short_url="https://v.kuaishou.com/prog_early",
        advertiser_id="660011",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([acc, grp, goods_hash, goods_like, mat_fb, mat_early])
    db_session.flush()

    c1 = CommentItem(
        group_id=grp.id,
        package_type="crude",
        content="1. 好用#不晕妆\n真的推荐",
        reply_content="放心冲呀",
    )
    c2 = CommentItem(
        group_id=grp.id,
        package_type="crude",
        content="防水防汗吗？",
        reply_content="防水防汗的哦",
    )
    c3 = CommentItem(
        group_id=grp.id,
        package_type="crude",
        content="敏感肌能用吗",
        reply_content="",
    )
    db_session.add_all([c1, c2, c3])
    db_session.commit()

    # 1. '#' separator strips embedded '#' and newlines
    gm = build_goods_model(goods_hash, "https://v.kuaishou.com/prog_fb", [c1, c2, c3])
    assert gm["txt"] == "好用 不晕妆 真的推荐#防水防汗吗？#敏感肌能用吗"

    # 2. Ordering text_comment immediately creates 7-round progressive task (T + 10m)
    seq = {"n": 0}

    def fake_create_order(db, **kwargs):
        seq["n"] += 1
        return ({"yunyeka_order_id": f"YK_PROG_{seq['n']}"}, None)

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        fake_create_order,
    )
    monkeypatch.setattr(
        "app.services.kuaishou_comment_reply.get_valid_access_token_for_brand",
        lambda db, **kwargs: ("tok_prog", acc),
    )

    ord_fb = create_packaging_order(
        db_session,
        material_id=mat_fb.id,
        package_type="crude",
        packaging_kind="text_comment",
        group_id=grp.id,
        selected_comment_ids=[c1.id, c2.id, c3.id],
        yunyeka_goods_id=9777,
        auto_tag=False,
        auto_reply_enabled=True,
    )
    assert ord_fb.status == "processing"
    task_fb = db_session.query(CommentReplyTask).filter_by(order_id=ord_fb.id).one()
    assert task_fb.max_poll_attempts == 7
    assert task_fb.poll_interval_minutes == 10
    assert task_fb.total_count == 2
    assert task_fb.next_poll_at is not None
    diff_min = round((task_fb.next_poll_at - ord_fb.created_at).total_seconds() / 60)
    assert diff_min == 10

    # 3. Mock ESP: c1 lands on p_prog_fb, c2 never lands; both c1 & c2 land on p_prog_early
    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "comment/list" in url:
            payload = json.loads(req.content.decode("utf-8"))
            assert payload["comment_level"] == 0
            assert payload["reply_status"] == 0
            assert payload["shield_status"] == 0
            assert payload["sort_type"] == 0
            if payload["photo_id"] == "p_prog_fb":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "total_count": 1,
                            "comment_detail_view_list": [
                                {
                                    "comment_id": "2001",
                                    "comment_content": "好用 不晕妆 真的推荐",
                                    "comment_author_id": "801",
                                    "photo_author_id": "901",
                                    "shield_status": 1,
                                    "shield_type": 0,
                                }
                            ],
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "total_count": 2,
                        "comment_detail_view_list": [
                            {
                                "comment_id": "3001",
                                "comment_content": "防水防汗吗？",
                                "comment_author_id": "802",
                                "photo_author_id": "902",
                                "shield_status": 1,
                                "shield_type": 0,
                            },
                            {
                                "comment_id": "3002",
                                "comment_content": "敏感肌能用吗",
                                "comment_author_id": "803",
                                "photo_author_id": "902",
                                "shield_status": 1,
                                "shield_type": 0,
                            },
                        ],
                    },
                },
            )
        if "comment/reply" in url:
            payload = json.loads(req.content.decode("utf-8"))
            first = (payload.get("reply_comment_view_list") or [{}])[0]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "reply_result_view_list": [
                            {
                                "reply_to_comment_id": first.get("reply_to_comment_id"),
                                "reply_result": 1,
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        # Manual check does NOT consume poll_attempts, updates order_end_num=1 and replies c1
        process_reply_task_once(db_session, task_fb, http_client=hc, count_attempt=False)
        db_session.refresh(ord_fb)
        assert task_fb.poll_attempts == 0
        assert ord_fb.order_end_num == 1
        assert task_fb.replied_count == 1

        # sync_yunyeka_orders never calls Yunyeka query_orders and preserves order_end_num
        monkeypatch.setattr(
            "app.services.packaging.yunyeka_svc.query_orders",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("query_orders must not be called")),
        )
        sync_yunyeka_orders(db_session, http_client=hc)
        db_session.refresh(ord_fb)
        assert ord_fb.order_end_num == 1

        # Rounds 1..6 verify progressive intervals (10, 20, 20, 60, 60, 60)
        expected_next_mins = list(COMMENT_POLL_INTERVALS_MINUTES[1:])
        for idx in range(6):
            process_reply_task_once(db_session, task_fb, http_client=hc)
            assert task_fb.poll_attempts == idx + 1
            assert task_fb.poll_interval_minutes == expected_next_mins[idx]
            assert ord_fb.status == "processing"

        # Round 7: 4h fallback force-completes order, keeps 1/3 progress, skips c2, notifies user
        process_reply_task_once(db_session, task_fb, http_client=hc)
        db_session.refresh(ord_fb)
        db_session.refresh(mat_fb)
        assert task_fb.poll_attempts == 7
        assert task_fb.suspected_hidden_count == 1
        assert task_fb.next_poll_at is None
        assert ord_fb.status == "completed"
        assert ord_fb.order_end_num == 1  # preserved, NOT overwritten to 3
        assert mat_fb.is_packaged is True

        # Early completion: when all comments land & preset replies resolve in round 1
        ord_early = create_packaging_order(
            db_session,
            material_id=mat_early.id,
            package_type="crude",
            packaging_kind="text_comment",
            group_id=grp.id,
            selected_comment_ids=[c2.id, c3.id],
            yunyeka_goods_id=9777,
            auto_tag=False,
            auto_reply_enabled=True,
        )
        task_early = db_session.query(CommentReplyTask).filter_by(order_id=ord_early.id).one()
        process_reply_task_once(db_session, task_early, http_client=hc)
        db_session.refresh(ord_early)
        assert task_early.poll_attempts == 1
        assert task_early.status == "completed"
        assert task_early.next_poll_at is None
        assert ord_early.status == "completed"
        assert ord_early.order_end_num == 2

    # 4. Like order older than 4h fetches short_url likeCount, computes net gain, ends cleanly with plain notification
    ord_like = create_packaging_order(
        db_session,
        material_id=mat_fb.id,
        package_type="crude",
        packaging_kind="like",
        order_num=50,
        yunyeka_goods_id=9778,
        auto_tag=False,
    )
    ord_like.order_start_num = 100
    ord_like.order_end_num = 100
    ord_like.created_at = utcnow_naive() - timedelta(hours=4, minutes=5)
    db_session.commit()

    def like_short_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text='<html>{"likeCount":135}</html>')

    with httpx.Client(transport=httpx.MockTransport(like_short_handler)) as lhc:
        res_like = sync_yunyeka_orders(db_session, http_client=lhc)
    db_session.refresh(ord_like)
    assert res_like["completed"] == 1
    assert ord_like.status == "completed"
    assert ord_like.order_start_num == 100
    assert ord_like.order_end_num == 135

    notifs = (
        db_session.query(InAppNotification)
        .filter_by(category="packaging_order_completed")
        .all()
    )
    assert len(notifs) == 3
    for nf in notifs:
        assert "兜底" not in nf.title
        assert "兜底" not in nf.content
        assert "上游终态回执" not in nf.content


def test_material_completed_kind_totals_accuracy(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
) -> None:
    m_proc = Material(
        photo_id="p_ck_proc",
        photo_name="包装中素材",
        brand_id=default_brand_id,
        is_packaged=True,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_zero = Material(
        photo_id="p_ck_zero",
        photo_name="实落0条素材",
        brand_id=default_brand_id,
        is_packaged=True,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_partial = Material(
        photo_id="p_ck_partial",
        photo_name="部分落地素材",
        brand_id=default_brand_id,
        is_packaged=True,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([m_proc, m_zero, m_partial])
    db_session.flush()

    db_session.add_all(
        [
            PackagingOrder(
                material_id=m_proc.id,
                photo_id=m_proc.photo_id,
                short_url_snapshot="https://v.kuaishou.com/ck1",
                package_type="crude",
                packaging_kind="like",
                comment_count=0,
                customer_sn="sn_ck1",
                order_num=50,
                status="processing",
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            ),
            PackagingOrder(
                material_id=m_zero.id,
                photo_id=m_zero.photo_id,
                short_url_snapshot="https://v.kuaishou.com/ck2",
                package_type="crude",
                packaging_kind="text_comment",
                comment_count=10,
                customer_sn="sn_ck2",
                order_num=10,
                order_start_num=0,
                order_end_num=0,
                status="completed",
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            ),
            PackagingOrder(
                material_id=m_partial.id,
                photo_id=m_partial.photo_id,
                short_url_snapshot="https://v.kuaishou.com/ck3",
                package_type="crude",
                packaging_kind="text_comment",
                comment_count=12,
                customer_sn="sn_ck3",
                order_num=12,
                order_start_num=0,
                order_end_num=8,
                status="completed",
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            ),
            PackagingOrder(
                material_id=m_partial.id,
                photo_id=m_partial.photo_id,
                short_url_snapshot="https://v.kuaishou.com/ck3",
                package_type="crude",
                packaging_kind="like",
                comment_count=0,
                customer_sn="sn_ck4",
                order_num=60,
                order_start_num=100,
                order_end_num=160,
                status="completed",
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            ),
            PackagingOrder(
                material_id=m_partial.id,
                photo_id=m_partial.photo_id,
                short_url_snapshot="https://v.kuaishou.com/ck3",
                package_type="crude",
                packaging_kind="like",
                comment_count=0,
                customer_sn="sn_ck5",
                order_num=30,
                status="failed",
                brand_id=default_brand_id,
                created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
            ),
        ]
    )
    db_session.commit()

    resp = client.get("/api/v1/materials", headers=operator_headers, params={"page_size": 50})
    assert resp.status_code == 200
    by_pid = {row["photo_id"]: row for row in resp.json()["items"]}

    assert by_pid["p_ck_proc"]["completed_kind_totals"] == {}
    assert by_pid["p_ck_zero"]["completed_kind_totals"] == {"text_comment": 0}
    assert by_pid["p_ck_partial"]["completed_kind_totals"] == {
        "text_comment": 8,
        "like": 60,
    }


def test_like_baseline_tracking_and_instant_favorite_completion(
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.crypto import encrypt_json
    from app.models.notification import InAppNotification
    from app.models.packaging import YunyekaGoodsMapping
    from app.models.system import CredentialPoolItem
    from app.services.packaging import create_packaging_order, sync_yunyeka_orders

    db_session.add(
        CredentialPoolItem(
            provider="yunyeka",
            label="测试嗨创",
            encrypted_payload=encrypt_json({"tokenId": "28001", "tokenKey": "yk_test"}),
            is_active=True,
            status="active",
        )
    )
    mat = Material(
        photo_id="p_like_base_1",
        photo_name="点赞基数测试视频",
        short_url="https://v.kuaishou.com/likebase1",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_like = YunyekaGoodsMapping(
        goods_id=8801,
        goods_name="快手点赞",
        display_name="快手点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price="0.01",
        goods_min_num=10,
        goods_max_num=1000,
        raw_params=[],
        field_mapping={},
    )
    m_fav = YunyekaGoodsMapping(
        goods_id=8802,
        goods_name="快手收藏",
        display_name="快手收藏",
        packaging_kind="favorite",
        requires_comments=False,
        goods_type=0,
        goods_price="0.01",
        goods_min_num=10,
        goods_max_num=1000,
        raw_params=[],
        field_mapping={},
    )
    db_session.add_all([mat, m_like, m_fav])
    db_session.commit()

    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.query_orders",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("query_orders must not be called")),
    )

    like_val = {"n": 838}
    seq = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "v.kuaishou.com/likebase1" in url:
            return httpx.Response(200, text=f'<html>"likeCount":{like_val["n"]}</html>')
        if "9879852.top" in url:
            seq["n"] += 1
            return httpx.Response(200, json={"status": 1, "id": f"YK_LB_{seq['n']}"})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        ord_like = create_packaging_order(
            db_session,
            material_id=mat.id,
            package_type="crude",
            packaging_kind="like",
            order_num=50,
            yunyeka_goods_id=8801,
            auto_tag=False,
            http_client=hc,
        )
        assert ord_like.status == "processing"
        assert ord_like.order_start_num == 838
        assert ord_like.order_end_num == 838

        ord_fav = create_packaging_order(
            db_session,
            material_id=mat.id,
            package_type="crude",
            packaging_kind="favorite",
            order_num=20,
            yunyeka_goods_id=8802,
            auto_tag=False,
            http_client=hc,
        )
        assert ord_fav.status == "completed"

        # Like reaches 888 (+50) -> early completion on sync
        like_val["n"] = 888
        sync_res = sync_yunyeka_orders(db_session, http_client=hc, force=True)
        assert sync_res["completed"] == 1

    db_session.refresh(ord_like)
    assert ord_like.status == "completed"
    assert ord_like.order_end_num == 888

    notif = (
        db_session.query(InAppNotification)
        .filter_by(category="packaging_order_completed")
        .order_by(InAppNotification.id.desc())
        .first()
    )
    assert notif is not None
    assert "点赞订单" in notif.title
    assert "838" not in notif.content
    assert "兜底" not in notif.title and "兜底" not in notif.content


def test_concurrent_batch_overlaps_like_baseline_and_yunyeka(
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from app.core.crypto import encrypt_json
    from app.models.system import CredentialPoolItem
    from app.services.packaging import create_packaging_orders_concurrent

    db_session.add(
        CredentialPoolItem(
            provider="yunyeka",
            label="并发嗨创",
            encrypted_payload=encrypt_json({"tokenId": "28009", "tokenKey": "yk_conc"}),
            is_active=True,
            status="active",
        )
    )
    op_uid = db_session.scalar(select(User.id).where(User.username == "operator_test"))
    mats = [
        Material(
            photo_id=f"p_conc_{i}",
            photo_name=f"并发素材{i}",
            short_url=f"https://v.kuaishou.com/conc{i}",
            brand_id=default_brand_id,
            created_by=op_uid,
        )
        for i in range(1, 4)
    ]
    grp = CommentGroup(name="并发文评组", package_type="crude", brand_id=default_brand_id)
    m_like = YunyekaGoodsMapping(
        goods_id=8901,
        goods_name="快手点赞",
        display_name="快手点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price="0.01",
        goods_min_num=10,
        goods_max_num=1000,
        raw_params=[],
        field_mapping={},
    )
    m_cmt = YunyekaGoodsMapping(
        goods_id=8902,
        goods_name="快手文评",
        display_name="快手文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=0,
        goods_price="0.5",
        goods_min_num=1,
        goods_max_num=100,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments", "separator": "#"}},
    )
    db_session.add_all(mats + [grp, m_like, m_cmt])
    db_session.flush()
    db_session.add_all(
        [CommentItem(group_id=grp.id, package_type="crude", content=f"并发评论{i}") for i in range(1, 7)]
    )
    db_session.commit()

    lock = threading.Lock()
    like_fetches: dict[str, int] = {}
    yk_seq = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "v.kuaishou.com/conc" in url:
            with lock:
                like_fetches[url] = like_fetches.get(url, 0) + 1
            idx = url[-1]
            return httpx.Response(200, text=f'<html>"likeCount":{int(idx) * 100}</html>')
        if "9879852.top/api/order/" in url:
            with lock:
                yk_seq["n"] += 1
                oid = f"YK_CONC_{yk_seq['n']}"
            return httpx.Response(200, json={"status": 1, "id": oid, "message": "ok"})
        return httpx.Response(404)

    orig_client = httpx.Client
    monkeypatch.setattr(
        "app.services.packaging.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(handler)}),
    )
    monkeypatch.setattr(
        "app.services.yunyeka.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(handler)}),
    )

    specs = []
    for m in mats:
        specs.append(
            {
                "material_id": m.id,
                "photo_id": m.photo_id,
                "package_type": "crude",
                "packaging_kind": "like",
                "order_num": 20,
                "yunyeka_goods_id": 8901,
                "explicit_packaging_kind": True,
                "auto_tag": False,
                "user_id": op_uid,
            }
        )
        specs.append(
            {
                "material_id": m.id,
                "photo_id": m.photo_id,
                "package_type": "crude",
                "packaging_kind": "text_comment",
                "group_id": grp.id,
                "comment_count": 2,
                "yunyeka_goods_id": 8902,
                "explicit_packaging_kind": True,
                "auto_tag": False,
                "user_id": op_uid,
            }
        )

    outcomes = create_packaging_orders_concurrent(db_session, specs)
    assert len(outcomes) == 6
    assert all(ord_obj is not None and err is None and ord_obj.status == "processing" for ord_obj, err in outcomes)

    # Each unique short_url was fetched only once
    assert len(like_fetches) == 3
    assert all(cnt == 1 for cnt in like_fetches.values())

    # Like orders got their exact baseline
    like_orders = [o for o, _ in outcomes if o is not None and o.packaging_kind == "like"]
    assert [(o.photo_id, o.order_start_num, o.order_end_num) for o in like_orders] == [
        ("p_conc_1", 100, 100),
        ("p_conc_2", 200, 200),
        ("p_conc_3", 300, 300),
    ]



def test_yunyeka_timeout_friendly_error_message() -> None:
    from app.services import yunyeka as yunyeka_svc

    err_timeout = httpx.ReadTimeout("The read operation timed out")
    assert yunyeka_svc.format_yunyeka_error(err_timeout) == yunyeka_svc.YUNYEKA_TIMEOUT_FRIENDLY_MSG
    assert yunyeka_svc.format_yunyeka_error(RuntimeError("The read operation timed out")) == yunyeka_svc.YUNYEKA_TIMEOUT_FRIENDLY_MSG
    assert yunyeka_svc.format_yunyeka_error(RuntimeError("余额不足")) == "余额不足"


def test_retry_failed_comment_order_match_only_comments_no_reordering(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    monkeypatch,
) -> None:
    from app.models.auth import Brand

    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None

    mat = Material(
        photo_id="520999000111222333",
        photo_name="重试测试素材",
        short_url="https://v.kuaishou.com/RetryTest",
        brand_id=brand.id,
        advertiser_id="88001",
    )
    db_session.add(mat)
    db_session.flush()

    like_failed = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        packaging_kind="like",
        comment_count=0,
        customer_sn="pkg_like_failed_1",
        order_num=50,
        status="failed",
        error_message="嗨创下单响应超时",
        brand_id=brand.id,
    )
    cmt_failed = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        packaging_kind="text_comment",
        comment_count=2,
        comments_snapshot=[
            {"id": 1, "content": "真的不晕妆吗", "reply_content": "亲亲防水防汗不晕妆的哦"},
            {"id": 2, "content": "新手能刷好吗", "reply_content": ""},
        ],
        customer_sn="pkg_cmt_failed_1",
        order_num=2,
        status="failed",
        error_message="The read operation timed out",
        brand_id=brand.id,
        auto_reply_enabled=True,
    )
    db_session.add_all([like_failed, cmt_failed])
    db_session.commit()

    # 1. Like failed order MUST be rejected (only comment orders support retry)
    like_res = client.post(
        f"/api/v1/packaging/orders/{like_failed.id}/retry-match",
        headers=super_admin_headers,
    )
    assert like_res.status_code == 400
    assert "仅评论类失败订单" in like_res.json()["detail"]

    # Ensure Yunyeka ordering is NEVER invoked
    monkeypatch.setattr(
        "app.services.yunyeka.create_order_with_credentials",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Must not reorder Yunyeka")),
    )
    monkeypatch.setattr(
        "app.services.yunyeka.create_order_with_failover",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Must not reorder Yunyeka")),
    )

    remote_state = {"comments": []}
    replied_calls: list[dict[str, Any]] = []

    monkeypatch.setattr(
        "app.services.kuaishou_comment_reply.fetch_photo_comments",
        lambda *a, **kw: (list(remote_state["comments"]), "openapi"),
    )

    def fake_reply(db, **kwargs):
        replied_calls.append(kwargs)
        return True, None, False

    monkeypatch.setattr(
        "app.services.kuaishou_comment_reply.send_photo_comment_reply",
        fake_reply,
    )
    monkeypatch.setattr(
        "app.services.packaging.run_async_tag_material_by_id",
        lambda *a, **kw: None,
    )

    # 2. First retry when Kuaishou has 0 matching comments -> stays failed
    miss_res = client.post(
        f"/api/v1/packaging/orders/{cmt_failed.id}/retry-match",
        headers=super_admin_headers,
    )
    assert miss_res.status_code == 200, miss_res.text
    miss_body = miss_res.json()
    assert miss_body["recovered"] is False
    assert miss_body["matched_count"] == 0
    assert miss_body["order"]["status"] == "failed"

    # 3. Second retry after comments land on Kuaishou -> recovers, completes & replies
    remote_state["comments"] = [
        {
            "comment_id": "ks_c_1",
            "content": "真的不晕妆吗",
            "author_id": "u_101",
            "is_hidden": False,
        },
        {
            "comment_id": "ks_c_2",
            "content": "新手能刷好吗",
            "author_id": "u_102",
            "is_hidden": False,
        },
    ]
    hit_res = client.post(
        f"/api/v1/packaging/orders/{cmt_failed.id}/retry-match",
        headers=super_admin_headers,
    )
    assert hit_res.status_code == 200, hit_res.text
    hit_body = hit_res.json()
    assert hit_body["recovered"] is True
    assert hit_body["matched_count"] == 2
    assert hit_body["order"]["status"] == "processing"
    assert hit_body["order"]["error_message"] is None
    # BackgroundTasks executes async reply right after returning response
    db_session.refresh(cmt_failed)
    assert cmt_failed.status == "completed"
    assert len(replied_calls) == 1
    assert replied_calls[0]["comment_id"] == "ks_c_1"


def test_fetch_comments_and_retry_fallback_to_sibling_advertiser(
    db_session: Session,
    monkeypatch,
) -> None:
    from app.models.auth import Brand
    from app.models.system import KuaishouOAuthAccount, SystemConfig
    from app.services.packaging import retry_failed_comment_order_match

    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None

    acc = KuaishouOAuthAccount(
        account_name="多户回退测试",
        brand_id=brand.id,
        encrypted_access_token=encrypt_str("tok_enc"),
        encrypted_refresh_token=encrypt_str("ref_enc"),
        primary_advertiser_id="11111",
        advertiser_ids=["11111", "22222"],
        status="valid",
    )
    db_session.add(acc)
    db_session.flush()

    mat = Material(
        photo_id="520888777666555",
        photo_name="多户回退素材",
        short_url="https://v.kuaishou.com/SibAdv",
        brand_id=brand.id,
        oauth_account_id=acc.id,
        advertiser_id="11111",
    )
    db_session.add(mat)
    db_session.flush()

    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        packaging_kind="text_comment",
        comment_count=2,
        comments_snapshot=[
            {"id": 1, "content": "防水防汗吗", "reply_content": "防水防汗一整天"},
            {"id": 2, "content": "油皮能用吗", "reply_content": ""},
        ],
        customer_sn="pkg_sib_adv_1",
        order_num=2,
        status="failed",
        error_message="嗨创下单响应超时",
        brand_id=brand.id,
        auto_reply_enabled=True,
    )
    db_session.add(order)
    db_session.add(SystemConfig(key="kuaishou_comment_reply_channel", value="openapi"))
    db_session.commit()

    monkeypatch.setattr(
        "app.services.kuaishou_comment_reply.get_valid_access_token_for_brand",
        lambda db, **kwargs: ("tok_sib_test", acc),
    )

    queried_advs: list[int] = []
    sent_replies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        payload = json.loads(req.content.decode("utf-8"))
        if "comment/list" in url:
            adv_id = int(payload["advertiser_id"])
            queried_advs.append(adv_id)
            if adv_id == 11111:
                return httpx.Response(
                    200,
                    json={"code": 0, "message": "OK", "data": {"total_count": 0, "comment_detail_view_list": []}},
                )
            if adv_id == 22222:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "message": "OK",
                        "data": {
                            "total_count": 2,
                            "comment_detail_view_list": [
                                {
                                    "comment_id": "2001",
                                    "comment_content": "防水防汗吗",
                                    "comment_author_id": "501",
                                    "photo_author_id": "601",
                                    "shield_status": 1,
                                    "shield_type": 0,
                                },
                                {
                                    "comment_id": "2002",
                                    "comment_content": "油皮能用吗",
                                    "comment_author_id": "502",
                                    "photo_author_id": "601",
                                    "shield_status": 1,
                                    "shield_type": 0,
                                },
                            ],
                        },
                    },
                )
        if "comment/reply" in url:
            sent_replies.append(payload)
            first = (payload.get("reply_comment_view_list") or [{}])[0]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "OK",
                    "data": {
                        "error_msg": "",
                        "reply_result_view_list": [
                            {
                                "reply_to_comment_id": first.get("reply_to_comment_id"),
                                "reply_result": 1,
                                "reply_generate_comment_id": 999111,
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        recovered, matched, msg = retry_failed_comment_order_match(
            db_session, order, http_client=hc
        )

    assert recovered is True, msg
    assert matched == 2
    assert queried_advs == [11111, 22222]
    assert len(sent_replies) == 1
    assert sent_replies[0]["advertiser_id"] == 22222
    db_session.refresh(mat)
    db_session.refresh(order)
    assert mat.advertiser_id == "22222"
    assert order.status == "completed"
    assert order.error_message is None


def test_kuaishou_report_multi_advertiser_standard_and_storewide_merge(
    db_session: Session,
    default_brand_id: int,
) -> None:
    from app.services.kuaishou_report import clear_report_cache, fetch_account_photo_metrics

    clear_report_cache()
    acc = KuaishouOAuthAccount(
        account_name="多户报表测试",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_rep_multi"),
        encrypted_refresh_token=encrypt_str("ref_rep_multi"),
        primary_advertiser_id="88001",
        advertiser_ids=["88001", "88002"],
        status="valid",
    )
    db_session.add(acc)
    db_session.commit()
    db_session.refresh(acc)

    std_col_retry_seen = {"retried": False}
    sw_500000_retry_seen = {"count": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        body = json.loads(req.content.decode("utf-8"))
        adv_id = str(body.get("advertiser_id"))

        if "materialReport" in url:
            assert (body.get("time_condition") or {}).get("group_type") == 3
            if adv_id == "88001" and len(body.get("select_column") or []) > 10:
                std_col_retry_seen["retried"] = True
                return httpx.Response(
                    200,
                    json={"code": 400003, "message": "select_column 存在不支持该指标的列"},
                )
            if adv_id == "88001":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "total_count": 1,
                            "detail": [
                                {
                                    "photo_id_str": "p_rep_1",
                                    "cost_total": 100000.0,
                                    "t0_gmv": 250000.0,
                                    "t0_order_cnt": 5,
                                    "ad_show": 1000,
                                    "actionbar_click": 50,
                                }
                            ],
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "total_count": 1,
                        "detail": [
                            {
                                "photo_id": "p_rep_1",
                                "cost_total": 50000.0,
                                "gmv": 150000.0,
                                "paied_order": 3,
                                "ad_show": 1000,
                                "photo_click": 30,
                            }
                        ],
                    },
                },
            )

        if "storewideReport" in url:
            qv = int(body.get("query_version"))
            if adv_id == "88002":
                return httpx.Response(
                    200,
                    json={"code": 410001, "message": "当前账户未开通全站推广功能"},
                )
            if qv == 4:
                sw_500000_retry_seen["count"] += 1
                if sw_500000_retry_seen["count"] == 1:
                    return httpx.Response(
                        200,
                        json={"code": 500000, "message": "系统错误"},
                    )
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "total_count": 1,
                            "detail": [
                                {
                                    "photo_id": "p_rep_1",
                                    "cost_total": 50000.0,
                                    "t0_gmv": 200000.0,
                                    "t0_order_cnt": 4,
                                    "show_cnt": 500,
                                    "item_entrance_clk_cnt": 20,
                                }
                            ],
                        },
                    },
                )
            if qv == 5:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "total_count": 1,
                            "detail": [
                                {
                                    "photo_id": "p_rep_2",
                                    "cost_total": 40000.0,
                                    "t0_gmv": 80000.0,
                                    "t0_order_cnt": 2,
                                    "show_cnt": 1000,
                                }
                            ],
                        },
                    },
                )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        res = fetch_account_photo_metrics(
            db_session,
            acc.id,
            metric_date_mode="recent_7d",
            http_client=hc,
        )

    assert std_col_retry_seen["retried"] is True
    assert sw_500000_retry_seen["count"] == 2
    assert res["errors"] == []
    assert any("88002" in w and "全站" in w for w in res["warnings"])
    assert res["advertiser_count"] == 2

    m1 = res["metrics_by_photo_id"]["p_rep_1"]
    assert m1["cost_total"] == 200.0
    assert m1["gmv"] == 600.0
    assert m1["order_count"] == 12
    assert m1["impressions"] == 2500
    assert m1["clicks"] == 100
    assert m1["roi"] == 3.0
    assert m1["ctr"] == 4.0
    assert m1["cvr"] == 12.0
    assert m1["cpm"] == 80.0
    assert m1["sources"] == ["standard", "storewide_product"]

    m2 = res["metrics_by_photo_id"]["p_rep_2"]
    assert m2["cost_total"] == 40.0
    assert m2["gmv"] == 80.0
    assert m2["roi"] == 2.0
    assert m2["sources"] == ["storewide_live"]


def test_auto_packaging_metric_filters_sorting_strict_risk_control_and_ledger_sync(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acc = KuaishouOAuthAccount(
        account_name="指标筛选金牛户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_metric"),
        encrypted_refresh_token=encrypt_str("ref_metric"),
        primary_advertiser_id="99001",
        advertiser_ids=["99001"],
        status="valid",
    )
    grp = CommentGroup(name="指标筛选分组", package_type="crude", brand_id=default_brand_id)
    goods_like = YunyekaGoodsMapping(
        goods_id=9601,
        goods_name="指标点赞",
        display_name="指标点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price=Decimal("0.05"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=10,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    db_session.add_all([acc, grp, goods_like])
    db_session.commit()

    # 1. Validation: min > max must fail with 422
    r_bad = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "非法区间",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "metric_date_mode": "recent_3d",
            "metric_filters": {"cost_total": {"min": 500, "max": 100}},
            "modes_config": [{"yunyeka_goods_id": 9601, "packaging_kind": "like", "order_num": 10}],
        },
    )
    assert r_bad.status_code == 422

    # 1b. Date bounds validation: recent_days > 30 -> 422; fixed_range > 31 days -> 400
    r_bad_days = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "超30天",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "date_mode": "recent_days",
            "recent_days": 31,
            "modes_config": [{"yunyeka_goods_id": 9601, "packaging_kind": "like", "order_num": 10}],
        },
    )
    assert r_bad_days.status_code == 422

    r_bad_range = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "超31天范围",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "date_mode": "fixed_range",
            "fixed_start_date": "2026-10-01",
            "fixed_end_date": "2026-11-15",
            "modes_config": [{"yunyeka_goods_id": 9601, "packaging_kind": "like", "order_num": 10}],
        },
    )
    assert r_bad_range.status_code == 400

    # 2. Valid rule with exposed cost filter + folded GMV/ROI filters + roi_desc sort
    r_create = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "高ROI起量自动包装",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "include_keywords": ["爆款"],
            "metric_date_mode": "recent_3d",
            "metric_filters": {
                "cost_total": {"min": 100},
                "gmv": {"min": 200},
                "roi": {"min": 1.5, "max": 10},
            },
            "metric_sort_by": "roi_desc",
            "modes_config": [{"yunyeka_goods_id": 9601, "packaging_kind": "like", "order_num": 10}],
            "max_materials_per_run": 1,
            "max_materials_per_day": 10,
            "min_balance_guard": "10.00",
        },
    )
    assert r_create.status_code == 201, r_create.text
    rule_id = r_create.json()["id"]
    assert r_create.json()["metric_date_mode"] == "recent_3d"
    assert r_create.json()["metric_sort_by"] == "roi_desc"
    assert r_create.json()["metric_filters"]["cost_total"]["min"] == 100.0

    import time as _time
    now_ms = int(_time.time() * 1000)
    old_ms = now_ms - 20 * 86400 * 1000
    browse_called = {"n": 0}

    def fake_browse_should_not_run(db, **kwargs):
        browse_called["n"] += 1
        return {"items": [], "total": 0}

    def fake_fetch_photo_metadata(db, pids, **kwargs):
        db_map = {
            "p_hit_a": {"photo_name": "爆款-高消耗中等ROI", "photo_tag": [], "advertiser_id": "99001", "create_time": now_ms - 1000},
            "p_hit_b": {"photo_name": "爆款-中消耗最高ROI", "photo_tag": [], "advertiser_id": "99001", "create_time": now_ms - 500},
            "p_tagged": {"photo_name": "爆款-已打标", "photo_tag": ["已包装"], "advertiser_id": "99001", "create_time": now_ms - 300},
            "p_too_old": {"photo_name": "爆款-老素材", "photo_tag": [], "advertiser_id": "99001", "create_time": old_ms},
        }
        return {pid: db_map[pid] for pid in pids if pid in db_map}

    report_state = {"fail": False}

    def fake_metrics(db, oauth_account_id, **kwargs):
        if report_state["fail"]:
            return {
                "metrics_by_photo_id": {},
                "start_date": "2026-12-14",
                "end_date": "2026-12-16",
                "warnings": [],
                "errors": ["HTTP 503 报表服务异常"],
            }
        return {
            "metrics_by_photo_id": {
                "p_low_cost": {"photo_name": "爆款-低消耗", "cost_total": 50.0, "gmv": 250.0, "roi": 5.0, "order_count": 3, "impressions": 1000, "clicks": 30, "ctr": 3.0, "cvr": 10.0, "cpm": 50.0, "metric_date_mode": "recent_3d", "start_date": "2026-12-14", "end_date": "2026-12-16", "sources": ["standard"]},
                "p_hit_a": {"photo_name": "爆款-高消耗中等ROI", "cost_total": 1000.0, "gmv": 2000.0, "roi": 2.0, "order_count": 20, "impressions": 10000, "clicks": 300, "ctr": 3.0, "cvr": 6.67, "cpm": 100.0, "metric_date_mode": "recent_3d", "start_date": "2026-12-14", "end_date": "2026-12-16", "sources": ["standard", "storewide_product"]},
                "p_hit_b": {"photo_name": "爆款-中消耗最高ROI", "cost_total": 300.0, "gmv": 1200.0, "roi": 4.0, "order_count": 12, "impressions": 4000, "clicks": 160, "ctr": 4.0, "cvr": 7.5, "cpm": 75.0, "metric_date_mode": "recent_3d", "start_date": "2026-12-14", "end_date": "2026-12-16", "sources": ["standard"]},
                "p_tagged": {"photo_name": "爆款-已打标", "cost_total": 400.0, "gmv": 1800.0, "roi": 4.5, "order_count": 15, "impressions": 5000, "clicks": 200, "ctr": 4.0, "cvr": 7.5, "cpm": 80.0, "metric_date_mode": "recent_3d", "start_date": "2026-12-14", "end_date": "2026-12-16", "sources": ["standard"]},
                "p_too_old": {"photo_name": "爆款-老素材", "cost_total": 500.0, "gmv": 2500.0, "roi": 5.0, "order_count": 25, "impressions": 6000, "clicks": 240, "ctr": 4.0, "cvr": 10.4, "cpm": 83.3, "metric_date_mode": "recent_3d", "start_date": "2026-12-14", "end_date": "2026-12-16", "sources": ["standard"]},
            },
            "start_date": "2026-12-14",
            "end_date": "2026-12-16",
            "warnings": ["广告主 99001 未开通全站"],
            "errors": [],
        }

    monkeypatch.setattr("app.services.auto_packaging.browse_esp_video_library", fake_browse_should_not_run)
    monkeypatch.setattr("app.services.auto_packaging.fetch_photo_metadata", fake_fetch_photo_metadata)
    monkeypatch.setattr("app.services.auto_packaging.fetch_account_photo_metrics", fake_metrics)
    monkeypatch.setattr(
        "app.services.auto_packaging.yunyeka_svc.get_user_info",
        lambda db, **kwargs: {"userBalance": "200.00"},
    )

    # 3. Dry run (Mode A): skips browse_esp_video_library, filters out low_cost, tagged & old, sorts p_hit_b before p_hit_a
    r_dry = client.post(f"/api/v1/automation/rules/{rule_id}/dry-run", headers=operator_headers)
    assert r_dry.status_code == 200, r_dry.text
    dry = r_dry.json()
    assert browse_called["n"] == 0
    assert dry["skipped_packaged_count"] == 1
    assert dry["matched_count"] == 2
    assert [it["photo_id"] for it in dry["items"]] == ["p_hit_b", "p_hit_a"]
    assert dry["items"][0]["metrics"]["roi"] == 4.0
    assert dry["metric_start_date"] == "2026-12-14"
    assert len(dry["warnings"]) == 1

    # 4. Strict risk control: when report fails & metric_filters is active -> abort run, 0 orders, status=failed
    report_state["fail"] = True
    rule_obj = db_session.get(AutoPackagingRule, rule_id)
    assert rule_obj is not None
    aborted_run = execute_auto_rule(db_session, rule_obj, trigger_type="manual")
    assert aborted_run.status == "failed"
    assert aborted_run.ordered_material_count == 0
    assert aborted_run.created_order_count == 0
    assert "严格风控" in (aborted_run.error_message or "")

    # 5. Normal run-now: orders p_hit_b (cap=1, highest ROI), persists metrics_snapshot onto Material
    report_state["fail"] = False

    def fake_batch_lookup(db, pids, **kwargs):
        mats = []
        op_uid = db_session.scalar(select(User.id).where(User.username == "operator_test"))
        for pid in pids:
            m = Material(
                photo_id=pid,
                photo_name=f"素材_{pid}",
                short_url=f"https://v.kuaishou.com/{pid}",
                advertiser_id="99001",
                brand_id=default_brand_id,
                created_by=op_uid,
            )
            db.add(m)
            mats.append(m)
        db.commit()
        for m in mats:
            db.refresh(m)
        return {"items": mats, "total": len(mats), "cached_count": 0, "fetched_count": len(mats), "errors": {}}

    monkeypatch.setattr("app.services.auto_packaging.batch_lookup_materials", fake_batch_lookup)
    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        lambda db, **kwargs: ({"yunyeka_order_id": "Y_METRIC_1"}, None),
    )
    monkeypatch.setattr("app.services.auto_packaging.run_async_tag_material_by_id", lambda mid: None)

    run_out = execute_auto_rule(
        db_session, rule_obj, trigger_type="manual", async_queue=False, sleep_fn=lambda _: None
    )
    assert run_out.status == "success"
    assert run_out.ordered_material_count == 2
    assert run_out.details[0]["photo_id"] == "p_hit_b"
    assert run_out.details[0]["metrics"]["roi"] == 4.0

    # Verify Material ledger API returns persisted metrics_snapshot & metrics_updated_at
    r_mats = client.get(
        "/api/v1/materials",
        headers=operator_headers,
        params={"photo_id": "p_hit_b"},
    )
    assert r_mats.status_code == 200
    mat_item = r_mats.json()["items"][0]
    assert mat_item["metrics_snapshot"] is not None
    assert mat_item["metrics_snapshot"]["cost_total"] == 300.0
    assert mat_item["metrics_snapshot"]["gmv"] == 1200.0
    assert mat_item["metrics_snapshot"]["roi"] == 4.0
    assert mat_item["metrics_updated_at"] is not None


def test_mode_b_keyword_pushdown_and_untruncated_pagination(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    acc = KuaishouOAuthAccount(
        account_name="ModeB翻页测试",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_mode_b"),
        encrypted_refresh_token=encrypt_str("ref_mode_b"),
        primary_advertiser_id="99111",
        advertiser_ids=["99111"],
        status="valid",
    )
    goods_like = YunyekaGoodsMapping(
        goods_id=9602,
        goods_name="ModeB点赞",
        display_name="ModeB点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price=Decimal("0.05"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=10,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    db_session.add_all([acc, goods_like])
    db_session.commit()

    r_create = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "纯关键词全量翻页规则",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "include_keywords": ["小蛮腰"],
            "recent_days": 30,
            "metric_filters": {},
            "modes_config": [{"yunyeka_goods_id": 9602, "packaging_kind": "like", "order_num": 10}],
        },
    )
    assert r_create.status_code == 201, r_create.text
    rule_id = r_create.json()["id"]

    seen_query_values: list[str | None] = []

    def fake_browse_12_pages(db, **kwargs):
        seen_query_values.append(kwargs.get("query_value"))
        page_num = int(kwargs.get("page_num") or 1)
        start_idx = (page_num - 1) * 50
        count = 50 if page_num < 12 else 10
        items = [
            {
                "photo_id": f"p_b_{start_idx + i}",
                "photo_name": f"小蛮腰素材_{start_idx + i}",
                "photo_tag": [],
                "advertiser_id": "99111",
            }
            for i in range(count)
        ]
        return {"items": items, "total": 560}

    monkeypatch.setattr("app.services.auto_packaging.browse_esp_video_library", fake_browse_12_pages)
    monkeypatch.setattr(
        "app.services.auto_packaging.fetch_account_photo_metrics",
        lambda db, acc_id, **kwargs: {
            "metrics_by_photo_id": {},
            "start_date": "2026-12-10",
            "end_date": "2026-12-16",
            "warnings": [],
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.yunyeka_svc.get_user_info",
        lambda db, **kwargs: {"userBalance": "100.00"},
    )

    r_dry = client.post(f"/api/v1/automation/rules/{rule_id}/dry-run", headers=operator_headers)
    assert r_dry.status_code == 200, r_dry.text
    dry = r_dry.json()
    assert dry["scanned_count"] == 560
    assert dry["matched_count"] == 560
    assert all(qv == "小蛮腰" for qv in seen_query_values)
    assert len(seen_query_values) == 12


def test_play_rates_aggregation_interval_floor_and_queue_balance_resume(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.packaging import AutoPackagingQueueItem
    from app.services.auto_packaging import (
        check_and_resume_paused_queue,
        execute_auto_rule,
        process_auto_packaging_queue,
    )
    from app.services.kuaishou_report import _accumulate_row, match_metric_filters

    # 1. Verify play_3s_rate / play_5s_rate / play_end_rate weighted merge (with ratio fallback)
    buckets: dict[str, dict] = {}
    # Standard report row: counts=0, ratios provided
    _accumulate_row(
        buckets,
        {
            "photo_id_str": "p_rate_1",
            "cost_total": 10000,
            "gmv": 30000,
            "ad_show": 1000,
            "played_three_seconds": 0,
            "play3s_ratio": 0.6,
            "play5s_ratio": 0.4,
            "play_end_ratio": 0.1,
        },
        source_tag="standard",
        divisor=1000.0,
    )
    # Storewide row: explicit counts provided
    _accumulate_row(
        buckets,
        {
            "photo_id_str": "p_rate_1",
            "cost_total": 10000,
            "t0_gmv": 20000,
            "show_cnt": 1000,
            "played_three_seconds": 400,
            "played_five_seconds": 200,
            "played_end": 100,
        },
        source_tag="storewide_product",
        divisor=1000.0,
    )
    b = buckets["p_rate_1"]
    p3 = round((b["played_3s"] / b["impressions"]) * 100.0, 2)
    p5 = round((b["played_5s"] / b["impressions"]) * 100.0, 2)
    pe = round((b["played_end"] / b["impressions"]) * 100.0, 2)
    assert p3 == 50.0  # (600 + 400) / 2000
    assert p5 == 30.0  # (400 + 200) / 2000
    assert pe == 10.0  # (100 + 100) / 2000
    assert match_metric_filters(
        {"play_3s_rate": p3, "play_5s_rate": p5, "play_end_rate": pe},
        {"play_3s_rate": {"min": 45}, "play_end_rate": {"min": 8, "max": 15}},
    )

    # 2. Verify interval_minutes < 30 is rejected (422)
    acc = KuaishouOAuthAccount(
        account_name="队列余额测试户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_q"),
        encrypted_refresh_token=encrypt_str("ref_q"),
        primary_advertiser_id="99222",
        advertiser_ids=["99222"],
        status="valid",
    )
    goods = YunyekaGoodsMapping(
        goods_id=9701,
        goods_name="队列点赞",
        display_name="队列点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price=Decimal("1.00"),
        goods_min_num=5,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    fg = FeishuNotificationGroup(name="队列余额告警群", is_active=True)
    db_session.add_all([acc, goods, fg])
    db_session.commit()

    r_bad_int = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "间隔过短规则",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "interval_minutes": 29,
            "modes_config": [{"yunyeka_goods_id": 9701, "packaging_kind": "like", "order_num": 5}],
        },
    )
    assert r_bad_int.status_code == 422

    # 3. Create valid rule, enable it, enqueue 2 orders (¥5.00 each), start with balance ¥6.00
    r_ok = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "队列续单规则",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "interval_minutes": 30,
            "modes_config": [{"yunyeka_goods_id": 9701, "packaging_kind": "like", "order_num": 5}],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    rule_id = r_ok.json()["id"]
    client.patch(
        f"/api/v1/automation/rules/{rule_id}/toggle",
        headers=operator_headers,
        json={"enabled": True},
    )

    db_session.add_all(
        [
            SystemConfig(key="yunyeka_balance_alert_enabled", value=True),
            SystemConfig(key="yunyeka_balance_alert_threshold", value="2.00"),
            SystemConfig(key="yunyeka_balance_alert_feishu_group_ids", value=[fg.id]),
        ]
    )
    db_session.commit()

    bal_state = {"val": "6.00"}
    feishu_calls: list[dict] = []

    monkeypatch.setattr(
        "app.services.auto_packaging.browse_esp_video_library",
        lambda db, **kwargs: {
            "items": [
                {"photo_id": "p_q_1", "photo_name": "队列1", "photo_tag": [], "advertiser_id": "99222"},
                {"photo_id": "p_q_2", "photo_name": "队列2", "photo_tag": [], "advertiser_id": "99222"},
            ],
            "total": 2,
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.fetch_account_photo_metrics",
        lambda db, acc_id, **kwargs: {
            "metrics_by_photo_id": {},
            "start_date": "2026-12-10",
            "end_date": "2026-12-16",
            "warnings": [],
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.yunyeka_svc.get_user_info",
        lambda db, **kwargs: {"userBalance": bal_state["val"]},
    )

    def fake_lookup(db, pids, **kwargs):
        mats = []
        op_uid = db_session.scalar(select(User.id).where(User.username == "operator_test"))
        for pid in pids:
            m = Material(
                photo_id=pid,
                photo_name=f"素材_{pid}",
                short_url=f"https://v.kuaishou.com/{pid}",
                advertiser_id="99222",
                brand_id=default_brand_id,
                created_by=op_uid,
            )
            db.add(m)
            mats.append(m)
        db.commit()
        for m in mats:
            db.refresh(m)
        return {"items": mats, "total": len(mats), "cached_count": 0, "fetched_count": len(mats), "errors": {}}

    def fake_place(db, **kwargs):
        # Deduct ¥5.00 per order
        bal_state["val"] = f"{float(bal_state['val']) - 5.0:.2f}"
        return ({"yunyeka_order_id": f"Y_Q_{bal_state['val']}"}, None)

    monkeypatch.setattr("app.services.auto_packaging.batch_lookup_materials", fake_lookup)
    monkeypatch.setattr("app.services.packaging.yunyeka_svc.create_order_with_failover", fake_place)
    monkeypatch.setattr("app.services.auto_packaging.run_async_tag_material_by_id", lambda mid: None)
    monkeypatch.setattr(
        "app.services.auto_packaging.send_group_text_notification",
        lambda db, gid, **kwargs: feishu_calls.append({"gid": gid, **kwargs}) or [],
    )

    rule_obj = db_session.get(AutoPackagingRule, rule_id)
    assert rule_obj is not None
    run_1 = execute_auto_rule(
        db_session, rule_obj, trigger_type="manual", async_queue=False, sleep_fn=lambda _: None
    )
    # 1st order succeeded (balance dropped 6 -> 1), 2nd paused for balance (< ¥5)
    assert run_1.status == "paused_balance"
    assert run_1.created_order_count == 1
    assert len(feishu_calls) == 1

    paused_rows = list(
        db_session.scalars(
            select(AutoPackagingQueueItem).where(
                AutoPackagingQueueItem.rule_id == rule_id,
                AutoPackagingQueueItem.status == "paused_balance",
            )
        ).all()
    )
    assert len(paused_rows) == 1

    # Balance topped up to ¥20.00 -> check_and_resume_paused_queue + process_auto_packaging_queue finishes it
    bal_state["val"] = "20.00"
    res_resume = check_and_resume_paused_queue(db_session, trigger_worker=False)
    assert res_resume["resumed"] == 1
    res_q = process_auto_packaging_queue(db_session, sleep_fn=lambda _: None)
    assert res_q["succeeded"] == 1

    db_session.refresh(run_1)
    assert run_1.status == "success"
    assert run_1.created_order_count == 2

    # 4. When global balance alert is OFF, insufficient balance still pauses queue but sends 0 Feishu alerts
    cfg_enabled = db_session.scalar(
        select(SystemConfig).where(SystemConfig.key == "yunyeka_balance_alert_enabled")
    )
    assert cfg_enabled is not None
    cfg_enabled.value = False
    db_session.commit()

    feishu_calls.clear()
    bal_state["val"] = "1.00"  # Below ¥5.00 item cost
    monkeypatch.setattr(
        "app.services.auto_packaging.browse_esp_video_library",
        lambda db, **kwargs: {
            "items": [{"photo_id": "p_q_3", "photo_name": "队列3", "photo_tag": [], "advertiser_id": "99222"}],
            "total": 1,
        },
    )
    run_2 = execute_auto_rule(
        db_session, rule_obj, trigger_type="manual", async_queue=False, sleep_fn=lambda _: None
    )
    assert run_2.status == "paused_balance"
    assert len(feishu_calls) == 0


def test_auto_packaging_rule_spu_binding_validation_and_material_backfill(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.auth import BrandSpu
    from app.services.auto_packaging import execute_auto_rule

    spu1 = BrandSpu(brand_id=default_brand_id, name="小蛮腰")
    spu2 = BrandSpu(brand_id=default_brand_id, name="杠铃")
    db_session.add_all([spu1, spu2])
    db_session.flush()

    acc = KuaishouOAuthAccount(
        account_name="SPU归属测试户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_spu"),
        encrypted_refresh_token=encrypt_str("ref_spu"),
        primary_advertiser_id="99333",
        advertiser_ids=["99333"],
        status="valid",
    )
    grp_spu1 = CommentGroup(
        name="小蛮腰专属分组", package_type="crude", brand_id=default_brand_id, spu_id=spu1.id
    )
    grp_spu2 = CommentGroup(
        name="杠铃专属分组", package_type="crude", brand_id=default_brand_id, spu_id=spu2.id
    )
    grp_brand = CommentGroup(
        name="品牌通用分组", package_type="crude", brand_id=default_brand_id, spu_id=None
    )
    goods_comment = YunyekaGoodsMapping(
        goods_id=9801,
        goods_name="SPU文评",
        display_name="SPU文评",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=0,
        goods_price=Decimal("0.20"),
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={
            "url": {"source": "short_url"},
            "txt": {"source": "comments", "separator": "\n"},
        },
    )
    db_session.add_all([acc, grp_spu1, grp_spu2, grp_brand, goods_comment])
    db_session.flush()
    db_session.add_all(
        [
            CommentItem(group_id=grp_spu1.id, package_type="crude", content="小蛮腰绝绝子"),
            CommentItem(group_id=grp_brand.id, package_type="crude", content="通用种草好评"),
        ]
    )
    db_session.commit()

    # 1. Selecting spu1 with grp_spu2 must be rejected (400)
    r_bad = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "跨商品错误分组",
            "brand_id": default_brand_id,
            "spu_id": spu1.id,
            "oauth_account_ids": [acc.id],
            "interval_minutes": 30,
            "modes_config": [
                {
                    "yunyeka_goods_id": 9801,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp_spu2.id, "count": 1}],
                }
            ],
        },
    )
    assert r_bad.status_code == 400

    # 2. Selecting spu1 with grp_spu1 + grp_brand succeeds and returns spu_name
    r_ok = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "小蛮腰SPU回填规则",
            "brand_id": default_brand_id,
            "spu_id": spu1.id,
            "oauth_account_ids": [acc.id],
            "interval_minutes": 30,
            "modes_config": [
                {
                    "yunyeka_goods_id": 9801,
                    "packaging_kind": "text_comment",
                    "group_allocations": [
                        {"group_id": grp_spu1.id, "count": 1},
                        {"group_id": grp_brand.id, "count": 1},
                    ],
                }
            ],
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    rule_data = r_ok.json()
    assert rule_data["spu_id"] == spu1.id
    assert rule_data["spu_name"] == "小蛮腰"

    # 3. Executing the rule propagates spu_id onto ingested Material records
    monkeypatch.setattr(
        "app.services.auto_packaging.browse_esp_video_library",
        lambda db, **kwargs: {
            "items": [{"photo_id": "p_spu_1", "photo_name": "小蛮腰-新品", "photo_tag": [], "advertiser_id": "99333"}],
            "total": 1,
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.fetch_account_photo_metrics",
        lambda db, acc_id, **kwargs: {
            "metrics_by_photo_id": {},
            "start_date": "2026-12-10",
            "end_date": "2026-12-16",
            "warnings": [],
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.yunyeka_svc.get_user_info",
        lambda db, **kwargs: {"userBalance": "100.00"},
    )
    monkeypatch.setattr(
        "app.services.packaging.fetch_photo_metadata",
        lambda db, pids, **kwargs: {
            "p_spu_1": {
                "photo_name": "小蛮腰-新品",
                "advertiser_id": "99333",
            }
        },
    )
    monkeypatch.setattr(
        "app.services.packaging.generate_share_short_url",
        lambda db, pid, **kwargs: ("https://v.kuaishou.com/spu1", "share"),
    )
    monkeypatch.setattr(
        "app.services.packaging.yunyeka_svc.create_order_with_failover",
        lambda db, **kwargs: ({"yunyeka_order_id": "Y_SPU_1"}, None),
    )
    monkeypatch.setattr("app.services.auto_packaging.run_async_tag_material_by_id", lambda mid: None)

    rule_obj = db_session.get(AutoPackagingRule, rule_data["id"])
    assert rule_obj is not None
    run_res = execute_auto_rule(
        db_session, rule_obj, trigger_type="manual", async_queue=False, sleep_fn=lambda _: None
    )
    assert run_res.status == "success"

    r_mats = client.get("/api/v1/materials", headers=operator_headers, params={"photo_id": "p_spu_1"})
    assert r_mats.status_code == 200
    mat_item = r_mats.json()["items"][0]
    assert mat_item["spu_id"] == spu1.id
    assert mat_item["spu_name"] == "小蛮腰"


def test_packaging_orders_order_source_filter_and_auto_rule_name(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
) -> None:
    op_uid = db_session.scalar(select(User.id).where(User.username == "operator_test"))
    rule = AutoPackagingRule(
        name="自动来源测试规则",
        brand_id=default_brand_id,
        oauth_account_ids=[],
        modes_config=[],
        created_by=op_uid,
    )
    mat_auto = Material(
        photo_id="p_src_auto",
        photo_name="自动下单素材",
        short_url="https://v.kuaishou.com/src_auto",
        brand_id=default_brand_id,
        created_by=op_uid,
    )
    mat_manual = Material(
        photo_id="p_src_manual",
        photo_name="手动下单素材",
        short_url="https://v.kuaishou.com/src_manual",
        brand_id=default_brand_id,
        created_by=op_uid,
    )
    db_session.add_all([rule, mat_auto, mat_manual])
    db_session.flush()

    ord_auto = PackagingOrder(
        material_id=mat_auto.id,
        photo_id="p_src_auto",
        short_url_snapshot="https://v.kuaishou.com/src_auto",
        package_type="crude",
        packaging_kind="like",
        comment_count=10,
        order_num=10,
        customer_sn="SN_SRC_AUTO",
        status="completed",
        brand_id=default_brand_id,
        auto_rule_id=rule.id,
        created_by=op_uid,
    )
    ord_manual = PackagingOrder(
        material_id=mat_manual.id,
        photo_id="p_src_manual",
        short_url_snapshot="https://v.kuaishou.com/src_manual",
        package_type="crude",
        packaging_kind="like",
        comment_count=10,
        order_num=10,
        customer_sn="SN_SRC_MANUAL",
        status="completed",
        brand_id=default_brand_id,
        auto_rule_id=None,
        created_by=op_uid,
    )
    db_session.add_all([ord_auto, ord_manual])
    db_session.commit()

    r_auto_grp = client.get(
        "/api/v1/packaging/orders/grouped",
        headers=operator_headers,
        params={"order_source": "auto"},
    )
    assert r_auto_grp.status_code == 200
    auto_items = r_auto_grp.json()["items"]
    assert len(auto_items) == 1
    assert auto_items[0]["photo_id"] == "p_src_auto"
    assert auto_items[0]["orders"][0]["auto_rule_id"] == rule.id
    assert auto_items[0]["orders"][0]["auto_rule_name"] == "自动来源测试规则"

    r_manual_grp = client.get(
        "/api/v1/packaging/orders/grouped",
        headers=operator_headers,
        params={"order_source": "manual"},
    )
    assert r_manual_grp.status_code == 200
    manual_items = r_manual_grp.json()["items"]
    assert len(manual_items) == 1
    assert manual_items[0]["photo_id"] == "p_src_manual"
    assert manual_items[0]["orders"][0]["auto_rule_id"] is None

    r_auto_flat = client.get(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        params={"order_source": "auto"},
    )
    assert r_auto_flat.status_code == 200
    assert len(r_auto_flat.json()["items"]) == 1
    assert r_auto_flat.json()["items"][0]["auto_rule_name"] == "自动来源测试规则"

    r_manual_flat = client.get(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        params={"order_source": "manual"},
    )
    assert r_manual_flat.status_code == 200
    assert len(r_manual_flat.json()["items"]) == 1
    assert r_manual_flat.json()["items"][0]["auto_rule_id"] is None


def test_auto_packaging_run_details_show_succeeded_and_failed_orders(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.auto_packaging import execute_auto_rule

    acc = KuaishouOAuthAccount(
        account_name="日志明细订单测试户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_det"),
        encrypted_refresh_token=encrypt_str("ref_det"),
        primary_advertiser_id="99444",
        advertiser_ids=["99444"],
        status="valid",
    )
    grp = CommentGroup(name="明细测试分组", package_type="crude", brand_id=default_brand_id)
    goods_like = YunyekaGoodsMapping(
        goods_id=9901,
        goods_name="明细点赞",
        display_name="明细点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=0,
        goods_price=Decimal("0.05"),
        goods_min_num=10,
        goods_max_num=100,
        goods_beishu=10,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}},
    )
    goods_comment = YunyekaGoodsMapping(
        goods_id=9902,
        goods_name="明细评论",
        display_name="明细评论",
        packaging_kind="text_comment",
        requires_comments=True,
        goods_type=0,
        goods_price=Decimal("0.20"),
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        raw_params=[],
        field_mapping={"url": {"source": "short_url"}, "txt": {"source": "comments", "separator": "\n"}},
    )
    db_session.add_all([acc, grp, goods_like, goods_comment])
    db_session.flush()
    db_session.add(CommentItem(group_id=grp.id, package_type="crude", content="测试评论1"))
    db_session.commit()

    r_rule = client.post(
        "/api/v1/automation/rules",
        headers=operator_headers,
        json={
            "name": "明细订单统计规则",
            "brand_id": default_brand_id,
            "oauth_account_ids": [acc.id],
            "interval_minutes": 30,
            "modes_config": [
                {"yunyeka_goods_id": 9901, "packaging_kind": "like", "order_num": 10},
                {
                    "yunyeka_goods_id": 9902,
                    "packaging_kind": "text_comment",
                    "group_allocations": [{"group_id": grp.id, "count": 1}],
                },
            ],
        },
    )
    assert r_rule.status_code == 201, r_rule.text
    rule_id = r_rule.json()["id"]

    monkeypatch.setattr(
        "app.services.auto_packaging.browse_esp_video_library",
        lambda db, **kwargs: {
            "items": [{"photo_id": "p_det_1", "photo_name": "明细素材1", "photo_tag": [], "advertiser_id": "99444"}],
            "total": 1,
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.fetch_account_photo_metrics",
        lambda db, acc_id, **kwargs: {
            "metrics_by_photo_id": {},
            "start_date": "2026-12-10",
            "end_date": "2026-12-16",
            "warnings": [],
            "errors": [],
        },
    )
    monkeypatch.setattr(
        "app.services.auto_packaging.yunyeka_svc.get_user_info",
        lambda db, **kwargs: {"userBalance": "100.00"},
    )
    monkeypatch.setattr(
        "app.services.packaging.fetch_photo_metadata",
        lambda db, pids, **kwargs: {"p_det_1": {"photo_name": "明细素材1", "advertiser_id": "99444"}},
    )
    monkeypatch.setattr(
        "app.services.packaging.generate_share_short_url",
        lambda db, pid, **kwargs: ("https://v.kuaishou.com/det1", "share"),
    )

    call_idx = {"n": 0}

    def fake_create_mixed(db, **kwargs):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return ({"yunyeka_order_id": "Y_DET_OK"}, None)
        raise RuntimeError("IP不在白名单中")

    monkeypatch.setattr("app.services.packaging.yunyeka_svc.create_order_with_failover", fake_create_mixed)
    monkeypatch.setattr("app.services.auto_packaging.run_async_tag_material_by_id", lambda mid: None)

    rule_obj = db_session.get(AutoPackagingRule, rule_id)
    assert rule_obj is not None
    run_res = execute_auto_rule(
        db_session, rule_obj, trigger_type="manual", async_queue=False, sleep_fn=lambda _: None
    )
    assert run_res.status == "partial"

    r_runs = client.get(f"/api/v1/automation/rules/{rule_id}/runs", headers=operator_headers)
    assert r_runs.status_code == 200
    run_item = r_runs.json()["items"][0]
    assert len(run_item["details"]) == 1
    det = run_item["details"][0]
    assert det["photo_id"] == "p_det_1"
    assert det["created_orders"] == 1
    assert det["failed_orders"] == 1
    assert len(det["orders"]) == 2
    assert det["orders"][0]["status"] == "succeeded"
    assert det["orders"][0]["packaging_order_id"] is not None
    assert det["orders"][1]["status"] == "failed"
    assert "IP不在白名单" in (det["orders"][1]["error"] or "")






