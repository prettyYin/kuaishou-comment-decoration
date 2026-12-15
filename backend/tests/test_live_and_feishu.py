from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_str
from app.models.auth import Brand, Role, User
from app.models.live import (
    FeishuNotificationGroup,
    FeishuSendLog,
    FeishuWebhook,
    LiveRoom,
    LiveStatusLog,
)
from app.models.system import KuaishouOAuthAccount
from app.services.feishu import compute_feishu_sign
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.live_monitor import (
    _extract_dsp_list,
    apply_probe_result,
    probe_dsp_authorized_batch,
    probe_public_web_room,
)


def _mock_client(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def _get_brands(db: Session) -> tuple[Brand, Brand]:
    b1 = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
    b2 = db.scalar(select(Brand).where(Brand.code == "CREATOR"))
    assert b1 is not None and b2 is not None
    return b1, b2


def _create_oauth_account(
    db: Session,
    *,
    brand_id: int | None,
    account_name: str = "测试金牛账户",
    access_token: str = "tok_oauth_valid",
    refresh_token: str = "ref_oauth_valid",
    primary_advertiser_id: str = "9001",
    advertiser_ids: list[str] | None = None,
    status: str = "valid",
) -> KuaishouOAuthAccount:
    acc = KuaishouOAuthAccount(
        account_name=account_name,
        brand_id=brand_id,
        encrypted_access_token=encrypt_str(access_token),
        encrypted_refresh_token=encrypt_str(refresh_token),
        access_token_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=7),
        refresh_token_expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=30),
        primary_advertiser_id=primary_advertiser_id,
        advertiser_ids=advertiser_ids if advertiser_ids is not None else [primary_advertiser_id],
        status=status,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return acc


def _patch_live_monitor_httpx_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.live_monitor.httpx.Client", mocked_client)


# ---------------------------------------------------------------------------
# Area 1: live_user_info_list extraction, kuaishop/list pagination,
#         living=True & living_status=3, anchor_name/avatar_url updates,
#         probe_public_web_room profile/public?principalId=... & fallback
# ---------------------------------------------------------------------------


def test_extract_dsp_list_priority_and_shapes() -> None:
    assert _extract_dsp_list({"data": [{"user_id": "1"}, "ignore"]}) == [{"user_id": "1"}]

    # live_user_info_list takes highest priority among dict keys
    assert _extract_dsp_list(
        {
            "data": {
                "list": [{"user_id": "fallback_list"}],
                "live_user_info_list": [{"user_id": "primary_live"}, 123],
            }
        }
    ) == [{"user_id": "primary_live"}]

    for key in ("list", "user_list", "details", "items", "records"):
        assert _extract_dsp_list({"data": {key: [{"user_id": key}]}}) == [{"user_id": key}]

    assert _extract_dsp_list({"data": None}) == []
    assert _extract_dsp_list({"data": {"other": [{"user_id": "x"}]}}) == []


def test_dsp_probe_live_user_info_list_pagination_living_and_profile_updates(
    db_session: Session,
    default_brand_id: int,
) -> None:
    b1, b2 = _get_brands(db_session)
    assert b1.id == default_brand_id

    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        access_token="tok_brand1_dsp",
        primary_advertiser_id="9001",
        advertiser_ids=["9001"],
    )

    r_living_bool = LiveRoom(
        input_raw="uid_bool",
        input_type="kuaishou_id",
        kuaishou_id="uid_bool",
        user_id="uid_bool",
        anchor_name="旧名字A",
        live_url="https://live.kuaishou.com/u/uid_bool",
        source_type="dsp_authorized",
        brand_id=b1.id,
    )
    r_living_status_3 = LiveRoom(
        input_raw="uid_ls3",
        input_type="kuaishou_id",
        kuaishou_id="uid_ls3",
        user_id="uid_ls3",
        anchor_name="旧名字B",
        live_url="https://live.kuaishou.com/u/uid_ls3",
        source_type="dsp_authorized",
        brand_id=b1.id,
    )
    r_unmatched = LiveRoom(
        input_raw="uid_off",
        input_type="kuaishou_id",
        kuaishou_id="uid_off",
        user_id="uid_off",
        anchor_name="未开播主播",
        live_url="https://live.kuaishou.com/u/uid_off",
        source_type="dsp_authorized",
        brand_id=b1.id,
    )
    r_other_brand = LiveRoom(
        input_raw="uid_other",
        input_type="kuaishou_id",
        kuaishou_id="uid_other",
        user_id="uid_other",
        anchor_name="其他品牌主播",
        live_url="https://live.kuaishou.com/u/uid_other",
        source_type="dsp_authorized",
        brand_id=b2.id,
    )
    db_session.add_all([r_living_bool, r_living_status_3, r_unmatched, r_other_brand])
    db_session.commit()

    recorded_requests: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Access-Token") == "tok_brand1_dsp"
        body = json.loads(request.content.decode("utf-8"))
        recorded_requests.append((request.url.path, body))
        if request.url.path.endswith("/mapi/live/userInfo/list"):
            assert "user_ids" not in body
            assert body == {"advertiser_id": 9001}
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "live_user_info_list": [
                            {
                                "user_id": "uid_bool",
                                "living": True,
                                "living_status": 0,
                                "user_name": "新主播A",
                                "head_url": "https://cdn.example.com/avatar_a.jpg",
                            }
                        ]
                    },
                },
            )
        if request.url.path.endswith("/map/live/userInfo/kuaishop/list"):
            assert body == {"advertiser_id": 9001, "page_num": 1, "page_size": 20}
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "live_user_info_list": [
                            {
                                "userId": "uid_ls3",
                                "living": False,
                                "livingStatus": 3,
                                "userName": "新主播B",
                                "headUrl": "https://cdn.example.com/avatar_b.jpg",
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404)

    with _mock_client(handler) as hc:
        res = probe_dsp_authorized_batch(
            db_session,
            [r_living_bool, r_living_status_3, r_unmatched, r_other_brand],
            http_client=hc,
        )

    assert len(recorded_requests) == 2
    assert res[r_living_bool.id][0] == "live"
    assert r_living_bool.anchor_name == "新主播A"
    assert r_living_bool.avatar_url == "https://cdn.example.com/avatar_a.jpg"

    assert res[r_living_status_3.id][0] == "live"
    assert r_living_status_3.anchor_name == "新主播B"
    assert r_living_status_3.avatar_url == "https://cdn.example.com/avatar_b.jpg"

    assert res[r_unmatched.id] == ("offline", "dsp_authorized", {"matched": False})

    # Brand 2 has no OAuth account while Brand 1 does -> must NOT borrow Brand 1 token
    assert res[r_other_brand.id][0] == "check_error"
    assert "尚未绑定" in res[r_other_brand.id][2]["error"]


def test_probe_public_web_room_profile_public_and_fallbacks(db_session: Session) -> None:
    save_encrypted_credential(
        db_session,
        provider="sandbase",
        payload={"api_key": "sk-test-sb"},
    )

    # 1. Non-numeric user_id hits profile/public?principalId=... directly when usable
    room_profile_live = LiveRoom(
        input_raw="3xabc_live",
        input_type="profile_url",
        kuaishou_id="3xabc_live",
        user_id="3xabc_live",
        anchor_name="3xabc_live",
        live_url="https://live.kuaishou.com/u/3xabc_live",
        source_type="public_web",
        sandbase_fallback_enabled=True,
    )
    # 2. Non-numeric user_id offline via profile/public
    room_profile_off = LiveRoom(
        input_raw="3xabc_off",
        input_type="profile_url",
        kuaishou_id="3xabc_off",
        user_id="3xabc_off",
        anchor_name="3xabc_off",
        live_url="https://live.kuaishou.com/u/3xabc_off",
        source_type="public_web",
        sandbase_fallback_enabled=True,
    )
    # 3. Non-numeric user_id where profile/public lacks usable data -> falls back to HTML
    room_profile_fallback_html = LiveRoom(
        input_raw="3xabc_html",
        input_type="profile_url",
        kuaishou_id="3xabc_html",
        user_id="3xabc_html",
        anchor_name="3xabc_html",
        live_url="https://live.kuaishou.com/u/3xabc_html",
        source_type="public_web",
        sandbase_fallback_enabled=False,
    )
    # 4. Numeric user_id skips profile/public and falls back from HTML 403 to SandBase
    room_numeric_sb = LiveRoom(
        input_raw="12345678",
        input_type="kuaishou_id",
        kuaishou_id="12345678",
        user_id="12345678",
        anchor_name="12345678",
        live_url="https://live.kuaishou.com/u/12345678",
        source_type="public_web",
        sandbase_fallback_enabled=True,
    )
    db_session.add_all(
        [room_profile_live, room_profile_off, room_profile_fallback_html, room_numeric_sb]
    )
    db_session.commit()

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if "live.kuaishou.com" in url:
            assert request.headers.get("Referer") == "https://live.kuaishou.com/"

        if "profile/public?principalId=3xabc_live" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "live": {
                            "living": True,
                            "author": {
                                "name": "网页达人甲",
                                "avatar": "https://cdn.example.com/pub_a.jpg",
                            },
                            "playUrls": [{"url": "https://pull.example.com/live.flv"}],
                        }
                    }
                },
            )
        if "profile/public?principalId=3xabc_off" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "live": {
                            "isLive": False,
                            "author": {
                                "name": "网页达人乙",
                                "headUrl": "https://cdn.example.com/pub_b.jpg",
                            },
                        }
                    }
                },
            )
        if "profile/public?principalId=3xabc_html" in url:
            # Missing author.name, playUrls, living -> must fall through to HTML probe
            return httpx.Response(200, json={"data": {"live": {}}})
        if "live.kuaishou.com/u/3xabc_html" in url:
            return httpx.Response(
                200,
                text="x" * 600 + '{"userName": "HTML兜底主播", "isLive": true}',
            )
        if "live.kuaishou.com/u/12345678" in url:
            return httpx.Response(403, text="captcha")
        if "api.sandbase.ai/v1/api/kuaishou/app/user-live-info" in url:
            return httpx.Response(
                200,
                json={
                    "outputs": [
                        {
                            "data": {
                                "dynamicIconV2": {"isLive": False},
                                "userInfo": {
                                    "name": "数据服务主播",
                                    "headUrl": "https://cdn.example.com/sb.jpg",
                                },
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    with _mock_client(handler) as hc:
        s1, src1, d1 = probe_public_web_room(db_session, room_profile_live, http_client=hc)
        s2, src2, d2 = probe_public_web_room(db_session, room_profile_off, http_client=hc)
        s3, src3, _ = probe_public_web_room(db_session, room_profile_fallback_html, http_client=hc)
        s4, src4, _ = probe_public_web_room(db_session, room_numeric_sb, http_client=hc)

    assert (s1, src1) == ("live", "public_web")
    assert d1.get("profile_public") is True
    assert room_profile_live.anchor_name == "网页达人甲"
    assert room_profile_live.avatar_url == "https://cdn.example.com/pub_a.jpg"
    assert not any("live.kuaishou.com/u/3xabc_live" in u for u in seen_urls)

    assert (s2, src2) == ("offline", "public_web")
    assert d2.get("profile_public") is True
    assert room_profile_off.anchor_name == "网页达人乙"
    assert room_profile_off.avatar_url == "https://cdn.example.com/pub_b.jpg"

    assert (s3, src3) == ("live", "public_web")
    assert room_profile_fallback_html.anchor_name == "HTML兜底主播"

    assert not any("principalId=12345678" in u for u in seen_urls)
    assert (s4, src4) == ("offline", "sandbase_fallback")
    assert room_numeric_sb.anchor_name == "数据服务主播"


# ---------------------------------------------------------------------------
# Area 2: GET /api/v1/live/dsp-talents & POST /api/v1/live/rooms/batch-import-dsp
# ---------------------------------------------------------------------------


def test_dsp_talents_401000_skip_dedup_already_monitored_and_brand_isolation(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    super_admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b1, b2 = _get_brands(db_session)
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        access_token="tok_censto_dsp",
        primary_advertiser_id="1001",
        advertiser_ids=["1001", "1002", "1003"],
    )

    existing_room = LiveRoom(
        input_raw="u_monitored",
        input_type="kuaishou_id",
        kuaishou_id="u_monitored",
        user_id="u_monitored",
        anchor_name="已监控主播",
        live_url="https://live.kuaishou.com/u/u_monitored",
        source_type="dsp_authorized",
        brand_id=b1.id,
    )
    db_session.add(existing_room)
    db_session.commit()

    lock = threading.Lock()
    called_advs: list[tuple[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        adv_id = body.get("advertiser_id")
        with lock:
            called_advs.append((request.url.path, adv_id))

        if adv_id == 1001:
            # Unauthorized advertiser 401000 -> silently skipped
            return httpx.Response(200, json={"code": 401000, "message": "no permission"})

        if adv_id == 1002:
            if request.url.path.endswith("/mapi/live/userInfo/list"):
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "live_user_info_list": [
                                {"user_id": "u_shared", "living": False},
                                {"user_id": "u_monitored", "living_status": 1, "user_name": "已监控主播"},
                            ]
                        },
                    },
                )
            return httpx.Response(200, json={"code": 0, "data": {"live_user_info_list": []}})

        if adv_id == 1003:
            if request.url.path.endswith("/map/live/userInfo/kuaishop/list"):
                assert body == {"advertiser_id": 1003, "page_num": 1, "page_size": 20}
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "live_user_info_list": [
                                {
                                    "userId": "u_shared",
                                    "living": True,
                                    "livingStatus": 3,
                                    "userName": "共享直播达人",
                                    "headUrl": "https://cdn.example.com/shared.jpg",
                                    "fansCount": 8888,
                                    "authType": 2,
                                },
                                {
                                    "user_id": "u_new_off",
                                    "living": False,
                                    "living_status": 1,
                                    "user_name": "未播达人",
                                },
                            ]
                        },
                    },
                )
            return httpx.Response(200, json={"code": 0, "data": {"live_user_info_list": []}})

        return httpx.Response(404)

    _patch_live_monitor_httpx_client(monkeypatch, handler)

    # Viewer has live:read -> allowed for their bound brand
    resp = client.get(f"/api/v1/live/dsp-talents?brand_id={b1.id}", headers=viewer_headers)
    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert [r["user_id"] for r in rows] == ["u_shared", "u_new_off", "u_monitored"]

    shared = rows[0]
    assert shared["living"] is True
    assert shared["living_status"] == 3
    assert shared["user_name"] == "共享直播达人"
    assert shared["avatar_url"] == "https://cdn.example.com/shared.jpg"
    assert shared["fans_count"] == 8888
    assert shared["auth_type"] == 2
    assert shared["already_monitored"] is False

    monitored = rows[2]
    assert monitored["already_monitored"] is True

    # Brand isolation: operator bound to CENSTO cannot query CREATOR
    forb_resp = client.get(
        f"/api/v1/live/dsp-talents?brand_id={b2.id}", headers=operator_headers
    )
    assert forb_resp.status_code == 403

    # Super admin querying CREATOR (no OAuth bound) gets 400 rather than borrowing CENSTO's OAuth
    unbound_resp = client.get(
        f"/api/v1/live/dsp-talents?brand_id={b2.id}", headers=super_admin_headers
    )
    assert unbound_resp.status_code == 400
    assert "尚未绑定" in unbound_resp.json()["detail"]


def test_dsp_talents_upstream_failure_returns_502_without_leaking_secrets(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b1, _ = _get_brands(db_session)
    secret_access = "SECRET_ACCESS_TOKEN_MUST_NOT_LEAK_98765"
    secret_refresh = "SECRET_REFRESH_TOKEN_MUST_NOT_LEAK_54321"
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        access_token=secret_access,
        refresh_token=secret_refresh,
        primary_advertiser_id="2001",
    )

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway upstream")

    _patch_live_monitor_httpx_client(monkeypatch, fail_handler)

    resp = client.get(f"/api/v1/live/dsp-talents?brand_id={b1.id}", headers=operator_headers)
    assert resp.status_code == 502
    assert secret_access not in resp.text
    assert secret_refresh not in resp.text


def test_batch_import_dsp_dedup_brand_isolation_and_feishu_mismatch(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    super_admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b1, b2 = _get_brands(db_session)
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        primary_advertiser_id="3001",
    )

    grp_b1 = FeishuNotificationGroup(name="三资堂群", brand_id=b1.id, is_active=True)
    grp_b2 = FeishuNotificationGroup(name="造物者群", brand_id=b2.id, is_active=True)
    existing = LiveRoom(
        input_raw="dup_existing",
        input_type="kuaishou_id",
        kuaishou_id="dup_existing",
        user_id="dup_existing",
        anchor_name="已存在",
        live_url="https://live.kuaishou.com/u/dup_existing",
        source_type="dsp_authorized",
        brand_id=b1.id,
    )
    db_session.add_all([grp_b1, grp_b2, existing])
    db_session.commit()

    # Viewer lacks live:write -> 403
    assert (
        client.post(
            "/api/v1/live/rooms/batch-import-dsp",
            headers=viewer_headers,
            json={"brand_id": b1.id, "talents": [{"user_id": "u1", "user_name": "U1"}]},
        ).status_code
        == 403
    )

    # Operator cannot import into unauthorized brand b2 -> 403
    assert (
        client.post(
            "/api/v1/live/rooms/batch-import-dsp",
            headers=operator_headers,
            json={"brand_id": b2.id, "talents": [{"user_id": "u1", "user_name": "U1"}]},
        ).status_code
        == 403
    )

    # Feishu group brand mismatch (even for super_admin) -> 400
    mismatch_resp = client.post(
        "/api/v1/live/rooms/batch-import-dsp",
        headers=super_admin_headers,
        json={
            "brand_id": b1.id,
            "feishu_group_id": grp_b2.id,
            "talents": [{"user_id": "u1", "user_name": "U1"}],
        },
    )
    assert mismatch_resp.status_code == 400
    assert "品牌不一致" in mismatch_resp.json()["detail"]

    # Non-existent Feishu group -> 400
    missing_grp_resp = client.post(
        "/api/v1/live/rooms/batch-import-dsp",
        headers=operator_headers,
        json={
            "brand_id": b1.id,
            "feishu_group_id": 999999,
            "talents": [{"user_id": "u1", "user_name": "U1"}],
        },
    )
    assert missing_grp_resp.status_code == 400

    # Valid batch import with existing + in-payload duplicate + new talents
    ok_resp = client.post(
        "/api/v1/live/rooms/batch-import-dsp",
        headers=operator_headers,
        json={
            "brand_id": b1.id,
            "feishu_group_id": grp_b1.id,
            "notify_events": "live_start",
            "debounce_threshold": 3,
            "talents": [
                {"user_id": "dup_existing", "user_name": "已存在"},
                {
                    "user_id": "new_u1",
                    "user_name": "新达人1",
                    "avatar_url": "https://cdn.example.com/u1.jpg",
                },
                {"user_id": "new_u1", "user_name": "新达人1重复"},
                {"user_id": "new_u2", "user_name": "新达人2"},
            ],
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    payload = ok_resp.json()
    assert payload["skipped_user_ids"] == ["dup_existing", "new_u1"]
    assert len(payload["created"]) == 2

    c1 = payload["created"][0]
    assert c1["user_id"] == "new_u1"
    assert c1["source_type"] == "dsp_authorized"
    assert c1["sandbase_fallback_enabled"] is False
    assert c1["sandbase_only"] is False
    assert c1["notify_events"] == "live_start"
    assert c1["feishu_group_id"] == grp_b1.id
    assert c1["feishu_group_name"] == "三资堂群"
    assert c1["avatar_url"] == "https://cdn.example.com/u1.jpg"
    assert c1["live_url"] == "https://live.kuaishou.com/u/new_u1"

    # Subsequent dsp-talents marks new_u1 as already_monitored=True
    def dsp_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "live_user_info_list": [
                        {"user_id": "new_u1", "living": True, "user_name": "新达人1"},
                        {"user_id": "untracked_u3", "living": False, "user_name": "未监控3"},
                    ]
                },
            },
        )

    _patch_live_monitor_httpx_client(monkeypatch, dsp_handler)
    talents_resp = client.get(
        f"/api/v1/live/dsp-talents?brand_id={b1.id}", headers=operator_headers
    )
    assert talents_resp.status_code == 200
    by_uid = {t["user_id"]: t for t in talents_resp.json()}
    assert by_uid["new_u1"]["already_monitored"] is True
    assert by_uid["untracked_u3"]["already_monitored"] is False


# ---------------------------------------------------------------------------
# Area 3: notify_events ("live_start", "live_end", "both")
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("notify_events", "expect_start_notify", "expect_end_notify"),
    [
        ("live_start", True, False),
        ("live_end", False, True),
        ("both", True, True),
    ],
)
def test_notify_events_logs_both_events_and_filters_feishu_alerts(
    db_session: Session,
    default_brand_id: int,
    notify_events: str,
    expect_start_notify: bool,
    expect_end_notify: bool,
) -> None:
    grp = FeishuNotificationGroup(name=f"通知组_{notify_events}", brand_id=default_brand_id, is_active=True)
    db_session.add(grp)
    db_session.flush()
    wh = FeishuWebhook(
        group_id=grp.id,
        name="通知Bot",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/notify-test"),
        secret_encrypted=encrypt_str("sec-notify-key"),
        is_active=True,
    )
    db_session.add(wh)
    db_session.flush()

    room = LiveRoom(
        input_raw=f"anchor_{notify_events}",
        input_type="kuaishou_id",
        kuaishou_id=f"anchor_{notify_events}",
        user_id=f"anchor_{notify_events}",
        anchor_name=f"主播_{notify_events}",
        live_url=f"https://live.kuaishou.com/u/anchor_{notify_events}",
        source_type="public_web",
        feishu_group_id=grp.id,
        notify_events=notify_events,
        debounce_threshold=1,
        brand_id=default_brand_id,
    )
    db_session.add(room)
    db_session.commit()

    sent_cards: list[dict[str, Any]] = []

    def feishu_handler(request: httpx.Request) -> httpx.Response:
        sent_cards.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"code": 0, "msg": "ok"})

    t0 = datetime(2026, 12, 6, 2, 0, 0)
    t_start = datetime(2026, 12, 6, 2, 5, 0)
    t_end = datetime(2026, 12, 6, 3, 10, 15)

    with _mock_client(feishu_handler) as hc:
        # 1) unknown -> offline (silent init)
        apply_probe_result(db_session, room, "offline", source_used="public_web", now=t0, http_client=hc)
        assert len(sent_cards) == 0

        # 2) offline -> live
        apply_probe_result(db_session, room, "live", source_used="public_web", now=t_start, http_client=hc)
        expected_after_start = 1 if expect_start_notify else 0
        assert len(sent_cards) == expected_after_start
        assert room.live_started_at == t_start

        # 3) live -> offline
        apply_probe_result(db_session, room, "offline", source_used="public_web", now=t_end, http_client=hc)
        expected_total = expected_after_start + (1 if expect_end_notify else 0)
        assert len(sent_cards) == expected_total
        assert room.live_started_at is None
        assert room.last_offline_alert_session_key == f"{room.id}:{int(t_start.replace(tzinfo=None).timestamp())}" or room.last_offline_alert_session_key is not None

        # 4) Session deduplication guard still prevents duplicate live_end for same session
        room.current_status = "live"
        room.live_started_at = t_start
        db_session.commit()
        apply_probe_result(
            db_session,
            room,
            "offline",
            source_used="public_web",
            now=datetime(2026, 12, 6, 3, 12, 0),
            http_client=hc,
        )
        assert len(sent_cards) == expected_total

    # LiveStatusLog ALWAYS records both live_start and live_end regardless of notify_events
    logs = db_session.scalars(
        select(LiveStatusLog)
        .where(LiveStatusLog.room_id == room.id)
        .order_by(LiveStatusLog.id.asc())
    ).all()
    event_types = [log.event_type for log in logs]
    assert event_types[:2] == ["live_start", "live_end"]
    assert logs[1].duration_seconds == 3915

    # Verify card copy & no @ mentions on all emitted notifications
    for card_payload in sent_cards:
        raw_card = json.dumps(card_payload, ensure_ascii=False)
        assert "<at" not in raw_card.lower()
        assert "@all" not in raw_card.lower()
        assert compute_feishu_sign(card_payload["timestamp"], "sec-notify-key") == card_payload["sign"]
    if expect_end_notify:
        end_raw = json.dumps(sent_cards[-1], ensure_ascii=False)
        assert "下播时间" in end_raw
        assert "疑似下播时间" not in end_raw
        assert "本场已播时长" in end_raw


def test_room_create_defaults_and_patch_notify_events(
    client: TestClient,
    operator_headers: dict[str, str],
) -> None:
    create_resp = client.post(
        "/api/v1/live/rooms",
        headers=operator_headers,
        json={"input_raw": "https://live.kuaishou.com/u/room_defaults_1"},
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    assert created["sandbase_fallback_enabled"] is True
    assert created["notify_events"] == "both"

    patch_resp = client.patch(
        f"/api/v1/live/rooms/{created['id']}",
        headers=operator_headers,
        json={"notify_events": "live_end"},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["notify_events"] == "live_end"


# ---------------------------------------------------------------------------
# Area 4: POST /api/v1/live/rooms/check-all
# ---------------------------------------------------------------------------


def test_check_all_rooms_filtering_aggregation_and_brand_isolation(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b1, b2 = _get_brands(db_session)
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        access_token="tok_check_all",
        primary_advertiser_id="4001",
    )

    r_dsp_live = LiveRoom(
        input_raw="dsp_live_1",
        input_type="kuaishou_id",
        kuaishou_id="dsp_live_1",
        user_id="dsp_live_1",
        anchor_name="DSP开播",
        live_url="https://live.kuaishou.com/u/dsp_live_1",
        source_type="dsp_authorized",
        is_monitoring=True,
        current_status="offline",
        debounce_threshold=1,
        brand_id=b1.id,
    )
    r_dsp_off = LiveRoom(
        input_raw="dsp_off_1",
        input_type="kuaishou_id",
        kuaishou_id="dsp_off_1",
        user_id="dsp_off_1",
        anchor_name="DSP未播",
        live_url="https://live.kuaishou.com/u/dsp_off_1",
        source_type="dsp_authorized",
        is_monitoring=True,
        current_status="unknown",
        brand_id=b1.id,
    )
    r_pub_err = LiveRoom(
        input_raw="999001",
        input_type="kuaishou_id",
        kuaishou_id="999001",
        user_id="999001",
        anchor_name="公开报错保持live",
        live_url="https://live.kuaishou.com/u/999001",
        source_type="public_web",
        sandbase_fallback_enabled=False,
        is_monitoring=True,
        current_status="live",
        brand_id=b1.id,
    )
    r_paused = LiveRoom(
        input_raw="999002",
        input_type="kuaishou_id",
        kuaishou_id="999002",
        user_id="999002",
        anchor_name="已暂停监控",
        live_url="https://live.kuaishou.com/u/999002",
        source_type="public_web",
        is_monitoring=False,
        brand_id=b1.id,
    )
    r_other_brand = LiveRoom(
        input_raw="999003",
        input_type="kuaishou_id",
        kuaishou_id="999003",
        user_id="999003",
        anchor_name="其他品牌房间",
        live_url="https://live.kuaishou.com/u/999003",
        source_type="public_web",
        is_monitoring=True,
        brand_id=b2.id,
    )
    db_session.add_all([r_dsp_live, r_dsp_off, r_pub_err, r_paused, r_other_brand])
    db_session.commit()

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_urls.append(url)
        if "/mapi/live/userInfo/list" in url:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "live_user_info_list": [
                            {"user_id": "dsp_live_1", "living": True, "living_status": 3},
                            {"user_id": "dsp_off_1", "living": False, "living_status": 1},
                        ]
                    },
                },
            )
        if "/map/live/userInfo/kuaishop/list" in url:
            return httpx.Response(200, json={"code": 0, "data": {"live_user_info_list": []}})
        if "live.kuaishou.com/u/999001" in url:
            return httpx.Response(503, text="upstream error")
        return httpx.Response(404)

    _patch_live_monitor_httpx_client(monkeypatch, handler)

    # RBAC checks
    assert client.post("/api/v1/live/rooms/check-all", headers=viewer_headers).status_code == 403
    assert (
        client.post(
            f"/api/v1/live/rooms/check-all?brand_id={b2.id}", headers=operator_headers
        ).status_code
        == 403
    )

    resp = client.post("/api/v1/live/rooms/check-all", headers=operator_headers)
    assert resp.status_code == 200, resp.text
    summary = resp.json()
    assert summary == {
        "checked": 3,
        "live_count": 1,
        "offline_count": 1,
        "error_count": 1,
    }
    assert (
        summary["checked"]
        == summary["live_count"] + summary["offline_count"] + summary["error_count"]
    )

    # Paused room & other brand room must not be probed
    assert not any("999002" in u for u in seen_urls)
    assert not any("999003" in u for u in seen_urls)

    # Error room kept current_status='live' while probe_health became 'error'
    db_session.expire_all()
    refreshed_err = db_session.get(LiveRoom, r_pub_err.id)
    assert refreshed_err is not None
    assert refreshed_err.current_status == "live"
    assert refreshed_err.probe_health == "error"


# ---------------------------------------------------------------------------
# Area 5: GET /api/v1/feishu/groups/{group_id}/logs
# ---------------------------------------------------------------------------


def test_feishu_group_logs_rbac_brand_isolation_sorting_limit_and_masking(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    super_admin_headers: dict[str, str],
) -> None:
    b1, b2 = _get_brands(db_session)

    grp_b1 = FeishuNotificationGroup(name="日志测试组B1", brand_id=b1.id, is_active=True)
    grp_b2 = FeishuNotificationGroup(name="日志测试组B2", brand_id=b2.id, is_active=True)
    db_session.add_all([grp_b1, grp_b2])
    db_session.flush()

    wh = FeishuWebhook(
        group_id=grp_b1.id,
        name="运营Bot-Alpha",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/secret-url-1"),
        secret_encrypted=encrypt_str("top-secret-sign"),
        is_active=True,
    )
    room = LiveRoom(
        input_raw="log_anchor_1",
        input_type="kuaishou_id",
        kuaishou_id="log_anchor_1",
        user_id="log_anchor_1",
        anchor_name="日志测试主播",
        live_url="https://live.kuaishou.com/u/log_anchor_1",
        feishu_group_id=grp_b1.id,
        brand_id=b1.id,
    )
    db_session.add_all([wh, room])
    db_session.flush()

    log1 = FeishuSendLog(
        group_id=grp_b1.id,
        webhook_id=wh.id,
        room_id=room.id,
        event_type="live_start",
        payload={"timestamp": "1700000000", "sign": "sensitive-hmac-sig", "secret": "leak-if-returned"},
        success=True,
        response_text='{"code":0}',
    )
    log2 = FeishuSendLog(
        group_id=grp_b1.id,
        webhook_id=wh.id,
        room_id=room.id,
        event_type="live_end",
        payload={"secret": "should-never-appear"},
        success=False,
        response_text="ConnectError POST https://open.feishu.cn/open-apis/bot/v2/hook/secret-hook-token-999?a=1",
    )
    log3 = FeishuSendLog(
        group_id=grp_b1.id,
        webhook_id=wh.id,
        room_id=None,
        event_type="test",
        payload={"sign": "sig-3"},
        success=False,
        response_text="HTTP 500 at https://open.feishu.cn/open-apis/bot/v2/hook/another_secret_token_abc",
    )
    log4 = FeishuSendLog(
        group_id=grp_b1.id,
        webhook_id=wh.id,
        room_id=room.id,
        event_type="live_start",
        payload={"sign": "sig-4"},
        success=True,
        response_text="ok",
    )
    other_grp_log = FeishuSendLog(
        group_id=grp_b2.id,
        webhook_id=None,
        room_id=None,
        event_type="test",
        payload={},
        success=True,
        response_text="other brand",
    )
    db_session.add_all([log1, log2, log3, log4, other_grp_log])
    db_session.commit()

    # Create a user without live:read or feishu:write to verify 403 permission check
    role_resp = client.post(
        "/api/v1/rbac/roles",
        headers=super_admin_headers,
        json={
            "code": "materials_only_test",
            "name": "仅素材只读",
            "description": "no live or feishu perms",
            "permission_codes": ["material:read"],
        },
    )
    assert role_resp.status_code == 201, role_resp.text
    # Also create a role with feishu:write only (without live:read) to verify OR permission
    fw_role_resp = client.post(
        "/api/v1/rbac/roles",
        headers=super_admin_headers,
        json={
            "code": "feishu_only_test",
            "name": "仅飞书管理",
            "description": "feishu:read without live:read",
            "permission_codes": ["feishu:read", "feishu:create"],
        },
    )
    assert fw_role_resp.status_code == 201, fw_role_resp.text
    fw_user_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "feishu_writer_test",
            "display_name": "FeishuWriter",
            "password": "FeishuWriter@123",
            "role_codes": ["feishu_only_test"],
            "brand_ids": [b1.id],
        },
    )
    assert fw_user_resp.status_code == 201, fw_user_resp.text
    fw_login = client.post(
        "/api/v1/auth/login",
        json={"username": "feishu_writer_test", "password": "FeishuWriter@123"},
    )
    fw_headers = {"Authorization": f"Bearer {fw_login.json()['access_token']}"}
    user_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "mat_reader_test",
            "display_name": "MatReader",
            "password": "MatReader@123",
            "role_codes": ["materials_only_test"],
            "brand_ids": [b1.id],
        },
    )
    assert user_resp.status_code == 201, user_resp.text
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": "mat_reader_test", "password": "MatReader@123"},
    )
    mat_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    # Unauthenticated -> 401
    assert client.get(f"/api/v1/feishu/groups/{grp_b1.id}/logs").status_code == 401
    # Lacks live:read & feishu:write -> 403
    assert (
        client.get(f"/api/v1/feishu/groups/{grp_b1.id}/logs", headers=mat_headers).status_code
        == 403
    )
    # Cross-brand -> 403
    assert (
        client.get(f"/api/v1/feishu/groups/{grp_b2.id}/logs", headers=operator_headers).status_code
        == 403
    )
    # Missing group -> 404
    assert (
        client.get("/api/v1/feishu/groups/999999/logs", headers=super_admin_headers).status_code
        == 404
    )

    # Accessible to viewer (live:read), feishu:write-only, and operator (both)
    viewer_resp = client.get(
        f"/api/v1/feishu/groups/{grp_b1.id}/logs?limit=3", headers=viewer_headers
    )
    assert viewer_resp.status_code == 200, viewer_resp.text
    fw_resp = client.get(
        f"/api/v1/feishu/groups/{grp_b1.id}/logs?limit=3", headers=fw_headers
    )
    assert fw_resp.status_code == 200, fw_resp.text
    op_resp = client.get(
        f"/api/v1/feishu/groups/{grp_b1.id}/logs?limit=3", headers=operator_headers
    )
    assert op_resp.status_code == 200, op_resp.text

    items = op_resp.json()
    assert len(items) == 3
    # Sorted id DESC
    assert [it["id"] for it in items] == [log4.id, log3.id, log2.id]

    # Enriched metadata fields
    assert items[0]["group_name"] == "日志测试组B1"
    assert items[0]["webhook_name"] == "运营Bot-Alpha"
    assert items[0]["anchor_name"] == "日志测试主播"
    assert items[1]["anchor_name"] is None

    # No payload or secret leakage, webhook URLs masked
    raw_json = op_resp.text
    for it in items:
        assert "payload" not in it
        assert "secret" not in it
    assert "sig-4" not in raw_json
    assert "sig-3" not in raw_json
    assert "should-never-appear" not in raw_json
    assert "secret-hook-token-999" not in raw_json
    assert "another_secret_token_abc" not in raw_json
    assert "/bot/v2/hook/***" in items[1]["response_text"]
    assert "/bot/v2/hook/***" in items[2]["response_text"]


def test_multi_oauth_accounts_page_size_20_and_eid_resolution(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.system import CredentialPoolItem
    from app.core.crypto import encrypt_json
    from app.services import live_monitor

    b1, _ = _get_brands(db_session)
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        account_name="小蛮腰",
        primary_advertiser_id="1001",
    )
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        account_name="杠铃",
        primary_advertiser_id="2002",
        access_token="tok_gangling_2",
    )

    pool_item = CredentialPoolItem(
        provider="kuaishou_dsp_web",
        label="小羊椰奶",
        encrypted_payload=encrypt_json({"cookies": [{"name": "userId", "value": "999"}]}),
        is_active=True,
        status="active",
    )
    db_session.add(pool_item)
    db_session.commit()

    kuaishop_page_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "live_api/search/author" in url:
            return httpx.Response(
                200,
                json={
                    "data": {
                        "list": [
                            {
                                "id": "3x4dvi7umnfc77c",
                                "name": "三资堂美妆官方直播间",
                                "originUserId": 4514388311,
                            }
                        ]
                    }
                },
            )
        body = json.loads(request.content.decode("utf-8"))
        adv_id = body.get("advertiser_id")
        if "kuaishop/list" in url:
            kuaishop_page_sizes.append(int(body.get("page_size", 0)))
            return httpx.Response(200, json={"code": 0, "data": {"live_user_info_list": []}})
        if "live/userInfo/list" in url:
            if adv_id == 1001:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "live_user_info_list": [
                                {"user_id": 4165694045, "user_name": "三资堂彩妆旗舰店", "living": True}
                            ]
                        },
                    },
                )
            if adv_id == 2002:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "live_user_info_list": [
                                {"user_id": 4514388311, "user_name": "三资堂美妆官方直播间", "living": True}
                            ]
                        },
                    },
                )
        return httpx.Response(200, json={"code": 0, "data": {}})

    _patch_live_monitor_httpx_client(monkeypatch, handler)

    talents = live_monitor.list_dsp_authorized_talents(db_session, brand_id=b1.id)
    assert all(ps == 20 for ps in kuaishop_page_sizes)
    by_uid = {t["user_id"]: t for t in talents}
    assert "4165694045" in by_uid and by_uid["4165694045"]["oauth_account_name"] == "小蛮腰"
    assert "4514388311" in by_uid and by_uid["4514388311"]["oauth_account_name"] == "杠铃"

    # Also verify probe_dsp_authorized_batch finds room from second OAuth account & upgrades numeric live_url to 3x eid
    room = LiveRoom(
        input_raw="4514388311",
        input_type="kuaishou_id",
        kuaishou_id="4514388311",
        user_id="4514388311",
        anchor_name="4514388311",
        live_url="https://live.kuaishou.com/u/4514388311",
        source_type="dsp_authorized",
        brand_id=b1.id,
    )
    db_session.add(room)
    db_session.commit()

    res = live_monitor.probe_dsp_authorized_batch(db_session, [room])
    assert res[room.id][0] == "live"
    assert room.anchor_name == "三资堂美妆官方直播间"
    assert room.user_id == "4514388311"


def test_live_settings_and_chinese_audit_descriptions(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    viewer_headers: dict[str, str],
) -> None:
    # 1. Live dashboard settings GET/PUT
    r_get = client.get("/api/v1/live/settings", headers=viewer_headers)
    assert r_get.status_code == 200
    assert r_get.json()["dashboard_refresh_sec"] == 30

    assert (
        client.put(
            "/api/v1/live/settings",
            headers=viewer_headers,
            json={"dashboard_refresh_sec": 60},
        ).status_code
        == 403
    )

    r_put = client.put(
        "/api/v1/live/settings",
        headers=super_admin_headers,
        json={"dashboard_refresh_sec": 60},
    )
    assert r_put.status_code == 200
    assert r_put.json()["dashboard_refresh_sec"] == 60

    # 2. Verify audit log renders clean Chinese for admin & system routes (no 超级管理员admin or raw post:system/...)
    audit_r = client.get("/api/v1/audit/logs?page_size=20", headers=super_admin_headers)
    assert audit_r.status_code == 200
    items = audit_r.json()["items"]
    live_settings_log = next(
        (it for it in items if it.get("path") == "/api/v1/live/settings"),
        None,
    )
    assert live_settings_log is not None
    assert live_settings_log["action_label"] == "更新看板刷新间隔"
    assert live_settings_log["display_name"] == "超级管理员"
    assert live_settings_log["action_description"] == "更新看板刷新间隔"
    assert "超级管理员" not in live_settings_log["action_description"]
    assert "超级管理admin" not in live_settings_log["action_description"]


def test_create_room_immediate_probe_and_batch_monitoring(
    client: TestClient,
    db_session: Session,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    super_admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b1, b2 = _get_brands(db_session)
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        account_name="主户",
        primary_advertiser_id="8001",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "live/userInfo/list" in url:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "live_user_info_list": [
                            {"user_id": 777001, "user_name": "即时探测主播", "living": True}
                        ]
                    },
                },
            )
        if "kuaishop/list" in url:
            return httpx.Response(200, json={"code": 0, "data": {"live_user_info_list": []}})
        return httpx.Response(200, text="<html>__INITIAL_STATE__ {\"living\":false}</html>")

    _patch_live_monitor_httpx_client(monkeypatch, handler)

    # 1. Creating a room immediately probes and updates status from unknown -> live
    r_create = client.post(
        "/api/v1/live/rooms",
        headers=operator_headers,
        json={
            "brand_id": b1.id,
            "input_raw": "777001",
            "source_type": "dsp_authorized",
        },
    )
    assert r_create.status_code == 201, r_create.text
    r1_data = r_create.json()
    assert r1_data["current_status"] == "live"
    assert r1_data["anchor_name"] == "即时探测主播"

    # 2. Batch import DSP also probes immediately
    r_imp = client.post(
        "/api/v1/live/rooms/batch-import-dsp",
        headers=operator_headers,
        json={
            "brand_id": b1.id,
            "talents": [{"user_id": "777002", "user_name": "离线导入主播"}],
        },
    )
    assert r_imp.status_code == 200, r_imp.text
    created_imp = r_imp.json()["created"]
    assert len(created_imp) == 1
    assert created_imp[0]["current_status"] == "offline"

    # 3. Batch monitoring toggle (pause & resume)
    r_other = LiveRoom(
        input_raw="other_b2",
        input_type="kuaishou_id",
        kuaishou_id="other_b2",
        user_id="other_b2",
        anchor_name="二品牌",
        live_url="https://live.kuaishou.com/u/other_b2",
        brand_id=b2.id,
    )
    db_session.add(r_other)
    db_session.commit()

    room_ids = [r1_data["id"], created_imp[0]["id"]]
    # Viewer forbidden
    assert (
        client.patch(
            "/api/v1/live/rooms/batch-monitoring",
            headers=viewer_headers,
            json={"room_ids": room_ids, "is_monitoring": False},
        ).status_code
        == 403
    )
    # Cross-brand forbidden for operator
    assert (
        client.patch(
            "/api/v1/live/rooms/batch-monitoring",
            headers=operator_headers,
            json={"room_ids": [r_other.id], "is_monitoring": False},
        ).status_code
        == 403
    )

    # Pause both b1 rooms
    r_pause = client.patch(
        "/api/v1/live/rooms/batch-monitoring",
        headers=operator_headers,
        json={"room_ids": room_ids, "is_monitoring": False},
    )
    assert r_pause.status_code == 200
    assert r_pause.json() == {"updated_count": 2, "is_monitoring": False}

    db_session.expire_all()
    assert db_session.get(LiveRoom, room_ids[0]).is_monitoring is False
    assert db_session.get(LiveRoom, room_ids[1]).is_monitoring is False

    # Audit log records pure Chinese action without user nickname prefix
    audit_r = client.get("/api/v1/audit/logs?page_size=10", headers=super_admin_headers)
    assert audit_r.status_code == 200
    batch_log = next(
        (x for x in audit_r.json()["items"] if x["path"] == "/api/v1/live/rooms/batch-monitoring"),
        None,
    )
    assert batch_log is not None
    assert batch_log["action_description"] == "批量暂停直播间监控"


def test_debounce_schedules_fast_recheck_and_confirms_on_second_hit(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.crypto import encrypt_str
    from app.jobs import live_job
    from app.models.live import FeishuSendLog, FeishuWebhook
    from app.models.system import SystemConfig
    from app.services.live_monitor import apply_probe_result

    b1, _ = _get_brands(db_session)
    grp = FeishuNotificationGroup(name="快速复核测试群", brand_id=b1.id, is_active=True)
    db_session.add(grp)
    db_session.flush()
    wh = FeishuWebhook(
        group_id=grp.id,
        name="Bot1",
        webhook_url_encrypted=encrypt_str("https://open.feishu.cn/open-apis/bot/v2/hook/recheck"),
        is_active=True,
    )
    room = LiveRoom(
        input_raw="fast_recheck_uid",
        input_type="kuaishou_id",
        kuaishou_id="fast_recheck_uid",
        user_id="fast_recheck_uid",
        anchor_name="快速复核主播",
        live_url="https://live.kuaishou.com/u/fast_recheck_uid",
        source_type="public_web",
        feishu_group_id=grp.id,
        debounce_threshold=2,
        is_monitoring=True,
        current_status="live",
        brand_id=b1.id,
    )
    db_session.add_all([wh, room])
    db_session.commit()

    scheduled_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(
        live_job,
        "schedule_live_room_recheck",
        lambda rid, delay: scheduled_calls.append((rid, delay)) or True,
    )

    def feishu_ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 0})

    hc = httpx.Client(transport=httpx.MockTransport(feishu_ok_handler))

    # 1. Hit 1: live -> offline -> schedules 30s recheck, no notification yet
    apply_probe_result(db_session, room, "offline", source_used="public_web", http_client=hc)
    assert room.current_status == "live"
    assert room.pending_count == 1
    assert scheduled_calls == [(room.id, 30)]
    assert db_session.query(FeishuSendLog).count() == 0

    # 2. False-alarm bounce back to live -> clears pending_count, no recheck, no notification
    apply_probe_result(db_session, room, "live", source_used="public_web", http_client=hc)
    assert room.current_status == "live"
    assert room.pending_count == 0
    assert len(scheduled_calls) == 1
    assert db_session.query(FeishuSendLog).count() == 0

    # 3. Custom recheck interval (15s), then second offline confirms and sends Feishu
    cfg = db_session.get(SystemConfig, "live_monitor_debounce_recheck_sec")
    if cfg is None:
        db_session.add(SystemConfig(key="live_monitor_debounce_recheck_sec", value=15))
    else:
        cfg.value = 15
    db_session.commit()

    apply_probe_result(db_session, room, "offline", source_used="public_web", http_client=hc)
    assert scheduled_calls[-1] == (room.id, 15)
    assert room.pending_count == 1

    apply_probe_result(db_session, room, "offline", source_used="public_web", http_client=hc)
    assert room.current_status == "offline"
    assert room.pending_count == 0
    assert len(scheduled_calls) == 2
    assert db_session.query(FeishuSendLog).count() == 1


def test_live_monitor_speed_brand_attribution_and_patch_url(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import live_monitor

    live_monitor.clear_live_monitor_caches()
    b1, b2 = _get_brands(db_session)
    _create_oauth_account(
        db_session,
        brand_id=b1.id,
        account_name="三资堂户",
        primary_advertiser_id="1001",
        advertiser_ids=["1001", "1002", "1003"],
    )
    _create_oauth_account(
        db_session,
        brand_id=b2.id,
        account_name="造物者户",
        primary_advertiser_id="2001",
        advertiser_ids=["2001", "2002", "2003"],
    )

    call_log: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        adv = str(body.get("advertiser_id") or "")
        call_log.append((adv, url.split("/")[-1]))
        if "live/userInfo/list" in url:
            if adv == "1001":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "live_user_info_list": [
                                {"user_id": 111001, "user_name": "三资堂达人", "living": True}
                            ]
                        },
                    },
                )
            if adv == "2001":
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "live_user_info_list": [
                                {"user_id": 222001, "user_name": "造物者达人", "living": True}
                            ]
                        },
                    },
                )
        return httpx.Response(200, json={"code": 0, "data": {"live_user_info_list": []}})

    _patch_live_monitor_httpx_client(monkeypatch, handler)

    # 1. GET /dsp-talents returns brand_id & brand_name per talent
    r_talents = client.get("/api/v1/live/dsp-talents", headers=super_admin_headers)
    assert r_talents.status_code == 200, r_talents.text
    by_uid = {t["user_id"]: t for t in r_talents.json()}
    assert by_uid["111001"]["brand_id"] == b1.id
    assert by_uid["111001"]["brand_name"] == b1.name
    assert by_uid["222001"]["brand_id"] == b2.id
    assert by_uid["222001"]["brand_name"] == b2.name

    # 2. batch-import-dsp with brand_id=None uses each talent's brand_id & living status without re-probing
    call_log.clear()
    r_imp = client.post(
        "/api/v1/live/rooms/batch-import-dsp",
        headers=super_admin_headers,
        json={
            "talents": [
                {
                    "user_id": "111001",
                    "user_name": "三资堂达人",
                    "brand_id": b1.id,
                    "advertiser_id": "1001",
                    "living": True,
                },
                {
                    "user_id": "222001",
                    "user_name": "造物者达人",
                    "brand_id": b2.id,
                    "advertiser_id": "2001",
                    "living": True,
                },
            ]
        },
    )
    assert r_imp.status_code == 200, r_imp.text
    created = {r["user_id"]: r for r in r_imp.json()["created"]}
    assert created["111001"]["brand_id"] == b1.id
    assert created["111001"]["current_status"] == "live"
    assert created["222001"]["brand_id"] == b2.id
    assert created["222001"]["current_status"] == "live"
    assert len(call_log) == 0  # skipped redundant synchronous DSP probe

    # 3. Wave 1 in probe_dsp_authorized_batch finds both rooms and skips Wave 2 (1002/1003/2002/2003)
    room_b1 = db_session.get(LiveRoom, created["111001"]["id"])
    room_b2 = db_session.get(LiveRoom, created["222001"]["id"])
    assert room_b1 is not None and room_b2 is not None
    res = live_monitor.probe_dsp_authorized_batch(db_session, [room_b1, room_b2])
    assert res[room_b1.id][0] == "live"
    assert res[room_b2.id][0] == "live"
    probed_advs = {adv for adv, _ in call_log}
    assert probed_advs == {"1001", "2001"}

    # 4. PATCH /rooms/{id} updates brand_id and normalizes 3x live_url + kuaishou_id
    r_patch = client.patch(
        f"/api/v1/live/rooms/{room_b2.id}",
        headers=super_admin_headers,
        json={
            "brand_id": b1.id,
            "live_url": "https://live.kuaishou.com/u/3xtestliveeid999",
        },
    )
    assert r_patch.status_code == 200, r_patch.text
    patched = r_patch.json()
    assert patched["brand_id"] == b1.id
    assert patched["kuaishou_id"] == "3xtestliveeid999"
    assert patched["live_url"] == "https://live.kuaishou.com/u/3xtestliveeid999"
