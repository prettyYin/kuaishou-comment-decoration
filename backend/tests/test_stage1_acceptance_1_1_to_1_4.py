from __future__ import annotations

import os
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.pinyin_utils import brand_name_to_upper_pinyin
from app.core.rbac import ALL_PERMISSION_CODES, PERMISSION_DEFINITIONS, PRESET_ROLES
from app.core.security import DEFAULT_USER_PASSWORD, evaluate_password_strength, hash_password
from app.models.auth import AuditLog, Brand, BrandSpu, Role, User
from app.models.packaging import CommentGroup, Material
from app.seed import DEFAULT_BRANDS, seed_database


def _run_alembic(backend_dir: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    venv_alembic = backend_dir / ".venv" / "Scripts" / "alembic.exe"
    cmd = (
        [str(venv_alembic), *args]
        if venv_alembic.exists()
        else ["uv", "run", "--python", "3.12", "alembic", *args]
    )
    proc = subprocess.run(
        cmd,
        cwd=str(backend_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
    return proc


# =====================================================================
# R5 / R2.3 / R3.3: Alembic V3 Migration, Downgrade & Seed Idempotency
# =====================================================================


def test_alembic_v3_upgrade_downgrade_upgrade_and_check(tmp_path: Path) -> None:
    """Verify V3 incremental migration upgrades legacy brands/roles/users, downgrades cleanly, and passes alembic check."""
    backend_dir = Path(__file__).resolve().parents[1]
    mig_db = tmp_path / "v3_mig_probe.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{mig_db.as_posix()}"

    # 1. Upgrade to V2 baseline (d2e4f6a8b0c1)
    _run_alembic(backend_dir, env, "upgrade", "d2e4f6a8b0c1")

    conn = sqlite3.connect(str(mig_db))
    try:
        cur = conn.cursor()
        now = "2026-12-06 01:00:00"
        # Ensure legacy brands ('sanzitang', 'zaowuzhe'), legacy role ('operator'), and a user exist
        if not cur.execute("SELECT 1 FROM brands WHERE code = 'sanzitang'").fetchone():
            cur.execute(
                "INSERT INTO brands (code, name, logo_text, accent_color, sort_order, is_active, created_at, updated_at) "
                "VALUES ('sanzitang', '三资堂', '三', '#4f46e5', 1, 1, ?, ?)",
                (now, now),
            )
        if not cur.execute("SELECT 1 FROM brands WHERE code = 'zaowuzhe'").fetchone():
            cur.execute(
                "INSERT INTO brands (code, name, logo_text, accent_color, sort_order, is_active, created_at, updated_at) "
                "VALUES ('zaowuzhe', '造物者', '造', '#0ea5e9', 2, 1, ?, ?)",
                (now, now),
            )
        if not cur.execute("SELECT 1 FROM roles WHERE code = 'operator'").fetchone():
            cur.execute(
                "INSERT INTO roles (code, name, is_system, created_at) VALUES ('operator', '运营操作员', 1, ?)",
                (now,),
            )
        cur.execute(
            "INSERT INTO users (username, display_name, password_hash, is_active, created_at, updated_at) "
            "VALUES ('legacy_u1', '老用户', 'hash', 1, ?, ?)",
            (now, now),
        )
        conn.commit()
    finally:
        conn.close()

    # 2. Upgrade to head (V3) and check zero drift
    _run_alembic(backend_dir, env, "upgrade", "head")
    _run_alembic(backend_dir, env, "check")

    conn = sqlite3.connect(str(mig_db))
    try:
        cur = conn.cursor()
        brand_codes = {r[0]: r[1] for r in cur.execute("SELECT code, name FROM brands").fetchall()}
        assert "CENSTO" in brand_codes and brand_codes["CENSTO"] == "三资堂"
        assert "CREATOR" in brand_codes and brand_codes["CREATOR"] == "造物者"
        assert "sanzitang" not in brand_codes
        assert "zaowuzhe" not in brand_codes

        role_rows = {r[0]: r[1] for r in cur.execute("SELECT code, name FROM roles").fetchall()}
        assert "operation_specialist" in role_rows
        assert role_rows["operation_specialist"] == "运营专员"
        assert "operator" not in role_rows

        cols = {r[1] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
        assert {"must_change_password", "is_deleted", "deleted_at"} <= cols
        u_row = cur.execute(
            "SELECT must_change_password, is_deleted, deleted_at FROM users WHERE username = 'legacy_u1'"
        ).fetchone()
        assert u_row == (0, 0, None)
    finally:
        conn.close()

    # 3. Downgrade back to d2e4f6a8b0c1
    _run_alembic(backend_dir, env, "downgrade", "d2e4f6a8b0c1")

    conn = sqlite3.connect(str(mig_db))
    try:
        cur = conn.cursor()
        brand_codes = {r[0] for r in cur.execute("SELECT code FROM brands").fetchall()}
        assert {"sanzitang", "zaowuzhe"} <= brand_codes
        assert "CENSTO" not in brand_codes and "CREATOR" not in brand_codes

        role_rows = {r[0]: r[1] for r in cur.execute("SELECT code, name FROM roles").fetchall()}
        assert role_rows.get("operator") == "运营操作员"
        assert "operation_specialist" not in role_rows

        cols = {r[1] for r in cur.execute("PRAGMA table_info(users)").fetchall()}
        assert "must_change_password" not in cols
        assert "is_deleted" not in cols
        assert "deleted_at" not in cols
    finally:
        conn.close()

    # 4. Re-upgrade to head and verify alembic check
    _run_alembic(backend_dir, env, "upgrade", "head")
    _run_alembic(backend_dir, env, "check")


def test_seed_database_idempotent_role_and_brand_migration(db_session: Session) -> None:
    """Verify seed_database migrates legacy operator role & keeps CENSTO/CREATOR and admin defaults."""
    assert [b["code"] for b in DEFAULT_BRANDS] == ["CENSTO", "CREATOR"]

    # Simulate legacy role code in DB
    op_role = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    assert op_role is not None
    op_role.code = "operator"
    op_role.name = "运营操作员"
    db_session.commit()

    seed_database(db_session)
    db_session.expire_all()

    assert db_session.scalar(select(Role).where(Role.code == "operator")) is None
    migrated = db_session.scalar(select(Role).where(Role.code == "operation_specialist"))
    assert migrated is not None and migrated.name == "运营专员"

    admin_u = db_session.scalar(select(User).where(User.username == "admin"))
    assert admin_u is not None and admin_u.must_change_password is False


# =====================================================================
# R2: Brand Auto-Pinyin, Collision, Case-Insensitive Uniqueness, Reorder, No-SPU Copy
# =====================================================================


def test_brand_pinyin_utility_and_api_auto_generation_and_patch(
    client: TestClient,
    super_admin_headers: dict[str, str],
) -> None:
    # Unit tests for brand_name_to_upper_pinyin
    assert brand_name_to_upper_pinyin("三资堂") == "SANZITANG"
    assert brand_name_to_upper_pinyin("测试品牌") == "CESHIPINPAI"
    assert brand_name_to_upper_pinyin("跑红Pro1") == "PAOHONGPRO1"
    assert brand_name_to_upper_pinyin("ＡＢＣ　１２３") == "ABC123"
    assert brand_name_to_upper_pinyin("---!!!") == "BRAND"
    assert len(brand_name_to_upper_pinyin("超长品牌名称" * 20, max_length=64)) <= 64

    # Empty name error message must not mention 品牌编码 or SPU
    empty_name = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "   ", "code": ""},
    )
    assert empty_name.status_code in (400, 422)
    assert "品牌编码" not in empty_name.text
    assert "SPU" not in empty_name.text

    # Auto-generation when code omitted or whitespace
    r1 = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "测诗品牌"},
    )
    assert r1.status_code == 201, r1.text
    assert r1.json()["code"] == "CESHIPINPAI"

    # Homophone pinyin collision -> _2, _3
    r2 = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "测实品牌", "code": "   "},
    )
    assert r2.status_code == 201, r2.text
    assert r2.json()["code"] == "CESHIPINPAI_2"

    r3 = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "测世品牌", "code": None},
    )
    assert r3.status_code == 201, r3.text
    assert r3.json()["code"] == "CESHIPINPAI_3"

    # Explicit case-insensitive uniqueness (409)
    assert (
        client.post(
            "/api/v1/brands",
            headers=super_admin_headers,
            json={"name": "小写冲突", "code": "censto"},
        ).status_code
        == 409
    )

    # Explicit mixed-case code preserved, and auto-gen avoids case-insensitive collision
    r_mix = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "显式牌", "code": "xiaoHong"},
    )
    assert r_mix.status_code == 201
    assert r_mix.json()["code"] == "xiaoHong"

    r_auto_coll = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "小红"},
    )
    assert r_auto_coll.status_code == 201
    assert r_auto_coll.json()["code"] == "XIAOHONG_2"

    # PATCH: omitting code keeps existing code
    b1_id = r1.json()["id"]
    p_keep = client.patch(
        f"/api/v1/brands/{b1_id}",
        headers=super_admin_headers,
        json={"name": "全新名称牌"},
    )
    assert p_keep.status_code == 200
    assert p_keep.json()["code"] == "CESHIPINPAI"

    # PATCH: sending blank code triggers auto-generation from effective name
    p_blank = client.patch(
        f"/api/v1/brands/{b1_id}",
        headers=super_admin_headers,
        json={"code": "  "},
    )
    assert p_blank.status_code == 200
    assert p_blank.json()["code"] == "QUANXINMINGCHENGPAI"

    # PATCH: explicit conflicting code (case-insensitive) -> 409; self case-change -> 200
    assert (
        client.patch(
            f"/api/v1/brands/{b1_id}",
            headers=super_admin_headers,
            json={"code": "XIAOHONG"},
        ).status_code
        == 409
    )
    p_case = client.patch(
        f"/api/v1/brands/{r_mix.json()['id']}",
        headers=super_admin_headers,
        json={"code": "XiaoHong"},
    )
    assert p_case.status_code == 200
    assert p_case.json()["code"] == "XiaoHong"


def test_brand_and_product_reorder_persistence_and_batch_sort_order(
    client: TestClient,
    super_admin_headers: dict[str, str],
) -> None:
    # Add 3rd brand without sort_order -> auto max + 1
    b3 = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "第三品牌"},
    )
    assert b3.status_code == 201
    b3_id = b3.json()["id"]
    assert b3.json()["sort_order"] == 3

    brands_before = client.get("/api/v1/brands", headers=super_admin_headers).json()
    ids_before = [b["id"] for b in brands_before]
    assert len(ids_before) == 3

    # Validation errors on PUT /brands/reorder
    assert (
        client.put(
            "/api/v1/brands/reorder",
            headers=super_admin_headers,
            json={"brand_ids": []},
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/api/v1/brands/reorder",
            headers=super_admin_headers,
            json={"brand_ids": [ids_before[0], ids_before[0]]},
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/api/v1/brands/reorder",
            headers=super_admin_headers,
            json={"brand_ids": [ids_before[0], 999999]},
        ).status_code
        == 400
    )

    # Reorder reverse + partial reorder test
    reversed_ids = list(reversed(ids_before))
    ro_resp = client.put(
        "/api/v1/brands/reorder",
        headers=super_admin_headers,
        json={"brand_ids": reversed_ids},
    )
    assert ro_resp.status_code == 200
    assert [b["id"] for b in ro_resp.json()] == reversed_ids
    assert [b["sort_order"] for b in ro_resp.json()] == [1, 2, 3]

    # Reflected on GET /brands and GET /brands/tree
    assert [b["id"] for b in client.get("/api/v1/brands", headers=super_admin_headers).json()] == reversed_ids
    assert [b["id"] for b in client.get("/api/v1/brands/tree", headers=super_admin_headers).json()] == reversed_ids

    # Partial reorder appends omitted brands preserving relative order
    partial_ro = client.put(
        "/api/v1/brands/reorder",
        headers=super_admin_headers,
        json={"brand_ids": [ids_before[1]]},
    )
    assert partial_ro.status_code == 200
    assert [b["id"] for b in partial_ro.json()] == [ids_before[1], reversed_ids[0], reversed_ids[2]]

    # Products: create + batch import sequential sort_order (not 0) + reorder
    p1 = client.post(
        f"/api/v1/brands/{b3_id}/spus",
        headers=super_admin_headers,
        json={"name": "商品一"},
    )
    assert p1.status_code == 201 and p1.json()["sort_order"] == 1

    batch = client.post(
        f"/api/v1/brands/{b3_id}/spus/batch",
        headers=super_admin_headers,
        json={"text": "商品二\n商品三 | P3 | 描述"},
    )
    assert batch.status_code == 200
    created_batch = batch.json()["created"]
    assert [s["sort_order"] for s in created_batch] == [2, 3]

    spu_ids = [p1.json()["id"], created_batch[0]["id"], created_batch[1]["id"]]

    # Cross-brand or unknown SPU reorder rejected
    other_spu = client.post(
        f"/api/v1/brands/{ids_before[0]}/spus",
        headers=super_admin_headers,
        json={"name": "其他品牌商品"},
    )
    assert other_spu.status_code == 201
    assert (
        client.put(
            "/api/v1/brands/999999/spus/reorder",
            headers=super_admin_headers,
            json={"spu_ids": spu_ids},
        ).status_code
        == 404
    )
    assert (
        client.put(
            f"/api/v1/brands/{b3_id}/spus/reorder",
            headers=super_admin_headers,
            json={"spu_ids": [spu_ids[0], other_spu.json()["id"]]},
        ).status_code
        == 400
    )
    assert (
        client.put(
            f"/api/v1/brands/{b3_id}/spus/reorder",
            headers=super_admin_headers,
            json={"spu_ids": [spu_ids[0], spu_ids[0]]},
        ).status_code
        == 400
    )

    new_spu_order = [spu_ids[2], spu_ids[0], spu_ids[1]]
    spu_ro = client.put(
        f"/api/v1/brands/{b3_id}/spus/reorder",
        headers=super_admin_headers,
        json={"spu_ids": new_spu_order},
    )
    assert spu_ro.status_code == 200
    assert [s["id"] for s in spu_ro.json()] == new_spu_order
    assert [s["sort_order"] for s in spu_ro.json()] == [1, 2, 3]

    listed = client.get(f"/api/v1/brands/{b3_id}/spus", headers=super_admin_headers).json()
    assert [s["id"] for s in listed] == new_spu_order


def test_no_spu_text_in_permissions_and_user_facing_errors(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    perm_map = dict((code, name) for code, name, _ in PERMISSION_DEFINITIONS)
    assert perm_map["brand:read"] == "查看品牌与商品"
    assert perm_map["brand:create"] == "新增品牌与商品"
    for code, name, _ in PERMISSION_DEFINITIONS:
        assert "SPU" not in name, f"Permission {code} still contains SPU: {name}"

    b1 = db_session.scalar(select(Brand).where(Brand.code == "CENSTO"))
    b2 = db_session.scalar(select(Brand).where(Brand.code == "CREATOR"))
    assert b1 is not None and b2 is not None
    spu2 = BrandSpu(brand_id=b2.id, name="造物者商品A", is_active=True)
    mat1 = Material(photo_id="mat_no_spu_err", brand_id=b1.id)
    db_session.add_all([spu2, mat1])
    db_session.commit()

    r_cg = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "测试组", "package_type": "crude", "brand_id": b1.id, "spu_id": spu2.id},
    )
    assert r_cg.status_code == 400
    assert "SPU" not in r_cg.json()["detail"].upper()

    r_mat = client.patch(
        f"/api/v1/materials/{mat1.photo_id}",
        headers=super_admin_headers,
        json={"spu_id": spu2.id},
    )
    assert r_mat.status_code == 400
    assert "SPU" not in r_mat.json()["detail"].upper()


# =====================================================================
# R3: Users & Permissions, Password Strength, Force Reset & Soft Delete
# =====================================================================


def test_password_strength_rules() -> None:
    assert DEFAULT_USER_PASSWORD == "paohong@666888"
    assert evaluate_password_strength("") == "weak"
    assert evaluate_password_strength("Ab1!xyz") == "weak"       # < 8 chars
    assert evaluate_password_strength("abcdefgh") == "weak"      # 1 class
    assert evaluate_password_strength("1234567890") == "weak"    # 1 class
    assert evaluate_password_strength("abcd1234") == "medium"    # 8 chars, 2 classes
    assert evaluate_password_strength("Abcdefgh") == "medium"    # 8 chars, 2 classes
    assert evaluate_password_strength("abcdefgh12") == "medium"  # 10 chars, 2 classes
    assert evaluate_password_strength("Ab1!abcd") == "medium"    # 8 chars, 4 classes (<10)
    assert evaluate_password_strength("Ab1!abcde") == "medium"   # 9 chars, 4 classes (<10)
    assert evaluate_password_strength("Admin@1234") == "strong"  # 10 chars, 4 classes
    assert evaluate_password_strength("paohong@666888") == "strong"


def test_user_management_duplicate_display_name_default_pw_force_reset_and_soft_delete(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    assert "operator" not in PRESET_ROLES
    assert PRESET_ROLES["operation_specialist"]["name"] == "运营专员"

    b1 = db_session.scalar(select(Brand).where(Brand.code == "CENSTO"))
    assert b1 is not None

    # 1. Blank password defaults to paohong@666888 + must_change_password=True; duplicate display_name allowed
    u1_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "op_default_pw",
            "display_name": "相同昵称",
            "password": "   ",
            "role_codes": ["operation_specialist"],
            "brand_ids": [b1.id],
        },
    )
    assert u1_resp.status_code == 201, u1_resp.text
    u1_data = u1_resp.json()
    assert u1_data["must_change_password"] is True
    assert u1_data["is_deleted"] is False

    u2_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "op_same_nick",
            "display_name": "相同昵称",
            "role_codes": ["operation_specialist"],
            "brand_ids": [b1.id],
        },
    )
    assert u2_resp.status_code == 201
    assert u2_resp.json()["display_name"] == "相同昵称"

    # Short non-empty password -> 422
    assert (
        client.post(
            "/api/v1/rbac/users",
            headers=super_admin_headers,
            json={
                "username": "short_pw_u",
                "display_name": "短密",
                "password": "123",
                "role_codes": ["viewer"],
            },
        ).status_code
        == 422
    )

    # 2. First login with default password -> must_change_password=True
    login_u1 = client.post(
        "/api/v1/auth/login",
        json={"username": "op_default_pw", "password": DEFAULT_USER_PASSWORD},
    )
    assert login_u1.status_code == 200
    assert login_u1.json()["user"]["must_change_password"] is True
    u1_tok = login_u1.json()["access_token"]
    u1_headers = {"Authorization": f"Bearer {u1_tok}"}

    # Weak new password -> 400
    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=u1_headers,
            json={"new_password": "abcdefgh"},
        ).status_code
        == 400
    )
    # Same as current password -> 400
    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=u1_headers,
            json={"new_password": DEFAULT_USER_PASSWORD},
        ).status_code
        == 400
    )
    # Wrong old_password even during forced reset -> 400
    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=u1_headers,
            json={"old_password": "wrong_old", "new_password": "NewMedium12"},
        ).status_code
        == 400
    )

    # Forced reset omitting old_password with medium password -> 200, clears flag
    chg1 = client.post(
        "/api/v1/auth/change-password",
        headers=u1_headers,
        json={"new_password": "NewMedium12"},
    )
    assert chg1.status_code == 200
    assert chg1.json()["must_change_password"] is False

    # Normal change-password now REQUIRES old_password
    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=u1_headers,
            json={"new_password": "Strong@Pass123"},
        ).status_code
        == 400
    )
    chg2 = client.post(
        "/api/v1/auth/change-password",
        headers=u1_headers,
        json={"old_password": "NewMedium12", "new_password": "Strong@Pass123"},
    )
    assert chg2.status_code == 200

    # 3. PATCH user: blank password does NOT trigger 422 or set must_change_password
    p_blank = client.patch(
        f"/api/v1/rbac/users/{u1_data['id']}",
        headers=super_admin_headers,
        json={"display_name": "改昵称不改密", "password": ""},
    )
    assert p_blank.status_code == 200
    assert p_blank.json()["must_change_password"] is False

    # PATCH user with new password -> sets must_change_password=True
    p_reset = client.patch(
        f"/api/v1/rbac/users/{u1_data['id']}",
        headers=super_admin_headers,
        json={"password": "AdminReset@999"},
    )
    assert p_reset.status_code == 200
    assert p_reset.json()["must_change_password"] is True

    relogin = client.post(
        "/api/v1/auth/login",
        json={"username": "op_default_pw", "password": "AdminReset@999"},
    )
    assert relogin.status_code == 200 and relogin.json()["user"]["must_change_password"] is True
    active_u1_tok = relogin.json()["access_token"]

    # 4. Soft delete flow
    me_admin = client.get("/api/v1/auth/me", headers=super_admin_headers).json()
    # Cannot delete self
    assert (
        client.delete(f"/api/v1/rbac/users/{me_admin['id']}", headers=super_admin_headers).status_code
        == 400
    )
    # Cannot delete active user
    assert (
        client.delete(f"/api/v1/rbac/users/{u1_data['id']}", headers=super_admin_headers).status_code
        == 400
    )

    # Disable then delete
    assert (
        client.patch(
            f"/api/v1/rbac/users/{u1_data['id']}",
            headers=super_admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )
    del_resp = client.delete(
        f"/api/v1/rbac/users/{u1_data['id']}",
        headers=super_admin_headers,
    )
    assert del_resp.status_code == 200

    db_session.expire_all()
    u1_db = db_session.scalar(select(User).where(User.id == u1_data["id"]))
    assert u1_db is not None
    assert u1_db.is_deleted is True
    assert u1_db.is_active is False
    assert u1_db.deleted_at is not None

    # Token invalidated, login forbidden, hidden from GET /rbac/users, PATCH/DELETE 404, username still reserved (409)
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {active_u1_tok}"}).status_code
        == 401
    )
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"username": "op_default_pw", "password": "AdminReset@999"},
    )
    assert bad_login.status_code == 403

    listed_ids = {
        u["id"]
        for u in client.get(
            "/api/v1/rbac/users?page_size=100", headers=super_admin_headers
        ).json()["items"]
    }
    assert u1_data["id"] not in listed_ids
    assert (
        client.patch(
            f"/api/v1/rbac/users/{u1_data['id']}",
            headers=super_admin_headers,
            json={"is_active": True},
        ).status_code
        == 404
    )
    assert (
        client.delete(f"/api/v1/rbac/users/{u1_data['id']}", headers=super_admin_headers).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/rbac/users",
            headers=super_admin_headers,
            json={
                "username": "op_default_pw",
                "display_name": "复用用户名",
                "role_codes": ["viewer"],
            },
        ).status_code
        == 409
    )


# =====================================================================
# R4: Audit Logs Display Name, Role Priority, Chinese Labels & Semantic Filters
# =====================================================================


def test_audit_logs_chinese_descriptions_role_priority_and_filters(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    b1 = db_session.scalar(select(Brand).where(Brand.code == "CENSTO"))
    assert b1 is not None

    # Create operator with special wildcard chars in display_name and multi-role priority [viewer, operation_specialist]
    create_op = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "op_audit_1",
            "display_name": "小张专员_100%",
            "password": "AuditPass@123",
            "role_codes": ["viewer", "operation_specialist"],
            "brand_ids": [b1.id],
        },
    )
    assert create_op.status_code == 201
    op_id = create_op.json()["id"]

    # Login with leading/trailing whitespace to verify AuditMiddleware strip & username fallback
    login_op = client.post(
        "/api/v1/auth/login",
        json={"username": " op_audit_1 ", "password": "AuditPass@123"},
    )
    assert login_op.status_code == 200
    op_headers = {"Authorization": f"Bearer {login_op.json()['access_token']}"}

    # Force password change
    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=op_headers,
            json={"new_password": "AuditPass@456"},
        ).status_code
        == 200
    )

    # Admin RBAC mutations: disable, enable, reset password, edit user
    assert (
        client.patch(
            f"/api/v1/rbac/users/{op_id}",
            headers=super_admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/rbac/users/{op_id}",
            headers=super_admin_headers,
            json={"is_active": True},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/rbac/users/{op_id}",
            headers=super_admin_headers,
            json={"password": "ResetAudit@789"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/rbac/users/{op_id}",
            headers=super_admin_headers,
            json={"display_name": "小张专员_100%", "is_active": True},
        ).status_code
        == 200
    )

    # Brand create + reorder + delete; comment group create + pick-preview (probe_test)
    b_new = client.post(
        "/api/v1/brands",
        headers=super_admin_headers,
        json={"name": "审计测试牌"},
    )
    assert b_new.status_code == 201
    assert (
        client.put(
            "/api/v1/brands/reorder",
            headers=super_admin_headers,
            json={"brand_ids": [b_new.json()["id"], b1.id]},
        ).status_code
        == 200
    )
    assert (
        client.delete(
            f"/api/v1/brands/{b_new.json()['id']}",
            headers=super_admin_headers,
        ).status_code
        == 200
    )

    # Verify audit log items & Chinese labels
    all_logs = client.get(
        "/api/v1/audit/logs?page_size=50",
        headers=super_admin_headers,
    )
    assert all_logs.status_code == 200
    items: list[dict[str, Any]] = all_logs.json()["items"]

    op_login_log = next(
        (x for x in items if x["path"] == "/api/v1/auth/login" and x["username"] == "op_audit_1"),
        None,
    )
    assert op_login_log is not None
    assert op_login_log["display_name"] == "小张专员_100%"
    assert op_login_log["operator_role"] == "运营专员"
    assert op_login_log["action_label"] == "登录系统"
    assert op_login_log["action_description"] == "登录系统"
    assert op_login_log["resource_label"] == "认证与密码"

    chg_pw_log = next(
        (x for x in items if x["path"] == "/api/v1/auth/change-password"),
        None,
    )
    assert chg_pw_log is not None
    assert chg_pw_log["action_label"] == "修改登录密码"
    assert chg_pw_log["action_description"] == "修改登录密码"

    patch_logs = [x for x in items if x["path"] == f"/api/v1/rbac/users/{op_id}"]
    patch_labels = [x["action_label"] for x in patch_logs]
    assert "停用用户" in patch_labels
    assert "启用用户" in patch_labels
    assert "重置用户密码" in patch_labels
    assert "编辑用户" in patch_labels

    # Fuzzy search by display_name (including login log with user_id=None) + wildcard escaping
    by_nick = client.get(
        "/api/v1/audit/logs",
        headers=super_admin_headers,
        params={"username": "小张专员"},
    )
    assert by_nick.status_code == 200
    assert by_nick.json()["total"] >= 2
    assert all(x["username"] == "op_audit_1" for x in by_nick.json()["items"])

    # Wildcard '%' must be escaped and NOT match admin logs
    by_pct = client.get(
        "/api/v1/audit/logs",
        headers=super_admin_headers,
        params={"username": "100%"},
    )
    assert by_pct.status_code == 200
    assert by_pct.json()["total"] >= 2
    assert all(x["username"] == "op_audit_1" for x in by_pct.json()["items"])

    bare_pct = client.get(
        "/api/v1/audit/logs",
        headers=super_admin_headers,
        params={"username": "%_NO_MATCH_%"},
    )
    assert bare_pct.status_code == 200 and bare_pct.json()["total"] == 0

    # Semantic action dropdown filters
    for cat in ("login", "change_password", "create", "update", "delete", "reorder"):
        r_cat = client.get(
            "/api/v1/audit/logs",
            headers=super_admin_headers,
            params={"action": cat},
        )
        assert r_cat.status_code == 200
        assert r_cat.json()["total"] >= 1, f"Expected >=1 log for action={cat}"

    # Verify probe_test and business_exec queries succeed (and match seeded AuditLog rows if present)
    db_session.add_all(
        [
            AuditLog(
                user_id=op_id,
                username="op_audit_1",
                action="POST /api/v1/live/rooms/1/check-now",
                resource_type="live",
                resource_id="1",
                method="POST",
                path="/api/v1/live/rooms/1/check-now",
                status_code=200,
                request_summary={},
            ),
            AuditLog(
                user_id=op_id,
                username="op_audit_1",
                action="POST /api/v1/packaging/orders",
                resource_type="packaging",
                resource_id="1",
                method="POST",
                path="/api/v1/packaging/orders",
                status_code=200,
                request_summary={},
            ),
        ]
    )
    db_session.commit()

    probe_resp = client.get(
        "/api/v1/audit/logs",
        headers=super_admin_headers,
        params={"action": "probe_test", "resource_type": "live"},
    )
    assert probe_resp.status_code == 200
    assert probe_resp.json()["total"] >= 1
    assert probe_resp.json()["items"][0]["action_label"] == "手动探测直播间"
    assert probe_resp.json()["items"][0]["resource_label"] == "直播间监控"

    biz_resp = client.get(
        "/api/v1/audit/logs",
        headers=super_admin_headers,
        params={"action": "business_exec", "resource_type": "packaging"},
    )
    assert biz_resp.status_code == 200
    assert biz_resp.json()["total"] >= 1
    assert biz_resp.json()["items"][0]["action_label"] == "发起包装下单"
    assert biz_resp.json()["items"][0]["resource_label"] == "包装订单与嗨创"


def test_alembic_mysql8_offline_sql_v3_migration() -> None:
    """Verify V3 Alembic migration compiles cleanly to MySQL 8.0 offline SQL without errors."""
    backend_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["DATABASE_URL"] = "mysql+pymysql://user:pass@localhost:3306/db"
    proc = _run_alembic(backend_dir, env, "upgrade", "d2e4f6a8b0c1:head", "--sql")
    sql_out = proc.stdout
    assert "ALTER TABLE users" in sql_out
    assert "must_change_password" in sql_out
    assert "is_deleted" in sql_out
    assert "deleted_at" in sql_out
    assert "UPDATE brands" in sql_out
    assert "CENSTO" in sql_out and "CREATOR" in sql_out
    assert "UPDATE roles" in sql_out
    assert "operation_specialist" in sql_out


def test_concurrent_colliding_auto_pinyin_brand_creation(
    client: TestClient,
    super_admin_headers: dict[str, str],
) -> None:
    """Concurrent POST /brands with homophone Chinese names must never 500 IntegrityError."""
    homophones = ["大明", "大名", "达明", "答名"]

    def _create_brand(name: str) -> tuple[int, str]:
        resp = client.post(
            "/api/v1/brands",
            headers=super_admin_headers,
            json={"name": name},
        )
        code = resp.json().get("code", "") if resp.status_code == 201 else resp.text
        return resp.status_code, str(code)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_create_brand, homophones))

    assert all(status == 201 for status, _ in results), f"Concurrent brand creation failed: {results}"
    codes = {code for _, code in results}
    assert codes == {"DAMING", "DAMING_2", "DAMING_3", "DAMING_4"}, f"Unexpected codes: {codes}"
