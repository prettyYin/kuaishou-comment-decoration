from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.audit import sanitize_payload
from app.core.crypto import decrypt_str, encrypt_json
from app.models.auth import Brand
from app.models.base import utcnow_naive
from app.models.packaging import Material
from app.models.system import KuaishouOAuthAccount
from app.services.credential_pool import (
    decrypt_pool_item_payload,
    mark_pool_item_status,
    record_dsp_web_managed_advertiser,
    select_dsp_web_pool_items,
)
from app.services.session_guard import (
    AUTH_EXPIRED_TAG,
    handle_account_expired,
    handle_account_recovered,
    is_auth_expired_error_text,
    is_web_auth_expired,
    merge_response_set_cookies,
)
from app.services.kuaishou_oauth import (
    get_decrypted_credential,
    get_valid_access_token_for_brand,
    refresh_oauth_account,
)

DSP_PHOTO_LIST_URL = (
    "https://ad.e.kuaishou.com/rest/openapi/gw/esp/promotion/mapi/photo/v2/list"
)
DSP_VIDEO_UPDATE_URL = "https://ad.e.kuaishou.com/rest/openapi/v1/file/ad/video/update"
DSP_WEB_TAG_URL = "https://ad.e.kuaishou.com/rest/dsp/creative/photo/updateTag"
ESP_WEB_ADD_TAG_URL = "https://niu.e.kuaishou.com/rest/esp/control-panel/photo/batch/addTag"
PACKAGED_TAG = "已包装"


def _has_packaged_tag(tags: list[str] | None) -> bool:
    if not isinstance(tags, list):
        return False
    return any(str(t).strip() == PACKAGED_TAG for t in tags if t is not None)


def resolve_advertiser_id(db: Session, material: Material | None = None) -> str | None:
    if material is not None and material.advertiser_id:
        return str(material.advertiser_id).strip()
    payload, meta = get_decrypted_credential(db, "kuaishou_open")
    adv = meta.get("advertiser_id") or payload.get("advertiser_id")
    if adv is not None and str(adv).strip():
        return str(adv).strip()
    return None


def _coerce_adv_id(adv_id: str) -> int | str:
    return int(adv_id) if adv_id.isdigit() else adv_id


def _extract_esp_photo_items(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get("data")
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for k in ("photo_list", "details", "list", "items", "photos"):
            val = data.get(k)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    return []


def extract_work_id_from_cover_urls(item: dict[str, Any]) -> str | None:
    """Extract 3x... workId from ESP photo/v2/list cover/video URLs clientCacheKey param."""
    for key in ("cover_urls", "main_mv_urls", "atlas_urls"):
        val = item.get(key)
        if not isinstance(val, list):
            continue
        for node in val:
            if not isinstance(node, dict):
                continue
            url = node.get("url")
            if not isinstance(url, str) or not url:
                continue
            m = re.search(r"clientCacheKey=(3x[0-9a-zA-Z]+)", url)
            if m:
                return m.group(1)
    return None


def _parse_photo_item(
    item: dict[str, Any],
    adv_fallback: str | None,
    *,
    oauth_account_id: int | None = None,
) -> tuple[str, dict[str, Any]] | None:
    pid = item.get("photo_id") or item.get("photoId")
    if not pid:
        return None
    pid_str = str(pid).strip()
    if not pid_str:
        return None

    raw_tags = item.get("photo_tag") or item.get("photoTag")
    tags: list[str] | None = None
    if isinstance(raw_tags, list):
        tags = [str(t) for t in raw_tags if t is not None]
    elif isinstance(raw_tags, str) and raw_tags.strip():
        tags = [t.strip() for t in raw_tags.split(",") if t.strip()]

    return pid_str, {
        "photo_name": item.get("photo_name") or item.get("photoName") or item.get("caption"),
        "photo_tag": tags,
        "advertiser_id": str(item.get("advertiser_id") or adv_fallback or "") or None,
        "oauth_account_id": oauth_account_id,
        "duration": str(item.get("duration")) if item.get("duration") is not None else None,
        "cover_url": _pick_esp_cover_url(item),
        "video_url": _pick_esp_video_url(item),
        "create_time": item.get("create_time"),
        "photo_status": item.get("photo_status"),
        "photo_source": str(item["photo_source"]) if item.get("photo_source") is not None else None,
        "work_id": extract_work_id_from_cover_urls(item),
    }


def _is_esp_auth_error(code: Any, message: Any) -> bool:
    try:
        if code is not None and int(code) in (401, 401001, 401002, 401003, 400001, 400002):
            return True
    except Exception:
        pass
    msg = str(message or "").lower()
    return any(k in msg for k in ("token", "过期", "失效", "未授权", "auth", "expire"))


def _query_esp_photo_metadata_for_advertiser(
    client: httpx.Client,
    access_token: str,
    adv: str | None,
    target_ids: list[str],
    *,
    oauth_account_id: int | None = None,
    raise_on_auth_error: bool = False,
    skip_older_fallback: bool = False,
) -> dict[str, dict[str, Any]]:
    headers = {
        "Access-Token": access_token,
        "Content-Type": "application/json",
    }
    adv_val = _coerce_adv_id(str(adv)) if adv else None
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - 90 * 24 * 3600 * 1000

    found: dict[str, dict[str, Any]] = {}

    # Pass 1: batch query (max 10 photo_id_list per ESP spec) within 90-day window
    for idx in range(0, len(target_ids), 10):
        chunk = target_ids[idx : idx + 10]
        req_body: dict[str, Any] = {
            "page_num": 1,
            "page_size": 50,
            "start_time": start_ms,
            "end_time": now_ms,
            "photo_id_list": chunk,
        }
        if adv_val is not None:
            req_body["advertiser_id"] = adv_val
        try:
            resp = client.post(DSP_PHOTO_LIST_URL, headers=headers, json=req_body)
            if resp.status_code in (401, 403) and raise_on_auth_error:
                raise ValueError("快手授权令牌已失效或无权限，请在「系统与配置」中刷新或重新授权")
            if resp.status_code >= 400:
                continue
            body = resp.json()
            if body.get("code") != 0:
                if raise_on_auth_error and _is_esp_auth_error(body.get("code"), body.get("message")):
                    raise ValueError(f"快手授权异常：{body.get('message') or '令牌已过期，请先续期或重新授权'}")
                continue
            for item in _extract_esp_photo_items(body):
                parsed = _parse_photo_item(
                    item,
                    str(adv) if adv else None,
                    oauth_account_id=oauth_account_id,
                )
                if parsed:
                    found[parsed[0]] = parsed[1]
        except ValueError:
            raise
        except Exception:
            continue

    # Pass 2: singular photo_id fallback (exempt from start_time/end_time for older videos)
    if not skip_older_fallback:
        missing = [pid for pid in target_ids if pid not in found]
        for pid in missing:
            req_body = {
                "page_num": 1,
                "page_size": 10,
                "photo_id": pid,
            }
            if adv_val is not None:
                req_body["advertiser_id"] = adv_val
            try:
                resp = client.post(DSP_PHOTO_LIST_URL, headers=headers, json=req_body)
                if resp.status_code in (401, 403) and raise_on_auth_error:
                    raise ValueError("快手授权令牌已失效或无权限，请在「系统与配置」中刷新或重新授权")
                if resp.status_code >= 400:
                    continue
                body = resp.json()
                if body.get("code") != 0:
                    if raise_on_auth_error and _is_esp_auth_error(body.get("code"), body.get("message")):
                        raise ValueError(f"快手授权异常：{body.get('message') or '令牌已过期，请先续期或重新授权'}")
                    continue
                for item in _extract_esp_photo_items(body):
                    parsed = _parse_photo_item(
                        item,
                        str(adv) if adv else None,
                        oauth_account_id=oauth_account_id,
                    )
                    if parsed:
                        found[parsed[0]] = parsed[1]
            except ValueError:
                raise
            except Exception:
                continue

    return found


def _collect_brand_token_adv_candidates(
    db: Session,
    *,
    brand_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> list[tuple[str, str | None]]:
    stmt = (
        select(KuaishouOAuthAccount)
        .where(KuaishouOAuthAccount.status != "expired")
        .order_by(KuaishouOAuthAccount.id.asc())
    )
    if brand_id is not None:
        stmt = stmt.where(KuaishouOAuthAccount.brand_id == brand_id)
    accounts = list(db.scalars(stmt).all())
    if not accounts and brand_id is not None:
        accounts = list(
            db.scalars(
                select(KuaishouOAuthAccount)
                .where(KuaishouOAuthAccount.status != "expired")
                .order_by(KuaishouOAuthAccount.id.asc())
            ).all()
        )

    candidates: list[tuple[str, str | None]] = []
    seen_advs: set[str] = set()
    for acc in accounts:
        try:
            tok = decrypt_str(acc.encrypted_access_token)
        except Exception:
            continue
        if not tok:
            continue
        adv_list: list[str] = []
        if acc.primary_advertiser_id:
            adv_list.append(str(acc.primary_advertiser_id).strip())
        for raw_adv in acc.advertiser_ids or []:
            s_adv = str(raw_adv).strip()
            if s_adv and s_adv not in adv_list:
                adv_list.append(s_adv)
        if not adv_list:
            candidates.append((tok, None))
            continue
        for adv in adv_list:
            if adv not in seen_advs:
                seen_advs.add(adv)
                candidates.append((tok, adv))

    if not candidates:
        try:
            tok, default_adv = get_valid_access_token_for_brand(
                db, brand_id=brand_id, http_client=http_client
            )
            candidates.append((tok, default_adv))
        except Exception:
            return []

    return candidates


def list_brand_oauth_accounts(
    db: Session,
    *,
    brand_id: int | None = None,
    allowed_brand_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    if allowed_brand_ids is not None and len(allowed_brand_ids) == 0:
        return []

    stmt = select(KuaishouOAuthAccount).order_by(KuaishouOAuthAccount.id.asc())
    if brand_id is not None:
        stmt = stmt.where(
            or_(
                KuaishouOAuthAccount.brand_id == brand_id,
                KuaishouOAuthAccount.brand_id.is_(None),
            )
        )
    elif allowed_brand_ids is not None:
        stmt = stmt.where(
            or_(
                KuaishouOAuthAccount.brand_id.in_(allowed_brand_ids),
                KuaishouOAuthAccount.brand_id.is_(None),
            )
        )

    accounts = list(db.scalars(stmt).all())
    brand_names = {
        b.id: b.name for b in db.scalars(select(Brand)).all()
    }
    return [
        {
            "id": acc.id,
            "account_name": acc.account_name,
            "brand_id": acc.brand_id,
            "brand_name": brand_names.get(acc.brand_id) if acc.brand_id is not None else None,
            "primary_advertiser_id": acc.primary_advertiser_id
            or (str(acc.advertiser_ids[0]) if acc.advertiser_ids else None),
            "advertiser_count": len(acc.advertiser_ids or []),
            "status": acc.status,
        }
        for acc in accounts
    ]


def _resolve_account_single_advertiser(
    db: Session,
    oauth_account_id: int,
    *,
    brand_id: int | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[str, str, KuaishouOAuthAccount]:
    acc = db.scalar(
        select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.id == oauth_account_id)
    )
    if acc is None:
        raise ValueError("所选快手授权账户不存在")
    if acc.status == "expired":
        raise ValueError(f"授权账户「{acc.account_name}」令牌已过期，请先在系统配置中续期或重新授权")
    if brand_id is not None and acc.brand_id is not None and acc.brand_id != brand_id:
        raise ValueError("所选授权账户不属于当前品牌")

    now = utcnow_naive()
    if (
        acc.access_token_expires_at is not None
        and acc.access_token_expires_at <= now + timedelta(minutes=10)
    ):
        try:
            acc = refresh_oauth_account(db, acc, http_client=http_client)
        except Exception:
            pass

    token = decrypt_str(acc.encrypted_access_token)
    if not token:
        raise ValueError(f"授权账户「{acc.account_name}」缺少有效访问令牌")

    adv = acc.primary_advertiser_id or (
        str(acc.advertiser_ids[0]).strip() if acc.advertiser_ids else None
    )
    if not adv:
        raise ValueError(f"授权账户「{acc.account_name}」暂无可用广告主 ID")
    return token, str(adv).strip(), acc


def fetch_photo_metadata(
    db: Session,
    photo_ids: list[str],
    *,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    advertiser_id: str | None = None,
    raise_on_auth_error: bool = False,
    skip_older_fallback: bool = False,
    http_client: httpx.Client | None = None,
) -> dict[str, dict[str, Any]]:
    """Query ESP photo/v2/list for photo_name / photo_tag / media urls across authorized advertisers."""
    clean_ids: list[str] = []
    seen: set[str] = set()
    for raw in photo_ids:
        pid = str(raw).strip()
        if pid and pid not in seen:
            seen.add(pid)
            clean_ids.append(pid)
    if not clean_ids:
        return {}

    adv_explicit = advertiser_id.strip() if advertiser_id and advertiser_id.strip() else None
    candidates: list[tuple[str, str | None]]
    if oauth_account_id is not None:
        try:
            tok, single_adv, _ = _resolve_account_single_advertiser(
                db, oauth_account_id, brand_id=brand_id, http_client=http_client
            )
            candidates = [(tok, adv_explicit or single_adv)]
        except ValueError:
            if raise_on_auth_error:
                raise
            return {}
        except Exception as exc:
            if raise_on_auth_error:
                raise ValueError(f"授权账户校验失败：{exc}") from exc
            return {}
    elif adv_explicit:
        try:
            tok, default_adv = get_valid_access_token_for_brand(
                db,
                brand_id=brand_id,
                advertiser_id=adv_explicit,
                http_client=http_client,
            )
            candidates = [(tok, adv_explicit or default_adv)]
        except ValueError:
            if raise_on_auth_error:
                raise
            return {}
        except Exception as exc:
            if raise_on_auth_error:
                raise ValueError(f"获取快手授权令牌失败：{exc}") from exc
            return {}
    else:
        candidates = _collect_brand_token_adv_candidates(
            db, brand_id=brand_id, http_client=http_client
        )
        if not candidates:
            if raise_on_auth_error:
                raise ValueError("当前暂无可用的快手授权账户，请先在「系统与配置」中授权绑定")
            return {}

    result: dict[str, dict[str, Any]] = {}
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        if http_client is not None or len(candidates) <= 1:
            for tok, adv in candidates:
                remaining = [pid for pid in clean_ids if pid not in result]
                if not remaining:
                    break
                found = _query_esp_photo_metadata_for_advertiser(
                    client,
                    tok,
                    adv,
                    remaining,
                    oauth_account_id=oauth_account_id,
                    raise_on_auth_error=raise_on_auth_error,
                    skip_older_fallback=skip_older_fallback,
                )
                result.update(found)
        else:
            # Bounded parallel scan across advertisers, stopping early once all IDs are matched
            remaining_ids = list(clean_ids)
            batch_size = 4
            for i in range(0, len(candidates), batch_size):
                if not remaining_ids:
                    break
                group = candidates[i : i + batch_size]
                with ThreadPoolExecutor(max_workers=batch_size) as pool:
                    futures = [
                        pool.submit(
                            _query_esp_photo_metadata_for_advertiser,
                            client,
                            tok,
                            adv,
                            remaining_ids,
                            oauth_account_id=oauth_account_id,
                        )
                        for tok, adv in group
                    ]
                    for fut in futures:
                        try:
                            found = fut.result()
                            for k, v in found.items():
                                if k not in result:
                                    result[k] = v
                        except Exception:
                            continue
                remaining_ids = [pid for pid in clean_ids if pid not in result]
    finally:
        if own_client:
            client.close()

    return result


def list_esp_authorized_advertisers(
    db: Session,
    *,
    brand_id: int | None = None,
    allowed_brand_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    if allowed_brand_ids is not None and len(allowed_brand_ids) == 0:
        return []

    stmt = (
        select(KuaishouOAuthAccount)
        .where(KuaishouOAuthAccount.status != "expired")
        .order_by(KuaishouOAuthAccount.id.asc())
    )
    if brand_id is not None:
        stmt = stmt.where(KuaishouOAuthAccount.brand_id == brand_id)
    elif allowed_brand_ids is not None:
        stmt = stmt.where(KuaishouOAuthAccount.brand_id.in_(allowed_brand_ids))

    accounts = list(db.scalars(stmt).all())
    seen_advs: set[str] = set()
    options: list[dict[str, Any]] = []

    for acc in accounts:
        profiles = acc.advertiser_profiles if isinstance(acc.advertiser_profiles, dict) else {}
        adv_ids: list[str] = []
        if acc.primary_advertiser_id:
            adv_ids.append(str(acc.primary_advertiser_id).strip())
        for raw_adv in acc.advertiser_ids or []:
            s_adv = str(raw_adv).strip()
            if s_adv and s_adv not in adv_ids:
                adv_ids.append(s_adv)

        for adv in adv_ids:
            if not adv or adv in seen_advs:
                continue
            seen_advs.add(adv)
            prof = profiles.get(adv) if isinstance(profiles.get(adv), dict) else {}
            adv_name = None
            if prof:
                adv_name = prof.get("advertiser_name") or prof.get("company_name")
            options.append(
                {
                    "advertiser_id": adv,
                    "advertiser_name": str(adv_name).strip() if adv_name else None,
                    "oauth_account_id": acc.id,
                    "oauth_account_name": acc.account_name,
                    "brand_id": acc.brand_id,
                }
            )
    return options


def _pick_esp_cover_url(item: dict[str, Any]) -> str | None:
    """Handle ESP photo/v2/list swapped cover_urls/main_mv_urls quirk safely."""
    candidates: list[str] = []
    for key in ("cover_urls", "main_mv_urls", "atlas_urls"):
        val = item.get(key)
        if isinstance(val, list):
            for node in val:
                if isinstance(node, dict) and isinstance(node.get("url"), str) and node["url"].strip():
                    candidates.append(node["url"].strip())

    # Prefer image URLs (non-.mp4 / image extensions / cover hints)
    for url in candidates:
        low = url.lower().split("?")[0]
        if any(low.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
            return url
    for url in candidates:
        low = url.lower().split("?")[0]
        if not low.endswith(".mp4") and "video" not in low:
            return url
    return candidates[0] if candidates else None


def _pick_esp_video_url(item: dict[str, Any]) -> str | None:
    """Extract playable video URL from ESP photo/v2/list main_mv_urls / cover_urls."""
    candidates: list[str] = []
    for key in ("main_mv_urls", "cover_urls", "atlas_urls"):
        val = item.get(key)
        if isinstance(val, list):
            for node in val:
                if isinstance(node, dict) and isinstance(node.get("url"), str) and node["url"].strip():
                    candidates.append(node["url"].strip())
    for key in ("video_url", "play_url", "mv_url"):
        v = item.get(key)
        if isinstance(v, str) and v.strip():
            candidates.append(v.strip())

    for url in candidates:
        low = url.lower().split("?")[0]
        if low.endswith(".mp4") or ".mp4" in low or "_b_" in url:
            return url
    for url in candidates:
        low = url.lower().split("?")[0]
        if not any(low.endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")):
            return url
    return None


def _parse_date_range_ms(
    start_date: str | None,
    end_date: str | None,
    days: int,
) -> tuple[int, int]:
    tz_cn = timezone(timedelta(hours=8))
    if start_date and end_date:
        try:
            sd = datetime.strptime(start_date.strip(), "%Y-%m-%d").replace(
                hour=0, minute=0, second=0, microsecond=0, tzinfo=tz_cn
            )
            ed = datetime.strptime(end_date.strip(), "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, microsecond=999000, tzinfo=tz_cn
            )
        except ValueError as exc:
            raise ValueError("日期格式无效，请使用 YYYY-MM-DD 格式") from exc
        if sd > ed:
            raise ValueError("开始日期不能晚于结束日期")
        if (ed - sd).days > 94:
            raise ValueError("磁力金牛视频库查询时间跨度不能超过 94 天")
        return int(sd.timestamp() * 1000), int(ed.timestamp() * 1000)

    clamped_days = max(1, min(90, int(days)))
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - clamped_days * 24 * 3600 * 1000
    return start_ms, now_ms


def browse_esp_video_library(
    db: Session,
    *,
    oauth_account_id: int | None = None,
    advertiser_id: str | None = None,
    brand_id: int | None = None,
    query_value: str | None = None,
    photo_sources: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    days: int = 30,
    page_num: int = 1,
    page_size: int = 20,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    if oauth_account_id is not None:
        access_token, adv, _ = _resolve_account_single_advertiser(
            db, oauth_account_id, brand_id=brand_id, http_client=http_client
        )
    else:
        adv = str(advertiser_id or "").strip()
        if not adv:
            raise ValueError("请选择关联账户")
        access_token, _ = get_valid_access_token_for_brand(
            db,
            brand_id=brand_id,
            advertiser_id=adv,
            http_client=http_client,
        )

    start_ms, end_ms = _parse_date_range_ms(start_date, end_date, days)
    clamped_page = max(1, int(page_num))
    clamped_size = max(1, min(50, int(page_size)))

    req_body: dict[str, Any] = {
        "advertiser_id": _coerce_adv_id(adv),
        "page_num": clamped_page,
        "page_size": clamped_size,
        "start_time": start_ms,
        "end_time": end_ms,
    }
    if photo_sources:
        cleaned_sources = [str(s).strip() for s in photo_sources if str(s).strip()]
        if cleaned_sources:
            req_body["photo_sources"] = cleaned_sources
    if query_value and query_value.strip():
        q = query_value.strip()
        if q.isdigit() and len(q) >= 12:
            req_body["photo_id"] = q
        else:
            req_body["query_value"] = q

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        resp = client.post(
            DSP_PHOTO_LIST_URL,
            headers={
                "Access-Token": access_token,
                "Content-Type": "application/json",
            },
            json=req_body,
        )
        if resp.status_code >= 400:
            raise ValueError(f"查询金牛视频库失败 (HTTP {resp.status_code})")
        body = resp.json()
    finally:
        if own_client:
            client.close()

    if body.get("code") != 0:
        raise ValueError(
            f"查询金牛视频库失败 (code={body.get('code')}): {body.get('message', '未知错误')}"
        )

    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    page_info = data.get("page_info") if isinstance(data.get("page_info"), dict) else {}
    total_count = int(page_info.get("total_count") or 0)

    raw_items = _extract_esp_photo_items(body)
    pids = [str(it.get("photo_id") or it.get("photoId") or "").strip() for it in raw_items]
    pids = [p for p in pids if p]
    existing_status_map: dict[str, str] = {}
    if pids:
        rows = db.execute(
            select(Material.photo_id, Material.visibility_status).where(Material.photo_id.in_(pids))
        ).all()
        existing_status_map = {
            str(pid): str(vis_status or "unknown")
            for pid, vis_status in rows
        }

    items: list[dict[str, Any]] = []
    for it in raw_items:
        pid = str(it.get("photo_id") or it.get("photoId") or "").strip()
        if not pid:
            continue
        raw_tags = it.get("photo_tag") or it.get("photoTag")
        tags: list[str] = []
        if isinstance(raw_tags, list):
            tags = [str(t) for t in raw_tags if t is not None]
        elif isinstance(raw_tags, str) and raw_tags.strip():
            tags = [t.strip() for t in raw_tags.split(",") if t.strip()]

        items.append(
            {
                "photo_id": pid,
                "photo_name": it.get("photo_name") or it.get("photoName") or it.get("caption"),
                "photo_tag": tags,
                "cover_url": _pick_esp_cover_url(it),
                "video_url": _pick_esp_video_url(it),
                "duration": str(it.get("duration")) if it.get("duration") is not None else None,
                "create_time": it.get("create_time"),
                "photo_status": it.get("photo_status"),
                "photo_source": str(it["photo_source"]) if it.get("photo_source") is not None else None,
                "work_id": extract_work_id_from_cover_urls(it),
                "advertiser_id": adv,
                "already_in_ledger": pid in existing_status_map,
                "visibility_status": existing_status_map.get(pid, "unknown"),
            }
        )

    return {
        "items": items,
        "total": total_count,
        "page_num": clamped_page,
        "page_size": clamped_size,
        "advertiser_id": adv,
        "oauth_account_id": oauth_account_id,
    }


def _extract_dsp_web_cookie(payload: dict[str, Any]) -> str | None:
    raw = payload.get("cookie") or payload.get("cookies")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, list):
        pairs = [
            f"{c.get('name')}={c.get('value')}"
            for c in raw
            if isinstance(c, dict) and c.get("name") and c.get("value") is not None
        ]
        return "; ".join(pairs) if pairs else None
    return None


def _extract_cookie_value(payload: dict[str, Any], name: str) -> str | None:
    cookies_raw = payload.get("cookies")
    if isinstance(cookies_raw, list):
        for c in cookies_raw:
            if isinstance(c, dict) and c.get("name") == name and c.get("value") is not None:
                val = str(c["value"]).strip()
                if val:
                    return val
    cookie_str = payload.get("cookie")
    if isinstance(cookie_str, str) and cookie_str.strip():
        for part in cookie_str.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() == name:
                    val = v.strip()
                    if val:
                        return val
    return None


def _merge_packaged_tag(existing: list[str] | None) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for t in existing or []:
        if t is None:
            continue
        s = str(t).strip()
        if s and s not in seen:
            seen.add(s)
            merged.append(s)
    if PACKAGED_TAG not in seen:
        merged.append(PACKAGED_TAG)
    return merged


def tag_material_with_fallback(
    db: Session,
    material: Material,
    *,
    http_client: httpx.Client | None = None,
) -> tuple[bool, Material]:
    """Execute idempotent '已包装' 2-tier tagging fallback (never modifies photo_name):
    Pre-check: if photo_tag already contains '已包装', skip DSP & Web APIs.
    Tier 1: DSP v1/file/ad/video/update (photo_tag=['已包装'])
    Tier 2: DSP Web Cookie fallback (updateTag)
    """
    adv_id = resolve_advertiser_id(db, material)
    if adv_id and not material.advertiser_id:
        material.advertiser_id = adv_id

    if material.photo_tag is None:
        meta_map = fetch_photo_metadata(
            db, [material.photo_id], advertiser_id=adv_id, http_client=http_client
        )
        meta_info = meta_map.get(material.photo_id)
        if meta_info:
            if meta_info.get("photo_tag") is not None:
                material.photo_tag = meta_info["photo_tag"]
            if not material.photo_name and meta_info.get("photo_name"):
                material.photo_name = str(meta_info["photo_name"])[:255]
            if not adv_id and meta_info.get("advertiser_id"):
                adv_id = str(meta_info["advertiser_id"])
                material.advertiser_id = adv_id

    if _has_packaged_tag(material.photo_tag):
        material.rename_status = "success"
        material.rename_error = None
        if material.renamed_at is None:
            material.renamed_at = utcnow_naive()
        if not material.rename_tier_used:
            material.rename_tier_used = "tier1_photo_tag"
        db.commit()
        db.refresh(material)
        return True, material

    material.rename_status = "pending"
    errors: list[str] = []
    dsp_auth_expired = False

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)

    try:
        # 0: Prioritized niu.e.kuaishou.com ESP web batch/addTag (oauth -> adv -> name -> brand -> fallback)
        candidate_pool_items = select_dsp_web_pool_items(
            db,
            oauth_account_id=getattr(material, "oauth_account_id", None),
            brand_id=getattr(material, "brand_id", None),
            advertiser_id=adv_id,
        )
        for pool_item in candidate_pool_items:
            web_payload = decrypt_pool_item_payload(pool_item)
            if web_payload.get("endpoint"):
                continue
            esp_ph = _extract_cookie_value(web_payload, "kuaishou.ad.esp_ph")
            cookie_str = _extract_dsp_web_cookie(web_payload)
            if (
                pool_item.status == "error"
                and is_auth_expired_error_text(pool_item.last_error)
            ):
                dsp_auth_expired = True
                errors.append(
                    f"{AUTH_EXPIRED_TAG} 磁力金牛网页后台账号「{pool_item.label}」登录已过期，请重新扫码"
                )
                continue
            if not esp_ph or not cookie_str:
                dsp_auth_expired = True
                err_msg = f"{AUTH_EXPIRED_TAG} 磁力金牛网页后台账号「{pool_item.label}」缺少有效登录凭据，请重新扫码"
                errors.append(err_msg)
                mark_pool_item_status(db, pool_item, status="error", error=err_msg)
                handle_account_expired(
                    db,
                    account_kind="kuaishou_dsp_web",
                    account_id=pool_item.id,
                    label=pool_item.label,
                    error_msg=err_msg,
                    brand_id=(pool_item.meta or {}).get("brand_id"),
                )
                continue

            try:
                esp_headers: dict[str, str] = {
                    "Cookie": cookie_str,
                    "Content-Type": "application/json",
                    "Origin": "https://niu.e.kuaishou.com",
                    "Referer": "https://niu.e.kuaishou.com/",
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                }
                mat_adv_id = str(getattr(material, "advertiser_id", "") or "").strip()
                if mat_adv_id:
                    esp_headers["account-id"] = mat_adv_id

                esp_url = f"{ESP_WEB_ADD_TAG_URL}?kuaishou.ad.esp_ph={esp_ph}"
                esp_payload = {
                    "photoIds": [material.photo_id],
                    "photoTags": [PACKAGED_TAG],
                }
                resp_esp = client.post(
                    esp_url,
                    headers=esp_headers,
                    json=esp_payload,
                )
                body_esp: dict[str, Any] = {}
                if resp_esp.status_code < 400:
                    try:
                        parsed_esp = resp_esp.json()
                        if isinstance(parsed_esp, dict):
                            body_esp = parsed_esp
                    except Exception:
                        body_esp = {}

                if is_web_auth_expired(resp_esp.status_code, body_esp, resp_esp.text):
                    dsp_auth_expired = True
                    err_msg = f"{AUTH_EXPIRED_TAG} 磁力金牛网页登录态已过期，请重新扫码"
                    errors.append(f"金牛账号「{pool_item.label}」: {err_msg}")
                    mark_pool_item_status(db, pool_item, status="error", error=err_msg)
                    handle_account_expired(
                        db,
                        account_kind="kuaishou_dsp_web",
                        account_id=pool_item.id,
                        label=pool_item.label,
                        error_msg=err_msg,
                        brand_id=(pool_item.meta or {}).get("brand_id"),
                    )
                    continue

                if resp_esp.status_code < 400:
                    if body_esp.get("result") == 209 and isinstance(
                        body_esp.get("accountInfos"), list
                    ):
                        account_infos = [
                            info
                            for info in body_esp["accountInfos"]
                            if isinstance(info, dict) and info.get("accountId")
                        ]
                        if account_infos:
                            chosen_aid = str(account_infos[0]["accountId"])
                            if mat_adv_id and any(
                                str(info.get("accountId")) == mat_adv_id
                                for info in account_infos
                            ):
                                chosen_aid = mat_adv_id
                            esp_headers["account-id"] = chosen_aid
                            resp_esp = client.post(
                                esp_url,
                                headers=esp_headers,
                                json=esp_payload,
                            )
                            if resp_esp.status_code < 400:
                                body_esp = resp_esp.json()
                    data_esp = (
                        body_esp.get("data")
                        if isinstance(body_esp.get("data"), dict)
                        else {}
                    )
                    success_cnt = int(data_esp.get("successCount", 1))
                    failed_cnt = int(data_esp.get("failedCount", 0))
                    if body_esp.get("result") == 1 and success_cnt >= 1 and failed_cnt == 0:
                        raw_cookies = web_payload.get("cookies")
                        if isinstance(raw_cookies, list):
                            merged_ck, ck_changed = merge_response_set_cookies(
                                raw_cookies, resp_esp
                            )
                            if ck_changed:
                                pool_item.encrypted_payload = encrypt_json(
                                    {"cookies": merged_ck}
                                )
                        record_dsp_web_managed_advertiser(db, pool_item, mat_adv_id)
                        was_error = pool_item.status != "active"
                        material.photo_tag = _merge_packaged_tag(material.photo_tag)
                        material.rename_status = "success"
                        material.rename_tier_used = "esp_web_add_tag"
                        material.rename_error = None
                        material.renamed_at = utcnow_naive()
                        if was_error:
                            mark_pool_item_status(db, pool_item, status="active", error=None)
                        db.commit()
                        db.refresh(material)
                        if was_error:
                            handle_account_recovered(
                                db,
                                account_kind="kuaishou_dsp_web",
                                account_id=pool_item.id,
                                label=pool_item.label,
                                brand_id=(pool_item.meta or {}).get("brand_id"),
                            )
                        return True, material

                    if body_esp.get("result") == 1:
                        errors.append(
                            f"金牛账号「{pool_item.label}」无权操作此素材(成功{success_cnt}/失败{failed_cnt})"
                        )
                    else:
                        err_msg = str(
                            body_esp.get("message")
                            or body_esp.get("msg")
                            or body_esp.get("error_msg")
                            or "失败"
                        )
                        errors.append(f"金牛账号「{pool_item.label}」: {err_msg}")
                else:
                    err_msg = f"HTTP {resp_esp.status_code}"
                    errors.append(f"金牛账号「{pool_item.label}」({err_msg})")
            except Exception as exc:
                errors.append(f"金牛账号「{pool_item.label}」: {exc}")

        # 1: Official DSP photo_tag update (never pass photo_name)
        access_token: str | None = None
        try:
            access_token, token_adv = get_valid_access_token_for_brand(
                db,
                brand_id=getattr(material, "brand_id", None),
                advertiser_id=adv_id,
                http_client=client,
            )
            if not adv_id and token_adv:
                adv_id = token_adv
                material.advertiser_id = adv_id
        except Exception as exc:
            errors.append(f"开放平台授权: {exc}")

        if access_token and adv_id:
            dsp_headers = {
                "Access-Token": access_token,
                "Content-Type": "application/json",
            }
            adv_val = _coerce_adv_id(adv_id)

            try:
                resp1 = client.post(
                    DSP_VIDEO_UPDATE_URL,
                    headers=dsp_headers,
                    json={
                        "advertiser_id": adv_val,
                        "photo_ids": [material.photo_id],
                        "photo_tag": [PACKAGED_TAG],
                    },
                )
                if resp1.status_code < 400:
                    body1 = resp1.json()
                    if body1.get("code") == 0:
                        material.photo_tag = [PACKAGED_TAG]
                        material.rename_status = "success"
                        material.rename_tier_used = "tier1_photo_tag"
                        material.rename_error = None
                        material.renamed_at = utcnow_naive()
                        db.commit()
                        db.refresh(material)
                        return True, material
                    errors.append(
                        f"官方打标接口(code={body1.get('code')}): {body1.get('message', '失败')}"
                    )
                else:
                    errors.append(f"官方打标接口(HTTP {resp1.status_code})")
            except Exception as exc:
                errors.append(f"官方打标接口: {exc}")
        elif access_token and not adv_id:
            errors.append("官方打标接口: 缺少 advertiser_id")

        # 2: Legacy DSP Web Cookie Fallback (endpoint items or legacy ExternalCredential)
        web_candidates: list[tuple[Any, dict[str, Any]]] = []
        for p_item in candidate_pool_items:
            p_payload = decrypt_pool_item_payload(p_item)
            if p_payload.get("endpoint"):
                web_candidates.append((p_item, p_payload))
        if not candidate_pool_items:
            legacy_payload, _ = get_decrypted_credential(db, "kuaishou_dsp_web")
            if legacy_payload:
                web_candidates.append((None, legacy_payload))

        tried_cookie = False
        for pool_item, web_payload in web_candidates:
            cookie_str = _extract_dsp_web_cookie(web_payload)
            if not cookie_str:
                continue
            tried_cookie = True
            web_url = str(web_payload.get("endpoint") or DSP_WEB_TAG_URL).strip()
            esp_ph = _extract_cookie_value(web_payload, "kuaishou.ad.esp_ph")
            if web_url == ESP_WEB_ADD_TAG_URL and not esp_ph:
                errors.append(
                    "磁力金牛网页后台账号缺少 niu.e.kuaishou.com 登录态，请在系统配置重新扫码"
                )
                continue
            try:
                resp2 = client.post(
                    web_url,
                    headers={
                        "Cookie": cookie_str,
                        "Content-Type": "application/json",
                        "Referer": "https://ad.e.kuaishou.com/",
                    },
                    json={
                        "advertiserId": adv_id,
                        "photoId": material.photo_id,
                        "photoTag": [PACKAGED_TAG],
                    },
                )
                if resp2.status_code < 400:
                    body2 = resp2.json()
                    ok2 = (
                        body2.get("code") == 0
                        or body2.get("result") == 1
                        or body2.get("success") is True
                    )
                    if ok2:
                        material.photo_tag = [PACKAGED_TAG]
                        material.rename_status = "success"
                        material.rename_tier_used = "tier2_web_cookie"
                        material.rename_error = None
                        material.renamed_at = utcnow_naive()
                        if pool_item is not None and pool_item.status != "active":
                            mark_pool_item_status(db, pool_item, status="active", error=None)
                        db.commit()
                        db.refresh(material)
                        return True, material
                    err_msg = str(body2.get("message") or body2.get("error_msg") or "失败")
                    errors.append(f"金牛网页后台: {err_msg}")
                    if pool_item is not None and not esp_ph:
                        errors.append(
                            "磁力金牛网页后台账号缺少 niu.e.kuaishou.com 登录态，请在系统配置重新扫码"
                        )
                else:
                    err_msg = f"HTTP {resp2.status_code}"
                    errors.append(f"金牛网页后台({err_msg})")
                    if pool_item is not None and resp2.status_code in (401, 403):
                        mark_pool_item_status(db, pool_item, status="error", error=err_msg)
            except Exception as exc:
                errors.append(f"金牛网页后台: {exc}")
        if not tried_cookie:
            errors.append("金牛网页后台账号尚未配置")

    finally:
        if own_client:
            client.close()

    sanitized_err = str(sanitize_payload(" | ".join(errors)))
    if dsp_auth_expired and AUTH_EXPIRED_TAG not in sanitized_err:
        sanitized_err = f"{AUTH_EXPIRED_TAG} {sanitized_err}"
    material.rename_status = "failed"
    material.rename_error = sanitized_err[:2000]
    db.commit()
    db.refresh(material)
    return False, material


rename_material_with_fallback = tag_material_with_fallback
