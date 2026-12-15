from __future__ import annotations

import json
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


def get_fernet() -> Fernet:
    key = os.environ.get("FERNET_KEY") or settings.FERNET_KEY
    if not key:
        raise RuntimeError("FERNET_KEY is not configured.")
    return Fernet(key.encode("ascii") if isinstance(key, str) else key)


def encrypt_str(plaintext: str) -> str:
    return get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_str(token: str) -> str:
    try:
        return get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt ciphertext with current FERNET_KEY.") from exc


def encrypt_json(obj: Any) -> str:
    serialized = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return encrypt_str(serialized)


def decrypt_json(token: str) -> Any:
    raw = decrypt_str(token)
    return json.loads(raw)


def mask_secret(value: str | None, keep_prefix: int = 4, keep_suffix: int = 4) -> str:
    if not value:
        return ""
    if len(value) <= keep_prefix + keep_suffix:
        return "*" * len(value)
    return f"{value[:keep_prefix]}***{value[-keep_suffix:]}"
