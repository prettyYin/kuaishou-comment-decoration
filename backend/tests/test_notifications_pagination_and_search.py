from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.notification import InAppNotification


def test_notifications_pagination_keyword_category_and_read_status(
    client: TestClient, super_admin_headers: dict[str, str], db_session: Session
) -> None:
    rows: list[InAppNotification] = []
    for i in range(1, 26):
        is_read = i % 2 == 0
        cat = "balance_low" if i <= 5 else "packaging_order_completed"
        title = (
            f"嗨创余额不足 #{i}"
            if i <= 5
            else f"文评订单 #{100 + i} 已完成"
        )
        content = (
            f"杠铃规则第 {i} 条通知"
            if i in (3, 12, 24)
            else f"普通通知正文 {i}"
        )
        rows.append(
            InAppNotification(
                category=cat,
                level="warning" if cat == "balance_low" else "success",
                title=title,
                content=content,
                user_id=None,
                is_read=is_read,
            )
        )
    db_session.add_all(rows)
    db_session.commit()

    # Page 1 & Page 2 pagination
    r1 = client.get(
        "/api/v1/notifications",
        params={"page": 1, "page_size": 20},
        headers=super_admin_headers,
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["total"] == 25
    assert len(d1["items"]) == 20
    assert d1["unread_count"] == 13

    r2 = client.get(
        "/api/v1/notifications",
        params={"page": 2, "page_size": 20},
        headers=super_admin_headers,
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["total"] == 25
    assert len(d2["items"]) == 5

    # Keyword matches both title and content while keeping global unread_count intact
    r_kw = client.get(
        "/api/v1/notifications",
        params={"keyword": "杠铃"},
        headers=super_admin_headers,
    )
    assert r_kw.status_code == 200
    dkw = r_kw.json()
    assert dkw["total"] == 3
    assert dkw["unread_count"] == 13

    # Category + read_status=read filter
    r_read = client.get(
        "/api/v1/notifications",
        params={"category": "balance_low", "read_status": "read"},
        headers=super_admin_headers,
    )
    assert r_read.status_code == 200
    dread = r_read.json()
    assert dread["total"] == 2  # i=2, 4
    assert all(it["is_read"] is True and it["category"] == "balance_low" for it in dread["items"])

    # read_status=unread filter
    r_unread = client.get(
        "/api/v1/notifications",
        params={"read_status": "unread"},
        headers=super_admin_headers,
    )
    assert r_unread.status_code == 200
    assert r_unread.json()["total"] == 13


def test_notifications_personal_isolation_between_admins_and_operators(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    login_user,
) -> None:
    from sqlalchemy import select

    from app.config import settings
    from app.core.security import hash_password
    from app.models.auth import Brand, Role, User

    sa_user = db_session.scalar(
        select(User).where(User.username == settings.INITIAL_ADMIN_USERNAME)
    )
    op_user = db_session.scalar(select(User).where(User.username == "operator_test"))
    admin_role = db_session.scalar(select(Role).where(Role.code == "super_admin"))
    default_brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert sa_user is not None and op_user is not None
    assert admin_role is not None and default_brand is not None

    admin2 = User(
        username="admin_second_test",
        display_name="管理员二号",
        password_hash=hash_password("Admin2@123456"),
        is_active=True,
    )
    admin2.roles = [admin_role]
    admin2.brands = [default_brand]
    db_session.add(admin2)
    db_session.commit()
    db_session.refresh(admin2)

    admin2_headers = {"Authorization": f"Bearer {login_user('admin_second_test', 'Admin2@123456')}"}

    n_sa = InAppNotification(
        category="session_alert",
        level="warning",
        title="超管专属告警",
        content="仅超管可见",
        user_id=sa_user.id,
        is_read=False,
    )
    n_admin2 = InAppNotification(
        category="session_alert",
        level="warning",
        title="管理员二号专属告警",
        content="仅管理员二号可见",
        user_id=admin2.id,
        is_read=False,
    )
    n_op = InAppNotification(
        category="balance_low",
        level="warning",
        title="运营专属余额通知",
        content="仅运营可见",
        user_id=op_user.id,
        is_read=False,
    )
    db_session.add_all([n_sa, n_admin2, n_op])
    db_session.commit()
    db_session.refresh(n_sa)
    db_session.refresh(n_admin2)
    db_session.refresh(n_op)

    # super_admin only sees own personal notification
    r_sa_list = client.get("/api/v1/notifications", headers=super_admin_headers)
    assert r_sa_list.status_code == 200
    sa_ids = [it["id"] for it in r_sa_list.json()["items"]]
    assert sa_ids == [n_sa.id]
    assert r_sa_list.json()["unread_count"] == 1

    # super_admin cannot mark operator's or admin2's notification as read
    assert (
        client.post(
            f"/api/v1/notifications/{n_op.id}/read", headers=super_admin_headers
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/notifications/{n_admin2.id}/read", headers=super_admin_headers
        ).status_code
        == 404
    )

    # super_admin read-all only marks super_admin's own notifications
    assert (
        client.post("/api/v1/notifications/read-all", headers=super_admin_headers).status_code
        == 200
    )
    assert (
        client.get("/api/v1/notifications/unread-count", headers=super_admin_headers).json()[
            "unread_count"
        ]
        == 0
    )

    # admin2 and operator still have their unread notifications intact
    r_a2 = client.get("/api/v1/notifications", headers=admin2_headers)
    assert r_a2.status_code == 200
    assert r_a2.json()["unread_count"] == 1
    assert [it["id"] for it in r_a2.json()["items"]] == [n_admin2.id]
    assert r_a2.json()["items"][0]["is_read"] is False

    r_op = client.get("/api/v1/notifications", headers=operator_headers)
    assert r_op.status_code == 200
    assert r_op.json()["unread_count"] == 1
    assert [it["id"] for it in r_op.json()["items"]] == [n_op.id]
    assert r_op.json()["items"][0]["is_read"] is False


def test_notifications_broadcast_per_user_read_isolation(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
) -> None:
    b1 = InAppNotification(
        category="system_notice",
        level="info",
        title="系统广播 #1",
        content="广播内容 1",
        user_id=None,
        is_read=False,
    )
    b2 = InAppNotification(
        category="system_notice",
        level="info",
        title="系统广播 #2",
        content="广播内容 2",
        user_id=None,
        is_read=False,
    )
    db_session.add_all([b1, b2])
    db_session.commit()
    db_session.refresh(b1)
    db_session.refresh(b2)

    assert (
        client.get("/api/v1/notifications/unread-count", headers=super_admin_headers).json()[
            "unread_count"
        ]
        == 2
    )
    assert (
        client.get("/api/v1/notifications/unread-count", headers=operator_headers).json()[
            "unread_count"
        ]
        == 2
    )

    # super_admin reads b1
    r_read_b1 = client.post(
        f"/api/v1/notifications/{b1.id}/read", headers=super_admin_headers
    )
    assert r_read_b1.status_code == 200
    assert r_read_b1.json()["is_read"] is True
    assert r_read_b1.json()["read_at"] is not None

    # super_admin sees 1 unread, read_status=read returns [b1]
    assert (
        client.get("/api/v1/notifications/unread-count", headers=super_admin_headers).json()[
            "unread_count"
        ]
        == 1
    )
    r_sa_read = client.get(
        "/api/v1/notifications",
        params={"read_status": "read"},
        headers=super_admin_headers,
    )
    assert r_sa_read.status_code == 200
    assert [it["id"] for it in r_sa_read.json()["items"]] == [b1.id]
    assert r_sa_read.json()["items"][0]["is_read"] is True

    # operator STILL sees 2 unread and both is_read=False
    r_op_list = client.get("/api/v1/notifications", headers=operator_headers)
    assert r_op_list.status_code == 200
    assert r_op_list.json()["unread_count"] == 2
    assert all(it["is_read"] is False for it in r_op_list.json()["items"])

    # super_admin read-all does NOT affect operator
    assert (
        client.post("/api/v1/notifications/read-all", headers=super_admin_headers).status_code
        == 200
    )
    assert (
        client.get("/api/v1/notifications/unread-count", headers=super_admin_headers).json()[
            "unread_count"
        ]
        == 0
    )
    r_op_unread = client.get(
        "/api/v1/notifications",
        params={"read_status": "unread"},
        headers=operator_headers,
    )
    assert r_op_unread.status_code == 200
    assert r_op_unread.json()["unread_count"] == 2
    assert {it["id"] for it in r_op_unread.json()["items"]} == {b1.id, b2.id}

    # operator read-all marks operator's view read
    assert (
        client.post("/api/v1/notifications/read-all", headers=operator_headers).status_code
        == 200
    )
    assert (
        client.get("/api/v1/notifications/unread-count", headers=operator_headers).json()[
            "unread_count"
        ]
        == 0
    )


def test_announcements_read_isolation_and_soft_delete_unread_count(
    client: TestClient,
    db_session: Session,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    login_user,
) -> None:
    from sqlalchemy import select

    from app.core.security import hash_password
    from app.models.auth import Brand, Role, User

    operator_role = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    default_brand = db_session.scalar(select(Brand).order_by(Brand.id.asc()))
    assert operator_role is not None and default_brand is not None

    op2 = User(
        username="operator_second_test",
        display_name="运营二号",
        password_hash=hash_password("Op2@123456"),
        is_active=True,
    )
    op2.roles = [operator_role]
    op2.brands = [default_brand]
    db_session.add(op2)
    db_session.commit()
    op2_headers = {"Authorization": f"Bearer {login_user('operator_second_test', 'Op2@123456')}"}

    r_a = client.post(
        "/api/v1/announcements",
        headers=super_admin_headers,
        json={"title": "公告 A", "content": "内容 A", "category": "announcement"},
    )
    r_b = client.post(
        "/api/v1/announcements",
        headers=super_admin_headers,
        json={"title": "公告 B", "content": "内容 B", "category": "announcement"},
    )
    assert r_a.status_code == 201 and r_b.status_code == 201
    ann_a_id = r_a.json()["id"]

    # Both operators start with 2 unread announcements
    assert (
        client.get("/api/v1/announcements/unread-count", headers=operator_headers).json()[
            "unread_count"
        ]
        == 2
    )
    assert (
        client.get("/api/v1/announcements/unread-count", headers=op2_headers).json()[
            "unread_count"
        ]
        == 2
    )

    # op1 marks A read -> op1 has 1 unread, op2 still has 2 unread
    assert (
        client.post(f"/api/v1/announcements/{ann_a_id}/read", headers=operator_headers).status_code
        == 200
    )
    assert (
        client.get("/api/v1/announcements/unread-count", headers=operator_headers).json()[
            "unread_count"
        ]
        == 1
    )
    assert (
        client.get("/api/v1/announcements/unread-count", headers=op2_headers).json()[
            "unread_count"
        ]
        == 2
    )

    # Soft-delete announcement A -> op1 STILL has 1 unread (for B, NOT 0!)
    assert (
        client.delete(f"/api/v1/announcements/{ann_a_id}", headers=super_admin_headers).status_code
        == 200
    )
    assert (
        client.get("/api/v1/announcements/unread-count", headers=operator_headers).json()[
            "unread_count"
        ]
        == 1
    )
    assert (
        client.get("/api/v1/announcements", headers=operator_headers).json()["unread_count"] == 1
    )
    assert (
        client.get("/api/v1/announcements/unread-count", headers=op2_headers).json()[
            "unread_count"
        ]
        == 1
    )

    # Marking soft-deleted announcement A as read returns 404
    assert (
        client.post(f"/api/v1/announcements/{ann_a_id}/read", headers=op2_headers).status_code
        == 404
    )
