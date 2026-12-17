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
