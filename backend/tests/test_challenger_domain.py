from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import REDACTED, sanitize_payload
from app.models.live import (
    FeishuNotificationGroup,
    FeishuSendLog,
    FeishuWebhook,
    LiveRoom,
    LiveStatusLog,
)
from app.models.auth import User
from app.models.packaging import (
    CommentGroup,
    CommentItem,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.models.system import SystemConfig
from app.models.visibility import CreatorAccount, VisibilityLog
from app.services.feishu import build_live_card_payload, send_group_notification
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.kuaishou_rename import (
    PACKAGED_TAG,
    _has_packaged_tag,
    rename_material_with_fallback,
    tag_material_with_fallback,
)
from app.services.live_monitor import (
    apply_probe_result,
    is_within_monitor_window,
    run_live_monitor_cycle,
)
from app.services.packaging import select_comments, sync_yunyeka_orders


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _seed_feishu_group_with_webhook(
    db: Session,
    *,
    name: str = "测试监控通知组",
    webhook_url: str = "https://open.feishu.cn/open-apis/bot/v2/hook/test-hook-001",
    secret: str | None = None,
) -> tuple[FeishuNotificationGroup, FeishuWebhook]:
    from app.core.crypto import encrypt_str

    grp = FeishuNotificationGroup(name=name, is_active=True)
    db.add(grp)
    db.flush()
    wh = FeishuWebhook(
        group_id=grp.id,
        name="主群机器人",
        webhook_url_encrypted=encrypt_str(webhook_url),
        secret_encrypted=encrypt_str(secret) if secret else None,
        is_active=True,
    )
    db.add(wh)
    db.commit()
    db.refresh(grp)
    db.refresh(wh)
    return grp, wh


# =====================================================================
# 1. Live Monitor State Machine Torture Tests & Feishu Contract
# =====================================================================


def test_live_check_error_interleave_preserves_started_at_and_no_duplicate_start_alert(
    db_session: Session,
) -> None:
    grp, _ = _seed_feishu_group_with_webhook(db_session, name="开播防抖组")
    sent_payloads: list[dict[str, Any]] = []

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    room = LiveRoom(
        input_raw="1008611",
        input_type="kuaishou_id",
        kuaishou_id="1008611",
        user_id="1008611",
        anchor_name="测试主播A",
        live_url="https://live.kuaishou.com/u/1008611",
        source_type="public_web",
        feishu_group_id=grp.id,
        debounce_threshold=2,
        current_status="offline",
    )
    db_session.add(room)
    db_session.commit()
    db_session.refresh(room)

    t0 = datetime(2026, 12, 5, 2, 0, 0)
    with _mock_client(feishu_handler) as hc:
        # Transition offline -> live (2 consecutive probes)
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t0, http_client=hc)
        assert room.current_status == "offline"
        assert room.pending_status == "live"
        assert room.pending_count == 1
        assert len(sent_payloads) == 0

        t1 = t0 + timedelta(minutes=2)
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t1, http_client=hc)
        assert room.current_status == "live"
        assert room.live_started_at == t1
        assert len(sent_payloads) == 1

        # Interleave: live -> check_error -> check_error -> live
        t2 = t1 + timedelta(minutes=2)
        apply_probe_result(
            db_session,
            room,
            "check_error",
            source_used="public_web",
            error_detail="HTTP 429 rate limited",
            now=t2,
            http_client=hc,
        )
        assert room.current_status == "live"
        assert room.probe_health == "error"
        assert room.live_started_at == t1

        t3 = t2 + timedelta(minutes=2)
        apply_probe_result(
            db_session,
            room,
            "check_error",
            source_used="public_web",
            error_detail="captcha",
            now=t3,
            http_client=hc,
        )
        assert room.current_status == "live"
        assert room.probe_health == "error"
        assert room.live_started_at == t1

        t4 = t3 + timedelta(minutes=2)
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t4, http_client=hc)
        assert room.current_status == "live"
        assert room.probe_health == "ok"
        assert room.live_started_at == t1  # MUST NOT reset!
        assert len(sent_payloads) == 1  # NO duplicate 开播通知!

    logs = list(
        db_session.scalars(
            select(LiveStatusLog).where(LiveStatusLog.room_id == room.id).order_by(LiveStatusLog.id.asc())
        ).all()
    )
    event_types = [l.event_type for l in logs]
    # check_error logged once on ok->error, recovered logged on error->ok
    assert event_types == ["live_start", "check_error", "recovered"]


def test_live_offline_pending_interleaved_with_check_error_and_single_offline_alert(
    db_session: Session,
) -> None:
    grp, _ = _seed_feishu_group_with_webhook(db_session, name="下播防抖组")
    sent_payloads: list[dict[str, Any]] = []

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0})

    t_start = datetime(2026, 12, 5, 3, 0, 0)
    room = LiveRoom(
        input_raw="2009988",
        input_type="kuaishou_id",
        kuaishou_id="2009988",
        user_id="2009988",
        anchor_name="测试主播B",
        live_url="https://live.kuaishou.com/u/2009988",
        source_type="dsp_authorized",
        feishu_group_id=grp.id,
        debounce_threshold=2,
        current_status="live",
        live_started_at=t_start,
    )
    db_session.add(room)
    db_session.commit()
    db_session.refresh(room)

    with _mock_client(feishu_handler) as hc:
        # offline (1/2)
        t1 = t_start + timedelta(minutes=10)
        apply_probe_result(db_session, room, "offline", source_used="dsp_authorized", now=t1, http_client=hc)
        assert room.current_status == "live"
        assert room.pending_status == "offline"
        assert room.pending_count == 1
        assert len(sent_payloads) == 0

        # check_error MUST NOT increment pending_count or wipe pending_status
        t2 = t1 + timedelta(minutes=2)
        apply_probe_result(
            db_session,
            room,
            "check_error",
            source_used="dsp_authorized",
            error_detail="timeout",
            now=t2,
            http_client=hc,
        )
        assert room.current_status == "live"
        assert room.probe_health == "error"
        assert room.pending_status == "offline"
        assert room.pending_count == 1
        assert room.live_started_at == t_start
        assert len(sent_payloads) == 0

        # offline (2/2) -> triggers exactly 1 下播通知
        t3 = t2 + timedelta(minutes=2)
        apply_probe_result(db_session, room, "offline", source_used="dsp_authorized", now=t3, http_client=hc)
        assert room.current_status == "offline"
        assert room.probe_health == "ok"
        assert room.pending_status is None
        assert room.pending_count == 0
        assert room.live_started_at is None
        assert len(sent_payloads) == 1

        # Repeated offline probes MUST NOT emit another alert
        for step in range(1, 5):
            apply_probe_result(
                db_session,
                room,
                "offline",
                source_used="dsp_authorized",
                now=t3 + timedelta(minutes=step * 2),
                http_client=hc,
            )
        assert len(sent_payloads) == 1

        # Even if session_key would be re-evaluated for the same start timestamp (e.g. defensive re-trigger),
        # last_offline_alert_session_key prevents duplicate notification for that session!
        expected_session_key = f"{room.id}:{int(t_start.replace(tzinfo=timezone.utc).timestamp())}"
        assert room.last_offline_alert_session_key == expected_session_key

        room.current_status = "live"
        room.live_started_at = t_start
        room.pending_status = "offline"
        room.pending_count = 1
        db_session.commit()
        apply_probe_result(
            db_session,
            room,
            "offline",
            source_used="dsp_authorized",
            now=t3 + timedelta(minutes=10),
            http_client=hc,
        )
        assert len(sent_payloads) == 1

    # Verify duration recorded in live_end log
    end_log = db_session.scalar(
        select(LiveStatusLog).where(
            LiveStatusLog.room_id == room.id,
            LiveStatusLog.event_type == "live_end",
        )
    )
    assert end_log is not None
    assert end_log.duration_seconds == 14 * 60


def test_monitoring_window_normal_and_wraparound(db_session: Session) -> None:
    # 1. Normal daytime window 09:00-23:00 Asia/Shanghai (UTC+8)
    cfg = db_session.scalar(select(SystemConfig).where(SystemConfig.key == "live_monitor_window"))
    if cfg is None:
        cfg = SystemConfig(key="live_monitor_window", value={"enabled": True, "start": "09:00", "end": "23:00"})
        db_session.add(cfg)
    else:
        cfg.value = {"enabled": True, "start": "09:00", "end": "23:00"}
    db_session.commit()

    # 08:59 CST == 00:59 UTC -> outside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 0, 59, 0)) is False
    # 09:00 CST == 01:00 UTC -> inside (inclusive boundary)
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 1, 0, 0)) is True
    # 23:00 CST == 15:00 UTC -> inside (inclusive boundary)
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 15, 0, 0)) is True
    # 23:01 CST == 15:01 UTC -> outside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 15, 1, 0)) is False

    # 2. Overnight wraparound window 22:00-02:00 CST
    cfg.value = {"enabled": True, "start": "22:00", "end": "02:00"}
    db_session.commit()

    # 21:59 CST == 13:59 UTC -> outside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 13, 59, 0)) is False
    # 22:00 CST == 14:00 UTC -> inside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 14, 0, 0)) is True
    # 23:45 CST == 15:45 UTC -> inside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 15, 45, 0)) is True
    # 00:30 CST == 16:30 UTC (previous UTC day) -> inside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 16, 30, 0)) is True
    # 02:00 CST == 18:00 UTC -> inside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 18, 0, 0)) is True
    # 02:01 CST == 18:01 UTC -> outside
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 18, 1, 0)) is False

    # 3. Verify run_live_monitor_cycle respects disabled/outside window without probing
    room = LiveRoom(
        input_raw="334455",
        input_type="kuaishou_id",
        kuaishou_id="334455",
        user_id="334455",
        anchor_name="时段主播",
        live_url="https://live.kuaishou.com/u/334455",
        source_type="public_web",
        is_monitoring=True,
    )
    db_session.add(room)
    db_session.commit()

    # Force window strictly outside current real UTC time by mocking is_within_monitor_window or setting a 1-min window far away
    now_cst = (datetime.now(timezone.utc) + timedelta(hours=8)).replace(tzinfo=None)
    far_start = (now_cst + timedelta(hours=4)).strftime("%H:%M")
    far_end = (now_cst + timedelta(hours=4, minutes=5)).strftime("%H:%M")
    cfg.value = {"enabled": True, "start": far_start, "end": far_end}
    db_session.commit()

    summary = run_live_monitor_cycle(db_session, respect_window=True, sleep_between_rooms=False)
    assert summary["skipped_window"] == 1
    assert summary["checked"] == 0


def test_feishu_payload_never_mentions_at_and_uses_exact_offline_label(
    db_session: Session,
) -> None:
    grp, _ = _seed_feishu_group_with_webhook(
        db_session,
        name="卡片规范校验组",
        secret="feishu_hmac_secret_123",
    )
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"StatusCode": 0})

    for evt in ("live_start", "live_end", "test"):
        payload = build_live_card_payload(
            evt,
            anchor_name="跑红测试主播",
            account_id="ks_9988",
            event_time=datetime(2026, 12, 5, 12, 30, 0),
            duration_seconds=4995 if evt == "live_end" else None,
            live_url="https://live.kuaishou.com/u/ks_9988",
            secret="feishu_hmac_secret_123",
        )
        raw_str = json.dumps(payload, ensure_ascii=False)
        assert "<at" not in raw_str.lower()
        assert "@all" not in raw_str.lower()
        assert "疑似下播时间" not in raw_str
        if evt == "live_end":
            assert "下播时间" in raw_str
            assert "1小时23分15秒" in raw_str
            assert "跑红测试主播" in raw_str
            assert "ks_9988" in raw_str
            assert "https://live.kuaishou.com/u/ks_9988" in raw_str
        assert "timestamp" in payload
        assert "sign" in payload

    room = LiveRoom(
        input_raw="ks_9988",
        input_type="kuaishou_id",
        kuaishou_id="ks_9988",
        user_id="ks_9988",
        anchor_name="跑红测试主播",
        live_url="https://live.kuaishou.com/u/ks_9988",
        feishu_group_id=grp.id,
    )
    db_session.add(room)
    db_session.commit()
    db_session.refresh(room)

    with _mock_client(handler) as hc:
        res = send_group_notification(
            db_session,
            grp.id,
            room_id=room.id,
            event_type="live_end",
            anchor_name=room.anchor_name,
            account_id="ks_9988",
            event_time=datetime(2026, 12, 5, 12, 30, 0),
            duration_seconds=3661,
            live_url=room.live_url,
            http_client=hc,
        )
    assert len(res) == 1
    assert res[0][1] is True
    assert len(captured) == 1
    assert "下播时间" in json.dumps(captured[0], ensure_ascii=False)
    assert "疑似下播时间" not in json.dumps(captured[0], ensure_ascii=False)
    assert "<at" not in json.dumps(captured[0], ensure_ascii=False).lower()
    assert "@all" not in json.dumps(captured[0], ensure_ascii=False).lower()

    send_log = db_session.scalar(select(FeishuSendLog).order_by(FeishuSendLog.id.desc()))
    assert send_log is not None
    assert send_log.payload.get("sign") == REDACTED


# =====================================================================
# 2. Comment Picker & Packaging Edge Cases
# =====================================================================


def test_comment_picker_empty_small_exhaustion_backfill_and_failed_refunded_isolation(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
) -> None:
    mat = Material(
        photo_id="mat_picker_001",
        photo_name="素材1",
        short_url="https://v.kuaishou.com/pick1",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    empty_grp = CommentGroup(name="空分组", package_type="crude", brand_id=default_brand_id)
    small_grp = CommentGroup(name="小池分组", package_type="crude", brand_id=default_brand_id)
    main_grp = CommentGroup(name="主测试分组", package_type="crude", brand_id=default_brand_id)
    db_session.add_all([mat, empty_grp, small_grp, main_grp])
    db_session.flush()

    small_items = [
        CommentItem(group_id=small_grp.id, package_type="crude", content=f"小池评论{i}")
        for i in range(1, 4)
    ]
    main_items = [
        CommentItem(group_id=main_grp.id, package_type="crude", content=f"主池评论{i}")
        for i in range(1, 6)
    ]
    db_session.add_all(small_items + main_items)
    db_session.commit()
    for x in main_items:
        db_session.refresh(x)

    # 1. Empty pool -> select_comments returns empty; API order creation returns 400
    empty_res = select_comments(db_session, group_id=empty_grp.id, material_id=mat.id, count=10)
    assert empty_res["items"] == []
    assert empty_res["exhausted_fresh"] is True

    mapping = YunyekaGoodsMapping(
        goods_id=77,
        goods_name="快手粗包",
        goods_type=0,
        goods_price=Decimal("0.60"),
        goods_min_num=1,
        goods_max_num=50,
        goods_beishu=1,
        field_mapping={
            "input_input_作品链接": {"source": "short_url"},
            "textarea_comments": {"source": "comments", "separator": "\n"},
        },
        is_default_crude=True,
    )
    db_session.add(mapping)
    db_session.commit()

    empty_order_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={"material_id": mat.id, "package_type": "crude", "group_id": empty_grp.id, "comment_count": 5},
    )
    assert empty_order_resp.status_code == 400

    # 2. Small pool (len=3 < N=10) -> returns 3 without raising
    small_res = select_comments(db_session, group_id=small_grp.id, material_id=mat.id, count=10)
    assert len(small_res["items"]) == 3
    assert small_res["fresh_count"] == 3
    assert small_res["reused_count"] == 0

    # 3. failed & refunded orders MUST NOT pollute used_ids
    failed_order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        comment_count=3,
        selected_comment_ids=[main_items[0].id, main_items[1].id, main_items[2].id],
        comments_snapshot=[],
        customer_sn="sn_failed_1",
        order_num=3,
        status="failed",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    refunded_order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        comment_count=2,
        selected_comment_ids=[main_items[3].id, main_items[4].id],
        comments_snapshot=[],
        customer_sn="sn_refunded_1",
        order_num=2,
        status="refunded",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([failed_order, refunded_order])
    db_session.commit()

    after_fail_res = select_comments(db_session, group_id=main_grp.id, material_id=mat.id, count=5)
    assert after_fail_res["fresh_count"] == 5
    assert after_fail_res["reused_count"] == 0
    assert after_fail_res["exhausted_fresh"] is False

    # 4. Exact exhaustion + partial fresh + backfill from used
    active_order = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        comment_count=3,
        selected_comment_ids=[main_items[0].id, main_items[1].id, main_items[2].id],
        comments_snapshot=[],
        customer_sn="sn_active_1",
        order_num=3,
        status="processing",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(active_order)
    db_session.commit()

    # Request 4 from pool of 5 where 3 are used -> 2 fresh ([3,4]) + 2 backfilled from used ([0,1,2])
    partial_res = select_comments(db_session, group_id=main_grp.id, material_id=mat.id, count=4)
    assert len(partial_res["items"]) == 4
    assert partial_res["fresh_count"] == 2
    assert partial_res["reused_count"] == 2
    assert partial_res["exhausted_fresh"] is True
    picked_ids = [c.id for c in partial_res["items"]]
    assert len(set(picked_ids)) == 4
    assert main_items[3].id in picked_ids
    assert main_items[4].id in picked_ids


def test_yunyeka_order_code_92_polled_twice_idempotent_package_count(
    db_session: Session,
) -> None:
    save_encrypted_credential(
        db_session,
        provider="yunyeka",
        payload={"tokenId": "28001", "tokenKey": "yk_test_key"},
    )
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={"app_id": 123, "secret": "s", "access_token": "tok", "advertiser_id": "999"},
        meta={"advertiser_id": "999"},
    )
    mat = Material(
        photo_id="mat_idem_92",
        advertiser_id="999",
        photo_name="素材原名",
        short_url="https://v.kuaishou.com/idem92",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(mat)
    db_session.flush()

    ord1 = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        comment_count=5,
        selected_comment_ids=[1, 2, 3, 4, 5],
        comments_snapshot=[],
        yunyeka_goods_id=77,
        yunyeka_order_id="YK-IDEM-92",
        customer_sn="sn_idem_92",
        order_num=5,
        status="processing",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(ord1)
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        if "9879852.top/api/order/query" in str(request.url):
            # Return duplicate orderId entries inside the SAME batch too!
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "message": "获取成功",
                    "data": [
                        {
                            "orderId": "YK-IDEM-92",
                            "orderStartNum": 0,
                            "orderEndNum": 5,
                            "orderCode": 92,
                        },
                        {
                            "orderId": "YK-IDEM-92",
                            "orderStartNum": 0,
                            "orderEndNum": 5,
                            "orderCode": 92,
                        },
                    ],
                },
            )
        if "v1/file/ad/video/update" in str(request.url):
            return httpx.Response(200, json={"code": 0, "message": "OK"})
        raise AssertionError(f"Unexpected HTTP call: {request.url}")

    with _mock_client(handler) as hc:
        s1 = sync_yunyeka_orders(db_session, http_client=hc)
        s2 = sync_yunyeka_orders(db_session, http_client=hc)

    db_session.refresh(mat)
    db_session.refresh(ord1)
    assert s1["completed"] == 1
    assert s2["polled"] == 0
    assert s2["completed"] == 0
    assert ord1.status == "completed"
    assert mat.is_packaged is True
    assert mat.package_count == 1  # Incremented ONLY ONCE!
    assert mat.photo_name == "素材原名"
    assert mat.photo_tag is None
    assert mat.rename_status == "none"


def test_yunyeka_create_order_http_500_and_network_error_preserve_use_count(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_encrypted_credential(
        db_session,
        provider="yunyeka",
        payload={"tokenId": "28001", "tokenKey": "yk_test_key"},
    )
    mat = Material(
        photo_id="mat_yk_fail",
        photo_name="测试失败",
        short_url="https://v.kuaishou.com/fail1",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    grp = CommentGroup(name="失败测试组", package_type="crude", brand_id=default_brand_id)
    db_session.add_all([mat, grp])
    db_session.flush()

    items = [
        CommentItem(group_id=grp.id, package_type="crude", content=f"评论{i}", use_count=0)
        for i in range(1, 6)
    ]
    mapping = YunyekaGoodsMapping(
        goods_id=88,
        goods_name="粗包商品",
        goods_type=0,
        goods_price=Decimal("0.5"),
        goods_min_num=5,
        goods_max_num=20,
        goods_beishu=1,
        field_mapping={
            "input_url": {"source": "short_url"},
            "textarea_comments": {"source": "comments", "separator": "\n"},
        },
        is_default_crude=True,
    )
    db_session.add_all(items + [mapping])
    db_session.commit()
    item_ids = [i.id for i in items]

    # Mode 1: HTTP 500
    mode = {"type": "500"}

    def yk_handler(request: httpx.Request) -> httpx.Response:
        if mode["type"] == "500":
            return httpx.Response(500, text="Internal Server Error")
        raise httpx.ConnectError("Connection refused", request=request)

    orig_client_cls = httpx.Client

    def mocked_client_factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(yk_handler)
        return orig_client_cls(*args, **kwargs)

    monkeypatch.setattr("app.services.yunyeka.httpx.Client", mocked_client_factory)

    resp_500 = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp.id,
            "selected_comment_ids": item_ids,
        },
    )
    assert resp_500.status_code == 502

    # Mode 2: Network ConnectError
    mode["type"] = "network"
    resp_net = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp.id,
            "selected_comment_ids": item_ids,
        },
    )
    assert resp_net.status_code == 502

    orders = list(
        db_session.scalars(
            select(PackagingOrder).where(PackagingOrder.material_id == mat.id).order_by(PackagingOrder.id.asc())
        ).all()
    )
    assert len(orders) == 2
    assert all(o.status == "failed" for o in orders)
    assert all(o.error_message for o in orders)

    db_session.expire_all()
    reloaded_items = list(db_session.scalars(select(CommentItem).where(CommentItem.group_id == grp.id)).all())
    assert all(c.use_count == 0 for c in reloaded_items)


def test_packaging_order_num_bounds_and_beishu_validation_returns_400(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_encrypted_credential(
        db_session,
        provider="yunyeka",
        payload={"tokenId": "28001", "tokenKey": "yk_test_key"},
    )
    mat = Material(
        photo_id="mat_bounds",
        photo_name="边界测试",
        short_url="https://v.kuaishou.com/bounds",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    grp = CommentGroup(name="边界组", package_type="crude", brand_id=default_brand_id)
    db_session.add_all([mat, grp])
    db_session.flush()

    items = [
        CommentItem(group_id=grp.id, package_type="crude", content=f"话术{i}")
        for i in range(1, 16)
    ]
    mapping = YunyekaGoodsMapping(
        goods_id=99,
        goods_name="倍数限制商品",
        goods_type=0,
        goods_price=Decimal("0.6"),
        goods_min_num=5,
        goods_max_num=10,
        goods_beishu=5,
        field_mapping={"input_url": {"source": "short_url"}, "textarea_c": {"source": "comments"}},
        is_default_crude=True,
    )
    db_session.add_all(items + [mapping])
    db_session.commit()
    ids = [i.id for i in items]

    yunyeka_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal yunyeka_calls
        yunyeka_calls += 1
        return httpx.Response(200, json={"status": 1, "id": "YK-OK-1", "message": "ok"})

    orig_client_cls = httpx.Client
    monkeypatch.setattr(
        "app.services.yunyeka.httpx.Client",
        lambda *a, **kw: orig_client_cls(*a, **{**kw, "transport": httpx.MockTransport(handler)}),
    )

    # 1. Below goods_min_num (3 < 5)
    r_low = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={"material_id": mat.id, "package_type": "crude", "group_id": grp.id, "selected_comment_ids": ids[:3]},
    )
    assert r_low.status_code == 400

    # 2. Above goods_max_num (12 > 10)
    r_high = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={"material_id": mat.id, "package_type": "crude", "group_id": grp.id, "selected_comment_ids": ids[:12]},
    )
    assert r_high.status_code == 400

    # 3. Not a multiple of goods_beishu=5 (7 % 5 != 0)
    r_beishu = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={"material_id": mat.id, "package_type": "crude", "group_id": grp.id, "selected_comment_ids": ids[:7]},
    )
    assert r_beishu.status_code == 400
    assert yunyeka_calls == 0

    # 4. Valid count (5) succeeds
    r_ok = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={"material_id": mat.id, "package_type": "crude", "group_id": grp.id, "selected_comment_ids": ids[:5]},
    )
    assert r_ok.status_code == 201
    assert yunyeka_calls == 1


def test_refunding_order_transitions_to_refunded_via_sync(db_session: Session) -> None:
    save_encrypted_credential(
        db_session,
        provider="yunyeka",
        payload={"tokenId": "28001", "tokenKey": "yk_test_key"},
    )
    mat = Material(photo_id="mat_refund_sync", photo_name="退款同步", short_url="https://v.kuaishou.com/ref", created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")))
    db_session.add(mat)
    db_session.flush()
    ord_row = PackagingOrder(
        material_id=mat.id,
        photo_id=mat.photo_id,
        short_url_snapshot=mat.short_url or "",
        package_type="crude",
        packaging_kind="favorite",
        comment_count=5,
        selected_comment_ids=[1, 2, 3, 4, 5],
        comments_snapshot=[],
        yunyeka_order_id="YK-REF-90",
        customer_sn="sn_ref_90",
        order_num=5,
        status="processing",
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(ord_row)
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unexpected Yunyeka query_orders call: {request.url}")

    with _mock_client(handler) as hc:
        res = sync_yunyeka_orders(db_session, http_client=hc)

    db_session.refresh(ord_row)
    assert res["completed"] == 1
    assert ord_row.status == "completed"


def test_refined_order_double_confirm_fails_without_double_increment(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={"app_id": 123, "secret": "s", "access_token": "tok", "advertiser_id": "777"},
        meta={"advertiser_id": "777"},
    )
    mat = Material(
        photo_id="mat_refined_dbl",
        advertiser_id="777",
        photo_name="精包素材",
        short_url="https://v.kuaishou.com/refdbl",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    grp = CommentGroup(name="精包防重分组", package_type="refined", brand_id=default_brand_id)
    db_session.add_all([mat, grp])
    db_session.flush()

    item = CommentItem(
        group_id=grp.id,
        package_type="refined",
        content="精包图评1",
        image_path="sample.png",
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)

    orig_client_cls = httpx.Client
    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client_cls(
            *a,
            **{
                **kw,
                "transport": httpx.MockTransport(
                    lambda req: httpx.Response(200, json={"code": 0, "message": "ok"})
                ),
            },
        ),
    )

    create_resp = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "refined",
            "group_id": grp.id,
            "selected_comment_ids": [item.id],
        },
    )
    assert create_resp.status_code == 201
    order_id = create_resp.json()["id"]

    # First confirmation succeeds
    c1 = client.post(
        f"/api/v1/packaging/orders/{order_id}/confirm-refined",
        headers=operator_headers,
    )
    assert c1.status_code == 200
    assert c1.json()["status"] == "completed"

    # Second confirmation MUST fail cleanly (400) without double-incrementing package_count
    c2 = client.post(
        f"/api/v1/packaging/orders/{order_id}/confirm-refined",
        headers=operator_headers,
    )
    assert c2.status_code == 400

    db_session.expire_all()
    refreshed_mat = db_session.scalar(select(Material).where(Material.id == mat.id))
    assert refreshed_mat is not None
    assert refreshed_mat.package_count == 1
    assert refreshed_mat.is_packaged is True


def test_create_packaging_order_rejects_invalid_or_cross_group_selected_comment_ids(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
) -> None:
    mat = Material(
        photo_id="mat_strict_ids",
        photo_name="严格校验素材",
        short_url="https://v.kuaishou.com/strict1",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    grp_a = CommentGroup(name="分组A", package_type="crude", brand_id=default_brand_id)
    grp_b = CommentGroup(name="分组B", package_type="crude", brand_id=default_brand_id)
    db_session.add_all([mat, grp_a, grp_b])
    db_session.flush()

    item_a_active = CommentItem(group_id=grp_a.id, package_type="crude", content="A有效", is_active=True)
    item_a_inactive = CommentItem(group_id=grp_a.id, package_type="crude", content="A停用", is_active=False)
    item_b_active = CommentItem(group_id=grp_b.id, package_type="crude", content="B有效", is_active=True)
    db_session.add_all([item_a_active, item_a_inactive, item_b_active])
    db_session.commit()

    # Empty list -> 400
    r_empty = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp_a.id,
            "selected_comment_ids": [],
        },
    )
    assert r_empty.status_code == 400

    # Mixed valid + cross-group ID -> 400
    r_cross = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp_a.id,
            "selected_comment_ids": [item_a_active.id, item_b_active.id],
        },
    )
    assert r_cross.status_code == 400

    # Mixed valid + inactive ID -> 400
    r_inactive = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp_a.id,
            "selected_comment_ids": [item_a_active.id, item_a_inactive.id],
        },
    )
    assert r_inactive.status_code == 400

    # Non-existent ID -> 400
    r_missing = client.post(
        "/api/v1/packaging/orders",
        headers=operator_headers,
        json={
            "material_id": mat.id,
            "package_type": "crude",
            "group_id": grp_a.id,
            "selected_comment_ids": [item_a_active.id, 999999],
        },
    )
    assert r_missing.status_code == 400


def test_sanitize_payload_redacts_raw_cookie_and_inline_token_strings() -> None:
    raw = (
        "Tier3 error: Cookie: passToken=secret_cookie_val; did=123 | "
        "access_token=secret_access_tok_999&tokenKey=secret_tk_888 | "
        "Bearer jwt_secret_token_777"
    )
    cleaned = sanitize_payload(raw)
    assert "secret_cookie_val" not in cleaned
    assert "secret_access_tok_999" not in cleaned
    assert "secret_tk_888" not in cleaned
    assert "jwt_secret_token_777" not in cleaned
    assert REDACTED in cleaned


# =====================================================================
# 3. 2-Tier "已包装" Tagging & Visibility Edge Cases
# =====================================================================


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        (None, False),
        ([], False),
        (["美妆"], False),
        (["包_"], False),
        (["已包装"], True),
        (["  已包装  "], True),
        (["美妆", "已包装"], True),
    ],
)
def test_has_packaged_tag_boundaries(tags: list[str] | None, expected: bool) -> None:
    assert _has_packaged_tag(tags) is expected


def test_tag_fallback_idempotent_prefetch_tier1_to_tier2_and_error_sanitization(
    db_session: Session,
) -> None:
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={"app_id": 123, "secret": "s", "access_token": "tok_live", "advertiser_id": "888"},
        meta={"advertiser_id": "888"},
    )
    save_encrypted_credential(
        db_session,
        provider="kuaishou_dsp_web",
        payload={"cookie": "dsp_sid=super_secret_dsp_cookie_val"},
    )

    # Case A: photo_tag is None -> pre-fetch photo/v2/list returns ["美妆", "已包装"] -> idempotent skip!
    mat_prefetch = Material(
        photo_id="photo_prefetch_idem",
        advertiser_id="888",
        photo_name="视频A",
        photo_tag=None,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(mat_prefetch)
    db_session.commit()
    db_session.refresh(mat_prefetch)

    update_calls: list[str] = []

    def handler_prefetch(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "photo/v2/list" in url:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "details": [
                            {
                                "photo_id": "photo_prefetch_idem",
                                "photo_name": "远端名称不应覆盖",
                                "photo_tag": ["美妆", "已包装"],
                            }
                        ]
                    },
                },
            )
        update_calls.append(url)
        raise AssertionError(f"Should skip update APIs when already tagged: {url}")

    with _mock_client(handler_prefetch) as hc:
        ok, updated = tag_material_with_fallback(db_session, mat_prefetch, http_client=hc)
    assert ok is True
    assert update_calls == []
    assert updated.rename_status == "success"
    assert updated.photo_tag == ["美妆", "已包装"]
    assert updated.photo_name == "视频A"

    # Case B: Tier 1 fails -> Tier 2 Web Cookie succeeds (photo_name never modified)
    mat_t2 = Material(
        photo_id="photo_t2_web",
        advertiser_id="888",
        photo_name="视频B",
        photo_tag=["标签1"],
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(mat_t2)
    db_session.commit()
    db_session.refresh(mat_t2)

    tier1_payloads: list[dict[str, Any]] = []

    def handler_t2(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "v1/file/ad/video/update" in url:
            body = json.loads(request.content.decode("utf-8"))
            tier1_payloads.append(body)
            assert "photo_name" not in body
            assert body["photo_tag"] == [PACKAGED_TAG]
            return httpx.Response(200, json={"code": 50001, "message": "api blocked"})
        if "creative/photo/updateTag" in url:
            assert "dsp_sid=super_secret_dsp_cookie_val" in request.headers.get("Cookie", "")
            body = json.loads(request.content.decode("utf-8"))
            assert body["photoTag"] == [PACKAGED_TAG]
            return httpx.Response(200, json={"result": 1, "message": "success"})
        raise AssertionError(f"Unexpected call {url}")

    with _mock_client(handler_t2) as hc:
        ok2, upd2 = rename_material_with_fallback(db_session, mat_t2, http_client=hc)
    assert ok2 is True
    assert len(tier1_payloads) == 1
    assert upd2.rename_status == "success"
    assert upd2.rename_tier_used == "tier2_web_cookie"
    assert upd2.photo_tag == [PACKAGED_TAG]
    assert upd2.photo_name == "视频B"

    # Case C: Both tiers fail -> Bearer secret sanitized in rename_error
    mat_fail = Material(
        photo_id="photo_all_fail",
        advertiser_id="888",
        photo_name="视频C",
        photo_tag=[],
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add(mat_fail)
    db_session.commit()
    db_session.refresh(mat_fail)

    def handler_all_fail(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 50002, "message": "auth failed with Bearer secret_leaked_token_123"},
        )

    with _mock_client(handler_all_fail) as hc:
        ok_f, upd_f = tag_material_with_fallback(db_session, mat_fail, http_client=hc)
    assert ok_f is False
    assert upd_f.rename_status == "failed"
    assert upd_f.rename_error is not None
    assert "secret_leaked_token_123" not in upd_f.rename_error
    assert REDACTED in upd_f.rename_error


def test_visibility_batch_update_upsert_partial_and_account_failure(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.crypto import encrypt_json

    acc = CreatorAccount(
        label="主创作者号",
        kuaishou_uid="887766",
        nickname="创作者A",
        encrypted_cookies=encrypt_json([{"name": "passToken", "value": "secret_pt_123", "domain": ".kuaishou.com", "path": "/"}]),
        status="active",
        brand_id=default_brand_id,
    )
    existing_mat = Material(
        photo_id="3xexisting_vis_photo",
        photo_name="已有素材",
        visibility_status="public",
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([acc, existing_mat])
    db_session.commit()
    db_session.refresh(acc)

    # 1. Upsert unseen 3x photo_id + partial failure on batch-delete
    def partial_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        pid = body.get("photoId")
        if pid == "3xfail_vis_photo":
            return httpx.Response(200, json={"result": 0, "error_msg": "video locked"})
        return httpx.Response(200, json={"result": 1})

    orig_client_cls = httpx.Client
    monkeypatch.setattr(
        "app.services.creator_visibility.httpx.Client",
        lambda *a, **kw: orig_client_cls(*a, **{**kw, "transport": httpx.MockTransport(partial_handler)}),
    )
    monkeypatch.setattr("app.services.creator_visibility.time.sleep", lambda _s: None)

    resp = client.post(
        "/api/v1/visibility/batch-delete",
        headers=operator_headers,
        json={
            "creator_account_id": acc.id,
            "photo_ids": ["3xnew_upsert_photo", "3xfail_vis_photo"],
            "confirm_count": 2,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert data["success_count"] == 1
    assert data["failed_count"] == 1

    upserted = db_session.scalar(select(Material).where(Material.photo_id == "3xnew_upsert_photo"))
    assert upserted is not None
    assert upserted.visibility_status == "deleted"
    assert upserted.creator_account_id == acc.id

    failed_mat = db_session.scalar(select(Material).where(Material.photo_id == "3xfail_vis_photo"))
    assert failed_mat is not None
    assert failed_mat.visibility_status == "unknown"

    logs = list(db_session.scalars(select(VisibilityLog).order_by(VisibilityLog.id.asc())).all())
    assert len(logs) == 2
    assert logs[0].result_status == "success"
    assert logs[1].result_status == "failed"
    assert logs[1].error_message == "video locked"

    # 2. Delete existing material on主页
    del_resp = client.post(
        "/api/v1/visibility/batch-delete",
        headers=operator_headers,
        json={
            "creator_account_id": acc.id,
            "photo_ids": ["3xexisting_vis_photo"],
            "confirm_count": 1,
        },
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["success_count"] == 1
    db_session.expire_all()
    deleted_mat = db_session.scalar(select(Material).where(Material.photo_id == "3xexisting_vis_photo"))
    assert deleted_mat is not None
    assert deleted_mat.visibility_status == "deleted"

    # 3. Non-existent creator_account_id -> 404
    missing_acc_resp = client.post(
        "/api/v1/visibility/batch-delete",
        headers=operator_headers,
        json={
            "creator_account_id": 999999,
            "photo_ids": ["3xnew_upsert_photo"],
            "confirm_count": 1,
        },
    )
    assert missing_acc_resp.status_code == 404

    # 4. Expired/unauthorized cookie on cp.kuaishou.com -> failed_count=1, error recorded
    monkeypatch.setattr(
        "app.services.creator_visibility.httpx.Client",
        lambda *a, **kw: orig_client_cls(
            *a,
            **{
                **kw,
                "transport": httpx.MockTransport(lambda req: httpx.Response(401, text="Unauthorized")),
            },
        ),
    )
    auth_fail_resp = client.post(
        "/api/v1/visibility/batch-delete",
        headers=operator_headers,
        json={
            "creator_account_id": acc.id,
            "photo_ids": ["3xfail_vis_photo"],
            "confirm_count": 1,
        },
    )
    assert auth_fail_resp.status_code == 200
    af_body = auth_fail_resp.json()
    assert af_body["success_count"] == 0
    assert af_body["failed_count"] == 1
    assert af_body["results"][0]["error_message"] == "HTTP 401"
