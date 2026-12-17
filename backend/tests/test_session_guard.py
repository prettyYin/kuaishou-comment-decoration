from __future__ import annotations

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_json
from app.models.auth import Brand, User
from app.models.notification import InAppNotification
from app.models.packaging import Material
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount
from app.models.visibility import CreatorAccount, VisibilityLog
from app.services.credential_pool import (
    select_dsp_web_pool_items,
    verify_esp_web_cookies,
)
from app.services.kuaishou_rename import tag_material_with_fallback
from app.services.session_guard import (
    AUTH_EXPIRED_TAG,
    SYS_KEY_SESSION_ALERT_ENABLED,
    SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS,
    handle_account_expired,
    handle_account_recovered,
)


def test_verify_esp_web_cookies_real_probe_and_set_cookie_merge() -> None:
    cookies = [
        {"name": "kuaishou.ad.esp_ph", "value": "ph_old"},
        {"name": "kuaishou.ad.esp_st", "value": "st_old"},
    ]

    def handler_ok(request: httpx.Request) -> httpx.Response:
        assert "niu.e.kuaishou.com/rest/ad/user/info/v2" in str(request.url)
        return httpx.Response(
            200,
            json={
                "result": 1,
                "data": {"userId": 12345, "userName": "测试投放号", "kuaishouId": "ks999"},
            },
            headers={"Set-Cookie": "kuaishou.ad.esp_st=st_refreshed; Path=/; Domain=.kuaishou.com"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler_ok)) as client:
        res = verify_esp_web_cookies(cookies, http_client=client)
    assert res["active"] is True
    assert res["display_name"] == "测试投放号"
    assert res["cookies_changed"] is True
    st_val = next(c["value"] for c in res["updated_cookies"] if c["name"] == "kuaishou.ad.esp_st")
    assert st_val == "st_refreshed"

    def handler_redirect_login(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "https://passport.kuaishou.com/pc/account/login/"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler_redirect_login)) as client:
        res_redir = verify_esp_web_cookies(cookies, http_client=client)
    assert res_redir["active"] is False
    assert res_redir["auth_expired"] is True

    def handler_json_expired(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": 109, "message": "未登录或登录已失效"})

    with httpx.Client(transport=httpx.MockTransport(handler_json_expired)) as client:
        res_json = verify_esp_web_cookies(cookies, http_client=client)
    assert res_json["active"] is False
    assert res_json["auth_expired"] is True

    def handler_502(_: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="Bad Gateway")

    with httpx.Client(transport=httpx.MockTransport(handler_502)) as client:
        res_502 = verify_esp_web_cookies(cookies, http_client=client)
    assert res_502["active"] is None
    assert res_502["auth_expired"] is False


def test_select_dsp_web_pool_items_prioritized_and_cross_account_fallback(
    db_session: Session,
) -> None:
    b1 = Brand(name="测试品牌A", code="test_brand_a", is_active=True)
    b2 = Brand(name="测试品牌B", code="test_brand_b", is_active=True)
    db_session.add_all([b1, b2])
    db_session.commit()

    oa_soft = KuaishouOAuthAccount(
        account_name="软膜",
        brand_id=b2.id,
        encrypted_access_token="tok",
        encrypted_refresh_token="ref",
        advertiser_ids=["53386063"],
        primary_advertiser_id="53386063",
        status="valid",
    )
    db_session.add(oa_soft)
    db_session.commit()

    item_other = CredentialPoolItem(
        provider="kuaishou_dsp_web",
        label="三资堂彩妆旗舰店",
        encrypted_payload=encrypt_json(
            {
                "cookies": [
                    {"name": "kuaishou.ad.esp_ph", "value": "ph_other"},
                    {"name": "kuaishou.ad.esp_st", "value": "st_other"},
                ]
            }
        ),
        meta={"brand_id": b1.id, "brand_name": b1.name},
        sort_order=0,
        is_active=True,
        status="active",
    )
    item_soft = CredentialPoolItem(
        provider="kuaishou_dsp_web",
        label="造物者官方旗舰店红山茶软膜",
        encrypted_payload=encrypt_json(
            {
                "cookies": [
                    {"name": "kuaishou.ad.esp_ph", "value": "ph_soft"},
                    {"name": "kuaishou.ad.esp_st", "value": "st_soft"},
                ]
            }
        ),
        meta={"brand_id": b2.id, "brand_name": b2.name},
        sort_order=5,
        is_active=True,
        status="active",
    )
    db_session.add_all([item_other, item_soft])
    db_session.commit()

    # Name affinity ("软膜" in "造物者官方旗舰店红山茶软膜") puts item_soft first!
    ordered = select_dsp_web_pool_items(
        db_session,
        oauth_account_id=oa_soft.id,
        brand_id=b2.id,
        advertiser_id="53386063",
    )
    assert [x.id for x in ordered] == [item_soft.id, item_other.id]

    mat = Material(
        photo_id="5200000000000000001",
        brand_id=b2.id,
        oauth_account_id=oa_soft.id,
        advertiser_id="53386063",
        rename_status="none",
    )
    db_session.add(mat)
    db_session.commit()

    called_urls: list[str] = []

    def handler_cross_fallback(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        called_urls.append(url_str)
        # Simulate item_soft returning permission mismatch (successCount=0, failedCount=1),
        # and item_other succeeding on cross-account fallback!
        if "ph_soft" in url_str:
            return httpx.Response(
                200,
                json={"result": 1, "msg": "OK", "data": {"successCount": 0, "failedCount": 1}},
            )
        return httpx.Response(
            200,
            json={"result": 1, "msg": "OK", "data": {"successCount": 1, "failedCount": 0}},
        )

    with httpx.Client(transport=httpx.MockTransport(handler_cross_fallback)) as client:
        ok, updated_mat = tag_material_with_fallback(db_session, mat, http_client=client)

    assert ok is True
    assert updated_mat.rename_status == "success"
    assert len(called_urls) == 2
    assert "ph_soft" in called_urls[0]
    assert "ph_other" in called_urls[1]
    db_session.refresh(item_other)
    assert "53386063" in (item_other.meta or {}).get("managed_advertiser_ids", [])

    # When all accounts fail with successCount=0, error message must NOT be "OK"
    mat2 = Material(
        photo_id="5200000000000000009",
        brand_id=b2.id,
        oauth_account_id=oa_soft.id,
        advertiser_id="53386063",
        rename_status="none",
    )
    db_session.add(mat2)
    db_session.commit()

    def handler_all_no_perm(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"result": 1, "msg": "OK", "data": {"successCount": 0, "failedCount": 1}},
        )

    with httpx.Client(transport=httpx.MockTransport(handler_all_no_perm)) as client:
        ok2, updated_mat2 = tag_material_with_fallback(db_session, mat2, http_client=client)

    assert ok2 is False
    assert "无权操作此素材" in (updated_mat2.rename_error or "")


def test_alert_debounce_recovery_and_creator_confirm(
    client,
    db_session: Session,
    super_admin_token: str,
    operator_token: str,
    monkeypatch,
) -> None:
    from app.models.system import SystemConfig

    db_session.add(
        SystemConfig(key=SYS_KEY_SESSION_ALERT_ENABLED, value=True, description="test")
    )
    db_session.add(
        SystemConfig(key=SYS_KEY_SESSION_ALERT_FEISHU_GROUP_IDS, value=[101, 102], description="test")
    )
    db_session.commit()

    sent_feishu: list[tuple[int | None, str, str]] = []

    def fake_send_group(db, group_id, *, title, lines, event_type="auto_packaging", http_client=None):
        sent_feishu.append((group_id, title, event_type))
        return [(1, True, "ok")]

    monkeypatch.setattr("app.services.feishu.send_group_text_notification", fake_send_group)

    first = handle_account_expired(
        db_session,
        account_kind="kuaishou_dsp_web",
        account_id=77,
        label="金牛测试号",
        error_msg="登录已过期",
    )
    second = handle_account_expired(
        db_session,
        account_kind="kuaishou_dsp_web",
        account_id=77,
        label="金牛测试号",
        error_msg="登录已过期",
    )
    assert first is True
    assert second is False
    assert len(sent_feishu) == 2
    assert all(ev == "session_expired" for _, _, ev in sent_feishu)

    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    assert op_user is not None

    mat = Material(
        photo_id="5200000000000000002",
        photo_name="测试素材",
        rename_status="failed",
        rename_error=f"{AUTH_EXPIRED_TAG} 磁力金牛网页登录态已过期",
        created_by=op_user.id,
    )
    db_session.add(mat)
    db_session.commit()

    rec_res = handle_account_recovered(
        db_session,
        account_kind="kuaishou_dsp_web",
        account_id=77,
        label="金牛测试号",
    )
    assert rec_res["notified_users"] >= 1
    assert len(sent_feishu) == 4
    assert sent_feishu[2][2] == "session_recovered"

    op_notifs = list(
        db_session.scalars(
            select(InAppNotification).where(
                InAppNotification.user_id == op_user.id,
                InAppNotification.category == "session_recovery_pending",
            )
        ).all()
    )
    assert len(op_notifs) >= 1

    # Operator sees their pending recovery item; admin does not
    op_headers = {"Authorization": f"Bearer {operator_token}"}
    adm_headers = {"Authorization": f"Bearer {super_admin_token}"}
    r_op = client.get("/api/v1/materials/pending-tag-recovery", headers=op_headers)
    assert r_op.status_code == 200
    assert r_op.json()["total"] == 1
    r_adm = client.get("/api/v1/materials/pending-tag-recovery", headers=adm_headers)
    assert r_adm.status_code == 200
    assert r_adm.json()["total"] == 0

    # Operator dismisses their item
    r_dis = client.post(
        "/api/v1/materials/confirm-tag-recovery",
        headers=op_headers,
        json={"material_ids": [mat.id], "dismiss": True},
    )
    assert r_dis.status_code == 200
    assert r_dis.json()["success_count"] == 1
    r_op_after = client.get("/api/v1/materials/pending-tag-recovery", headers=op_headers)
    assert r_op_after.json()["total"] == 0


def test_creator_delete_recovery_endpoint(
    client,
    db_session: Session,
    operator_token: str,
) -> None:
    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    assert op_user is not None

    acc = CreatorAccount(
        label="测试创作者号",
        encrypted_cookies=encrypt_json([{"name": "kuaishou.web.cp.api_st", "value": "st"}]),
        status="active",
    )
    db_session.add(acc)
    db_session.commit()

    lg = VisibilityLog(
        photo_id="5200000000000000099",
        creator_account_id=acc.id,
        action="delete_only",
        result_status="failed",
        error_message=f"{AUTH_EXPIRED_TAG} 快手创作者账号登录态已过期",
        operator_id=op_user.id,
    )
    db_session.add(lg)
    db_session.commit()

    op_headers = {"Authorization": f"Bearer {operator_token}"}
    r = client.get("/api/v1/visibility/pending-delete-recovery", headers=op_headers)
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 1
    assert data["items"][0]["account_active"] is True

    r_dis = client.post(
        "/api/v1/visibility/confirm-delete-recovery",
        headers=op_headers,
        json={"log_ids": [lg.id], "dismiss": True},
    )
    assert r_dis.status_code == 200
    r_after = client.get("/api/v1/visibility/pending-delete-recovery", headers=op_headers)
    assert r_after.json()["total"] == 0


def test_new_features_rbac_enforcement(
    client,
    db_session: Session,
    super_admin_token: str,
    viewer_token: str,
) -> None:
    from app.models.auth import Permission

    expected_codes = {
        "material:recover_tag",
        "visibility:recover_delete",
        "sys_dsp_web:relogin",
        "sys_creator:relogin",
        "sys_session_alert:read",
        "sys_session_alert:update",
        "announcement:read",
        "announcement:create",
        "announcement:update",
        "announcement:delete",
    }
    db_codes = set(db_session.scalars(select(Permission.code)).all())
    assert expected_codes.issubset(db_codes)

    v_headers = {"Authorization": f"Bearer {viewer_token}"}
    a_headers = {"Authorization": f"Bearer {super_admin_token}"}

    # Viewer lacks recover_tag / recover_delete / session_alert / announcement write
    assert client.get("/api/v1/materials/pending-tag-recovery", headers=v_headers).status_code == 403
    assert (
        client.post(
            "/api/v1/materials/confirm-tag-recovery",
            headers=v_headers,
            json={"material_ids": [1], "dismiss": True},
        ).status_code
        == 403
    )
    assert client.get("/api/v1/visibility/pending-delete-recovery", headers=v_headers).status_code == 403
    assert (
        client.post(
            "/api/v1/visibility/confirm-delete-recovery",
            headers=v_headers,
            json={"log_ids": [1], "dismiss": True},
        ).status_code
        == 403
    )
    assert client.get("/api/v1/system/session-alert-config", headers=v_headers).status_code == 403
    assert (
        client.put(
            "/api/v1/system/session-alert-config",
            headers=v_headers,
            json={"enabled": False, "feishu_group_ids": []},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/announcements",
            headers=v_headers,
            json={"title": "t", "content": "c", "category": "announcement"},
        ).status_code
        == 403
    )

    # Pure viewer is blocked from reading announcements
    assert client.get("/api/v1/announcements", headers=v_headers).status_code == 403

    # Super admin can read/update session alert config & create/delete announcement
    r_get = client.get("/api/v1/system/session-alert-config", headers=a_headers)
    assert r_get.status_code == 200
    r_put = client.put(
        "/api/v1/system/session-alert-config",
        headers=a_headers,
        json={"enabled": True, "feishu_group_ids": [12, 34, 12]},
    )
    assert r_put.status_code == 200
    assert r_put.json() == {"enabled": True, "feishu_group_ids": [12, 34]}

    r_ann = client.post(
        "/api/v1/announcements",
        headers=a_headers,
        json={"title": "RBAC测试公告", "content": "内容", "category": "announcement"},
    )
    assert r_ann.status_code == 201
    ann_id = r_ann.json()["id"]
    assert client.delete(f"/api/v1/announcements/{ann_id}", headers=a_headers).status_code == 200


def test_comment_read_all_rbac_and_isolation(
    client,
    db_session: Session,
    super_admin_token: str,
    operator_token: str,
) -> None:
    from app.core.security import create_access_token, hash_password
    from app.models.auth import Brand, Permission, Role
    from app.models.packaging import CommentGroup, CommentItem

    assert "comment:read_all" in set(db_session.scalars(select(Permission.code)).all())

    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    assert op_user is not None

    brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert brand is not None

    assert len(op_user.roles) > 0

    other_user = User(
        username="operator_other",
        display_name="其他运营",
        password_hash=hash_password("Test123456!"),
        is_active=True,
        roles=list(op_user.roles),
        brands=[brand],
        created_by=op_user.id,
    )
    db_session.add(other_user)
    db_session.commit()
    r_login = client.post(
        "/api/v1/auth/login",
        json={"username": "operator_other", "password": "Test123456!"},
    )
    assert r_login.status_code == 200, r_login.text
    other_token = r_login.json()["access_token"]

    op_headers = {"Authorization": f"Bearer {operator_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    admin_headers = {"Authorization": f"Bearer {super_admin_token}"}

    r_grp = client.post(
        "/api/v1/comments/groups",
        headers=op_headers,
        json={"name": "隔离测试分组", "package_type": "crude", "brand_id": brand.id},
    )
    assert r_grp.status_code == 201, r_grp.text
    gid = r_grp.json()["id"]

    grp_db = db_session.scalar(select(CommentGroup).where(CommentGroup.id == gid))
    assert grp_db is not None
    assert grp_db.created_by == op_user.id

    r_item = client.post(
        "/api/v1/comments/items",
        headers=op_headers,
        json={"group_id": gid, "package_type": "crude", "content": "测试评论一条"},
    )
    assert r_item.status_code == 201, r_item.text
    item_id = r_item.json()[0]["id"]
    item_db = db_session.scalar(select(CommentItem).where(CommentItem.id == item_id))
    assert item_db is not None
    assert item_db.created_by == op_user.id

    # Other operator cannot list, view items, update, delete, or pick from op_user's group
    r_other_list = client.get("/api/v1/comments/groups", headers=other_headers)
    assert r_other_list.status_code == 200
    assert all(g["id"] != gid for g in r_other_list.json())

    r_other_items = client.get(f"/api/v1/comments/items?group_id={gid}", headers=other_headers)
    assert r_other_items.status_code == 403

    r_other_all_items = client.get("/api/v1/comments/items", headers=other_headers)
    assert r_other_all_items.status_code == 200
    assert all(it["id"] != item_id for it in r_other_all_items.json()["items"])

    assert (
        client.patch(
            f"/api/v1/comments/groups/{gid}",
            headers=other_headers,
            json={"name": "越权修改"},
        ).status_code
        == 403
    )
    assert client.delete(f"/api/v1/comments/groups/{gid}", headers=other_headers).status_code == 403

    # Super admin (has comment:read_all) can see and access
    r_admin_list = client.get("/api/v1/comments/groups", headers=admin_headers)
    assert r_admin_list.status_code == 200
    assert any(g["id"] == gid for g in r_admin_list.json())


def test_created_by_populated_on_entity_creations(
    client,
    db_session: Session,
    super_admin_token: str,
) -> None:
    from app.models.auth import Brand, BrandSpu
    from app.models.live import FeishuNotificationGroup, FeishuWebhook

    admin_user = db_session.scalar(select(User).where(User.username == "admin"))
    assert admin_user is not None
    headers = {"Authorization": f"Bearer {super_admin_token}"}

    r_brand = client.post(
        "/api/v1/brands",
        headers=headers,
        json={"name": "测试created_by品牌", "code": "test_cby_brand", "is_active": True},
    )
    assert r_brand.status_code == 201, r_brand.text
    bid = r_brand.json()["id"]
    assert db_session.scalar(select(Brand).where(Brand.id == bid)).created_by == admin_user.id

    r_spu = client.post(
        f"/api/v1/brands/{bid}/spus",
        headers=headers,
        json={"name": "测试SPU", "is_active": True},
    )
    assert r_spu.status_code == 201, r_spu.text
    sid = r_spu.json()["id"]
    assert db_session.scalar(select(BrandSpu).where(BrandSpu.id == sid)).created_by == admin_user.id

    r_fg = client.post(
        "/api/v1/feishu/groups",
        headers=headers,
        json={
            "name": "测试飞书组cby",
            "brand_id": bid,
            "webhooks": [{"name": "wh1", "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/abc"}],
        },
    )
    assert r_fg.status_code == 201, r_fg.text
    fg_id = r_fg.json()["id"]
    fg_db = db_session.scalar(select(FeishuNotificationGroup).where(FeishuNotificationGroup.id == fg_id))
    assert fg_db is not None and fg_db.created_by == admin_user.id
    wh_db = db_session.scalar(select(FeishuWebhook).where(FeishuWebhook.group_id == fg_id))
    assert wh_db is not None and wh_db.created_by == admin_user.id


