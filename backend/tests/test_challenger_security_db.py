from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

import app.config as config_module
from app.config import settings
from app.core.audit import REDACTED
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models import Base
from app.models.auth import AuditLog, Permission, Role, User


def test_mysql8_ddl_offline_compilation_all_tables() -> None:
    """Verify MySQL DDL including the clip lab tables."""
    dialect = mysql.dialect()
    tables = list(Base.metadata.sorted_tables)
    assert len(tables) == 53, f"Expected 53 tables, found {len(tables)}"
    assert {"clip_locks", "clip_outputs", "clip_output_serials", "clip_placements"} <= {t.name for t in tables}
    assert {"clip_assets", "clip_asset_actions", "clip_asset_members", "clip_asset_search_terms",
            "clip_library_imports", "clip_library_media", "clip_name_counters",
            "clip_name_allocations", "clip_asset_groups", "clip_output_usages"} <= {t.name for t in tables}
    assert {"clip_sources", "clip_uploads", "clip_revisions", "clip_jobs", "clip_group_labels"} <= {t.name for t in tables}

    non_fk_id_cols = {
        "updated_by",
        "creator_account_id",
        "confirmed_by",
        "created_by",
        "operator_id",
    }

    errors: list[str] = []
    for table in tables:
        ddl = str(CreateTable(table).compile(dialect=dialect))
        if "CHARSET=utf8mb4" not in ddl and "CHARACTER SET utf8mb4" not in ddl:
            errors.append(f"{table.name}: missing utf8mb4 charset")
        if "utf8mb4_unicode_ci" not in ddl:
            errors.append(f"{table.name}: missing utf8mb4_unicode_ci collation")

        for col in table.columns:
            compiled_type = str(col.type.compile(dialect=dialect))
            if "VARCHAR" in compiled_type.upper() and "(" not in compiled_type:
                errors.append(f"{table.name}.{col.name}: unbounded VARCHAR ({compiled_type})")
            for fk in col.foreign_keys:
                ref_type = str(fk.column.type.compile(dialect=dialect))
                if compiled_type != ref_type:
                    errors.append(
                        f"{table.name}.{col.name} ({compiled_type}) != "
                        f"FK {fk.column.table.name}.{fk.column.name} ({ref_type})"
                    )
            if col.name in non_fk_id_cols and "BIGINT" not in compiled_type.upper():
                errors.append(
                    f"{table.name}.{col.name}: expected BIGINT on MySQL, got {compiled_type}"
                )

    assert not errors, "MySQL 8.0 DDL portability errors:\n" + "\n".join(errors)


def test_comment_images_path_traversal_and_null_byte_safety(
    test_engine: Engine,
    super_admin_headers: dict[str, str],
) -> None:
    """Path traversal & null-byte filenames must be rejected with 400/404, never 500 or file leak."""
    traversal_inputs = [
        "..%2F..%2F.env",
        "..%5C..%5C.env",
        "..\\config.py",
        "..%2Fconfig.py",
        "../../.env",
        ".",
        "..",
        "sub/file.png",
        "foo%00bar.png",
        "foo.png%00.jpg",
    ]
    with TestClient(app, raise_server_exceptions=False) as safe_client:
        for raw_name in traversal_inputs:
            resp = safe_client.get(
                f"/api/v1/comments/images/{raw_name}",
                headers=super_admin_headers,
            )
            assert resp.status_code in (400, 404), (
                f"Unexpected status {resp.status_code} for image filename {raw_name!r}: {resp.text[:120]}"
            )
            assert "FERNET_KEY" not in resp.text
            assert "JWT_SECRET_KEY" not in resp.text


def test_audit_sanitizer_mixed_case_nested_sandbase_key_and_multipart(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    """Verify nested mixed-case secrets, sandbase 'key', camelCase keys, and binary multipart uploads."""
    secrets_sent = [
        "sk-sandbase-key-plain-9911",
        "sk-sandbase-camelcase-9922",
        "mixed-tokenkey-9933",
        "mixed-app-secret-9944",
        "raw-bearer-value-9955",
        "snake-auth-code-9966",
        "camel-authcode-9977",
        "camel-fernetkey-9988",
        "https://open.feishu.cn/open-apis/bot/v2/hook/secret9999",
    ]

    put_resp = client.put(
        "/api/v1/system/credentials",
        headers=super_admin_headers,
        json={
            "provider": "sandbase",
            "payload": {
                "key": secrets_sent[0],
                "apiKey": secrets_sent[1],
                "TokenKey": secrets_sent[2],
                "App_Secret": secrets_sent[3],
                "Authorization": f"Bearer {secrets_sent[4]}",
                "auth_code": secrets_sent[5],
                "authCode": secrets_sent[6],
                "nested": [
                    {
                        "fernetKey": secrets_sent[7],
                        "webhookUrl": secrets_sent[8],
                    }
                ],
            },
        },
    )
    assert put_resp.status_code == 200

    # Real multipart refined comment image upload with binary non-UTF8 PNG header
    grp_resp = client.post(
        "/api/v1/comments/groups",
        headers=super_admin_headers,
        json={"name": "challenger_refined_grp", "package_type": "refined"},
    )
    assert grp_resp.status_code == 201
    gid = grp_resp.json()["id"]

    binary_png = b"\x89PNG\r\n\x1a\n\xff\xfe\xfd\x00\x01\x02\x03"
    up_resp = client.post(
        "/api/v1/comments/items",
        headers=super_admin_headers,
        data={"group_id": str(gid), "package_type": "refined", "content": "精包图评"},
        files={"image": ("../../traversal_attempt.png", binary_png, "image/png")},
    )
    assert up_resp.status_code == 201
    saved_name = up_resp.json()[0]["image_path"]
    assert saved_name and "/" not in saved_name and "\\" not in saved_name

    # Uploaded image is retrievable with valid auth, blocked without auth
    assert client.get(f"/api/v1/comments/images/{saved_name}").status_code == 401
    img_ok = client.get(
        f"/api/v1/comments/images/{saved_name}", headers=super_admin_headers
    )
    assert img_ok.status_code == 200
    assert img_ok.content == binary_png

    # Audit log must never contain any unredacted secret
    logs = db_session.scalars(select(AuditLog).order_by(AuditLog.id.desc())).all()
    cred_log = next(
        (lg for lg in logs if lg.path == "/api/v1/system/credentials"), None
    )
    assert cred_log is not None
    serialized = json.dumps(cred_log.request_summary, ensure_ascii=False)
    for secret_val in secrets_sent:
        assert secret_val not in serialized, (
            f"Unredacted secret leaked into audit_logs.request_summary: {secret_val} in {serialized}"
        )

    mp_log = next((lg for lg in logs if lg.path == "/api/v1/comments/items"), None)
    assert mp_log is not None
    assert mp_log.request_summary.get("multipart") is True
    assert mp_log.status_code == 201


def test_jwt_tampering_expiration_and_mid_session_revocation(
    client: TestClient,
    super_admin_token: str,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    """Reject tampered/expired/alg-none JWTs and enforce mid-session role downgrade & deactivation."""
    parts = super_admin_token.split(".")
    tampered_sig = f"{parts[0]}.{parts[1]}.invalid_signature"
    alg_none = jwt.encode(
        {"sub": "1", "username": "admin", "roles": ["super_admin"]},
        "",
        algorithm=None,
    )
    wrong_secret = jwt.encode(
        {"sub": "1", "username": "admin", "roles": ["super_admin"]},
        "wrong-jwt-secret-key-0000000000000000",
        algorithm="HS256",
    )
    expired_tok, _ = create_access_token(
        1, "admin", ["super_admin"], expires_delta=timedelta(seconds=-5)
    )

    for bad_tok in (tampered_sig, alg_none, wrong_secret, expired_tok, "malformed", ""):
        resp = client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {bad_tok}"}
        )
        assert resp.status_code == 401

    # Create operator user, log in, then downgrade to viewer mid-session
    create_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "mid_session_op",
            "display_name": "MidSessionOp",
            "password": "Password@123",
            "role_codes": ["operation_specialist"],
        },
    )
    assert create_resp.status_code == 201
    uid = create_resp.json()["id"]

    tok = client.post(
        "/api/v1/auth/login",
        json={"username": "mid_session_op", "password": "Password@123"},
    ).json()["access_token"]
    u_headers = {"Authorization": f"Bearer {tok}"}

    # Downgrade to viewer -> existing JWT must immediately lose live:write
    assert (
        client.patch(
            f"/api/v1/rbac/users/{uid}",
            headers=super_admin_headers,
            json={"role_codes": ["viewer"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/live/rooms",
            headers=u_headers,
            json={"input_raw": "123456"},
        ).status_code
        == 403
    )

    # Deactivate user -> existing JWT immediately returns 401
    assert (
        client.patch(
            f"/api/v1/rbac/users/{uid}",
            headers=super_admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )
    assert client.get("/api/v1/auth/me", headers=u_headers).status_code == 401


def test_rbac_matrix_viewer_operator_and_custom_role_boundaries(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
    db_session: Session,
) -> None:
    """Verify viewer cannot hit any mutating endpoint and operator cannot hit admin/system/audit."""
    viewer_mutating: list[tuple[str, str, dict[str, Any] | None]] = [
        ("POST", "/api/v1/rbac/users", {"username": "x", "display_name": "x", "password": "Password@1"}),
        ("PATCH", "/api/v1/rbac/users/1", {"role_codes": ["super_admin"]}),
        ("POST", "/api/v1/rbac/roles", {"code": "esc", "name": "esc", "permission_codes": ["rbac:read"]}),
        ("PATCH", "/api/v1/rbac/roles/1", {"permission_codes": ["rbac:read"]}),
        ("PUT", "/api/v1/system/credentials", {"provider": "sandbase", "payload": {"api_key": "x"}}),
        ("PUT", "/api/v1/system/credentials/sandbase", {"payload": {"api_key": "x"}}),
        ("POST", "/api/v1/system/kuaishou-oauth/exchange", {"auth_code": "x"}),
        ("POST", "/api/v1/system/kuaishou-oauth/refresh", {}),
        ("PUT", "/api/v1/system/configs", {"configs": {"a": 1}}),
        ("POST", "/api/v1/live/rooms", {"input_raw": "12345"}),
        ("PATCH", "/api/v1/live/rooms/1", {"anchor_name": "hack"}),
        ("DELETE", "/api/v1/live/rooms/1", None),
        ("POST", "/api/v1/live/rooms/1/check-now", None),
        ("POST", "/api/v1/feishu/groups", {"name": "g1", "webhooks": []}),
        ("PATCH", "/api/v1/feishu/groups/1", {"name": "g2"}),
        ("DELETE", "/api/v1/feishu/groups/1", None),
        ("POST", "/api/v1/feishu/webhooks/1/test", None),
        ("POST", "/api/v1/materials/batch-lookup", {"photo_ids": ["p1"]}),
        ("POST", "/api/v1/materials/p1/refresh-short-url", None),
        ("POST", "/api/v1/materials/p1/rename", None),
        ("POST", "/api/v1/comments/groups", {"name": "cg", "package_type": "crude"}),
        ("DELETE", "/api/v1/comments/groups/1", None),
        ("POST", "/api/v1/comments/items", {"group_id": 1, "package_type": "crude", "content": "hi"}),
        ("DELETE", "/api/v1/comments/items/1", None),
        ("POST", "/api/v1/comments/pick-preview", {"group_id": 1}),
        ("PUT", "/api/v1/packaging/yunyeka/mappings", {"goods_id": 77}),
        ("POST", "/api/v1/packaging/orders", {"photo_id": "p1", "package_type": "crude", "group_id": 1}),
        ("POST", "/api/v1/packaging/orders/1/confirm-refined", None),
        ("POST", "/api/v1/packaging/orders/sync", None),
        ("POST", "/api/v1/visibility/accounts", {"label": "a", "cookies": "a=b"}),
        ("DELETE", "/api/v1/visibility/accounts/1", None),
        ("POST", "/api/v1/visibility/accounts/1/check", None),
        ("POST", "/api/v1/visibility/accounts/qr-session", {"label": "a"}),
        ("GET", "/api/v1/visibility/accounts/qr-session/abc", None),
        ("POST", "/api/v1/visibility/preview", {"creator_account_id": 1, "photo_ids": ["3xp1"]}),
        ("POST", "/api/v1/visibility/batch-delete", {"creator_account_id": 1, "photo_ids": ["3xp1"], "confirm_count": 1}),
    ]
    for method, path, body in viewer_mutating:
        resp = client.request(method, path, json=body, headers=viewer_headers)
        assert resp.status_code == 403, f"Viewer got {resp.status_code} on {method} {path}"

    operator_blocked: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", "/api/v1/rbac/users", None),
        ("POST", "/api/v1/rbac/users", {"username": "x2", "display_name": "x2", "password": "Password@1"}),
        ("PATCH", "/api/v1/rbac/users/2", {"role_codes": ["super_admin"]}),
        ("GET", "/api/v1/rbac/roles", None),
        ("POST", "/api/v1/rbac/roles", {"code": "esc2", "name": "esc2", "permission_codes": ["rbac:read"]}),
        ("PATCH", "/api/v1/rbac/roles/2", {"permission_codes": ["rbac:read"]}),
        ("GET", "/api/v1/rbac/permissions", None),
        ("GET", "/api/v1/audit/logs", None),
        ("GET", "/api/v1/system/credentials", None),
        ("PUT", "/api/v1/system/credentials", {"provider": "sandbase", "payload": {"api_key": "x"}}),
        ("PUT", "/api/v1/system/credentials/sandbase", {"payload": {"api_key": "x"}}),
        ("POST", "/api/v1/system/kuaishou-oauth/exchange", {"auth_code": "x"}),
        ("POST", "/api/v1/system/kuaishou-oauth/refresh", {}),
        ("GET", "/api/v1/system/configs", None),
        ("PUT", "/api/v1/system/configs", {"configs": {"a": 1}}),
        ("PUT", "/api/v1/packaging/yunyeka/mappings", {"goods_id": 77}),
    ]
    for method, path, body in operator_blocked:
        resp = client.request(method, path, json=body, headers=operator_headers)
        assert resp.status_code == 403, f"Operator got {resp.status_code} on {method} {path}"

    # Custom role with only live:read cannot read refined comment images (requires material:read)
    live_only_role = Role(code="live_only", name="LiveOnly", is_system=False)
    live_perm = db_session.scalar(select(Permission).where(Permission.code == "live:read"))
    assert live_perm is not None
    live_only_role.permissions = [live_perm]
    live_user = User(
        username="live_only_user",
        display_name="LiveOnly",
        password_hash=hash_password("Pass@1234"),
        is_active=True,
    )
    live_user.roles = [live_only_role]
    db_session.add_all([live_only_role, live_user])
    db_session.commit()

    lo_tok = client.post(
        "/api/v1/auth/login",
        json={"username": "live_only_user", "password": "Pass@1234"},
    ).json()["access_token"]
    assert (
        client.get(
            "/api/v1/comments/images/nonexistent.png",
            headers={"Authorization": f"Bearer {lo_tok}"},
        ).status_code
        == 403
    )


def test_config_dev_persistence_and_prod_env_file_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dev persists generated FERNET_KEY/JWT_SECRET_KEY to .env; production in .env must fail if missing or placeholder."""
    dev_repo = tmp_path / "dev_repo"
    dev_backend = dev_repo / "backend"
    dev_backend.mkdir(parents=True)
    (dev_repo / ".env").write_text(
        "APP_ENV=development\nFERNET_KEY=REPLACE_WITH_FERNET_KEY\nJWT_SECRET_KEY=REPLACE_WITH_RANDOM_JWT_SECRET_KEY\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(config_module, "REPO_ROOT", dev_repo)
    monkeypatch.setattr(config_module, "BACKEND_DIR", dev_backend)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    s1 = config_module.Settings(_env_file=str(dev_repo / ".env"))
    assert (dev_repo / ".env").exists()
    assert not s1.FERNET_KEY.startswith("REPLACE_WITH_")
    assert not s1.JWT_SECRET_KEY.startswith("REPLACE_WITH_")
    Fernet(s1.FERNET_KEY.encode("ascii"))

    # Reloading from persisted .env with cleared env vars yields identical secrets
    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    s2 = config_module.Settings(_env_file=str(dev_repo / ".env"))
    assert s2.FERNET_KEY == s1.FERNET_KEY
    assert s2.JWT_SECRET_KEY == s1.JWT_SECRET_KEY

    # Production mode specified in .env without FERNET_KEY must raise RuntimeError
    prod_repo = tmp_path / "prod_repo"
    prod_backend = prod_repo / "backend"
    prod_backend.mkdir(parents=True)
    (prod_repo / ".env").write_text("APP_ENV=production\n", encoding="utf-8")

    monkeypatch.setattr(config_module, "REPO_ROOT", prod_repo)
    monkeypatch.setattr(config_module, "BACKEND_DIR", prod_backend)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    with pytest.raises(RuntimeError):
        config_module.Settings(_env_file=str(prod_repo / ".env"))

    # Production mode with REPLACE_WITH_* placeholders must also raise RuntimeError
    (prod_repo / ".env").write_text(
        "APP_ENV=production\nFERNET_KEY=REPLACE_WITH_FERNET_KEY\nJWT_SECRET_KEY=REPLACE_WITH_RANDOM_JWT_SECRET_KEY\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError):
        config_module.Settings(_env_file=str(prod_repo / ".env"))


def test_concurrent_sqlite_wal_mutations_and_audit_logging(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    """Concurrent authenticated POSTs through AuditMiddleware on SQLite WAL must not fail/lock."""

    def _create_group(idx: int) -> int:
        resp = client.post(
            "/api/v1/comments/groups",
            headers=super_admin_headers,
            json={"name": f"concurrent_grp_{idx}", "package_type": "crude"},
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(_create_group, range(12)))

    assert all(code == 201 for code in statuses), f"Concurrent statuses: {statuses}"
    logs = db_session.scalars(
        select(AuditLog).where(AuditLog.path == "/api/v1/comments/groups")
    ).all()
    assert len(logs) == 12
