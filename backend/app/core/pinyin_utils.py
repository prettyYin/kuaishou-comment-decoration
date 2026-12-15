from __future__ import annotations

import re
import unicodedata

from pypinyin import Style, lazy_pinyin
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.auth import Brand


def brand_name_to_upper_pinyin(name: str, max_length: int = 64) -> str:
    """Convert a brand name to an uppercase ASCII pinyin code."""
    normalized = unicodedata.normalize("NFKC", name.strip())
    parts = lazy_pinyin(
        normalized,
        style=Style.NORMAL,
        errors=lambda item: list(item),
    )
    joined = "".join(parts)
    cleaned = re.sub(r"[^A-Za-z0-9]", "", joined).upper()
    if not cleaned:
        cleaned = "BRAND"
    return cleaned[:max_length]


def generate_unique_brand_code(
    db: Session,
    name: str,
    exclude_brand_id: int | None = None,
    max_length: int = 64,
) -> str:
    """Generate a unique uppercase pinyin brand code, appending _2, _3... on collision."""
    base = brand_name_to_upper_pinyin(name, max_length=max_length)
    candidate = base
    suffix_num = 2
    while True:
        stmt = select(Brand.id).where(func.lower(Brand.code) == candidate.lower())
        if exclude_brand_id is not None:
            stmt = stmt.where(Brand.id != exclude_brand_id)
        if db.scalar(stmt) is None:
            return candidate
        suffix = f"_{suffix_num}"
        candidate = f"{base[: max_length - len(suffix)]}{suffix}"
        suffix_num += 1
