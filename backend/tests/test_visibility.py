from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_json, encrypt_json
from app.models.auth import AuditLog
from app.models.packaging import Material
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount
from app.models.visibility import CreatorAccount, VisibilityLog
from app.services.creator_visibility import bind_creator_account_by_cookies


def _seed_oauth_account(
    db_session: Session,
    *,
    brand_id: int,
    name: str = "测试金牛账户",
    adv_id: str = "33887073",
) -> KuaishouOAuthAccount:
    from app.core.crypto import encrypt_str

    acc = KuaishouOAuthAccount(
        account_name=name,
        brand_id=brand_id,
        advertiser_ids=[adv_id],
        primary_advertiser_id=adv_id,
        encrypted_access_token=encrypt_str("oauth_tok_123"),
        encrypted_refresh_token=encrypt_str("oauth_ref_123"),
        status="valid",
    )
    db_session.add(acc)
    db_session.commit()
    db_session.refresh(acc)
    return acc


def test_creator_account_cookie_binding_update_encryption_and_liveness(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    liveness_state = {"active": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if "cp/creator/pc/home/userInfo" in str(request.url):
            assert "kuaishou.web.cp.api_st=cp_secret_st" in (request.headers.get("Cookie") or "")
            if liveness_state["active"]:
                return httpx.Response(
                    200,
                    json={
                        "result": 1,
                        "data": {
                            "coreUserInfo": {
                                "userId": 4165694045,
                                "userName": "创作者一号",
                                "headUrl": "https://img.example.com/avatar.png",
                            }
                        },
                    },
                )
            return httpx.Response(200, json={"result": 0, "message": "cookie expired"})
        return httpx.Response(404)

    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.creator_visibility.httpx.Client", mocked_client)

    oauth_acc = _seed_oauth_account(db_session, brand_id=default_brand_id)
    raw_cookie = (
        "kuaishou.web.cp.api_st=cp_secret_st; kuaishou.web.cp.api_ph=cp_ph_123; "
        "kuaishou.ad.esp_ph=esp_ph_123; kuaishou.ad.esp_st=esp_st_123"
    )
    create_resp = client.post(
        "/api/v1/visibility/accounts",
        headers=super_admin_headers,
        json={
            "label": "主号A",
            "cookies": raw_cookie,
            "brand_id": default_brand_id,
            "oauth_account_id": oauth_acc.id,
        },
    )
    assert create_resp.status_code == 201
    acc_data = create_resp.json()
    assert acc_data["status"] == "active"
    assert acc_data["kuaishou_uid"] == "4165694045"
    assert acc_data["nickname"] == "创作者一号"
    assert acc_data["oauth_account_id"] == oauth_acc.id
    assert acc_data["advertiser_id"] == "33887073"
    assert acc_data["has_esp_cookie"] is True
    assert "cp_secret_st" not in create_resp.text

    # Verify DB stores Fernet encrypted cookies
    acc_row = db_session.scalar(select(CreatorAccount).where(CreatorAccount.id == acc_data["id"]))
    assert acc_row is not None
    assert "cp_secret_st" not in acc_row.encrypted_cookies
    decrypted = decrypt_json(acc_row.encrypted_cookies)
    assert any(
        c["name"] == "kuaishou.web.cp.api_st" and c["value"] == "cp_secret_st" for c in decrypted
    )

    # PUT update label & advertiser_id without overwriting cookie
    put_resp = client.put(
        f"/api/v1/visibility/accounts/{acc_data['id']}",
        headers=super_admin_headers,
        json={"label": "主号A-已更新", "oauth_account_id": oauth_acc.id, "advertiser_id": "90973547"},
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["label"] == "主号A-已更新"
    assert put_resp.json()["advertiser_id"] == "90973547"

    # Viewer can list accounts (no cookies exposed) but cannot bind
    list_resp = client.get("/api/v1/visibility/accounts", headers=viewer_headers)
    assert list_resp.status_code == 200
    assert "cp_secret_st" not in list_resp.text
    assert (
        client.post(
            "/api/v1/visibility/accounts",
            headers=viewer_headers,
            json={"label": "非法", "cookies": raw_cookie},
        ).status_code
        == 403
    )

    # Liveness check transitions to expired when cookie expires
    liveness_state["active"] = False
    chk_resp = client.post(
        f"/api/v1/visibility/accounts/{acc_data['id']}/check",
        headers=super_admin_headers,
    )
    assert chk_resp.status_code == 200
    assert chk_resp.json()["status"] == "expired"


def test_qr_session_flow_mocked(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.creator_visibility as vis_svc

    oauth_acc = _seed_oauth_account(db_session, brand_id=default_brand_id)

    def fake_worker(
        session_id: str, label: str, created_by: int | None, ready_event: Any
    ) -> None:
        with vis_svc._QR_SESSIONS_LOCK:
            vis_svc._QR_SESSIONS[session_id]["qr_base64"] = "ZmFrZS1xci1wbmc="
        ready_event.set()

        with httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200,
                    json={
                        "result": 1,
                        "data": {"coreUserInfo": {"userId": "qr_uid_1", "userName": "扫码号"}},
                    },
                )
            )
        ) as hc:
            with vis_svc._QR_SESSIONS_LOCK:
                s_info = dict(vis_svc._QR_SESSIONS.get(session_id, {}))
            acc = bind_creator_account_by_cookies(
                db_session,
                label=label,
                raw_cookies=[{"name": "passToken", "value": "qr_pass_tok"}],
                created_by=created_by,
                brand_id=s_info.get("brand_id"),
                oauth_account_id=s_info.get("oauth_account_id"),
                advertiser_id=s_info.get("advertiser_id"),
                http_client=hc,
            )
        with vis_svc._QR_SESSIONS_LOCK:
            vis_svc._QR_SESSIONS[session_id]["status"] = "success"
            vis_svc._QR_SESSIONS[session_id]["account_id"] = acc.id
            vis_svc._QR_SESSIONS[session_id]["message"] = "扫码登录成功"

    monkeypatch.setattr(vis_svc, "_capture_cp_qr_and_wait", fake_worker)

    start_resp = client.post(
        "/api/v1/visibility/accounts/qr-session",
        headers=super_admin_headers,
        json={"label": "扫码测试号", "oauth_account_id": oauth_acc.id},
    )
    assert start_resp.status_code == 200
    sdata = start_resp.json()
    assert sdata["qr_base64"] == "ZmFrZS1xci1wbmc="
    sid = sdata["session_id"]

    poll_resp = client.get(
        f"/api/v1/visibility/accounts/qr-session/{sid}",
        headers=super_admin_headers,
    )
    assert poll_resp.status_code == 200
    pdata = poll_resp.json()
    assert pdata["status"] == "success"
    assert pdata["account"]["kuaishou_uid"] == "qr_uid_1"
    assert pdata["account"]["oauth_account_id"] == oauth_acc.id


def test_esp_videos_listing_and_source_filter(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oauth_acc = _seed_oauth_account(db_session, brand_id=default_brand_id)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "cp/creator/pc/home/userInfo" in url:
            return httpx.Response(200, json={"result": 1, "data": {"userId": "cp_1", "userName": "作者"}})
        if "mapi/photo/v2/list" in url:
            body = json.loads(request.content.decode("utf-8"))
            assert body.get("photo_sources") == ["0"]
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "page_info": {"total_count": 1},
                        "photo_list": [
                            {
                                "photo_id": "5217138909642590413",
                                "photo_name": "本地上传测试视频",
                                "photo_source": "0",
                                "photo_status": 1,
                                "create_time": 1795664846598,
                                "cover_urls": [
                                    {
                                        "url": "https://img.example.com/a.jpg?clientCacheKey=3xq94fe99n9wbpk.jpg"
                                    }
                                ],
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404)

    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.creator_visibility.httpx.Client", mocked_client)
    monkeypatch.setattr("app.services.kuaishou_rename.httpx.Client", mocked_client)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        acc = bind_creator_account_by_cookies(
            db_session,
            label="选品测试号",
            raw_cookies="kuaishou.web.cp.api_st=cp_tok; kuaishou.web.cp.api_ph=cp_ph",
            brand_id=default_brand_id,
            oauth_account_id=oauth_acc.id,
            http_client=hc,
        )

    resp = client.get(
        "/api/v1/visibility/esp-videos",
        headers=operator_headers,
        params={"creator_account_id": acc.id, "photo_source": "0"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 1
    assert data["items"][0]["photo_id"] == "5217138909642590413"
    assert data["items"][0]["photo_source"] == "0"
    assert data["items"][0]["work_id"] == "3xq94fe99n9wbpk"


def test_preview_and_batch_sync_and_delete_full_flow(
    client: TestClient,
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oauth_acc = _seed_oauth_account(db_session, brand_id=default_brand_id)

    # Seed kuaishou_dsp_web credential pool fallback
    db_session.add(
        CredentialPoolItem(
            provider="kuaishou_dsp_web",
            label="金牛网页兜底",
            encrypted_payload=encrypt_json(
                {
                    "cookie": "kuaishou.ad.esp_ph=pool_esp_ph; kuaishou.ad.esp_st=pool_esp_st",
                }
            ),
            is_active=True,
            status="active",
        )
    )
    db_session.commit()

    calls: list[dict[str, Any]] = []
    push_209_done = {"retried": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "cp/creator/pc/home/userInfo" in url:
            return httpx.Response(200, json={"result": 1, "data": {"userId": "cp_1", "userName": "作者"}})
        if "mapi/photo/v2/list" in url:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "photo_list": [
                            {
                                "photo_id": "5217000000000000001",
                                "photo_name": "本地上传待删",
                                "photo_source": "0",
                                "photo_status": 1,
                                "cover_urls": [
                                    {"url": "https://img.example.com/1.jpg?clientCacheKey=3xlocal001.jpg"}
                                ],
                            },
                            {
                                "photo_id": "5217000000000000002",
                                "photo_name": "主页直删视频",
                                "photo_source": "10",
                                "photo_status": 1,
                                "cover_urls": [],
                            },
                            {
                                "photo_id": "5217000000000000003",
                                "photo_name": "已删除视频",
                                "photo_source": "10",
                                "photo_status": 14,
                                "cover_urls": [],
                            },
                            {
                                "photo_id": "5217000000000000004",
                                "photo_name": "删除失败视频",
                                "photo_source": "10",
                                "photo_status": 1,
                                "cover_urls": [
                                    {"url": "https://img.example.com/4.jpg?clientCacheKey=3xfail004.jpg"}
                                ],
                            },
                        ]
                    },
                },
            )
        if "photo/pushToProfile" in url:
            body = json.loads(request.content.decode("utf-8"))
            acc_id_hdr = request.headers.get("account-id")
            calls.append({"type": "pushToProfile", "photoIds": body["photoIds"], "account_id": acc_id_hdr})
            if not push_209_done["retried"]:
                push_209_done["retried"] = True
                return httpx.Response(
                    200,
                    json={"result": 209, "accountInfos": [{"accountId": 33887073}]},
                )
            return httpx.Response(200, json={"result": 1, "msg": "OK", "data": [111]})
        if "v.kuaishou.com/short2" in url:
            return httpx.Response(
                302,
                headers={"Location": "https://v.m.chenzhongtech.com/fw/photo/3xhome002?cc=share"},
            )
        if "works/v2/video/pc/delete" in url:
            body = json.loads(request.content.decode("utf-8"))
            calls.append({"type": "cp_delete", "photoId": body["photoId"], "ph": body.get("kuaishou.web.cp.api_ph")})
            if body["photoId"] == "3xfail004":
                return httpx.Response(200, json={"result": 10002, "message": "用户无权限"})
            return httpx.Response(200, json={"result": 1, "message": "成功"})
        return httpx.Response(404)

    orig_client = httpx.Client

    def mocked_client(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return orig_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.creator_visibility.httpx.Client", mocked_client)
    monkeypatch.setattr("app.services.kuaishou_rename.httpx.Client", mocked_client)
    monkeypatch.setattr("app.services.creator_visibility.time.sleep", lambda _s: None)

    with httpx.Client(transport=httpx.MockTransport(handler)) as hc:
        acc = bind_creator_account_by_cookies(
            db_session,
            label="删除测试号",
            raw_cookies="kuaishou.web.cp.api_st=cp_tok_1; kuaishou.web.cp.api_ph=cp_ph_999",
            brand_id=default_brand_id,
            oauth_account_id=oauth_acc.id,
            http_client=hc,
        )

    # Seed one existing material with short_url for #2, and one NOT in DB yet (#1)
    mat_2 = Material(
        photo_id="5217000000000000002",
        photo_name="主页直删视频",
        short_url="https://v.kuaishou.com/short2",
        brand_id=default_brand_id,
    )
    mat_4 = Material(
        photo_id="5217000000000000004",
        photo_name="删除失败视频",
        brand_id=default_brand_id,
    )
    db_session.add_all([mat_2, mat_4])
    db_session.commit()

    # 1. Preview
    target_ids = [
        "5217000000000000001",
        "5217000000000000002",
        "5217000000000000003",
        "5217000000000000004",
    ]
    prev_resp = client.post(
        "/api/v1/visibility/preview",
        headers=operator_headers,
        json={"creator_account_id": acc.id, "photo_ids": target_ids},
    )
    assert prev_resp.status_code == 200
    pdata = prev_resp.json()
    assert pdata["total"] == 4
    assert pdata["executable_count"] == 3
    assert pdata["sync_and_delete_count"] == 1
    assert pdata["delete_only_count"] == 2
    assert pdata["skip_count"] == 1
    assert pdata["has_esp_sync_capability"] is True

    # 2. Confirm count mismatch guard
    bad_del = client.post(
        "/api/v1/visibility/batch-delete",
        headers=operator_headers,
        json={"creator_account_id": acc.id, "photo_ids": target_ids, "confirm_count": 1},
    )
    assert bad_del.status_code == 400

    # 3. Execute batch-delete with exact confirm_count == 3
    del_resp = client.post(
        "/api/v1/visibility/batch-delete",
        headers=operator_headers,
        json={"creator_account_id": acc.id, "photo_ids": target_ids, "confirm_count": 3},
    )
    assert del_resp.status_code == 200
    ddata = del_resp.json()
    assert ddata["total"] == 4
    assert ddata["success_count"] == 2
    assert ddata["skipped_count"] == 1
    assert ddata["failed_count"] == 1

    # Verify pushToProfile was ONLY called for #1 (and retried 209), NOT for #2 or #4
    push_calls = [c for c in calls if c["type"] == "pushToProfile"]
    assert len(push_calls) == 2
    assert all(c["photoIds"] == ["5217000000000000001"] for c in push_calls)
    del_calls = [c for c in calls if c["type"] == "cp_delete"]
    assert [c["photoId"] for c in del_calls] == ["3xlocal001", "3xhome002", "3xfail004"]
    assert all(c["ph"] == "cp_ph_999" for c in del_calls)

    # Verify DB materials updated
    db_session.expire_all()
    m1 = db_session.scalar(select(Material).where(Material.photo_id == "5217000000000000001"))
    m2 = db_session.scalar(select(Material).where(Material.photo_id == "5217000000000000002"))
    m4 = db_session.scalar(select(Material).where(Material.photo_id == "5217000000000000004"))
    assert m1 is not None and m1.visibility_status == "deleted"
    assert m2 is not None and m2.visibility_status == "deleted"
    assert m4 is not None and m4.visibility_status == "unknown"

    # Verify VisibilityLog & AuditLog
    logs_resp = client.get(
        "/api/v1/visibility/logs",
        headers=viewer_headers,
        params={"creator_account_id": acc.id, "result_status": "success"},
    )
    assert logs_resp.status_code == 200
    assert logs_resp.json()["total"] == 2
    actions = {item["action"] for item in logs_resp.json()["items"]}
    assert actions == {"sync_and_delete", "delete_only"}

    audit_row = db_session.scalar(
        select(AuditLog).where(AuditLog.path == "/api/v1/visibility/batch-delete")
    )
    assert audit_row is not None
