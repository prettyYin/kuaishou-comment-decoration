from __future__ import annotations

import json
from datetime import timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.crypto import encrypt_str
from app.models.auth import Brand
from app.models.base import utcnow_naive
from app.models.live import FeishuNotificationGroup, FeishuSendLog, FeishuWebhook, LiveRoom, LiveStatusLog
from app.models.system import ExternalCredential, KuaishouOAuthAccount, SystemConfig
from app.services.feishu import send_group_text_notification, send_to_webhook
from app.services.live_monitor import (
    DSP_LIVE_KUAISHOP_URL,
    DSP_LIVE_USERINFO_URL,
    apply_probe_result,
    probe_dsp_authorized_batch,
    run_live_monitor_cycle,
)
from app.services.session_guard import (
    SYS_KEY_SESSION_ALERT_ENABLED,
    SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS,
    handle_account_recovered,
)


def _setup_brand_and_feishu(db: Session) -> tuple[Brand, FeishuNotificationGroup, FeishuWebhook]:
    brand = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
    assert brand is not None
    grp = FeishuNotificationGroup(name="测试告警群", brand_id=brand.id, is_active=True)
    db.add(grp)
    db.flush()
    wh = FeishuWebhook(
        group_id=grp.id,
        name="主机器人",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/test-hook"),
        is_active=True,
    )
    db.add(wh)
    db.add(
        SystemConfig(
            key=SYS_KEY_SESSION_ALERT_ENABLED,
            value=True,
            description="test",
        )
    )
    db.add(
        SystemConfig(
            key=SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS,
            value=[grp.id],
            description="test",
        )
    )
    db.commit()
    return brand, grp, wh


def _make_oauth_account(
    db: Session,
    *,
    brand_id: int,
    name: str,
    status: str = "valid",
    token: str = "tok_valid",
    adv_id: str = "1001",
    last_error: str | None = None,
) -> KuaishouOAuthAccount:
    now = utcnow_naive()
    acc = KuaishouOAuthAccount(
        account_name=name,
        brand_id=brand_id,
        encrypted_access_token=encrypt_str(token),
        encrypted_refresh_token=encrypt_str("ref_tok"),
        access_token_expires_at=now + timedelta(hours=10),
        refresh_token_expires_at=now + timedelta(days=20),
        advertiser_ids=[adv_id],
        primary_advertiser_id=adv_id,
        status=status,
        last_error=last_error,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return acc


def test_expired_oauth_pauses_bound_room_alerts_once_and_keeps_valid_account_running(
    db_session: Session, monkeypatch
) -> None:
    brand, grp, _wh = _setup_brand_and_feishu(db_session)
    valid_acc = _make_oauth_account(db_session, brand_id=brand.id, name="小蛮腰", status="valid", token="tok_ok", adv_id="1001")
    expired_acc = _make_oauth_account(
        db_session,
        brand_id=brand.id,
        name="胶笔",
        status="expired",
        token="tok_exp",
        adv_id="2002",
        last_error="缺少 refresh_token，请重新扫码授权",
    )

    started_at = utcnow_naive() - timedelta(hours=2)
    room_expired = LiveRoom(
        input_raw="5870398989",
        input_type="kuaishou_id",
        kuaishou_id="3xzvgp6uzzz7m7q",
        user_id="5870398989",
        anchor_name="三资堂彩妆",
        live_url="https://live.kuaishou.com/u/3xzvgp6uzzz7m7q",
        source_type="dsp_authorized",
        brand_id=brand.id,
        oauth_account_id=expired_acc.id,
        feishu_group_id=grp.id,
        is_monitoring=True,
        current_status="live",
        probe_health="ok",
        live_started_at=started_at,
    )
    room_valid = LiveRoom(
        input_raw="999000111",
        input_type="kuaishou_id",
        kuaishou_id="999000111",
        user_id="999000111",
        anchor_name="小蛮腰直播间",
        live_url="https://live.kuaishou.com/u/999000111",
        source_type="dsp_authorized",
        brand_id=brand.id,
        oauth_account_id=None,
        feishu_group_id=grp.id,
        is_monitoring=True,
        current_status="offline",
        probe_health="ok",
    )
    db_session.add_all([room_expired, room_valid])
    db_session.commit()

    feishu_calls: list[dict] = []
    dsp_tokens_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "open.feishu.cn" in url:
            feishu_calls.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"code": 0})
        tok = request.headers.get("Access-Token") or ""
        dsp_tokens_seen.append(tok)
        assert tok == "tok_ok"
        if url == DSP_LIVE_USERINFO_URL:
            return httpx.Response(
                200,
                json={"code": 0, "data": [{"user_id": "999000111", "user_name": "小蛮腰直播间", "living": True}]},
            )
        if url == DSP_LIVE_KUAISHOP_URL:
            return httpx.Response(200, json={"code": 0, "data": []})
        return httpx.Response(404)

    orig_client_cls = httpx.Client
    transport = httpx.MockTransport(handler)
    with orig_client_cls(transport=transport) as client:
        # Patch feishu httpx.Client to use the same MockTransport without recursion
        monkeypatch.setattr("app.services.feishu.httpx.Client", lambda *a, **kw: orig_client_cls(transport=transport))
        summary = run_live_monitor_cycle(db_session, respect_window=False, sleep_between_rooms=False, http_client=client)

    assert summary["checked"] == 2
    assert summary["skipped_paused_auth"] == 0

    db_session.refresh(room_expired)
    db_session.refresh(room_valid)

    # Expired-account room: paused_auth, pre-pause live state & live_started_at preserved, NO offline alert
    assert room_expired.probe_health == "paused_auth"
    assert room_expired.current_status == "live"
    assert room_expired.live_started_at == started_at
    assert "胶笔" in (room_expired.last_error or "")

    # Valid-account room: probed normally & auto-backfilled oauth_account_id
    assert room_valid.oauth_account_id == valid_acc.id
    assert room_valid.probe_health == "ok"

    # Exactly 1 Feishu alert sent (session_expired), ZERO live_end alerts
    assert len(feishu_calls) == 1
    assert "账号登录态失效告警" in feishu_calls[0]["card"]["header"]["title"]["content"]
    assert not any(
        lg.event_type == "live_end"
        for lg in db_session.scalars(select(FeishuSendLog)).all()
    )

    # Second cycle skips already-paused room completely and sends NO duplicate alert
    dsp_tokens_seen.clear()
    with orig_client_cls(transport=transport) as client:
        monkeypatch.setattr("app.services.feishu.httpx.Client", lambda *a, **kw: orig_client_cls(transport=transport))
        summary2 = run_live_monitor_cycle(db_session, respect_window=False, sleep_between_rooms=False, http_client=client)

    assert summary2["skipped_paused_auth"] == 1
    assert summary2["checked"] == 1
    session_expired_alerts = [
        c for c in feishu_calls
        if "账号登录态失效告警" in c["card"]["header"]["title"]["content"]
    ]
    assert len(session_expired_alerts) == 1
    assert not any(
        lg.event_type == "live_end"
        for lg in db_session.scalars(select(FeishuSendLog)).all()
    )


def test_unbound_legacy_room_pauses_instead_of_offline_when_brand_has_expired_oauth(
    db_session: Session, monkeypatch
) -> None:
    brand, grp, _wh = _setup_brand_and_feishu(db_session)
    _make_oauth_account(db_session, brand_id=brand.id, name="小蛮腰", status="valid", token="tok_ok", adv_id="1001")
    _make_oauth_account(db_session, brand_id=brand.id, name="胶笔", status="expired", token="tok_exp", adv_id="2002")

    legacy_room = LiveRoom(
        input_raw="5870398989",
        input_type="kuaishou_id",
        kuaishou_id="3xzvgp6uzzz7m7q",
        user_id="5870398989",
        anchor_name="三资堂彩妆",
        live_url="https://live.kuaishou.com/u/3xzvgp6uzzz7m7q",
        source_type="dsp_authorized",
        brand_id=brand.id,
        oauth_account_id=None,
        feishu_group_id=grp.id,
        is_monitoring=True,
        current_status="live",
        probe_health="ok",
    )
    db_session.add(legacy_room)
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        if "open.feishu.cn" in str(request.url):
            return httpx.Response(200, json={"code": 0})
        return httpx.Response(200, json={"code": 0, "data": []})

    orig_client_cls = httpx.Client
    transport = httpx.MockTransport(handler)
    with orig_client_cls(transport=transport) as client:
        monkeypatch.setattr("app.services.feishu.httpx.Client", lambda *a, **kw: orig_client_cls(transport=transport))
        res = probe_dsp_authorized_batch(db_session, [legacy_room], http_client=client)

    probe_status, _src, detail = res[legacy_room.id]
    assert probe_status == "paused_auth"
    assert "胶笔" in detail["error"]


def test_runtime_402004_refresh_failure_marks_expired_alerts_and_pauses(
    db_session: Session, monkeypatch
) -> None:
    brand, grp, _wh = _setup_brand_and_feishu(db_session)
    db_session.add(
        ExternalCredential(
            provider="kuaishou_open",
            encrypted_payload=encrypt_str(json.dumps({"app_id": 123456, "secret": "test_app_secret"})),
        )
    )
    db_session.commit()
    acc = _make_oauth_account(db_session, brand_id=brand.id, name="胶笔", status="valid", token="tok_stale", adv_id="2002")
    room = LiveRoom(
        input_raw="5870398989",
        input_type="kuaishou_id",
        kuaishou_id="3xzvgp6uzzz7m7q",
        user_id="5870398989",
        anchor_name="三资堂彩妆",
        live_url="https://live.kuaishou.com/u/3xzvgp6uzzz7m7q",
        source_type="dsp_authorized",
        brand_id=brand.id,
        oauth_account_id=acc.id,
        feishu_group_id=grp.id,
        is_monitoring=True,
        current_status="live",
        probe_health="ok",
    )
    db_session.add(room)
    db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "open.feishu.cn" in url:
            return httpx.Response(200, json={"code": 0})
        if "oauth2/authorize/refresh_token" in url:
            return httpx.Response(200, json={"code": 402005, "message": "refresh token错误"})
        return httpx.Response(200, json={"code": 402004, "message": "access token错误"})

    orig_client_cls = httpx.Client
    transport = httpx.MockTransport(handler)
    with orig_client_cls(transport=transport) as client:
        monkeypatch.setattr("app.services.feishu.httpx.Client", lambda *a, **kw: orig_client_cls(transport=transport))
        res = probe_dsp_authorized_batch(db_session, [room], http_client=client)
        st, src, detail = res[room.id]
        apply_probe_result(db_session, room, st, source_used=src, detail=detail, error_detail=detail.get("error"), http_client=client)

    db_session.refresh(acc)
    db_session.refresh(room)
    assert acc.status == "expired"
    assert room.probe_health == "paused_auth"
    assert room.current_status == "live"
    assert any(
        lg.event_type == "session_expired"
        for lg in db_session.scalars(select(FeishuSendLog)).all()
    )


def test_account_recovery_resumes_paused_rooms_and_schedules_reprobe(
    db_session: Session, monkeypatch
) -> None:
    brand, grp, _wh = _setup_brand_and_feishu(db_session)
    acc = _make_oauth_account(db_session, brand_id=brand.id, name="胶笔", status="valid", token="tok_new", adv_id="2002")
    room = LiveRoom(
        input_raw="5870398989",
        input_type="kuaishou_id",
        kuaishou_id="3xzvgp6uzzz7m7q",
        user_id="5870398989",
        anchor_name="三资堂彩妆",
        live_url="https://live.kuaishou.com/u/3xzvgp6uzzz7m7q",
        source_type="dsp_authorized",
        brand_id=brand.id,
        oauth_account_id=acc.id,
        feishu_group_id=grp.id,
        is_monitoring=True,
        current_status="live",
        probe_health="paused_auth",
        last_error="所属授权账号「胶笔」令牌已过期，已暂停监控",
    )
    db_session.add(room)
    db_session.commit()

    scheduled: list[tuple[list[int], int | None]] = []
    monkeypatch.setattr(
        "app.jobs.live_job.schedule_live_rooms_auth_recovery_probe",
        lambda room_ids, account_id=None, delay_sec=2: scheduled.append((list(room_ids), account_id)) or True,
    )

    handle_account_recovered(
        db_session,
        account_kind="kuaishou_oauth",
        account_id=acc.id,
        label=acc.account_name,
        brand_id=acc.brand_id,
    )

    db_session.refresh(room)
    assert room.probe_health == "ok"
    assert room.last_error is None
    assert room.current_status == "live"
    assert scheduled == [([room.id], acc.id)]
    assert any(
        lg.event_type == "auth_resumed"
        for lg in db_session.scalars(select(LiveStatusLog).where(LiveStatusLog.room_id == room.id)).all()
    )


def test_feishu_push_disabled_intercepts_http_and_logs_dry_run(
    db_session: Session, monkeypatch
) -> None:
    _brand, grp, wh = _setup_brand_and_feishu(db_session)
    monkeypatch.setattr(settings, "FEISHU_PUSH_ENABLED", False)

    ok, resp_text = send_to_webhook(
        db_session,
        wh,
        {
            "anchor_name": "三资堂彩妆",
            "account_id": "3xzvgp6uzzz7m7q",
            "event_time": utcnow_naive(),
            "duration_seconds": 120,
            "live_url": "https://live.kuaishou.com/u/3xzvgp6uzzz7m7q",
        },
        event_type="live_end",
    )
    assert ok is True
    assert "[DRY_RUN]" in resp_text

    res = send_group_text_notification(
        db_session,
        grp.id,
        title="测试拦截",
        lines=["line 1"],
        event_type="session_expired",
    )
    assert len(res) == 1
    assert res[0][1] is True
    assert "[DRY_RUN]" in res[0][2]
    logs = list(db_session.scalars(select(FeishuSendLog)).all())
    assert len(logs) == 2


def test_serialize_room_reflects_expired_oauth_realtime(db_session: Session) -> None:
    from app.api.v1.live import _serialize_room

    brand, grp, _wh = _setup_brand_and_feishu(db_session)
    acc = _make_oauth_account(
        db_session,
        brand_id=brand.id,
        name="胶笔",
        status="expired",
        token="tok_exp",
        adv_id="2002",
    )
    room = LiveRoom(
        input_raw="5870398989",
        input_type="kuaishou_id",
        kuaishou_id="3xzvgp6uzzz7m7q",
        user_id="5870398989",
        anchor_name="三资堂彩妆",
        live_url="https://live.kuaishou.com/u/3xzvgp6uzzz7m7q",
        source_type="dsp_authorized",
        brand_id=brand.id,
        oauth_account_id=acc.id,
        feishu_group_id=grp.id,
        is_monitoring=True,
        current_status="offline",
        probe_health="ok",
        last_error=None,
    )
    db_session.add(room)
    db_session.commit()
    db_session.refresh(room)

    out = _serialize_room(db_session, room, {grp.id: grp.name})
    assert out.probe_health == "paused_auth"
    assert out.oauth_account_name == "胶笔"
    assert "胶笔" in (out.last_error or "")
