from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.core.audit import REDACTED, sanitize_payload
from app.core.crypto import decrypt_json
from app.core.rbac import ALL_PERMISSION_CODES, PRESET_ROLES
from app.database import create_db_engine
from app.models.auth import AuditLog, Role
from app.models.system import ExternalCredential
from tests.conftest import (
    OPERATOR_PASSWORD,
    OPERATOR_USERNAME,
    VIEWER_PASSWORD,
    VIEWER_USERNAME,
)


def test_health_and_sqlite_wal_mode(client: TestClient, test_engine: Engine) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"]["connected"] is True

    with test_engine.connect() as conn:
        mode = conn.execute(text("PRAGMA journal_mode;")).scalar()
        fk = conn.execute(text("PRAGMA foreign_keys;")).scalar()
    assert str(mode).lower() == "wal"
    assert fk == 1


@pytest.mark.parametrize(
    ("username", "password", "expected_role", "expected_perms"),
    [
        (
            settings.INITIAL_ADMIN_USERNAME,
            settings.INITIAL_ADMIN_PASSWORD,
            "super_admin",
            set(ALL_PERMISSION_CODES),
        ),
        (
            OPERATOR_USERNAME,
            OPERATOR_PASSWORD,
            "operation_specialist",
            set(PRESET_ROLES["operation_specialist"]["permissions"]),  # type: ignore[arg-type]
        ),
        (
            VIEWER_USERNAME,
            VIEWER_PASSWORD,
            "viewer",
            set(PRESET_ROLES["viewer"]["permissions"]),  # type: ignore[arg-type]
        ),
    ],
)
def test_seeded_users_login_and_auth_me(
    client: TestClient,
    username: str,
    password: str,
    expected_role: str,
    expected_perms: set[str],
) -> None:
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert login_resp.status_code == 200
    data = login_resp.json()
    assert data["token_type"] == "bearer"
    token = data["access_token"]
    assert token

    me_resp = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_resp.status_code == 200
    profile = me_resp.json()
    assert profile["username"] == username
    assert expected_role in profile["roles"]
    assert set(profile["permissions"]) == expected_perms


def test_login_invalid_and_unauthenticated_me(client: TestClient) -> None:
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"username": settings.INITIAL_ADMIN_USERNAME, "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    unauth_me = client.get("/api/v1/auth/me")
    assert unauth_me.status_code == 401


def test_no_self_registration_endpoint(client: TestClient) -> None:
    candidate_paths = [
        "/api/v1/auth/register",
        "/api/v1/auth/signup",
        "/api/v1/register",
        "/api/v1/signup",
        "/api/v1/users/register",
    ]
    for path in candidate_paths:
        resp = client.post(
            path,
            json={
                "username": "attacker",
                "display_name": "Attacker",
                "password": "Password@123",
            },
        )
        assert resp.status_code in (404, 405), f"Unexpected status {resp.status_code} at {path}"


def test_rbac_enforcement_viewer_operator_super_admin(
    client: TestClient,
    super_admin_headers: dict[str, str],
    operator_headers: dict[str, str],
    viewer_headers: dict[str, str],
) -> None:
    # Viewer blocked on writes & admin endpoints
    viewer_blocked_calls = [
        ("GET", "/api/v1/rbac/users", None),
        (
            "POST",
            "/api/v1/rbac/users",
            {
                "username": "v_create",
                "display_name": "V",
                "password": "Password@123",
                "role_codes": ["viewer"],
            },
        ),
        ("GET", "/api/v1/system/credentials", None),
        ("PUT", "/api/v1/system/configs", {"configs": {"default_comment_pick_count": 15}}),
        ("GET", "/api/v1/audit/logs", None),
    ]
    for method, path, payload in viewer_blocked_calls:
        resp = client.request(method, path, json=payload, headers=viewer_headers)
        assert resp.status_code == 403, f"Viewer should be 403 on {method} {path}, got {resp.status_code}"

    # Operator blocked on rbac:manage, system:config, audit:read
    operator_blocked_calls = [
        ("GET", "/api/v1/rbac/users", None),
        (
            "POST",
            "/api/v1/rbac/users",
            {
                "username": "op_create",
                "display_name": "Op",
                "password": "Password@123",
                "role_codes": ["viewer"],
            },
        ),
        ("GET", "/api/v1/rbac/roles", None),
        (
            "POST",
            "/api/v1/rbac/roles",
            {"code": "custom_op", "name": "Custom", "permission_codes": ["live:read"]},
        ),
        ("GET", "/api/v1/rbac/permissions", None),
        ("GET", "/api/v1/system/credentials", None),
        (
            "PUT",
            "/api/v1/system/credentials",
            {"provider": "sandbase", "payload": {"api_key": "sk-test-123"}},
        ),
        ("GET", "/api/v1/system/configs", None),
        ("PUT", "/api/v1/system/configs", {"configs": {"default_comment_pick_count": 12}}),
        (
            "POST",
            "/api/v1/system/kuaishou-oauth/exchange",
            {"app_id": 123, "secret": "sec", "auth_code": "code"},
        ),
        ("GET", "/api/v1/audit/logs", None),
    ]
    for method, path, payload in operator_blocked_calls:
        resp = client.request(method, path, json=payload, headers=operator_headers)
        assert resp.status_code == 403, f"Operator should be 403 on {method} {path}, got {resp.status_code}"

    # Super admin allowed on rbac:manage, system:config, audit:read
    assert client.get("/api/v1/rbac/users", headers=super_admin_headers).status_code == 200
    assert client.get("/api/v1/rbac/roles", headers=super_admin_headers).status_code == 200
    assert client.get("/api/v1/rbac/permissions", headers=super_admin_headers).status_code == 200
    assert client.get("/api/v1/system/configs", headers=super_admin_headers).status_code == 200
    assert client.get("/api/v1/system/credentials", headers=super_admin_headers).status_code == 200
    assert client.get("/api/v1/audit/logs", headers=super_admin_headers).status_code == 200


def test_super_admin_user_and_role_management(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    # Create user
    create_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "new_ops",
            "display_name": "新运营",
            "password": "NewOps@123456",
            "role_codes": ["operation_specialist"],
        },
    )
    assert create_resp.status_code == 201
    new_user = create_resp.json()
    assert new_user["username"] == "new_ops"
    assert new_user["roles"] == ["operation_specialist"]

    # Duplicate username -> 409
    dup_resp = client.post(
        "/api/v1/rbac/users",
        headers=super_admin_headers,
        json={
            "username": "new_ops",
            "display_name": "重复",
            "password": "NewOps@123456",
            "role_codes": ["viewer"],
        },
    )
    assert dup_resp.status_code == 409

    # Login as new_ops works
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"username": "new_ops", "password": "NewOps@123456"},
    )
    assert login_resp.status_code == 200
    new_ops_token = login_resp.json()["access_token"]

    # Deactivate user -> existing token rejected (401) & login rejected (403)
    patch_resp = client.patch(
        f"/api/v1/rbac/users/{new_user['id']}",
        headers=super_admin_headers,
        json={"is_active": False},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_active"] is False

    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {new_ops_token}"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"username": "new_ops", "password": "NewOps@123456"},
        ).status_code
        == 403
    )

    # Cannot strip permissions from super_admin role
    super_role = db_session.scalar(select(Role).where(Role.code == "super_admin"))
    assert super_role is not None
    strip_resp = client.patch(
        f"/api/v1/rbac/roles/{super_role.id}",
        headers=super_admin_headers,
        json={"permission_codes": ["live:read"]},
    )
    assert strip_resp.status_code == 400


def test_fernet_encryption_masking_and_persistence_across_engine_reinit(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    db_path: Path,
) -> None:
    secret_token_key = "yunyeka-super-secret-key-998877"
    secret_cookie = "did=web_abc123; kuaishou.api_st=very_sensitive_cookie_val"

    put_yk = client.put(
        "/api/v1/system/credentials",
        headers=super_admin_headers,
        json={
            "provider": "yunyeka",
            "payload": {"tokenId": "28001", "tokenKey": secret_token_key},
            "meta": {"note": "test-account"},
        },
    )
    assert put_yk.status_code == 200
    yk_item = put_yk.json()
    assert yk_item["configured"] is True
    assert secret_token_key not in json.dumps(yk_item)

    put_live_cookie = client.put(
        "/api/v1/system/credentials/kuaishou_dsp_web",
        headers=super_admin_headers,
        json={"payload": {"cookie": secret_cookie}},
    )
    assert put_live_cookie.status_code == 200
    assert secret_cookie not in json.dumps(put_live_cookie.json())

    # GET /system/credentials masks all secrets
    list_resp = client.get("/api/v1/system/credentials", headers=super_admin_headers)
    assert list_resp.status_code == 200
    raw_list_text = list_resp.text
    assert secret_token_key not in raw_list_text
    assert secret_cookie not in raw_list_text

    # Verify DB stores ciphertext (not plaintext) and decrypts properly
    rec = db_session.scalar(
        select(ExternalCredential).where(ExternalCredential.provider == "yunyeka")
    )
    assert rec is not None
    assert secret_token_key not in rec.encrypted_payload
    assert "28001" not in rec.encrypted_payload

    # Re-create brand-new SQLAlchemy engine & SessionLocal against the same SQLite file
    fresh_engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    fresh_session_maker = sessionmaker(bind=fresh_engine, expire_on_commit=False)
    try:
        with fresh_session_maker() as fresh_db:
            reloaded_yk = fresh_db.scalar(
                select(ExternalCredential).where(ExternalCredential.provider == "yunyeka")
            )
            reloaded_live = fresh_db.scalar(
                select(ExternalCredential).where(
                    ExternalCredential.provider == "kuaishou_dsp_web"
                )
            )
            assert reloaded_yk is not None
            assert reloaded_live is not None

            decrypted_yk = decrypt_json(reloaded_yk.encrypted_payload)
            assert decrypted_yk == {"tokenId": "28001", "tokenKey": secret_token_key}

            decrypted_live = decrypt_json(reloaded_live.encrypted_payload)
            assert decrypted_live == {"cookie": secret_cookie}

            # Direct cryptography.fernet verification with configured FERNET_KEY
            fernet = Fernet(settings.FERNET_KEY.encode("ascii"))
            raw_json = fernet.decrypt(reloaded_yk.encrypted_payload.encode("ascii")).decode("utf-8")
            assert json.loads(raw_json)["tokenKey"] == secret_token_key
    finally:
        fresh_engine.dispose()


def test_kuaishou_oauth_exchange_and_refresh_mocked(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append((str(request.url), body))
        if request.url.path.endswith("/access_token"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "OK",
                    "data": {
                        "access_token": "ks_access_tok_secret_001",
                        "refresh_token": "ks_refresh_tok_secret_001",
                        "advertiser_id": 99887766,
                        "access_token_expires_in": 86400,
                        "refresh_token_expires_in": 2592000,
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "code": 0,
                "message": "OK",
                "data": {
                    "access_token": "ks_access_tok_refreshed_002",
                    "refresh_token": "ks_refresh_tok_refreshed_002",
                    "advertiser_id": 99887766,
                    "access_token_expires_in": 86400,
                },
            },
        )

    mock_transport = httpx.MockTransport(handler)
    orig_client_cls = httpx.Client

    def mocked_client_factory(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = mock_transport
        return orig_client_cls(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("app.services.kuaishou_oauth.httpx.Client", mocked_client_factory)

    ex_resp = client.post(
        "/api/v1/system/kuaishou-oauth/exchange",
        headers=super_admin_headers,
        json={
            "app_id": 165902935,
            "secret": "ks_app_secret_abc",
            "auth_code": "one_time_auth_code_xyz",
        },
    )
    assert ex_resp.status_code == 200
    assert ex_resp.json()["advertiser_id"] == "99887766"
    assert "ks_access_tok_secret_001" not in ex_resp.text

    ref_resp = client.post(
        "/api/v1/system/kuaishou-oauth/refresh",
        headers=super_admin_headers,
        json={},
    )
    assert ref_resp.status_code == 200
    assert len(calls) == 2

    rec = db_session.scalar(
        select(ExternalCredential).where(ExternalCredential.provider == "kuaishou_open")
    )
    assert rec is not None
    decrypted = decrypt_json(rec.encrypted_payload)
    assert decrypted["access_token"] == "ks_access_tok_refreshed_002"
    assert decrypted["refresh_token"] == "ks_refresh_tok_refreshed_002"


def test_audit_log_sanitization_and_multipart_safety(
    client: TestClient,
    super_admin_headers: dict[str, str],
    db_session: Session,
) -> None:
    # 1. Unit check on recursive sanitize_payload
    raw_nested = {
        "password": "my_pw",
        "secret": "my_sec",
        "tokenKey": "my_tk",
        "cookie": "sid=xyz",
        "auth_code": "ac_123",
        "nested": [
            {"access_token": "tok_1", "Authorization": "Bearer abc.def.ghi", "safe": "ok"}
        ],
    }
    cleaned = sanitize_payload(raw_nested)
    assert cleaned["password"] == REDACTED
    assert cleaned["secret"] == REDACTED
    assert cleaned["tokenKey"] == REDACTED
    assert cleaned["cookie"] == REDACTED
    assert cleaned["auth_code"] == REDACTED
    assert cleaned["nested"][0]["access_token"] == REDACTED
    assert cleaned["nested"][0]["Authorization"] == REDACTED
    assert cleaned["nested"][0]["safe"] == "ok"

    # 2. HTTP mutations with sensitive values in body
    login_pw = "Admin@123456"
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"username": settings.INITIAL_ADMIN_USERNAME, "password": login_pw},
        ).status_code
        == 200
    )

    sensitive_secret = "very-secret-app-secret-999"
    sensitive_auth_code = "very-secret-auth-code-888"
    sensitive_cookie = "did=12345; kuaishou.cookie=secret999"
    sensitive_token_key = "secret-tokenKey-777"

    client.put(
        "/api/v1/system/credentials",
        headers=super_admin_headers,
        json={
            "provider": "yunyeka",
            "payload": {
                "tokenId": "28111",
                "tokenKey": sensitive_token_key,
                "secret": sensitive_secret,
                "cookie": sensitive_cookie,
                "auth_code": sensitive_auth_code,
            },
        },
    )

    # 3. Multipart-safe audit logging (binary non-UTF8 bytes must not break AuditMiddleware)
    binary_png = b"\x89PNG\r\n\x1a\n\xff\xfe\xfd\x00\x01binary-image-data"
    multipart_resp = client.post(
        "/api/v1/system/configs",  # PUT is defined, POST yields 405, still passes through AuditMiddleware!
        headers=super_admin_headers,
        files={"image": ("sample.png", binary_png, "image/png")},
        data={"note": "refined_comment_upload"},
    )
    assert multipart_resp.status_code == 405

    # Inspect audit_logs in DB & via GET /api/v1/audit/logs
    logs_resp = client.get("/api/v1/audit/logs?page_size=50", headers=super_admin_headers)
    assert logs_resp.status_code == 200
    logs_payload = logs_resp.text
    for raw_secret in (
        login_pw,
        sensitive_secret,
        sensitive_auth_code,
        sensitive_cookie,
        sensitive_token_key,
    ):
        assert raw_secret not in logs_payload

    all_logs = db_session.scalars(select(AuditLog).order_by(AuditLog.id.desc())).all()
    assert len(all_logs) >= 3

    cred_log = next(
        (row for row in all_logs if row.path == "/api/v1/system/credentials"),
        None,
    )
    assert cred_log is not None
    cred_body = cred_log.request_summary["body"]["payload"]
    assert cred_body["tokenKey"] == REDACTED
    assert cred_body["secret"] == REDACTED
    assert cred_body["cookie"] == REDACTED
    assert cred_body["auth_code"] == REDACTED
    assert cred_body["tokenId"] == REDACTED

    login_log = next(
        (row for row in all_logs if row.path == "/api/v1/auth/login"),
        None,
    )
    assert login_log is not None
    assert login_log.request_summary["body"]["password"] == REDACTED

    mp_log = next(
        (row for row in all_logs if row.request_summary.get("multipart") is True),
        None,
    )
    assert mp_log is not None
    assert "multipart/form-data" in mp_log.request_summary["content_type"]

    # Filter query verification
    filtered_resp = client.get(
        "/api/v1/audit/logs?resource_type=system&status_code=200",
        headers=super_admin_headers,
    )
    assert filtered_resp.status_code == 200
    assert filtered_resp.json()["total"] >= 1
