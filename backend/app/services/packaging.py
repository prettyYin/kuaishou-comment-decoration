from __future__ import annotations

import concurrent.futures
import logging
import random
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.database import get_active
from app.models.base import utcnow_naive
from app.models.packaging import (
    CommentGroup,
    CommentItem,
    CommentReplyTask,
    Material,
    PackagingOrder,
    YunyekaGoodsMapping,
)
from app.models.system import CredentialPoolItem
from app.schemas.packaging import PackagingOrderOut
from app.services import yunyeka as yunyeka_svc
from app.services.credential_pool import mark_pool_item_status
from app.services.kuaishou_rename import (
    fetch_photo_metadata,
    resolve_advertiser_id,
    tag_material_with_fallback,
)
from app.services.sandbase import (
    _get_sandbase_candidates,
    create_sandbase_http_client,
    extract_caption_from_share_text,
    fetch_short_url_with_keys,
    generate_share_short_url,
    get_sandbase_network_config,
)

logger = logging.getLogger(__name__)

_ORIGINAL_GENERATE_SHARE_SHORT_URL = generate_share_short_url
_ORIGINAL_CREATE_ORDER_WITH_FAILOVER = yunyeka_svc.create_order_with_failover

PREFIX_NUM_PATTERN = re.compile(r"^\d+[\.、\)\]]\s*")
COMMENT_PARAM_PATTERN = re.compile(r"话术|评论|textarea", re.IGNORECASE)
YEAR_MONTH_PATTERN = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
DATE_YMD_PATTERN = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def parse_year_month_utc_range(month_str: str) -> tuple[datetime, datetime]:
    """Convert YYYY-MM (Asia/Shanghai UTC+8) into naive UTC [start, end) bounds."""
    cleaned = (month_str or "").strip()
    m = YEAR_MONTH_PATTERN.fullmatch(cleaned)
    if not m:
        raise ValueError("月份格式无效，应为 YYYY-MM（例如 2026-12）")
    year = int(m.group(1))
    month = int(m.group(2))
    start_cst = datetime(year, month, 1, 0, 0, 0)
    if month == 12:
        end_cst = datetime(year + 1, 1, 1, 0, 0, 0)
    else:
        end_cst = datetime(year, month + 1, 1, 0, 0, 0)
    offset = timedelta(hours=8)
    return start_cst - offset, end_cst - offset


def parse_date_range_utc(
    start_date: str | None,
    end_date: str | None,
) -> tuple[datetime | None, datetime | None]:
    """Convert YYYY-MM-DD bounds (Asia/Shanghai UTC+8) into naive UTC [start, end) bounds."""
    s_clean = (start_date or "").strip()
    e_clean = (end_date or "").strip()
    if not s_clean and not e_clean:
        return None, None

    s_dt: datetime | None = None
    e_dt: datetime | None = None
    if s_clean:
        if not DATE_YMD_PATTERN.fullmatch(s_clean):
            raise ValueError("日期格式无效，应为 YYYY-MM-DD（例如 2026-12-14）")
        try:
            s_dt = datetime.strptime(s_clean, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("日期格式无效，应为 YYYY-MM-DD（例如 2026-12-14）") from exc
    if e_clean:
        if not DATE_YMD_PATTERN.fullmatch(e_clean):
            raise ValueError("日期格式无效，应为 YYYY-MM-DD（例如 2026-12-14）")
        try:
            e_dt = datetime.strptime(e_clean, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("日期格式无效，应为 YYYY-MM-DD（例如 2026-12-14）") from exc

    if s_dt is not None and e_dt is not None and s_dt > e_dt:
        raise ValueError("开始日期不能晚于结束日期")

    offset = timedelta(hours=8)
    start_utc = (s_dt - offset) if s_dt is not None else None
    end_utc = (e_dt + timedelta(days=1) - offset) if e_dt is not None else None
    return start_utc, end_utc

BUILTIN_PACKAGING_KINDS: dict[str, tuple[str, bool]] = {
    "text_comment": ("文评", True),
    "like": ("点赞", False),
    "favorite": ("收藏", False),
    "image_comment": ("图评", True),
    "share": ("分享", False),
    "view": ("播放量", False),
}
IMAGE_COMMENT_RESERVED_MSG = "图评下单接口预留中，当前下单渠道暂未启用"


def infer_requires_comments(
    packaging_kind: str,
    field_mapping: dict[str, Any] | None,
    raw_params: list[dict[str, Any]] | None,
) -> bool:
    kind = (packaging_kind or "text_comment").strip()
    if kind in BUILTIN_PACKAGING_KINDS:
        return BUILTIN_PACKAGING_KINDS[kind][1]
    if field_mapping:
        for rule in field_mapping.values():
            if isinstance(rule, dict) and rule.get("source") == "comments":
                return True
        return False
    if raw_params:
        for param in raw_params:
            if not isinstance(param, dict):
                continue
            combined = " ".join(
                str(param.get(k) or "") for k in ("name", "model", "placeholder")
            )
            if COMMENT_PARAM_PATTERN.search(combined):
                return True
    return False


def validate_order_quantity(mapping: YunyekaGoodsMapping, order_num: int) -> None:
    if order_num < mapping.goods_min_num or order_num > mapping.goods_max_num:
        raise ValueError(
            f"下单数量 {order_num} 不在商品允许范围 [{mapping.goods_min_num}, {mapping.goods_max_num}] 内"
        )
    beishu = max(1, int(mapping.goods_beishu or 1))
    if order_num % beishu != 0:
        raise ValueError(f"下单数量 {order_num} 必须是商品倍数 {beishu} 的整数倍")


def preview_lookup_materials(
    db: Session,
    photo_ids: list[str],
    *,
    brand_id: int,
    oauth_account_id: int,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in photo_ids:
        pid = str(raw).strip()
        if pid and pid not in seen:
            seen.add(pid)
            clean_ids.append(pid)

    if not clean_ids:
        return {"items": [], "total": 0}

    esp_meta = fetch_photo_metadata(
        db,
        clean_ids,
        brand_id=brand_id,
        oauth_account_id=oauth_account_id,
        raise_on_auth_error=True,
        http_client=http_client,
    )
    existing_map = {
        m.photo_id: m
        for m in db.scalars(select(Material).where(Material.photo_id.in_(clean_ids))).all()
    }

    items: list[dict[str, Any]] = []
    for pid in clean_ids:
        meta = esp_meta.get(pid)
        mat = existing_map.get(pid)
        tags = (
            meta.get("photo_tag")
            if meta and meta.get("photo_tag") is not None
            else (mat.photo_tag if mat else None)
        ) or []
        is_packaged = bool(
            (mat and mat.is_packaged)
            or any(str(t).strip() == "已包装" for t in tags if t is not None)
        )
        items.append(
            {
                "photo_id": pid,
                "found_in_esp": meta is not None,
                "photo_name": (meta.get("photo_name") if meta else None)
                or (mat.photo_name if mat else None),
                "photo_tag": list(tags),
                "duration": meta.get("duration") if meta else None,
                "cover_url": (meta.get("cover_url") if meta else None)
                or (mat.cover_url if mat else None),
                "video_url": (meta.get("video_url") if meta else None)
                or (mat.video_url if mat else None),
                "create_time": meta.get("create_time") if meta else None,
                "is_packaged": is_packaged,
                "already_in_ledger": mat is not None,
                "has_short_url": bool(mat and mat.short_url),
                "advertiser_id": (meta.get("advertiser_id") if meta else None)
                or (mat.advertiser_id if mat else None),
                "oauth_account_id": oauth_account_id,
            }
        )

    return {"items": items, "total": len(items)}


def batch_lookup_materials(
    db: Session,
    photo_ids: list[str],
    *,
    advertiser_id: str | None = None,
    force_refresh: bool = False,
    brand_id: int | None = None,
    spu_id: int | None = None,
    oauth_account_id: int | None = None,
    created_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in photo_ids:
        pid = str(raw).strip()
        if pid and pid not in seen:
            seen.add(pid)
            clean_ids.append(pid)

    if not clean_ids:
        return {
            "items": [],
            "total": 0,
            "cached_count": 0,
            "fetched_count": 0,
            "errors": {},
        }

    adv = advertiser_id.strip() if advertiser_id and advertiser_id.strip() else None
    dsp_meta = fetch_photo_metadata(
        db,
        clean_ids,
        brand_id=brand_id,
        oauth_account_id=oauth_account_id,
        advertiser_id=adv,
        http_client=http_client,
    )
    default_adv = adv or resolve_advertiser_id(db, None)

    existing_map = {
        m.photo_id: m
        for m in db.scalars(
            select(Material)
            .execution_options(include_deleted=True)
            .where(Material.photo_id.in_(clean_ids))
        ).all()
    }

    items: list[Material] = []
    cached_count = 0
    fetched_count = 0
    errors: dict[str, str] = {}

    need_fetch_mats: list[Material] = []
    for pid in clean_ids:
        mat = existing_map.get(pid)
        meta = dsp_meta.get(pid) or {}
        was_deleted = False
        if mat is None:
            mat = Material(
                photo_id=pid,
                advertiser_id=meta.get("advertiser_id") or default_adv,
                photo_name=meta.get("photo_name"),
                photo_tag=meta.get("photo_tag"),
                cover_url=meta.get("cover_url"),
                video_url=meta.get("video_url"),
                brand_id=brand_id,
                spu_id=spu_id,
                oauth_account_id=oauth_account_id,
                created_by=created_by,
            )
            db.add(mat)
            db.flush()
            existing_map[pid] = mat
        else:
            was_deleted = mat.deleted_at is not None
            if was_deleted:
                mat.deleted_at = None
                mat.deleted_by = None
                mat.created_by = created_by
                mat.is_packaged = False
                mat.package_count = 0
                mat.rename_status = "none"
                mat.rename_tier_used = None
                mat.rename_error = None
                mat.renamed_at = None
                mat.visibility_status = "unknown"
                mat.visibility_updated_at = None
                mat.brand_id = brand_id
                mat.spu_id = spu_id
                mat.oauth_account_id = oauth_account_id
            if meta.get("advertiser_id") or (adv and not mat.advertiser_id):
                mat.advertiser_id = meta.get("advertiser_id") or adv
            if meta.get("photo_name"):
                mat.photo_name = str(meta["photo_name"])[:255]
            if meta.get("photo_tag") is not None:
                mat.photo_tag = meta["photo_tag"]
            if meta.get("cover_url"):
                mat.cover_url = meta["cover_url"]
            if meta.get("video_url"):
                mat.video_url = meta["video_url"]
            if mat.brand_id is None and brand_id is not None:
                mat.brand_id = brand_id
            if spu_id is not None and (brand_id is None or mat.brand_id == brand_id):
                mat.spu_id = spu_id
            if oauth_account_id is not None and (brand_id is None or mat.brand_id == brand_id):
                mat.oauth_account_id = oauth_account_id
            if created_by is not None:
                mat.updated_by = created_by

        if not was_deleted and mat.short_url and not force_refresh:
            cached_count += 1
        else:
            need_fetch_mats.append(mat)
        items.append(mat)

    if need_fetch_mats:
        use_parallel = (
            len(need_fetch_mats) > 1
            and http_client is None
            and generate_share_short_url is _ORIGINAL_GENERATE_SHARE_SHORT_URL
        )
        candidates = _get_sandbase_candidates(db) if use_parallel else []
        sandbase_keys = [k for _, k in candidates]
        key_to_item = {k: item for item, k in candidates if item is not None}
        if use_parallel and sandbase_keys:
            now_fetched = utcnow_naive()
            sb_net = get_sandbase_network_config(db)
            sb_base_url = sb_net["base_url"]
            sb_proxy_url = sb_net["proxy_url"] or None
            failed_keys: dict[str, tuple[str, str]] = {}
            succeeded_keys: set[str] = set()
            state_lock = threading.Lock()
            with create_sandbase_http_client(sb_proxy_url, timeout=20.0) as shared_client:
                with concurrent.futures.ThreadPoolExecutor(
                    max_workers=min(2, len(need_fetch_mats))
                ) as pool:
                    fut_map = {
                        pool.submit(
                            fetch_short_url_with_keys,
                            m.photo_id,
                            sandbase_keys,
                            base_url=sb_base_url,
                            proxy_url=sb_proxy_url,
                            http_client=shared_client,
                            failed_keys=failed_keys,
                            succeeded_keys=succeeded_keys,
                            state_lock=state_lock,
                        ): m
                        for m in need_fetch_mats
                    }
                    for fut, m in fut_map.items():
                        try:
                            short_url, share_text = fut.result()
                            m.short_url = short_url
                            m.share_text = share_text
                            m.short_url_fetched_at = now_fetched
                            if m.visibility_status == "hidden":
                                m.visibility_status = "public"
                                m.visibility_updated_at = now_fetched
                            if not m.photo_name and share_text:
                                m.photo_name = extract_caption_from_share_text(share_text)
                            fetched_count += 1
                        except Exception as exc:
                            errors[m.photo_id] = str(exc)
            for k, (st_val, err_msg) in failed_keys.items():
                pool_item = key_to_item.get(k)
                if pool_item is not None:
                    mark_pool_item_status(db, pool_item, status=st_val, error=err_msg)
            for k in succeeded_keys:
                if k in failed_keys:
                    continue
                pool_item = key_to_item.get(k)
                if pool_item is not None and pool_item.status != "active":
                    mark_pool_item_status(db, pool_item, status="active", error=None)
        else:
            for m in need_fetch_mats:
                try:
                    short_url, share_text = generate_share_short_url(
                        db, m.photo_id, http_client=http_client
                    )
                    m.short_url = short_url
                    m.share_text = share_text
                    now_seq = utcnow_naive()
                    m.short_url_fetched_at = now_seq
                    if m.visibility_status == "hidden":
                        m.visibility_status = "public"
                        m.visibility_updated_at = now_seq
                    if not m.photo_name and share_text:
                        m.photo_name = extract_caption_from_share_text(share_text)
                    fetched_count += 1
                except Exception as exc:
                    errors[m.photo_id] = str(exc)

    db.commit()
    for m in items:
        db.refresh(m)

    return {
        "items": items,
        "total": len(items),
        "cached_count": cached_count,
        "fetched_count": fetched_count,
        "errors": errors,
    }


def refresh_material_short_url(
    db: Session,
    photo_id: str,
    *,
    brand_id: int | None = None,
    created_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> Material:
    pid = photo_id.strip()
    mat = db.scalar(
        select(Material)
        .execution_options(include_deleted=True)
        .where(Material.photo_id == pid)
    )
    if mat is None:
        mat = Material(
            photo_id=pid,
            advertiser_id=resolve_advertiser_id(db, None),
            brand_id=brand_id,
            created_by=created_by,
        )
        db.add(mat)
        db.flush()
    else:
        if mat.deleted_at is not None:
            mat.deleted_at = None
            mat.deleted_by = None
            mat.created_by = created_by
            mat.brand_id = brand_id
        elif mat.brand_id is None and brand_id is not None:
            mat.brand_id = brand_id
        if created_by is not None:
            mat.updated_by = created_by

    short_url, share_text = generate_share_short_url(db, pid, http_client=http_client)
    now_refreshed = utcnow_naive()
    mat.short_url = short_url
    mat.share_text = share_text
    mat.short_url_fetched_at = now_refreshed
    if mat.visibility_status == "hidden":
        mat.visibility_status = "public"
        mat.visibility_updated_at = now_refreshed
    if not mat.photo_name and share_text:
        mat.photo_name = extract_caption_from_share_text(share_text)
    db.commit()
    db.refresh(mat)
    return mat


def batch_refresh_material_short_urls(
    db: Session,
    materials: list[Material],
    *,
    updated_by: int | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    refreshed: list[Material] = []
    errors: dict[str, str] = {}
    for mat in materials:
        try:
            short_url, share_text = generate_share_short_url(
                db, mat.photo_id, http_client=http_client
            )
            mat.short_url = short_url
            mat.share_text = share_text
            mat.short_url_fetched_at = utcnow_naive()
            if not mat.photo_name and share_text:
                mat.photo_name = extract_caption_from_share_text(share_text)
            if updated_by is not None:
                mat.updated_by = updated_by
            refreshed.append(mat)
        except Exception as exc:
            errors[mat.photo_id] = str(exc)

    db.commit()
    for m in refreshed:
        db.refresh(m)
    return {
        "items": refreshed,
        "refreshed_count": len(refreshed),
        "errors": errors,
    }


def _pick_from_pool(
    sub_pool: list[CommentItem],
    target_n: int,
    used_ids: set[int],
    exclude_set: set[int],
) -> tuple[list[CommentItem], list[CommentItem], bool]:
    if not sub_pool or target_n <= 0:
        return [], [], target_n > 0

    n = min(target_n, len(sub_pool))
    fresh = [c for c in sub_pool if c.id not in used_ids and c.id not in exclude_set]
    used_not_excluded = [c for c in sub_pool if c.id in used_ids and c.id not in exclude_set]
    fresh_excluded = [c for c in sub_pool if c.id not in used_ids and c.id in exclude_set]
    used_excluded = [c for c in sub_pool if c.id in used_ids and c.id in exclude_set]

    picked_fresh: list[CommentItem] = []
    picked_reused: list[CommentItem] = []

    take_fresh = min(n, len(fresh))
    if take_fresh > 0:
        picked_fresh.extend(random.sample(fresh, take_fresh))

    rem = n - len(picked_fresh)
    if rem > 0 and used_not_excluded:
        take_used = min(rem, len(used_not_excluded))
        picked_reused.extend(random.sample(used_not_excluded, take_used))
        rem -= take_used

    if rem > 0 and fresh_excluded:
        take_fe = min(rem, len(fresh_excluded))
        picked_fresh.extend(random.sample(fresh_excluded, take_fe))
        rem -= take_fe

    if rem > 0 and used_excluded:
        take_ue = min(rem, len(used_excluded))
        picked_reused.extend(random.sample(used_excluded, take_ue))

    exhausted = len(picked_reused) > 0 or len(fresh) < n
    return picked_fresh, picked_reused, exhausted


def _resolve_material_id(
    db: Session,
    material_id: int | None,
    photo_id: str | None,
) -> int | None:
    if material_id is not None:
        return material_id
    if photo_id:
        mat = db.scalar(select(Material).where(Material.photo_id == photo_id.strip()))
        if mat is not None:
            return mat.id
    return None


def _load_used_comment_ids(db: Session, resolved_material_id: int | None) -> set[int]:
    used_ids: set[int] = set()
    if resolved_material_id is None:
        return used_ids
    prior_orders = db.scalars(
        select(PackagingOrder).where(
            PackagingOrder.material_id == resolved_material_id,
            PackagingOrder.status.notin_(("failed", "refunded")),
        )
    ).all()
    for ord_row in prior_orders:
        for cid in ord_row.selected_comment_ids or []:
            try:
                used_ids.add(int(cid))
            except Exception:
                pass
    return used_ids


def select_comments(
    db: Session,
    *,
    group_id: int,
    material_id: int | None = None,
    photo_id: str | None = None,
    count: int = 10,
    exclude_ids: list[int] | None = None,
) -> dict[str, Any]:
    resolved_material_id = _resolve_material_id(db, material_id, photo_id)

    pool = list(
        db.scalars(
            select(CommentItem)
            .options(selectinload(CommentItem.group))
            .where(CommentItem.group_id == group_id, CommentItem.is_active.is_(True))
            .order_by(CommentItem.id.asc())
        ).all()
    )
    if not pool:
        return {
            "material_id": resolved_material_id,
            "items": [],
            "fresh_count": 0,
            "reused_count": 0,
            "exhausted_fresh": True,
        }

    used_ids = _load_used_comment_ids(db, resolved_material_id)
    exclude_set = {int(x) for x in (exclude_ids or [])}
    target_n = min(max(1, int(count)), len(pool))
    picked_fresh, picked_reused, exhausted = _pick_from_pool(
        pool, target_n, used_ids, exclude_set
    )
    combined = picked_fresh + picked_reused
    return {
        "material_id": resolved_material_id,
        "items": combined,
        "fresh_count": len(picked_fresh),
        "reused_count": len(picked_reused),
        "exhausted_fresh": exhausted,
    }


def select_comments_multi(
    db: Session,
    *,
    allocations: list[tuple[CommentGroup, int]],
    material_id: int | None = None,
    photo_id: str | None = None,
    exclude_ids: list[int] | None = None,
) -> dict[str, Any]:
    resolved_material_id = _resolve_material_id(db, material_id, photo_id)
    used_ids = _load_used_comment_ids(db, resolved_material_id)
    exclude_set = {int(x) for x in (exclude_ids or [])}
    already_picked_ids: set[int] = set()

    all_items: list[CommentItem] = []
    total_fresh = 0
    total_reused = 0
    any_exhausted = False
    group_shortages: list[dict[str, Any]] = []

    for group, req_count in allocations:
        req = max(0, int(req_count))
        pool = list(
            db.scalars(
                select(CommentItem)
                .options(selectinload(CommentItem.group))
                .where(CommentItem.group_id == group.id, CommentItem.is_active.is_(True))
                .order_by(CommentItem.id.asc())
            ).all()
        )
        available = len(pool)
        target_n = min(req, available)
        picked: list[CommentItem] = []
        if target_n > 0:
            picked_fresh, picked_reused, exhausted = _pick_from_pool(
                pool, target_n, used_ids, exclude_set | already_picked_ids
            )
            picked = picked_fresh + picked_reused
            already_picked_ids.update(c.id for c in picked)
            all_items.extend(picked)
            total_fresh += len(picked_fresh)
            total_reused += len(picked_reused)
            if exhausted:
                any_exhausted = True
        elif req > 0:
            any_exhausted = True

        if available < req or len(picked) < req:
            group_shortages.append(
                {
                    "group_id": group.id,
                    "group_name": group.name,
                    "requested": req,
                    "available": available,
                    "picked": len(picked),
                }
            )

    return {
        "material_id": resolved_material_id,
        "items": all_items,
        "fresh_count": total_fresh,
        "reused_count": total_reused,
        "exhausted_fresh": any_exhausted,
        "group_shortages": group_shortages,
    }


def _serialize_order_out(order: PackagingOrder) -> PackagingOrderOut:
    out = PackagingOrderOut.model_validate(order)
    mat = order.material
    if mat is not None:
        out.photo_name = mat.photo_name
        out.brand_name = mat.brand_name
        out.oauth_account_name = mat.oauth_account_name
        out.rename_status = mat.rename_status
        out.rename_tier_used = mat.rename_tier_used
        out.rename_error = mat.rename_error
    return out


def _clean_comment_line(text: str) -> str:
    return PREFIX_NUM_PATTERN.sub("", text.strip())


def _sanitize_comment_for_separator(text: str, sep: str) -> str:
    cleaned = _clean_comment_line(text)
    if "\n" not in sep:
        cleaned = cleaned.replace(sep, " ").replace("\r", " ").replace("\n", " ")
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def build_goods_model(
    mapping: YunyekaGoodsMapping,
    short_url: str,
    comments: list[CommentItem],
) -> dict[str, Any]:
    goods_model: dict[str, Any] = {}
    rules = mapping.field_mapping or {}
    if not rules:
        # Sensible fallback based on raw_params if mapping wasn't explicitly saved
        for param in mapping.raw_params or []:
            if not isinstance(param, dict):
                continue
            model_key = str(param.get("model") or "").strip()
            name = str(param.get("name") or "")
            if not model_key:
                continue
            if "链接" in name or "url" in name.lower():
                goods_model[model_key] = short_url
            elif "话术" in name or "评论" in name or "textarea" in model_key.lower():
                sep = "#"
                goods_model[model_key] = sep.join(
                    _sanitize_comment_for_separator(c.content, sep) for c in comments
                )
        return goods_model

    for model_key, rule in rules.items():
        if not isinstance(rule, dict):
            continue
        source = rule.get("source")
        if source == "short_url":
            goods_model[model_key] = short_url
        elif source == "comments":
            sep = rule.get("separator")
            if sep is None or sep in ("", "\n"):
                sep = "#"
            sep_str = str(sep)
            goods_model[model_key] = sep_str.join(
                _sanitize_comment_for_separator(c.content, sep_str) for c in comments
            )
        elif source == "static_value":
            goods_model[model_key] = str(rule.get("value") or "")
    return goods_model


def _normalize_group_allocations(
    raw_allocations: list[dict[str, int]] | None,
) -> list[tuple[int, int]]:
    if not raw_allocations:
        return []
    merged: dict[int, int] = {}
    order: list[int] = []
    for entry in raw_allocations:
        gid = int(entry["group_id"])
        cnt = int(entry["count"])
        if gid not in merged:
            merged[gid] = 0
            order.append(gid)
        merged[gid] += cnt
    return [(gid, merged[gid]) for gid in order]


def _resolve_and_select_comments(
    db: Session,
    *,
    material: Material,
    expected_group_package_type: str,
    group_id: int | None,
    group_allocations: list[dict[str, int]] | None,
    comment_count: int | None,
    selected_comment_ids: list[int] | None,
    enforce_spu_match: bool = True,
) -> tuple[list[CommentItem], list[dict[str, Any]] | None, int | None]:
    normalized_allocs = _normalize_group_allocations(group_allocations)
    if not normalized_allocs:
        if group_id is None:
            raise ValueError("请选择评论分组")
        normalized_allocs = [(int(group_id), int(comment_count or 10))]
        has_explicit_allocs = False
    else:
        has_explicit_allocs = True

    resolved_groups: list[tuple[CommentGroup, int]] = []
    group_map: dict[int, CommentGroup] = {}
    for gid, req_cnt in normalized_allocs:
        group = db.scalar(select(CommentGroup).where(CommentGroup.id == gid))
        if group is None:
            raise LookupError("评论分组不存在")
        if group.package_type != expected_group_package_type:
            raise ValueError(
                f"所选评论分组类型为 {group.package_type}，与下单类型 {expected_group_package_type} 不一致"
            )
        if (
            material.brand_id is not None
            and group.brand_id is not None
            and material.brand_id != group.brand_id
        ):
            raise ValueError("所选评论分组所属品牌与素材所属品牌不一致")
        if enforce_spu_match and group.spu_id is not None:
            if material.spu_id is None:
                raise ValueError(
                    f"评论分组「{group.name}」已绑定指定商品，当前素材尚未绑定商品，请先在素材台账设置归属商品或改选通用分组"
                )
            if material.spu_id != group.spu_id:
                raise ValueError("所选评论分组所属商品与素材所属商品不一致")
        resolved_groups.append((group, req_cnt))
        group_map[group.id] = group

    selected_items: list[CommentItem]
    if selected_comment_ids is not None:
        if not selected_comment_ids:
            raise ValueError("所选评论条目不能为空")
        id_order = [int(cid) for cid in selected_comment_ids]
        unique_ids = set(id_order)
        if len(id_order) != len(unique_ids):
            raise ValueError("存在重复的评论 ID")
        allowed_group_ids = set(group_map.keys())
        rows = {
            item.id: item
            for item in db.scalars(
                select(CommentItem)
                .options(selectinload(CommentItem.group))
                .where(
                    CommentItem.id.in_(unique_ids),
                    CommentItem.group_id.in_(allowed_group_ids),
                    CommentItem.is_active.is_(True),
                )
            ).all()
        }
        missing_or_invalid = [cid for cid in id_order if cid not in rows]
        if missing_or_invalid:
            raise ValueError(
                f"存在无效、已停用或非当前分组的评论 ID: {missing_or_invalid}"
            )
        selected_items = [rows[cid] for cid in id_order]
    else:
        if has_explicit_allocs:
            picked = select_comments_multi(
                db,
                allocations=resolved_groups,
                material_id=material.id,
            )
            selected_items = list(picked["items"])
        else:
            pick_n = comment_count or 10
            picked = select_comments(
                db,
                group_id=resolved_groups[0][0].id,
                material_id=material.id,
                count=pick_n,
            )
            selected_items = list(picked["items"])
        if not selected_items:
            raise ValueError("所选评论分组暂无可用启用评论")

    allocations_snapshot: list[dict[str, Any]] | None = None
    if has_explicit_allocs:
        counts_by_gid: dict[int, int] = {}
        for c in selected_items:
            counts_by_gid[c.group_id] = counts_by_gid.get(c.group_id, 0) + 1
        allocations_snapshot = []
        seen_gids: set[int] = set()
        for g, _ in resolved_groups:
            if g.id in seen_gids:
                continue
            seen_gids.add(g.id)
            cnt = counts_by_gid.get(g.id, 0)
            if cnt > 0:
                allocations_snapshot.append(
                    {
                        "group_id": g.id,
                        "group_name": g.name,
                        "count": cnt,
                    }
                )
        for c in selected_items:
            if c.group_id not in seen_gids:
                seen_gids.add(c.group_id)
                allocations_snapshot.append(
                    {
                        "group_id": c.group_id,
                        "group_name": c.group_name,
                        "count": counts_by_gid.get(c.group_id, 0),
                    }
                )

    order_brand_id = material.brand_id
    if order_brand_id is None:
        order_brand_id = next(
            (g.brand_id for g, _ in resolved_groups if g.brand_id is not None),
            None,
        )

    return selected_items, allocations_snapshot, order_brand_id


def _tag_material_once_if_needed(
    db: Session,
    material: Material,
    *,
    http_client: httpx.Client | None = None,
) -> None:
    """Tag material as 已包装 at most once; skip if already tagged."""
    if material.rename_status == "success":
        return
    if any(str(t).strip() == "已包装" for t in (material.photo_tag or []) if t is not None):
        material.rename_status = "success"
        db.commit()
        return
    tag_material_with_fallback(db, material, http_client=http_client)


MOBILE_LIKE_FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
}
LIKE_POLL_CHECKPOINTS_MINUTES: tuple[int, ...] = (10, 20, 40, 60, 120, 180, 240)


def fetch_video_like_count_from_short_url(
    short_url: str | None,
    *,
    http_client: httpx.Client | None = None,
) -> int | None:
    """Fetch integer likeCount from Kuaishou mobile short-link page (no Cookie required)."""
    url = str(short_url or "").strip()
    if not url:
        return None
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=12.0)
    try:
        for attempt in range(2):
            try:
                resp = client.get(url, headers=MOBILE_LIKE_FETCH_HEADERS, follow_redirects=True)
                if resp.status_code < 400:
                    match = re.search(r'"likeCount"\s*:\s*(\d+)', resp.text)
                    if match:
                        return max(0, int(match.group(1)))
            except Exception as exc:
                logger.debug(
                    "Failed to fetch likeCount from %s (attempt %d): %s",
                    url,
                    attempt + 1,
                    exc,
                )
            if attempt == 0 and own_client:
                time.sleep(0.5)
    finally:
        if own_client:
            client.close()
    return None


def _sync_manual_order_balance_alert(
    db: Session,
    *,
    order: PackagingOrder,
    http_client: httpx.Client | None = None,
) -> None:
    """Trigger unified global Feishu balance alert on manual balance failure, or reset on success."""
    if order.auto_rule_id is not None:
        return
    try:
        from app.services.auto_packaging import (
            _fetch_yunyeka_balance,
            _get_balance_alert_sent,
            _set_balance_alert_sent,
            notify_global_yunyeka_balance_low,
        )

        if order.status == "failed":
            err_msg = str(order.error_message or "")
            is_bal, reason = yunyeka_svc._is_balance_or_auth_error(err_msg)
            if is_bal and reason == "exhausted":
                bal = _fetch_yunyeka_balance(db, http_client=http_client)
                notify_global_yunyeka_balance_low(
                    db,
                    balance=bal,
                    required_amount=order.order_price or Decimal("0"),
                    paused_count=0,
                    source="manual",
                    http_client=http_client,
                )
        elif order.status in ("processing", "completed") and _get_balance_alert_sent(db):
            _set_balance_alert_sent(db, False)
            db.commit()
    except Exception:
        logger.debug("Manual order balance alert sync skipped", exc_info=True)


def create_packaging_order(
    db: Session,
    *,
    material_id: int | None = None,
    photo_id: str | None = None,
    package_type: str | None = None,
    packaging_kind: str | None = None,
    group_id: int | None = None,
    group_allocations: list[dict[str, int]] | None = None,
    comment_count: int | None = None,
    selected_comment_ids: list[int] | None = None,
    yunyeka_goods_id: int | None = None,
    order_num: int | None = None,
    explicit_packaging_kind: bool = False,
    auto_tag: bool = True,
    auto_rule_id: int | None = None,
    auto_reply_enabled: bool = True,
    user_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> PackagingOrder:
    material: Material | None = None
    if material_id is not None:
        material = db.scalar(select(Material).where(Material.id == material_id))
    elif photo_id:
        material = db.scalar(select(Material).where(Material.photo_id == photo_id.strip()))
    if material is None:
        raise LookupError("素材记录不存在")

    if not material.short_url:
        raise ValueError("该素材尚未获取快手短链，请先查询或刷新短链")

    req_kind = packaging_kind.strip() if isinstance(packaging_kind, str) and packaging_kind.strip() else None
    if explicit_packaging_kind and req_kind == "image_comment":
        raise ValueError(IMAGE_COMMENT_RESERVED_MSG)
    if req_kind == "image_comment" and package_type != "refined":
        raise ValueError(IMAGE_COMMENT_RESERVED_MSG)

    # Legacy refined manual flow (preserved when package_type == "refined" without yunyeka_goods_id / non-refined kind)
    if package_type == "refined" and yunyeka_goods_id is None and (req_kind is None or req_kind == "image_comment"):
        selected_items, allocations_snapshot, order_brand_id = _resolve_and_select_comments(
            db,
            material=material,
            expected_group_package_type="refined",
            group_id=group_id,
            group_allocations=group_allocations,
            comment_count=comment_count,
            selected_comment_ids=selected_comment_ids,
            enforce_spu_match=(auto_rule_id is None),
        )
        snapshot = [
            {
                "id": c.id,
                "group_id": c.group_id,
                "group_name": c.group_name,
                "content": c.content,
                "reply_content": c.reply_content,
                "image_path": c.image_path,
            }
            for c in selected_items
        ]
        selected_ids = [c.id for c in selected_items]
        resolved_order_num = len(selected_items)
        customer_sn = f"pkg_{uuid.uuid4().hex[:20]}"

        order = PackagingOrder(
            material_id=material.id,
            photo_id=material.photo_id,
            short_url_snapshot=material.short_url,
            package_type="refined",
            packaging_kind="image_comment",
            goods_display_name=None,
            group_allocations=allocations_snapshot,
            comment_count=resolved_order_num,
            selected_comment_ids=selected_ids,
            comments_snapshot=snapshot,
            customer_sn=customer_sn,
            order_num=resolved_order_num,
            status="waiting_manual",
            created_by=user_id,
            brand_id=order_brand_id,
            auto_rule_id=auto_rule_id,
            auto_reply_enabled=auto_reply_enabled,
        )
        db.add(order)
        for c in selected_items:
            c.use_count += 1
        db.commit()
        db.refresh(order)
        if auto_tag:
            _tag_material_once_if_needed(db, material, http_client=http_client)
        return order

    # Yunyeka order flow (crude: text_comment / like / favorite / share / view / custom)
    mapping: YunyekaGoodsMapping | None = None
    if yunyeka_goods_id is not None:
        mapping = db.scalar(
            select(YunyekaGoodsMapping).where(
                YunyekaGoodsMapping.goods_id == yunyeka_goods_id
            )
        )
        if mapping is None:
            raise LookupError("未找到对应的嗨创商品配置")
    else:
        mapping = db.scalar(
            select(YunyekaGoodsMapping).where(
                YunyekaGoodsMapping.is_default_crude.is_(True)
            )
        )
        if mapping is None:
            mapping = db.scalar(select(YunyekaGoodsMapping).order_by(YunyekaGoodsMapping.id.asc()))

    if mapping is None:
        raise ValueError("尚未配置嗨创粗包商品与表单字段映射")

    if mapping.packaging_kind == "image_comment":
        raise ValueError(IMAGE_COMMENT_RESERVED_MSG)

    effective_kind = req_kind or mapping.packaging_kind or "text_comment"
    if effective_kind == "image_comment":
        raise ValueError(IMAGE_COMMENT_RESERVED_MSG)

    customer_sn = f"pkg_{uuid.uuid4().hex[:20]}"

    if not mapping.requires_comments:
        raw_num = order_num if order_num is not None else comment_count
        if raw_num is None or int(raw_num) < 1:
            raise ValueError("请输入有效的下单数量")
        resolved_order_num = int(raw_num)
        validate_order_quantity(mapping, resolved_order_num)

        selected_items = []
        selected_ids: list[int] = []
        snapshot: list[dict[str, Any]] = []
        allocations_snapshot = None
        resolved_comment_count = 0
        order_brand_id = material.brand_id
    else:
        selected_items, allocations_snapshot, order_brand_id = _resolve_and_select_comments(
            db,
            material=material,
            expected_group_package_type="crude",
            group_id=group_id,
            group_allocations=group_allocations,
            comment_count=comment_count,
            selected_comment_ids=selected_comment_ids,
            enforce_spu_match=(auto_rule_id is None),
        )
        snapshot = [
            {
                "id": c.id,
                "group_id": c.group_id,
                "group_name": c.group_name,
                "content": c.content,
                "reply_content": c.reply_content,
                "image_path": c.image_path,
            }
            for c in selected_items
        ]
        selected_ids = [c.id for c in selected_items]
        resolved_order_num = len(selected_items)
        resolved_comment_count = resolved_order_num
        validate_order_quantity(mapping, resolved_order_num)

    goods_model = build_goods_model(mapping, material.short_url, selected_items)
    order_price = (Decimal(mapping.goods_price) * Decimal(resolved_order_num)).quantize(
        Decimal("0.000001")
    )
    like_baseline = 0
    if effective_kind == "like":
        fetched_like = fetch_video_like_count_from_short_url(
            material.short_url, http_client=http_client
        )
        if fetched_like is not None:
            like_baseline = fetched_like

    order = PackagingOrder(
        material_id=material.id,
        photo_id=material.photo_id,
        short_url_snapshot=material.short_url,
        package_type="crude",
        packaging_kind=effective_kind,
        goods_display_name=mapping.display_name,
        group_allocations=allocations_snapshot,
        comment_count=resolved_comment_count,
        selected_comment_ids=selected_ids,
        comments_snapshot=snapshot,
        yunyeka_goods_id=mapping.goods_id,
        customer_sn=customer_sn,
        order_start_num=like_baseline,
        order_end_num=like_baseline,
        order_num=resolved_order_num,
        order_price=order_price,
        status="pending",
        created_by=user_id,
        brand_id=order_brand_id,
        auto_rule_id=auto_rule_id,
        auto_reply_enabled=auto_reply_enabled,
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    try:
        res, used_cred_id = yunyeka_svc.create_order_with_failover(
            db,
            order_num=resolved_order_num,
            goods_type=mapping.goods_type,
            goods_id=mapping.goods_id,
            goods_model=goods_model,
            customer_sn=customer_sn,
            estimated_cost=order_price,
            http_client=http_client,
        )
        order.yunyeka_order_id = res["yunyeka_order_id"]
        order.haichuang_credential_id = used_cred_id
        order.error_message = None
        is_tracked_comment = (
            (order.packaging_kind or "text_comment") == "text_comment"
            and bool(order.comments_snapshot)
        )
        is_tracked_like = (order.packaging_kind or "") == "like"
        if is_tracked_comment or is_tracked_like:
            order.status = "processing"
        else:
            order.status = "completed"
            order.completed_at = utcnow_naive()
            material.is_packaged = True
            material.package_count += 1
        for c in selected_items:
            c.use_count += 1
        db.commit()
        db.refresh(order)
        if is_tracked_comment:
            from app.services.kuaishou_comment_reply import ensure_comment_poll_task_for_order

            ensure_comment_poll_task_for_order(db, order)
        if auto_tag:
            _tag_material_once_if_needed(db, material, http_client=http_client)
        _sync_manual_order_balance_alert(db, order=order, http_client=http_client)
        return order
    except Exception as exc:
        # On failure: mark failed and DO NOT burn comment use_count
        order.status = "failed"
        order.error_message = str(exc)[:2000]
        db.commit()
        db.refresh(order)
        _sync_manual_order_balance_alert(db, order=order, http_client=http_client)
        return order


def create_packaging_orders_concurrent(
    db: Session,
    specs: list[dict[str, Any]],
    *,
    max_workers: int = 5,
    http_client: httpx.Client | None = None,
) -> list[tuple[PackagingOrder | None, str | None]]:
    """Create multiple packaging orders concurrently (HTTP-only worker pool, main-thread DB)."""
    if not specs:
        return []

    use_sequential = (
        len(specs) <= 1
        or http_client is not None
        or yunyeka_svc.create_order_with_failover is not _ORIGINAL_CREATE_ORDER_WITH_FAILOVER
    )
    if use_sequential:
        seq_results: list[tuple[PackagingOrder | None, str | None]] = []
        for spec in specs:
            try:
                ord_obj = create_packaging_order(
                    db, **spec, http_client=http_client
                )
                seq_results.append((ord_obj, None))
            except (LookupError, ValueError) as exc:
                seq_results.append((None, str(exc)))
        return seq_results

    results: list[tuple[PackagingOrder | None, str | None]] = [
        (None, "未知错误") for _ in specs
    ]
    pending_jobs: list[dict[str, Any]] = []
    new_orders: list[PackagingOrder] = []
    like_urls_seen: set[str] = set()
    like_urls: list[str] = []

    req_mat_ids = {
        int(s["material_id"]) for s in specs if s.get("material_id") is not None
    }
    req_pids = {
        str(s["photo_id"]).strip() for s in specs if s.get("photo_id")
    }
    materials_by_id: dict[int, Material] = {}
    materials_by_pid: dict[str, Material] = {}
    if req_mat_ids or req_pids:
        conds = []
        if req_mat_ids:
            conds.append(Material.id.in_(req_mat_ids))
        if req_pids:
            conds.append(Material.photo_id.in_(req_pids))
        for m in db.scalars(select(Material).where(*conds) if len(conds) == 1 else select(Material).where(conds[0] | conds[1])).all():
            materials_by_id[m.id] = m
            materials_by_pid[m.photo_id] = m

    req_goods_ids = {
        int(s["yunyeka_goods_id"]) for s in specs if s.get("yunyeka_goods_id") is not None
    }
    mappings_by_goods_id: dict[int, YunyekaGoodsMapping] = {}
    if req_goods_ids:
        for mp in db.scalars(
            select(YunyekaGoodsMapping).where(YunyekaGoodsMapping.goods_id.in_(req_goods_ids))
        ).all():
            mappings_by_goods_id[mp.goods_id] = mp
    default_crude_mapping = db.scalar(
        select(YunyekaGoodsMapping).where(YunyekaGoodsMapping.is_default_crude.is_(True))
    ) or db.scalar(select(YunyekaGoodsMapping).order_by(YunyekaGoodsMapping.id.asc()))

    for idx, spec in enumerate(specs):
        try:
            material_id = spec.get("material_id")
            photo_id = spec.get("photo_id")
            package_type = spec.get("package_type")
            packaging_kind = spec.get("packaging_kind")
            group_id = spec.get("group_id")
            group_allocations = spec.get("group_allocations")
            comment_count = spec.get("comment_count")
            selected_comment_ids = spec.get("selected_comment_ids")
            yunyeka_goods_id = spec.get("yunyeka_goods_id")
            order_num = spec.get("order_num")
            explicit_packaging_kind = bool(spec.get("explicit_packaging_kind", False))
            auto_rule_id = spec.get("auto_rule_id")
            auto_reply_enabled = bool(spec.get("auto_reply_enabled", True))
            user_id = spec.get("user_id")

            material: Material | None = None
            if material_id is not None:
                material = materials_by_id.get(int(material_id))
            elif photo_id:
                material = materials_by_pid.get(str(photo_id).strip())
            if material is None:
                raise LookupError("素材记录不存在")
            if not material.short_url:
                raise ValueError("该素材尚未获取快手短链，请先查询或刷新短链")

            req_kind = (
                packaging_kind.strip()
                if isinstance(packaging_kind, str) and packaging_kind.strip()
                else None
            )
            if explicit_packaging_kind and req_kind == "image_comment":
                raise ValueError(IMAGE_COMMENT_RESERVED_MSG)
            if req_kind == "image_comment" and package_type != "refined":
                raise ValueError(IMAGE_COMMENT_RESERVED_MSG)

            # Legacy refined manual flow (no Yunyeka HTTP needed)
            if (
                package_type == "refined"
                and yunyeka_goods_id is None
                and (req_kind is None or req_kind == "image_comment")
            ):
                ord_obj = create_packaging_order(db, **spec)
                results[idx] = (ord_obj, None)
                continue

            mapping: YunyekaGoodsMapping | None = None
            if yunyeka_goods_id is not None:
                mapping = mappings_by_goods_id.get(int(yunyeka_goods_id))
                if mapping is None:
                    raise LookupError("未找到对应的嗨创商品配置")
            else:
                mapping = default_crude_mapping
            if mapping is None:
                raise ValueError("尚未配置嗨创粗包商品与表单字段映射")
            if mapping.packaging_kind == "image_comment":
                raise ValueError(IMAGE_COMMENT_RESERVED_MSG)

            effective_kind = req_kind or mapping.packaging_kind or "text_comment"
            if effective_kind == "image_comment":
                raise ValueError(IMAGE_COMMENT_RESERVED_MSG)

            customer_sn = f"pkg_{uuid.uuid4().hex[:20]}"
            if not mapping.requires_comments:
                raw_num = order_num if order_num is not None else comment_count
                if raw_num is None or int(raw_num) < 1:
                    raise ValueError("请输入有效的下单数量")
                resolved_order_num = int(raw_num)
                validate_order_quantity(mapping, resolved_order_num)
                selected_items: list[CommentItem] = []
                selected_ids: list[int] = []
                snapshot: list[dict[str, Any]] = []
                allocations_snapshot: list[dict[str, Any]] | None = None
                resolved_comment_count = 0
                order_brand_id = material.brand_id
            else:
                selected_items, allocations_snapshot, order_brand_id = (
                    _resolve_and_select_comments(
                        db,
                        material=material,
                        expected_group_package_type="crude",
                        group_id=group_id,
                        group_allocations=group_allocations,
                        comment_count=comment_count,
                        selected_comment_ids=selected_comment_ids,
                        enforce_spu_match=(auto_rule_id is None),
                    )
                )
                snapshot = [
                    {
                        "id": c.id,
                        "group_id": c.group_id,
                        "group_name": c.group_name,
                        "content": c.content,
                        "reply_content": c.reply_content,
                        "image_path": c.image_path,
                    }
                    for c in selected_items
                ]
                selected_ids = [c.id for c in selected_items]
                resolved_order_num = len(selected_items)
                resolved_comment_count = resolved_order_num
                validate_order_quantity(mapping, resolved_order_num)

            goods_model = build_goods_model(mapping, material.short_url, selected_items)
            order_price = (
                Decimal(mapping.goods_price) * Decimal(resolved_order_num)
            ).quantize(Decimal("0.000001"))

            if effective_kind == "like" and material.short_url:
                if material.short_url not in like_urls_seen:
                    like_urls_seen.add(material.short_url)
                    like_urls.append(material.short_url)

            order = PackagingOrder(
                material_id=material.id,
                photo_id=material.photo_id,
                short_url_snapshot=material.short_url,
                package_type="crude",
                packaging_kind=effective_kind,
                goods_display_name=mapping.display_name,
                group_allocations=allocations_snapshot,
                comment_count=resolved_comment_count,
                selected_comment_ids=selected_ids,
                comments_snapshot=snapshot,
                yunyeka_goods_id=mapping.goods_id,
                customer_sn=customer_sn,
                order_start_num=0,
                order_end_num=0,
                order_num=resolved_order_num,
                order_price=order_price,
                status="pending",
                created_by=user_id,
                brand_id=order_brand_id,
                auto_rule_id=auto_rule_id,
                auto_reply_enabled=auto_reply_enabled,
            )
            new_orders.append(order)
            pending_jobs.append(
                {
                    "idx": idx,
                    "order": order,
                    "effective_kind": effective_kind,
                    "short_url": material.short_url,
                    "selected_items": selected_items,
                    "order_num": resolved_order_num,
                    "goods_type": mapping.goods_type,
                    "goods_id": mapping.goods_id,
                    "goods_model": goods_model,
                    "customer_sn": customer_sn,
                    "estimated_cost": order_price,
                }
            )
        except (LookupError, ValueError) as exc:
            results[idx] = (None, str(exc))

    if not pending_jobs:
        return results

    db.add_all(new_orders)
    db.commit()
    candidates_snapshot = yunyeka_svc.snapshot_yunyeka_candidates(db)

    dispatch_outcomes: dict[int, dict[str, Any]] = {}
    like_baselines: dict[str, int] = {}
    if not candidates_snapshot:
        for job in pending_jobs:
            dispatch_outcomes[job["idx"]] = {
                "ok": False,
                "error": "嗨创 TokenID / TokenKey 尚未配置",
                "status_updates": [],
            }
    else:
        yk_limits = httpx.Limits(max_connections=12, max_keepalive_connections=8)
        like_limits = httpx.Limits(max_connections=16, max_keepalive_connections=10)
        order_sem = threading.Semaphore(max(1, max_workers))
        total_workers = max(1, min(max_workers + min(6, len(like_urls)), len(pending_jobs) + len(like_urls)))

        def _submit_order_limited(job: dict[str, Any], client_arg: httpx.Client) -> dict[str, Any]:
            with order_sem:
                return yunyeka_svc.create_order_with_credentials(
                    candidates_snapshot,
                    order_num=job["order_num"],
                    goods_type=job["goods_type"],
                    goods_id=job["goods_id"],
                    goods_model=job["goods_model"],
                    customer_sn=job["customer_sn"],
                    estimated_cost=job["estimated_cost"],
                    http_client=client_arg,
                )

        with httpx.Client(
            timeout=yunyeka_svc.YUNYEKA_HTTP_TIMEOUT, limits=yk_limits
        ) as shared_client, httpx.Client(
            timeout=8.0, limits=like_limits
        ) as like_client:
            with concurrent.futures.ThreadPoolExecutor(max_workers=total_workers) as pool:
                fut_map = {
                    pool.submit(_submit_order_limited, job, shared_client): ("order", job["idx"])
                    for job in pending_jobs
                }
                for url in like_urls:
                    fut_map[
                        pool.submit(
                            fetch_video_like_count_from_short_url,
                            url,
                            http_client=like_client,
                        )
                    ] = ("like", url)

                for fut, (kind_tag, ref_key) in fut_map.items():
                    if kind_tag == "order":
                        job_idx = int(ref_key)
                        try:
                            dispatch_outcomes[job_idx] = fut.result()
                        except Exception as exc:
                            dispatch_outcomes[job_idx] = {
                                "ok": False,
                                "error": yunyeka_svc.format_yunyeka_error(exc),
                                "status_updates": [],
                            }
                    else:
                        url_key = str(ref_key)
                        try:
                            val = fut.result()
                            like_baselines[url_key] = int(val) if val is not None else 0
                        except Exception:
                            like_baselines[url_key] = 0

    applied_pool_updates: dict[int, tuple[str, str | None]] = {}
    for job in pending_jobs:
        outcome = dispatch_outcomes.get(job["idx"], {})
        for pid, st, err in outcome.get("status_updates") or []:
            applied_pool_updates[int(pid)] = (st, err)

    for pid, (st, err) in applied_pool_updates.items():
        pool_item = get_active(db, CredentialPoolItem, pid)
        if pool_item is not None:
            mark_pool_item_status(db, pool_item, status=st, error=err)

    for job in pending_jobs:
        job_idx = job["idx"]
        order = job["order"]
        if job.get("effective_kind") == "like" and job.get("short_url"):
            baseline_val = like_baselines.get(str(job["short_url"]), 0)
            order.order_start_num = baseline_val
            order.order_end_num = baseline_val
        outcome = dispatch_outcomes.get(job_idx, {})
        if outcome.get("ok"):
            res = outcome["res"]
            order.yunyeka_order_id = res["yunyeka_order_id"]
            order.haichuang_credential_id = outcome.get("used_cred_id")
            order.error_message = None
            is_tracked_comment = (
                (order.packaging_kind or "text_comment") == "text_comment"
                and bool(order.comments_snapshot)
            )
            is_tracked_like = (order.packaging_kind or "") == "like"
            if is_tracked_comment or is_tracked_like:
                order.status = "processing"
            else:
                order.status = "completed"
                order.completed_at = utcnow_naive()
                mat_row = materials_by_id.get(order.material_id) or db.scalar(
                    select(Material).where(Material.id == order.material_id)
                )
                if mat_row is not None:
                    mat_row.is_packaged = True
                    mat_row.package_count += 1
            for c in job["selected_items"]:
                c.use_count += 1
        else:
            order.status = "failed"
            order.error_message = str(outcome.get("error") or "嗨创下单失败")[:2000]
        results[job_idx] = (order, None)

    db.commit()
    from app.services.kuaishou_comment_reply import ensure_comment_poll_task_for_order

    poll_created = False
    for job in pending_jobs:
        ord_obj = job["order"]
        if (
            ord_obj.status == "processing"
            and (ord_obj.packaging_kind or "text_comment") == "text_comment"
            and ord_obj.comments_snapshot
        ):
            ensure_comment_poll_task_for_order(db, ord_obj, commit=False)
            poll_created = True
    if poll_created:
        db.commit()
    for job in pending_jobs:
        db.refresh(job["order"])
    for job in pending_jobs:
        _sync_manual_order_balance_alert(db, order=job["order"], http_client=http_client)
    return results


def confirm_refined_order(
    db: Session,
    order_id: int,
    *,
    user_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> PackagingOrder:
    order = db.scalar(select(PackagingOrder).where(PackagingOrder.id == order_id))
    if order is None:
        raise LookupError("包装订单不存在")
    if order.package_type != "refined":
        raise ValueError("仅精包订单支持人工确认完成")
    if order.status != "waiting_manual":
        raise ValueError("订单状态不允许确认")

    now = utcnow_naive()
    result = db.execute(
        update(PackagingOrder)
        .where(
            PackagingOrder.id == order_id,
            PackagingOrder.package_type == "refined",
            PackagingOrder.status == "waiting_manual",
        )
        .values(
            status="completed",
            confirmed_by=user_id,
            confirmed_at=now,
            completed_at=now,
            updated_at=now,
        )
    )
    if result.rowcount != 1:
        db.rollback()
        raise ValueError("订单状态不允许确认")

    db.execute(
        update(Material)
        .where(Material.id == order.material_id)
        .values(
            is_packaged=True,
            package_count=Material.package_count + 1,
            updated_at=now,
        )
    )
    db.commit()
    db.expire_all()

    refreshed_order = db.scalar(
        select(PackagingOrder).where(PackagingOrder.id == order_id)
    )
    material = db.scalar(select(Material).where(Material.id == order.material_id))
    if material is not None:
        _tag_material_once_if_needed(db, material, http_client=http_client)
        if refreshed_order is not None:
            db.refresh(refreshed_order)

    assert refreshed_order is not None
    return refreshed_order


def sync_yunyeka_orders(
    db: Session,
    *,
    allowed_brand_ids: list[int] | None = None,
    order_ids: list[int] | None = None,
    exclude_order_ids: list[int] | None = None,
    fast_mode: bool = False,
    http_client: httpx.Client | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Track packaging progress via Kuaishou ESP comments & mobile short-link likes (no Yunyeka query_orders)."""
    from app.services.kuaishou_comment_reply import (
        ORDER_FALLBACK_COMPLETE_HOURS,
        ensure_comment_poll_task_for_order,
        finalize_packaging_order_completed,
        process_reply_task_once,
    )

    if allowed_brand_ids is not None and len(allowed_brand_ids) == 0:
        return {"polled": 0, "completed": 0, "updated": 0}
    if order_ids is not None and len(order_ids) == 0:
        return {"polled": 0, "completed": 0, "updated": 0}

    stmt = (
        select(PackagingOrder)
        .where(
            PackagingOrder.package_type == "crude",
            PackagingOrder.status.in_(("pending", "processing")),
        )
        .order_by(PackagingOrder.id.asc())
    )
    if allowed_brand_ids is not None:
        stmt = stmt.where(PackagingOrder.brand_id.in_(allowed_brand_ids))
    if order_ids is not None:
        stmt = stmt.where(PackagingOrder.id.in_(order_ids))
    if exclude_order_ids:
        stmt = stmt.where(PackagingOrder.id.notin_(exclude_order_ids))

    from sqlalchemy import or_
    from app.core.rbac import get_demo_brand_ids

    demo_ids = get_demo_brand_ids(db)
    if demo_ids:
        stmt = stmt.where(or_(PackagingOrder.brand_id.is_(None), PackagingOrder.brand_id.notin_(demo_ids)))

    active_orders = list(db.scalars(stmt).all())
    if not active_orders:
        return {"polled": 0, "completed": 0, "updated": 0}

    now = utcnow_naive()
    updated_count = 0
    completed_count = 0
    like_cache: dict[str, int | None] = {}

    for ord_item in active_orders:
        kind = (ord_item.packaging_kind or "text_comment").strip() or "text_comment"
        is_comment_order = kind == "text_comment" and bool(ord_item.comments_snapshot)

        if is_comment_order:
            task = ensure_comment_poll_task_for_order(db, ord_item, commit=False)
            updated_count += 1
            if force and task is not None and task.status in ("pending", "polling"):
                try:
                    process_reply_task_once(
                        db,
                        task,
                        count_attempt=False,
                        scan_siblings=True,
                        max_siblings=2 if fast_mode else None,
                        http_client=http_client,
                    )
                    db.refresh(ord_item)
                    if ord_item.status == "completed":
                        completed_count += 1
                    if task.last_error and "限流" in task.last_error:
                        break
                except Exception as exc:
                    logger.warning("Manual comment progress refresh failed for order=%s: %s", ord_item.id, exc)
            continue

        if kind == "like":
            created_at = ord_item.created_at or now
            elapsed_min = max(0.0, (now - created_at).total_seconds() / 60.0)
            last_checked = ord_item.updated_at or created_at
            prev_min = max(0.0, (last_checked - created_at).total_seconds() / 60.0)
            due_checkpoint = any(
                prev_min < cp <= elapsed_min for cp in LIKE_POLL_CHECKPOINTS_MINUTES
            )
            reached_timeout = elapsed_min >= ORDER_FALLBACK_COMPLETE_HOURS * 60

            if not force and not due_checkpoint and not reached_timeout:
                continue

            surl = (ord_item.short_url_snapshot or "").strip()
            if surl:
                if surl not in like_cache:
                    like_cache[surl] = fetch_video_like_count_from_short_url(
                        surl, http_client=http_client
                    )
                cur_likes = like_cache[surl]
                if cur_likes is not None:
                    ord_item.order_end_num = max(int(ord_item.order_end_num or 0), cur_likes)

            landed = max(0, int(ord_item.order_end_num or 0) - int(ord_item.order_start_num or 0))
            target_num = int(ord_item.order_num or 0)
            ord_item.updated_at = now
            updated_count += 1

            if target_num > 0 and landed >= target_num:
                if finalize_packaging_order_completed(
                    db,
                    ord_item,
                    now=now,
                    reason="all_matched",
                    notify=True,
                    commit=False,
                ):
                    completed_count += 1
            elif reached_timeout:
                if finalize_packaging_order_completed(
                    db,
                    ord_item,
                    now=now,
                    reason="timeout_ended",
                    notify=True,
                    commit=False,
                ):
                    completed_count += 1
            continue

        # Remaining non-comment non-like types (favorite/share/view/etc.): complete immediately
        if finalize_packaging_order_completed(
            db,
            ord_item,
            now=now,
            reason="instant_complete",
            notify=False,
            commit=False,
        ):
            updated_count += 1
            completed_count += 1

    db.commit()
    return {
        "polled": len(active_orders),
        "updated": updated_count,
        "completed": completed_count,
    }


def retry_failed_comment_order_match(
    db: Session,
    order: PackagingOrder,
    *,
    http_client: httpx.Client | None = None,
    run_reply_sync: bool = True,
) -> tuple[bool, int, str]:
    """Retry a failed comment order by matching Kuaishou ESP comments without re-ordering Yunyeka."""
    from app.models.packaging import CommentReplyItem, CommentReplyTask
    from app.services.kuaishou_comment_reply import (
        count_matched_snapshot_comments,
        ensure_comment_poll_task_for_order,
        fetch_photo_comments_with_advertiser,
        finalize_packaging_order_completed,
        process_reply_task_once,
    )

    if order.status != "failed":
        raise ValueError("该订单当前不是失败状态，无需重试")

    kind = (order.packaging_kind or "text_comment").strip() or "text_comment"
    if kind != "text_comment" or not order.comments_snapshot:
        raise ValueError("仅评论类失败订单支持重试匹配")

    mat = get_active(db, Material, order.material_id)
    try:
        comments, channel_used, matched_adv = fetch_photo_comments_with_advertiser(
            db,
            photo_id=order.photo_id,
            advertiser_id=mat.advertiser_id if mat else None,
            brand_id=order.brand_id,
            oauth_account_id=mat.oauth_account_id if mat else None,
            http_client=http_client,
        )
    except Exception as exc:
        return False, 0, f"查询磁力金牛评论失败：{exc}"

    matched_total, _ = count_matched_snapshot_comments(
        order.comments_snapshot, comments
    )
    now = utcnow_naive()
    if matched_total <= 0:
        order.updated_at = now
        db.commit()
        return False, 0, "暂未在磁力金牛查到本单对应的已落地评论，订单仍保持失败状态"

    if matched_adv and mat is not None and mat.advertiser_id != matched_adv:
        mat.advertiser_id = matched_adv

    target_cap = int(order.order_num or len(order.comments_snapshot or []))
    order.error_message = None
    order.status = "processing"
    order.order_start_num = 0
    order.order_end_num = max(
        int(order.order_end_num or 0), min(target_cap, matched_total)
    )
    order.updated_at = now

    existing_task = db.scalar(
        select(CommentReplyTask).where(CommentReplyTask.order_id == order.id)
    )
    if existing_task is not None and existing_task.status in ("failed", "completed"):
        existing_task.status = "polling"
        existing_task.last_error = None
        existing_task.completed_at = None
        existing_task.next_poll_at = now
        if matched_adv:
            existing_task.advertiser_id = matched_adv
        db.execute(
            update(CommentReplyItem)
            .where(
                CommentReplyItem.task_id == existing_task.id,
                CommentReplyItem.status.in_(("failed", "suspected_hidden")),
            )
            .values(status="pending", error_message=None)
        )

    task = ensure_comment_poll_task_for_order(
        db, order, initial_delay_minutes=0, commit=False
    )
    if task is not None and matched_adv and task.advertiser_id != matched_adv:
        task.advertiser_id = matched_adv

    if run_reply_sync:
        if task is not None:
            process_reply_task_once(
                db,
                task,
                http_client=http_client,
                prefetched_comments=(comments, channel_used),
                count_attempt=False,
            )
        else:
            db.commit()
    else:
        has_pending_replies = (
            task is not None
            and bool(getattr(order, "auto_reply_enabled", True))
            and int(task.total_count or 0) > 0
        )
        if not has_pending_replies and target_cap > 0 and int(order.order_end_num or 0) >= target_cap:
            finalize_packaging_order_completed(
                db,
                order,
                now=now,
                reason="all_matched",
                notify=True,
                reply_task=task,
                commit=False,
            )
        db.commit()

    db.refresh(order)
    landed = int(order.order_end_num or 0)
    if order.status == "completed":
        return True, landed, f"已匹配到 {landed}/{target_cap} 条评论，订单已恢复并完成"
    if not run_reply_sync and task is not None and bool(getattr(order, "auto_reply_enabled", True)) and int(task.total_count or 0) > 0:
        return (
            True,
            landed,
            f"已匹配到 {landed}/{target_cap} 条评论，订单已恢复并在后台自动执行预设回复",
        )
    return (
        True,
        landed,
        f"已匹配到 {landed}/{target_cap} 条评论，订单已恢复为执行中并继续渐进轮询",
    )


def run_async_process_reply_task_by_order_id(order_id: int) -> None:
    """Background task entry point: execute one comment reply poll round for a recovered order."""
    import app.database as database_module
    from app.models.packaging import CommentReplyTask
    from app.services.kuaishou_comment_reply import process_reply_task_once

    db = database_module.SessionLocal()
    try:
        task = db.scalar(
            select(CommentReplyTask).where(CommentReplyTask.order_id == order_id)
        )
        if task is not None and task.status in ("pending", "polling"):
            process_reply_task_once(db, task, count_attempt=False)
    except Exception:
        logger.exception("Async comment reply execution failed for order_id=%s", order_id)
    finally:
        db.close()


def run_async_tag_material_by_id(material_id: int) -> None:
    """Background task entry point: tag a material as 已包装 once in its own DB session."""
    import app.database as database_module

    db = database_module.SessionLocal()
    try:
        material = db.scalar(select(Material).where(Material.id == material_id))
        if material is not None:
            _tag_material_once_if_needed(db, material)
    except Exception as exc:
        logger.exception("Async tagging failed for material_id=%s", material_id)
        try:
            material = db.scalar(select(Material).where(Material.id == material_id))
            if material is not None and material.rename_status != "success":
                material.rename_status = "failed"
                material.rename_error = str(exc)[:500]
                db.commit()
        except Exception:
            db.rollback()
    finally:
        db.close()
