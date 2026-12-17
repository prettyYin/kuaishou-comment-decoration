from __future__ import annotations

import os
from collections.abc import Callable, Generator
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

# Ensure deterministic test secrets exist in-memory before importing app.config
os.environ.setdefault("APP_ENV", "development")
os.environ.setdefault("FERNET_KEY", Fernet.generate_key().decode("ascii"))
os.environ.setdefault("JWT_SECRET_KEY", "test-jwt-secret-key-for-automated-tests-only-32bytes")
os.environ.setdefault("INITIAL_ADMIN_USERNAME", "admin")
os.environ.setdefault("INITIAL_ADMIN_PASSWORD", "Admin@123456")

import app.core.audit as audit_module
import app.database as database_module
import app.main as main_module
import app.seed as seed_module
from app.api.deps import get_db
from app.config import settings
from app.core.security import hash_password
from app.database import create_db_engine
from app.main import app
from app.models import Base
from app.models.auth import Brand, Role, User
from app.seed import seed_database

OPERATOR_USERNAME = "operator_test"
OPERATOR_PASSWORD = "Operator@123456"
VIEWER_USERNAME = "viewer_test"
VIEWER_PASSWORD = "Viewer@123456"


@pytest.fixture(autouse=True)
def block_real_external_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guarantee ZERO live outbound HTTP calls to paid/mutating external APIs during tests."""
    monkeypatch.setattr(settings, "FEISHU_PUSH_ENABLED", True)
    orig_sync_send = httpx.Client.send
    orig_async_send = httpx.AsyncClient.send

    def guarded_sync_send(
        self: httpx.Client, request: httpx.Request, *args: object, **kwargs: object
    ) -> httpx.Response:
        if isinstance(self._transport, httpx.HTTPTransport):
            raise RuntimeError(
                f"Blocked real outbound sync HTTP request in tests: {request.method} {request.url}"
            )
        return orig_sync_send(self, request, *args, **kwargs)

    async def guarded_async_send(
        self: httpx.AsyncClient, request: httpx.Request, *args: object, **kwargs: object
    ) -> httpx.Response:
        if isinstance(self._transport, httpx.AsyncHTTPTransport):
            raise RuntimeError(
                f"Blocked real outbound async HTTP request in tests: {request.method} {request.url}"
            )
        return await orig_async_send(self, request, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", guarded_sync_send)
    monkeypatch.setattr(httpx.AsyncClient, "send", guarded_async_send)


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "test.db"


@pytest.fixture()
def test_engine(
    db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Engine, None, None]:
    db_url = f"sqlite:///{db_path.as_posix()}"
    eng = create_db_engine(db_url)
    testing_session_local = sessionmaker(
        bind=eng,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )

    # Redirect all engine / SessionLocal references (including AuditMiddleware and lifespan)
    monkeypatch.setattr(settings, "DATABASE_URL", db_url)
    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(database_module, "engine", eng)
    monkeypatch.setattr(database_module, "SessionLocal", testing_session_local)
    monkeypatch.setattr(main_module, "engine", eng)
    monkeypatch.setattr(seed_module, "SessionLocal", testing_session_local)
    monkeypatch.setattr(audit_module, "SessionLocal", testing_session_local)

    Base.metadata.create_all(bind=eng)
    with testing_session_local() as db:
        seed_database(db)

        operator_role = db.scalar(select(Role).where(Role.code == "operation_specialist"))
        viewer_role = db.scalar(select(Role).where(Role.code == "viewer"))
        default_brand = db.scalar(select(Brand).order_by(Brand.sort_order.asc(), Brand.id.asc()))
        assert operator_role is not None
        assert viewer_role is not None
        assert default_brand is not None

        if db.scalar(select(User).where(User.username == OPERATOR_USERNAME)) is None:
            op_user = User(
                username=OPERATOR_USERNAME,
                display_name="测试运营专员",
                password_hash=hash_password(OPERATOR_PASSWORD),
                is_active=True,
            )
            op_user.roles = [operator_role]
            op_user.brands = [default_brand]
            db.add(op_user)

        if db.scalar(select(User).where(User.username == VIEWER_USERNAME)) is None:
            vw_user = User(
                username=VIEWER_USERNAME,
                display_name="测试只读访客",
                password_hash=hash_password(VIEWER_PASSWORD),
                is_active=True,
            )
            vw_user.roles = [viewer_role]
            vw_user.brands = [default_brand]
            db.add(vw_user)

        db.commit()

    def _override_get_db() -> Generator[Session, None, None]:
        db = testing_session_local()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield eng
    finally:
        app.dependency_overrides.clear()
        eng.dispose()


@pytest.fixture()
def db_session(test_engine: Engine) -> Generator[Session, None, None]:
    session = database_module.SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(test_engine: Engine) -> Generator[TestClient, None, None]:
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def login_user(client: TestClient) -> Callable[[str, str], str]:
    def _login(username: str, password: str) -> str:
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
        assert resp.status_code == 200, f"Login failed for {username}: {resp.text}"
        return str(resp.json()["access_token"])

    return _login


@pytest.fixture()
def super_admin_token(login_user: Callable[[str, str], str]) -> str:
    return login_user(settings.INITIAL_ADMIN_USERNAME, settings.INITIAL_ADMIN_PASSWORD)


@pytest.fixture()
def operator_token(login_user: Callable[[str, str], str]) -> str:
    return login_user(OPERATOR_USERNAME, OPERATOR_PASSWORD)


@pytest.fixture()
def viewer_token(login_user: Callable[[str, str], str]) -> str:
    return login_user(VIEWER_USERNAME, VIEWER_PASSWORD)


@pytest.fixture()
def super_admin_headers(super_admin_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {super_admin_token}"}


@pytest.fixture()
def operator_headers(operator_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {operator_token}"}


@pytest.fixture()
def viewer_headers(viewer_token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {viewer_token}"}


@pytest.fixture()
def default_brand_id(db_session: Session) -> int:
    brand = db_session.scalar(select(Brand).order_by(Brand.sort_order.asc(), Brand.id.asc()))
    assert brand is not None
    return brand.id
