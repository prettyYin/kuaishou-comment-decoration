from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.notification import InAppNotification
from app.models.packaging import AutoPackagingRule, Material, PackagingOrder
from app.models.system import KuaishouOAuthAccount
from app.services import auto_packaging as auto_pkg_svc
from app.services import packaging as pkg_svc


def _make_rule(db: Session, brand_id: int, account_id: int, *, name: str = "测试规则") -> AutoPackagingRule:
    rule = AutoPackagingRule(
        name=name,
        brand_id=brand_id,
        oauth_account_ids=[account_id],
        include_keywords=[],
        exclude_keywords=[],
        date_mode="recent_days",
        recent_days=7,
        metric_date_mode="recent_7d",
        metric_filters={},
        metric_sort_by="cost_desc",
        modes_config=[],
        auto_reply_enabled=False,
        enabled=False,
        interval_minutes=30,
        max_materials_per_run=0,
        max_materials_per_day=0,
        min_balance_guard=0,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


def _make_oauth_account(db: Session, brand_id: int) -> KuaishouOAuthAccount:
    from app.core.crypto import encrypt_str

    acc = KuaishouOAuthAccount(
        account_name="测试金牛账户",
        brand_id=brand_id,
        primary_advertiser_id="123456",
        advertiser_ids=["123456"],
        encrypted_access_token=encrypt_str("tok_test"),
        encrypted_refresh_token=encrypt_str("ref_test"),
        status="valid",
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return acc


def test_today_and_total_ordered_count_use_beijing_midnight(
    db_session: Session, default_brand_id: int, monkeypatch
) -> None:
    acc = _make_oauth_account(db_session, default_brand_id)
    rule = _make_rule(db_session, default_brand_id, acc.id, name="小蛮腰")

    # Simulate Beijing time 2026-12-18 05:00:00 (+08:00) -> 2026-12-17 21:00:00 UTC
    # Beijing midnight (2026-12-18 00:00:00 +08:00) is 2026-12-17 16:00:00 UTC
    tz_cn = timezone(timedelta(hours=8))
    fake_now_cn = datetime(2026, 12, 18, 5, 0, 0, tzinfo=tz_cn)
    assert auto_pkg_svc._today_start_naive(fake_now_cn) == datetime(2026, 12, 17, 16, 0, 0)
    monkeypatch.setattr(
        auto_pkg_svc,
        "_today_start_naive",
        lambda now_utc8=None: datetime(2026, 12, 17, 16, 0, 0),
    )

    m_yesterday = Material(photo_id="9001", brand_id=default_brand_id)
    m_today = Material(photo_id="9002", brand_id=default_brand_id)
    m_failed = Material(photo_id="9003", brand_id=default_brand_id)
    m_refunded = Material(photo_id="9004", brand_id=default_brand_id)
    db_session.add_all([m_yesterday, m_today, m_failed, m_refunded])
    db_session.flush()

    db_session.add_all(
        [
            # Dec 17 15:00 Beijing -> 07:00 UTC (yesterday)
            PackagingOrder(
                material_id=m_yesterday.id,
                photo_id="9001",
                short_url_snapshot="https://v.kuaishou.com/9001",
                package_type="like",
                packaging_kind="like",
                comment_count=60,
                customer_sn="sn_9001",
                order_num=60,
                status="completed",
                auto_rule_id=rule.id,
                created_at=datetime(2026, 12, 17, 7, 0, 0),
            ),
            # Dec 18 01:00 Beijing -> Dec 17 17:00 UTC (today!)
            PackagingOrder(
                material_id=m_today.id,
                photo_id="9002",
                short_url_snapshot="https://v.kuaishou.com/9002",
                package_type="like",
                packaging_kind="like",
                comment_count=60,
                customer_sn="sn_9002",
                order_num=60,
                status="completed",
                auto_rule_id=rule.id,
                created_at=datetime(2026, 12, 17, 17, 0, 0),
            ),
            # Failed & refunded should be excluded from both counts
            PackagingOrder(
                material_id=m_failed.id,
                photo_id="9003",
                short_url_snapshot="https://v.kuaishou.com/9003",
                package_type="like",
                packaging_kind="like",
                comment_count=60,
                customer_sn="sn_9003",
                order_num=60,
                status="failed",
                auto_rule_id=rule.id,
                created_at=datetime(2026, 12, 17, 18, 0, 0),
            ),
            PackagingOrder(
                material_id=m_refunded.id,
                photo_id="9004",
                short_url_snapshot="https://v.kuaishou.com/9004",
                package_type="like",
                packaging_kind="like",
                comment_count=60,
                customer_sn="sn_9004",
                order_num=60,
                status="refunded",
                auto_rule_id=rule.id,
                created_at=datetime(2026, 12, 17, 18, 0, 0),
            ),
        ]
    )
    db_session.commit()

    assert auto_pkg_svc.get_rule_today_ordered_count(db_session, rule.id) == 1
    assert auto_pkg_svc.get_rule_total_ordered_count(db_session, rule.id) == 2


def test_scan_skips_shielded_photo_status_and_local_hidden_in_both_modes(
    db_session: Session, default_brand_id: int, monkeypatch
) -> None:
    acc = _make_oauth_account(db_session, default_brand_id)
    rule_a = _make_rule(db_session, default_brand_id, acc.id, name="ModeA屏蔽过滤")
    rule_a.metric_filters = {"order_count": {"min": 1}}
    rule_b = _make_rule(db_session, default_brand_id, acc.id, name="ModeB屏蔽过滤")
    db_session.commit()

    db_session.add(
        Material(photo_id="pid_local_hidden", brand_id=default_brand_id, visibility_status="hidden")
    )
    db_session.commit()

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    def fake_metrics(*args, **kwargs):
        return {
            "metrics_by_photo_id": {
                "pid_ok": {"order_count": 3, "cost_total": 50.0, "advertiser_id": "123456"},
                "pid_shield_14": {"order_count": 5, "cost_total": 80.0, "advertiser_id": "123456"},
                "pid_shield_2": {"order_count": 4, "cost_total": 60.0, "advertiser_id": "123456"},
                "pid_local_hidden": {"order_count": 6, "cost_total": 90.0, "advertiser_id": "123456"},
            },
            "start_date": "2026-12-11",
            "end_date": "2026-12-17",
            "warnings": [],
            "errors": [],
        }

    def fake_fetch_meta(db, pids, **kwargs):
        assert "pid_local_hidden" not in pids
        return {
            "pid_ok": {
                "photo_name": "正常视频",
                "photo_tag": [],
                "photo_status": 1,
                "create_time": now_ms - 1000,
            },
            "pid_shield_14": {
                "photo_name": "已屏蔽视频14",
                "photo_tag": [],
                "photo_status": 14,
                "create_time": now_ms - 1000,
            },
            "pid_shield_2": {
                "photo_name": "已屏蔽视频2",
                "photo_tag": [],
                "photo_status": 2,
                "create_time": now_ms - 1000,
            },
        }

    def fake_browse(*args, **kwargs):
        return {
            "items": [
                {"photo_id": "pid_ok", "photo_name": "正常", "photo_tag": [], "photo_status": 1},
                {"photo_id": "pid_shield_14", "photo_name": "屏蔽14", "photo_tag": [], "photo_status": 14},
                {"photo_id": "pid_shield_2", "photo_name": "屏蔽2", "photo_tag": [], "photo_status": 2},
                {"photo_id": "pid_local_hidden", "photo_name": "本地隐藏", "photo_tag": [], "photo_status": 1},
            ],
            "total": 4,
        }

    monkeypatch.setattr(auto_pkg_svc, "fetch_account_photo_metrics", fake_metrics)
    monkeypatch.setattr(auto_pkg_svc, "fetch_photo_metadata", fake_fetch_meta)
    monkeypatch.setattr(auto_pkg_svc, "browse_esp_video_library", fake_browse)

    res_a = auto_pkg_svc.scan_rule_candidates(db_session, rule_a)
    assert [it["photo_id"] for it in res_a["matched_items"]] == ["pid_ok"]

    res_b = auto_pkg_svc.scan_rule_candidates(db_session, rule_b)
    assert [it["photo_id"] for it in res_b["matched_items"]] == ["pid_ok"]


def test_execute_auto_rule_silently_skips_permanent_short_url_failure_and_recovers(
    db_session: Session, default_brand_id: int, monkeypatch
) -> None:
    acc = _make_oauth_account(db_session, default_brand_id)
    rule = _make_rule(db_session, default_brand_id, acc.id, name="兜底跳过测试")

    monkeypatch.setattr(auto_pkg_svc, "_fetch_yunyeka_balance", lambda db, http_client=None: None)
    monkeypatch.setattr(
        auto_pkg_svc,
        "scan_rule_candidates",
        lambda db, r, http_client=None: {
            "scanned_count": 1,
            "skipped_packaged_count": 0,
            "matched_items": [
                {
                    "photo_id": "pid_perm_hidden",
                    "photo_name": "主页屏蔽视频",
                    "oauth_account_id": acc.id,
                    "advertiser_id": "123456",
                    "metrics": {"cost_total": 10.0},
                }
            ],
            "estimated_cost_per_material": 0,
            "total_estimated_cost": 0,
            "warnings": [],
            "errors": [],
        },
    )

    def fake_batch_lookup_perm(db, pids, **kwargs):
        m = Material(photo_id=pids[0], photo_name="主页屏蔽视频", brand_id=default_brand_id)
        db.add(m)
        db.commit()
        db.refresh(m)
        return {
            "items": [m],
            "errors": {
                pids[0]: "该素材暂无法生成快手短链（可能已删除、仅自己可见或未公开发布）"
            },
        }

    monkeypatch.setattr(auto_pkg_svc, "batch_lookup_materials", fake_batch_lookup_perm)

    run1 = auto_pkg_svc.execute_auto_rule(db_session, rule, trigger_type="manual", async_queue=False)
    assert run1.status == "success"
    assert run1.failed_order_count == 0
    assert run1.details and run1.details[0]["status"] == "skipped_unavailable"

    mat = db_session.scalar(select(Material).where(Material.photo_id == "pid_perm_hidden"))
    assert mat is not None and mat.visibility_status == "hidden"

    # No auto_packaging_error notification created
    err_notif = db_session.scalar(
        select(InAppNotification).where(InAppNotification.category == "auto_packaging_error")
    )
    assert err_notif is None

    # Transient rate limit error MUST still fail and NOT mark visibility_status='hidden'
    def fake_batch_lookup_transient(db, pids, **kwargs):
        m = Material(photo_id=pids[0], photo_name="限流视频", brand_id=default_brand_id)
        db.add(m)
        db.commit()
        db.refresh(m)
        return {
            "items": [m],
            "errors": {pids[0]: "数据服务并发限流 (HTTP 429): too many requests"},
        }

    monkeypatch.setattr(auto_pkg_svc, "batch_lookup_materials", fake_batch_lookup_transient)
    monkeypatch.setattr(
        auto_pkg_svc,
        "scan_rule_candidates",
        lambda db, r, http_client=None: {
            "scanned_count": 1,
            "skipped_packaged_count": 0,
            "matched_items": [
                {
                    "photo_id": "pid_rate_limit",
                    "photo_name": "限流视频",
                    "oauth_account_id": acc.id,
                    "advertiser_id": "123456",
                    "metrics": {"cost_total": 10.0},
                }
            ],
            "estimated_cost_per_material": 0,
            "total_estimated_cost": 0,
            "warnings": [],
            "errors": [],
        },
    )
    run2 = auto_pkg_svc.execute_auto_rule(db_session, rule, trigger_type="manual", async_queue=False)
    assert run2.status == "failed"
    assert run2.failed_order_count == 1
    mat_rl = db_session.scalar(select(Material).where(Material.photo_id == "pid_rate_limit"))
    assert mat_rl is not None and mat_rl.visibility_status == "unknown"

    # Manual short URL refresh recovers 'hidden' -> 'public'
    monkeypatch.setattr(
        pkg_svc,
        "generate_share_short_url",
        lambda db, pid, http_client=None: ("https://v.kuaishou.com/recovered", "恢复文案"),
    )
    recovered = pkg_svc.refresh_material_short_url(db_session, "pid_perm_hidden")
    assert recovered.visibility_status == "public"
    assert recovered.short_url == "https://v.kuaishou.com/recovered"
