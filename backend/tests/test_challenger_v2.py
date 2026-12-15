from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_str
from app.models.auth import Brand, BrandSpu, User
from app.models.live import FeishuNotificationGroup, LiveRoom
from app.models.packaging import CommentGroup, CommentItem, Material
from app.services.kuaishou_oauth import save_encrypted_credential
from app.services.kuaishou_rename import PACKAGED_TAG


def _create_user_and_headers(
    client: TestClient,
    super_admin_headers: dict[str, str],
    *,
    username: str,
    role_codes: list[str],
    brand_ids: list[int],
    password: str = "Challenger@123",
) -> dict[str, str]:
    resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": username,
            "display_name": username,
            "password": password,
            "role_codes": role_codes,
            "brand_ids": brand_ids,
        },
    )
    assert resp.status_code == 201, resp.text
    login = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _get_seeded_brands(db: Session) -> tuple[Brand, Brand]:
    b1 = db.scalar(select(Brand).where(Brand.code == "CENSTO"))
    b2 = db.scalar(select(Brand).where(Brand.code == "CREATOR"))
    assert b1 is not None and b2 is not None
    return b1, b2


def test_alembic_upgrade_from_c1bc438d4d25_backfill_and_unique_constraints(
    tmp_path: Path,
) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    upgrade_db = tmp_path / "alembic_upgrade_probe.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{upgrade_db.as_posix()}"

    def run_alembic(*args: str) -> None:
        proc = subprocess.run(
            ["uv", "run", "--python", "3.12", "alembic", *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"

    run_alembic("upgrade", "c1bc438d4d25")

    conn = sqlite3.connect(str(upgrade_db))
    try:
        cur = conn.cursor()
        now = "2026-12-05 12:00:00"
        cur.execute(
            "INSERT INTO materials (photo_id, photo_name, is_packaged, package_count, rename_status, visibility_status, created_at, updated_at) "
            "VALUES ('legacy_m1', 'legacy_name', 0, 0, 'none', 'unknown', ?, ?)",
            (now, now),
        )
        mat_id = cur.lastrowid
        cur.execute(
            "INSERT INTO comment_groups (name, package_type, description, created_at) VALUES ('共用分组名', 'crude', 'legacy', ?)",
            (now,),
        )
        cur.execute(
            "INSERT INTO feishu_notification_groups (name, description, is_active, created_at, updated_at) VALUES ('共用飞书名', 'legacy', 1, ?, ?)",
            (now, now),
        )
        fg_id = cur.lastrowid
        cur.execute(
            "INSERT INTO live_rooms (input_raw, input_type, anchor_name, live_url, source_type, sandbase_fallback_enabled, sandbase_only, feishu_group_id, is_monitoring, current_status, probe_health, pending_count, created_at, updated_at) "
            "VALUES ('ks_1', 'kuaishou_id', 'Anchor1', 'https://live.kuaishou.com/u/1', 'public_web', 0, 0, ?, 1, 'unknown', 'ok', 0, ?, ?)",
            (fg_id, now, now),
        )
        cur.execute(
            "INSERT INTO packaging_orders (material_id, photo_id, short_url_snapshot, package_type, comment_count, selected_comment_ids, comments_snapshot, customer_sn, order_start_num, order_end_num, order_num, status, created_at, updated_at) "
            "VALUES (?, 'legacy_m1', 'https://v.kuaishou.com/x', 'refined', 1, '[]', '[]', 'sn_legacy', 0, 0, 1, 'waiting_manual', ?, ?)",
            (mat_id, now, now),
        )
        cur.execute(
            "INSERT INTO creator_accounts (label, encrypted_cookies, status, created_at, updated_at) VALUES ('LegacyAcc', 'enc', 'active', ?, ?)",
            (now, now),
        )
        ca_id = cur.lastrowid
        cur.execute(
            "INSERT INTO visibility_logs (material_id, photo_id, creator_account_id, action, result_status, created_at) VALUES (?, 'legacy_m1', ?, 'hide', 'success', ?)",
            (mat_id, ca_id, now),
        )
        conn.commit()
    finally:
        conn.close()

    run_alembic("upgrade", "head")
    run_alembic("check")

    conn = sqlite3.connect(str(upgrade_db))
    try:
        cur = conn.cursor()
        first_brand_id = cur.execute(
            "SELECT id FROM brands WHERE code = 'CENSTO' LIMIT 1"
        ).fetchone()[0]

        for tbl in (
            "materials",
            "packaging_orders",
            "comment_groups",
            "live_rooms",
            "feishu_notification_groups",
            "creator_accounts",
            "visibility_logs",
        ):
            vals = [r[0] for r in cur.execute(f"SELECT brand_id FROM {tbl}").fetchall()]
            assert vals and all(v == first_brand_id for v in vals), f"{tbl} backfill failed: {vals}"

        now = "2026-12-05 12:05:00"
        cur.execute(
            "INSERT INTO brands (code, name, sort_order, is_active, created_at, updated_at) VALUES ('CREATOR', '造物者', 2, 1, ?, ?)",
            (now, now),
        )
        second_brand_id = cur.lastrowid

        # Duplicate names across DIFFERENT brands now succeed
        cur.execute(
            "INSERT INTO comment_groups (name, package_type, brand_id, created_at) VALUES ('共用分组名', 'crude', ?, ?)",
            (second_brand_id, now),
        )
        # Same brand + same name across DIFFERENT package_type (crude vs refined) now succeeds
        cur.execute(
            "INSERT INTO comment_groups (name, package_type, brand_id, created_at) VALUES ('共用分组名', 'refined', ?, ?)",
            (first_brand_id, now),
        )
        cur.execute(
            "INSERT INTO feishu_notification_groups (name, is_active, brand_id, created_at, updated_at) VALUES ('共用飞书名', 1, ?, ?, ?)",
            (second_brand_id, now, now),
        )
        conn.commit()

        # Duplicate (brand_id, package_type, name) in same brand must fail
        with pytest.raises(sqlite3.IntegrityError):
            cur.execute(
                "INSERT INTO comment_groups (name, package_type, brand_id, created_at) VALUES ('共用分组名', 'crude', ?, ?)",
                (first_brand_id, now),
            )
            conn.commit()
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            cur.execute(
                "INSERT INTO feishu_notification_groups (name, is_active, brand_id, created_at, updated_at) VALUES ('共用飞书名', 1, ?, ?, ?)",
                (first_brand_id, now, now),
            )
            conn.commit()
        conn.rollback()
    finally:
        conn.close()


def test_empty_brand_user_and_cross_brand_spu_live_image_probes(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    brand_a, brand_b = _get_seeded_brands(db_session)
    spu_a = BrandSpu(brand_id=brand_a.id, name="A_SPU", is_active=True)
    spu_b = BrandSpu(brand_id=brand_b.id, name="B_SPU", is_active=True)
    fg_a = FeishuNotificationGroup(name="FG_A", brand_id=brand_a.id, is_active=True)
    fg_b = FeishuNotificationGroup(name="FG_B", brand_id=brand_b.id, is_active=True)
    db_session.add_all([spu_a, spu_b, fg_a, fg_b])
    db_session.flush()

    room_a = LiveRoom(
        input_raw="ch_room_a",
        input_type="kuaishou_id",
        anchor_name="AnchorA",
        live_url="https://live.kuaishou.com/u/ch_room_a",
        brand_id=brand_a.id,
    )
    grp_b = CommentGroup(name="CG_B", package_type="crude", brand_id=brand_b.id, spu_id=spu_b.id)
    db_session.add_all([room_a, grp_b])
    db_session.flush()

    item_b = CommentItem(
        group_id=grp_b.id,
        package_type="crude",
        content="B图片评论",
        image_path="ch_b_secret.png",
    )
    db_session.add(item_b)
    db_session.commit()

    from app.config import settings

    settings.upload_path.mkdir(parents=True, exist_ok=True)
    (settings.upload_path / "ch_b_secret.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

    op_a = _create_user_and_headers(
        client, super_admin_headers, username="ch_op_a", role_codes=["operation_specialist"], brand_ids=[brand_a.id]
    )
    op_ab = _create_user_and_headers(
        client, super_admin_headers, username="ch_op_ab", role_codes=["operation_specialist"], brand_ids=[brand_a.id, brand_b.id]
    )
    op_none = _create_user_and_headers(
        client, super_admin_headers, username="ch_op_none", role_codes=["operation_specialist"], brand_ids=[]
    )

    # Empty-brand user edge cases
    assert client.get("/api/v1/brands/tree", headers=op_none).json() == []
    assert client.get(f"/api/v1/brands/{brand_a.id}/spus", headers=op_none).status_code == 403
    assert (
        client.post(
            "/api/v1/materials/batch-lookup",
            headers=op_none,
            json={"photo_ids": ["new_pid"]},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/materials/new_pid/refresh-short-url",
            headers=op_none,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/live/rooms",
            headers=op_none,
            json={"input_raw": "123456"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/feishu/groups",
            headers=op_none,
            json={"name": "fg_none"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/visibility/accounts",
            headers=op_none,
            json={"label": "ca", "cookies": "passToken=x"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/visibility/accounts/qr-session",
            headers=op_none,
            json={"label": "qr"},
        ).status_code
        == 403
    )
    assert client.post("/api/v1/packaging/orders/sync", headers=op_none).json() == {
        "polled": 0,
        "completed": 0,
        "updated": 0,
    }

    # Cross-brand SPU injection in batch-lookup & comments
    assert (
        client.post(
            "/api/v1/materials/batch-lookup",
            headers=op_a,
            json={"photo_ids": ["spu_inj_1"], "spu_id": spu_b.id},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/comments/groups",
            headers=op_a,
            json={"name": "cg_spu_inj", "package_type": "crude", "spu_id": spu_b.id},
        ).status_code
        == 400
    )

    # Cross-brand feishu_group_id in PATCH /live/rooms/{id}
    assert (
        client.patch(
            f"/api/v1/live/rooms/{room_a.id}",
            headers=op_a,
            json={"feishu_group_id": fg_b.id},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/live/rooms/{room_a.id}",
            headers=op_ab,
            json={"feishu_group_id": fg_b.id},
        ).status_code
        == 400
    )
    assert (
        client.patch(
            f"/api/v1/live/rooms/{room_a.id}",
            headers=op_a,
            json={"feishu_group_id": 999999},
        ).status_code
        == 400
    )

    # Comment image traversal & cross-brand query-token check
    for bad in ("..%2F..%2Fetc%2Fpasswd", "..%5C..%5Cwin.ini", "a%00.png"):
        r = client.get(f"/api/v1/comments/images/{bad}", headers=op_a)
        assert r.status_code in (400, 404)
    token_a = op_a["Authorization"].split(" ", 1)[1]
    assert (
        client.get(f"/api/v1/comments/images/ch_b_secret.png?token={token_a}").status_code == 403
    )


def test_materials_wildcard_escaping_all_operators(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    brand_a, _ = _get_seeded_brands(db_session)
    db_session.add_all(
        [
            Material(photo_id="norm_1", photo_name="普通素材", brand_id=brand_a.id, created_by=db_session.scalar(select(User.id).where(User.username == "operator_test"))),
            Material(photo_id="pct_%_1", photo_name="含%百分比", brand_id=brand_a.id, created_by=db_session.scalar(select(User.id).where(User.username == "operator_test"))),
            Material(photo_id="und___1", photo_name="含_下划线", brand_id=brand_a.id, created_by=db_session.scalar(select(User.id).where(User.username == "operator_test"))),
            Material(photo_id="bs_\\_1", photo_name="含\\反斜杠", brand_id=brand_a.id, created_by=db_session.scalar(select(User.id).where(User.username == "operator_test"))),
        ]
    )
    db_session.commit()

    for wc in ("%", "_", "\\"):
        assert (
            client.get("/api/v1/materials", headers=super_admin_headers, params={"photo_id": wc}).json()["total"]
            == 0
        )

    assert [
        m["photo_id"]
        for m in client.get("/api/v1/materials", headers=super_admin_headers, params={"photo_name": "%"}).json()["items"]
    ] == ["pct_%_1"]
    assert [
        m["photo_id"]
        for m in client.get("/api/v1/materials", headers=super_admin_headers, params={"photo_name": "_"}).json()["items"]
    ] == ["und___1"]
    assert [
        m["photo_id"]
        for m in client.get("/api/v1/materials", headers=super_admin_headers, params={"photo_name": "\\"}).json()["items"]
    ] == ["bs_\\_1"]


def test_tagging_failure_retry_and_metadata_idempotent_skip(
    client: TestClient,
    operator_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_encrypted_credential(
        db_session,
        provider="kuaishou_open",
        payload={"app_id": 1, "secret": "s", "access_token": "tok", "advertiser_id": "88001"},
        meta={"advertiser_id": "88001"},
    )
    save_encrypted_credential(
        db_session,
        provider="kuaishou_dsp_web",
        payload={"cookie": "dsp_sid=web88"},
    )
    m_retry = Material(
        photo_id="ch_retry_1",
        photo_name="不可改名_重试素材",
        photo_tag=[],
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    m_meta = Material(
        photo_id="ch_meta_skip_1",
        photo_name="不可改名_元数据已包装",
        photo_tag=None,
        brand_id=default_brand_id,
        created_by=db_session.scalar(select(User.id).where(User.username == "operator_test")),
    )
    db_session.add_all([m_retry, m_meta])
    db_session.commit()

    orig_client = httpx.Client
    calls: list[str] = []

    def fail_both(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "file/ad/video/update" in str(req.url):
            return httpx.Response(500, json={"message": "DSP error"})
        return httpx.Response(200, json={"code": -1, "message": "web failed"})

    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(fail_both)}),
    )
    r_fail = client.post(f"/api/v1/materials/{m_retry.photo_id}/rename", headers=operator_headers)
    assert r_fail.status_code == 200
    assert r_fail.json()["success"] is False
    assert r_fail.json()["rename_status"] == "failed"
    assert r_fail.json()["material"]["photo_name"] == "不可改名_重试素材"

    calls.clear()

    def tier2_ok(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "file/ad/video/update" in str(req.url):
            body = json.loads(req.content.decode("utf-8"))
            assert "photo_name" not in body
            assert body["photo_tag"] == [PACKAGED_TAG]
            return httpx.Response(200, json={"code": 40001, "message": "unsupported"})
        return httpx.Response(200, json={"success": True})

    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(tier2_ok)}),
    )
    r_ok = client.post(f"/api/v1/materials/{m_retry.photo_id}/rename", headers=operator_headers)
    assert r_ok.status_code == 200
    assert r_ok.json()["success"] is True
    assert r_ok.json()["rename_tier_used"] == "tier2_web_cookie"
    assert r_ok.json()["rename_error"] is None
    assert r_ok.json()["material"]["photo_tag"] == [PACKAGED_TAG]
    assert r_ok.json()["material"]["photo_name"] == "不可改名_重试素材"
    assert len(calls) == 2

    # Idempotent skip on second call
    calls.clear()
    r_skip = client.post(f"/api/v1/materials/{m_retry.photo_id}/rename", headers=operator_headers)
    assert r_skip.status_code == 200 and r_skip.json()["success"] is True
    assert calls == []

    # Metadata pre-check returns 已包装 -> update APIs never called
    calls.clear()

    def meta_has_tag(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        if "photo/v2/list" in str(req.url):
            return httpx.Response(
                200,
                json={"code": 0, "data": [{"photo_id": m_meta.photo_id, "photo_tag": ["已包装"]}]},
            )
        raise AssertionError(f"Unexpected update call: {req.url}")

    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, **{**kw, "transport": httpx.MockTransport(meta_has_tag)}),
    )
    r_meta = client.post(f"/api/v1/materials/{m_meta.photo_id}/rename", headers=operator_headers)
    assert r_meta.status_code == 200 and r_meta.json()["success"] is True
    assert r_meta.json()["material"]["photo_name"] == "不可改名_元数据已包装"
    assert len(calls) == 1 and "photo/v2/list" in calls[0]


def test_spu_batch_import_overlong_name_truncation_idempotency(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    """Regression test: batch SPU import must truncate name[:100] BEFORE duplicate detection."""
    brand_a, _ = _get_seeded_brands(db_session)
    prefix_100 = "X" * 100
    line_1 = f"{prefix_100}1"
    line_2 = f"{prefix_100}2"

    # Two >100-char lines sharing the same 100-char prefix in one batch must not 500
    r1 = client.post(
        f"/api/v1/brands/{brand_a.id}/spus/batch",
        headers=super_admin_headers,
        json={"text": f"{line_1}\n{line_2}"},
    )
    assert r1.status_code == 200, r1.text
    assert len(r1.json()["created"]) == 1
    assert len(r1.json()["skipped"]) == 1

    # Re-importing the same >100-char line must idempotently skip instead of 500 IntegrityError
    r2 = client.post(
        f"/api/v1/brands/{brand_a.id}/spus/batch",
        headers=super_admin_headers,
        json={"text": line_1},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["created"] == []
    assert len(r2.json()["skipped"]) == 1
