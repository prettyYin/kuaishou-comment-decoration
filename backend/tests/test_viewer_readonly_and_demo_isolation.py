from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.auth import Brand
from app.models.live import LiveRoom
from app.models.notification import Announcement, InAppNotification
from app.models.packaging import Material, PackagingOrder
from app.services.demo_seed import seed_viewer_demo_data


def test_viewer_readonly_guards_and_bidirectional_demo_isolation(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    # Seed real business data (real brand + material + order + live room + announcement + notification)
    real_brand = Brand(
        code="REAL_TEST",
        name="真实业务品牌",
        logo_text="真",
        sort_order=1,
        is_active=True,
    )
    db_session.add(real_brand)
    db_session.flush()

    real_mat = Material(
        photo_id="real_photo_999",
        photo_name="真实保密素材",
        short_url="https://v.kuaishou.com/real999",
        brand_id=real_brand.id,
        is_packaged=True,
        package_count=1,
        rename_status="success",
    )
    db_session.add(real_mat)
    db_session.flush()

    real_order = PackagingOrder(
        material_id=real_mat.id,
        photo_id=real_mat.photo_id,
        short_url_snapshot=real_mat.short_url or "",
        package_type="crude",
        packaging_kind="like",
        comment_count=0,
        selected_comment_ids=[],
        comments_snapshot=[],
        customer_sn="real_pkg_999",
        order_num=60,
        status="completed",
        brand_id=real_brand.id,
    )
    real_room = LiveRoom(
        input_raw="real_live_999",
        input_type="account_id",
        anchor_name="真实主播间",
        live_url="https://live.kuaishou.com/u/real_live_999",
        source_type="public_web",
        current_status="live",
        brand_id=real_brand.id,
    )
    ann = Announcement(title="内部保密公告", content="仅内部可见", category="announcement")
    notif = InAppNotification(
        category="balance_low",
        level="warning",
        title="真实余额告警",
        content="真实通知内容",
        is_read=False,
    )
    db_session.add_all([real_order, real_room, ann, notif])
    db_session.commit()

    # Seed isolated viewer demo data + guest user
    seed_res = seed_viewer_demo_data(db_session)
    assert seed_res["brand_code"] == "demo_showcase"

    # Log in as guest / Guest@2026
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": "guest", "password": "Guest@2026"},
    )
    assert login_resp.status_code == 200
    guest_data = login_resp.json()
    guest_token = guest_data["access_token"]
    guest_headers = {"Authorization": f"Bearer {guest_token}"}
    assert guest_data["user"]["roles"] == ["viewer"]
    assert "announcement:read" not in guest_data["user"]["permissions"]

    # 1. Self-service mutations must be strictly blocked (403)
    assert (
        client.post(
            "/api/v1/auth/change-password",
            json={"old_password": "Guest@2026", "new_password": "NewGuest@2026"},
            headers=guest_headers,
        ).status_code
        == 403
    )
    assert (
        client.patch(
            "/api/v1/auth/me",
            json={"display_name": "改名测试"},
            headers=guest_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/auth/me/avatar",
            files={"file": ("avatar.png", b"fakepng", "image/png")},
            headers=guest_headers,
        ).status_code
        == 403
    )
    assert client.delete("/api/v1/auth/me/avatar", headers=guest_headers).status_code == 403

    # 2. Announcements & Notifications must be strictly blocked (403)
    assert client.get("/api/v1/announcements", headers=guest_headers).status_code == 403
    assert client.get("/api/v1/announcements/unread-count", headers=guest_headers).status_code == 403
    assert client.get("/api/v1/notifications", headers=guest_headers).status_code == 403
    assert client.get("/api/v1/notifications/unread-count", headers=guest_headers).status_code == 403
    assert client.post("/api/v1/notifications/read-all", headers=guest_headers).status_code == 403

    # 3. Demo balance & OAuth endpoints return sanitized demo info
    yk_resp = client.get("/api/v1/packaging/yunyeka/info", headers=guest_headers)
    assert yk_resp.status_code == 200
    assert yk_resp.json()["demo_mode"] is True
    assert yk_resp.json()["userBalance"] == "1288.00"

    oa_resp = client.get("/api/v1/materials/oauth-accounts", headers=guest_headers)
    assert oa_resp.status_code == 200
    assert len(oa_resp.json()) == 1
    assert oa_resp.json()[0]["account_name"] == "星澜美妆演示户"

    # 4. Guest sees ONLY demo_showcase data, ZERO real data
    g_brands = client.get("/api/v1/brands/tree", headers=guest_headers).json()
    assert [b["code"] for b in g_brands] == ["demo_showcase"]

    g_rooms = client.get("/api/v1/live/rooms", headers=guest_headers).json()
    assert len(g_rooms) == 4
    assert all(r["anchor_name"] != "真实主播间" for r in g_rooms)

    g_mats = client.get("/api/v1/materials", headers=guest_headers).json()["items"]
    assert len(g_mats) == 8
    assert all(m["photo_id"].startswith("demo_photo_") for m in g_mats)

    g_orders = client.get("/api/v1/packaging/orders", headers=guest_headers).json()["items"]
    assert len(g_orders) == 10
    assert all(o["customer_sn"].startswith("demo_pkg_") for o in g_orders)

    g_rules = client.get("/api/v1/automation/rules", headers=guest_headers).json()["items"]
    assert len(g_rules) == 2

    g_groups = client.get("/api/v1/comments/groups", headers=guest_headers).json()
    assert len(g_groups) == 2

    g_feishu = client.get("/api/v1/feishu/groups", headers=guest_headers).json()
    assert len(g_feishu) == 1

    g_vlogs = client.get("/api/v1/visibility/logs", headers=guest_headers).json()["items"]
    assert len(g_vlogs) == 3

    # Direct access to real brand must return 403
    assert (
        client.get(
            "/api/v1/materials",
            params={"brand_id": real_brand.id},
            headers=guest_headers,
        ).status_code
        == 403
    )

    # 5. Super admin sees ONLY real business data, ZERO demo_showcase data
    a_brands = client.get("/api/v1/brands/tree", headers=super_admin_headers).json()
    assert all(b["code"] != "demo_showcase" for b in a_brands)

    a_rooms = client.get("/api/v1/live/rooms", headers=super_admin_headers).json()
    assert [r["anchor_name"] for r in a_rooms] == ["真实主播间"]

    a_mats = client.get("/api/v1/materials", headers=super_admin_headers).json()["items"]
    assert [m["photo_id"] for m in a_mats] == ["real_photo_999"]

    a_orders = client.get("/api/v1/packaging/orders", headers=super_admin_headers).json()["items"]
    assert [o["customer_sn"] for o in a_orders] == ["real_pkg_999"]

    a_rules = client.get("/api/v1/automation/rules", headers=super_admin_headers).json()["items"]
    assert a_rules == []

    a_feishu = client.get("/api/v1/feishu/groups", headers=super_admin_headers).json()
    assert a_feishu == []

    a_vlogs = client.get("/api/v1/visibility/logs", headers=super_admin_headers).json()["items"]
    assert a_vlogs == []
