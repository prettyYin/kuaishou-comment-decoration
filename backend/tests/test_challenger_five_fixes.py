from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_json, encrypt_str
from app.models.auth import Brand
from app.models.packaging import CommentGroup
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount
from app.services.credential_pool import (
    detect_web_account_profile,
    test_pool_item as run_pool_item_test,
    update_pool_item,
)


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


# ---------------------------------------------------------------------------
# 1. R1/R2 DB migration & edge cases
# ---------------------------------------------------------------------------


def test_alembic_c9d0_to_e1f2_downgrade_and_reupgrade_fresh_db(
    tmp_path: Path,
) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    db_file = tmp_path / "alembic_roundtrip.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_file.as_posix()}"

    def run_alembic(*args: str) -> str:
        proc = subprocess.run(
            ["uv", "run", "--python", "3.12", "alembic", *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert (
            proc.returncode == 0
        ), f"alembic {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
        return proc.stdout + proc.stderr

    run_alembic("upgrade", "c9d0e1f2a3b4")
    run_alembic("upgrade", "e1f2a3b4c5d6")
    out_curr = run_alembic("current")
    assert "e1f2a3b4c5d6" in out_curr

    # Downgrade back to c9d0e1f2a3b4 and re-upgrade to head
    run_alembic("downgrade", "c9d0e1f2a3b4")
    out_down = run_alembic("current")
    assert "c9d0e1f2a3b4" in out_down

    run_alembic("upgrade", "head")
    run_alembic("check")
    out_head = run_alembic("current")
    assert "f8a9b0c1d2e3" in out_head


def test_alembic_upgrade_from_d0e1_like_db_cleans_comment_style_and_preserves_data(
    tmp_path: Path,
) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    db_file = tmp_path / "d0e1_like.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_file.as_posix()}"

    def run_alembic(*args: str) -> str:
        proc = subprocess.run(
            ["uv", "run", "--python", "3.12", "alembic", *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert (
            proc.returncode == 0
        ), f"alembic {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
        return proc.stdout + proc.stderr

    run_alembic("upgrade", "c9d0e1f2a3b4")

    # Simulate leftover d0e1f2a3b4c5 artifacts (comment_style col/index + packaging_comment_styles config)
    conn = sqlite3.connect(str(db_file))
    try:
        cur = conn.cursor()
        now = "2026-12-08 10:00:00"
        brand_row = cur.execute("SELECT id FROM brands WHERE code = 'CENSTO'").fetchone()
        if brand_row is not None:
            brand_id = brand_row[0]
        else:
            cur.execute(
                "INSERT INTO brands (code, name, sort_order, is_active, created_at, updated_at) "
                "VALUES ('CENSTO', '三资堂', 1, 1, ?, ?)",
                (now, now),
            )
            brand_id = cur.lastrowid
        cur.execute(
            "INSERT INTO comment_groups (name, package_type, brand_id, created_at) "
            "VALUES ('留存组', 'crude', ?, ?)",
            (brand_id, now),
        )
        grp_id = cur.lastrowid
        cur.execute("ALTER TABLE comment_items ADD COLUMN comment_style VARCHAR(64)")
        cur.execute(
            "CREATE INDEX ix_comment_items_comment_style ON comment_items (comment_style)"
        )
        cur.execute(
            "INSERT INTO comment_items (group_id, package_type, content, is_active, use_count, created_at, comment_style) "
            "VALUES (?, 'crude', '留存评论内容', 1, 0, ?, '种草安利')",
            (grp_id, now),
        )
        cur.execute(
            "INSERT INTO system_configs (key, value, description, updated_at) "
            "VALUES ('packaging_comment_styles', '[\"种草安利\"]', 'legacy', ?)",
            (now,),
        )
        conn.commit()
    finally:
        conn.close()

    run_alembic("upgrade", "head")
    run_alembic("check")

    conn = sqlite3.connect(str(db_file))
    try:
        cur = conn.cursor()
        cols = [r[1] for r in cur.execute("PRAGMA table_info(comment_items)").fetchall()]
        assert "comment_style" not in cols
        idxs = [r[1] for r in cur.execute("PRAGMA index_list(comment_items)").fetchall()]
        assert "ix_comment_items_comment_style" not in idxs
        cfg = cur.execute(
            "SELECT * FROM system_configs WHERE key = 'packaging_comment_styles'"
        ).fetchall()
        assert cfg == []

        # Preserved existing data
        items = cur.execute("SELECT content FROM comment_items").fetchall()
        assert items == [("留存评论内容",)]

        # Same brand + same name + opposite package_type now succeeds
        cur.execute(
            "INSERT INTO comment_groups (name, package_type, brand_id, created_at) "
            "VALUES ('留存组', 'refined', ?, ?)",
            (brand_id, now),
        )
        conn.commit()

        # Duplicate (brand_id, package_type, name) fails
        with pytest.raises(sqlite3.IntegrityError):
            cur.execute(
                "INSERT INTO comment_groups (name, package_type, brand_id, created_at) "
                "VALUES ('留存组', 'crude', ?, ?)",
                (brand_id, now),
            )
            conn.commit()
        conn.rollback()
    finally:
        conn.close()


def test_r2_whitespace_case_and_cross_brand_patch_collisions(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
) -> None:
    other_brand = db_session.scalar(
        select(Brand).where(Brand.id != default_brand_id).order_by(Brand.id.asc())
    )
    assert other_brand is not None

    # Create "组A" in crude
    r1 = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "组A", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r1.status_code == 201

    # Whitespace-padded " 组A " in same type (crude) -> stripped -> 409 duplicate
    r_ws_same = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": " 组A ", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r_ws_same.status_code == 409

    # Whitespace-padded " 组A " in opposite type (refined) -> 201 and stored stripped
    r_ws_cross = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": " 组A ", "package_type": "refined", "brand_id": default_brand_id},
    )
    assert r_ws_cross.status_code == 201
    assert r_ws_cross.json()["name"] == "组A"

    # Case sensitivity in SQLite UTF-8 binary collation ("GroupA" vs "groupa")
    r_case1 = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "GroupA", "package_type": "crude", "brand_id": default_brand_id},
    )
    r_case2 = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "groupa", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r_case1.status_code == 201
    assert r_case2.status_code == 201

    # PATCH whitespace collision on same type -> 409
    r_patch_ws = client.patch(
        f"/api/v1/comments/groups/{r_case1.json()['id']}",
        headers=super_admin_headers,
        json={"name": "  组A  "},
    )
    assert r_patch_ws.status_code == 409

    # PATCH changing brand_id into a brand that has same name in opposite type vs same type
    r_b2_refined = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "跨品牌迁移组", "package_type": "refined", "brand_id": other_brand.id},
    )
    assert r_b2_refined.status_code == 201

    r_b1_crude = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "跨品牌迁移组", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r_b1_crude.status_code == 201
    b1_crude_id = r_b1_crude.json()["id"]

    # Move crude group from brand_a to brand_b (brand_b only has refined with this name) -> 200
    r_move_ok = client.patch(
        f"/api/v1/comments/groups/{b1_crude_id}",
        headers=super_admin_headers,
        json={"brand_id": other_brand.id},
    )
    assert r_move_ok.status_code == 200
    assert r_move_ok.json()["brand_id"] == other_brand.id

    # Create another crude group in brand_a with same name, then try moving it to brand_b -> 409
    r_b1_crude2 = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "跨品牌迁移组", "package_type": "crude", "brand_id": default_brand_id},
    )
    assert r_b1_crude2.status_code == 201
    r_move_dup = client.patch(
        f"/api/v1/comments/groups/{r_b1_crude2.json()['id']}",
        headers=super_admin_headers,
        json={"brand_id": other_brand.id},
    )
    assert r_move_dup.status_code == 409


# ---------------------------------------------------------------------------
# 2. R4 Authorization & brand-null boundaries
# ---------------------------------------------------------------------------


def test_r4_oauth_accounts_rbac_many_accounts_universal_and_expired_boundaries(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    default_brand_id: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_brand = db_session.scalar(
        select(Brand).where(Brand.id != default_brand_id).order_by(Brand.id.asc())
    )
    assert other_brand is not None

    def _acc(name: str, bid: int | None, adv: str, st: str = "valid") -> KuaishouOAuthAccount:
        return KuaishouOAuthAccount(
            brand_id=bid,
            account_name=name,
            encrypted_access_token=encrypt_str(f"tok_{adv}"),
            encrypted_refresh_token=encrypt_str(f"ref_{adv}"),
            advertiser_ids=[adv],
            primary_advertiser_id=adv,
            status=st,
        )

    b1_accs = [
        _acc("B1_1", default_brand_id, "101", "valid"),
        _acc("B1_2", default_brand_id, "102", "valid"),
        _acc("B1_3", default_brand_id, "103", "expiring"),
        _acc("B1_4_expired", default_brand_id, "104", "expired"),
    ]
    b2_accs = [
        _acc("B2_1", other_brand.id, "201", "valid"),
        _acc("B2_2", other_brand.id, "202", "valid"),
        _acc("B2_3", other_brand.id, "203", "valid"),
    ]
    univ_accs = [
        _acc("UNIV_valid", None, "301", "valid"),
        _acc("UNIV_expired", None, "302", "expired"),
    ]
    db_session.add_all(b1_accs + b2_accs + univ_accs)
    db_session.commit()
    for a in b1_accs + b2_accs + univ_accs:
        db_session.refresh(a)

    op_b1 = _create_user_and_headers(
        client,
        super_admin_headers,
        username="r4_op_b1",
        role_codes=["operation_specialist"],
        brand_ids=[default_brand_id],
    )
    op_both = _create_user_and_headers(
        client,
        super_admin_headers,
        username="r4_op_both",
        role_codes=["operation_specialist"],
        brand_ids=[default_brand_id, other_brand.id],
    )
    op_none = _create_user_and_headers(
        client,
        super_admin_headers,
        username="r4_op_none",
        role_codes=["operation_specialist"],
        brand_ids=[],
    )

    # super_admin sees all 9 accounts
    r_sa = client.get("/api/v1/materials/oauth-accounts", headers=super_admin_headers)
    assert r_sa.status_code == 200
    assert len(r_sa.json()) == 9

    # op_b1 sees 4 (brand 1 incl. expired) + 2 (universal incl. expired) = 6; forbidden from brand 2
    r_op1 = client.get("/api/v1/materials/oauth-accounts", headers=op_b1)
    assert r_op1.status_code == 200
    assert {x["account_name"] for x in r_op1.json()} == {
        "B1_1",
        "B1_2",
        "B1_3",
        "B1_4_expired",
        "UNIV_valid",
        "UNIV_expired",
    }
    assert (
        client.get(
            f"/api/v1/materials/oauth-accounts?brand_id={other_brand.id}",
            headers=op_b1,
        ).status_code
        == 403
    )

    # op_both sees all 9 when unfiltered, and 3+2=5 when filtered to other_brand
    r_both = client.get("/api/v1/materials/oauth-accounts", headers=op_both)
    assert r_both.status_code == 200
    assert len(r_both.json()) == 9

    r_both_b2 = client.get(
        f"/api/v1/materials/oauth-accounts?brand_id={other_brand.id}",
        headers=op_both,
    )
    assert r_both_b2.status_code == 200
    assert {x["account_name"] for x in r_both_b2.json()} == {
        "B2_1",
        "B2_2",
        "B2_3",
        "UNIV_valid",
        "UNIV_expired",
    }

    # op_none (no brand access) receives [] (must not leak universal accounts)
    r_none = client.get("/api/v1/materials/oauth-accounts", headers=op_none)
    assert r_none.status_code == 200
    assert r_none.json() == []

    # Verify preview-lookup and batch-lookup accept a brand_b account when selected under "全部品牌"
    # (frontend resolves effectiveBrandId = selectedAccount.brand_id) and universal account with brand_id
    def _mock_esp_handler(request: httpx.Request) -> httpx.Response:
        if "photo/v2/list" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "photo_list": [
                            {
                                "photo_id": "52990001",
                                "photo_name": "造物者测试素材",
                                "photo_tag": [],
                            }
                        ]
                    },
                },
            )
        return httpx.Response(404, json={})

    orig_client = httpx.Client
    monkeypatch.setattr(
        "app.services.kuaishou_rename.httpx.Client",
        lambda *a, **kw: orig_client(*a, transport=httpx.MockTransport(_mock_esp_handler), **kw),
    )
    monkeypatch.setattr(
        "app.services.packaging.generate_share_short_url",
        lambda db, pid, http_client=None: (f"https://v.kuaishou.com/{pid}", f"文案 {pid}"),
    )

    b2_acc = b2_accs[0]
    univ_acc = univ_accs[0]

    r_prev = client.post(
        "/api/v1/materials/preview-lookup",
        headers=super_admin_headers,
        json={
            "photo_ids": ["52990001"],
            "brand_id": other_brand.id,
            "oauth_account_id": b2_acc.id,
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    assert r_prev.json()["items"][0]["found_in_esp"] is True

    r_batch = client.post(
        "/api/v1/materials/batch-lookup",
        headers=super_admin_headers,
        json={
            "photo_ids": ["52990001"],
            "brand_id": other_brand.id,
            "oauth_account_id": b2_acc.id,
        },
    )
    assert r_batch.status_code == 200, r_batch.text
    assert r_batch.json()["items"][0]["brand_id"] == other_brand.id
    assert r_batch.json()["items"][0]["oauth_account_id"] == b2_acc.id

    # Universal account works with any accessible brand
    r_univ_batch = client.post(
        "/api/v1/materials/batch-lookup",
        headers=op_b1,
        json={
            "photo_ids": ["52990002"],
            "brand_id": default_brand_id,
            "oauth_account_id": univ_acc.id,
        },
    )
    assert r_univ_batch.status_code == 200, r_univ_batch.text
    assert r_univ_batch.json()["items"][0]["oauth_account_id"] == univ_acc.id

    # Cross-brand account mismatch is rejected (brand_a with brand_b's account -> 400)
    r_mismatch = client.post(
        "/api/v1/materials/batch-lookup",
        headers=super_admin_headers,
        json={
            "photo_ids": ["52990003"],
            "brand_id": default_brand_id,
            "oauth_account_id": b2_acc.id,
        },
    )
    assert r_mismatch.status_code == 400


# ---------------------------------------------------------------------------
# 3. R5 Edge-case probes
# ---------------------------------------------------------------------------


def test_r5_detect_web_account_profile_edge_cases() -> None:
    # 1. Missing esp_ph cookie -> calls niu.e.kuaishou.com/rest/ad/user/info/v2 without query param
    no_esp_cookies = [{"name": "kuaishou.ad.esp_st", "value": "st_only"}]
    seen: list[str] = []

    def h_no_esp(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(
            200,
            json={
                "status": 200,
                "data": {
                    "userId": 100200,
                    "userName": "主号昵称",
                    "advertiserName": "广告主干扰名",
                },
            },
        )

    prof = detect_web_account_profile(
        "kuaishou_dsp_web",
        no_esp_cookies,
        http_client=httpx.Client(transport=httpx.MockTransport(h_no_esp)),
    )
    assert seen == ["https://niu.e.kuaishou.com/rest/ad/user/info/v2"]
    assert prof["display_name"] == "主号昵称"
    assert prof["account_id"] == "100200"

    # 2. niu returns HTTP 500, ad.e.kuaishou.com returns 200 with userName
    cookies_both = [
        {"name": "kuaishou.ad.esp_ph", "value": "ep1"},
        {"name": "kuaishou.ad.dsp_ph", "value": "dp1"},
    ]

    def h_500_then_ad(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "niu.e.kuaishou.com/rest/ad/user/info/v2" in u:
            return httpx.Response(500, text="Internal Server Error")
        if "ad.e.kuaishou.com/rest/ad/user/info/v2" in u:
            return httpx.Response(
                200,
                json={"data": {"userName": "AD兜底昵称", "userId": "554433"}},
            )
        return httpx.Response(404)

    prof_500 = detect_web_account_profile(
        "kuaishou_dsp_web",
        cookies_both,
        http_client=httpx.Client(transport=httpx.MockTransport(h_500_then_ad)),
    )
    assert prof_500["display_name"] == "AD兜底昵称"
    assert prof_500["account_id"] == "554433"

    # 3. niu returns 200 with empty/whitespace userName + HTML response on ad -> falls back cleanly without crash
    def h_empty_and_html(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "niu.e.kuaishou.com/rest/ad/user/info/v2" in u:
            return httpx.Response(
                200,
                json={
                    "status": 200,
                    "data": {"userName": "   ", "advertiserName": "派艺芽-睫毛膏-移动端（锦测）"},
                },
            )
        if "ad.e.kuaishou.com/rest/ad/user/info/v2" in u:
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><body>请登录</body></html>",
            )
        return httpx.Response(500, text="bad gateway")

    prof_empty = detect_web_account_profile(
        "kuaishou_dsp_web",
        cookies_both,
        http_client=httpx.Client(transport=httpx.MockTransport(h_empty_and_html)),
    )
    assert prof_empty["display_name"] is None


def test_r5_test_pool_item_qr_scan_custom_label_and_update_preserves_public_identifier(
    db_session: Session,
) -> None:
    cookies = [
        {"name": "kuaishou.ad.esp_st", "value": "esp_st_x"},
        {"name": "kuaishou.ad.esp_ph", "value": "esp_ph_x"},
        {"name": "passToken", "value": "pt_x"},
        {"name": "userId", "value": "4165694045"},
    ]

    # Case A: custom_label=False (or unset) with login_method="qr_scan" -> updated to Kuaishou nickname
    item_auto = CredentialPoolItem(
        provider="kuaishou_dsp_web",
        label="派艺芽-睫毛膏-移动端（锦测）",
        public_identifier="4165694045",
        encrypted_payload=encrypt_json({"cookies": cookies}),
        meta={
            "login_method": "qr_scan",
            "custom_label": False,
            "detected_name": "派艺芽-睫毛膏-移动端（锦测）",
        },
        is_active=True,
        status="active",
        sort_order=0,
    )
    # Case B: custom_label=True with login_method="qr_scan" -> label preserved
    item_custom = CredentialPoolItem(
        provider="kuaishou_dsp_web",
        label="派艺芽-睫毛膏-移动端（锦测）",
        public_identifier="4165694045",
        encrypted_payload=encrypt_json({"cookies": cookies}),
        meta={
            "login_method": "qr_scan",
            "custom_label": True,
            "detected_name": "派艺芽-睫毛膏-移动端（锦测）",
        },
        is_active=True,
        status="active",
        sort_order=1,
    )
    db_session.add_all([item_auto, item_custom])
    db_session.commit()
    db_session.refresh(item_auto)
    db_session.refresh(item_custom)

    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if req.method == "GET" and u.startswith("https://ad.e.kuaishou.com/"):
            return httpx.Response(200, text="<html>ok</html>")
        if req.method == "POST" and "niu.e.kuaishou.com/rest/ad/user/info/v2" in u:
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

    hc = httpx.Client(transport=httpx.MockTransport(handler))

    tested_auto = run_pool_item_test(db_session, item_auto, http_client=hc)
    assert tested_auto.label == "三资堂彩妆旗舰店"
    assert tested_auto.public_identifier == "4165694045"
    assert tested_auto.meta.get("detected_name") == "三资堂彩妆旗舰店"

    tested_custom = run_pool_item_test(db_session, item_custom, http_client=hc)
    assert tested_custom.label == "派艺芽-睫毛膏-移动端（锦测）"
    assert tested_custom.meta.get("detected_name") == "三资堂彩妆旗舰店"
    assert tested_custom.public_identifier == "4165694045"

    # Subsequent update_pool_item updating cookies (even without userId cookie + with meta nickname present)
    # must NOT overwrite existing public_identifier "4165694045" with a nickname!
    updated = update_pool_item(
        db_session,
        tested_auto,
        payload={"cookie": "kuaishou.ad.esp_ph=updated_ph_only"},
        meta={"nickname": "三资堂彩妆旗舰店"},
    )
    assert updated.public_identifier == "4165694045"
