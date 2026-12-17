from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy.orm import Session

import app.services.auto_packaging as auto_pkg_svc
import app.services.session_guard as session_guard_svc
import app.services.yunyeka as yunyeka_svc
from app.config import settings
from app.core.crypto import encrypt_str
from app.models.live import FeishuNotificationGroup, FeishuWebhook
from app.models.packaging import (
    AutoPackagingRule,
    Material,
    YunyekaGoodsMapping,
)
from app.models.system import SystemConfig
from app.services.feishu import build_live_card_payload
from app.services.packaging import create_packaging_order


def _setup_feishu_group(db: Session, name: str = "测试告警群") -> FeishuNotificationGroup:
    grp = FeishuNotificationGroup(name=name, is_active=True)
    db.add(grp)
    db.flush()
    wh = FeishuWebhook(
        group_id=grp.id,
        name="Mock Webhook",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/mock"),
        is_active=True,
    )
    db.add(wh)
    db.commit()
    db.refresh(grp)
    return grp


def test_prescan_balance_paused_rule_resumes_immediately_on_recharge(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    grp = _setup_feishu_group(db_session)
    db_session.add_all(
        [
            SystemConfig(key="yunyeka_balance_alert_enabled", value=True),
            SystemConfig(key="yunyeka_balance_alert_threshold", value=50),
            SystemConfig(key="yunyeka_balance_alert_feishu_group_ids", value=[grp.id]),
        ]
    )
    mapping = YunyekaGoodsMapping(
        goods_id=15,
        goods_name="快手点赞",
        display_name="快手点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=1,
        goods_price=Decimal("0.050000"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=1,
        raw_params=[],
        field_mapping={},
        is_default_crude=True,
    )
    db_session.add(mapping)
    rule = AutoPackagingRule(
        name="杠铃",
        enabled=True,
        interval_minutes=30,
        modes_config=[{"yunyeka_goods_id": 15, "packaging_kind": "like", "order_num": 60}],
        include_keywords=["杠铃"],
        exclude_keywords=[],
    )
    db_session.add(rule)
    db_session.commit()
    db_session.refresh(rule)

    sent_payloads: list[dict] = []

    def _mock_feishu_handler(request: httpx.Request) -> httpx.Response:
        import json

        sent_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0})

    monkeypatch.setattr(settings, "FEISHU_PUSH_ENABLED", True)
    monkeypatch.setattr(auto_pkg_svc, "_fetch_yunyeka_balance", lambda *_a, **_kw: Decimal("47.71"))

    with httpx.Client(transport=httpx.MockTransport(_mock_feishu_handler)) as client:
        run1 = auto_pkg_svc.execute_auto_rule(
            db_session, rule, trigger_type="scheduled", http_client=client, async_queue=False
        )
    db_session.refresh(rule)
    assert run1.status == "paused_balance"
    assert rule.last_run_status == "paused_balance"
    assert rule.next_run_at is not None

    assert len(sent_payloads) == 1
    card = sent_payloads[0]["card"]
    assert card["header"]["template"] == "red"
    assert card["header"]["title"]["content"] == "嗨创余额不足告警"
    body_text = card["elements"][0]["text"]["content"]
    assert "杠铃" not in card["header"]["title"]["content"]
    assert "0 笔" not in body_text
    assert card["elements"][-2] == {"tag": "hr"}
    assert card["elements"][-1]["tag"] == "note"
    assert card["elements"][-1]["elements"][0]["content"].startswith("红脉工坊 · ")

    # Simulate recharge to 200.00 -> next 60s tick should auto-resume and execute immediately
    monkeypatch.setattr(auto_pkg_svc, "_fetch_yunyeka_balance", lambda *_a, **_kw: Decimal("200.00"))
    scan_calls = 0

    def _fake_scan(_db, _rule, **_kw):
        nonlocal scan_calls
        scan_calls += 1
        return {
            "scanned_count": 0,
            "skipped_packaged_count": 0,
            "matched_items": [],
            "estimated_cost_per_material": Decimal("0.00"),
            "errors": [],
        }

    monkeypatch.setattr(auto_pkg_svc, "scan_rule_candidates", _fake_scan)
    res = auto_pkg_svc.run_due_auto_packaging_rules(db_session)
    db_session.refresh(rule)
    assert res["executed"] == 1
    assert scan_calls == 1
    assert rule.last_run_status == "success"


def test_unified_feishu_cards_across_live_session_and_manual_balance_alert(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 17, 4, 30, 0, tzinfo=timezone.utc)
    for ev, expected_tpl, expected_title in [
        ("live_start", "green", "开播提醒 · 测试主播"),
        ("live_end", "orange", "下播提醒 · 测试主播"),
        ("test", "blue", "通知测试"),
    ]:
        p = build_live_card_payload(
            ev,
            anchor_name="测试主播",
            account_id="123456",
            event_time=now,
            duration_seconds=120,
            live_url="https://live.kuaishou.com/u/test",
        )
        c = p["card"]
        assert c["header"]["template"] == expected_tpl
        assert c["header"]["title"]["content"] == expected_title
        assert c["elements"][-2] == {"tag": "hr"}
        assert c["elements"][-1]["tag"] == "note"
        assert c["elements"][-1]["elements"][0]["content"] == "红脉工坊 · 2026-12-17 12:30:00"

    grp = _setup_feishu_group(db_session, "统一卡片群")
    db_session.add_all(
        [
            SystemConfig(key="session_alert_enabled", value=True),
            SystemConfig(key="session_alert_feishu_group_ids", value=[grp.id]),
            SystemConfig(key="yunyeka_balance_alert_enabled", value=True),
            SystemConfig(key="yunyeka_balance_alert_threshold", value=50),
            SystemConfig(key="yunyeka_balance_alert_feishu_group_ids", value=[grp.id]),
        ]
    )
    db_session.commit()

    captured: list[dict] = []

    def _capture_send(
        _db,
        _gid,
        *,
        title: str,
        lines: list[str],
        event_type: str = "auto_packaging",
        template: str | None = None,
        action_button=None,
        event_time=None,
        http_client=None,
    ):
        captured.append(
            {
                "title": title,
                "lines": lines,
                "event_type": event_type,
                "template": template,
            }
        )
        return []

    monkeypatch.setattr("app.services.feishu.send_group_text_notification", _capture_send)
    monkeypatch.setattr(auto_pkg_svc, "send_group_text_notification", _capture_send)

    session_guard_svc.handle_account_expired(
        db_session,
        account_kind="kuaishou_oauth",
        account_id=99,
        label="测试授权号",
        error_msg="access token过期",
    )
    session_guard_svc.handle_account_recovered(
        db_session,
        account_kind="kuaishou_oauth",
        account_id=99,
        label="测试授权号",
    )
    assert captured[0]["title"] == "账号登录态失效告警"
    assert captured[0]["template"] == "red"
    assert captured[1]["title"] == "账号登录态已恢复"
    assert captured[1]["template"] == "green"

    # Manual order failing due to insufficient Yunyeka balance triggers unified alert once
    mat = Material(
        photo_id="999000111222",
        photo_name="手动测试素材",
        short_url="https://v.kuaishou.com/manual",
        rename_status="success",
    )
    mapping = YunyekaGoodsMapping(
        goods_id=15,
        goods_name="快手点赞",
        display_name="快手点赞",
        packaging_kind="like",
        requires_comments=False,
        goods_type=1,
        goods_price=Decimal("0.050000"),
        goods_min_num=10,
        goods_max_num=1000,
        goods_beishu=1,
        raw_params=[],
        field_mapping={},
        is_default_crude=True,
    )
    db_session.add_all([mat, mapping])
    db_session.commit()

    def _fail_balance(*_a, **_kw):
        raise yunyeka_svc.YunyekaError("嗨创账户余额不足，请先充值")

    monkeypatch.setattr(yunyeka_svc, "create_order_with_failover", _fail_balance)
    monkeypatch.setattr(auto_pkg_svc, "_fetch_yunyeka_balance", lambda *_a, **_kw: Decimal("12.34"))

    ord1 = create_packaging_order(
        db_session,
        material_id=mat.id,
        package_type="crude",
        packaging_kind="like",
        yunyeka_goods_id=15,
        order_num=60,
        auto_tag=False,
    )
    ord2 = create_packaging_order(
        db_session,
        material_id=mat.id,
        package_type="crude",
        packaging_kind="like",
        yunyeka_goods_id=15,
        order_num=60,
        auto_tag=False,
    )
    assert ord1.status == "failed"
    assert ord2.status == "failed"
    bal_alerts = [c for c in captured if c["event_type"] == "balance_low"]
    assert len(bal_alerts) == 1
    assert bal_alerts[0]["title"] == "嗨创余额不足告警"
    assert bal_alerts[0]["template"] == "red"
