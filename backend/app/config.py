from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve backend root and repository root cleanly regardless of cwd
BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent


def _resolve_env_file() -> Path:
    """Prefer repo root .env if present, else backend/.env, else create repo root .env in dev."""
    root_env = REPO_ROOT / ".env"
    backend_env = BACKEND_DIR / ".env"
    if root_env.exists():
        return root_env
    if backend_env.exists():
        return backend_env
    return root_env


def _read_env_kv(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        values[k] = v
    return values


def _persist_env_var(env_path: Path, key: str, value: str) -> None:
    """Append or replace a key=value entry in .env without clobbering other entries."""
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    updated = False
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k, _ = stripped.split("=", 1)
            if k.strip() == key:
                new_lines.append(f"{key}={value}")
                updated = True
                continue
        new_lines.append(line)
    if not updated:
        if new_lines and new_lines[-1] != "":
            new_lines.append("")
        new_lines.append(f"{key}={value}")
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _is_missing_or_placeholder(value: str | None) -> bool:
    if not value:
        return True
    stripped = value.strip()
    return not stripped or stripped.startswith("REPLACE_WITH_")


def _ensure_persistent_secrets(
    *,
    app_env: str,
    current_fernet: str,
    current_jwt: str,
) -> tuple[str, str]:
    """Ensure FERNET_KEY and JWT_SECRET_KEY exist persistently and are not placeholders."""
    env_mode = app_env.strip().lower()
    is_prod = env_mode in ("production", "prod")
    env_path = _resolve_env_file()

    fernet_key = current_fernet.strip()
    if _is_missing_or_placeholder(fernet_key):
        if is_prod:
            raise RuntimeError(
                "FERNET_KEY must be configured (and not a REPLACE_WITH_* placeholder) in production environment."
            )
        fernet_key = Fernet.generate_key().decode("ascii")
        _persist_env_var(env_path, "FERNET_KEY", fernet_key)
        os.environ["FERNET_KEY"] = fernet_key

    jwt_secret = current_jwt.strip()
    if _is_missing_or_placeholder(jwt_secret):
        if is_prod:
            raise RuntimeError(
                "JWT_SECRET_KEY must be configured (and not a REPLACE_WITH_* placeholder) in production environment."
            )
        jwt_secret = secrets.token_urlsafe(48)
        _persist_env_var(env_path, "JWT_SECRET_KEY", jwt_secret)
        os.environ["JWT_SECRET_KEY"] = jwt_secret

    return fernet_key, jwt_secret


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "红脉工坊"
    APP_ENV: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = False

    DATABASE_URL: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'app.db').as_posix()}"
    UPLOAD_DIR: str = str(BACKEND_DIR / "uploads")
    CLIP_MEDIA_ROOT: str = str(BACKEND_DIR / "data" / "clip-media")
    CLIP_LAB_DEV: bool = False
    CLIP_RECOMMENDATIONS: bool = False
    CLIP_SCRIPTS: bool = False
    CLIP_CLEAN: bool = False

    FERNET_KEY: str = ""
    JWT_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 720

    INITIAL_ADMIN_USERNAME: str = "admin"
    INITIAL_ADMIN_PASSWORD: str = "Admin@123456"

    CORS_ORIGINS: str = "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:3000,http://localhost:3000"

    SCHEDULER_ENABLED: bool = True
    SCHEDULER_DISABLED_JOBS: str = ""
    FEISHU_PUSH_ENABLED: bool = True

    SANDBASE_BASE_URL: str = "https://api.sandbase.ai"
    SANDBASE_PROXY_URL: str = ""

    def model_post_init(self, __context: object) -> None:
        if self.APP_ENV != "development":
            self.CLIP_LAB_DEV = False
            # External subtitle trials are confined to the developer lab.
            self.CLIP_CLEAN = False
        fernet_key, jwt_secret = _ensure_persistent_secrets(
            app_env=self.APP_ENV,
            current_fernet=self.FERNET_KEY,
            current_jwt=self.JWT_SECRET_KEY,
        )
        self.FERNET_KEY = fernet_key
        self.JWT_SECRET_KEY = jwt_secret

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.CORS_ORIGINS.split(",") if item.strip()]

    @property
    def scheduler_disabled_job_set(self) -> set[str]:
        return {
            item.strip()
            for item in self.SCHEDULER_DISABLED_JOBS.split(",")
            if item.strip()
        }

    @property
    def upload_path(self) -> Path:
        p = Path(self.UPLOAD_DIR)
        p.mkdir(parents=True, exist_ok=True)
        return p


settings = Settings()
