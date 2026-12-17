from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.database import get_active
from app.models.base import utcnow_naive
from app.models.packaging import (
    CommentReplyItem,
    CommentReplyTask,
    Material,
    PackagingOrder,
)
from app.models.system import CredentialPoolItem, KuaishouOAuthAccount, SystemConfig
from app.services.credential_pool import (
    decrypt_pool_item_payload,
    get_active_pool_items,
    mark_pool_item_status,
)
from app.services.kuaishou_oauth import get_valid_access_token_for_brand
from app.services.kuaishou_rename import (
    _coerce_adv_id,
    _extract_cookie_value,
    _extract_dsp_web_cookie,
    resolve_advertiser_id,
)

logger = logging.getLogger(__name__)


class EspRateLimitError(RuntimeError):
    """Raised when Kuaishou ESP OpenAPI triggers rate limiting (e.g. code=400001)."""


def _is_esp_rate_limit_response(code: Any, message: Any) -> bool:
    if str(code or "").strip() == "400001":
        return True
    msg = str(message or "").lower()
    return any(kw in msg for kw in ("限流", "rate limit", "频繁", "too many"))


class _GlobalIntervalLimiter:
    """Thread-safe process-wide interval & cooldown limiter for external APIs."""

    def __init__(self, min_interval_sec: float) -> None:
        self._min_interval = max(0.0, float(min_interval_sec))
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def acquire(self, *, skip: bool = False) -> None:
        if skip:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                wait_sec = self._next_allowed - now
                if wait_sec <= 0:
                    self._next_allowed = now + self._min_interval
                    return
            time.sleep(min(wait_sec, 10.0))

    def trigger_cooldown(self, seconds: float = 8.0) -> None:
        with self._lock:
            target = time.monotonic() + max(0.0, float(seconds))
            if target > self._next_allowed:
                self._next_allowed = target


_COMMENT_LIST_LIMITER = _GlobalIntervalLimiter(0.85)
_COMMENT_REPLY_LIMITER = _GlobalIntervalLimiter(0.6)

OPENAPI_COMMENT_LIST_URL = "https://ad.e.kuaishou.com/rest/openapi/gw/esp/promotion/mapi/comment/list"
OPENAPI_COMMENT_REPLY_URL = "https://ad.e.kuaishou.com/rest/openapi/gw/esp/promotion/mapi/comment/reply"
OPENAPI_COMMENT_REPLY_BATCH_SIZE = 20

SYS_KEY_ESP_COMMENT_LIST_URL = "kuaishou_esp_web_comment_list_url"
SYS_KEY_ESP_COMMENT_REPLY_URL = "kuaishou_esp_web_comment_reply_url"
SYS_KEY_COMMENT_CHANNEL_PREF = "kuaishou_comment_reply_channel"
SYS_KEY_HOT_COMMENT_ADVS = "kuaishou_hot_comment_advs"

_HOT_ADV_LOCK = threading.Lock()
_LAST_MATCHED_ADV_BY_ACCOUNT: dict[int, str] = {}


def _load_persisted_hot_advs(db: Session, oauth_account_id: int | None) -> list[str]:
    if oauth_account_id is None:
        return []
    try:
        row = db.scalar(select(SystemConfig).where(SystemConfig.key == SYS_KEY_HOT_COMMENT_ADVS))
        if row is None or not isinstance(row.value, dict):
            return []
        raw_list = row.value.get(str(oauth_account_id))
        if not isinstance(raw_list, list):
            return []
        return [str(x).strip() for x in raw_list if str(x).strip()]
    except Exception:
        return []


def _record_hot_comment_adv(
    db: Session,
    oauth_account_id: int | None,
    adv: str,
) -> None:
    clean_adv = str(adv or "").strip()
    if oauth_account_id is None or not clean_adv:
        return
    with _HOT_ADV_LOCK:
        _LAST_MATCHED_ADV_BY_ACCOUNT[oauth_account_id] = clean_adv
    try:
        row = db.scalar(select(SystemConfig).where(SystemConfig.key == SYS_KEY_HOT_COMMENT_ADVS))
        data = dict(row.value) if (row is not None and isinstance(row.value, dict)) else {}
        key = str(oauth_account_id)
        existing = [str(x).strip() for x in (data.get(key) or []) if str(x).strip()]
        updated = [clean_adv] + [x for x in existing if x != clean_adv]
        data[key] = updated[:10]
        if row is None:
            db.add(SystemConfig(key=SYS_KEY_HOT_COMMENT_ADVS, value=data, description="Hot comment advertiser_ids"))
        else:
            row.value = data
            row.updated_at = utcnow_naive()
        db.flush()
    except Exception:
        pass

PREFIX_NUM_PATTERN = re.compile(r"^\s*\d+[.、)）]\s*")
PUNCT_SPACE_PATTERN = re.compile(r"[\s\u3000,.!?;:，。！？；：、\"'“”‘’（）()【】\[\]]+")

COMMENT_POLL_INTERVALS_MINUTES: tuple[int, ...] = (10, 10, 20, 20, 60, 60, 60)
ORDER_FALLBACK_COMPLETE_HOURS = 4

_REPLY_JOB_LOCK = threading.Lock()


def normalize_comment_text(text: str) -> str:
    cleaned = PREFIX_NUM_PATTERN.sub("", (text or "").strip())
    return PUNCT_SPACE_PATTERN.sub("", cleaned).lower()


def _get_sys_config_str(db: Session, key: str, default: str = "") -> str:
    row = db.scalar(select(SystemConfig).where(SystemConfig.key == key))
    if row is not None and row.value is not None:
        return str(row.value).strip()
    return default


def _build_esp_headers(cookie_str: str, advertiser_id: str | None) -> dict[str, str]:
    headers: dict[str, str] = {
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
    adv = str(advertiser_id or "").strip()
    if adv:
        headers["account-id"] = adv
    return headers


def _post_esp_with_209_retry(
    client: httpx.Client,
    url: str,
    *,
    cookie_str: str,
    advertiser_id: str | None,
    payload: dict[str, Any],
) -> httpx.Response:
    headers = _build_esp_headers(cookie_str, advertiser_id)
    resp = client.post(url, headers=headers, json=payload)
    if resp.status_code < 400:
        try:
            body = resp.json()
        except Exception:
            return resp
        if body.get("result") == 209 and isinstance(body.get("accountInfos"), list):
            infos = [
                info
                for info in body["accountInfos"]
                if isinstance(info, dict) and info.get("accountId")
            ]
            if infos:
                chosen = str(infos[0]["accountId"])
                adv = str(advertiser_id or "").strip()
                if adv and any(str(i.get("accountId")) == adv for i in infos):
                    chosen = adv
                headers["account-id"] = chosen
                resp = client.post(url, headers=headers, json=payload)
    return resp


def _is_platform_comment_hidden(raw: dict[str, Any]) -> tuple[bool, str | None]:
    shield = raw.get("shield_status")
    if shield is None:
        shield = raw.get("shieldStatus")
    shield_type = raw.get("shield_type")
    if shield_type is None:
        shield_type = raw.get("shieldType")
    c_status = raw.get("comment_status")
    if c_status is None:
        c_status = raw.get("commentStatus")
    if c_status is None:
        c_status = raw.get("status")
    hidden_flag = (
        raw.get("is_hidden")
        or raw.get("isHidden")
        or raw.get("hidden")
        or raw.get("is_comment_forbid")
        or raw.get("is_root_comment_forbid")
    )

    raw_label_parts: list[str] = []
    if shield is not None:
        raw_label_parts.append(f"shield={shield}")
    if shield_type is not None:
        raw_label_parts.append(f"shield_type={shield_type}")
    if c_status is not None:
        raw_label_parts.append(f"status={c_status}")
    raw_label = ",".join(raw_label_parts) if raw_label_parts else None

    if hidden_flag is True:
        return True, raw_label or "forbid=true"
    if shield_type is not None:
        try:
            if int(shield_type) != 0:
                return True, raw_label
        except Exception:
            pass
    if shield is not None:
        try:
            # In ESP comment/list, shield_status=1 means normal/unshielded; 2/3 means shielded/hidden
            if int(shield) in (2, 3):
                return True, raw_label
        except Exception:
            if str(shield).strip().lower() in ("true", "hidden", "shielded"):
                return True, raw_label
    if c_status is not None:
        s_str = str(c_status).strip().lower()
        if s_str in ("2", "3", "4", "hidden", "shielded", "deleted", "rejected", "audit_fail"):
            return True, raw_label
    return False, raw_label


def _normalize_comment_row(raw: dict[str, Any], default_photo_id: str) -> dict[str, Any] | None:
    cid = (
        raw.get("comment_id")
        or raw.get("commentId")
        or raw.get("id")
    )
    content = raw.get("comment_content") or raw.get("content") or raw.get("text") or ""
    if cid is None or not str(content).strip():
        return None
    is_hidden, raw_status = _is_platform_comment_hidden(raw)
    return {
        "comment_id": str(cid),
        "content": str(content),
        "user_id": str(
            raw.get("reply_to_user_id")
            or raw.get("comment_author_id")
            or raw.get("comment_user_id")
            or raw.get("user_id")
            or raw.get("userId")
            or ""
        )
        or None,
        "photo_id": str(raw.get("photo_id") or raw.get("photoId") or default_photo_id),
        "photo_author_id": str(
            raw.get("photo_author_id")
            or raw.get("photoAuthorId")
            or raw.get("author_id")
            or raw.get("authorId")
            or ""
        )
        or None,
        "is_hidden": is_hidden,
        "raw_status": raw_status,
    }


def _extract_comment_list_items(body: dict[str, Any]) -> list[dict[str, Any]]:
    data = body.get("data")
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in (
            "comment_detail_view_list",
            "list",
            "comments",
            "commentList",
            "details",
            "rows",
            "items",
        ):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    for key in ("list", "comments", "commentList", "items"):
        val = body.get(key)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
    return []


def _fetch_comments_via_esp_web(
    db: Session,
    *,
    photo_id: str,
    advertiser_id: str | None,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    list_url = _get_sys_config_str(db, SYS_KEY_ESP_COMMENT_LIST_URL)
    if not list_url:
        raise RuntimeError("尚未配置磁力金牛网页后台评论查询接口地址")

    pool_items = get_active_pool_items(db, "kuaishou_dsp_web")
    if not pool_items:
        raise RuntimeError("未配置可用的磁力金牛网页后台 Cookie")

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    errors: list[str] = []
    try:
        for item in pool_items:
            payload = decrypt_pool_item_payload(item)
            cookie_str = _extract_dsp_web_cookie(payload)
            esp_ph = _extract_cookie_value(payload, "kuaishou.ad.esp_ph")
            if not cookie_str:
                continue
            target_url = (
                f"{list_url}?kuaishou.ad.esp_ph={esp_ph}"
                if esp_ph and "esp_ph=" not in list_url
                else list_url
            )
            req_json: dict[str, Any] = {
                "photoId": str(photo_id),
                "photo_id": str(photo_id),
                "pageNum": 1,
                "pageSize": 100,
            }
            if advertiser_id:
                req_json["advertiserId"] = _coerce_adv_id(advertiser_id)
                req_json["advertiser_id"] = _coerce_adv_id(advertiser_id)
            try:
                resp = _post_esp_with_209_retry(
                    client,
                    target_url,
                    cookie_str=cookie_str,
                    advertiser_id=advertiser_id,
                    payload=req_json,
                )
                if resp.status_code in (401, 403):
                    mark_pool_item_status(db, item, status="error", error=f"HTTP {resp.status_code}")
                    errors.append(f"HTTP {resp.status_code}")
                    continue
                if resp.status_code >= 400:
                    errors.append(f"HTTP {resp.status_code}")
                    continue
                body = resp.json()
                result_code = body.get("result")
                api_code = body.get("code")
                if (result_code is not None and result_code != 1) or (
                    api_code is not None and api_code != 0
                ):
                    msg = str(
                        body.get("message") or body.get("msg") or body.get("error_msg") or "查询失败"
                    )
                    errors.append(msg)
                    continue
                raw_rows = _extract_comment_list_items(body)
                out: list[dict[str, Any]] = []
                for row in raw_rows:
                    norm = _normalize_comment_row(row, photo_id)
                    if norm is not None:
                        out.append(norm)
                return out
            except Exception as exc:
                errors.append(str(exc))
    finally:
        if own_client:
            client.close()

    raise RuntimeError("; ".join(errors) or "磁力金牛网页后台查评失败")


def _resolve_sibling_advertiser_ids(
    db: Session,
    *,
    primary_adv: str,
    brand_id: int | None,
    oauth_account_id: int | None = None,
) -> list[str]:
    """Return sibling advertiser_ids under the same OAuth account, prioritizing hot & distinctive ones."""
    accounts: list[KuaishouOAuthAccount] = []
    if oauth_account_id is not None:
        acc = get_active(db, KuaishouOAuthAccount, oauth_account_id)
        if acc is not None:
            accounts.append(acc)

    if not accounts:
        stmt = select(KuaishouOAuthAccount).where(KuaishouOAuthAccount.status != "disabled")
        if brand_id is not None:
            stmt = stmt.where(KuaishouOAuthAccount.brand_id == brand_id)
        all_accs = list(db.scalars(stmt.order_by(KuaishouOAuthAccount.id.asc())).all())
        for acc in all_accs:
            advs = [
                str(a.get("advertiser_id") if isinstance(a, dict) else a).strip()
                for a in (acc.advertiser_ids or [])
            ]
            if primary_adv and primary_adv in advs:
                accounts = [acc]
                break
        if not accounts:
            accounts = all_accs

    raw_siblings: list[str] = []
    seen: set[str] = {primary_adv} if primary_adv else set()
    profile_names: dict[str, str] = {}
    name_counts: dict[str, int] = {}
    for acc in accounts:
        profs = acc.advertiser_profiles if isinstance(acc.advertiser_profiles, dict) else {}
        for a in acc.advertiser_ids or []:
            aid = str(a.get("advertiser_id") if isinstance(a, dict) else a).strip()
            if not aid:
                continue
            prof = profs.get(aid) if isinstance(profs.get(aid), dict) else {}
            nm = str(
                prof.get("advertiser_name") or prof.get("name") or prof.get("user_name") or ""
            ).strip()
            if nm:
                profile_names[aid] = nm
                name_counts[nm] = name_counts.get(nm, 0) + 1
            if aid not in seen:
                seen.add(aid)
                raw_siblings.append(aid)

    if len(raw_siblings) <= 1:
        return raw_siblings

    # Prioritize sibling advertisers that have already succeeded in reply tasks or landed orders
    freq_rows = db.execute(
        select(CommentReplyTask.advertiser_id, func.count(CommentReplyTask.id))
        .outerjoin(PackagingOrder, CommentReplyTask.order_id == PackagingOrder.id)
        .where(
            CommentReplyTask.advertiser_id.in_(raw_siblings),
            (CommentReplyTask.replied_count > 0) | (PackagingOrder.order_end_num > 0),
        )
        .group_by(CommentReplyTask.advertiser_id)
    ).all()
    freq_map = {str(r[0]): int(r[1]) for r in freq_rows if r[0]}

    hot_mem: str | None = None
    persisted_hot: list[str] = []
    target_acc_id = oauth_account_id if oauth_account_id is not None else (accounts[0].id if accounts else None)
    if target_acc_id is not None:
        with _HOT_ADV_LOCK:
            hot_mem = _LAST_MATCHED_ADV_BY_ACCOUNT.get(target_acc_id)
        persisted_hot = _load_persisted_hot_advs(db, target_acc_id)
    hot_rank_map = {aid: idx + 1 for idx, aid in enumerate(persisted_hot)}
    if hot_mem:
        hot_rank_map[hot_mem] = 0

    def _sort_key(aid: str) -> tuple[int, int, int]:
        hot_tier = hot_rank_map.get(aid, 99)
        hits = -freq_map.get(aid, 0)
        nm = profile_names.get(aid, "")
        if not nm:
            name_tier = 2
        elif name_counts.get(nm, 0) == 1:
            name_tier = 0
        else:
            name_tier = 1
        return (hot_tier, hits, name_tier)

    raw_siblings.sort(key=_sort_key)
    return raw_siblings


def _query_openapi_comments_for_adv(
    client: httpx.Client,
    *,
    access_token: str,
    adv: str,
    photo_id: str,
    begin_ms: int,
    now_ms: int,
    http_client: httpx.Client | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    for page_num in range(1, 6):
        body: dict[str, Any] = {}
        for attempt in range(3):
            _COMMENT_LIST_LIMITER.acquire(skip=(http_client is not None))
            resp = client.post(
                OPENAPI_COMMENT_LIST_URL,
                headers={"Access-Token": access_token, "Content-Type": "application/json"},
                json={
                    "advertiser_id": _coerce_adv_id(adv),
                    "photo_id": str(photo_id),
                    "begin_time": begin_ms,
                    "end_time": now_ms,
                    "comment_level": 0,
                    "reply_status": 0,
                    "shield_status": 0,
                    "sort_type": 0,
                    "page_num": page_num,
                    "page_size": 100,
                },
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"官方查评接口 HTTP {resp.status_code}")
            body = resp.json()
            if _is_esp_rate_limit_response(body.get("code"), body.get("message")):
                _COMMENT_LIST_LIMITER.trigger_cooldown(8.0)
                if attempt < 2 and http_client is None:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise EspRateLimitError(
                    f"官方查评接口(code={body.get('code')}): {body.get('message', '单接口维度限流')}"
                )
            break
        if body.get("code") != 0:
            raise RuntimeError(
                f"官方查评接口(code={body.get('code')}): {body.get('message', '失败')}"
            )
        raw_rows = _extract_comment_list_items(body)
        for row in raw_rows:
            norm = _normalize_comment_row(row, photo_id)
            if norm is not None and norm["comment_id"] not in seen_cids:
                seen_cids.add(norm["comment_id"])
                out.append(norm)
        data = body.get("data")
        total_count = 0
        if isinstance(data, dict) and data.get("total_count") is not None:
            try:
                total_count = int(data["total_count"])
            except Exception:
                total_count = 0
        if not raw_rows or total_count <= len(seen_cids):
            break
    return out


def _fetch_comments_via_openapi_with_adv(
    db: Session,
    *,
    photo_id: str,
    advertiser_id: str | None,
    brand_id: int | None,
    oauth_account_id: int | None = None,
    scan_siblings: bool = True,
    max_siblings: int | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], str]:
    adv = str(advertiser_id or "").strip() or resolve_advertiser_id(db, None)
    if not adv:
        raise RuntimeError("缺少 advertiser_id，无法调用官方评论查询接口")

    access_token, auth_acc = get_valid_access_token_for_brand(
        db, brand_id=brand_id, advertiser_id=adv, http_client=http_client
    )
    resolved_account_id = oauth_account_id or (
        auth_acc.id if hasattr(auth_acc, "id") else None
    )

    now_ms = int(time.time() * 1000)
    begin_ms = now_ms - (7 * 86400 * 1000 - 60_000)

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        out = _query_openapi_comments_for_adv(
            client,
            access_token=access_token,
            adv=adv,
            photo_id=photo_id,
            begin_ms=begin_ms,
            now_ms=now_ms,
            http_client=http_client,
        )
        if out or not scan_siblings:
            if out and resolved_account_id is not None:
                _record_hot_comment_adv(db, resolved_account_id, adv)
            return out, adv

        siblings = _resolve_sibling_advertiser_ids(
            db,
            primary_adv=adv,
            brand_id=brand_id,
            oauth_account_id=resolved_account_id,
        )
        scan_list = (
            siblings[:max_siblings]
            if (max_siblings is not None and max_siblings > 0)
            else siblings
        )
        for sib_adv in scan_list:
            try:
                sib_token, sib_acc = get_valid_access_token_for_brand(
                    db, brand_id=brand_id, advertiser_id=sib_adv, http_client=http_client
                )
            except Exception:
                sib_token, sib_acc = access_token, auth_acc
            try:
                sib_out = _query_openapi_comments_for_adv(
                    client,
                    access_token=sib_token,
                    adv=sib_adv,
                    photo_id=photo_id,
                    begin_ms=begin_ms,
                    now_ms=now_ms,
                    http_client=http_client,
                )
                if sib_out:
                    acc_id_to_cache = (
                        sib_acc.id if hasattr(sib_acc, "id") else resolved_account_id
                    )
                    if acc_id_to_cache is not None:
                        _record_hot_comment_adv(db, acc_id_to_cache, sib_adv)
                    logger.info(
                        "Photo %s comments matched via sibling advertiser_id=%s (was %s)",
                        photo_id,
                        sib_adv,
                        adv,
                    )
                    return sib_out, sib_adv
            except EspRateLimitError:
                raise
            except Exception as exc:
                logger.debug(
                    "Sibling advertiser %s comment lookup failed for photo %s: %s",
                    sib_adv,
                    photo_id,
                    exc,
                )
        return out, adv
    finally:
        if own_client:
            client.close()


def _fetch_comments_via_openapi(
    db: Session,
    *,
    photo_id: str,
    advertiser_id: str | None,
    brand_id: int | None,
    http_client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    out, _ = _fetch_comments_via_openapi_with_adv(
        db,
        photo_id=photo_id,
        advertiser_id=advertiser_id,
        brand_id=brand_id,
        http_client=http_client,
    )
    return out


def fetch_photo_comments(
    db: Session,
    *,
    photo_id: str,
    advertiser_id: str | None,
    brand_id: int | None = None,
    channel_preference: str | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], str]:
    comments, channel, _ = _fetch_photo_comments_core(
        db,
        photo_id=photo_id,
        advertiser_id=advertiser_id,
        brand_id=brand_id,
        channel_preference=channel_preference,
        http_client=http_client,
    )
    return comments, channel


_ORIGINAL_FETCH_PHOTO_COMMENTS = fetch_photo_comments


def _fetch_photo_comments_core(
    db: Session,
    *,
    photo_id: str,
    advertiser_id: str | None,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    channel_preference: str | None = None,
    scan_siblings: bool = True,
    max_siblings: int | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], str, str | None]:
    pref = channel_preference or _get_sys_config_str(db, SYS_KEY_COMMENT_CHANNEL_PREF, "openapi")
    order = ["esp_web", "openapi"] if pref != "openapi" else ["openapi", "esp_web"]
    errors: list[str] = []
    for ch in order:
        try:
            if ch == "esp_web":
                return (
                    _fetch_comments_via_esp_web(
                        db, photo_id=photo_id, advertiser_id=advertiser_id, http_client=http_client
                    ),
                    "esp_web",
                    advertiser_id,
                )
            comments, matched_adv = _fetch_comments_via_openapi_with_adv(
                db,
                photo_id=photo_id,
                advertiser_id=advertiser_id,
                brand_id=brand_id,
                oauth_account_id=oauth_account_id,
                scan_siblings=scan_siblings,
                max_siblings=max_siblings,
                http_client=http_client,
            )
            return comments, "openapi", matched_adv
        except EspRateLimitError:
            raise
        except Exception as exc:
            errors.append(f"{ch}: {exc}")
    raise RuntimeError(" | ".join(errors))


def fetch_photo_comments_with_advertiser(
    db: Session,
    *,
    photo_id: str,
    advertiser_id: str | None,
    brand_id: int | None = None,
    oauth_account_id: int | None = None,
    channel_preference: str | None = None,
    scan_siblings: bool = True,
    max_siblings: int | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], str, str | None]:
    if fetch_photo_comments is not _ORIGINAL_FETCH_PHOTO_COMMENTS:
        comments, ch = fetch_photo_comments(
            db,
            photo_id=photo_id,
            advertiser_id=advertiser_id,
            brand_id=brand_id,
            channel_preference=channel_preference,
            http_client=http_client,
        )
        return comments, ch, advertiser_id
    return _fetch_photo_comments_core(
        db,
        photo_id=photo_id,
        advertiser_id=advertiser_id,
        brand_id=brand_id,
        oauth_account_id=oauth_account_id,
        channel_preference=channel_preference,
        scan_siblings=scan_siblings,
        max_siblings=max_siblings,
        http_client=http_client,
    )


def _is_hidden_error_message(msg: str) -> bool:
    lowered = (msg or "").lower()
    if "accountid=" in lowered and "不存在" in (msg or ""):
        return False
    return any(
        kw in lowered
        for kw in ("隐藏", "屏蔽", "删除", "不存在", "hidden", "shield", "deleted", "not found")
    )


def _build_openapi_reply_entry(
    *,
    photo_id: str,
    comment_id: str,
    reply_to_user_id: str | None,
    photo_author_id: str | None,
    reply_content: str,
) -> dict[str, Any]:
    reply_entry: dict[str, Any] = {
        "reply_to_comment_id": int(comment_id) if str(comment_id).isdigit() else comment_id,
        "photo_id": str(photo_id),
        "reply_content": reply_content,
    }
    if photo_author_id and str(photo_author_id).isdigit():
        reply_entry["photo_author_id"] = int(photo_author_id)
        reply_entry["reply_from_user_id"] = int(photo_author_id)
    if reply_to_user_id and str(reply_to_user_id).isdigit():
        reply_entry["reply_to_user_id"] = int(reply_to_user_id)
    return reply_entry


def send_photo_comment_reply(
    db: Session,
    *,
    photo_id: str,
    advertiser_id: str | None,
    brand_id: int | None = None,
    comment_id: str,
    reply_to_user_id: str | None,
    photo_author_id: str | None,
    reply_content: str,
    channel: str = "esp_web",
    http_client: httpx.Client | None = None,
) -> tuple[bool, str | None, bool]:
    """Return (ok, error_message, is_confirmed_hidden)."""
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        if channel == "esp_web":
            reply_url = _get_sys_config_str(db, SYS_KEY_ESP_COMMENT_REPLY_URL)
            if not reply_url:
                return False, "尚未配置磁力金牛网页后台评论回复接口地址", False
            pool_items = get_active_pool_items(db, "kuaishou_dsp_web")
            if not pool_items:
                return False, "未配置可用的磁力金牛网页后台 Cookie", False
            last_err = "回复失败"
            for item in pool_items:
                payload = decrypt_pool_item_payload(item)
                cookie_str = _extract_dsp_web_cookie(payload)
                esp_ph = _extract_cookie_value(payload, "kuaishou.ad.esp_ph")
                if not cookie_str:
                    continue
                target_url = (
                    f"{reply_url}?kuaishou.ad.esp_ph={esp_ph}"
                    if esp_ph and "esp_ph=" not in reply_url
                    else reply_url
                )
                req_json: dict[str, Any] = {
                    "photoId": str(photo_id),
                    "photo_id": str(photo_id),
                    "commentId": comment_id,
                    "replyToCommentId": comment_id,
                    "replyContent": reply_content,
                    "content": reply_content,
                }
                if reply_to_user_id:
                    req_json["replyToUserId"] = reply_to_user_id
                if photo_author_id:
                    req_json["photoAuthorId"] = photo_author_id
                if advertiser_id:
                    req_json["advertiserId"] = _coerce_adv_id(advertiser_id)
                resp = _post_esp_with_209_retry(
                    client,
                    target_url,
                    cookie_str=cookie_str,
                    advertiser_id=advertiser_id,
                    payload=req_json,
                )
                if resp.status_code >= 400:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                body = resp.json()
                rc = body.get("result")
                ac = body.get("code")
                if (rc is None or rc == 1) and (ac is None or ac == 0):
                    return True, None, False
                msg = str(body.get("message") or body.get("msg") or body.get("error_msg") or "失败")
                if _is_hidden_error_message(msg):
                    return False, msg, True
                last_err = msg
            return False, last_err, False

        adv = str(advertiser_id or "").strip() or resolve_advertiser_id(db, None)
        if not adv:
            return False, "缺少 advertiser_id", False
        access_token, _ = get_valid_access_token_for_brand(
            db, brand_id=brand_id, advertiser_id=adv, http_client=client
        )
        reply_entry = _build_openapi_reply_entry(
            photo_id=photo_id,
            comment_id=comment_id,
            reply_to_user_id=reply_to_user_id,
            photo_author_id=photo_author_id,
            reply_content=reply_content,
        )

        body: dict[str, Any] = {}
        for attempt in range(3):
            _COMMENT_REPLY_LIMITER.acquire(skip=(http_client is not None))
            resp = client.post(
                OPENAPI_COMMENT_REPLY_URL,
                headers={"Access-Token": access_token, "Content-Type": "application/json"},
                json={
                    "advertiser_id": _coerce_adv_id(adv),
                    "reply_comment_view_list": [reply_entry],
                },
            )
            if resp.status_code >= 400:
                return False, f"官方回复接口 HTTP {resp.status_code}", False
            body = resp.json()
            if _is_esp_rate_limit_response(body.get("code"), body.get("message")):
                _COMMENT_REPLY_LIMITER.trigger_cooldown(8.0)
                if attempt < 2 and http_client is None:
                    time.sleep(2.0 * (attempt + 1))
                    continue
            break
        if body.get("code") == 0:
            data = body.get("data")
            if isinstance(data, dict):
                results = data.get("reply_result_view_list")
                if isinstance(results, list) and results:
                    target_cid = str(comment_id)
                    matched_res = next(
                        (
                            r
                            for r in results
                            if isinstance(r, dict)
                            and str(r.get("reply_to_comment_id") or "") == target_cid
                        ),
                        results[0] if isinstance(results[0], dict) else None,
                    )
                    if isinstance(matched_res, dict):
                        if matched_res.get("reply_result") == 1:
                            return True, None, False
                        if matched_res.get("reply_result") == 2:
                            err_msg = str(
                                data.get("error_msg") or body.get("message") or "官方回复失败"
                            )
                            return False, err_msg, _is_hidden_error_message(err_msg)
                if data.get("error_msg"):
                    err_msg = str(data["error_msg"])
                    return False, err_msg, _is_hidden_error_message(err_msg)
            return True, None, False
        msg = str(body.get("message") or "官方回复接口失败")
        return False, msg, _is_hidden_error_message(msg)
    except Exception as exc:
        return False, str(exc), False
    finally:
        if own_client:
            client.close()


_ORIGINAL_SEND_PHOTO_COMMENT_REPLY = send_photo_comment_reply


def send_photo_comment_replies_batch(
    db: Session,
    *,
    advertiser_id: str | None,
    brand_id: int | None = None,
    entries: list[dict[str, Any]],
    http_client: httpx.Client | None = None,
) -> dict[str, tuple[bool, str | None, bool]]:
    """Batch-send OpenAPI comment replies (max 20/req), returning {comment_id: (ok, err, is_hidden)}."""
    results_map: dict[str, tuple[bool, str | None, bool]] = {}
    if not entries:
        return results_map

    adv = str(advertiser_id or "").strip() or resolve_advertiser_id(db, None)
    if not adv:
        for e in entries:
            results_map[str(e["comment_id"])] = (False, "缺少 advertiser_id", False)
        return results_map

    own_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        access_token, _ = get_valid_access_token_for_brand(
            db, brand_id=brand_id, advertiser_id=adv, http_client=client
        )
        for start in range(0, len(entries), OPENAPI_COMMENT_REPLY_BATCH_SIZE):
            chunk = entries[start : start + OPENAPI_COMMENT_REPLY_BATCH_SIZE]
            view_list = [
                _build_openapi_reply_entry(
                    photo_id=str(e["photo_id"]),
                    comment_id=str(e["comment_id"]),
                    reply_to_user_id=e.get("reply_to_user_id"),
                    photo_author_id=e.get("photo_author_id"),
                    reply_content=str(e["reply_content"]),
                )
                for e in chunk
            ]
            body: dict[str, Any] = {}
            http_err: str | None = None
            rate_limited = False
            for attempt in range(3):
                _COMMENT_REPLY_LIMITER.acquire(skip=(http_client is not None))
                resp = client.post(
                    OPENAPI_COMMENT_REPLY_URL,
                    headers={"Access-Token": access_token, "Content-Type": "application/json"},
                    json={
                        "advertiser_id": _coerce_adv_id(adv),
                        "reply_comment_view_list": view_list,
                    },
                )
                if resp.status_code >= 400:
                    http_err = f"官方回复接口 HTTP {resp.status_code}"
                    break
                body = resp.json()
                if _is_esp_rate_limit_response(body.get("code"), body.get("message")):
                    _COMMENT_REPLY_LIMITER.trigger_cooldown(8.0)
                    rate_limited = True
                    if attempt < 2 and http_client is None:
                        time.sleep(2.0 * (attempt + 1))
                        continue
                    break
                rate_limited = False
                break

            if rate_limited:
                msg = str(body.get("message") or "官方回复接口限流")
                for e in chunk:
                    results_map[str(e["comment_id"])] = (False, msg, False)
                continue

            if http_err is None and body.get("code") == 0:
                data = body.get("data")
                if isinstance(data, dict):
                    res_list = data.get("reply_result_view_list")
                    top_err = str(data.get("error_msg") or body.get("message") or "官方回复失败")
                    if isinstance(res_list, list) and res_list:
                        by_cid = {
                            str(r.get("reply_to_comment_id") or ""): r
                            for r in res_list
                            if isinstance(r, dict)
                        }
                        for e in chunk:
                            cid = str(e["comment_id"])
                            r_obj = by_cid.get(cid)
                            if r_obj is not None:
                                rr = r_obj.get("reply_result")
                                if rr == 1:
                                    results_map[cid] = (True, None, False)
                                elif rr == 2:
                                    results_map[cid] = (
                                        False,
                                        top_err,
                                        _is_hidden_error_message(top_err),
                                    )
                                else:
                                    results_map[cid] = (True, None, False)
                            else:
                                if data.get("error_msg"):
                                    results_map[cid] = (
                                        False,
                                        top_err,
                                        _is_hidden_error_message(top_err),
                                    )
                                else:
                                    results_map[cid] = (True, None, False)
                        continue
                    if data.get("error_msg"):
                        for e in chunk:
                            results_map[str(e["comment_id"])] = (
                                False,
                                top_err,
                                _is_hidden_error_message(top_err),
                            )
                        continue
                for e in chunk:
                    results_map[str(e["comment_id"])] = (True, None, False)
                continue

            # Non-rate-limit batch error: fall back per-item so one bad entry won't fail siblings
            if len(chunk) > 1:
                for e in chunk:
                    cid = str(e["comment_id"])
                    results_map[cid] = send_photo_comment_reply(
                        db,
                        photo_id=str(e["photo_id"]),
                        advertiser_id=adv,
                        brand_id=brand_id,
                        comment_id=cid,
                        reply_to_user_id=e.get("reply_to_user_id"),
                        photo_author_id=e.get("photo_author_id"),
                        reply_content=str(e["reply_content"]),
                        channel="openapi",
                        http_client=client,
                    )
            else:
                e = chunk[0]
                msg = http_err or str(body.get("message") or "官方回复接口失败")
                results_map[str(e["comment_id"])] = (
                    False,
                    msg,
                    False if http_err else _is_hidden_error_message(msg),
                )
        return results_map
    except Exception as exc:
        for e in entries:
            cid = str(e["comment_id"])
            if cid not in results_map:
                results_map[cid] = (False, str(exc), False)
        return results_map
    finally:
        if own_client:
            client.close()


def finalize_packaging_order_completed(
    db: Session,
    order: PackagingOrder,
    *,
    now: datetime | None = None,
    reason: str = "completed",
    notify: bool = True,
    reply_task: CommentReplyTask | None = None,
    commit: bool = False,
) -> bool:
    """Idempotently mark an order completed without overwriting real landed progress."""
    if order.status == "completed" or order.completed_at is not None:
        if order.status != "completed":
            order.status = "completed"
        return False

    ts = now or utcnow_naive()
    order.status = "completed"
    order.completed_at = ts

    mat = db.scalar(select(Material).where(Material.id == order.material_id))
    if mat is not None:
        mat.is_packaged = True
        mat.package_count += 1

    if notify:
        from app.services.notifications import create_in_app_notification

        mat_label = (mat.photo_name if mat and mat.photo_name else order.photo_id) or f"素材#{order.material_id}"
        kind_label = order.goods_display_name or (
            "文评" if (order.packaging_kind or "text_comment") == "text_comment" else order.packaging_kind
        )
        is_comment = (order.packaging_kind or "text_comment") == "text_comment" or bool(
            order.comments_snapshot
        )
        if is_comment:
            total_num = int(order.order_num or len(order.comments_snapshot or []) or 0)
            landed_num = max(0, int(order.order_end_num or 0))
            if reason == "fallback_timeout":
                has_gap = landed_num < total_num or (
                    reply_task is not None
                    and (reply_task.suspected_hidden_count > 0 or reply_task.failed_count > 0)
                )
                level = "warning" if has_gap else "info"
                title = f"文评订单 #{order.id} 已结束（实落 {landed_num}/{total_num}）"
                parts = [f"的文评订单 #{order.id}（{kind_label}）已结束，共查到 {landed_num}/{total_num} 条评论。"]
            else:
                level = "success"
                title = f"文评订单 #{order.id} 已完成（{landed_num}/{total_num}）"
                parts = [f"的文评订单 #{order.id}（{kind_label}）已完成，共查到 {landed_num}/{total_num} 条评论。"]
            if reply_task is not None and reply_task.total_count > 0:
                skipped = reply_task.confirmed_hidden_count + reply_task.suspected_hidden_count
                parts.append(
                    f"预设回复共 {reply_task.total_count} 条：已回复 {reply_task.replied_count}"
                    + (f"、未查到/跳过 {skipped}" if skipped > 0 else "")
                    + (f"、失败 {reply_task.failed_count}" if reply_task.failed_count > 0 else "")
                    + "。"
                )
            content = f"素材「{mat_label}」" + "".join(parts)
        elif (order.packaging_kind or "") == "like":
            total_num = int(order.order_num or 0)
            landed_like = max(
                0,
                min(
                    total_num if total_num > 0 else 10**9,
                    int(order.order_end_num or 0) - int(order.order_start_num or 0),
                ),
            )
            if reason in ("timeout_ended", "fallback_timeout") and landed_like < total_num:
                level = "warning"
                title = f"点赞订单 #{order.id} 已结束（实增 {landed_like}/{total_num}）"
                content = (
                    f"素材「{mat_label}」的点赞订单 #{order.id}（目标 {total_num} 赞）"
                    f"已结束，实际新增 {landed_like} 赞。"
                )
            else:
                level = "success"
                title = f"点赞订单 #{order.id} 已完成（{landed_like}/{total_num}）"
                content = (
                    f"素材「{mat_label}」的点赞订单 #{order.id}（目标 {total_num} 赞）"
                    f"已完成，实际新增 {landed_like} 赞。"
                )
        else:
            total_num = int(order.order_num or 0)
            level = "info"
            title = f"包装订单 #{order.id} 已完成"
            content = (
                f"素材「{mat_label}」的订单 #{order.id}（{kind_label} × {total_num}）已完成。"
            )

        create_in_app_notification(
            db,
            category="packaging_order_completed",
            level=level,
            title=title,
            content=content,
            brand_id=order.brand_id,
            user_id=(
                order.created_by
                if order.created_by is not None
                else (mat.created_by if mat is not None else None)
            ),
            target_path="/materials",
            meta={
                "order_id": order.id,
                "photo_id": order.photo_id,
                "reason": reason,
                "landed_count": order.order_end_num,
                "order_num": order.order_num,
            },
            commit=False,
        )

    if commit:
        db.commit()
    return True


def ensure_comment_poll_task_for_order(
    db: Session,
    order: PackagingOrder,
    *,
    initial_delay_minutes: int | None = None,
    commit: bool = True,
) -> CommentReplyTask | None:
    """Idempotently create a 7-round progressive polling task for any text-comment order."""
    snapshot = order.comments_snapshot or []
    if not snapshot:
        return None

    now = utcnow_naive()
    auto_reply = bool(getattr(order, "auto_reply_enabled", True))
    reply_entries = (
        [
            c
            for c in snapshot
            if isinstance(c, dict) and str(c.get("reply_content") or "").strip()
        ]
        if auto_reply
        else []
    )

    existing = db.scalar(select(CommentReplyTask).where(CommentReplyTask.order_id == order.id))
    if existing is not None:
        changed = False
        if (
            initial_delay_minutes == 0
            and existing.status in ("pending", "polling")
            and existing.poll_attempts == 0
        ):
            existing.next_poll_at = now
            changed = True
        if existing.total_count == 0 and reply_entries:
            existing.total_count = len(reply_entries)
            for c in reply_entries:
                db.add(
                    CommentReplyItem(
                        task_id=existing.id,
                        comment_item_id=c.get("id"),
                        comment_content=str(c.get("content") or ""),
                        reply_content=str(c.get("reply_content") or "").strip(),
                        status="pending",
                    )
                )
            changed = True
        if changed:
            if commit:
                db.commit()
                db.refresh(existing)
            else:
                db.flush()
        return existing

    mat = db.scalar(select(Material).where(Material.id == order.material_id))
    if initial_delay_minutes is not None:
        first_poll_at = now + timedelta(minutes=max(0, int(initial_delay_minutes)))
    else:
        base_time = order.created_at or now
        first_poll_at = base_time + timedelta(minutes=COMMENT_POLL_INTERVALS_MINUTES[0])

    task = CommentReplyTask(
        order_id=order.id,
        material_id=order.material_id,
        photo_id=order.photo_id,
        advertiser_id=mat.advertiser_id if mat else None,
        brand_id=order.brand_id or (mat.brand_id if mat else None),
        status="pending",
        total_count=len(reply_entries),
        max_poll_attempts=len(COMMENT_POLL_INTERVALS_MINUTES),
        poll_interval_minutes=COMMENT_POLL_INTERVALS_MINUTES[0],
        next_poll_at=first_poll_at,
    )
    db.add(task)
    db.flush()

    for c in reply_entries:
        db.add(
            CommentReplyItem(
                task_id=task.id,
                comment_item_id=c.get("id"),
                comment_content=str(c.get("content") or ""),
                reply_content=str(c.get("reply_content") or "").strip(),
                status="pending",
            )
        )
    if commit:
        db.commit()
        db.refresh(task)
    else:
        db.flush()
    return task


def ensure_reply_task_for_completed_order(
    db: Session, order: PackagingOrder
) -> CommentReplyTask | None:
    """Backwards-compatible wrapper to ensure CommentReplyTask for orders with preset replies."""
    if not getattr(order, "auto_reply_enabled", True):
        return db.scalar(select(CommentReplyTask).where(CommentReplyTask.order_id == order.id))

    snapshot = order.comments_snapshot or []
    reply_entries = [
        c
        for c in snapshot
        if isinstance(c, dict) and str(c.get("reply_content") or "").strip()
    ]
    if not reply_entries:
        return None

    return ensure_comment_poll_task_for_order(
        db, order, initial_delay_minutes=0, commit=True
    )


def _match_comment(
    target_content: str,
    candidates: list[dict[str, Any]],
    used_comment_ids: set[str],
) -> dict[str, Any] | None:
    target_norm = normalize_comment_text(target_content)
    if not target_norm:
        return None

    # 1. Exact normalized match
    for row in candidates:
        if row["comment_id"] in used_comment_ids:
            continue
        if normalize_comment_text(row["content"]) == target_norm:
            return row

    # 2. High similarity / containment fallback
    best_row: dict[str, Any] | None = None
    best_score = 0.0
    for row in candidates:
        if row["comment_id"] in used_comment_ids:
            continue
        cand_norm = normalize_comment_text(row["content"])
        if not cand_norm:
            continue
        if len(target_norm) >= 6 and (target_norm in cand_norm or cand_norm in target_norm):
            return row
        score = SequenceMatcher(None, target_norm, cand_norm).ratio()
        if score >= 0.85 and score > best_score:
            best_score = score
            best_row = row
    return best_row


def count_matched_snapshot_comments(
    snapshot: list[dict[str, Any]],
    remote_comments: list[dict[str, Any]],
) -> tuple[int, int]:
    """Count how many comments from an order's snapshot landed on the video.

    Uses the same deduplicated content normalization matcher as auto-reply so
    organic user comments are excluded. Returns (matched_total, matched_hidden).
    """
    used_ids: set[str] = set()
    matched_total = 0
    matched_hidden = 0
    for entry in snapshot or []:
        if not isinstance(entry, dict):
            continue
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        row = _match_comment(content, remote_comments, used_ids)
        if row is not None:
            used_ids.add(row["comment_id"])
            matched_total += 1
            if row.get("is_hidden"):
                matched_hidden += 1
    return matched_total, matched_hidden


def _recompute_task_counts(task: CommentReplyTask, items: list[CommentReplyItem]) -> int:
    replied = sum(1 for it in items if it.status == "replied")
    conf_hidden = sum(1 for it in items if it.status == "confirmed_hidden")
    susp_hidden = sum(1 for it in items if it.status == "suspected_hidden")
    failed = sum(1 for it in items if it.status == "failed")
    pending = sum(1 for it in items if it.status == "pending")
    task.total_count = len(items)
    task.replied_count = replied
    task.confirmed_hidden_count = conf_hidden
    task.suspected_hidden_count = susp_hidden
    task.failed_count = failed
    return pending


def process_reply_task_once(
    db: Session,
    task: CommentReplyTask,
    *,
    http_client: httpx.Client | None = None,
    prefetched_comments: (
        tuple[list[dict[str, Any]], str]
        | tuple[list[dict[str, Any]], str, str | None]
        | None
    ) = None,
    count_attempt: bool = True,
    send_notification: bool = True,
    scan_siblings: bool = True,
    max_siblings: int | None = None,
) -> CommentReplyTask:
    order = get_active(db, PackagingOrder, task.order_id)
    items = list(
        db.scalars(
            select(CommentReplyItem)
            .where(CommentReplyItem.task_id == task.id)
            .order_by(CommentReplyItem.id.asc())
        ).all()
    )
    now = utcnow_naive()

    if order is not None and order.status in ("failed", "refunded"):
        task.status = "completed" if task.total_count == 0 else "failed"
        task.next_poll_at = None
        task.completed_at = now
        task.last_error = "订单已退款或失败"
        db.commit()
        db.refresh(task)
        return task

    used_comment_ids: set[str] = {
        it.matched_kuaishou_comment_id
        for it in items
        if it.matched_kuaishou_comment_id
    }

    try:
        matched_adv = task.advertiser_id
        mat = get_active(db, Material, task.material_id) if task.material_id else None
        if prefetched_comments is not None:
            if len(prefetched_comments) == 3:
                comments, channel_used, pf_adv = prefetched_comments
                if pf_adv:
                    matched_adv = pf_adv
            else:
                comments, channel_used = prefetched_comments
            if matched_adv and matched_adv != task.advertiser_id:
                task.advertiser_id = matched_adv
                if mat is not None and mat.advertiser_id != matched_adv:
                    mat.advertiser_id = matched_adv
        else:
            comments, channel_used, matched_adv = fetch_photo_comments_with_advertiser(
                db,
                photo_id=task.photo_id,
                advertiser_id=task.advertiser_id,
                brand_id=task.brand_id,
                oauth_account_id=mat.oauth_account_id if mat else None,
                scan_siblings=scan_siblings,
                max_siblings=max_siblings,
                http_client=http_client,
            )
            if matched_adv and matched_adv != task.advertiser_id:
                task.advertiser_id = matched_adv
                if mat is not None and mat.advertiser_id != matched_adv:
                    mat.advertiser_id = matched_adv
        task.channel_used = channel_used
        task.last_error = None
    except EspRateLimitError as rate_exc:
        task.status = "polling"
        task.last_polled_at = now
        task.next_poll_at = now + timedelta(minutes=4)
        task.last_error = f"触发快手单接口限流，已自动延后4分钟重试：{str(rate_exc)[:180]}"
        db.commit()
        db.refresh(task)
        return task
    except Exception as exc:
        if count_attempt:
            task.poll_attempts += 1
        task.last_polled_at = now
        task.last_error = str(exc)[:2000]
        if task.poll_attempts >= task.max_poll_attempts:
            task.status = "failed"
            task.next_poll_at = None
            task.completed_at = now
            if order is not None and order.status in ("pending", "processing"):
                finalize_packaging_order_completed(
                    db,
                    order,
                    now=now,
                    reason="fallback_timeout",
                    notify=send_notification,
                    reply_task=task,
                    commit=False,
                )
        else:
            next_idx = min(task.poll_attempts, len(COMMENT_POLL_INTERVALS_MINUTES) - 1)
            next_min = COMMENT_POLL_INTERVALS_MINUTES[next_idx]
            task.status = "polling"
            task.poll_interval_minutes = next_min
            task.next_poll_at = now + timedelta(minutes=next_min)
        db.commit()
        db.refresh(task)
        return task

    if order is not None and order.comments_snapshot:
        matched_total, _ = count_matched_snapshot_comments(
            order.comments_snapshot, comments
        )
        target_cap = int(order.order_num or len(order.comments_snapshot or []))
        order.order_start_num = 0
        order.order_end_num = max(
            int(order.order_end_num or 0), min(target_cap, matched_total)
        )

    ready_to_reply: list[tuple[CommentReplyItem, dict[str, Any]]] = []
    for it in items:
        if it.status != "pending":
            continue
        matched = _match_comment(it.comment_content, comments, used_comment_ids)
        if matched is None:
            continue
        used_comment_ids.add(matched["comment_id"])
        it.matched_kuaishou_comment_id = matched["comment_id"]
        it.matched_reply_to_user_id = matched.get("user_id")
        it.kuaishou_comment_status = matched.get("raw_status")

        if matched.get("is_hidden"):
            it.status = "confirmed_hidden"
            it.error_message = "平台返回评论已隐藏或被屏蔽"
            continue

        ready_to_reply.append((it, matched))

    if (
        channel_used == "openapi"
        and len(ready_to_reply) > 1
        and send_photo_comment_reply is _ORIGINAL_SEND_PHOTO_COMMENT_REPLY
    ):
        batch_outcomes = send_photo_comment_replies_batch(
            db,
            advertiser_id=task.advertiser_id,
            brand_id=task.brand_id,
            entries=[
                {
                    "photo_id": task.photo_id,
                    "comment_id": matched["comment_id"],
                    "reply_to_user_id": matched.get("user_id"),
                    "photo_author_id": matched.get("photo_author_id"),
                    "reply_content": it.reply_content,
                }
                for it, matched in ready_to_reply
            ],
            http_client=http_client,
        )
        for it, matched in ready_to_reply:
            ok, err_msg, is_conf_hidden = batch_outcomes.get(
                str(matched["comment_id"]), (False, "回复失败", False)
            )
            if ok:
                it.status = "replied"
                it.error_message = None
                it.replied_at = now
            elif is_conf_hidden:
                it.status = "confirmed_hidden"
                it.error_message = err_msg
            else:
                it.status = "failed"
                it.error_message = (err_msg or "回复失败")[:1000]
    else:
        for it, matched in ready_to_reply:
            ok, err_msg, is_conf_hidden = send_photo_comment_reply(
                db,
                photo_id=task.photo_id,
                advertiser_id=task.advertiser_id,
                brand_id=task.brand_id,
                comment_id=matched["comment_id"],
                reply_to_user_id=matched.get("user_id"),
                photo_author_id=matched.get("photo_author_id"),
                reply_content=it.reply_content,
                channel=channel_used,
                http_client=http_client,
            )
            if ok:
                it.status = "replied"
                it.error_message = None
                it.replied_at = now
            elif is_conf_hidden:
                it.status = "confirmed_hidden"
                it.error_message = err_msg
            else:
                it.status = "failed"
                it.error_message = (err_msg or "回复失败")[:1000]

    if count_attempt:
        task.poll_attempts += 1
    task.last_polled_at = now
    pending_left = _recompute_task_counts(task, items)

    target_cap = (
        int(order.order_num or len(order.comments_snapshot or []))
        if order is not None
        else 0
    )
    order_is_active = order is not None and order.status in ("pending", "processing")
    all_comments_landed = (
        (target_cap > 0 and int(order.order_end_num or 0) >= target_cap)
        if order is not None
        else True
    )
    can_early_finish = (
        (all_comments_landed and pending_left == 0)
        if order_is_active
        else (pending_left == 0)
    )

    if can_early_finish:
        task.next_poll_at = None
        task.completed_at = now
        if task.total_count == 0 or task.replied_count == task.total_count:
            task.status = "completed"
        elif task.failed_count == task.total_count:
            task.status = "failed"
        else:
            task.status = "partial_hidden"
        if order_is_active and order is not None:
            finalize_packaging_order_completed(
                db,
                order,
                now=now,
                reason="all_matched",
                notify=send_notification,
                reply_task=task,
                commit=False,
            )
    elif task.poll_attempts >= task.max_poll_attempts:
        for it in items:
            if it.status == "pending":
                it.status = "suspected_hidden"
                it.error_message = f"经过 {task.max_poll_attempts} 轮（4小时）轮询未在视频评论区查到该评论，已跳过"
        _recompute_task_counts(task, items)
        task.next_poll_at = None
        task.completed_at = now
        if task.total_count == 0 or task.replied_count == task.total_count:
            task.status = "completed"
        elif task.failed_count == task.total_count:
            task.status = "failed"
        else:
            task.status = "partial_hidden"
        if order_is_active and order is not None:
            finalize_packaging_order_completed(
                db,
                order,
                now=now,
                reason="fallback_timeout",
                notify=send_notification,
                reply_task=task,
                commit=False,
            )
    else:
        task.status = "polling"
        if count_attempt or task.next_poll_at is None:
            next_idx = min(task.poll_attempts, len(COMMENT_POLL_INTERVALS_MINUTES) - 1)
            next_min = COMMENT_POLL_INTERVALS_MINUTES[next_idx]
            task.poll_interval_minutes = next_min
            task.next_poll_at = now + timedelta(minutes=next_min)

    db.commit()
    db.refresh(task)
    return task


def retry_reply_task(
    db: Session,
    task: CommentReplyTask,
    *,
    http_client: httpx.Client | None = None,
) -> CommentReplyTask:
    items = list(
        db.scalars(
            select(CommentReplyItem).where(CommentReplyItem.task_id == task.id)
        ).all()
    )
    for it in items:
        if it.status in ("suspected_hidden", "failed"):
            it.status = "pending"
            it.error_message = None
    task.poll_attempts = 0
    task.max_poll_attempts = len(COMMENT_POLL_INTERVALS_MINUTES)
    task.poll_interval_minutes = COMMENT_POLL_INTERVALS_MINUTES[0]
    task.status = "polling"
    task.completed_at = None
    task.last_error = None
    db.commit()
    return process_reply_task_once(db, task, http_client=http_client)


def run_due_comment_reply_tasks(
    db: Session, *, http_client: httpx.Client | None = None, limit: int = 10
) -> dict[str, int]:
    if not _REPLY_JOB_LOCK.acquire(blocking=False):
        return {"polled": 0, "skipped_locked": 1}
    try:
        from sqlalchemy import or_
        from app.core.rbac import get_demo_brand_ids

        now = utcnow_naive()
        demo_ids = get_demo_brand_ids(db)
        task_stmt = select(CommentReplyTask).options(selectinload(CommentReplyTask.items)).where(
            CommentReplyTask.status.in_(("pending", "polling")),
            (CommentReplyTask.next_poll_at.is_(None))
            | (CommentReplyTask.next_poll_at <= now),
        )
        if demo_ids:
            task_stmt = task_stmt.where(
                or_(CommentReplyTask.brand_id.is_(None), CommentReplyTask.brand_id.notin_(demo_ids))
            )
        tasks = list(
            db.scalars(
                task_stmt.order_by(CommentReplyTask.id.asc()).limit(max(1, int(limit)))
            ).all()
        )
        fetched_cache: dict[
            tuple[str, str | None, int | None],
            tuple[list[dict[str, Any]], str, str | None],
        ] = {}
        polled = 0
        rate_limited = False
        for t in tasks:
            if rate_limited:
                break
            cache_key = (t.photo_id, t.advertiser_id, t.brand_id)
            prefetched = fetched_cache.get(cache_key)
            if prefetched is None:
                try:
                    mat = get_active(db, Material, t.material_id) if t.material_id else None
                    prefetched = fetch_photo_comments_with_advertiser(
                        db,
                        photo_id=t.photo_id,
                        advertiser_id=t.advertiser_id,
                        brand_id=t.brand_id,
                        oauth_account_id=mat.oauth_account_id if mat else None,
                        http_client=http_client,
                    )
                    fetched_cache[cache_key] = prefetched
                except EspRateLimitError as rate_exc:
                    t.status = "polling"
                    t.last_polled_at = now
                    t.next_poll_at = now + timedelta(minutes=4)
                    t.last_error = f"触发快手单接口限流，已自动延后4分钟重试：{str(rate_exc)[:180]}"
                    db.commit()
                    polled += 1
                    rate_limited = True
                    continue
                except Exception:
                    prefetched = None
            try:
                process_reply_task_once(
                    db,
                    t,
                    http_client=http_client,
                    prefetched_comments=prefetched,
                )
                if t.last_error and "限流" in t.last_error:
                    rate_limited = True
            except Exception:
                db.rollback()
                logger.exception("Failed processing comment_reply_task id=%s", t.id)
            polled += 1
        return {"polled": polled, "skipped_locked": 0}
    finally:
        _REPLY_JOB_LOCK.release()
