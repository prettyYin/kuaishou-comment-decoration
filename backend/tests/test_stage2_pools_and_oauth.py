from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal

import httpx
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_json
from app.models.auth import Brand
from app.models.base import utcnow_naive
from app.models.packaging import CommentGroup, CommentItem, Material, YunyekaGoodsMapping
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount
from app.services import kuaishou_oauth, packaging as pkg_svc, sandbase as sb_svc


def test_sandbase_pool_failover_and_clear(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
) -> None:
    r1 = client.post(
        "/api/v1/system/credential-pool/sandbase",
        headers=super_admin_headers,
        json={"label": "SB-Key-1", "payload": {"api_key": "sk-exhausted-key-1111"}},
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/v1/system/credential-pool/sandbase",
        headers=super_admin_headers,
        json={"label": "SB-Key-2", "payload": {"api_key": "sk-backup-key-2222"}},
    )
    assert r2.status_code == 200
    id1 = r1.json()["id"]
    id2 = r2.json()["id"]

    # List shows both masked keys
    list_r = client.get("/api/v1/system/credential-pool/sandbase", headers=super_admin_headers)
    assert list_r.status_code == 200
    assert list_r.json()["total"] == 2
    assert "****" in list_r.json()["items"][0]["masked_summary"]["api_key"] or "***" in list_r.json()["items"][0]["masked_summary"]["api_key"]

    seen_auths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        seen_auths.append(auth)
        if "sk-exhausted-key-1111" in auth:
            return httpx.Response(402, json={"error": "insufficient balance"})
        return httpx.Response(
            200,
            json={
                "outputs": [
                    {
                        "data": {
                            "result": 1,
                            "share": {
                                "shareObject": {
                                    "shortLink": "https://v.kuaishou.com/Stage2OK",
                                    "shareMessage": "https://v.kuaishou.com/Stage2OK 测试作品",
                                }
                            },
                        }
                    }
                ]
            },
        )

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    short_url, _ = sb_svc.generate_share_short_url(
        db_session, "5217138911297708112", http_client=mock_client
    )
    assert short_url == "https://v.kuaishou.com/Stage2OK"
    assert len(seen_auths) == 2

    item1 = db_session.get(CredentialPoolItem, id1)
    item2 = db_session.get(CredentialPoolItem, id2)
    assert item1 is not None and item1.status == "exhausted"
    assert item2 is not None and item2.status == "active"

    # Delete / clear item1
    del_r = client.delete(f"/api/v1/system/credential-pool/{id1}", headers=super_admin_headers)
    assert del_r.status_code == 200
    db_session.expire_all()
    assert db_session.get(CredentialPoolItem, id1) is None


def test_haichuang_pool_balance_failover_and_order_binding(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
) -> None:
    h1 = client.post(
        "/api/v1/system/credential-pool/yunyeka",
        headers=super_admin_headers,
        json={
            "label": "嗨创主号",
            "payload": {"tokenId": "1001", "tokenKey": "secret_key_1001"},
            "meta": {"balance": "0.01"},
        },
    )
    h2 = client.post(
        "/api/v1/system/credential-pool/yunyeka",
        headers=super_admin_headers,
        json={
            "label": "嗨创备用号",
            "payload": {"tokenId": "2002", "tokenKey": "secret_key_2002"},
            "meta": {"balance": "50.00"},
        },
    )
    assert h1.status_code == 200 and h2.status_code == 200
    # TokenID must be plaintext, TokenKey must be masked
    assert h1.json()["public_identifier"] == "1001"
    assert h1.json()["masked_summary"]["tokenId"] == "1001"
    assert "secret_key_1001" not in json.dumps(h1.json())
    # Edit label & tokenId while keeping existing tokenKey
    upd_h1 = client.put(
        f"/api/v1/system/credential-pool/{h1.json()['id']}",
        headers=super_admin_headers,
        json={"label": "嗨创主号-改", "public_identifier": "1009", "payload": {"tokenId": "1009"}},
    )
    assert upd_h1.status_code == 200
    assert upd_h1.json()["label"] == "嗨创主号-改"
    assert upd_h1.json()["public_identifier"] == "1009"
    assert "tokenKey" in upd_h1.json()["masked_summary"]

    id2 = h2.json()["id"]

    brand = db_session.query(Brand).first()
    assert brand is not None

    mat = Material(
        photo_id="9988776655",
        brand_id=brand.id,
        photo_name="测试素材",
        short_url="https://v.kuaishou.com/TestHC",
    )
    grp = CommentGroup(
        name="嗨创测试分组",
        package_type="crude",
        brand_id=brand.id,
    )
    db_session.add_all([mat, grp])
    db_session.flush()
    c1 = CommentItem(group_id=grp.id, package_type="crude", content="好看！")
    mapping = YunyekaGoodsMapping(
        goods_id=888,
        goods_name="快手粗包评论",
        goods_type=0,
        goods_price=Decimal("1.00"),
        goods_min_num=1,
        goods_max_num=100,
        goods_beishu=1,
        goods_refund=1,
        goods_cfxd=1,
        raw_params=[],
        field_mapping={"input_url": {"source": "short_url"}},
        is_default_crude=True,
    )
    db_session.add_all([c1, mapping])
    db_session.commit()

    used_tids: list[str] = []

    def hc_handler(request: httpx.Request) -> httpx.Response:
        body_str = request.content.decode("utf-8")
        if "tokenId=2002" in body_str:
            used_tids.append("2002")
            return httpx.Response(200, json={"status": 1, "id": "hc_ord_2002", "message": "下单成功"})
        used_tids.append("1001")
        return httpx.Response(200, json={"status": 0, "message": "余额不足"})

    mock_client = httpx.Client(transport=httpx.MockTransport(hc_handler))
    order = pkg_svc.create_packaging_order(
        db_session,
        material_id=mat.id,
        group_id=grp.id,
        package_type="crude",
        comment_count=1,
        selected_comment_ids=[c1.id],
        yunyeka_goods_id=888,
        http_client=mock_client,
    )
    assert order.status == "processing"
    assert order.yunyeka_order_id == "hc_ord_2002"
    assert order.haichuang_credential_id == id2
    # Restore h1 tokenId back to 1001 for the handler check below if needed, or note 1009 has balance 0.01 < 1.00 so still skipped!
    assert used_tids == ["2002"]


def test_kuaishou_multi_account_oauth_approval_sync_and_auto_refresh(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
) -> None:
    # 1. Save global app
    app_r = client.put(
        "/api/v1/system/credentials",
        headers=super_admin_headers,
        json={
            "provider": "kuaishou_open",
            "payload": {"app_id": 165937636, "secret": "app_sec_xyz"},
            "meta": {"app_id": 165937636},
        },
    )
    assert app_r.status_code == 200

    brand = db_session.query(Brand).first()
    assert brand is not None

    def ks_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/oauth2/authorize/access_token"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "access_token": "tok_init_1",
                        "refresh_token": "ref_init_1",
                        "access_token_expires_in": 3600,
                        "refresh_token_expires_in": 2592000,
                    },
                },
            )
        if url.endswith("/oauth2/authorize/approval/list"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("page_no") == 1:
                return httpx.Response(
                    200,
                    json={
                        "code": 1,
                        "message": "成功",
                        "data": {
                            "details": list(range(111001, 111016)),
                            "isEnd": False,
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "code": 1,
                    "message": "成功",
                    "data": {
                        "details": [111016, 111017],
                        "isEnd": True,
                    },
                },
            )
        if url.endswith("/gw/esp/v1/account/qualification/info"):
            req_json = json.loads(request.content.decode("utf-8"))
            if req_json.get("advertiser_id") == 111001:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "user_name": "三资堂官方投放户",
                            "company_name": "厦门三资堂有限公司",
                        },
                    },
                )
            return httpx.Response(200, json={"code": 401000, "data": {}, "message": "no access"})
        if url.endswith("/oauth2/authorize/refresh_token"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "access_token": "tok_refreshed_2",
                        "refresh_token": "ref_refreshed_2",
                        "access_token_expires_in": 86400,
                        "refresh_token_expires_in": 2592000,
                    },
                },
            )
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(ks_handler))
    acc = kuaishou_oauth.bind_oauth_account(
        db_session,
        account_name="三资堂主账户",
        brand_id=brand.id,
        auth_code="auth_code_demo",
        http_client=mock_client,
    )
    assert len(acc.advertiser_ids) == 17
    assert acc.advertiser_ids[0] == "111001"
    assert acc.advertiser_ids[-1] == "111017"
    assert acc.primary_advertiser_id == "111001"
    assert acc.status == "valid"

    # Force access_token near expiry (< 2h) and test auto_refresh_expiring_accounts
    acc.access_token_expires_at = utcnow_naive() + timedelta(minutes=30)
    db_session.commit()

    stats = kuaishou_oauth.auto_refresh_expiring_accounts(
        db_session, threshold_minutes=120, http_client=mock_client
    )
    assert stats["refreshed"] == 1
    assert stats["failed"] == 0

    tok, adv = kuaishou_oauth.get_valid_access_token_for_brand(
        db_session, brand_id=brand.id, http_client=mock_client
    )
    assert tok == "tok_refreshed_2"
    assert adv == "111001"

    # Check API listing, edit, and deletion
    acc_list_r = client.get("/api/v1/system/kuaishou-accounts", headers=super_admin_headers)
    assert acc_list_r.status_code == 200
    assert len(acc_list_r.json()) == 1
    assert acc_list_r.json()[0]["advertiser_count"] == 17
    advs = acc_list_r.json()[0]["advertisers"]
    assert advs[0]["advertiser_id"] == "111001"
    assert advs[0]["advertiser_name"] == "三资堂官方投放户"
    assert advs[0]["company_name"] == "厦门三资堂有限公司"

    acc_id = acc.id
    upd_acc_r = client.put(
        f"/api/v1/system/kuaishou-accounts/{acc_id}",
        headers=super_admin_headers,
        json={"account_name": "三资堂主账户-已改", "brand_id": None},
    )
    assert upd_acc_r.status_code == 200
    assert upd_acc_r.json()["account_name"] == "三资堂主账户-已改"
    assert upd_acc_r.json()["brand_id"] is None

    del_acc_r = client.delete(
        f"/api/v1/system/kuaishou-accounts/{acc_id}", headers=super_admin_headers
    )
    assert del_acc_r.status_code == 200
    db_session.expire_all()
    assert db_session.get(KuaishouOAuthAccount, acc_id) is None


def test_web_pool_auto_detect_username_on_test(
    db_session: Session,
) -> None:
    from app.services.credential_pool import create_pool_item, test_pool_item

    item = create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="磁力金牛后台扫码账号",
        payload={"cookie": "kuaishou.ad.esp_st=fake_st; kuaishou.ad.esp_ph=fake_ph; userId=123456"},
        public_identifier=None,
    )
    assert item.label == "磁力金牛后台扫码账号"

    def web_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "rest/ad/user/info/v2" in url:
            return httpx.Response(
                200,
                json={
                    "result": 1,
                    "data": {
                        "userName": "测试金牛昵称",
                        "userId": 123456,
                    },
                },
            )
        return httpx.Response(200, text="<html>ok</html>")

    mock_client = httpx.Client(transport=httpx.MockTransport(web_handler))
    tested = test_pool_item(db_session, item, http_client=mock_client)
    assert tested.status == "active"
    assert tested.label == "测试金牛昵称"
    assert tested.public_identifier == "123456"
    assert tested.meta.get("detected_name") == "测试金牛昵称"


def test_kuaishou_approval_rate_limit_retry_and_superseded_token_warning(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
) -> None:
    app_r = client.put(
        "/api/v1/system/credentials",
        headers=super_admin_headers,
        json={
            "provider": "kuaishou_open",
            "payload": {"app_id": 165937636, "secret": "app_sec_xyz"},
            "meta": {"app_id": 165937636},
        },
    )
    assert app_r.status_code == 200

    approval_calls = {"count": 0}

    def bind_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/oauth2/authorize/access_token"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "access_token": "tok_rate_1",
                        "refresh_token": "ref_rate_1",
                        "access_token_expires_in": 3600,
                        "refresh_token_expires_in": 2592000,
                    },
                },
            )
        if url.endswith("/oauth2/authorize/approval/list"):
            approval_calls["count"] += 1
            if approval_calls["count"] == 1:
                return httpx.Response(200, json={"code": 400001, "message": "触发限流", "data": None})
            return httpx.Response(
                200,
                json={"code": 1, "message": "成功", "data": {"details": [222001, 222002], "isEnd": True}},
            )
        if url.endswith("/gw/esp/v1/account/qualification/info"):
            return httpx.Response(200, json={"code": 0, "data": {"user_name": "测试广告主"}})
        return httpx.Response(404)

    acc = kuaishou_oauth.bind_oauth_account(
        db_session,
        account_name="限流测试账户",
        auth_code="auth_rate_demo",
        http_client=httpx.Client(transport=httpx.MockTransport(bind_handler)),
    )
    assert approval_calls["count"] == 2
    assert acc.advertiser_ids == ["222001", "222002"]

    def superseded_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/oauth2/authorize/approval/list"):
            return httpx.Response(200, json={"code": 1, "message": "成功", "data": {"details": [], "isEnd": True}})
        if url.endswith("/gw/esp/v1/account/qualification/info"):
            return httpx.Response(
                200,
                json={
                    "code": 401000,
                    "data": {},
                    "message": "该advertiser_id不在token账户管理下,不能操作该账户(快手开发平台按账户授权)",
                },
            )
        return httpx.Response(404)

    synced = kuaishou_oauth.sync_account_advertisers(
        db_session,
        acc,
        http_client=httpx.Client(transport=httpx.MockTransport(superseded_handler)),
    )
    assert synced.advertiser_ids == ["222001", "222002"]
    assert synced.last_error is not None
    assert "401000" in synced.last_error
    assert "外部重新授权" in synced.last_error


def test_dsp_web_user_nickname_extraction_and_non_custom_label_refresh(
    db_session: Session,
) -> None:
    from app.services.credential_pool import (
        _extract_dsp_user_from_response,
        _extract_name_from_json,
        create_pool_item,
        detect_web_account_profile,
        test_pool_item,
        update_pool_item,
    )

    # 1. Advertiser/corp keys must NEVER be extracted as user nickname
    name_only_adv, _ = _extract_name_from_json(
        {"advertiserName": "派艺芽-睫毛膏-移动端（锦测）", "corpName": "跑红", "name": "派艺芽-睫毛膏-移动端（锦测）"}
    )
    assert name_only_adv is None
    nick, uid = _extract_name_from_json(
        {
            "advertiserName": "派艺芽-睫毛膏-移动端（锦测）",
            "userName": "快手运营主号",
            "userId": "889900",
        }
    )
    assert nick == "快手运营主号"
    assert uid == "889900"

    # _extract_dsp_user_from_response ignores advertiser list endpoints
    adv_resp_name, adv_resp_id = _extract_dsp_user_from_response(
        "https://niu.e.kuaishou.com/rest/esp/advertiser/list",
        {"data": {"userName": "不应命中广告主接口", "userId": "999999"}},
    )
    assert adv_resp_name is None and adv_resp_id is None
    v2_resp_name, v2_resp_id = _extract_dsp_user_from_response(
        "https://niu.e.kuaishou.com/rest/ad/user/info/v2",
        {"status": 200, "data": {"userId": 4165694045, "userName": "三资堂彩妆旗舰店"}},
    )
    assert v2_resp_name == "三资堂彩妆旗舰店"
    assert v2_resp_id == "4165694045"

    # 2. Primary probe: niu.e.kuaishou.com/rest/ad/user/info/v2?kuaishou.ad.esp_ph=...
    seen_urls: list[str] = []
    seen_headers: list[tuple[str, str]] = []

    def primary_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_headers.append(
            (request.headers.get("origin", ""), request.headers.get("referer", ""))
        )
        if "niu.e.kuaishou.com/rest/ad/user/info/v2" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "status": 200,
                    "result": 200,
                    "data": {
                        "userId": 4165694045,
                        "userName": "三资堂彩妆旗舰店",
                        "advertiserName": "派艺芽-睫毛膏-移动端（锦测）",
                    },
                },
            )
        return httpx.Response(404)

    cookies = [
        {"name": "kuaishou.ad.esp_st", "value": "esp_st_val", "domain": ".kuaishou.com"},
        {"name": "kuaishou.ad.esp_ph", "value": "esp_ph_token", "domain": ".kuaishou.com"},
        {"name": "kuaishou.ad.dsp_ph", "value": "dsp_ph_token", "domain": ".kuaishou.com"},
        {"name": "userId", "value": "4165694045", "domain": ".kuaishou.com"},
    ]
    prof_primary = detect_web_account_profile(
        "kuaishou_dsp_web",
        cookies,
        http_client=httpx.Client(transport=httpx.MockTransport(primary_handler)),
    )
    assert prof_primary["display_name"] == "三资堂彩妆旗舰店"
    assert prof_primary["account_id"] == "4165694045"
    assert seen_urls == [
        "https://niu.e.kuaishou.com/rest/ad/user/info/v2?kuaishou.ad.esp_ph=esp_ph_token"
    ]
    assert seen_headers[0] == ("https://niu.e.kuaishou.com", "https://niu.e.kuaishou.com/")

    # 3. Secondary probe fallback: ad.e.kuaishou.com/rest/ad/user/info/v2?kuaishou.ad.dsp_ph=...
    secondary_urls: list[str] = []

    def secondary_handler(request: httpx.Request) -> httpx.Response:
        secondary_urls.append(str(request.url))
        if "ad.e.kuaishou.com/rest/ad/user/info/v2" in str(request.url):
            return httpx.Response(
                200,
                json={"data": {"userName": "金牛备用昵称"}, "userId": "778899"},
            )
        return httpx.Response(404)

    prof_secondary = detect_web_account_profile(
        "kuaishou_dsp_web",
        cookies,
        http_client=httpx.Client(transport=httpx.MockTransport(secondary_handler)),
    )
    assert prof_secondary["display_name"] == "金牛备用昵称"
    assert prof_secondary["account_id"] == "778899"
    assert len(secondary_urls) == 2
    assert "ad.e.kuaishou.com/rest/ad/user/info/v2?kuaishou.ad.dsp_ph=dsp_ph_token" in secondary_urls[1]

    # 4. Tertiary fallback: live_api/baseuser/userinfo
    def tertiary_handler(request: httpx.Request) -> httpx.Response:
        if "live_api/baseuser/userinfo" in str(request.url):
            return httpx.Response(
                200,
                json={"data": {"ownerInfo": {"id": "3xks", "name": "直播兜底昵称", "originUserId": 5566}}},
            )
        return httpx.Response(404)

    prof_tertiary = detect_web_account_profile(
        "kuaishou_dsp_web",
        cookies,
        http_client=httpx.Client(transport=httpx.MockTransport(tertiary_handler)),
    )
    assert prof_tertiary["display_name"] == "直播兜底昵称"
    assert prof_tertiary["kuaishou_id"] == "3xks"

    # 5. Existing saved QR record refresh vs custom label preservation & public_identifier preservation
    # Simulate legacy saved QR record #6 polluted by advertiser name (no custom_label key in meta)
    qr_item = CredentialPoolItem(
        provider="kuaishou_dsp_web",
        label="派艺芽-睫毛膏-移动端（锦测）",
        public_identifier="4165694045",
        encrypted_payload=encrypt_json({"cookies": cookies}),
        meta={
            "login_method": "qr_scan",
            "detected_name": "派艺芽-睫毛膏-移动端（锦测）",
            "cookie_count": 4,
        },
        is_active=True,
        status="active",
        sort_order=0,
    )
    db_session.add(qr_item)
    db_session.commit()
    db_session.refresh(qr_item)

    def test_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "niu.e.kuaishou.com/rest/ad/user/info/v2" in url:
            return httpx.Response(
                200,
                json={
                    "status": 200,
                    "data": {"userId": 4165694045, "userName": "三资堂彩妆旗舰店"},
                },
            )
        return httpx.Response(200, text="<html>ok</html>")

    mock_test_client = httpx.Client(transport=httpx.MockTransport(test_handler))
    refreshed = test_pool_item(db_session, qr_item, http_client=mock_test_client)
    assert refreshed.label == "三资堂彩妆旗舰店"
    assert refreshed.public_identifier == "4165694045"
    assert refreshed.meta.get("detected_name") == "三资堂彩妆旗舰店"
    assert "nickname" not in (refreshed.meta or {})

    # Cookie-only update preserving existing label & numeric public_identifier
    updated_cookie = update_pool_item(
        db_session,
        refreshed,
        label="三资堂彩妆旗舰店",
        payload={"cookie": "kuaishou.ad.esp_ph=esp_ph_token; userId=4165694045"},
    )
    assert updated_cookie.public_identifier == "4165694045"
    assert not updated_cookie.meta.get("custom_label")

    # User customizes label -> preserved across future test_pool_item calls
    customized = update_pool_item(db_session, updated_cookie, label="我的自定义金牛别名")
    assert customized.label == "我的自定义金牛别名"
    assert customized.meta.get("custom_label") is True

    retested_custom = test_pool_item(db_session, customized, http_client=mock_test_client)
    assert retested_custom.label == "我的自定义金牛别名"
    assert retested_custom.meta.get("detected_name") == "三资堂彩妆旗舰店"
    assert retested_custom.public_identifier == "4165694045"

    # Manual create with custom label sets custom_label=True
    manual_custom = create_pool_item(
        db_session,
        provider="kuaishou_dsp_web",
        label="手动自定义金牛",
        payload={"cookies": cookies},
        public_identifier="4165694045",
    )
    assert manual_custom.meta.get("custom_label") is True
    retested_manual = test_pool_item(db_session, manual_custom, http_client=mock_test_client)
    assert retested_manual.label == "手动自定义金牛"
