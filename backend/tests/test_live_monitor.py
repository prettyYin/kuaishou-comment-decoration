from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.live import FeishuNotificationGroup, FeishuSendLog, FeishuWebhook, LiveRoom, LiveStatusLog
from app.models.system import SystemConfig
from app.services.feishu import build_live_card_payload, compute_feishu_sign
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.live_monitor import (
    apply_probe_result,
    is_within_monitor_window,
    parse_live_input,
    probe_dsp_authorized_batch,
    probe_public_web_room,
    run_live_monitor_cycle,
)


def _mock_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_parse_live_input_all_modes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "v.kuaishou.com" in str(request.url):
            return httpx.Response(
                302,
                headers={"Location": "https://live.kuaishou.com/u/ks_redirect_777"},
            )
        return httpx.Response(
            200,
            text='<html><head><title>主播小美 - 快手直播</title></head><body>{"userName":"主播小美"}</body></html>',
        )

    with _mock_client(handler) as hc:
        # 1. Plain Kuaishou ID
        r1 = parse_live_input("@123456789", http_client=hc)
        assert r1["input_type"] == "kuaishou_id"
        assert r1["kuaishou_id"] == "123456789"
        assert r1["live_url"] == "https://live.kuaishou.com/u/123456789"
        assert r1["anchor_name"] == "主播小美"

        # 2. Profile URL
        r2 = parse_live_input("https://www.kuaishou.com/profile/3xprofile888", http_client=hc)
        assert r2["input_type"] == "profile_url"
        assert r2["kuaishou_id"] == "3xprofile888"
        assert r2["live_url"] == "https://live.kuaishou.com/u/3xprofile888"

        # 3. Direct Live URL
        r3 = parse_live_input("https://live.kuaishou.com/u/live_room_999", http_client=hc)
        assert r3["input_type"] == "live_url"
        assert r3["kuaishou_id"] == "live_room_999"
        assert r3["live_url"] == "https://live.kuaishou.com/u/live_room_999"

        # 4. v.kuaishou.com short link redirect
        r4 = parse_live_input("https://v.kuaishou.com/short123", http_client=hc)
        assert r4["kuaishou_id"] == "ks_redirect_777"
        assert r4["live_url"] == "https://live.kuaishou.com/u/ks_redirect_777"


def test_dsp_authorized_probe_and_error_isolation(db_session: Session) -> None:
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={
            "app_id": 123456,
            "secret": "sec",
            "access_token": "tok_dsp_live",
            "advertiser_id": "9001",
        },
        meta={"advertiser_id": "9001"},
    )

    r_live = LiveRoom(
        input_raw="uid_1",
        input_type="kuaishou_id",
        kuaishou_id="uid_1",
        user_id="uid_1",
        anchor_name="主播A",
        live_url="https://live.kuaishou.com/u/uid_1",
        source_type="dsp_authorized",
    )
    r_off = LiveRoom(
        input_raw="uid_2",
        input_type="kuaishou_id",
        kuaishou_id="uid_2",
        user_id="uid_2",
        anchor_name="主播B",
        live_url="https://live.kuaishou.com/u/uid_2",
        source_type="dsp_authorized",
    )
    db_session.add_all([r_live, r_off])
    db_session.commit()

    called_urls: list[str] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        assert request.headers.get("Access-Token") == "tok_dsp_live"
        if "/mapi/live/userInfo/list" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [{"user_id": "uid_1", "living_status": 3, "user_name": "达人甲"}],
                },
            )
        if "/map/live/userInfo/kuaishop/list" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"list": [{"user_id": "uid_2", "living_status": 1}]},
                },
            )
        return httpx.Response(404)

    with _mock_client(ok_handler) as hc:
        res = probe_dsp_authorized_batch(db_session, [r_live, r_off], http_client=hc)

    assert any("/mapi/live/userInfo/list" in u for u in called_urls)
    assert any("/map/live/userInfo/kuaishop/list" in u for u in called_urls)
    assert res[r_live.id][0] == "live"
    assert r_live.anchor_name == "达人甲"
    assert res[r_off.id][0] == "offline"

    # DSP API failure -> check_error (NEVER offline)
    def err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 402004, "message": "token invalid"})

    with _mock_client(err_handler) as hc:
        err_res = probe_dsp_authorized_batch(db_session, [r_live], http_client=hc)
    assert err_res[r_live.id][0] == "check_error"


def test_public_web_staggered_delay_cookie_and_sandbase_fallback(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_encrypted_credential(
        db_session,
        provider="sandbase",
        payload={"api_key": "sk-test-sandbase-key"},
    )

    rooms = [
        LiveRoom(
            input_raw="pub_1",
            input_type="kuaishou_id",
            kuaishou_id="pub_1",
            user_id="pub_1",
            anchor_name="公开1",
            live_url="https://live.kuaishou.com/u/pub_1",
            source_type="public_web",
            sandbase_fallback_enabled=False,
        ),
        LiveRoom(
            input_raw="pub_2",
            input_type="kuaishou_id",
            kuaishou_id="pub_2",
            user_id="pub_2",
            anchor_name="公开2",
            live_url="https://live.kuaishou.com/u/pub_2",
            source_type="public_web",
            sandbase_fallback_enabled=True,
        ),
        LiveRoom(
            input_raw="pub_3",
            input_type="kuaishou_id",
            kuaishou_id="pub_3",
            user_id="pub_3",
            anchor_name="公开3",
            live_url="https://live.kuaishou.com/u/pub_3",
            source_type="public_web",
            sandbase_fallback_enabled=False,
        ),
    ]
    db_session.add_all(rooms)
    db_session.commit()

    sleep_delays: list[float] = []
    monkeypatch.setattr(
        "app.services.live_monitor.time.sleep",
        lambda sec: sleep_delays.append(float(sec)),
    )

    seen_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "live.kuaishou.com/u/pub_1" in url:
            seen_cookies.append(request.headers.get("Cookie"))
            return httpx.Response(200, text="x" * 600 + '{"isLive": true}')
        if "live.kuaishou.com/u/pub_2" in url:
            seen_cookies.append(request.headers.get("Cookie"))
            # Anti-bot block -> triggers SandBase fallback
            return httpx.Response(403, text="captcha security-check")
        if "api.sandbase.ai/v1/api/kuaishou/app/user-live-info" in url:
            return httpx.Response(
                200,
                json={
                    "outputs": [
                        {
                            "data": {
                                "dynamicIconV2": {"isLive": True},
                                "userInfo": {"name": "兜底主播2"},
                            }
                        }
                    ]
                },
            )
        if "live.kuaishou.com/u/pub_3" in url:
            return httpx.Response(503, text="service unavailable")
        return httpx.Response(404)

    with _mock_client(handler) as hc:
        summary = run_live_monitor_cycle(
            db_session,
            respect_window=False,
            sleep_between_rooms=True,
            http_client=hc,
        )

    assert summary["checked"] == 3
    assert len(sleep_delays) == 2
    assert all(3.0 <= d <= 7.0 for d in sleep_delays)
    assert len(seen_cookies) == 2

    for r in rooms:
        db_session.refresh(r)
    assert rooms[0].current_status == "live"
    assert rooms[1].current_status == "live"  # via SandBase fallback
    assert rooms[1].anchor_name == "兜底主播2"
    assert rooms[2].probe_health == "error"
    assert rooms[2].current_status == "unknown"  # check_error never becomes offline

    # Direct sandbase_only check
    sb_room = LiveRoom(
        input_raw="sb_only",
        input_type="kuaishou_id",
        kuaishou_id="sb_only",
        user_id="sb_only",
        anchor_name="纯SB",
        live_url="https://live.kuaishou.com/u/sb_only",
        source_type="public_web",
        sandbase_only=True,
    )
    db_session.add(sb_room)
    db_session.commit()

    def sb_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"outputs": [{"data": {"dynamicIconV2": {"isLive": False}}}]},
        )

    with _mock_client(sb_handler) as hc:
        status_val, source_used, _ = probe_public_web_room(db_session, sb_room, http_client=hc)
    assert status_val == "offline"
    assert source_used == "sandbase"


def test_debounce_state_machine_check_error_and_window(db_session: Session) -> None:
    # Monitor window check (09:00-23:00 Asia/Shanghai UTC+8)
    # 02:00 UTC == 10:00 CST (inside)
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 2, 0, 0)) is True
    # 17:00 UTC == 01:00 CST (outside)
    assert is_within_monitor_window(db_session, datetime(2026, 12, 5, 17, 0, 0)) is False

    # Setup Feishu group + 2 webhooks
    grp = FeishuNotificationGroup(name="监控测试组", is_active=True)
    db_session.add(grp)
    db_session.flush()
    from app.core.crypto import encrypt_str

    wh1 = FeishuWebhook(
        group_id=grp.id,
        name="群1",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/mock-1"),
        secret_encrypted=encrypt_str("feishu-sec-123"),
        is_active=True,
    )
    wh2 = FeishuWebhook(
        group_id=grp.id,
        name="群2",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/mock-2"),
        secret_encrypted=None,
        is_active=True,
    )
    db_session.add_all([wh1, wh2])
    db_session.flush()

    room = LiveRoom(
        input_raw="anchor_debounce",
        input_type="kuaishou_id",
        kuaishou_id="anchor_debounce",
        user_id="anchor_debounce",
        anchor_name="防抖测试主播",
        live_url="https://live.kuaishou.com/u/anchor_debounce",
        source_type="public_web",
        feishu_group_id=grp.id,
        debounce_threshold=2,
    )
    db_session.add(room)
    db_session.commit()

    sent_payloads: list[tuple[str, dict[str, Any]]] = []

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        sent_payloads.append((str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    t0 = datetime(2026, 12, 5, 2, 0, 0)
    with _mock_client(feishu_handler) as hc:
        # 1) unknown -> offline initializes silently (no alert)
        apply_probe_result(db_session, room, "offline", source_used="public_web", now=t0, http_client=hc)
        assert room.current_status == "offline"
        assert len(sent_payloads) == 0

        # 2) 1st live probe -> pending_count=1 (no transition yet)
        t1 = datetime(2026, 12, 5, 2, 2, 0)
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t1, http_client=hc)
        assert room.current_status == "offline"
        assert room.pending_status == "live"
        assert room.pending_count == 1
        assert len(sent_payloads) == 0

        # 3) 2nd live probe -> transitions to live, emits 2 webhook notifications (1 group -> 2 webhooks)
        t2 = datetime(2026, 12, 5, 2, 4, 0)
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t2, http_client=hc)
        assert room.current_status == "live"
        assert room.live_started_at == t2
        assert len(sent_payloads) == 2

        # 4) 1 offline probe -> pending_count=1
        t3 = datetime(2026, 12, 5, 2, 10, 0)
        apply_probe_result(db_session, room, "offline", source_used="public_web", now=t3, http_client=hc)
        assert room.current_status == "live"
        assert room.pending_count == 1

        # 5) check_error while live + pending -> MUST preserve current_status, live_started_at, pending_count!
        t4 = datetime(2026, 12, 5, 2, 12, 0)
        apply_probe_result(
            db_session,
            room,
            "check_error",
            source_used="public_web",
            error_detail="timeout",
            now=t4,
            http_client=hc,
        )
        assert room.current_status == "live"
        assert room.probe_health == "error"
        assert room.live_started_at == t2
        assert room.pending_status == "offline"
        assert room.pending_count == 1
        assert len(sent_payloads) == 2  # NO false offline alert!

        # 6) Probe recovers to live -> resets pending_count, logs recovered, NO duplicate 开播通知!
        t5 = datetime(2026, 12, 5, 2, 14, 0)
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t5, http_client=hc)
        assert room.probe_health == "ok"
        assert room.current_status == "live"
        assert room.pending_count == 0
        assert len(sent_payloads) == 2

        # 7) Two consecutive offline probes (after 1h 2m 5s live) -> emits live_end!
        t6 = datetime(2026, 12, 5, 3, 4, 0)
        t7 = datetime(2026, 12, 5, 3, 6, 5)
        apply_probe_result(db_session, room, "offline", source_used="public_web", now=t6, http_client=hc)
        apply_probe_result(db_session, room, "offline", source_used="public_web", now=t7, http_client=hc)

    assert room.current_status == "offline"
    assert room.live_started_at is None
    assert len(sent_payloads) == 4  # +2 webhooks for live_end

    end_payload_1 = sent_payloads[2][1]
    end_payload_2 = sent_payloads[3][1]
    end_json = json.dumps(end_payload_1, ensure_ascii=False)
    assert "下播时间" in end_json
    assert "疑似下播时间" not in end_json
    assert "1小时2分5秒" in end_json
    assert "防抖测试主播" in end_json
    assert "anchor_debounce" in end_json
    assert "https://live.kuaishou.com/u/anchor_debounce" in end_json
    assert "<at" not in end_json.lower()
    assert "@all" not in end_json.lower()

    # Signed webhook vs unsigned webhook
    assert "sign" in end_payload_1 and "timestamp" in end_payload_1
    expected_sig = compute_feishu_sign(end_payload_1["timestamp"], "feishu-sec-123")
    assert end_payload_1["sign"] == expected_sig
    assert "sign" not in end_payload_2

    # 8) Session deduplication guard: even if room manually has same live_started_at & goes offline, no duplicate alert
    room.current_status = "live"
    room.live_started_at = t2  # same session start as earlier!
    room.debounce_threshold = 1
    db_session.commit()
    with _mock_client(feishu_handler) as hc:
        apply_probe_result(
            db_session,
            room,
            "offline",
            source_used="public_web",
            now=datetime(2026, 12, 5, 3, 8, 0),
            http_client=hc,
        )
    assert len(sent_payloads) == 4  # Deduplicated!

    # Threshold = 3 verification
    room.debounce_threshold = 3
    room.current_status = "offline"
    db_session.commit()
    with _mock_client(feishu_handler) as hc:
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t7, http_client=hc)
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t7, http_client=hc)
        assert room.current_status == "offline"
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t7, http_client=hc)
        assert room.current_status == "live"


def test_live_and_feishu_api_endpoints(
    client: TestClient,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def feishu_handler(request: httpx.Request) -> httpx.Response:
        if "feishu.cn" in str(request.url):
            return httpx.Response(200, json={"StatusCode": 0})
        return httpx.Response(200, text="x" * 600 + '{"isLive": true}')

    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(feishu_handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.feishu.httpx.Client", mocked_client)
    monkeypatch.setattr("app.services.live_monitor.httpx.Client", mocked_client)

    # Create Feishu group
    g_resp = client.post(
        "/api/v1/feishu/groups",
        headers=operator_headers,
        json={
            "name": "运营通知组1",
            "webhooks": [
                {
                    "name": "测试Bot",
                    "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
                    "secret": "my-feishu-secret",
                }
            ],
        },
    )
    assert g_resp.status_code == 201
    group = g_resp.json()
    wh_id = group["webhooks"][0]["id"]
    assert "my-feishu-secret" not in g_resp.text

    # Single webhook test push
    test_resp = client.post(
        f"/api/v1/feishu/webhooks/{wh_id}/test",
        headers=operator_headers,
    )
    assert test_resp.status_code == 200
    assert test_resp.json()["success"] is True

    # Create LiveRoom
    room_resp = client.post(
        "/api/v1/live/rooms",
        headers=operator_headers,
        json={
            "input_raw": "https://live.kuaishou.com/u/api_room_1",
            "source_type": "public_web",
            "feishu_group_id": group["id"],
        },
    )
    assert room_resp.status_code == 201
    room_id = room_resp.json()["id"]

    # Viewer can read rooms & logs, blocked on check-now
    assert client.get("/api/v1/live/rooms", headers=viewer_headers).status_code == 200
    assert (
        client.post(f"/api/v1/live/rooms/{room_id}/check-now", headers=viewer_headers).status_code
        == 403
    )

    check_resp = client.post(
        f"/api/v1/live/rooms/{room_id}/check-now",
        headers=operator_headers,
    )
    assert check_resp.status_code == 200
    assert check_resp.json()["current_status"] == "live"

    logs_resp = client.get(f"/api/v1/live/rooms/{room_id}/logs", headers=viewer_headers)
    assert logs_resp.status_code == 200


def test_feishu_card_contract_direct() -> None:
    payload = build_live_card_payload(
        "live_end",
        anchor_name="主播测试",
        account_id="acc_100",
        event_time=datetime(2026, 12, 5, 10, 0, 0),
        duration_seconds=5025,
        live_url="https://live.kuaishou.com/u/acc_100",
    )
    raw = json.dumps(payload, ensure_ascii=False)
    assert "下播时间" in raw
    assert "疑似下播时间" not in raw
    assert "本场已播时长" in raw
    assert "1小时23分45秒" in raw
    assert "<at" not in raw
    assert "@all" not in raw
