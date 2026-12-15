from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_json, encrypt_str
from app.core.security import create_access_token
from app.models.auth import User
from app.models.live import FeishuNotificationGroup
from app.models.packaging import CommentReplyItem, CommentReplyTask, Material, PackagingOrder
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount
from app.services import kuaishou_comment_reply as reply_svc
from app.services import packaging as pkg_svc


def test_sandbase_402_parallel_failover_marks_exhausted_and_skips(
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_bad = CredentialPoolItem(
        provider="sandbase",
        label="bad_key",
        encrypted_payload=encrypt_json({"api_key": "sk-bad-402"}),
        is_active=True,
        status="active",
        sort_order=0,
    )
    item_good = CredentialPoolItem(
        provider="sandbase",
        label="good_key",
        encrypted_payload=encrypt_json({"api_key": "sk-good-200"}),
        is_active=True,
        status="active",
        sort_order=1,
    )
    db_session.add_all([item_bad, item_good])
    db_session.commit()

    calls_by_key: dict[str, int] = {"sk-bad-402": 0, "sk-good-200": 0}

    def sb_handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        if "sk-bad-402" in auth:
            calls_by_key["sk-bad-402"] += 1
            return httpx.Response(402, json={"error": "API key spending limit exceeded"})
        calls_by_key["sk-good-200"] += 1
        pid = (request.read().decode("utf-8") or "")
        return httpx.Response(
            200,
            json={"shortUrl": f"https://v.kuaishou.com/ok{calls_by_key['sk-good-200']}"},
        )

    monkeypatch.setattr(
        pkg_svc,
        "create_sandbase_http_client",
        lambda proxy_url=None, timeout=20.0: httpx.Client(transport=httpx.MockTransport(sb_handler)),
    )
    res = pkg_svc.batch_lookup_materials(
        db_session,
        ["5200000000001", "5200000000002", "5200000000003"],
        brand_id=default_brand_id,
    )
    assert res["fetched_count"] == 3
    assert len(res["errors"]) == 0
    assert calls_by_key["sk-good-200"] == 3
    # Parallel batch shared failure should avoid hitting sk-bad-402 for every single item
    assert calls_by_key["sk-bad-402"] >= 1
    db_session.refresh(item_bad)
    assert item_bad.status == "exhausted"
    assert "402" in (item_bad.last_error or "")


def test_kuaishou_rate_limit_400001_does_not_mark_suspected_hidden(
    db_session: Session,
    default_brand_id: int,
) -> None:
    acc = KuaishouOAuthAccount(
        account_name="限流测试户",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_rl"),
        encrypted_refresh_token=encrypt_str("ref_rl"),
        primary_advertiser_id="11223344",
        advertiser_ids=["11223344", "55667788"],
        status="valid",
    )
    mat = Material(
        photo_id="5207005811211633673",
        photo_name="限流测试素材",
        short_url="https://v.kuaishou.com/rl1",
        advertiser_id="11223344",
        brand_id=default_brand_id,
    )
    db_session.add_all([acc, mat])
    db_session.flush()
    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        brand_id=default_brand_id,
        package_type="crude",
        packaging_kind="text_comment",
        yunyeka_goods_id=9501,
        short_url_snapshot="https://v.kuaishou.com/rl1",
        order_num=1,
        comment_count=1,
        customer_sn="SN_RL_TEST_001",
        status="processing",
        auto_reply_enabled=True,
    )
    db_session.add(order)
    db_session.flush()
    task = CommentReplyTask(
        order_id=order.id,
        material_id=mat.id,
        photo_id=mat.photo_id,
        advertiser_id="11223344",
        brand_id=default_brand_id,
        status="polling",
        total_count=1,
        poll_attempts=2,
        max_poll_attempts=7,
    )
    db_session.add(task)
    db_session.flush()
    item = CommentReplyItem(
        task_id=task.id,
        comment_content="测试评论",
        reply_content="测试回复",
        status="pending",
    )
    db_session.add(item)
    db_session.commit()

    seen_advs: list[int] = []

    def rl_handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        payload = _json.loads(request.read().decode("utf-8"))
        seen_advs.append(int(payload["advertiser_id"]))
        if int(payload["advertiser_id"]) == 55667788:
            return httpx.Response(
                200,
                json={"code": 400001, "message": "该请求触发 「单接口维度限流」 限流规则, 请稍后重试"},
            )
        return httpx.Response(
            200,
            json={"code": 0, "data": {"comment_detail_view_list": [], "total_count": 0}},
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(rl_handler))
    try:
        updated = reply_svc.process_reply_task_once(
            db_session,
            task,
            http_client=mock_client,
        )
    finally:
        mock_client.close()

    # Sibling hit 400001 -> must NOT increment poll_attempts and must NOT mark suspected_hidden
    assert seen_advs == [11223344, 55667788]
    assert updated.status == "polling"
    assert updated.poll_attempts == 2
    assert updated.next_poll_at is not None
    assert "限流" in (updated.last_error or "")
    db_session.refresh(item)
    assert item.status == "pending"


def test_orders_sync_current_page_and_sliding_jwt_refresh(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
) -> None:
    # 1. Orders sync with order_ids returns background_queued=True quickly
    r_sync = client.post(
        "/api/v1/packaging/orders/sync",
        headers=super_admin_headers,
        json={"order_ids": []},
    )
    assert r_sync.status_code == 200
    assert r_sync.json()["background_queued"] is True

    # 2. JWT with 2h remaining triggers X-Refreshed-Token header
    admin = db_session.query(User).filter(User.username == "admin").first()
    assert admin is not None
    short_token, _ = create_access_token(
        subject=admin.id,
        username=admin.username,
        roles=["super_admin"],
        expires_delta=timedelta(hours=2),
    )
    r_me = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {short_token}"},
    )
    assert r_me.status_code == 200
    assert "X-Refreshed-Token" in r_me.headers
    new_tok = r_me.headers["X-Refreshed-Token"]
    assert new_tok != short_token

    # Fresh 12h token should NOT trigger refresh
    r_me_2 = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {new_tok}"},
    )
    assert r_me_2.status_code == 200
    assert "X-Refreshed-Token" not in r_me_2.headers


def test_due_reply_tasks_propagates_matched_adv_and_live_multi_feishu(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. accountId mismatch error is NOT classified as confirmed_hidden
    assert reply_svc._is_hidden_error_message("评论不存在,accountId=33887073 commentIds=[123];") is False
    assert reply_svc._is_hidden_error_message("该评论已被社区隐藏") is True

    # 2. run_due_comment_reply_tasks propagates matched_adv from sibling advertiser
    acc = KuaishouOAuthAccount(
        account_name="子户回评测试",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok_sib"),
        encrypted_refresh_token=encrypt_str("ref_sib"),
        primary_advertiser_id="33887073",
        advertiser_ids=["33887073", "33900308"],
        status="valid",
    )
    mat = Material(
        photo_id="5208694658962785579",
        photo_name="子户回评素材",
        short_url="https://v.kuaishou.com/sib1",
        advertiser_id="33887073",
        brand_id=default_brand_id,
    )
    db_session.add_all([acc, mat])
    db_session.flush()
    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        brand_id=default_brand_id,
        package_type="crude",
        packaging_kind="text_comment",
        yunyeka_goods_id=9501,
        short_url_snapshot="https://v.kuaishou.com/sib1",
        order_num=1,
        comment_count=1,
        customer_sn="SN_SIB_001",
        status="processing",
        auto_reply_enabled=True,
    )
    db_session.add(order)
    db_session.flush()
    task = CommentReplyTask(
        order_id=order.id,
        material_id=mat.id,
        photo_id=mat.photo_id,
        advertiser_id="33887073",
        brand_id=default_brand_id,
        status="polling",
        total_count=1,
        poll_attempts=0,
        max_poll_attempts=7,
    )
    db_session.add(task)
    db_session.flush()
    item = CommentReplyItem(
        task_id=task.id,
        comment_content="好用吗",
        reply_content="很好用的哦",
        status="pending",
    )
    db_session.add(item)
    db_session.commit()

    reply_advs: list[str] = []

    def fake_handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        url = str(request.url)
        payload = _json.loads(request.read().decode("utf-8"))
        adv_str = str(payload.get("advertiser_id"))
        if "comment/list" in url:
            if adv_str == "33900308":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "total_count": 1,
                            "comment_detail_view_list": [
                                {
                                    "comment_id": "999888777",
                                    "comment_content": "好用吗",
                                    "shield_status": 1,
                                    "shield_type": 0,
                                }
                            ],
                        },
                    },
                )
            return httpx.Response(200, json={"code": 0, "data": {"total_count": 0, "comment_detail_view_list": []}})
        if "comment/reply" in url:
            reply_advs.append(adv_str)
            return httpx.Response(
                200,
                json={"code": 0, "data": {"reply_result_view_list": [{"reply_to_comment_id": "999888777", "result": True}]}},
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(fake_handler))
    try:
        reply_svc.run_due_comment_reply_tasks(db_session, http_client=mock_client)
    finally:
        mock_client.close()

    db_session.refresh(task)
    db_session.refresh(mat)
    assert reply_advs == ["33900308"]
    assert task.advertiser_id == "33900308"
    assert mat.advertiser_id == "33900308"
    assert task.replied_count == 1

    # 3. Live room supports multi-select feishu_group_ids
    g1 = FeishuNotificationGroup(name="直播群A", brand_id=default_brand_id, is_active=True)
    g2 = FeishuNotificationGroup(name="直播群B", brand_id=default_brand_id, is_active=True)
    db_session.add_all([g1, g2])
    db_session.commit()

    monkeypatch.setattr("app.api.v1.live.check_single_room_now", lambda db, r: r)
    r_room = client.post(
        "/api/v1/live/rooms",
        headers=super_admin_headers,
        json={
            "brand_id": default_brand_id,
            "input_raw": "3xabc123def",
            "anchor_name": "测试主播",
            "feishu_group_ids": [g1.id, g2.id],
        },
    )
    assert r_room.status_code == 201, r_room.text
    room_data = r_room.json()
    assert room_data["feishu_group_ids"] == [g1.id, g2.id]
    assert "直播群A" in (room_data["feishu_group_name"] or "")
    assert "直播群B" in (room_data["feishu_group_name"] or "")


def test_materials_and_orders_year_month_filters(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    default_brand_id: int,
) -> None:
    from datetime import datetime

    # Boundary timestamps (stored as naive UTC in DB; API interprets YYYY-MM in UTC+8):
    # 2026-11-30 15:30:00 UTC == 2026-11-30 23:30:00 +08:00 (Nov)
    # 2026-11-30 16:30:00 UTC == 2026-12-01 00:30:00 +08:00 (Dec)
    nov_utc = datetime(2026, 11, 30, 15, 30, 0)
    dec_utc = datetime(2026, 11, 30, 16, 30, 0)

    m_nov = Material(
        photo_id="5209000000000001101",
        photo_name="十一月素材",
        brand_id=default_brand_id,
        created_at=nov_utc,
        updated_at=nov_utc,
    )
    m_dec = Material(
        photo_id="5209000000000001201",
        photo_name="十二月素材",
        brand_id=default_brand_id,
        created_at=dec_utc,
        updated_at=dec_utc,
    )
    db_session.add_all([m_nov, m_dec])
    db_session.flush()

    o_nov = PackagingOrder(
        material_id=m_nov.id,
        photo_id=m_nov.photo_id,
        brand_id=default_brand_id,
        package_type="crude",
        packaging_kind="like",
        yunyeka_goods_id=9502,
        short_url_snapshot="https://v.kuaishou.com/nov",
        order_num=10,
        comment_count=0,
        customer_sn="SN_MONTH_NOV",
        status="completed",
        created_at=nov_utc,
        updated_at=nov_utc,
    )
    o_dec = PackagingOrder(
        material_id=m_dec.id,
        photo_id=m_dec.photo_id,
        brand_id=default_brand_id,
        package_type="crude",
        packaging_kind="like",
        yunyeka_goods_id=9502,
        short_url_snapshot="https://v.kuaishou.com/dec",
        order_num=10,
        comment_count=0,
        customer_sn="SN_MONTH_DEC",
        status="completed",
        created_at=dec_utc,
        updated_at=dec_utc,
    )
    db_session.add_all([o_nov, o_dec])
    db_session.commit()

    r_mat_dec = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"import_month": "2026-12"},
    )
    assert r_mat_dec.status_code == 200
    dec_pids = {x["photo_id"] for x in r_mat_dec.json()["items"]}
    assert "5209000000000001201" in dec_pids
    assert "5209000000000001101" not in dec_pids

    r_mat_nov = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"import_month": "2026-11"},
    )
    assert r_mat_nov.status_code == 200
    nov_pids = {x["photo_id"] for x in r_mat_nov.json()["items"]}
    assert "5209000000000001101" in nov_pids
    assert "5209000000000001201" not in nov_pids

    r_mat_bad = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"import_month": "2026/12"},
    )
    assert r_mat_bad.status_code == 400

    r_ord_dec = client.get(
        "/api/v1/packaging/orders",
        headers=super_admin_headers,
        params={"order_month": "2026-12"},
    )
    assert r_ord_dec.status_code == 200
    dec_sns = {x["customer_sn"] for x in r_ord_dec.json()["items"]}
    assert "SN_MONTH_DEC" in dec_sns
    assert "SN_MONTH_NOV" not in dec_sns

    r_grp_dec = client.get(
        "/api/v1/packaging/orders/grouped",
        headers=super_admin_headers,
        params={"order_month": "2026-12"},
    )
    assert r_grp_dec.status_code == 200
    grp_pids = {g["photo_id"] for g in r_grp_dec.json()["items"]}
    assert "5209000000000001201" in grp_pids
    assert "5209000000000001101" not in grp_pids

    r_grp_bad = client.get(
        "/api/v1/packaging/orders/grouped",
        headers=super_admin_headers,
        params={"order_month": "bad"},
    )
    assert r_grp_bad.status_code == 400

    # Date-range (YYYY-MM-DD) filters: single-day query & UTC+8 boundary
    r_mat_day_dec = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"import_start_date": "2026-12-01", "import_end_date": "2026-12-01"},
    )
    assert r_mat_day_dec.status_code == 200
    day_dec_pids = {x["photo_id"] for x in r_mat_day_dec.json()["items"]}
    assert "5209000000000001201" in day_dec_pids
    assert "5209000000000001101" not in day_dec_pids

    r_mat_day_nov = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"import_start_date": "2026-11-30", "import_end_date": "2026-11-30"},
    )
    assert r_mat_day_nov.status_code == 200
    day_nov_pids = {x["photo_id"] for x in r_mat_day_nov.json()["items"]}
    assert "5209000000000001101" in day_nov_pids
    assert "5209000000000001201" not in day_nov_pids

    r_mat_day_bad = client.get(
        "/api/v1/materials",
        headers=super_admin_headers,
        params={"import_start_date": "2026-12-05", "import_end_date": "2026-12-01"},
    )
    assert r_mat_day_bad.status_code == 400

    r_ord_day_dec = client.get(
        "/api/v1/packaging/orders",
        headers=super_admin_headers,
        params={"order_start_date": "2026-12-01", "order_end_date": "2026-12-01"},
    )
    assert r_ord_day_dec.status_code == 200
    assert "SN_MONTH_DEC" in {x["customer_sn"] for x in r_ord_day_dec.json()["items"]}
    assert "SN_MONTH_NOV" not in {x["customer_sn"] for x in r_ord_day_dec.json()["items"]}

    r_grp_day_dec = client.get(
        "/api/v1/packaging/orders/grouped",
        headers=super_admin_headers,
        params={"order_start_date": "2026-12-01", "order_end_date": "2026-12-01"},
    )
    assert r_grp_day_dec.status_code == 200
    assert "5209000000000001201" in {g["photo_id"] for g in r_grp_day_dec.json()["items"]}
    assert "5209000000000001101" not in {g["photo_id"] for g in r_grp_day_dec.json()["items"]}


def test_completed_order_notification_scoped_to_creator_user(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    default_brand_id: int,
) -> None:
    from sqlalchemy import select
    from app.models.auth import User
    from app.models.notification import InAppNotification
    from app.services import kuaishou_comment_reply as reply_svc

    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    assert op_user is not None

    mat = Material(
        photo_id="5209111111111111111",
        photo_name="操作员测试素材",
        brand_id=default_brand_id,
        created_by=op_user.id,
    )
    db_session.add(mat)
    db_session.flush()

    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        brand_id=default_brand_id,
        package_type="crude",
        packaging_kind="like",
        yunyeka_goods_id=9503,
        short_url_snapshot="https://v.kuaishou.com/opnotif",
        order_num=20,
        order_start_num=10,
        order_end_num=30,
        comment_count=0,
        customer_sn="SN_OP_NOTIF",
        status="processing",
        created_by=op_user.id,
    )
    db_session.add(order)
    db_session.commit()

    changed = reply_svc.finalize_packaging_order_completed(
        db_session,
        order,
        reason="completed",
        notify=True,
        commit=True,
    )
    assert changed is True

    notif = db_session.scalar(
        select(InAppNotification).where(
            InAppNotification.category == "packaging_order_completed",
            InAppNotification.user_id == op_user.id,
        )
    )
    assert notif is not None

    # Order creator sees it
    r_op = client.get("/api/v1/notifications", headers=operator_headers)
    assert r_op.status_code == 200
    assert any(n["id"] == notif.id for n in r_op.json()["items"])

    # Another non-admin user does NOT see it
    r_view = client.get("/api/v1/notifications", headers=viewer_headers)
    assert r_view.status_code == 200
    assert all(n["id"] != notif.id for n in r_view.json()["items"])

    # Super admin sees all
    r_sa = client.get("/api/v1/notifications", headers=super_admin_headers)
    assert r_sa.status_code == 200
    assert any(n["id"] == notif.id for n in r_sa.json()["items"])


def test_sibling_scan_exceeding_8_and_persisted_hot_adv(
    db_session: Session,
    default_brand_id: int,
) -> None:
    import json as _json
    from datetime import timedelta
    from sqlalchemy import select
    from app.core.crypto import encrypt_str
    from app.models.base import utcnow_naive
    from app.models.system import KuaishouOAuthAccount, SystemConfig
    from app.services import kuaishou_comment_reply as reply_svc

    adv_ids = ["80786194"] + [f"250924{i:02d}" for i in range(10)] + ["37950649"]
    profiles = {aid: {"advertiser_name": "三资堂旗舰店"} for aid in adv_ids}
    profiles["37950649"] = {"advertiser_name": "三资堂-桔丽-染眉膏-移动端"}

    acc = KuaishouOAuthAccount(
        account_name="染眉膏-测试",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok-rmg"),
        encrypted_refresh_token=encrypt_str("ref-rmg"),
        access_token_expires_at=utcnow_naive() + timedelta(days=1),
        refresh_token_expires_at=utcnow_naive() + timedelta(days=30),
        advertiser_ids=adv_ids,
        advertiser_profiles=profiles,
        primary_advertiser_id="80786194",
        status="valid",
    )
    db_session.add(acc)
    db_session.commit()

    seen_advs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = _json.loads(request.read().decode("utf-8"))
        adv_str = str(payload.get("advertiser_id"))
        seen_advs.append(adv_str)
        if adv_str == "37950649":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "total_count": 1,
                        "comment_detail_view_list": [
                            {
                                "comment_id": "555666777",
                                "comment_content": "会不会掉眼睛里去呀？",
                                "shield_status": 1,
                                "shield_type": 0,
                            }
                        ],
                    },
                },
            )
        return httpx.Response(
            200, json={"code": 0, "data": {"total_count": 0, "comment_detail_view_list": []}}
        )

    with reply_svc._HOT_ADV_LOCK:
        reply_svc._LAST_MATCHED_ADV_BY_ACCOUNT.pop(acc.id, None)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c1:
        comments, ch, matched_adv = reply_svc.fetch_photo_comments_with_advertiser(
            db_session,
            photo_id="5235153308612481849",
            advertiser_id="80786194",
            brand_id=default_brand_id,
            oauth_account_id=acc.id,
            max_siblings=None,
            http_client=c1,
        )
    assert ch == "openapi"
    assert matched_adv == "37950649"
    assert len(comments) == 1
    # Unique name ranking puts 37950649 right after primary 80786194!
    assert seen_advs == ["80786194", "37950649"]

    db_session.commit()
    cfg = db_session.scalar(
        select(SystemConfig).where(SystemConfig.key == reply_svc.SYS_KEY_HOT_COMMENT_ADVS)
    )
    assert cfg is not None
    assert "37950649" in (cfg.value or {}).get(str(acc.id), [])

    # Clear in-memory cache (simulating server restart) and test fast_mode (max_siblings=2)
    with reply_svc._HOT_ADV_LOCK:
        reply_svc._LAST_MATCHED_ADV_BY_ACCOUNT.pop(acc.id, None)
    seen_advs.clear()

    with httpx.Client(transport=httpx.MockTransport(handler)) as c2:
        comments2, _, matched_adv2 = reply_svc.fetch_photo_comments_with_advertiser(
            db_session,
            photo_id="5235153308612481849",
            advertiser_id="80786194",
            brand_id=default_brand_id,
            oauth_account_id=acc.id,
            max_siblings=2,
            http_client=c2,
        )
    assert matched_adv2 == "37950649"
    assert len(comments2) == 1
    assert seen_advs == ["80786194", "37950649"]


def test_openapi_batch_comment_reply_distinct_contents_and_partial_result(
    db_session: Session,
    default_brand_id: int,
) -> None:
    import json as _json
    from datetime import timedelta
    from app.core.crypto import encrypt_str
    from app.models.base import utcnow_naive
    from app.models.packaging import CommentReplyItem, CommentReplyTask
    from app.models.system import KuaishouOAuthAccount
    from app.services import kuaishou_comment_reply as reply_svc

    acc = KuaishouOAuthAccount(
        account_name="批量回评测试",
        brand_id=default_brand_id,
        encrypted_access_token=encrypt_str("tok-batch"),
        encrypted_refresh_token=encrypt_str("ref-batch"),
        access_token_expires_at=utcnow_naive() + timedelta(days=1),
        refresh_token_expires_at=utcnow_naive() + timedelta(days=30),
        advertiser_ids=["37950649"],
        primary_advertiser_id="37950649",
        status="valid",
    )
    mat = Material(
        photo_id="523999000111222333",
        photo_name="批量回评素材",
        short_url="https://v.kuaishou.com/batchrep",
        advertiser_id="37950649",
        brand_id=default_brand_id,
    )
    db_session.add_all([acc, mat])
    db_session.flush()

    order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        brand_id=default_brand_id,
        package_type="crude",
        packaging_kind="text_comment",
        yunyeka_goods_id=9509,
        short_url_snapshot="https://v.kuaishou.com/batchrep",
        order_num=3,
        comment_count=3,
        customer_sn="SN_BATCH_REP_01",
        status="processing",
        auto_reply_enabled=True,
    )
    db_session.add(order)
    db_session.flush()
    task = CommentReplyTask(
        order_id=order.id,
        material_id=mat.id,
        photo_id=mat.photo_id,
        advertiser_id="37950649",
        brand_id=default_brand_id,
        status="polling",
        total_count=3,
        poll_attempts=0,
        max_poll_attempts=7,
    )
    db_session.add(task)
    db_session.flush()

    it1 = CommentReplyItem(task_id=task.id, comment_content="评论一好用吗", reply_content="回复一：超好用", status="pending")
    it2 = CommentReplyItem(task_id=task.id, comment_content="评论二晕妆吗", reply_content="回复二：防水不晕", status="pending")
    it3 = CommentReplyItem(task_id=task.id, comment_content="评论三怎么卸", reply_content="回复三：眼唇卸即可", status="pending")
    db_session.add_all([it1, it2, it3])
    db_session.commit()

    reply_requests: list[list[dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        payload = _json.loads(request.read().decode("utf-8"))
        if "comment/list" in url:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "total_count": 3,
                        "comment_detail_view_list": [
                            {"comment_id": "101", "comment_content": "评论一好用吗", "comment_author_id": "201", "author_id": "301", "shield_status": 1, "shield_type": 0},
                            {"comment_id": "102", "comment_content": "评论二晕妆吗", "comment_author_id": "202", "author_id": "301", "shield_status": 1, "shield_type": 0},
                            {"comment_id": "103", "comment_content": "评论三怎么卸", "comment_author_id": "203", "author_id": "301", "shield_status": 1, "shield_type": 0},
                        ],
                    },
                },
            )
        if "comment/reply" in url:
            view_list = payload.get("reply_comment_view_list") or []
            reply_requests.append(view_list)
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "reply_result_view_list": [
                            {"reply_to_comment_id": 101, "reply_result": 1, "reply_generate_comment_id": 901},
                            {"reply_to_comment_id": 102, "reply_result": 1, "reply_generate_comment_id": 902},
                            {"reply_to_comment_id": 103, "reply_result": 2, "reply_generate_comment_id": 0},
                        ],
                        "error_msg": "单条触发频控",
                    },
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        reply_svc.process_reply_task_once(db_session, task, http_client=c, count_attempt=False)

    # All 3 distinct replies merged into a SINGLE HTTP request
    assert len(reply_requests) == 1
    assert [x["reply_content"] for x in reply_requests[0]] == [
        "回复一：超好用",
        "回复二：防水不晕",
        "回复三：眼唇卸即可",
    ]
    db_session.refresh(it1)
    db_session.refresh(it2)
    db_session.refresh(it3)
    assert it1.status == "replied" and it1.error_message is None
    assert it2.status == "replied" and it2.error_message is None
    assert it3.status == "failed" and "单条触发频控" in (it3.error_message or "")

    # Verify >20 items chunk into 20 + 2 requests
    chunk_sizes: list[int] = []

    def chunk_handler(request: httpx.Request) -> httpx.Response:
        payload = _json.loads(request.read().decode("utf-8"))
        vlist = payload.get("reply_comment_view_list") or []
        chunk_sizes.append(len(vlist))
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "reply_result_view_list": [
                        {"reply_to_comment_id": item["reply_to_comment_id"], "reply_result": 1}
                        for item in vlist
                    ]
                },
            },
        )

    entries_22 = [
        {
            "photo_id": mat.photo_id,
            "comment_id": str(500 + i),
            "reply_to_user_id": "201",
            "photo_author_id": "301",
            "reply_content": f"文案-{i}",
        }
        for i in range(22)
    ]
    with httpx.Client(transport=httpx.MockTransport(chunk_handler)) as c_chunk:
        res_22 = reply_svc.send_photo_comment_replies_batch(
            db_session,
            advertiser_id="37950649",
            brand_id=default_brand_id,
            entries=entries_22,
            http_client=c_chunk,
        )
    assert chunk_sizes == [20, 2]
    assert all(v[0] is True for v in res_22.values())


def test_api_v1_health_cache_control_no_store(client: TestClient) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "no-store"
